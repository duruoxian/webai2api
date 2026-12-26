"""内置浏览器登录（管理端）。

登录动作由一个**独立子进程**完成：子进程用内嵌 WebView2（pywebview）
打开 DeepSeek，完全在 app 内运行、每账号独立 profile，
**不调用系统 Edge / Chrome**，因此与用户日常浏览器零冲突。

主进程只负责：启动子进程 + 读取子进程写入的状态文件（data/login_state/<id>.json）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from logging import Logger
from pathlib import Path

from . import credential_mode
from .paths import resource_path, user_data_dir
from .platform_caps import effective_caps
from .platform import procs
from .profile_lock import ProfileLock, valid_account_id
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
        | 0x00000200,                 # CREATE_NEW_PROCESS_GROUP
        "close_fds": True,
    }


CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_LOGIN_LIFETIME_SECONDS = 30 * 60


import re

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


def _cleanup_paths(acc_id: str) -> tuple[list[Path], list[Path]]:
    """精确账号路径，拒绝穿越与链接/junction，不跟随其它账号的目录。

    根目录由用户选定；根以下任何重解析目录都不允许参与破坏性清理。
    一次性目录必须匹配完整账号 id + 12 位随机后缀，而非宽泛的前缀匹配。
    """
    if not valid_account_id(acc_id):
        raise ValueError("invalid account id")
    root = Path(user_data_dir()).resolve()

    def checked(path: Path) -> Path:
        current = root
        for part in path.relative_to(root).parts:
            current = current / part
            if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
                raise ValueError("account cleanup path is a link")
        if not path.resolve().is_relative_to(root) or path == root:
            raise ValueError("account cleanup path escapes data directory")
        return path

    profiles = checked(root / "browser_profiles")
    sessions = checked(profiles / "_session")
    login_root = checked(root / "login_state")
    relay_root = checked(root / "relay_state")
    dirs = [checked(profiles / acc_id)]
    if sessions.exists():
        for candidate in sessions.iterdir():
            if re.fullmatch(re.escape(acc_id) + r"-[0-9a-f]{12}", candidate.name):
                dirs.append(checked(candidate))
    files = [checked(login_root / f"{acc_id}{suffix}") for suffix in (".json", ".tmp", ".claimed")]
    files.append(checked(relay_root / f"{acc_id}.json"))
    for lock in (profiles / f"{acc_id}.lock", relay_root / f"{acc_id}.lock"):
        checked(lock)
        if checked(lock.with_name(lock.name + ".takeover")).exists():
            raise ValueError("account cleanup lock takeover in progress")
    return dirs, files


def account_block_reason(account: dict) -> str:
    """只看本地明确记录的不可用原因，未标记时无法推断登录有效期。"""
    health = str(account.get("health") or "").strip().lower()
    if health in ("expired", "keys_lost"):
        return health
    return "" if int(account.get("enabled", 1) or 0) else "disabled"


class LoginManager:
    def __init__(
        self,
        store: Store,
        registry,
        logger: Logger,
        *,
        auto_discover: bool = False,
    ) -> None:
        self.store = store
        self.registry = registry
        self.logger = logger
        self.auto_discover = bool(auto_discover)
        self.headless = False
        self._lock = threading.Lock()
        # 串行化同一管理器里的启动/删除，防止清理期间又拉起助手。
        self._operation_lock = threading.RLock()
        self._procs: dict[str, subprocess.Popen] = {}
        self._unconfirmed_login_trees: set[str] = set()
        self._stopped_logins: set[str] = set()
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
        # 插件在确认登录结果时才同步本地缓存，轮询不重建客户端池。
        if self.headless:
            return st
        if status == "success" and acc_id not in self._applied_success:
            self._applied_success.add(acc_id)
            threading.Thread(target=self._refresh_async, args=(acc_id,), daemon=True).start()
        elif status != "success":
            # 新一轮登录开始（opening/waiting/error）：重置，下次 success 再刷
            self._applied_success.discard(acc_id)
        return st

    def _refresh_async(self, acc_id: str = "") -> None:
        try:
            self.registry.refresh()
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("登录成功后刷新账号池失败: %s", exc)
        if not self.auto_discover or not acc_id:
            return
        try:
            acc = self.store.get_account_metadata(acc_id)
            provider = str((acc or {}).get("provider") or "").strip().lower()
            if provider:
                from . import catalog_sync

                catalog_sync.sync(self.store, self.registry, provider=provider, force=True)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("登录后自动发现模型失败（不影响账号可用）: %s", exc)

    def _helper_cmd(self, acc_id: str) -> list[str]:
        if getattr(sys, "frozen", False):
            return [sys.executable, "--login", acc_id]
        return [sys.executable, str(resource_path("run.py")), "--login", acc_id]

    def _kill_leftover_browsers(self, acc_id: str) -> None:
        """杀掉仍占用该账号 profile 的 WebView2/登录助手进程。"""
        if sys.platform != "win32":
            return
        with self._lock:
            tracked = acc_id in self._procs
        base = user_data_dir() / "browser_profiles"
        session_root = base / "_session"
        has_dir = (base / acc_id).exists()
        has_session = session_root.exists() and any(session_root.glob(f"{acc_id}-*"))
        if not tracked and not has_dir and not has_session:
            return
        marker = f"browser_profiles{os.sep}{acc_id}"
        marker_alt = marker.replace("\\", "/")
        try:
            ps = (
                "Get-CimInstance Win32_Process "
                "-Filter \"Name='webai2api.exe' OR Name='msedgewebview2.exe'\" | "
                "Select-Object Name,ProcessId,CommandLine | ConvertTo-Json -Compress"
            )
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True, text=True, timeout=20,
                encoding="utf-8", errors="ignore", **_hidden_kwargs(),
            ).stdout
            procs = json.loads(out) if out.strip() else []
            if isinstance(procs, dict):
                procs = [procs]
            for p in procs:
                name = str(p.get("Name") or "").lower()
                cmd = str(p.get("CommandLine") or "")
                pid = p.get("ProcessId")
                if not pid:
                    continue
                is_helper = name == "webai2api.exe" and "--login" in cmd and acc_id in cmd
                is_webview = name == "msedgewebview2.exe" and (marker in cmd or marker_alt in cmd)
                if not is_helper and not is_webview:
                    continue
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                                   capture_output=True, timeout=10, **_hidden_kwargs())
                    self.logger.info("已清理残留%s进程 pid=%s", "登录" if is_helper else "浏览器", pid)
                except Exception:
                    pass
        except Exception:
            pass

    def _ready_account(self, acc_id: str) -> dict | None:
        """认领判据可降级为未就绪，但不能让坏凭据击穿账号发现接口。"""
        try:
            acc = self.store.get_account(acc_id)
        except Exception:  # noqa: BLE001
            return None
        return acc if acc and credential_mode.account_ready(acc) else None

    def claim(self, acc_id: str) -> bool:
        """按账号认领已完成的登录；重复确认同一结果仍然成功。

        就绪判据统一走 `credential_mode.account_ready`：profile 模式
        （元宝 state-only）没有 auth_token 也能认领（§7.5）。
        """
        with self._operation_lock:
            acc = self._ready_account(acc_id)
            return bool(acc and self._claim_ready(acc, allow_repeat=True))

    def _claim_ready(self, acc: dict, *, allow_repeat: bool) -> bool:
        """调用方持有操作锁。历史 success 文件不能覆盖此后记录的停用或过期。"""
        acc_id = str(acc.get("id") or "")
        if not acc_id or account_block_reason(acc) or read_state(acc_id).get("status") != "success":
            return False
        marker = state_path(acc_id).with_suffix(".claimed")
        try:
            marker.touch(exist_ok=False)
        except FileExistsError:
            return allow_repeat
        except OSError:
            return False
        if self.headless:
            # 下一次正常请求会同步目标池。这里不创建客户端、不触发网络访问。
            self.registry.invalidate_accounts(acc["provider"])
        return True

    def is_pending(self, acc_id: str) -> bool:
        """对账只读标记：保护进行中的登录与已完成但尚未认领的结果。"""
        status = read_state(acc_id).get("status")
        if status == "success":
            return bool(self._ready_account(acc_id)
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
            return time.time() - state_path(acc_id).stat().st_mtime < _LOGIN_LIFETIME_SECONDS
        except OSError:
            return False

    def pending(self, platform: str, session: str = "") -> str:
        """已经登录成功、但还没被 Magpie 认领的账号。

        Magpie 的等待窗口提前关闭时，登录窗口仍然开着、凭证照样入库；
        用户完成后再次点登录，直接把这次登录的结果交回去，不必重登。
        """
        with self._operation_lock:
            # 重启恢复只认本次登录。旧版客户端和再次点击登录只能取最近
            # 一个登录窗口生命周期内的结果，避免几天前的成功记录冒充新登录。
            if session:
                acc = self._ready_account(session)
                candidates = [acc] if acc and acc["provider"] == platform else []
            else:
                candidates = self.store.list_accounts(platform)
            recent = []
            for acc in candidates:
                if account_block_reason(acc) or not credential_mode.account_ready(acc):
                    continue
                try:
                    path = state_path(acc["id"])
                    if not path.with_suffix(".claimed").exists():
                        recent.append((path.stat().st_mtime, acc))
                except (OSError, ValueError):
                    continue
            cutoff = time.time() - _LOGIN_LIFETIME_SECONDS
            for completed, acc in sorted(recent, key=lambda pair: pair[0], reverse=True):
                if completed >= cutoff and self._claim_ready(acc, allow_repeat=False):
                    return acc["id"]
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
            acc = self.store.get_account_metadata(acc_id)
            if not acc or str(acc.get("provider") or "") != platform:
                continue
            if read_state(acc_id).get("status") in ("opening", "waiting"):
                return acc_id
        return ""

    def start(self, acc_id: str) -> dict:
        with self._operation_lock:
            return self._start(acc_id)

    def _start(self, acc_id: str) -> dict:
        if not valid_account_id(acc_id):
            return {"ok": False, "error": "invalid account id"}
        acc = self.store.get_account_metadata(acc_id)
        if not acc:
            return {"ok": False, "error": "账号不存在"}

        cur = read_state(acc_id)
        with self._lock:
            proc = self._procs.get(acc_id)
            alive = proc is not None and proc.poll() is None
        if alive and cur.get("status") in ("opening", "waiting"):
            return {"ok": False, "error": "该账号正在登录中"}

        # 中继也占着同一个 profile；登录前先停掉并**等它真的退出**，
        # 否则新窗口会挂到旧 WebView2 进程上复用 cookie（§7.5 登录序列）。
        provider = str(acc.get("provider") or "")
        caps = effective_caps(provider)
        if caps.relay_profile_lock:
            try:
                from .relay_control import stop_relay
                if not stop_relay(provider, acc_id, timeout=10.0, wait_exit=True):
                    write_state(acc_id, "error", "该账号的中继未退出，请稍后重试")
                    return {"ok": False, "error": "该账号的中继未退出，请稍后重试"}
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("登录前停止中继失败（%s）: %s", acc_id, exc)
                write_state(acc_id, "error", "停止中继失败，请稍后重试")
                return {"ok": False, "error": "停止中继失败，请稍后重试"}
            try:
                from .profile_lock import probe as profile_probe
                busy = profile_probe(acc_id, "login")
            except Exception:  # noqa: BLE001
                busy = {"busy": False}
            if busy.get("busy"):
                write_state(acc_id, "error", "该账号的浏览器配置正被占用，请稍后重试")
                return {"ok": False, "error": "该账号的浏览器配置正被占用，请稍后重试"}

        # 显式重新登录允许清掉不可解密的旧列，否则助手在 get_account 就崩。
        # 普通列表/选号仍然 fail-closed；可解密的旧凭据不会在此被丢弃。
        self.store.update_account(acc_id, recover_credentials=True)
        # 清掉该账号残留的 WebView2 进程，否则新开的窗口会复用旧会话
        self._kill_leftover_browsers(acc_id)

        self._stopped_logins.discard(acc_id)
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

    def _stop_login(self, acc_id: str, *, timeout: float = 10.0) -> bool:
        """只终止自己跟踪的助手树并 wait；无法证实已退出时不允许删登录态。"""
        with self._lock:
            proc = self._procs.get(acc_id)
        if acc_id in self._unconfirmed_login_trees and (proc is None or proc.poll() is not None):
            return False  # 根进程已死但子孙退出失败，不能在重试时跳过它们
        if proc is None:
            # 已确认停止但中继清理失败的重试不能被旧 waiting 状态卡住。
            if acc_id in self._stopped_logins:
                return True
            # 重启后助手可能已脱离父进程继续运行，状态文件不足以安全杀 PID。
            return read_state(acc_id).get("status") not in ("opening", "waiting")
        if proc.poll() is None:
            if proc.pid == os.getpid():
                return False
            stopped = procs.terminate_tree(proc.pid, timeout=timeout, force=True)
            if not stopped.get("ok"):
                self._unconfirmed_login_trees.add(acc_id)
                return False  # 主进程退出也不能证明 WebView 子孙已释放 profile
            try:
                proc.wait(timeout=timeout)
            except (OSError, subprocess.TimeoutExpired):
                return False
            if proc.poll() is None:
                return False
        with self._lock:
            if self._procs.get(acc_id) is proc:
                self._procs.pop(acc_id, None)
        self._unconfirmed_login_trees.discard(acc_id)
        self._stopped_logins.add(acc_id)
        return True

    def delete_account(self, acc_id: str) -> dict:
        """admin/internal 唯一删号流程；退出未确认或路径不安全时保留账号。"""
        if not valid_account_id(acc_id):
            return {"ok": False, "error": "invalid account id"}
        with self._operation_lock:
            acc = self.store.get_account_metadata(acc_id)
            if not acc:
                return {"ok": True, "deleted": False}
            return self._purge_profile_state(acc_id, acc, delete_row=True)

    def cancel(self, acc_id: str) -> dict:
        """取消登录与删号共用停稳/加锁门；保留既有凭据与成功 profile。"""
        if not valid_account_id(acc_id):
            return {"ok": False, "error": "invalid account id"}
        with self._operation_lock:
            acc = self.store.get_account_metadata(acc_id)
            if not acc:
                return {"ok": True}
            from .platform.secrets import SecretsDecryptError

            keys_lost = False
            try:
                account = self.store.get_account(acc_id) or acc
            except SecretsDecryptError:
                account, keys_lost = acc, True
            status = str(read_state(acc_id).get("status") or "")
            purge = (not keys_lost and status != "success"
                     and effective_caps(str(acc.get("provider") or "")).persist_profile)
            # 不可解密不是「空占位账号」；绝不因取消登录而抹旧密文或删行。
            remove = not keys_lost and (
                not credential_mode.has_credentials(account) if purge
                else not credential_mode.has_any_login_state(account)
            )
            result = self._purge_profile_state(
                acc_id, acc, delete_row=remove, purge=purge or remove, cancelled=True,
            )
            if not result.get("ok"):
                return result
            return {"ok": True, "removed": True} if remove else {"ok": True}

    def _purge_profile_state(self, acc_id: str, acc: dict, *, delete_row: bool = False,
                             purge: bool = True, cancelled: bool = False) -> dict:
        """唯一清理门：确认助手/中继退出，双锁保护精确账号文件与可选删行。"""
        try:
            _cleanup_paths(acc_id)  # 终止进程/访问中继状态前先核验路径
            if not self._stop_login(acc_id):
                return {"ok": False, "error": "登录窗口退出未确认，请关闭窗口后重试"}
            from .relay_control import stop_relay
            if not stop_relay(str(acc.get("provider") or ""), acc_id, wait_exit=True):
                return {"ok": False, "error": "账号中继尚未退出，请稍后重试"}
            from .browser_session.state import RelayProcessLock

            relay_lock = RelayProcessLock(acc_id)
            if not relay_lock.acquire():
                return {"ok": False, "error": "账号中继仍被占用，请稍后重试"}
            try:
                profile = ProfileLock(acc_id, "login")
                if not profile.acquire(reclaim_dead=True):
                    return {"ok": False, "error": "账号浏览器配置仍被占用，请稍后重试"}
                try:
                    dirs, files = _cleanup_paths(acc_id)
                    if purge:
                        for path in dirs:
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
            finally:
                relay_lock.release()
        except (OSError, ValueError) as exc:
            self.logger.warning("账号清理未完成（%s）: %s", acc_id, type(exc).__name__)
            return {"ok": False, "error": "账号登录态清理失败，请关闭登录窗口后重试"}
        if delete_row:
            self._applied_success.discard(acc_id)
            try:
                self.registry.refresh(acc.get("provider") or None)
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("刷新账号池失败（不影响账号删除）: %s", exc)
        return {"ok": True, "deleted": delete_row}


