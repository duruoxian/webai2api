#!/usr/bin/env python3
"""发布清单聚合：从 dist 收集两族 zip，生成单份 ``latest.json`` + ``.sha256``（设计书 §10.3 / P7）。

设计要点：
- 两族资产命名**只有一套**：桌面 ``webai2api-desktop-{version}-{platform_id}.zip``、
  sidecar ``webai2api-sidecar-{version}-{platform_id}.zip``；两族前缀互不为前缀；
  ``platform_id ∈ {win64, macos-arm64, macos-x64, linux-x64}``；查不到抛
  ``SidecarAssetError('unsupported_platform')``，不回落默认资产；
- 每平台 job 只上传自己的 zip + bundle.json，**聚合 job 只跑一次本脚本**（每 job
  各生成一份会互相覆盖）；
- ``latest.json`` 字段：``schema_version / key_id / version / protocol_version /
  release_seq / expires_at / assets[]``；asset 含 ``archive_name / archive_root /
  exec_relpath / bin_name / url / size / signature``（另附 ``sha256 / kind /
  platform_id / unsigned``）；
- ``archive_root`` 由包内 ``bundle.json`` 声明（桌面一律包裹、sidecar 一律平铺），
  没有 bundle.json 时按 kind 推导（并在清单里 ``bundle_verified=false`` 标注）；
- ``release_seq`` 严格递增：本地 SQLite 状态（``--state``，默认 ``<out>/staging.sqlite``）
  记录已发 seq，取 ``max(db_max, 已有 latest.json) + 1``；
- 未配置签名（没有 ``<archive>.sig`` 或 key_id 为空）→ 顶层与资产标 ``unsigned: true``
  （**不进自动升级**，§10.3）；
- 全程离线：不联网、不请求 GitHub；只用标准库 + 本地 SQLite。

用法::

    .venv-p0/Scripts/python.exe scripts/stage_release.py --dist dist dist-sidecar --out dist-release
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import tempfile
import sqlite3
import sys
import zipfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import gen_bundle  # noqa: E402

SCHEMA_VERSION = 1
DEFAULT_BASE_URL = "https://github.com/duruoxian/webai2api/releases/download/v{version}"
DEFAULT_EXPIRES_DAYS = 30
DEFAULT_PROTOCOL_VERSION = 1

ATOM = "bundle.json"
KINDS = ("desktop", "sidecar")
PLATFORM_IDS = ("win64", "macos-arm64", "macos-x64", "linux-x64")
_BIN_NAME = {"win64": "webai2api.exe"}
_ASSET_PREFIX_RE = re.compile(r"^webai2api-(?P<kind>desktop|sidecar)-(?P<rest>.+)\.zip$")
_VERSION_HEAD_RE = re.compile(r"^(?P<version>\d+(?:\.\d+)+)(?P<tail>.*)$")


class SidecarAssetError(ValueError):
    """资产命名/平台不受支持（对照 §6.3：``unsupported_platform``）。"""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(f"{code}: {detail}" if detail else code)


class ReleaseStageError(RuntimeError):
    pass


def parse_asset_name(name: str) -> dict[str, str]:
    """解析资产名 → {kind, version, platform_id}；不匹配抛 SidecarAssetError。

    已知 platform_id 按最长后缀优先匹配（``macos-arm64`` 先于 ``x64``），
    其余形式走「数字点分版本 + 未知平台」→ ``unsupported_platform``，
    不回落默认资产（回落会让 linux-arm64 拿到 x64 二进制）。
    """
    m = _ASSET_PREFIX_RE.match(name)
    if not m:
        raise SidecarAssetError("invalid_asset_name", name)
    kind = m.group("kind")
    rest = m.group("rest")
    for pid in sorted(PLATFORM_IDS, key=len, reverse=True):
        suffix = "-" + pid
        if rest.endswith(suffix) and len(rest) > len(suffix):
            return {"kind": kind, "version": rest[: -len(suffix)], "platform_id": pid}
    mv = _VERSION_HEAD_RE.match(rest)
    if mv and mv.group("tail").startswith("-"):
        platform = mv.group("tail")[1:]
        raise SidecarAssetError("unsupported_platform", platform)
    raise SidecarAssetError("invalid_asset_name", name)


def asset_name(kind: str, version: str, platform_id: str) -> str:
    if kind not in KINDS:
        raise SidecarAssetError("invalid_kind", kind)
    if platform_id not in PLATFORM_IDS:
        raise SidecarAssetError("unsupported_platform", platform_id)
    return f"webai2api-{kind}-{version}-{platform_id}.zip"


def _sha256_file(path: Path) -> tuple[str, int]:
    with path.open("rb") as fh:
        return gen_bundle.stream_sha256(fh)


def _read_bundle_json(zip_path: Path) -> tuple[dict[str, Any] | None, bool]:
    """读 zip 内 bundle.json（优先）或 zip 同级 ``<zip>.bundle.json`` → (bundle, verified)。

    无 bundle 返回 (None, False)。同级侧车是给「zip 已签好、不能再改包内容」的
    聚合场景用（CI 先 gen_bundle 生成侧车，签名后再聚合）。
    """
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            entries = [n for n in names if n == ATOM or n.endswith("/" + ATOM)]
            if entries:
                bundle = json.loads(zf.read(entries[0]).decode("utf-8"))
                if isinstance(bundle, dict):
                    return bundle, True
    except (OSError, zipfile.BadZipFile, ValueError):
        return None, False
    sidecar = zip_path.with_name(zip_path.name + ".bundle.json")
    try:
        if sidecar.exists():
            bundle = json.loads(sidecar.read_text(encoding="utf-8"))
            if isinstance(bundle, dict):
                return bundle, True
    except (OSError, ValueError):
        pass
    return None, False


def _zip_bundle_entry(zip_path: Path) -> str:
    """包内 bundle.json 条目名（无则空串）。"""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for n in zf.namelist():
                if n == ATOM or n.endswith("/" + ATOM):
                    return n
    except (OSError, zipfile.BadZipFile):
        return ""
    return ""


def _default_archive_root(kind: str) -> str:
    # §6.3：v1.1 规定 sidecar 一律平铺、桌面一律包裹
    return "webai2api" if kind == "desktop" else ""


def _infer_layout(zip_path: Path, kind: str) -> tuple[str, str, str]:
    """没有 bundle.json 时从 zip 条目推导 (archive_root, bin_name, exec_relpath)。"""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
    except (OSError, zipfile.BadZipFile) as exc:
        raise ReleaseStageError(f"无法读取 zip {zip_path.name}: {exc}") from exc
    has_top_file = any("/" not in n for n in names)
    roots = {n.split("/", 1)[0] for n in names if "/" in n}
    root = _default_archive_root(kind)
    if kind == "desktop":
        if len(roots) == 1 and not has_top_file:
            root = next(iter(roots))
    else:
        root = "" if has_top_file else next(iter(roots)) if len(roots) == 1 else ""
    prefix = f"{root}/" if root else ""
    for b in ("webai2api.exe", "webai2api"):
        cand = prefix + b
        if cand in names:
            return root, b, cand
    return root, "", ""


def collect_assets(dist_dirs: list[Path], *, version: str,
                   base_url: str) -> list[dict[str, Any]]:
    """扫描 dist 目录收集两族 zip 并生成 asset 条目（按 platform_id/kind 排序）。"""
    found: dict[str, Path] = {}
    for d in dist_dirs:
        if not d.exists():
            continue
        for pat in ("webai2api-desktop-*.zip", "webai2api-sidecar-*.zip"):
            for zp in sorted(d.rglob(pat)):
                if zp.name in found and found[zp.name] != zp:
                    raise ReleaseStageError(f"资产名重复: {zp.name}（{found[zp.name]} 与 {zp}）")
                found[zp.name] = zp
    if not found:
        raise ReleaseStageError(
            "没有找到资产 zip（期望两族 webai2api-desktop-{version}-{platform_id}.zip "
            "/ webai2api-sidecar-{version}-{platform_id}.zip）"
        )
    assets: list[dict[str, Any]] = []
    for name in sorted(found):
        zp = found[name]
        meta = parse_asset_name(name)
        if meta["version"] != version:
            raise ReleaseStageError(
                f"资产版本不一致: {name} 是 {meta['version']}，清单版本是 {version}"
            )
        kind = meta["kind"]
        platform_id = meta["platform_id"]
        bundle, has_bundle = _read_bundle_json(zp)
        if bundle is not None:
            archive_root = str(bundle.get("archive_root", ""))
            bin_name = str(bundle.get("bin_name") or _BIN_NAME.get(platform_id, "webai2api"))
            exec_relpath = str(bundle.get("exec_relpath") or
                               (f"{archive_root}/{bin_name}" if archive_root else bin_name))
            # bundle_verified 必须是**全量 hash 校验通过**，不是「JSON 可解析」：
            # 篡改包内任一文件（如替换 _internal/*.dll）必须让 verified=false。
            ok, _vproblems = gen_bundle.verify_zip_bundle(
                zp, bundle, bundle_entry=_zip_bundle_entry(zp))
            verified = bool(ok)
        else:
            archive_root, bin_name, exec_relpath = _infer_layout(zp, kind)
            verified = False
        if not bin_name:
            bin_name = _BIN_NAME.get(platform_id, "webai2api")
        if not exec_relpath:
            exec_relpath = f"{archive_root}/{bin_name}" if archive_root else bin_name
        sha256, size = _sha256_file(zp)
        sig_path = zp.with_name(zp.name + ".sig")
        signature = ""
        if sig_path.exists():
            signature = sig_path.read_text(encoding="utf-8").strip()
        url = base_url.rstrip("/") + "/" + name
        assets.append({
            "archive_name": name,
            "archive_root": archive_root,
            "exec_relpath": exec_relpath,
            "bin_name": bin_name,
            "url": url,
            "size": size,
            "signature": signature,
            "sha256": sha256,
            "kind": kind,
            "platform_id": platform_id,
            "unsigned": not bool(signature),
            "bundle_verified": verified,
        })
    assets.sort(key=lambda a: (a["platform_id"], a["kind"], a["archive_name"]))
    return assets


def _next_release_seq(state_db: Path, out_dir: Path) -> int:
    """严格递增 seq：SQLite 状态优先，兼顾 out 目录已有 latest.json。"""
    seq = 0
    state_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(state_db))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS releases ("
            "seq INTEGER PRIMARY KEY, version TEXT, created_at TEXT, "
            "manifest_sha256 TEXT)"
        )
        row = conn.execute("SELECT MAX(seq) FROM releases").fetchone()
        if row and row[0] is not None:
            seq = int(row[0])
    finally:
        conn.close()
    existing = out_dir / "latest.json"
    if existing.exists():
        try:
            prev = json.loads(existing.read_text(encoding="utf-8"))
            seq = max(seq, int(prev.get("release_seq") or 0))
        except (OSError, ValueError, TypeError):
            pass
    return seq + 1


def _record_release(state_db: Path, seq: int, version: str, created_at: str,
                    manifest_sha256: str) -> None:
    state_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(state_db))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS releases ("
            "seq INTEGER PRIMARY KEY, version TEXT, created_at TEXT, "
            "manifest_sha256 TEXT)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO releases(seq, version, created_at, manifest_sha256) "
            "VALUES (?, ?, ?, ?)",
            (seq, version, created_at, manifest_sha256),
        )
        conn.commit()
    finally:
        conn.close()


def _read_version_from_source() -> str:
    init_py = ROOT / "webai2api" / "__init__.py"
    text = init_py.read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    if not m:
        raise ReleaseStageError("无法从 webai2api/__init__.py 读取 __version__")
    return m.group(1)


def build_manifest(assets: list[dict[str, Any]], *, version: str, key_id: str,
                   release_seq: int, expires_at: str, protocol_version: int,
                   generated_at: str) -> dict[str, Any]:
    unsigned = any(a.get("unsigned") for a in assets) or not key_id or key_id == "unsigned"
    for a in assets:
        a["unsigned"] = bool(a.get("unsigned")) or unsigned
    return {
        "schema_version": SCHEMA_VERSION,
        "key_id": key_id or "unsigned",
        "version": version,
        "protocol_version": protocol_version,
        "release_seq": release_seq,
        "expires_at": expires_at,
        "generated_at": generated_at,
        "unsigned": bool(unsigned),
        "assets": assets,
    }


def validate_manifest(manifest: dict[str, Any]) -> list[str]:
    """结构校验（返回问题列表）。"""
    problems: list[str] = []
    req_top = ("schema_version", "key_id", "version", "protocol_version",
               "release_seq", "expires_at", "assets")
    for k in req_top:
        if k not in manifest:
            problems.append(f"缺顶层字段 {k}")
    req_asset = ("archive_name", "archive_root", "exec_relpath", "bin_name",
                 "url", "size", "signature")
    for a in manifest.get("assets") or []:
        for k in req_asset:
            if k not in a:
                problems.append(f"{a.get('archive_name')} 缺字段 {k}")
        try:
            if parse_asset_name(str(a.get("archive_name"))):
                pass
        except SidecarAssetError as exc:
            problems.append(str(exc))
        if not a.get("url"):
            problems.append(f"{a.get('archive_name')} url 为空")
        if not isinstance(a.get("size"), int) or a.get("size", 0) <= 0:
            problems.append(f"{a.get('archive_name')} size 非法")
    return problems


def stage(dist_dirs: list[Path], out_dir: Path, *, version: str = "",
          key_id: str = "", base_url: str = "",
          expires_days: int = DEFAULT_EXPIRES_DAYS,
          protocol_version: int = DEFAULT_PROTOCOL_VERSION,
          state_db: Path | None = None, now: _dt.datetime | None = None,
          release_seq: int | None = None) -> dict[str, Any]:
    """聚合入口（测试可直接调用）。返回写出的 manifest。"""
    version = version or _read_version_from_source()
    now_dt = now or _dt.datetime.now(_dt.timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=_dt.timezone.utc)
    generated_at = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    expires_at = (now_dt + _dt.timedelta(days=max(1, int(expires_days)))
                  ).strftime("%Y-%m-%dT%H:%M:%SZ")
    base = base_url or DEFAULT_BASE_URL.format(version=version)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    state = Path(state_db) if state_db else out_dir / "staging.sqlite"

    assets = collect_assets([Path(d) for d in dist_dirs], version=version, base_url=base)
    if release_seq is None:
        release_seq = _next_release_seq(state, out_dir)
    manifest = build_manifest(
        assets, version=version, key_id=key_id, release_seq=release_seq,
        expires_at=expires_at, protocol_version=protocol_version,
        generated_at=generated_at,
    )
    problems = validate_manifest(manifest)
    if problems:
        raise ReleaseStageError("清单校验失败: " + "; ".join(problems))
    text = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    manifest_path = out_dir / "latest.json"
    manifest_path.write_text(text, encoding="utf-8", newline="\n")
    manifest_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    (out_dir / "latest.json.sha256").write_text(
        f"{manifest_sha}  latest.json\n", encoding="utf-8", newline="\n")
    for a in assets:
        (out_dir / f"{a['archive_name']}.sha256").write_text(
            f"{a['sha256']}  {a['archive_name']}\n", encoding="utf-8", newline="\n")
    _record_release(state, release_seq, version, generated_at, manifest_sha)
    return manifest


def prepare_plugin_manifest(dist_dirs: list[Path], target: Path, *,
                            source_root: Path = ROOT, base_url: str = "") -> dict[str, Any]:
    """Pin actual local sidecar bytes into a plugin-packaged trust anchor.

    Does not publish, sign, download, or execute anything. A prepared URL is a
    future release location, not evidence that the release exists remotely.
    """
    import check_versions

    info = check_versions.collect(source_root)
    problems = check_versions.diff(info)
    if problems:
        raise ReleaseStageError("source version gate failed: " + "; ".join(problems))
    core = info["values"]["pyproject"]
    previous = info["manifest"]
    tag = previous["sidecar_release"]
    base = base_url or f"https://github.com/duruoxian/webai2api/releases/download/{tag}"
    assets = collect_assets(dist_dirs, version=core, base_url=base)
    pins: list[dict[str, Any]] = []
    for asset in assets:
        if asset["kind"] != "sidecar":
            continue
        if not asset["bundle_verified"]:
            raise ReleaseStageError(f"sidecar bundle must be verified: {asset['archive_name']}")
        matches = [p for directory in dist_dirs for p in Path(directory).rglob(asset["archive_name"])]
        if len(matches) != 1:
            raise ReleaseStageError("sidecar archive must have exactly one source")
        archive = matches[0]
        entry = _zip_bundle_entry(archive)
        if not entry:
            raise ReleaseStageError("plugin sidecar requires an embedded bundle.json")
        with zipfile.ZipFile(archive) as zf:
            bundle_bytes = zf.read(entry)
            bundle = json.loads(bundle_bytes.decode("utf-8"))
        root = asset["archive_root"]
        if root not in ("", "webai2api") or bundle["exec_relpath"] not in bundle["files"]:
            raise ReleaseStageError("unsupported sidecar executable layout")
        pin = {key: asset[key] for key in ("kind", "platform_id", "archive_name", "url", "size", "sha256", "archive_root", "exec_relpath", "bin_name")}
        pin["bundle_sha256"] = hashlib.sha256(bundle_bytes).hexdigest()
        pin["files"] = bundle["files"]
        pins.append(pin)
    if not pins:
        raise ReleaseStageError("no verified sidecar assets")
    manifest = {"schema_version": 1, "core_version": core,
                "plugin_version": info["values"]["npm_root"],
                "protocol_version": previous["protocol_version"],
                "plugin_protocol": previous["plugin_protocol"],
                "sidecar_release": tag, "status": "prepared", "assets": pins}
    problems = check_versions.diff({**info, "manifest": manifest}, require_assets=True)
    if problems:
        raise ReleaseStageError("prepared manifest invalid: " + "; ".join(problems))
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=target.parent, prefix=target.name + ".", suffix=".tmp", encoding="utf-8", newline="\n", delete=False) as fh:
            temporary = Path(fh.name)
            fh.write(payload)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="从 dist 收集两族 zip 生成单份 latest.json")
    ap.add_argument("--dist", action="append", nargs="+", default=[],
                    help="dist 目录（可多次/多个）")
    ap.add_argument("--out", default="dist-release", help="清单输出目录")
    ap.add_argument("--version", default="", help="版本（默认读 webai2api/__init__.py）")
    ap.add_argument("--key-id", default="", help="清单签名 key_id（空=unsigned）")
    ap.add_argument("--base-url", default="", help="资产下载 base URL")
    ap.add_argument("--expires-days", type=int, default=DEFAULT_EXPIRES_DAYS)
    ap.add_argument("--protocol-version", type=int, default=DEFAULT_PROTOCOL_VERSION)
    ap.add_argument("--state", default="", help="SQLite 状态文件（release_seq）")
    ap.add_argument("--release-seq", type=int, default=None)
    ap.add_argument("--now", default="", help="测试用固定时间（ISO8601 UTC）")
    ap.add_argument("--plugin-manifest", default="", help="从已校验本地sidecar生成插件固定manifest（不发布）")
    ap.add_argument("--source-root", default=str(ROOT), help="版本/协议源目录")
    args = ap.parse_args(argv)

    dists: list[Path] = []
    for group in args.dist:
        dists.extend(Path(p) for p in group)
    if not dists:
        dists = [Path("dist"), Path("dist-sidecar")]
    if args.plugin_manifest:
        try:
            manifest = prepare_plugin_manifest(dists, Path(args.plugin_manifest),
                source_root=Path(args.source_root), base_url=args.base_url)
        except (ReleaseStageError, SidecarAssetError, OSError, ValueError, zipfile.BadZipFile) as exc:
            print(f"FAIL {exc}", file=sys.stderr)
            return 1
        print(f"plugin manifest prepared core={manifest['core_version']} plugin={manifest['plugin_version']} assets={len(manifest['assets'])} published=false out={args.plugin_manifest}")
        return 0
    now = None
    if args.now:
        now = _dt.datetime.fromisoformat(args.now.replace("Z", "+00:00"))
    try:
        manifest = stage(
            dists, Path(args.out), version=args.version, key_id=args.key_id,
            base_url=args.base_url, expires_days=args.expires_days,
            protocol_version=args.protocol_version,
            state_db=Path(args.state) if args.state else None,
            now=now, release_seq=args.release_seq,
        )
    except SidecarAssetError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 2
    except ReleaseStageError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    print(f"staged version={manifest['version']} seq={manifest['release_seq']} "
          f"assets={len(manifest['assets'])} unsigned={manifest['unsigned']} "
          f"out={Path(args.out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
