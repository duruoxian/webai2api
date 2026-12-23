"""内置浏览器登录管理：进程退出确认、精确账号清理与显式结果认领。"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from logging import Logger
from pathlib import Path

from .paths import is_link_or_junction, resource_path, user_data_dir, write_private_text
from .profile_lock import ProfileLock, pid_alive, probe, valid_account_id
from .store import Store

LOGIN_TTL = 30 * 60
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def _hidden_kwargs() -> dict:
    return {"creationflags": 0x08000000} if os.name == "nt" else {}


def _helper_kwargs() -> dict:
    if os.name != "nt":
        return {"start_new_session": True}
    return {"creationflags": 0x08000000 | 0x00000008 | 0x00000200, "close_fds": True}


def _state_dir() -> Path:
    d = user_data_dir() / "login_state"
    if is_link_or_junction(d):
        raise ValueError("login state directory is a link")
    d.mkdir(parents=True, exist_ok=True)
    return d


def state_path(acc_id: str) -> Path:
    if not valid_account_id(acc_id):
        raise ValueError("invalid account id")
    path = _state_dir() / f"{acc_id}.json"
    if is_link_or_junction(path):
        raise ValueError("login state file is a link")
    return path


def read_state(acc_id: str) -> dict:
    try:
        value = json.loads(state_path(acc_id).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {"status": "idle", "message": ""}
    except (OSError, ValueError, TypeError):
        return {"status": "idle", "message": ""}


def write_state(acc_id: str, status: str, message: str = "") -> None:
    write_private_text(state_path(acc_id), json.dumps({
        "account_id": acc_id, "updated_at": time.time(),
        "status": status, "message": message,
    }, ensure_ascii=False))


def _fresh_state(acc_id: str, state: dict) -> bool:
    # Old unbound success files must not silently become newly claimable accounts.
    if state.get("account_id") != acc_id:
        return False
    try:
        age = time.time() - float(state["updated_at"])
        return math.isfinite(age) and -30 <= age < LOGIN_TTL
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _cleanup_paths(acc_id: str) -> tuple[list[Path], list[Path]]:
    if not valid_account_id(acc_id):
        raise ValueError("invalid account id")
    root = Path(user_data_dir()).resolve()

    def checked(path: Path) -> Path:
        current = root
        for part in path.relative_to(root).parts:
            current = current / part
            if is_link_or_junction(current):
                raise ValueError("account cleanup path is a link")
        if path == root or not path.resolve().is_relative_to(root):
            raise ValueError("account cleanup path escapes data directory")
        return path

    profiles = checked(root / "browser_profiles")
    sessions = checked(profiles / "_session")
    login_root = checked(root / "login_state")
    relay_root = checked(root / "relay_state")
    directories = [checked(profiles / acc_id)]
    if sessions.exists():
        for candidate in sessions.iterdir():
            if re.fullmatch(re.escape(acc_id) + r"-[0-9a-f]{12}", candidate.name):
                directories.append(checked(candidate))
    files = [checked(login_root / f"{acc_id}{suffix}") for suffix in (".json", ".tmp", ".claimed")]
    files.append(checked(relay_root / f"{acc_id}.json"))
    checked(profiles / f"{acc_id}.lock")
    if checked(profiles / f"{acc_id}.lock.takeover").exists():
        raise ValueError("profile lock takeover is in progress")
    return directories, files


def _terminate_login_process(proc, timeout: float = 10.0) -> bool:
    """Only a locally tracked Popen tree may be terminated, never an id substring."""
    if proc.pid == os.getpid():
        return False
    try:
        if os.name == "nt":
            # Snapshot child ids before stopping the root; root exit alone is insufficient.
            ps = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId "
                  "| ConvertTo-Json -Compress")
            result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                                    capture_output=True, text=True, timeout=timeout,
                                    encoding="utf-8", errors="replace", **_hidden_kwargs())
            if result.returncode != 0:
                return False
            rows = json.loads(result.stdout or "[]")
            if isinstance(rows, dict):
                rows = [rows]
            targets = {int(proc.pid)}
            while True:
                children = {int(row["ProcessId"]) for row in rows
                            if int(row.get("ParentProcessId") or 0) in targets}
                if children <= targets:
                    break
                targets |= children
            result = subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                    capture_output=True, timeout=timeout, **_hidden_kwargs())
            if result.returncode != 0:
                return False
            proc.wait(timeout=timeout)
            return proc.poll() is not None and all(not pid_alive(pid) for pid in targets)
        import signal
        if os.getpgid(proc.pid) != proc.pid:
            return False
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=timeout)
        try:
            os.killpg(proc.pid, 0)
            return False
        except ProcessLookupError:
            return True
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired):
        return False


class LoginManager:
    def __init__(self, store: Store, registry, logger: Logger) -> None:
        self.store, self.registry, self.logger = store, registry, logger
        self._lock = threading.Lock()
        self._operation_lock = threading.RLock()
        self._procs: dict[str, subprocess.Popen] = {}
        self._unconfirmed_login_trees: set[str] = set()
        self._stopped_logins: set[str] = set()
        self._applied_success: set[str] = set()

    def state(self, acc_id: str) -> dict:
        st = read_state(acc_id)
        status = str(st.get("status") or "")
        if status in ("opening", "waiting"):
            with self._lock:
                proc = self._procs.get(acc_id)
            if proc is not None and proc.poll() is not None:
                write_state(acc_id, "error", "登录窗口已关闭，请重试")
                st, status = read_state(acc_id), "error"
        with self._lock:
            refresh = status == "success" and acc_id not in self._applied_success
            if refresh:
                self._applied_success.add(acc_id)
            elif status != "success":
                self._applied_success.discard(acc_id)
        if refresh:
            threading.Thread(target=self._refresh_async, daemon=True).start()
        # Only display fields leave this API, never arbitrary helper-file contents.
        message = "登录失败，请关闭登录窗口后重试" if status in ("error", "failed") else str(st.get("message") or "")[:200]
        return {"status": status or "idle", "message": message}

    def _refresh_async(self) -> None:
        try:
            if self.registry is not None:
                self.registry.refresh()
        except Exception as exc:
            self.logger.warning("登录后刷新账号池失败（%s）", type(exc).__name__)

    def _helper_cmd(self, acc_id: str) -> list[str]:
        if getattr(sys, "frozen", False):
            return [sys.executable, "--login", acc_id]
        return [sys.executable, str(resource_path("run.py")), "--login", acc_id]

    def _kill_leftover_browsers(self, acc_id: str) -> None:
        # Never enumerate/kill another host's helper by a bare --login/account id.
        if sys.platform == "win32":
            from .login_webview import _kill_webview_processes_for
            directories, _files = _cleanup_paths(acc_id)
            for directory in directories:
                if directory.exists() and not _kill_webview_processes_for(directory):
                    raise OSError("browser exit is unconfirmed")

    @staticmethod
    def _has_credentials(account: dict) -> bool:
        return any(str(account.get(key) or "").strip() for key in
                   ("auth_token", "cookie", "device_id", "settings_token"))

    def _ready_account(self, acc_id: str) -> bool:
        account = self.store.get_account(acc_id)
        return bool(account and (str(account.get("auth_token") or "").strip()
                                 or str(account.get("cookie") or "").strip()))

    def claim(self, acc_id: str) -> bool:
        if not valid_account_id(acc_id):
            return False
        with self._operation_lock:
            st = read_state(acc_id)
            if not (_fresh_state(acc_id, st) and st.get("status") == "success"
                    and self._ready_account(acc_id)):
                return False
            try:
                write_private_text(state_path(acc_id).with_suffix(".claimed"),
                                   json.dumps({"account_id": acc_id, "updated_at": st["updated_at"]}))
                return True
            except (OSError, ValueError):
                return False

    def is_pending(self, acc_id: str) -> bool:
        if not valid_account_id(acc_id):
            return False
        st = read_state(acc_id)
        if not _fresh_state(acc_id, st):
            return False
        if st.get("status") == "success":
            return self._ready_account(acc_id) and not state_path(acc_id).with_suffix(".claimed").exists()
        if st.get("status") not in ("opening", "waiting"):
            return False
        with self._lock:
            proc = self._procs.get(acc_id)
        return proc is None or proc.poll() is None

    def pending(self, platform: str) -> str:
        with self._operation_lock:
            for account in self.store.list_accounts(platform):
                aid = str(account.get("id") or "")
                if (str(account.get("provider") or "") == platform
                        and self.is_pending(aid) and read_state(aid).get("status") == "success"
                        and self.claim(aid)):
                    return aid
        return ""

    def active(self, platform: str) -> str:
        with self._lock:
            items = list(self._procs.items())
        for aid, proc in items:
            account = self.store.get_account_metadata(aid)
            if (proc.poll() is None and account and account.get("provider") == platform
                    and read_state(aid).get("status") in ("opening", "waiting")):
                return aid
        return ""

    def start(self, acc_id: str) -> dict:
        if not valid_account_id(acc_id):
            return {"ok": False, "error": "invalid account id"}
        with self._operation_lock:
            account = self.store.get_account_metadata(acc_id)
            if not account:
                return {"ok": False, "error": "账号不存在"}
            with self._lock:
                proc = self._procs.get(acc_id)
            if proc is not None and proc.poll() is None:
                return {"ok": False, "error": "该账号的登录窗口尚未退出"}
            if acc_id in self._unconfirmed_login_trees:
                return {"ok": False, "error": "登录窗口退出未确认，请稍后重试"}
            try:
                _cleanup_paths(acc_id)
                from .relay_control import stop_relay
                if not stop_relay(str(account.get("provider") or ""), acc_id, timeout=10.0, wait_exit=True):
                    return {"ok": False, "error": "该账号的中继未退出，请稍后重试"}
                if probe(acc_id, "login")["busy"]:
                    return {"ok": False, "error": "该账号的浏览器配置正被占用，请稍后重试"}
                # Detached old helpers without the new lock cannot safely be killed by id.
                if (proc is None and read_state(acc_id).get("status") in ("opening", "waiting")
                        and self.is_pending(acc_id)):
                    return {"ok": False, "error": "该账号正在登录中，请先关闭原登录窗口"}
                # Profile cleanup runs only inside the helper's acquired lock.
                self._stopped_logins.discard(acc_id)
                state_path(acc_id).with_suffix(".claimed").unlink(missing_ok=True)
                write_state(acc_id, "opening", "正在打开内置浏览器…")
                cmd, kwargs = self._helper_cmd(acc_id), _helper_kwargs()
                if kwargs.get("creationflags"):
                    try:
                        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                **{**kwargs, "creationflags": kwargs["creationflags"] | CREATE_BREAKAWAY_FROM_JOB})
                    except (OSError, ValueError):
                        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
                else:
                    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
            except Exception as exc:
                self.logger.warning("启动登录失败（%s）", type(exc).__name__)
                write_state(acc_id, "error", "启动内置浏览器失败，请稍后重试")
                return {"ok": False, "error": "启动内置浏览器失败，请稍后重试"}
            with self._lock:
                self._procs[acc_id] = proc
            self.logger.info("账号 %s 已启动登录助手（pid=%s）", acc_id, proc.pid)
            return {"ok": True}

    def _stop_login(self, acc_id: str, *, timeout: float = 10.0) -> bool:
        with self._lock:
            proc = self._procs.get(acc_id)
        if acc_id in self._unconfirmed_login_trees:
            return False
        if proc is None:
            return (acc_id in self._stopped_logins
                    or read_state(acc_id).get("status") not in ("opening", "waiting"))
        if proc.poll() is None and not _terminate_login_process(proc, timeout):
            self._unconfirmed_login_trees.add(acc_id)
            return False
        if proc.poll() is None:
            return False
        with self._lock:
            if self._procs.get(acc_id) is proc:
                self._procs.pop(acc_id, None)
        self._stopped_logins.add(acc_id)
        return True

    def delete_account(self, acc_id: str) -> dict:
        if not valid_account_id(acc_id):
            return {"ok": False, "error": "invalid account id"}
        with self._operation_lock:
            account = self.store.get_account_metadata(acc_id)
            if not account:
                return {"ok": True, "deleted": False}
            return self._purge_profile_state(acc_id, account, delete_row=True)

    def cancel(self, acc_id: str) -> dict:
        if not valid_account_id(acc_id):
            return {"ok": False, "error": "invalid account id"}
        with self._operation_lock:
            account = self.store.get_account(acc_id)
            if not account:
                return {"ok": True}
            # Neither a refresh/device-only account nor a saved successful profile
            # is an empty login placeholder. Cancellation must not delete it.
            status = read_state(acc_id).get("status")
            try:
                directories, _files = _cleanup_paths(acc_id)
            except (OSError, ValueError):
                return {"ok": False, "error": "账号登录态路径无法安全清理"}
            remove = (not self._has_credentials(account) and status != "success"
                      and not any(path.exists() for path in directories))
            result = self._purge_profile_state(acc_id, account, delete_row=remove,
                                              purge=remove, cancelled=status != "success")
            if not result.get("ok"):
                return result
            return {"ok": True, "removed": True} if remove else {"ok": True}

    def _purge_profile_state(self, acc_id: str, account: dict, *, delete_row: bool,
                             purge: bool = True, cancelled: bool = False) -> dict:
        try:
            _cleanup_paths(acc_id)
            if not self._stop_login(acc_id):
                return {"ok": False, "error": "登录窗口退出未确认，请关闭窗口后重试"}
            from .relay_control import stop_relay
            if not stop_relay(str(account.get("provider") or ""), acc_id, timeout=10.0, wait_exit=True):
                return {"ok": False, "error": "账号中继尚未退出，请稍后重试"}
            profile = ProfileLock(acc_id, "login")
            if not profile.acquire(reclaim_dead=True):
                return {"ok": False, "error": "账号浏览器配置仍被占用，请稍后重试"}
            try:
                directories, files = _cleanup_paths(acc_id)
                if purge:
                    self._kill_leftover_browsers(acc_id)
                    for path in directories:
                        if path.exists():
                            shutil.rmtree(path)
                    for path in files:
                        path.unlink(missing_ok=True)
                if delete_row:
                    self.store.delete_account(acc_id)
                elif cancelled:
                    write_state(acc_id, "error", "已取消登录")
            finally:
                profile.release()
        except Exception as exc:
            self.logger.warning("账号清理未完成（%s）", type(exc).__name__)
            return {"ok": False, "error": "账号登录态清理失败，请关闭登录窗口后重试"}
        if delete_row:
            self._applied_success.discard(acc_id)
            self._refresh_async()
        return {"ok": True, "deleted": delete_row}
