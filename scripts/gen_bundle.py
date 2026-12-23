#!/usr/bin/env python3
"""为 zip 或目录生成 ``bundle.json`` 全量文件清单（设计书 §6.3 / §10.3 / P7）。

归档根契约：每个包在 ``archive_root`` 下写 ``bundle.json``，``files`` 列**全量**
条目（不只 exe；只列 exe 会让替换 ``_internal/*.dll`` 的本地篡改通过校验）。
``archive_root`` 由清单声明，不能由 kind 推断：桌面包包裹（``archive_root`` 非空），
sidecar 一律平铺（``archive_root=""``）。

用法::

    .venv-p0/Scripts/python.exe scripts/gen_bundle.py --zip dist/webai2api-sidecar-0.1.55-win64.zip
    .venv-p0/Scripts/python.exe scripts/gen_bundle.py --dir dist/webai2api --archive-root webai2api
    .venv-p0/Scripts/python.exe scripts/gen_bundle.py --zip pkg.zip --verify   # 只校验，不写

``bundle.json`` 形状::

    {
      "schema_version": 1,
      "archive_root": "webai2api" | "",
      "bin_name": "webai2api.exe",
      "exec_relpath": "webai2api/webai2api.exe",   # 相对 zip 根
      "file_count": 682,
      "files": {"_internal/base_library.zip": {"sha256": "...", "size": 123}, ...}
    }

纯标准库 + 流式 sha256；不联网、不碰数据库；写 zip 时保留条目顺序并用
``ZIP_DEFLATED``；跳过已存在的 ``bundle.json`` 自身。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
BUNDLE_NAME = "bundle.json"
BIN_NAMES = ("webai2api.exe", "webai2api")


def stream_sha256(stream) -> tuple[str, int]:
    """流式计算 sha256 与字节数。"""
    h = hashlib.sha256()
    total = 0
    while True:
        chunk = stream.read(1024 * 1024)
        if not chunk:
            break
        h.update(chunk)
        total += len(chunk)
    return h.hexdigest(), total


def _is_safe_name(name: str) -> bool:
    """拒绝绝对路径、盘符、``..`` 片段与反斜杠（归档路径穿越面）。"""
    if not isinstance(name, str) or not name or len(name) > 1024:
        return False
    if any(c in name for c in ("\\", ":")) or any(ord(c) < 32 or ord(c) == 127 for c in name):
        return False
    return all(part and part not in (".", "..") and not part.endswith((".", " "))
               and not re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", part, re.I)
               for part in name.split("/"))


def _validate_zip_entries(zf: zipfile.ZipFile) -> None:
    seen: set[str] = set()
    files: set[str] = set()
    names: list[str] = []
    for info in zf.infolist():
        name = info.filename.rstrip("/") if info.is_dir() else info.filename
        folded = name.casefold()
        if info.orig_filename != info.filename or not _is_safe_name(name) or folded in seen:
            raise ValueError(f"zip 条目路径不安全或重复: {info.orig_filename!r}")
        if _is_link_entry(info) or info.flag_bits & 1 or info.compress_type not in (0, 8):
            raise ValueError(f"zip 条目非常规文件（符号/硬链接等）或不支持: {info.filename!r}")
        seen.add(folded)
        names.append(folded)
        if not info.is_dir():
            files.add(folded)
    for name in names:
        parts = name.split("/")
        if any("/".join(parts[:i]) in files for i in range(1, len(parts))):
            raise ValueError(f"zip 文件/目录冲突: {name}")


# Unix 文件类型位（external_attr 高 16 位）。链接条目不进清单：
# 归档校验基于内容 hash，链接目标一旦被替换/删除，校验结果即失真。
# 审计复核：只判「类型位 ∈ {symlink, hardlink}」会漏检——掩码 0o170000 会把
# 未定义高位（如 0o300000）抹成 0 而放行。这里改为白名单：仅接受常规文件
# （S_IFREG）与目录（S_IFDIR，按名以 "/" 结尾另行过滤），类型位之外的
# 模式字高位（bit 16/17）或超过 18 位 unix 模式上限的 external_attr 一律拒绝。
_S_IFREG = 0o100000
_S_IFDIR = 0o040000
_S_IFLNK = 0o120000
_S_IFHRLINK = 0o10000  # zip 硬链接条目的非标准类型位约定
_S_IFMT_MASK = 0o170000
_MODE_UNDEFINED_BITS = 0o600000  # 模式字内类型位之外的 bit 16/17
_UNIX_MODE_MAX = 0o777777        # 18 位 unix 模式上限


def _entry_link_mode(info: zipfile.ZipInfo) -> int:
    """条目 unix 模式类型位（external_attr >> 16 & 0o170000）。"""
    return (info.external_attr >> 16) & _S_IFMT_MASK


def _is_link_entry(info: zipfile.ZipInfo) -> bool:
    """条目是否为非常规文件条目（符号/硬链接/FIFO/socket/未定义模式位）。

    仅放行常规文件（S_IFREG）与目录（S_IFDIR）；类型位之外的模式字高位
    （bit 16/17）或超过 18 位 unix 模式上限的 external_attr 视为异常拒绝，
    防掩码后漏检链接类条目。
    """
    raw = info.external_attr >> 16
    if raw > _UNIX_MODE_MAX or (raw & _MODE_UNDEFINED_BITS):
        return True
    mode = raw & _S_IFMT_MASK
    return mode not in (0, _S_IFREG, _S_IFDIR)



def _find_bin(files: dict[str, dict[str, Any]], archive_root: str) -> tuple[str, str]:
    """返回 (exec_relpath, bin_name)；找不到返回 ("", "")。"""
    prefix = f"{archive_root}/" if archive_root else ""
    for b in BIN_NAMES:
        cand = prefix + b
        if cand in files:
            return cand, b
    for rel in files:
        for b in BIN_NAMES:
            if rel.endswith("/" + b) or rel == b:
                return rel, b
    return "", ""


def build_bundle_from_zip(zip_path: Path, *, archive_root: str | None = None,
                          bin_name: str = "") -> dict[str, Any]:
    """读取 zip 生成 bundle 清单（纯内存，不写盘）。"""
    files: dict[str, dict[str, Any]] = {}
    with zipfile.ZipFile(zip_path) as zf:
        _validate_zip_entries(zf)
        for info in zf.infolist():
            name = info.filename
            if name.endswith("/"):
                continue
            if _is_link_entry(info):
                raise ValueError(f"zip 条目非常规文件（符号/硬链接等），拒绝: {name!r}")
            if name == BUNDLE_NAME or name.endswith("/" + BUNDLE_NAME):
                continue
            if not _is_safe_name(name):
                raise ValueError(f"zip 条目路径不安全: {name!r}")
            with zf.open(info) as fh:
                digest, size = stream_sha256(fh)
            files[name] = {"sha256": digest, "size": size}
    if archive_root is None:
        # 由内容推断顶层包裹（仅当所有条目同前缀且前缀下直接是 bin 时）
        roots = {n.split("/", 1)[0] for n in files if "/" in n}
        top_flat = any("/" not in n for n in files)
        if len(roots) == 1 and not top_flat:
            archive_root = next(iter(roots))
        else:
            archive_root = ""
    if archive_root and not _is_safe_name(archive_root):
        raise ValueError("unsafe archive_root")
    if archive_root and any(not name.startswith(archive_root + "/") for name in files):
        raise ValueError("file outside archive_root")
    exec_relpath, found_bin = _find_bin(files, archive_root)
    if bin_name and found_bin and bin_name != found_bin:
        raise ValueError(f"bin_name 不一致: 期望 {bin_name}，实际 {found_bin}")
    return {
        "schema_version": SCHEMA_VERSION,
        "archive_root": archive_root,
        "bin_name": found_bin or bin_name,
        "exec_relpath": exec_relpath,
        "file_count": len(files),
        "files": dict(sorted(files.items())),
    }


def build_bundle_from_dir(root: Path, *, archive_root: str = "") -> dict[str, Any]:
    """扫描目录生成 bundle 清单（纯内存，不写盘）。"""
    root = Path(root)
    files: dict[str, dict[str, Any]] = {}
    if archive_root and not _is_safe_name(archive_root):
        raise ValueError("unsafe archive_root")
    seen: set[str] = set()
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or (path.is_file() and path.stat().st_nlink != 1):
            raise ValueError(f"directory contains link: {path}")
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if not _is_safe_name(rel) or rel.casefold() in seen:
            raise ValueError(f"unsafe/duplicate directory entry: {rel}")
        seen.add(rel.casefold())
        if rel == BUNDLE_NAME:
            continue
        with path.open("rb") as fh:
            digest, size = stream_sha256(fh)
        name = f"{archive_root}/{rel}" if archive_root else rel
        files[name] = {"sha256": digest, "size": size}
    exec_relpath, found_bin = _find_bin(files, archive_root)
    return {
        "schema_version": SCHEMA_VERSION,
        "archive_root": archive_root,
        "bin_name": found_bin,
        "exec_relpath": exec_relpath,
        "file_count": len(files),
        "files": dict(sorted(files.items())),
    }


def write_bundle_into_zip(zip_path: Path, bundle: dict[str, Any],
                          *, archive_root: str = "") -> Path:
    """把 ``bundle.json`` 写进 zip（保留原条目，重写 zip 原子替换）。"""
    zip_path = Path(zip_path)
    entry_name = f"{archive_root}/{BUNDLE_NAME}" if archive_root else BUNDLE_NAME
    payload = (json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp = zip_path.with_name(zip_path.name + ".tmp")
    with zipfile.ZipFile(zip_path) as src, zipfile.ZipFile(
        tmp, "w", compression=zipfile.ZIP_DEFLATED
    ) as dst:
        for info in src.infolist():
            if info.filename == entry_name:
                continue
            data = src.read(info.filename)
            dst.writestr(info, data)
        dst.writestr(entry_name, payload)
    last_error: PermissionError | None = None
    for attempt in range(3):
        try:
            os.replace(tmp, zip_path)
            break
        except PermissionError as exc:
            last_error = exc
            if attempt == 2:
                raise
            time.sleep(0.02 * (attempt + 1))
    if last_error is not None and not zip_path.exists():
        raise last_error
    return zip_path


def verify_zip_bundle(zip_path: Path, bundle: dict[str, Any],
                      *, bundle_entry: str = "") -> tuple[bool, list[str]]:
    """按给定 ``bundle`` 清单校验 zip 全量文件 hash（供 verify_zip 与
    stage_release 复用；``bundle_entry`` 为包内 bundle.json 条目名（可空）。"""
    problems: list[str] = []
    with zipfile.ZipFile(zip_path) as zf:
        try:
            _validate_zip_entries(zf)
        except ValueError as exc:
            return False, [str(exc)]
        names = set(zf.namelist())
        for info in zf.infolist():
            if _is_link_entry(info):
                problems.append(f"zip 条目非常规文件（符号/硬链接等），拒绝: {info.filename!r}")
        # 目录条目（以 "/" 结尾）不参与「未声明文件」判定：目录不是文件，
        # 清单只声明文件，把目录项算进 extra 会让带目录结构的 zip 恒 verify=failed。
        file_names = {n for n in names if not n.endswith("/")}
        files = bundle.get("files")
        if not isinstance(files, dict):
            return False, ["bundle.files 不是对象"]
        if bundle.get("schema_version") != 1 or bundle.get("file_count") != len(files):
            problems.append("invalid bundle schema/file_count")
        for rel, meta in files.items():
            if not _is_safe_name(rel) or not isinstance(meta, dict):
                problems.append(f"unsafe bundle file: {rel}")
                continue
            if rel not in file_names:
                problems.append(f"清单文件不存在: {rel}")
                continue
            with zf.open(rel) as fh:
                digest, size = stream_sha256(fh)
            if digest != meta.get("sha256"):
                problems.append(f"sha256 不一致: {rel}")
            if size != meta.get("size"):
                problems.append(f"size 不一致: {rel}")
        expected = set(files) | ({bundle_entry} if bundle_entry else set())
        extra = sorted(file_names - expected)
        if extra:
            problems.append(f"zip 中多出未在清单声明的文件: {extra[:5]}")
    return not problems, problems


def verify_zip(zip_path: Path) -> tuple[bool, list[str]]:
    """校验 zip 内 ``bundle.json`` 与全部文件 hash 一致。"""
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        bundle_entries = [n for n in names if n == BUNDLE_NAME or n.endswith("/" + BUNDLE_NAME)]
        if len(bundle_entries) != 1:
            return False, ["missing or ambiguous bundle.json"]
        bundle = json.loads(zf.read(bundle_entries[0]).decode("utf-8"))
        if not isinstance(bundle, dict):
            return False, ["bundle.json 不是对象"]
    return verify_zip_bundle(zip_path, bundle, bundle_entry=bundle_entries[0])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="为 zip/目录生成 bundle.json 全量文件清单")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--zip", help="目标 zip（就地写入 bundle.json）")
    src.add_argument("--dir", help="目标目录（写入 <dir>/bundle.json）")
    ap.add_argument("--archive-root", default=None,
                    help="归档根（zip 内前缀）；sidecar 平铺传空串")
    ap.add_argument("--bin-name", default="", help="可执行文件名（默认自动探测）")
    ap.add_argument("--verify", action="store_true", help="只校验已有 bundle.json")
    ap.add_argument("--json", action="store_true", help="stdout 输出完整清单")
    args = ap.parse_args(argv)

    if args.zip:
        zp = Path(args.zip)
        if not zp.is_absolute():
            zp = Path.cwd() / zp
        if args.verify:
            ok, problems = verify_zip(zp)
            for p in problems:
                print(f"FAIL {p}", file=sys.stderr)
            print(f"bundle verify={'ok' if ok else 'failed'} zip={zp.name} problems={len(problems)}")
            return 0 if ok else 1
        root = "" if args.archive_root is None else args.archive_root
        if args.archive_root is None:
            # 未指定时按内容推断（仅用于写入后 verify；正式调用必须显式给）
            probe = build_bundle_from_zip(zp, archive_root=None, bin_name=args.bin_name)
            root = probe.get("archive_root", "")
        bundle = build_bundle_from_zip(zp, archive_root=root, bin_name=args.bin_name)
        write_bundle_into_zip(zp, bundle, archive_root=root)
        ok, problems = verify_zip(zp)
        print(f"bundle written zip={zp.name} files={bundle['file_count']} "
              f"archive_root={root!r} verify={'ok' if ok else 'failed'}")
        if not ok:
            for p in problems:
                print(f"FAIL {p}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    d = Path(args.dir)
    if not d.is_absolute():
        d = Path.cwd() / d
    target = d / BUNDLE_NAME
    if args.verify:
        if not target.exists():
            print(f"FAIL missing {target}", file=sys.stderr)
            return 1
        bundle = json.loads(target.read_text(encoding="utf-8"))
        problems = []
        root = str(bundle.get("archive_root") or "")
        try:
            actual = build_bundle_from_dir(d, archive_root=root)
            if actual != bundle:
                problems.append("directory full file set / hash / size / layout mismatch")
        except ValueError as exc:
            problems.append(str(exc))
        print(f"bundle verify={'ok' if not problems else 'failed'} dir={d.name} "
              f"problems={len(problems)}")
        return 0 if not problems else 1
    root = "" if args.archive_root is None else args.archive_root
    bundle = build_bundle_from_dir(d, archive_root=root)
    target.write_text(
        json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"bundle written dir={d.name} files={bundle['file_count']} "
          f"archive_root={root!r}")
    if args.json:
        print(json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
