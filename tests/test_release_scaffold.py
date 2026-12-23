"""P6-c/P7 发布与升级骨架测试（设计书 §6.3 / §10.2 / §10.3 / §9.1 P6/P7）。

覆盖：
- 三平台 spec 文件存在、可被 Python 解析、关键占位声明（macos BUNDLE+Info.plist、
  linux onedir + deb 元数据 + 排除 webview/gi、win 保留 run.py 入口与 onedir）；
- ``scripts/gen_bundle.py``：zip/目录生成全量 files 清单，verify 通过，篡改被抓；
- ``scripts/stage_release.py``：用临时两族 zip 生成单份 latest.json + .sha256，
  字段齐全可解析、release_seq 递增、archive_root 由 bundle.json 声明、
  版本不一致/未知平台/无资产报错、unsigned 标注；
- ``scripts/check_versions.py``：能识别人为四轨差异（报告模式 exit 0，--strict exit 1），
  四域一致时 --strict exit 0；
- workflow yml：contract-golden 含 pytest + 两条 golden + check_doc_refs + ubuntu/windows
  matrix；build-release 末尾有 contract job 且 build needs contract；
- package.json 的 files：plugin 不含 bin，根 files 展开且保留 plugin 源码。
"""
from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check_versions  # noqa: E402
import gen_bundle  # noqa: E402
import stage_release  # noqa: E402


def _make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def _sidecar_zip(dist: Path, version: str, platform_id: str, *,
                 bin_name: str = "webai2api.exe", root: str = "") -> Path:
    """平铺 sidecar zip（§6.3：sidecar 一律平铺，archive_root=""）。"""
    prefix = f"{root}/" if root else ""
    entries = {
        f"{prefix}{bin_name}": b"exe-bytes-" + platform_id.encode(),
        f"{prefix}_internal/base_library.zip": b"lib-" + platform_id.encode(),
        f"{prefix}_internal/libcrypto-3.dll": b"crypto-" + platform_id.encode(),
    }
    return _make_zip(dist / f"webai2api-sidecar-{version}-{platform_id}.zip", entries)


def _desktop_zip(dist: Path, version: str, platform_id: str, *,
                 bin_name: str = "webai2api.exe", root: str = "webai2api") -> Path:
    """包裹式桌面 zip（§6.3：桌面一律包裹）。"""
    entries = {
        f"{root}/{bin_name}": b"desktop-exe-" + platform_id.encode(),
        f"{root}/_internal/base_library.zip": b"desktop-lib-" + platform_id.encode(),
    }
    return _make_zip(dist / f"webai2api-desktop-{version}-{platform_id}.zip", entries)


# ── 三平台 spec ─────────────────────────────────────────────────

@pytest.mark.parametrize("name,markers", [
    ("win.spec", ["run.py", "EXE(", "COLLECT(", "exclude_binaries=True", "win64"]),
    ("macos.spec", ["BUNDLE(", "INFO_PLIST", "LSUIElement", "run.py", "needs-runner".upper()]),
    ("linux.spec", ["COLLECT(", "DEB_METADATA", "Depends", "webview", "gi", "run.py"]),
])
def test_packaging_specs_parse_and_declare_placeholders(name, markers):
    path = ROOT / "packaging" / name
    text = path.read_text(encoding="utf-8")
    ast.parse(text, filename=str(path))  # 语法必须合法
    for m in markers:
        if m == "needs-runner".upper():
            assert "NEEDS_RUNNER = True" in text
            continue
        assert m in text, f"{name} 缺 {m}"
    if name == "macos.spec":
        assert '"CFBundleIdentifier": BUNDLE_ID' in text
        assert '"LSUIElement": True' in text
    if name == "linux.spec":
        assert "webai2api-sidecar-{version}-linux-x64.zip" in text
        assert "WebKitGTK" in text


def test_root_spec_untouched_and_exists():
    # §6.3：Windows 保留根 webai2api.spec（三处调用不动）
    root_spec = ROOT / "webai2api.spec"
    assert root_spec.exists()
    text = root_spec.read_text(encoding="utf-8")
    assert '["run.py"]' in text and "COLLECT(" in text


