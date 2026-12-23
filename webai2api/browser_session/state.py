"""中继状态文件（设计书 §5.1.2 / §7.4）。

文件：`data/relay_state/<account_id>.json`，POSIX 0600 / Windows ACL 只授当前用户。

键集合是**加法**契约：
- 五键原样保留：`pid/port/provider/started_at/token`（旧读方零改动）；
- 新增：`kind/login_ok/page_build/stop_capable/egress_mode/host_version`；
- 可选：`error`（仅启动失败，如 `profile_locked`）。

聊天内容、`conv_key`、prompt 一律不进状态文件。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .. import __version__ as _PKG_VERSION
from ..paths import user_data_dir
from ..profile_lock import TAKEOVER_STALE_S, open_takeover_gate, pid_alive

HOST_VERSION = f"{_PKG_VERSION}+browserhost1"

CORE_KEYS = ("pid", "port", "provider", "started_at", "token")
EXTRA_KEYS = ("kind", "login_ok", "page_build", "stop_capable", "egress_mode",
              "host_version")
OPTIONAL_KEYS = ("error",)
ALL_KEYS = CORE_KEYS + EXTRA_KEYS + OPTIONAL_KEYS

MIN_TOKEN_LEN = 32
STATE_LOCK_STALE_S = 60.0


def state_dir() -> Path:
    d = Path(user_data_dir()) / "relay_state"
    d.mkdir(parents=True, exist_ok=True)
    return d


def state_path(acc_id: str) -> Path:
    return state_dir() / f"{str(acc_id)}.json"


def lock_path(acc_id: str) -> Path:
    """跨进程单实例锁（与 profile 锁分开：一个管进程，一个管 profile）。"""
    return state_dir() / f"{str(acc_id)}.lock"


# ── 权限 ────────────────────────────────────────────────

def secure_file(path: Path) -> None:
    """0600 / ACL（失败只记不抛：加固不能把服务启动打挂）。"""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if os.name == "nt":
        try:
            from ..platform.paths import apply_windows_acl

            apply_windows_acl(path, private=True)
        except Exception:  # noqa: BLE001
            pass


# ── 读写 ────────────────────────────────────────────────

def read_state(acc_id: str) -> dict:
    try:
        data = json.loads(state_path(acc_id).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def normalize(data: dict) -> dict:
    """只保留契约键；五键缺失直接报错（不允许「半份状态」）。"""
    out = {k: data[k] for k in CORE_KEYS if k in data}
    missing = [k for k in CORE_KEYS if k not in out]
    if missing:
        raise ValueError(f"relay state missing keys: {','.join(missing)}")
    for key in EXTRA_KEYS + OPTIONAL_KEYS:
        if key in data:
            out[key] = data[key]
    return out


def write_state(acc_id: str, data: dict) -> dict:
    """原子写状态文件；写失败抛异常（调用方 fail-closed 退出）。"""
    payload = normalize(dict(data))
    p = state_path(acc_id)
    tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    secure_file(tmp)
    os.replace(tmp, p)
    secure_file(p)
    return payload


def update_state(acc_id: str, **patch) -> dict:
    """在现有状态上打补丁（login_ok/page_build/stop_capable/egress_mode）。"""
    current = read_state(acc_id)
    if not current:
        return {}
    current.update({k: v for k, v in patch.items() if k in EXTRA_KEYS or k in OPTIONAL_KEYS})
    return write_state(acc_id, current)


def clear_state(acc_id: str) -> None:
    try:
        state_path(acc_id).unlink()
    except OSError:
        pass


def relay_token(acc_id: str) -> str:
    return str(read_state(acc_id).get("token") or "")


def base_state(*, acc_id: str, provider: str, kind: str, pid: int, port: int,
               token: str, started_at: float | None = None,
               login_ok: bool = False, page_build: str = "",
               stop_capable: bool = False, egress_mode: str = "system") -> dict:
    return {
        "pid": int(pid),
        "port": int(port),
        "provider": str(provider),
        "started_at": float(started_at if started_at is not None else time.time()),
        "token": str(token),
        "kind": str(kind),
        "login_ok": bool(login_ok),
        "page_build": str(page_build or ""),
        "stop_capable": bool(stop_capable),
        "egress_mode": str(egress_mode or "system"),
        "host_version": HOST_VERSION,
    }


def write_error(acc_id: str, reason: str) -> None:
    """启动失败标记：只写 error 与最小身份，供 ensure() 报错用。"""
    path = state_path(acc_id)
    try:
        path.write_text(
            json.dumps({"pid": os.getpid(), "port": 0, "provider": "",
                        "started_at": time.time(), "token": "",
                        "kind": "", "host_version": HOST_VERSION,
                        "error": str(reason)}, ensure_ascii=False),
            encoding="utf-8",
        )
        secure_file(path)
    except OSError:
        pass


# ── 跨进程单实例锁 ──────────────────────────────────────

class RelayProcessLock:
    """`data/relay_state/<acc>.lock`：一个账号同时只有一个宿主进程。

    与 profile_lock 的分工：这把锁管「进程数」，profile_lock 管「谁在用
    browser_profiles/<acc>」。两把都要拿，不能互相替代。
    """

    def __init__(self, acc_id: str, *, stale_s: float = STATE_LOCK_STALE_S) -> None:
        self.acc_id = str(acc_id)
        self.path = lock_path(self.acc_id)
        self.stale_s = stale_s
        self._held = False

    def _record(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
        if not isinstance(raw, dict):
            return {}
        try:
            pid = int(raw.get("pid") or 0)
            ts = float(raw.get("ts") or 0.0)
        except (TypeError, ValueError):
            return {}
        return {"pid": pid, "ts": ts} if pid > 0 else {}

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"pid": os.getpid(), "ts": time.time()})
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return self._take_over(payload)
        except OSError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        secure_file(self.path)
        self._held = True
        return True

    def _take_over(self, payload: str) -> bool:
        """旧锁接管：takeover 门 O_EXCL 仲裁 + os.replace，只有一个赢家。"""
        record = self._record()
        if record and pid_alive(record["pid"]):
            return False  # 活 pid 不抢占
        if not record:
            try:
                age = time.time() - self.path.stat().st_mtime
            except OSError:
                return False
            if age < self.stale_s * 2:
                return False  # 半截 JSON 按忙
        gate = self.path.with_name(self.path.name + ".takeover")
        gate_fd = open_takeover_gate(gate, TAKEOVER_STALE_S)
        if gate_fd is None:
            return False  # 另一个进程正在接管
        try:
            record = self._record()
            if record and pid_alive(record["pid"]):
                return False  # 门内复核：换手期间有人抢先
            tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
            try:
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self.path)
                secure_file(self.path)
            except OSError:
                return False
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

    def release(self) -> bool:
        if not self._held:
            return False
        record = self._record()
        if record and record.get("pid") != os.getpid():
            self._held = False
            return False
        try:
            self.path.unlink()
        except OSError:
            return False
        self._held = False
        return True


__all__ = [
    "ALL_KEYS",
    "CORE_KEYS",
    "EXTRA_KEYS",
    "HOST_VERSION",
    "MIN_TOKEN_LEN",
    "OPTIONAL_KEYS",
    "RelayProcessLock",
    "base_state",
    "clear_state",
    "lock_path",
    "normalize",
    "read_state",
    "relay_token",
    "secure_file",
    "state_dir",
    "state_path",
    "update_state",
    "write_error",
    "write_state",
]
