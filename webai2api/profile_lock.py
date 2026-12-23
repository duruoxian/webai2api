"""Per-data-directory account profile exclusion for login and Qwen relay.

A live owner is never stolen, even if its heartbeat is stale. Cleanup may
reclaim a confirmed dead owner. Partial records fail closed while fresh.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from .paths import ensure_private_dir, is_link_or_junction, user_data_dir, write_private_text

HEARTBEAT_S = 15.0
STALE_S = 180.0
ROLES = ("login", "relay")
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_RESERVED = {"_session", "con", "prn", "aux", "nul"} | {
    f"{prefix}{n}" for prefix in ("com", "lpt") for n in range(1, 10)
}


def valid_account_id(account_id: str) -> bool:
    value = str(account_id or "")
    return bool(_SAFE_ID.fullmatch(value) and value.lower() not in _RESERVED)


def pid_alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel.CloseHandle.restype = wintypes.BOOL
            handle = kernel.OpenProcess(0x00100000, False, pid)
            if not handle:
                return ctypes.get_last_error() != 87
            try:
                return kernel.WaitForSingleObject(handle, 0) != 0
            finally:
                kernel.CloseHandle(handle)
        except Exception:
            return True  # Cannot prove exit: never steal the profile.
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True


def locks_root() -> Path:
    root = Path(user_data_dir()).resolve() / "browser_profiles"
    if is_link_or_junction(root):
        raise ValueError("profile directory is a link")
    return root


def lock_path(account_id: str) -> Path:
    if not valid_account_id(account_id):
        raise ValueError("invalid account id")
    path = locks_root() / f"{account_id}.lock"
    if is_link_or_junction(path):
        raise ValueError("profile lock is a link")
    return path


def read_record(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(record, dict) or record.get("role") not in ROLES
                or int(record.get("pid") or 0) <= 0
                or float(record.get("ts") or 0) <= 0):
            return {}
        return record
    except (OSError, ValueError, TypeError):
        return {}


def _state(path: Path, record: dict, stale_s: float, *, reclaim_dead=False) -> str:
    if not path.exists():
        return "free"
    if not record:
        try:
            age = time.time() - path.stat().st_mtime
        except OSError:
            return "corrupt"
        return "stale" if age > stale_s * 2 else "corrupt"
    alive = pid_alive(record["pid"])
    if alive:
        return "held"
    if reclaim_dead or time.time() - float(record["ts"]) > stale_s:
        return "stale"
    return "held"


def probe(account_id: str, role: str = "", *, stale_s: float = STALE_S, **_kwargs) -> dict:
    path = lock_path(account_id)
    holder = read_record(path)
    state = _state(path, holder, stale_s)
    return {"busy": state in ("held", "corrupt"), "state": state,
            "holder": holder, "role": role, "path": str(path)}


class ProfileLock:
    def __init__(self, account_id: str, role: str, *, heartbeat_s: float = HEARTBEAT_S,
                 stale_s: float = STALE_S) -> None:
        if role not in ROLES:
            raise ValueError("invalid profile role")
        self.account_id, self.role = account_id, role
        self.path = lock_path(account_id)
        self.heartbeat_s, self.stale_s = max(0.01, heartbeat_s), max(0.0, stale_s)
        self._owner = uuid.uuid4().hex
        self._held = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._mutex = threading.RLock()

    @property
    def held(self) -> bool:
        return self._held

    def holder(self) -> dict:
        return read_record(self.path)

    def probe(self) -> dict:
        return probe(self.account_id, self.role, stale_s=self.stale_s)

    def _record(self) -> dict:
        return {"role": self.role, "pid": os.getpid(), "ts": time.time(), "owner": self._owner}

    def _owns(self, record: dict) -> bool:
        return (record.get("owner") == self._owner and record.get("pid") == os.getpid()
                and record.get("role") == self.role)

    def acquire(self, timeout: float = 0.0, *, reclaim_dead: bool = False) -> bool:
        with self._mutex:
            if self._held:
                return self._owns(self.holder())
            deadline = time.monotonic() + max(0.0, timeout)
            while True:
                if self._try_acquire(reclaim_dead):
                    self._held = True
                    self._stop.clear()
                    self._thread = threading.Thread(target=self._heartbeat_loop, daemon=True,
                                                    name=f"profile-lock-{self.account_id}")
                    self._thread.start()
                    return True
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.05)

    def _try_acquire(self, reclaim_dead: bool) -> bool:
        # A common gate serializes creation and takeover, not just takeover.
        ensure_private_dir(self.path.parent)
        gate = self.path.with_name(self.path.name + ".takeover")
        if is_link_or_junction(gate):
            return False
        try:
            fd = os.open(gate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError:
            return False  # An abandoned gate requires explicit/manual inspection.
        try:
            state = _state(self.path, self.holder(), self.stale_s, reclaim_dead=reclaim_dead)
            if state not in ("free", "stale"):
                return False
            write_private_text(self.path, json.dumps(self._record()))
            return True
        finally:
            os.close(fd)
            gate.unlink(missing_ok=True)

    def heartbeat(self) -> bool:
        with self._mutex:
            if not self._held or not self._owns(self.holder()):
                self._held = False
                return False
            write_private_text(self.path, json.dumps(self._record()))
            return True

    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(self.heartbeat_s):
            try:
                if not self.heartbeat():
                    return
            except (OSError, ValueError):
                return

    def release(self) -> bool:
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        with self._mutex:
            if not self._held:
                return False
            self._held = False
            if not self._owns(self.holder()):
                return False
            self.path.unlink(missing_ok=True)
            return True

    def __enter__(self):
        if not self.acquire():
            raise RuntimeError("account profile is busy")
        return self

    def __exit__(self, *_args):
        self.release()
