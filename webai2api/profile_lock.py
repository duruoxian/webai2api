"""同一 `browser_profiles/<acc_id>` 的跨进程独占锁（设计书 §7.5）。

为什么需要：WebView2 本身**不会**因为两个进程共用目录而报错——它会安静地
把一个新窗口挂到已有的浏览器进程上、复用旧 cookie（`login.py` 的
`_kill_leftover_browsers` docstring 记录过这个现象）。所以「登录窗口」与
「中继宿主」必须显式互斥。

规则（全部可被测试判定）：

- 锁文件 `data/browser_profiles/<acc_id>.lock`，内容 `{role,pid,ts}`，0600；
- 心跳 15s 重写 `ts`；`ts` 超过 180s 视为 stale；
- **活 pid 绝不抢占**：stale 但 pid 仍活着 → 按忙处理（心跳线程可能只是卡住）；
- 半截 JSON / 缺字段 → 按忙处理（唯一例外：文件 mtime 已超过 2×stale，
  说明写它的进程早就死了，这时才允许经 takeover 门接管，避免永久死锁）；
- 接管经 `<lock>.takeover` 的 O_EXCL 门仲裁，用 `os.replace` 原子换入，
  所以并发接管只有一个赢家；门文件自身 mtime 超过 180s 视为陈旧
  （持门进程已崩溃），清理后可重新接管，避免残留门永久死锁；
- release 只删自己写的记录（pid+role 匹配），绝不互删。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

from .paths import user_data_dir

HEARTBEAT_S = 15.0
STALE_S = 180.0
# `.takeover` 门自身的陈旧阈值：进程若在持门期间崩溃，残留门文件超过
# 180s 必须可被清理，否则该账号的锁将永久无法接管（死锁）。
TAKEOVER_STALE_S = 180.0
ROLES = ("login", "relay")
_SAFE_ACCOUNT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_RESERVED_IDS = {"_session", "con", "prn", "aux", "nul"} | {
    f"{prefix}{n}" for prefix in ("com", "lpt") for n in range(1, 10)
}


def valid_account_id(account_id: str) -> bool:
    """所有登录/锁/清理操作共用；保留目录与 Windows 设备名不得作账号。"""
    value = str(account_id or "")
    return bool(_SAFE_ACCOUNT_ID.fullmatch(value) and value.lower() not in _RESERVED_IDS)


def pid_alive(pid: int) -> bool:
    """进程存活判定（锁与中继生命周期共用）。

    不复用 `platform.procs.is_alive`：它在中文 Windows 上对**已退出**的 pid
    会因 tasklist 本地化输出解码失败而在读取线程抛异常，噪音会盖住真正的
    错误。这里 Windows 用 OpenProcess(SYNCHRONIZE)、POSIX 用 `kill(pid, 0)`。
    """
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            from ctypes import wintypes

            # HANDLE 为指针宽度，不能依赖 ctypes 默认的 32 位 int 声明。
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel.CloseHandle.restype = wintypes.BOOL
            handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
            if not handle:
                # 权限不足/探测失败不能当死亡而抢锁；无此 pid 才确定已退出。
                return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER
            try:
                # 已退出但 Popen 仍持句柄时 OpenProcess 依然成功；等待对象
                # 已置位才代表退出，不用 exit_code==259（合法退出码也可为 259）。
                return kernel.WaitForSingleObject(handle, 0) != 0  # WAIT_OBJECT_0
            finally:
                kernel.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return True  # 无法证明退出时 fail-closed
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def locks_root() -> Path:
    return Path(user_data_dir()) / "browser_profiles"


def lock_path(account_id: str) -> Path:
    if not valid_account_id(account_id):
        raise ValueError("invalid account id")
    return locks_root() / f"{account_id}.lock"


def _gate_path(path: Path) -> Path:
    return Path(str(path) + ".takeover")


def open_takeover_gate(gate: Path, stale_s: float = TAKEOVER_STALE_S):
    """O_EXCL 建 takeover 门；返回 fd，拿不到返回 None。

    门文件本身陈旧（mtime 超过 `stale_s`）说明上一个持门进程已崩溃，
    清理后重试一次，避免残留 `.takeover` 永久阻塞接管。
    """
    for _ in range(2):
        try:
            return os.open(gate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            try:
                age = time.time() - gate.stat().st_mtime
            except OSError:
                return None
            if age <= stale_s:
                return None  # 另一个进程正在接管
            try:
                gate.unlink()
            except OSError:
                return None
        except OSError:
            return None
    return None


def read_record(path: Path) -> dict:
    """读锁记录；任何异常都返回空 dict（调用方按忙处理）。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(raw, dict):
        return {}
    try:
        pid = int(raw.get("pid") or 0)
        ts = float(raw.get("ts") or 0.0)
    except (TypeError, ValueError):
        return {}
    role = str(raw.get("role") or "")
    if pid <= 0 or ts <= 0 or role not in ROLES:
        return {}
    return {"role": role, "pid": pid, "ts": ts}


