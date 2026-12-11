"""内置浏览器登录（管理端）。

登录动作由一个**独立子进程**完成：子进程用内嵌 WebView2（pywebview）
打开 DeepSeek，完全在 app 内运行、每账号独立 profile，
**不调用系统 Edge / Chrome**，因此与用户日常浏览器零冲突。

主进程只负责：启动子进程 + 读取子进程写入的状态文件（data/login_state/<id>.json）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from logging import Logger
from pathlib import Path

from .paths import resource_path, user_data_dir
from .store import Store


def _hidden_kwargs() -> dict:
    """Windows 下隐藏子进程控制台窗口（打包为 windowed exe 时会闪黑框）。

    注意：只加 CREATE_NO_WINDOW，不要传 STARTUPINFO/SW_HIDE ——
    登录助手是 GUI 程序，SW_HIDE 会把它自己的 WebView2 窗口一起隐藏。
    """
    if os.name != "nt":
        return {}
    return {"creationflags": 0x08000000}


def _helper_kwargs() -> dict:
    """登录窗口进程的启动参数：脱离父进程的生命周期。

    Magpie 重启/自动更新时会结束插件宿主，宿主再带走 sidecar；如果登录
    助手还挂在同一个 Windows Job 里，用户正在登录的窗口会瞬间消失。
    DETACHED_PROCESS + CREATE_NEW_PROCESS_GROUP 让它独立存活；
    能 breakaway 出 Job 时（Job 允许）优先 breakaway。
    """
    if os.name != "nt":
        return {}
    return {
        "creationflags": 0x08000000   # CREATE_NO_WINDOW
        | 0x00000008                  # DETACHED_PROCESS
        | 0x00000200,                 # CREATE_NEW_PROCESS_GROUP
        "close_fds": True,
    }


CREATE_BREAKAWAY_FROM_JOB = 0x01000000


import re

_SAFE_ACCOUNT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def valid_account_id(acc_id: str) -> bool:
    """登录状态文件只用安全 id，杜绝 Windows 路径穿越。"""
    return bool(_SAFE_ACCOUNT_ID.fullmatch(str(acc_id or "")))


def _state_dir() -> Path:
    d = user_data_dir() / "login_state"
    d.mkdir(parents=True, exist_ok=True)
    return d


def state_path(acc_id: str) -> Path:
    if not valid_account_id(acc_id):
        raise ValueError("invalid account id")
    return _state_dir() / f"{acc_id}.json"


def read_state(acc_id: str) -> dict:
    try:
        return json.loads(state_path(acc_id).read_text(encoding="utf-8"))
    except Exception:
        return {"status": "idle", "message": ""}


def write_state(acc_id: str, status: str, message: str = "") -> None:
    p = state_path(acc_id)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"status": status, "message": message}, ensure_ascii=False),
        encoding="utf-8",
    )
    tmp.replace(p)


class LoginManager:
    def __init__(self, store: Store, registry, logger: Logger) -> None:
        self.store = store
        self.registry = registry
        self.logger = logger
        self._lock = threading.Lock()
        self._procs: dict[str, subprocess.Popen] = {}
        # 已把 success 信号「落地」为池刷新的账号：登录在子进程完成，主进程
        # 只能靠状态文件感知——但 success 状态会一直留着，若每次轮询都刷新，
        # state 接口（面板轮询 + 每次增删后必刷）会被 7 账号 × 全量池重建
        # 拖到数秒（实测 3~5s）。这里保证每个账号的一次登录只触发一次刷新。
        self._applied_success: set[str] = set()

    def state(self, acc_id: str) -> dict:
        st = read_state(acc_id)
        status = str(st.get("status") or "")
        # 登录助手进程已经退出但状态还停在 opening/waiting：说明窗口被关掉
        # 或崩了。立刻报错，不要让插件白等十分钟。
        if status in ("opening", "waiting"):
            with self._lock:
                proc = self._procs.get(acc_id)
            if proc is not None and proc.poll() is not None:
                write_state(acc_id, "error", "登录窗口已关闭，请重试")
                st = read_state(acc_id)
                status = str(st.get("status") or "")
        if status == "success" and acc_id not in self._applied_success:
            self._applied_success.add(acc_id)
            threading.Thread(target=self._refresh_async, daemon=True).start()
        elif status != "success":
            # 新一轮登录开始（opening/waiting/error）：重置，下次 success 再刷
            self._applied_success.discard(acc_id)
        return st

    def _refresh_async(self) -> None:
        try:
            self.registry.refresh()
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("登录成功后刷新账号池失败: %s", exc)

    def _helper_cmd(self, acc_id: str) -> list[str]:
        if getattr(sys, "frozen", False):
            return [sys.executable, "--login", acc_id]
        return [sys.executable, str(resource_path("run.py")), "--login", acc_id]

    def _kill_leftover_browsers(self, acc_id: str) -> None:
        """杀掉仍占用该账号 profile 的 WebView2 进程。

        WebView2 的浏览器进程会常驻；如果上一个登录窗口没完全退出，
        新窗口会挂到同一个进程上，导致直接复用了旧的 cookie / 登录态。
        """
        if sys.platform != "win32":
            return
        marker = f"browser_profiles{os.sep}{acc_id}"
        marker_alt = marker.replace("\\", "/")
        # 1) 杀掉上一次同账号的登录助手进程（<exe> --login <acc_id>）
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "Get-CimInstance Win32_Process -Filter \"Name='webai2api.exe'\" | "
                 "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"],
                capture_output=True, text=True, timeout=20,
                encoding="utf-8", errors="ignore", **_hidden_kwargs(),
            ).stdout
            procs = json.loads(out) if out.strip() else []
            if isinstance(procs, dict):
                procs = [procs]
            for p in procs:
                cmd = str(p.get("CommandLine") or "")
                if "--login" in cmd and acc_id in cmd:
                    pid = p.get("ProcessId")
                    if pid:
                        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                                       capture_output=True, timeout=10, **_hidden_kwargs())
                        self.logger.info("已清理残留登录进程 pid=%s", pid)
        except Exception:
            pass
        # 2) 杀掉占用该 profile 的 msedgewebview2 进程
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "Get-CimInstance Win32_Process -Filter \"Name='msedgewebview2.exe'\" | "
                 "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"],
                capture_output=True, text=True, timeout=20,
                encoding="utf-8", errors="ignore", **_hidden_kwargs(),
            ).stdout
            procs = json.loads(out) if out.strip() else []
            if isinstance(procs, dict):
                procs = [procs]
            for p in procs:
                cmd = str(p.get("CommandLine") or "")
                if marker not in cmd and marker_alt not in cmd:
                    continue
                pid = p.get("ProcessId")
                if pid:
                    try:
                        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                                       capture_output=True, timeout=10, **_hidden_kwargs())
                        self.logger.info("已清理残留浏览器进程 pid=%s", pid)
                    except Exception:
                        pass
        except Exception:
            pass

    def claim(self, acc_id: str) -> bool:
        """按账号认领已完成的登录；重复确认同一结果仍然成功。"""
        acc = self.store.get_account(acc_id)
        if not acc or not (str(acc.get("auth_token") or "").strip()
                           or str(acc.get("cookie") or "").strip()):
            return False
        if read_state(acc_id).get("status") != "success":
            return False
        marker = state_path(acc_id).with_suffix(".claimed")
        try:
            if not marker.exists():
                marker.write_text("1", encoding="utf-8")
        except OSError:
            return False
        return True

    def is_pending(self, acc_id: str) -> bool:
        """对账只读标记：保护进行中的登录与已完成但尚未认领的结果。"""
        status = read_state(acc_id).get("status")
        if status == "success":
            acc = self.store.get_account(acc_id)
            return bool(acc and (str(acc.get("auth_token") or "").strip()
                                 or str(acc.get("cookie") or "").strip())
                        and not state_path(acc_id).with_suffix(".claimed").exists())
        if status not in ("opening", "waiting"):
            return False
        with self._lock:
            proc = self._procs.get(acc_id)
        if proc is not None:
            return proc.poll() is None
        # sidecar 重启会丢失句柄，但助手仍可独立运行 30 分钟。只保护该
        # 生命周期内的状态文件，不让遗弃的 waiting 占位账号永久留在池中。
        try:
            return time.time() - state_path(acc_id).stat().st_mtime < 30 * 60
        except OSError:
            return False

    def pending(self, platform: str) -> str:
        """已经登录成功、但还没被 Magpie 认领的账号。

        Magpie 的等待窗口提前关闭时，登录窗口仍然开着、凭证照样入库；
        用户完成后再次点登录，直接把这次登录的结果交回去，不必重登。
        """
        for acc in self.store.list_accounts(platform):
            acc_id = str(acc.get("id") or "")
            if not acc_id:
                continue
            if not (str(acc.get("auth_token") or "").strip()
                    or str(acc.get("cookie") or "").strip()):
                continue
            if read_state(acc_id).get("status") != "success":
                continue
            marker = state_path(acc_id).with_suffix(".claimed")
            if marker.exists():
                continue
            try:
                marker.write_text("1", encoding="utf-8")
            except Exception:  # noqa: BLE001
                continue
            return acc_id
        return ""

    def active(self, platform: str) -> str:
        """同平台已有登录窗口时返回它的账号 id，避免每次点击都新开一个窗口。"""
        with self._lock:
            items = list(self._procs.items())
        for acc_id, proc in items:
            try:
                if proc.poll() is not None:
                    continue
            except Exception:  # noqa: BLE001
                continue
            acc = self.store.get_account(acc_id)
            if not acc or str(acc.get("provider") or "") != platform:
                continue
            if read_state(acc_id).get("status") in ("opening", "waiting"):
                return acc_id
        return ""

    def start(self, acc_id: str) -> dict:
        acc = self.store.get_account(acc_id)
        if not acc:
            return {"ok": False, "error": "账号不存在"}

        cur = read_state(acc_id)
        with self._lock:
            proc = self._procs.get(acc_id)
            alive = proc is not None and proc.poll() is None
        if alive and cur.get("status") in ("opening", "waiting"):
            return {"ok": False, "error": "该账号正在登录中"}

        # 千问中继也占着同一个 profile；登录前先停掉，避免互相杀进程
        if str(acc.get("provider") or "") == "qwen":
            try:
                from .qwen_relay import stop_relay
                stop_relay(acc_id)
            except Exception:
                pass

        # 清掉该账号残留的 WebView2 进程，否则新开的窗口会复用旧会话
        self._kill_leftover_browsers(acc_id)

        state_path(acc_id).with_suffix(".claimed").unlink(missing_ok=True)
        write_state(acc_id, "opening", "正在打开内置浏览器…")
        cmd = self._helper_cmd(acc_id)
        helper_kw = _helper_kwargs()
        flags = helper_kw.get("creationflags", 0)
        try:
            # 先尝试脱离 Magpie 的 Windows Job（Job 不允许时会拒绝），
            # 不行就退回普通的独立进程。
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags | CREATE_BREAKAWAY_FROM_JOB if flags else 0,
                    close_fds=True,
                )
            except (OSError, ValueError):
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **helper_kw,
                )
        except Exception as exc:  # noqa: BLE001
            write_state(acc_id, "error", f"启动内置浏览器失败: {exc}")
            return {"ok": False, "error": f"启动内置浏览器失败: {exc}"}

        with self._lock:
            self._procs[acc_id] = proc
        self.logger.info("账号 %s 已启动内置浏览器登录（pid=%s）", acc.get("name"), proc.pid)
        return {"ok": True}

    def cancel(self, acc_id: str) -> dict:
        """取消一次进行中的登录；占位账号没有凭证时一并删除。"""
        with self._lock:
            proc = self._procs.pop(acc_id, None)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        write_state(acc_id, "error", "已取消登录")
        acc = self.store.get_account(acc_id)
        if acc and not (str(acc.get("auth_token") or "").strip()
                        or str(acc.get("cookie") or "").strip()):
            try:
                self.store.delete_account(acc_id)
            except Exception:  # noqa: BLE001
                pass
            return {"ok": True, "removed": True}
        return {"ok": True}


