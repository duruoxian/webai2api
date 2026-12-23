"""BrowserSessionHost：每账号浏览器会话进程的生命周期（设计书 §5.1.2）。

职责边界：
- 进程状态机 `absent→spawning→ready→busy→stale→stopping`（`runtime.py`）；
- 状态文件 `relay_state/<acc>.json`（`state.py`，五键原样 + 加法键，0600）；
- 单实例双保险：进程内锁（`self._lock`）+ 跨进程 `relay_state/<acc>.lock`
  （`RelayProcessLock`）；
- profile 独占：`platform_caps.relay_profile_lock` 为真时用 `profile_lock`
  （与登录互斥）；
- HTTP 契约（`server.py`）与 driver（`drivers/`）。

qwen 的进程体整段委托给 `qwen_relay`（薄壳，不复制实现）；`run()` 对
委托型 driver 直接转交，宿主自己的 server/state 机器用于非委托 kind。
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from ..paths import resource_path
from ..platform import procs
from ..platform_caps import effective_caps
from ..profile_lock import pid_alive
from . import state
from .drivers import Driver, DriverError, DriverUnavailable, get_driver
from .runtime import ProcessState, SessionRuntime
from .server import build_server

SPAWN_TIMEOUT_S = 45.0
STOP_TIMEOUT_S = 10.0
PROFILE_LOCK_TIMEOUT_S = 5.0

_EXIT_TOKEN = 1
_EXIT_STATE = 1
_EXIT_PROFILE = 3


class HostStartupError(RuntimeError):
    """启动失败；`code` 是进程退出码（1=fail-closed，3=profile 被占）。"""

    def __init__(self, message: str, *, code: int = 1) -> None:
        super().__init__(message)
        self.code = int(code)


class BrowserSessionHost:
    """一个 kind（qwen / yuanbao）的中继宿主。"""

    def __init__(self, *, kind: str, store=None, logger=None,
                 driver: Driver | None = None, cmd_factory=None,
                 account: dict | None = None) -> None:
        self.kind = str(kind or "").strip().lower()
        self.driver = driver or get_driver(self.kind)
        self.store = store
        if self.store is None and account is None:
            # 子进程（--relay-yuanbao）没传 store：按数据目录打开真实库读账号行。
            try:
                from ..paths import user_data_dir
                from ..store import Store

                self.store = Store(Path(user_data_dir()) / "webai2api.db")
                self._owned_store = True
            except Exception:  # noqa: BLE001
                self.store = None
                self._owned_store = False
        else:
            self._owned_store = False
        self.logger = logger
        self.cmd_factory = cmd_factory
        self._account = account
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    # ── 子进程入口 ──────────────────────────────────────
    def run(self, acc_id: str, *, quiet: bool = False) -> None:
        """当前进程变成中继：写状态、起 HTTP、阻塞到 /shutdown。"""
        if self.driver.delegates_to_legacy:
            self.driver.run(acc_id, quiet=quiet)
            return
        self._serve(acc_id)

    def _account_row(self, acc_id: str) -> dict:
        if self._account and str(self._account.get("id") or "") == str(acc_id):
            return dict(self._account)
        if self.store is not None:
            try:
                return dict(self.store.get_account(acc_id) or {})
            except Exception:  # noqa: BLE001
                return {}
        return {}

    def _serve(self, acc_id: str) -> None:
        acc = self._account_row(acc_id)
        provider = str(acc.get("provider") or self.driver.provider)
        caps = effective_caps(provider)

        process_lock = state.RelayProcessLock(acc_id)
        if not process_lock.acquire():
            raise HostStartupError(f"relay process already running: {acc_id}",
                                   code=_EXIT_PROFILE)
        profile_lock = None
        try:
            if caps.relay_profile_lock:
                from ..profile_lock import ProfileLock

                profile_lock = ProfileLock(acc_id, "relay")
                if not profile_lock.acquire(timeout=PROFILE_LOCK_TIMEOUT_S):
                    state.write_error(acc_id, "profile_locked")
                    raise HostStartupError("profile_locked", code=_EXIT_PROFILE)

            token = secrets.token_urlsafe(32)
            if len(token) < state.MIN_TOKEN_LEN:
                raise HostStartupError("relay token too short", code=_EXIT_TOKEN)

            egress_mode = "system"
            try:
                from ..egress import normalize_egress

                egress_mode = normalize_egress(str(acc.get("egress") or "system"))
            except Exception:  # noqa: BLE001
                pass

            runtime = SessionRuntime(
                acc_id,
                kind=self.kind,
                token=token,
                single_active=caps.relay_single_active,
                conv_hold_s=caps.conv_hold_s,
                egress_mode=egress_mode,
                host_version=state.HOST_VERSION,
            )
            runtime.to(ProcessState.SPAWNING)
            try:
                server = build_server(runtime, self.driver)
            except OSError as exc:
                runtime.to(ProcessState.STOPPING)
                runtime.ended()
                raise HostStartupError(f"relay bind failed: {exc}", code=_EXIT_TOKEN) from exc
            port = int(server.server_address[1])

            login_ok = self._login_ok(acc)
            try:
                state.write_state(
                    acc_id,
                    state.base_state(
                        acc_id=acc_id, provider=provider, kind=self.kind,
                        pid=os.getpid(), port=port, token=token,
                        login_ok=login_ok,
                        stop_capable=bool(getattr(self.driver, "stop_capable", False)),
                        egress_mode=egress_mode,
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                runtime.to(ProcessState.STOPPING)
                runtime.ended()
                server.server_close()
                raise HostStartupError(f"state write failed: {exc}", code=_EXIT_STATE) from exc

            threading.Thread(
                target=server.serve_forever, daemon=True,
                name=f"relay-{self.kind}-{acc_id}",
            ).start()
            runtime.mark_ready()

            try:
                self.driver.prepare(runtime, store=self.store, account=acc)
                runtime.selectors_ok = True
            except DriverUnavailable as exc:
                self._log("warning", "driver unavailable: %s", exc)
            except DriverError as exc:
                self._log("warning", "driver prepare failed: %s", exc)

            # driver 的停止能力是宿主状态的一部分；prepare 后再同步一次，
            # 避免「状态文件写的 stop_capable 与 /health 明细不一致」。
            runtime.stop_capable = bool(getattr(self.driver, "stop_capable", False))
            self._sync_login_state(runtime, acc_id)
            last_sig = (
                bool(runtime.logged_in),
                str(runtime.page_build or ""),
                bool(runtime.stop_capable),
                str(runtime.egress_mode or "system"),
            )

            def _watch_state() -> None:
                nonlocal last_sig
                while not runtime.stop.wait(0.5):
                    sig = (
                        bool(runtime.logged_in),
                        str(runtime.page_build or ""),
                        bool(runtime.stop_capable),
                        str(runtime.egress_mode or "system"),
                    )
                    if sig != last_sig:
                        last_sig = sig
                        self._sync_login_state(runtime, acc_id)

            try:
                window_loop = getattr(self.driver, "run_window", None)
                if callable(window_loop):
                    threading.Thread(
                        target=_watch_state, daemon=True,
                        name=f"relay-sync-{self.kind}-{acc_id}",
                    ).start()
                    window_loop(runtime, account=acc)
                    runtime.stop.set()
                else:
                    _watch_state()
            finally:
                runtime.stopping()
                try:
                    server.shutdown()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    server.server_close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self.driver.close(runtime)
                except Exception:  # noqa: BLE001
                    pass
                state.clear_state(acc_id)
                runtime.ended()
        finally:
            if profile_lock is not None:
                profile_lock.release()
            process_lock.release()

    def _login_ok(self, acc: dict) -> bool:
        try:
            from ..credential_mode import mode_for, profile_ready

            if mode_for(acc) == "profile":
                return profile_ready(acc)
        except Exception:  # noqa: BLE001
            pass
        return bool(str(acc.get("auth_token") or "").strip()
                    or str(acc.get("cookie") or "").strip())

    def _sync_login_state(self, runtime: SessionRuntime, acc_id: str) -> None:
        """把运行时的 login_ok 写回状态文件（只加不改，失败不影响服务）。"""
        try:
            state.update_state(
                acc_id,
                login_ok=bool(runtime.logged_in),
                page_build=str(runtime.page_build or ""),
                stop_capable=bool(runtime.stop_capable),
                egress_mode=str(runtime.egress_mode or "system"),
            )
        except Exception:  # noqa: BLE001
            pass

    def _log(self, level: str, msg: str, *args) -> None:
        if self.logger is None:
            return
        try:
            getattr(self.logger, level)(msg, *args)
        except Exception:  # noqa: BLE001
            pass

    # ── 父进程侧：启动 / 停止 ───────────────────────────
    def _helper_cmd(self, acc_id: str, *, quiet: bool = False) -> list[str]:
        if self.cmd_factory is not None:
            return list(self.cmd_factory(acc_id, quiet))
        flag = f"--relay-{self.kind}"
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, flag, acc_id]
        else:
            cmd = [sys.executable, str(resource_path("run.py")), flag, acc_id]
        if quiet:
            cmd.append("--quiet")
        return cmd

    def ensure(self, acc_id: str, *, timeout: float = SPAWN_TIMEOUT_S,
               quiet: bool = False) -> int:
        """确保中继在跑并返回端口；已有进程只等它就绪，绝不重复启动。"""
        if self.driver.delegates_to_legacy and self.kind == "qwen":
            from ..qwen_relay import RelayManager

            return RelayManager(acc_id, self.logger).ensure(timeout=timeout, quiet=quiet)

        with self._lock:
            current = state.read_state(acc_id)
            port = int(current.get("port") or 0)
            pid = int(current.get("pid") or 0)

            # 状态里有活 pid：只等现有实例 health 就绪（有限时），绝不 Popen
            # 第二个宿主（第二个进程会抢同一 profile 与同一状态文件）。
            if pid and pid_alive(pid):
                if current.get("error"):
                    raise RuntimeError(f"中继启动失败: {current.get('error')}")
                deadline = time.time() + max(1.0, float(timeout))
                last_err = ""
                while time.time() < deadline:
                    current = state.read_state(acc_id)
                    if current.get("error"):
                        raise RuntimeError(f"中继启动失败: {current.get('error')}")
                    port = int(current.get("port") or 0)
                    if port:
                        health = self.health(port, str(current.get("token") or ""))
                        if health.get("ok"):
                            return port
                        last_err = str(health.get("error") or "")
                    if not pid_alive(pid):
                        break  # 现有实例已退出：交给下面的重启路径
                    time.sleep(0.2)
                if pid_alive(pid):
                    raise RuntimeError(
                        "中继启动超时" + (f"：{last_err}" if last_err else "")
                    )
            elif port:
                state.clear_state(acc_id)

            try:
                self._proc = subprocess.Popen(
                    self._helper_cmd(acc_id, quiet=quiet),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **procs.spawn_kwargs(new_session=True),
                )
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"启动中继失败: {exc}") from exc

            deadline = time.time() + max(1.0, float(timeout))
            last_err = ""
            while time.time() < deadline:
                time.sleep(0.2)
                current = state.read_state(acc_id)
                if current.get("error"):
                    raise RuntimeError(f"中继启动失败: {current.get('error')}")
                port = int(current.get("port") or 0)
                if not port:
                    continue
                health = self.health(port, str(current.get("token") or ""))
                if health.get("ok"):
                    return port
                last_err = str(health.get("error") or "")
                child = self._proc
                if child is not None and child.poll() is not None:
                    break
            raise RuntimeError(
                "中继启动超时" + (f"：{last_err}" if last_err else "")
            )

    def stop(self, acc_id: str, *, timeout: float = STOP_TIMEOUT_S,
             wait_exit: bool = True) -> bool:
        """停中继；`wait_exit=True` 必须确认进程退出才 clear_state。"""
        current = state.read_state(acc_id)
        if not current:
            return True
        port = int(current.get("port") or 0)
        pid = int(current.get("pid") or 0)
        token = str(current.get("token") or "")
        if port and token:
            try:
                self._post(port, token, "/shutdown", {})
            except Exception:  # noqa: BLE001
                pass
        if not wait_exit:
            return True
        alive = self._wait_exit(pid, timeout)
        if alive and pid:
            child = self._proc
            if pid == os.getpid() or child is None or child.pid != pid:
                return False  # 状态 PID 不授予终止未拥有进程的权限
            procs.kill_tree(pid, timeout=max(1.0, min(5.0, timeout)))
            alive = self._wait_exit(pid, 2.0)
        if alive:
            return False  # 进程仍在：保留状态文件，下一次还能再停
        state.clear_state(acc_id)
        return True

    def _wait_exit(self, pid: int, timeout: float) -> bool:
        """等退出并回收匹配的自有子进程；未拥有的 PID 仍按存活探测。"""
        if pid <= 0:
            return False
        child = self._proc
        alive = (lambda: child.poll() is None) if (
            child is not None and child.pid == pid) else (lambda: pid_alive(pid))
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            if not alive():
                return False
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        return alive()

    def stop_all(self) -> None:
        """只停本 kind 的实例（`/shutdown` 后等退出）。"""
        try:
            paths = sorted(Path(state.state_dir()).glob("*.json"))
        except Exception:  # noqa: BLE001
            return
        for path in paths:
            acc_id = path.stem
            current = state.read_state(acc_id)
            if not current:
                continue
            if str(current.get("kind") or "") not in ("", self.kind):
                continue
            try:
                self.stop(acc_id)
            except Exception:  # noqa: BLE001
                continue

    # ── 观测 ────────────────────────────────────────────
    @staticmethod
    def _post(port: int, token: str, path: str, body: dict) -> dict:
        import json

        raw = json.dumps(body or {}).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{int(port)}{path}", data=raw, method="POST",
            headers={"X-Relay-Token": str(token),
                     "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")

    @staticmethod
    def health(port: int, token: str, *, timeout: float = 2.0,
               detail: bool = False) -> dict:
        import json

        if not port or not token:
            return {}
        url = f"http://127.0.0.1:{int(port)}/health"
        if detail:
            url += "?detail=1"
        req = urllib.request.Request(url, headers={"X-Relay-Token": str(token)})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            return {}
        return data if isinstance(data, dict) else {}

    def status(self, acc_id: str) -> str:
        """父进程视角的状态（子进程内部状态机不跨进程）。"""
        current = state.read_state(acc_id)
        if not current:
            return ProcessState.ABSENT.value
        pid = int(current.get("pid") or 0)
        port = int(current.get("port") or 0)
        token = str(current.get("token") or "")
        if current.get("error"):
            return ProcessState.STOPPING.value
        if pid and not pid_alive(pid):
            return ProcessState.STOPPING.value
        health = self.health(port, token)
        if not health or not health.get("ok"):
            return ProcessState.SPAWNING.value
        if health.get("active"):
            return ProcessState.BUSY.value
        detail = self.health(port, token, detail=True)
        if detail and detail.get("compat") == "stale":
            return ProcessState.STALE.value
        # 未实现 driver（compat=stub、detail.ok=false）绝不能报 ready
        if detail and detail.get("compat") == "stub":
            return ProcessState.STALE.value
        return ProcessState.READY.value


__all__ = ["BrowserSessionHost", "HostStartupError"]