# ── gen_bundle ──────────────────────────────────────────────────

def test_gen_bundle_zip_lists_every_entry_and_verifies(tmp_path):
    zp = _sidecar_zip(tmp_path, "0.1.55", "win64")
    rc = gen_bundle.main(["--zip", str(zp), "--archive-root", ""])
    assert rc == 0
    with zipfile.ZipFile(zp) as zf:
        names = set(zf.namelist())
        assert "bundle.json" in names
        bundle = json.loads(zf.read("bundle.json").decode("utf-8"))
    assert bundle["archive_root"] == ""
    assert bundle["bin_name"] == "webai2api.exe"
    assert bundle["exec_relpath"] == "webai2api.exe"
    # 全量：exe + _internal 两个文件 + bundle.json 自身不入 files
    assert set(bundle["files"]) == {
        "webai2api.exe", "_internal/base_library.zip", "_internal/libcrypto-3.dll",
    }
    assert bundle["file_count"] == 3
    for rel, meta in bundle["files"].items():
        with zipfile.ZipFile(zp) as zf:
            data = zf.read(rel)
        assert meta["sha256"] == hashlib.sha256(data).hexdigest()
        assert meta["size"] == len(data)
    ok, problems = gen_bundle.verify_zip(zp)
    assert ok and problems == []