def _write_record(path: Path, record: dict) -> None:
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _age(path: Path, now: float) -> float:
    try:
        return max(0.0, now - path.stat().st_mtime)
    except OSError:
        return 0.0


def _record_state(path: Path, record: dict, now: float, stale_s: float,
                  *, reclaim_dead: bool = False) -> str:
    """'free' | 'held' | 'stale' | 'corrupt'。"""
    if not path.exists():
        return "free"
    if not record:
        # 半截 JSON：按忙；只有文件长期没人动（写者已死）才允许接管
        return "corrupt" if _age(path, now) < stale_s * 2 else "stale"
    if reclaim_dead and not pid_alive(int(record["pid"])):
        return "stale"  # 管理清理已确认的死亡持有者，不必再等一个心跳周期
    if now - float(record.get("ts") or 0.0) <= stale_s:
        return "held"
    if pid_alive(int(record.get("pid") or 0)):
        return "held"  # 活 pid 不抢占
    return "stale"


def probe(account_id: str, role: str = "", *, stale_s: float = STALE_S,
          now: float | None = None) -> dict:
    """不改文件的只读探测：登录门用它判断「profile 是否被占用」。"""
    path = lock_path(account_id)
    stamp = time.time() if now is None else now
    record = read_record(path)
    state = _record_state(path, record, stamp, stale_s)
    return {
        "busy": state in ("held", "corrupt"),
        "state": state,
        "holder": record,
        "role": role,
        "path": str(path),
    }


