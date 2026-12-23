"""进程树管理平台层（设计书 §6.2）。

- POSIX：子进程统一 ``start_new_session=True``，收尾用 ``os.killpg(pgid, sig)``；
- Windows：``taskkill /PID <pid> /T /F``（``CREATE_NO_WINDOW``）。

接口：
- ``spawn_kwargs()``            子进程启动参数（POSIX 新会话 / Windows 无窗口）
- ``terminate_tree(pid, timeout)`` 终止进程树，返回 ``{"ok", "method", "pid"}``
- ``kill_tree(pid)``            强制终止
- ``is_alive(pid)``             进程是否存活
- ``descendants(pid)``          后代 pid 列表（Linux /proc、macOS ps、Windows tasklist 简化）
- ``is_available()``            当前平台是否有实现（三平台骨架均可用）

所有函数对不存在的 pid 返回空/False，不抛异常。
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
from typing import Any

from .capabilities import platform_backend

_CREATE_NO_WINDOW = 0x08000000


def is_available() -> bool:
    return platform_backend() in ("win32", "darwin", "linux")


def capabilities() -> dict[str, Any]:
    backend = platform_backend()
    return {
        "platform_backend": backend,
        "available": is_available(),
        "mechanism": {
            "win32": "taskkill /T /F + CREATE_NO_WINDOW",
            "darwin": "posix start_new_session + os.killpg (ps 列后代)",
            "linux": "posix start_new_session + os.killpg (/proc 列后代)",
        }[backend],
    }


def spawn_kwargs(*, new_session: bool = True) -> dict[str, Any]:
    """``subprocess.Popen`` 的平台启动参数。

    POSIX：``start_new_session=True`` 让子进程成为新进程组组长，收尾可 ``killpg``；
    Windows：``creationflags=CREATE_NO_WINDOW`` 避免弹黑框（不改变进程组语义）。
    """
    backend = platform_backend()
    if backend == "win32":
        return {"creationflags": _CREATE_NO_WINDOW}
    kwargs: dict[str, Any] = {}
    if new_session:
        kwargs["start_new_session"] = True
    return kwargs


def popen(cmd: list[str], **kwargs: Any) -> subprocess.Popen:
    """带平台参数的 ``subprocess.Popen``（新会话/无窗口）。"""
    merged = spawn_kwargs()
    merged.update(kwargs)
    return subprocess.Popen(cmd, **merged)


def _win_taskkill(pid: int, *, force: bool = True, timeout: float = 8.0) -> bool:
    args = ["taskkill", "/PID", str(pid), "/T"]
    if force:
        args.append("/F")
    try:
        res = subprocess.run(
            args, capture_output=True, timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        return res.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _posix_signal_group(pid: int, sig: int) -> bool:
    """给进程组发信号（``os.killpg``）；失败再退回单 pid（子进程未必是新会话）。"""
    if not hasattr(os, "killpg") or not hasattr(os, "getpgid"):
        return False
    ok = False
    try:
        pgid = os.getpgid(pid)
        if pgid and pgid != os.getpgid(0):
            os.killpg(pgid, sig)  # POSIX 进程组清理
            ok = True
    except (ProcessLookupError, PermissionError, OSError):
        pass
    if not ok:
        try:
            os.kill(pid, sig)
            ok = True
        except (ProcessLookupError, PermissionError, OSError):
            pass
    return ok


def is_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {int(pid)}", "/NH"],
                capture_output=True, text=True, timeout=5,
                creationflags=_CREATE_NO_WINDOW,
            ).stdout or ""
            return str(int(pid)) in out
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def descendants(pid: int) -> list[int]:
    """返回 pid 的子孙进程列表（不含自身）。失败返回空列表。"""
    if not pid or pid <= 0:
        return []
    backend = platform_backend()
    try:
        if backend == "linux" and os.path.isdir("/proc"):
            return _linux_descendants(pid)
        if backend == "darwin":
            return _ps_descendants(pid)
        if backend == "win32":
            return _win_descendants(pid)
    except Exception:  # noqa: BLE001
        pass
    return []


def _linux_descendants(pid: int) -> list[int]:
    children: dict[int, list[int]] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            stat = open(f"/proc/{entry}/stat", encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        # comm 可能含空格/括号：从最后一个 ')' 之后拆分
        rest = stat.rsplit(")", 1)[-1].split()
        if len(rest) < 2:
            continue
        try:
            ppid = int(rest[1])
        except ValueError:
            continue
        children.setdefault(ppid, []).append(int(entry))
    out: list[int] = []
    stack = [pid]
    seen = {pid}
    while stack:
        cur = stack.pop()
        for child in children.get(cur, ()):
            if child not in seen:
                seen.add(child)
                out.append(child)
                stack.append(child)
    return out


def _ps_descendants(pid: int) -> list[int]:
    out = subprocess.run(
        ["ps", "-Ao", "pid=,ppid="], capture_output=True, text=True, timeout=5,
    ).stdout
    children: dict[int, list[int]] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            cp, pp = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        children.setdefault(pp, []).append(cp)
    result: list[int] = []
    stack = [pid]
    seen = {pid}
    while stack:
        cur = stack.pop()
        for child in children.get(cur, ()):
            if child not in seen:
                seen.add(child)
                result.append(child)
                stack.append(child)
    return result


def _win_descendants(pid: int) -> list[int]:
    # Windows 走 taskkill /T 递归终止；列后代用 PowerShell CIM 简化实现
    ps = (
        "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId "
        "| ConvertTo-Json -Compress"
    )
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True, text=True, timeout=8,
        creationflags=_CREATE_NO_WINDOW,
    ).stdout or "[]"
    import json

    try:
        rows = json.loads(out) if out.strip() else []
    except ValueError:
        return []
    if isinstance(rows, dict):
        rows = [rows]
    children: dict[int, list[int]] = {}
    for r in rows:
        try:
            children.setdefault(int(r.get("ParentProcessId")), []).append(
                int(r.get("ProcessId")))
        except (TypeError, ValueError):
            continue
    result: list[int] = []
    stack = [pid]
    seen = {pid}
    while stack:
        cur = stack.pop()
        for child in children.get(cur, ()):
            if child not in seen:
                seen.add(child)
                result.append(child)
                stack.append(child)
    return result


def terminate_tree(pid: int, *, timeout: float = 5.0, force: bool = False) -> dict[str, Any]:
    """终止 pid 及其子孙。

    POSIX：先 SIGTERM 进程组（``os.killpg``），等待后按需 SIGKILL；
    Windows：``taskkill /PID /T``（force=True 加 /F）。
    返回 ``{"ok": bool, "pid": int, "method": str}``，不抛异常。
    """
    if not pid or pid <= 0:
        return {"ok": False, "pid": int(pid or 0), "method": "noop"}
    backend = platform_backend()
    if backend == "win32":
        ok = _win_taskkill(int(pid), force=force, timeout=max(timeout, 1.0))
        if not force and not ok:
            ok = _win_taskkill(int(pid), force=True, timeout=max(timeout, 1.0))
        return {"ok": ok, "pid": int(pid), "method": "taskkill"}
    sig = getattr(signal, "SIGKILL", signal.SIGTERM) if force else signal.SIGTERM
    ok = _posix_signal_group(int(pid), int(sig))
    if not force:
        import time as _time

        waited = 0.0
        while waited < timeout and is_alive(pid):
            _time.sleep(0.1)
            waited += 0.1
        if is_alive(pid):
            _posix_signal_group(int(pid), int(getattr(signal, "SIGKILL", signal.SIGTERM)))
    return {"ok": ok, "pid": int(pid), "method": "killpg"}


def kill_tree(pid: int, *, timeout: float = 5.0) -> dict[str, Any]:
    """强制终止进程树（SIGKILL / taskkill /F）。"""
    return terminate_tree(pid, timeout=timeout, force=True)


__all__ = [
    "capabilities",
    "descendants",
    "is_alive",
    "is_available",
    "kill_tree",
    "popen",
    "spawn_kwargs",
    "terminate_tree",
]