def test_gen_bundle_detects_tampered_internal_file(tmp_path):
    zp = _desktop_zip(tmp_path, "0.1.55", "win64")
    assert gen_bundle.main(["--zip", str(zp), "--archive-root", "webai2api"]) == 0
    with zipfile.ZipFile(zp) as zf:
        bundle = json.loads(zf.read("webai2api/bundle.json").decode("utf-8"))
    assert bundle["archive_root"] == "webai2api"
    assert bundle["exec_relpath"] == "webai2api/webai2api.exe"
    # 替换 _internal 下文件（不改 exe）→ 校验必须失败
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(zp) as src, zipfile.ZipFile(tampered, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "webai2api/_internal/base_library.zip":
                data = b"evil"
            dst.writestr(info, data)
    ok, problems = gen_bundle.verify_zip(tampered)
    assert ok is False
    assert any("base_library.zip" in p for p in problems)


def test_gen_bundle_rejects_path_traversal_entries(tmp_path):
    zp = _make_zip(tmp_path / "bad.zip", {"../evil.txt": b"x", "webai2api.exe": b"y"})
    with pytest.raises(ValueError):
        gen_bundle.build_bundle_from_zip(zp)


def test_gen_bundle_dir_mode(tmp_path):
    d = tmp_path / "app"
    (d / "_internal").mkdir(parents=True)
    (d / "webai2api").write_bytes(b"exe")
    (d / "_internal" / "x.txt").write_bytes(b"hello")
    assert gen_bundle.main(["--dir", str(d), "--archive-root", "webai2api"]) == 0
    bundle = json.loads((d / "bundle.json").read_text(encoding="utf-8"))
    assert bundle["archive_root"] == "webai2api"
    assert set(bundle["files"]) == {"webai2api/webai2api", "webai2api/_internal/x.txt"}
    assert gen_bundle.main(["--dir", str(d), "--archive-root", "webai2api", "--verify"]) == 0


# ── stage_release ───────────────────────────────────────────────

def _stage_fixture(tmp_path: Path, version: str = "0.1.55"):
    dist = tmp_path / "dist"
    # 桌面两平台 + sidecar 两平台（含 bundle.json）
    for pid, bin_name in (("win64", "webai2api.exe"), ("linux-x64", "webai2api")):
        dz = _desktop_zip(dist, version, pid, bin_name=bin_name)
        assert gen_bundle.main(["--zip", str(dz), "--archive-root", "webai2api"]) == 0
        sz = _sidecar_zip(dist, version, pid, bin_name=bin_name)
        assert gen_bundle.main(["--zip", str(sz), "--archive-root", ""]) == 0
    return dist


def test_stage_release_builds_single_manifest_with_required_fields(tmp_path):
    dist = _stage_fixture(tmp_path)
    out = tmp_path / "out"
    rc = stage_release.main([
        "--dist", str(dist), "--out", str(out), "--version", "0.1.55",
        "--now", "2026-12-20T00:00:00Z",
    ])
    assert rc == 0
    manifest_path = out / "latest.json"
    assert manifest_path.exists()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for key in ("schema_version", "key_id", "version", "protocol_version",
                "release_seq", "expires_at", "assets"):
        assert key in manifest, key
    assert manifest["version"] == "0.1.55"
    assert manifest["release_seq"] == 1
    assert manifest["expires_at"] == "2027-01-19T00:00:00Z"
    assert manifest["unsigned"] is True  # 无签名 → unsigned:true
    assert manifest["key_id"] == "unsigned"
    assets = manifest["assets"]
    assert len(assets) == 4
    by_name = {a["archive_name"]: a for a in assets}
    assert set(by_name) == {
        "webai2api-desktop-0.1.55-win64.zip",
        "webai2api-sidecar-0.1.55-win64.zip",
        "webai2api-desktop-0.1.55-linux-x64.zip",
        "webai2api-sidecar-0.1.55-linux-x64.zip",
    }
    for name, a in by_name.items():
        for key in ("archive_name", "archive_root", "exec_relpath", "bin_name",
                    "url", "size", "signature"):
            assert key in a, (name, key)
        assert a["url"].endswith("/" + name)
        assert a["url"].startswith("https://github.com/duruoxian/webai2api/releases/download/v0.1.55/")
        raw = (dist / name).read_bytes()
        assert a["size"] == len(raw)
        assert a["sha256"] == hashlib.sha256(raw).hexdigest()
        assert a["bundle_verified"] is True
        assert a["unsigned"] is True
        assert a["signature"] == ""
    # archive_root 由 bundle.json 声明：桌面包裹、sidecar 平铺
    assert by_name["webai2api-desktop-0.1.55-win64.zip"]["archive_root"] == "webai2api"
    assert by_name["webai2api-sidecar-0.1.55-win64.zip"]["archive_root"] == ""
    assert by_name["webai2api-sidecar-0.1.55-win64.zip"]["exec_relpath"] == "webai2api.exe"
    assert by_name["webai2api-desktop-0.1.55-linux-x64.zip"]["exec_relpath"] == "webai2api/webai2api"
    # .sha256 侧车文件
    sha_text = (out / "latest.json.sha256").read_text(encoding="utf-8")
    assert sha_text.startswith(hashlib.sha256(manifest_path.read_bytes()).hexdigest())
    for name in by_name:
        assert (out / f"{name}.sha256").exists()


def test_stage_release_archive_root_declared_not_inferred(tmp_path):
    """同名 zip 两种布局：archive_root 必须来自 bundle.json（§6.3）。"""
    dist = tmp_path / "dist"
    # sidecar 故意包裹成 webai2api/（历史手工产物布局），清单仍按 bundle.json 声明
    sz = _sidecar_zip(dist, "0.1.55", "win64", root="webai2api")
    assert gen_bundle.main(["--zip", str(sz), "--archive-root", "webai2api"]) == 0
    dz = _desktop_zip(dist, "0.1.55", "win64")
    assert gen_bundle.main(["--zip", str(dz), "--archive-root", "webai2api"]) == 0
    manifest = stage_release.stage([dist], tmp_path / "out", version="0.1.55",
                                   now=stage_release._dt.datetime(2026, 12, 20, tzinfo=stage_release._dt.timezone.utc))
    assets = {a["archive_name"]: a for a in manifest["assets"]}
    assert assets["webai2api-sidecar-0.1.55-win64.zip"]["archive_root"] == "webai2api"
    assert assets["webai2api-sidecar-0.1.55-win64.zip"]["exec_relpath"] == "webai2api/webai2api.exe"


def test_stage_release_without_bundle_falls_back_and_marks_unverified(tmp_path):
    dist = tmp_path / "dist"
    _sidecar_zip(dist, "0.1.55", "win64")
    _desktop_zip(dist, "0.1.55", "win64")
    manifest = stage_release.stage([dist], tmp_path / "out", version="0.1.55",
                                   now=stage_release._dt.datetime(2026, 12, 20, tzinfo=stage_release._dt.timezone.utc))
    assets = {a["archive_name"]: a for a in manifest["assets"]}
    assert assets["webai2api-sidecar-0.1.55-win64.zip"]["bundle_verified"] is False
    assert assets["webai2api-sidecar-0.1.55-win64.zip"]["archive_root"] == ""
    assert assets["webai2api-desktop-0.1.55-win64.zip"]["bundle_verified"] is False
    assert assets["webai2api-desktop-0.1.55-win64.zip"]["archive_root"] == "webai2api"


def test_stage_release_reads_sibling_bundle_sidecar(tmp_path):
    """zip 已签不能改包内容时：bundle.json 以 ``<zip>.bundle.json`` 侧车提供。"""
    dist = tmp_path / "dist"
    zp = _sidecar_zip(dist, "0.1.55", "macos-arm64", bin_name="webai2api")
    bundle = gen_bundle.build_bundle_from_zip(zp, archive_root="")
    (dist / (zp.name + ".bundle.json")).write_text(
        json.dumps(bundle), encoding="utf-8")
    manifest = stage_release.stage(
        [dist], tmp_path / "out", version="0.1.55",
        now=stage_release._dt.datetime(2026, 12, 20, tzinfo=stage_release._dt.timezone.utc))
    a = manifest["assets"][0]
    assert a["archive_name"] == "webai2api-sidecar-0.1.55-macos-arm64.zip"
    assert a["archive_root"] == ""
    assert a["bin_name"] == "webai2api"
    assert a["exec_relpath"] == "webai2api"
    assert a["bundle_verified"] is True


def test_stage_release_seq_strictly_increments(tmp_path):
    dist = _stage_fixture(tmp_path)
    out = tmp_path / "out"
    now = stage_release._dt.datetime(2026, 12, 20, tzinfo=stage_release._dt.timezone.utc)
    m1 = stage_release.stage([dist], out, version="0.1.55", now=now)
    m2 = stage_release.stage([dist], out, version="0.1.55", now=now)
    m3 = stage_release.stage([dist], out, version="0.1.55", now=now)
    assert [m1["release_seq"], m2["release_seq"], m3["release_seq"]] == [1, 2, 3]
    # 状态在 SQLite 里
    import sqlite3

    conn = sqlite3.connect(str(out / "staging.sqlite"))
    try:
        seqs = [r[0] for r in conn.execute("SELECT seq FROM releases ORDER BY seq")]
    finally:
        conn.close()
    assert seqs == [1, 2, 3]


def test_stage_release_rejects_version_mismatch_and_missing_assets(tmp_path):
    dist = tmp_path / "dist"
    _sidecar_zip(dist, "0.1.99", "win64")
    with pytest.raises(stage_release.ReleaseStageError):
        stage_release.stage([dist], tmp_path / "out", version="0.1.55")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(stage_release.ReleaseStageError):
        stage_release.stage([empty], tmp_path / "out2", version="0.1.55")
    rc = stage_release.main(["--dist", str(empty), "--out", str(tmp_path / "out3"),
                             "--version", "0.1.55"])
    assert rc == 1


def test_stage_release_asset_name_and_platform_errors(tmp_path):
    assert stage_release.asset_name("sidecar", "0.1.55", "linux-x64") == (
        "webai2api-sidecar-0.1.55-linux-x64.zip")
    with pytest.raises(stage_release.SidecarAssetError) as ei:
        stage_release.asset_name("sidecar", "0.1.55", "linux-arm64")
    assert ei.value.code == "unsupported_platform"
    with pytest.raises(stage_release.SidecarAssetError) as ei:
        stage_release.parse_asset_name("webai2api-sidecar-0.1.55-linux-arm64.zip")
    assert ei.value.code == "unsupported_platform"
    with pytest.raises(stage_release.SidecarAssetError):
        stage_release.parse_asset_name("webai2api-win64.zip")
    # 两族前缀互不为前缀
    assert not stage_release.asset_name("desktop", "0.1.55", "win64").startswith(
        "webai2api-sidecar-")
    assert not stage_release.asset_name("sidecar", "0.1.55", "win64").startswith(
        "webai2api-desktop-")


def test_stage_release_signature_present_clears_unsigned(tmp_path):
    dist = _stage_fixture(tmp_path)
    sz = dist / "webai2api-sidecar-0.1.55-win64.zip"
    (dist / (sz.name + ".sig")).write_text("ed25519sig==", encoding="utf-8")
    manifest = stage_release.stage([dist], tmp_path / "out", version="0.1.55",
                                   key_id="k1",
                                   now=stage_release._dt.datetime(2026, 12, 20, tzinfo=stage_release._dt.timezone.utc))
    by_name = {a["archive_name"]: a for a in manifest["assets"]}
    assert by_name["webai2api-sidecar-0.1.55-win64.zip"]["signature"] == "ed25519sig=="
    # 其它资产没签名 → 整体仍 unsigned
    assert manifest["unsigned"] is True
    assert by_name["webai2api-desktop-0.1.55-win64.zip"]["unsigned"] is True


# ── check_versions ──────────────────────────────────────────────

def _make_version_tree(root: Path, *, pyproject: str, init: str, npm_root: str,
                       npm_plugin: str, pin: str) -> Path:
    (root / "webai2api").mkdir(parents=True, exist_ok=True)
    (root / "plugin" / "src").mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "webai2api"\nversion = "{pyproject}"\n', encoding="utf-8")
    (root / "webai2api" / "__init__.py").write_text(
        f'__version__ = "{init}"\n', encoding="utf-8")
    (root / "package.json").write_text(
        json.dumps({"name": "x", "version": npm_root}), encoding="utf-8")
    (root / "plugin" / "package.json").write_text(
        json.dumps({"name": "x", "version": npm_plugin}), encoding="utf-8")
    (root / "plugin" / "src" / "sidecar.mjs").write_text(
        'export const SIDECAR_RELEASE = RELEASE_MANIFEST.sidecar_release;\n', encoding="utf-8")
    (root / "plugin" / "release-manifest.json").write_text(json.dumps({
        "schema_version": 1, "core_version": pyproject, "plugin_version": npm_root,
        "protocol_version": 1, "plugin_protocol": {"min": 1, "max": 1},
        "sidecar_release": pin, "status": "unpublished", "assets": [],
    }), encoding="utf-8")
    return root


def test_check_versions_detects_artificial_four_track_drift(tmp_path, capsys):
    root = _make_version_tree(
        tmp_path, pyproject="1.2.3", init="1.2.3", npm_root="0.9.9",
        npm_plugin="0.8.8", pin="plugin-v1.2.2")
    info = check_versions.collect(root)
    problems = check_versions.diff(info)
    joined = "\n".join(problems)
    assert "npm_root" in joined and "0.9.9" in joined
    assert "npm_plugin" in joined and "0.8.8" in joined
    assert "sidecar_release" in joined and "plugin-v1.2.2" in joined
    assert len(problems) == 2  # npm tracks differ; sidecar differs from core
    # 报告模式 exit 0；--strict exit 1
    assert check_versions.main(["--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "DIFF" in out and "differences=2" in out
    assert check_versions.main(["--root", str(root), "--strict"]) == 1


def test_check_versions_detects_python_domain_internal_drift(tmp_path):
    root = _make_version_tree(
        tmp_path, pyproject="1.2.3", init="1.2.4", npm_root="1.2.3",
        npm_plugin="1.2.3", pin="plugin-v1.2.3")
    info = check_versions.collect(root)
    problems = check_versions.diff(info)
    assert any("python 域内部不一致" in p for p in problems)
    assert len(problems) == 1
    assert check_versions.main(["--root", str(root), "--strict"]) == 1


def test_check_versions_consistent_tree_strict_exit_zero(tmp_path):
    root = _make_version_tree(
        tmp_path, pyproject="1.2.3", init="1.2.3", npm_root="1.2.3",
        npm_plugin="1.2.3", pin="plugin-v1.2.3")
    info = check_versions.collect(root)
    assert check_versions.diff(info) == []
    assert check_versions.main(["--root", str(root), "--strict"]) == 0
    # tag 不一致 → strict 失败
    assert check_versions.main(["--root", str(root), "--strict", "--tag", "v9.9.9"]) == 1
    assert check_versions.main(["--root", str(root), "--strict", "--tag", "v1.2.3"]) == 0


def test_check_versions_on_real_repo_strict_exit_zero():
    """The real checkout must satisfy policy; drift belongs only in fixtures."""
    info = check_versions.collect(ROOT)
    assert check_versions.diff(info) == []
    assert info["values"]["pyproject"] == info["values"]["init"]
    assert info["values"]["npm_root"] == info["values"]["npm_plugin"]
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_versions.py"), "--strict"],
                       cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "version check=consistent" in r.stdout
    assert "DIFF" not in r.stdout


# ── workflows 与 package.json ───────────────────────────────────

def _load_yaml(path: Path):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_contract_golden_workflow_has_required_jobs_and_matrix():
    data = _load_yaml(ROOT / ".github" / "workflows" / "contract-golden.yml")
    jobs = data["jobs"]
    assert "contract-replay" in jobs
    replay = jobs["contract-replay"]
    assert replay["strategy"]["matrix"]["os"] == ["ubuntu-latest", "windows-latest"]
    text = json.dumps(replay)
    assert "pytest -q" in text
    assert "tools/golden_openai/replay.py" in text
    assert "tools/golden_anthropic/replay_golden.py" in text
    assert "scripts/check_doc_refs.py" in text
    assert "scripts/export_platform_capabilities.py --check" in text
    assert "contract-selfcheck" in jobs


def test_build_release_has_contract_job_and_build_needs_contract():
    data = _load_yaml(ROOT / ".github" / "workflows" / "build-release.yml")
    jobs = data["jobs"]
    assert "contract" in jobs
    assert jobs["build"]["needs"] == "contract"
    contract_text = json.dumps(jobs["contract"])
    assert "pytest -q" in contract_text
    assert "tools/golden_openai/replay.py" in contract_text
    assert "tools/golden_anthropic/replay_golden.py" in contract_text
    assert "scripts/check_doc_refs.py" in contract_text
    # 现有 build 行为保持不变（仍是 windows-latest + 根 spec + SignPath 步骤）
    build = jobs["build"]
    assert build["runs-on"] == "windows-latest"
    build_text = json.dumps(build)
    assert "webai2api.spec" in build_text
    assert "signpath/github-action-submit-signing-request@v2" in build_text


def test_package_files_exclude_bin_and_expand_root():
    plugin_pkg = json.loads((ROOT / "plugin" / "package.json").read_text(encoding="utf-8"))
    assert "bin" not in plugin_pkg["files"]
    assert {"index.mjs", "src", "assets", "README.md"} <= set(plugin_pkg["files"])
    root_pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    files = root_pkg["files"]
    assert "plugin" not in files  # 不能整目录带上 plugin/bin
    assert not any(f.rstrip("/") == "plugin/bin" or f.startswith("plugin/bin") for f in files)
    # 显式展开且保留 plugin 源码
    assert "plugin/index.mjs" in files
    assert "plugin/src" in files
    assert "plugin/package.json" in files
    for entry in files:
        assert (ROOT / entry).exists(), f"根 package.json files 项不存在: {entry}"
