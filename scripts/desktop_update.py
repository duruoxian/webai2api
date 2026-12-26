"""Offline Windows desktop update. No server initialization or account access."""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from contextlib import contextmanager

from scripts.gen_bundle import build_bundle_from_dir

EXE = "webai2api.exe"
MANIFEST = "bundle.json"
RUNTIME = "_internal"
PARTS = (EXE, RUNTIME, "使用说明.txt", "update-desktop.cmd", MANIFEST)
ROOT = "webai2api"
TITLE = "webai2api 桌面版离线更新"


class UpdateError(Exception):
    """A short explanation suitable for the user."""


def require(ok, message):
    if not ok:
        raise UpdateError(message)


def regular(path: Path):
    st = path.lstat()
    require(not (getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            and (stat.S_ISDIR(st.st_mode) or (stat.S_ISREG(st.st_mode) and st.st_nlink == 1)),
            "检测到链接、重定向或特殊文件，已停止更新。")


def check_tree(path: Path):
    regular(path)
    if path.is_dir():
        for child in path.iterdir():
            check_tree(child)


def desktop(path: Path):
    require(path.is_absolute() and not path.drive.startswith("\\\\")
            and path.parent != path, "请选择本机磁盘上的桌面版目录。")
    for parent in (*reversed(path.parents), path):
        regular(parent)
    canonical = path.resolve(strict=True)
    require(not {"magpie", "local-plugins", "sidecar", "plugin", "data"}.intersection(
        part.casefold() for part in canonical.parts), "不能选择插件、服务或数据目录。")
    require((canonical / EXE).is_file() and (canonical / RUNTIME).is_dir(),
            "请选择同时含有 webai2api.exe 和 _internal 的桌面版目录。")
    for name in PARTS:
        p = canonical / name
        if os.path.lexists(p):
            check_tree(p)
            require(p.is_dir() == (name == RUNTIME), "程序路径类型冲突。")
    return canonical


def check_old(target: Path):
    if os.path.lexists(target / "data"):
        regular(target / "data")
        require((target / "data").is_dir(), "旧版数据路径异常。")
    manifest = target / MANIFEST
    if manifest.exists():
        try:
            metadata = json.loads(manifest.read_bytes())
        except (ValueError, UnicodeError):
            metadata = {}
        if isinstance(metadata, dict) and "archive_root" in metadata:
            require(metadata["archive_root"] == ROOT, "目标清单属于插件服务或其他软件。")
    require((target / RUNTIME / "webai2api/web/index.html").is_file(),
            "旧程序缺少桌面面板，无法确认安装目录。")


@contextmanager
def idle(target: Path):
    """Respect the application's existing single-instance lock without creating data."""
    lock = target / "data/webai2api.lock"
    handle = None
    try:
        if os.path.lexists(lock):
            regular(lock)
            handle = lock.open("r+b")
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Loaded Windows executables do not allow a write handle. Never truncate.
        with (target / EXE).open("r+b"):
            pass
    except OSError as exc:
        if handle:
            handle.close()
        raise UpdateError("旧程序仍在运行或目录不可写。请从托盘退出后重试。") from exc
    try:
        yield
    finally:
        if handle:
            handle.close()


def validate(folder: Path, expected: bytes):
    require((folder / MANIFEST).read_bytes() == expected
            and build_bundle_from_dir(folder, archive_root=ROOT) == json.loads(expected),
            "新包校验失败。请把可信的完整桌面 ZIP 解压到空文件夹，先不要启动新版。")


def move(src: Path, dest: Path):
    require(not os.path.lexists(dest), "安装期间目录发生变化，已停止。")
    src.rename(dest)


def install(source: Path, target: Path) -> Path:
    source, target = desktop(source), desktop(target)
    require(source != target and source not in target.parents and target not in source.parents,
            "新旧目录不能相同或相互包含。请将新版另行解压。")
    require({p.name for p in source.iterdir()} == set(PARTS)
            and (source / RUNTIME / "webai2api/web/index.html").is_file(),
            "请从完整解压且尚未运行的新版桌面包进行更新。")
    check_old(target)
    expected = (source / MANIFEST).read_bytes()
    validate(source, expected)
    with idle(target), tempfile.TemporaryDirectory(dir=target, prefix=".stage-",
                                                  delete=False) as work:
        stage = Path(work)
        history = []
        keep = False
        try:
            for name in PARTS:
                if name == RUNTIME:
                    shutil.copytree(source / name, stage / name, symlinks=True)
                else:
                    shutil.copyfile(source / name, stage / name, follow_symlinks=False)
            check_tree(stage)
            validate(stage, expected)
            backup = Path(tempfile.mkdtemp(prefix="backup-", dir=target))
            # The executable leaves first and returns last. No mixed version can start.
            try:
                for name in PARTS:
                    if (target / name).exists():
                        move(target / name, backup / name)
                        history.append((backup / name, target / name))
                for name in reversed(PARTS):
                    move(stage / name, target / name)
                    history.append((target / name, stage / name))
            except BaseException as exc:
                try:
                    for path, original in reversed(history):
                        move(path, original)
                except BaseException as recovery:
                    keep = True
                    raise UpdateError(f"回退受阻。请勿启动，保留安装目录及以下备份和暂存目录：\n"
                                      f"{backup}\n{stage}") from recovery
                raise UpdateError("切换未完成，原程序已恢复。请确认程序已退出且目录可写。") from exc
            return backup
        finally:
            if not keep:
                shutil.rmtree(stage, ignore_errors=True)


def choose():
    """Use Windows' file picker without bundling a GUI runtime or invoking PowerShell."""
    from ctypes import wintypes as w

    class OpenFileName(ctypes.Structure):
        _fields_ = [
            ("size", w.DWORD), ("owner", w.HWND), ("instance", w.HINSTANCE),
            ("filter", w.LPCWSTR), ("custom", w.LPWSTR), ("maxcustom", w.DWORD),
            ("index", w.DWORD), ("file", w.LPWSTR), ("maxfile", w.DWORD),
            ("filename", w.LPWSTR), ("maxlength", w.DWORD), ("dir", w.LPCWSTR),
            ("title", w.LPCWSTR), ("flags", w.DWORD), ("offset", w.WORD),
            ("extension", w.WORD), ("default", w.LPCWSTR), ("data", w.LPARAM),
            ("hook", w.LPVOID), ("template", w.LPCWSTR), ("reserved", w.LPVOID),
            ("unused", w.DWORD), ("more", w.DWORD),
        ]

    buffer = ctypes.create_unicode_buffer(32768)
    request = OpenFileName()
    request.size = ctypes.sizeof(request)
    request.filter = "旧版桌面程序\0webai2api.exe\0\0"
    request.file = ctypes.cast(buffer, w.LPWSTR)
    request.maxfile = len(buffer)
    request.title = "请选择旧桌面版目录中的 webai2api.exe"
    request.flags = 0x1000 | 0x800 | 0x08 | 0x04  # existing file/path, no chdir, hide read-only
    dialog = ctypes.windll.comdlg32
    if not dialog.GetOpenFileNameW(ctypes.byref(request)):
        require(not dialog.CommDlgExtendedError(), "无法打开文件选择窗口。")
        return None
    selected = Path(buffer.value)
    require(selected.name.casefold() == EXE, "请选择 webai2api.exe。")
    return selected.parent


def main() -> int:
    box = ctypes.windll.user32.MessageBoxW
    try:
        target = choose()
        if target is None:
            return 0
        prompt = (f"更新以下旧版安装？\n{target}\n\n请先从系统托盘退出旧版。"
                  "\n仅更换程序、启动脚本、清单和说明，旧程序将备份在原目录。"
                  "\n不会迁移或备份 data，请另行保管数据备份。")
        if box(None, prompt, TITLE, 0x124) != 6:  # yes/no, default no
            return 0
        backup = install(Path(sys.executable).parent, target)
    except Exception as exc:
        message = str(exc) if isinstance(exc, UpdateError) else "更新未完成。请检查解压目录、空间和文件权限。"
        box(None, message, TITLE, 0x10)
        return 1
    box(None, f"已更新，可从原目录启动。\n旧程序备份：\n{backup}", TITLE, 0x40)
    return 0