class ProfileLock:
    """一个 (account, role) 的文件锁句柄。"""

    def __init__(self, account_id: str, role: str, *,
                 heartbeat_s: float = HEARTBEAT_S,
                 stale_s: float = STALE_S) -> None:
        if role not in ROLES:
            raise ValueError(f"unknown profile lock role: {role!r}")
        if not str(account_id or "").strip():
            raise ValueError("account_id required")
        self.account_id = str(account_id)
        self.role = role
        self.path = lock_path(self.account_id)
        self.heartbeat_s = max(0.01, float(heartbeat_s))
        self.stale_s = max(0.0, float(stale_s))
        self._held = False
        self._lock = threading.Lock()
        self._beat_stop = threading.Event()
        self._beat_thread: threading.Thread | None = None

    # ── 查询 ────────────────────────────────────────────
    @property
    def held(self) -> bool:
        return self._held

    def holder(self) -> dict:
        return read_record(self.path)

    def probe(self) -> dict:
        return probe(self.account_id, self.role, stale_s=self.stale_s)

    # ── 获取 / 释放 ────────────────────────────────────
    def acquire(self, timeout: float = 0.0, *, reclaim_dead: bool = False) -> bool:
        """尝试独占；管理清理可提前接管已确认死亡的完整记录，不抢活/半截锁。"""
        deadline = time.time() + max(0.0, float(timeout))
        while True:
            if self._try_create(reclaim_dead=reclaim_dead):
                self._start_heartbeat()
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.05)

    def _try_create(self, *, reclaim_dead: bool = False) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        record = {"role": self.role, "pid": os.getpid(), "ts": now}
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        except OSError:
            return False
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False))
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            self._held = True
            return True

        existing = read_record(self.path)
        state = _record_state(self.path, existing, now, self.stale_s, reclaim_dead=reclaim_dead)
        if state != "stale":
            return False
        return self._take_over(existing, reclaim_dead=reclaim_dead)

    def _take_over(self, existing: dict, *, reclaim_dead: bool = False) -> bool:
        """stale 记录接管：takeover 门 O_EXCL 仲裁 + os.replace 原子换入。"""
        gate = _gate_path(self.path)
        gate_fd = open_takeover_gate(gate)
        if gate_fd is None:
            return False  # 另一个进程正在接管
        try:
            now = time.time()
            current = read_record(self.path)
            if _record_state(self.path, current, now, self.stale_s, reclaim_dead=reclaim_dead) != "stale":
                return False  # 换手期间有人续了心跳
            _write_record(
                self.path,
                {"role": self.role, "pid": os.getpid(), "ts": now},
            )
            self._held = True
            return True
        finally:
            try:
                os.close(gate_fd)
            except OSError:
                pass
            try:
                gate.unlink()
            except OSError:
                pass

    def heartbeat(self) -> bool:
        """重写 ts；记录已不属于自己则视为丢锁。"""
        if not self._held:
            return False
        current = read_record(self.path)
        if current and (current.get("pid") != os.getpid()
                        or current.get("role") != self.role):
            self._held = False
            return False
        if not current and not self.path.exists():
            self._held = False
            return False
        _write_record(
            self.path,
            {"role": self.role, "pid": os.getpid(), "ts": time.time()},
        )
        return True

    def release(self) -> bool:
        """只删自己的记录；返回是否删掉了。"""
        self._stop_heartbeat()
        with self._lock:
            if not self._held:
                return False
            current = read_record(self.path)
            if current and (current.get("pid") != os.getpid()
                            or current.get("role") != self.role):
                self._held = False
                return False
            try:
                self.path.unlink()
            except FileNotFoundError:
                self._held = False
                return False
            except OSError:
                return False
            self._held = False
            return True

    # ── 心跳线程 ────────────────────────────────────────
    def _start_heartbeat(self) -> None:
        if self.heartbeat_s <= 0:
            return
        self._beat_stop.clear()

        def _loop() -> None:
            while not self._beat_stop.wait(self.heartbeat_s):
                try:
                    if not self.heartbeat():
                        return
                except Exception:  # noqa: BLE001
                    return

        self._beat_thread = threading.Thread(
            target=_loop, daemon=True, name=f"profile-lock-{self.account_id}"
        )
        self._beat_thread.start()

    def _stop_heartbeat(self) -> None:
        self._beat_stop.set()
        thread = self._beat_thread
        self._beat_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)

    # ── with 语法 ──────────────────────────────────────
    def __enter__(self) -> "ProfileLock":
        if not self.acquire():
            raise RuntimeError(f"profile busy: {self.account_id}")
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def acquire(account_id: str, role: str, *, timeout: float = 0.0,
            heartbeat_s: float = HEARTBEAT_S,
            stale_s: float = STALE_S) -> ProfileLock | None:
    lock = ProfileLock(account_id, role, heartbeat_s=heartbeat_s, stale_s=stale_s)
    return lock if lock.acquire(timeout=timeout) else None


def clear(account_id: str) -> None:
    """账号删除路径：无条件清掉锁文件（调用方已确认账号不存在）。"""
    try:
        lock_path(account_id).unlink()
    except OSError:
        pass


__all__ = [
    "HEARTBEAT_S",
    "ProfileLock",
    "ROLES",
    "STALE_S",
    "TAKEOVER_STALE_S",
    "acquire",
    "clear",
    "lock_path",
    "locks_root",
    "open_takeover_gate",
    "pid_alive",
    "probe",
    "read_record",
]
