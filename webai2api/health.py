"""账号健康检查：定期验证 token 是否仍然有效，并缓存账号资料。

- DeepSeek：GET /api/v0/users/current（带 Bearer token）
- 智谱清言：先用 refresh_token 换 access_token，再 GET /chatglm/user-api/user/info
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from logging import Logger

from .store import Store
from .ua_hints import add_chromium_hints
from .web_meta import DEEPSEEK_CLIENT_VERSION


DESKTOP_BACKGROUND_DEFAULTS = {
    "periodic_health_enabled": "false",
    "qwen_prewarm_enabled": "false",
    "session_cleanup_enabled": "false",
}


def desktop_option_enabled(store: Store, key: str) -> bool:
    value = store.get_setting(key, DESKTOP_BACKGROUND_DEFAULTS[key])
    return str(value).strip().lower() in ("1", "true", "yes", "on")


DEFAULT_DEEPSEEK_UA = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:156.0) Gecko/20100101 Firefox/156.0"
)


def _parse_profile(account: dict) -> dict:
    """把 account['profile']（JSON 字符串）容错解析成 dict。"""
    raw = account.get("profile") or "{}"
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def deepseek_headers(account: dict) -> dict:
    """构造 DeepSeek 健康检查请求头。

    UA / x-device-model 优先取登录时记录的真实浏览器画像（profile.ua /
    profile.platform），缺失时回退默认 Firefox UA 与空 device-model。
    """
    base = "https://chat.deepseek.com"
    profile = _parse_profile(account)
    ua = str(profile.get("ua") or "").strip() or DEFAULT_DEEPSEEK_UA
    platform = str(profile.get("platform") or "").strip()
    headers = {
        "Authorization": f"Bearer {account.get('auth_token', '')}",
        "x-device-id": account.get("device_id", ""),
        "x-device-model": platform,
        "x-client-bundle-id": "com.deepseek.chat",
        "x-client-platform": "web",
        "x-client-version": DEEPSEEK_CLIENT_VERSION,
        "x-client-locale": "zh_CN",
        "x-client-timezone-offset": "28800",
        "User-Agent": ua,
        "Origin": base,
        "Referer": base + "/",
        "Accept": "*/*",
    }
    add_chromium_hints(headers, ua)
    if account.get("cookie"):
        headers["Cookie"] = account["cookie"]
    return headers


def _open_account(account: dict, req: urllib.request.Request, timeout: int):
    """按账号 egress 发起请求（与聊天链路保持同源出口）。

    direct → 强制忽略系统代理；system → 跟随系统；custom → 账号代理。
    """
    from urllib.parse import urlsplit

    from .egress import egress_opener

    host = urlsplit(req.full_url).hostname or ""
    opener = egress_opener(
        str(account.get("egress") or "system"),
        str(account.get("proxy") or ""),
        host,
    )
    return opener.open(req, timeout=timeout)


def _deepseek_check(account: dict, timeout: int = 15) -> tuple[str, dict, str, str]:
    base = "https://chat.deepseek.com"
    headers = deepseek_headers(account)
    req = urllib.request.Request(base + "/api/v0/users/current", headers=headers)
    with _open_account(account, req, timeout) as r:
        data = json.load(r)
    biz = (data.get("data") or {}).get("biz_data") or {}
    if not biz.get("id"):
        raise RuntimeError(data.get("msg") or "token 无效")
    # §5.10 PII 最小化：只留布尔标记，原始邮箱/手机号不落库
    profile = {
        "uid": biz.get("id", ""),
        "has_email": bool(biz.get("email")),
        "has_phone": bool(biz.get("mobile_number")),
    }
    return "ok", profile, "", ""


def _chatglm_check(account: dict, timeout: int = 15) -> tuple[str, dict, str, str]:
    from .adapters.chatglm.client import _build_headers
    from .adapters.chatglm.config import (
        DEFAULT_BASE_URL,
        SIGN_SECRET,
        _stable_device_id,
    )

    # 与聊天请求使用同一套账号级固定指纹，避免「同 token 换设备」的强风控信号
    def _prof() -> dict:
        raw = account.get("profile")
        if isinstance(raw, dict):
            return raw
        try:
            data = json.loads(raw or "{}")
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    prof = _prof()
    # 与聊天请求同源：profile.device_id > token 里的 device_id > 账号 id 派生
    dev_id = _stable_device_id(account)
    ua = str(prof.get("ua") or "")
    dev_model = str(prof.get("platform") or "")

    def _hdr(token: str) -> dict:
        return _build_headers(SIGN_SECRET, token, device_id=dev_id,
                              user_agent=ua, device_model=dev_model)

    refresh = account.get("auth_token", "")
    if not refresh:
        raise RuntimeError("缺少 refresh_token")
    req = urllib.request.Request(
        DEFAULT_BASE_URL + "/chatglm/user-api/user/refresh",
        data=b"{}",
        headers={**_hdr(refresh), "Content-Type": "application/json"},
        method="POST",
    )
    with _open_account(account, req, timeout) as r:
        data = json.load(r)
    result = data.get("result") or {}
    access = result.get("access_token") or ""
    if not access:
        raise RuntimeError(data.get("message") or "refresh_token 已失效")
    req2 = urllib.request.Request(
        DEFAULT_BASE_URL + "/chatglm/user-api/user/info",
        headers={**_hdr(access), "Accept": "application/json"},
    )
    with _open_account(account, req2, timeout) as r2:
        info = json.load(r2)
    res = info.get("result") or {}
    profile = {
        "uid": res.get("_id", result.get("user_id", "")),
        "has_nickname": bool(res.get("nickname")),
        "has_phone": bool(res.get("phone")),
        "has_avatar": bool(res.get("avatar")),
    }
    # 顺带把轮换后的 refresh_token 存回去
    new_refresh = result.get("refresh_token") or ""
    return "ok", profile, new_refresh, ""


def _kimi_refresh(account: dict, timeout: int = 15) -> tuple[str, str]:
    """用 refreshToken 换新 accessToken。返回 (access, refresh)，失败 ("","")。

    兼容老数据：0.1.19 及以前登录的 Kimi 账号可能把 refresh 存进了 auth_token，
    所以 settings_token 为空时，回退用 auth_token 试作 refresh。
    """
    refresh = str(account.get("settings_token") or "").strip()
    if not refresh:
        cand = str(account.get("auth_token") or "").strip()
        from .adapters.kimi.config import _is_refresh_jwt
        if _is_refresh_jwt(cand):
            refresh = cand
    if not refresh:
        return "", ""
    profile = _parse_profile(account)
    ua = str(profile.get("ua") or "").strip()
    headers = {
        "Authorization": f"Bearer {refresh}",
        "Accept": "application/json",
        "User-Agent": ua or DEFAULT_DEEPSEEK_UA,
        "Origin": "https://www.kimi.com",
        "Referer": "https://www.kimi.com/",
    }
    if account.get("cookie"):
        headers["Cookie"] = account["cookie"]
    req = urllib.request.Request(
        "https://www.kimi.com/api/auth/token/refresh", headers=headers)
    try:
        with _open_account(account, req, timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            # 凭证被拒 → 返回空串，上层走「请重新登录」口径
            return "", ""
        raise RuntimeError(f"kimi refresh 上游失败: HTTP {exc.code}") from exc
    except Exception as exc:  # noqa: BLE001
        # 网络故障不许包装成「凭证过期」：上抛后 _classify_error 归 network，
        # 周期检查才不会把好号标成 expired（2026-11-02 审查）
        raise RuntimeError(f"kimi refresh 网络失败: {exc}") from exc
    return (str(data.get("access_token") or ""),
            str(data.get("refresh_token") or ""))


def _kimi_check(account: dict, timeout: int = 15) -> tuple[str, dict, str, str]:
    """Kimi：GET /api/user（Bearer accessToken）。

    accessToken 只有 15 分钟有效，失败时自动用 refreshToken 续期并重试，
    第三个返回值是新的 access，第四个是新的 refresh（可能轮换），由上层写库。
    """
    token = str(account.get("auth_token") or "").strip()
    profile = _parse_profile(account)
    ua = str(profile.get("ua") or "").strip()
    from .adapters.kimi.config import _is_refresh_jwt
    # auth_token 里其实是 refresh → 不当它用，直接走续期
    usable = "" if _is_refresh_jwt(token) else token

    def _call(tok: str) -> dict:
        headers = {
            "Authorization": f"Bearer {tok}",
            "Accept": "application/json",
            "User-Agent": ua or DEFAULT_DEEPSEEK_UA,
            "Origin": "https://www.kimi.com",
            "Referer": "https://www.kimi.com/",
        }
        if account.get("cookie"):
            headers["Cookie"] = account["cookie"]
        req = urllib.request.Request("https://www.kimi.com/api/user", headers=headers)
        with _open_account(account, req, timeout) as r:
            return json.load(r)

    new_access = ""
    new_refresh = ""
    data: dict = {}
    if usable:
        try:
            data = _call(usable)
        except urllib.error.HTTPError as exc:
            if exc.code != 401:
                raise
            usable = ""
    if not usable:
        access, refresh = _kimi_refresh(account, timeout)
        if not access:
            raise RuntimeError("accessToken 已过期，且续期失败，请重新登录 Kimi")
        data = _call(access)
        new_access = access
        new_refresh = refresh

    user = data.get("data") if isinstance(data.get("data"), dict) else data
    uid = str(user.get("id") or user.get("user_id") or user.get("uid") or "")
    if not uid:
        raise RuntimeError(str(data.get("message") or "token 无效"))
    return "ok", {
        "uid": uid,
        "has_nickname": bool(user.get("name") or user.get("nickname")),
    }, new_access, new_refresh


def _qwen_refresh(account: dict, timeout: int = 15) -> str:
    """用登录 cookie 换新 access_token（GET /api/v2/auths/refresh）。"""
    cookie = str(account.get("cookie") or "").strip()
    if not cookie:
        return ""
    profile = _parse_profile(account)
    ua = str(profile.get("ua") or "").strip()
    headers = {
        "Accept": "application/json",
        "User-Agent": ua or DEFAULT_DEEPSEEK_UA,
        "Origin": "https://chat.qwen.ai",
        "Referer": "https://chat.qwen.ai/",
        "Cookie": cookie,
    }
    req = urllib.request.Request(
        "https://chat.qwen.ai/api/v2/auths/refresh", headers=headers)
    try:
        with _open_account(account, req, timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return ""
        raise RuntimeError(f"qwen refresh 上游失败: HTTP {exc.code}") from exc
    except Exception as exc:  # noqa: BLE001
        # 网络故障上抛（对齐 _kimi_refresh，2026-11-02 审查）
        raise RuntimeError(f"qwen refresh 网络失败: {exc}") from exc
    inner = data.get("data") if isinstance(data.get("data"), dict) else {}
    return str(inner.get("access_token") or "")


def _qwen_check(account: dict, timeout: int = 15) -> tuple[str, dict, str, str]:
    """通义千问：GET /api/v2/auths/（OpenWebUI 用户接口）。

    注意 Qwen 的信封：HTTP 200 也可能 {"success":false,...,"code":"Unauthorized"}，
    必须按 body 判断而不是状态码。
    """
    token = str(account.get("auth_token") or "").strip()
    if not token:
        raise RuntimeError("缺少 access_token，请先在面板登录通义千问")
    profile = _parse_profile(account)
    ua = str(profile.get("ua") or "").strip()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": ua or DEFAULT_DEEPSEEK_UA,
        "Origin": "https://chat.qwen.ai",
        "Referer": "https://chat.qwen.ai/",
    }
    if account.get("cookie"):
        headers["Cookie"] = account["cookie"]
    def _call(tok: str) -> dict:
        h = dict(headers)
        h["Authorization"] = f"Bearer {tok}"
        req = urllib.request.Request("https://chat.qwen.ai/api/v2/auths/", headers=h)
        with _open_account(account, req, timeout) as r:
            return json.load(r)

    new_token = ""
    try:
        data = _call(token)
    except urllib.error.HTTPError as exc:
        if exc.code != 401:
            raise
        data = {"success": False, "data": {"code": "Unauthorized"}}
    error = data.get("data") or data
    reason = str(error.get("code") or error.get("details") or "") if isinstance(error, dict) else ""
    if data.get("success") is False and reason.lower() in ("unauthorized", "401"):
        access = _qwen_refresh(account, timeout)
        if not access:
            raise RuntimeError("access_token 已过期，且续期失败，请重新登录通义千问")
        data = _call(access)
        new_token = access
    if data.get("success") is False:
        err = data.get("data") if isinstance(data.get("data"), dict) else data
        msg = str(err.get("code") or err.get("details") or "token 无效")
        if "unauth" in msg.lower():
            raise RuntimeError(f"access_token 已过期: {msg}")
        raise RuntimeError(msg)
    user = data.get("data") or data
    uid = str(user.get("id") or user.get("user_id") or "")
    if not uid:
        raise RuntimeError("token 无效（响应缺少用户 id）")
    return "ok", {
        "uid": uid,
        "has_email": bool(user.get("email")),
        "has_nickname": bool(user.get("name") or user.get("nickname")),
    }, new_token, ""


class UnsupportedHealthCheck(ValueError):
    """A provider without a dedicated check must never use another provider."""


def check_account(account: dict) -> tuple[str, dict, str, str]:
    provider = account.get("provider", "")
    if provider == "chatglm":
        return _chatglm_check(account)
    if provider == "kimi":
        return _kimi_check(account)
    if provider == "qwen":
        return _qwen_check(account)
    if provider == "deepseek":
        return _deepseek_check(account)
    raise UnsupportedHealthCheck("此平台不支持独立账号检查")


class HealthMonitor:
    """后台线程：每 N 分钟检查一次启用的账号。

    ``pool_of``（可选）：provider 名 → 池实例的查找函数，供周期检查的
    豁免守卫按池属性判定（``periodic_health_enabled=False`` 的池——录制式
    回放池——跳过，防烧站点额度并在账号里留下「健康检查」发言，Task 4）。
    不传（app.py 现签名）时退回按账号 ``profile.recording`` 判定——账号带
    录制配置 ⇔ 分派进 RecordedPool，两者充要。
    """

    def __init__(self, store: Store, logger: Logger, interval: int = 1800,
                 pool_of=None) -> None:
        self.store = store
        self.logger = logger
        self.interval = max(300, int(interval))
        self._pool_of = pool_of
        self.registry = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._active: set[str] = set()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="health", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def settings_changed(self) -> None:
        self._wake.set()

    def _periodic_exempt(self, account: dict) -> bool:
        """周期检查豁免守卫：池声明 periodic_health_enabled=False → 跳过。

        只影响 check_all（周期/批量口径）；池属性缺失按允许处理（向后兼容，
        既有各池不带该属性时行为逐点不变）。池查找函数未注入时退回按账号
        profile.recording 判定（app.py 现签名下周期循环的唯一可用口径）。
        """
        prov = str(account.get("provider") or "").strip()
        if not prov:
            return False
        if self._pool_of is not None:
            try:
                pool = self._pool_of(prov)
            except Exception:  # noqa: BLE001
                return False
            return pool is not None and not getattr(
                pool, "periodic_health_enabled", True
            )
        try:
            from .adapters.recorded.pool import account_recording

            return account_recording(account) is not None
        except Exception:  # noqa: BLE001
            return False

    def check_all(self, only_stale: bool = False) -> list[dict]:
        from concurrent.futures import ThreadPoolExecutor
        from .adapters.base import account_enabled, account_ready
        from .providers import provider_disabled_set

        if self._stop.is_set() or (only_stale and not self._enabled()):
            return []
        disabled = provider_disabled_set(self.store)
        cooling = self.registry.cooldowns() if self.registry else {}
        eligible = []
        skipped = 0
        for account in self.store.list_accounts():
            if (not account_enabled(account) or account.get("provider") in disabled
                    or account["id"] in cooling or account.get("provider") == "yuanbao"):
                continue
            # 占位账号（登录中/无凭证）不发真实上游请求，避免误判过期。
            if not account_ready(account):
                continue
            if only_stale and time.time() - float(account.get("checked_at") or 0) < self.interval:
                continue
            if self._periodic_exempt(account):
                # 录制式池豁免（返回形状保持 list[{"id","status"}] 不变，
                # 跳过只计数落日志，不给调用方加新字段）
                skipped += 1
                continue
            eligible.append(account)
        if skipped:
            self.logger.info(
                "健康检查跳过 %d 个录制式账号", skipped
            )
        if not eligible:
            return []
        # 并发检查：单账号 15s 超时下串行要 N×15s，check-all 按钮体感明显；
        # store 共享连接自带锁，落库线程安全。executor.map 保持结果顺序
        workers = min(4, len(eligible))
        with ThreadPoolExecutor(max_workers=workers,
                                thread_name_prefix="health") as ex:
            results = ex.map(lambda a: self.check_one(a, periodic=only_stale), eligible)
            return [r for r in results if r["status"] != "skipped"]

    def _enabled(self) -> bool:
        return desktop_option_enabled(self.store, "periodic_health_enabled")

    def check_one(self, account: dict, *, periodic: bool = False, manual: bool = False) -> dict:
        """Share one in-flight guard across the timer, batch and single-account actions."""
        aid = account["id"]

        def skipped(reason: str, error: str) -> dict:
            return {"id": aid, "status": "skipped", "health_kept": True,
                    "reason": reason, "error": error}

        with self._lock:
            if aid in self._active:
                return skipped("check_busy", "该账号正在检查中")
            self._active.add(aid)
        try:
            if self._stop.is_set() or (periodic and not self._enabled()):
                return skipped("check_cancelled", "已停止自动检查")
            if manual or periodic:
                from .adapters.base import account_ready
                from .providers import provider_disabled_set

                if account.get("provider") in provider_disabled_set(self.store) or not account.get("enabled"):
                    return skipped("account_disabled", "请先启用对应的平台和账号")
                if account.get("provider") == "yuanbao" or self._periodic_exempt(account):
                    return skipped("unsupported", "此平台不支持独立账号检查")
                if account.get("health") == "keys_lost" or not account_ready(account):
                    return skipped("account_unavailable", "该账号没有可用的登录资料")
                if manual and self.registry and self.registry.cooldowns().get(aid):
                    return skipped("pool_cooling", "账号冷却中，请稍后再试")
            return self._check_one(account, manual=manual)
        except UnsupportedHealthCheck:
            return skipped("unsupported", "此平台不支持独立账号检查")
        finally:
            with self._lock:
                self._active.discard(aid)

    def _check_one(self, account: dict, *, manual: bool) -> dict:
        try:
            status, profile, new_token, new_refresh = check_account(account)
        except UnsupportedHealthCheck:
            raise
        except urllib.error.HTTPError as exc:
            return self._record_failure(account, exc, f"http_{exc.code}")
        except Exception as exc:  # noqa: BLE001
            self.logger.warning("健康检查失败: %s", type(exc).__name__)
            return self._record_failure(account, exc, "error")
        if profile:
            self.store.merge_account_profile(account["id"], profile)
        self.store.set_account_health(
            account["id"], status, None,
            new_token or None, new_refresh or None)
        if self.registry:
            self.registry.invalidate_accounts(account["provider"])
        result = {"id": account["id"], "status": status}
        if manual:
            result["profile"] = profile
        return result

    def _record_failure(self, account: dict, exc: Exception, fallback: str) -> dict:
        """周期检查的失败落库口径与手动检查对齐（2026-11-02）：

        失败 ≠ 凭证过期——403 可能是风控、超时/DNS/代理失败只是网络抖动，
        此前一律写 expired/error，一次抖动就把好号踢出轮询（兜底层最长
        一个检查周期）。与 admin_api 手动检查同款：只有 auth 类才写
        expired，其余保持 health 原状，等下次检查或真实请求再验证。
        """
        from .errors import classify_failure

        # Classify HTTP failures by the actual status, never by site-provided wording.
        failure = classify_failure(RuntimeError(str(exc.code))
                                   if isinstance(exc, urllib.error.HTTPError) else exc)
        expired = failure.reason == "upstream_auth"
        if expired:
            self.store.set_account_health(account["id"], "expired")
            if self.registry:
                self.registry.invalidate_accounts(account["provider"])
        return {
            "id": account["id"],
            "status": "expired" if expired else fallback,
            "health_kept": not expired,
            "reason": failure.reason,
            "error": failure.template,
        }

    def _run(self) -> None:
        # Disabled is an indefinite, interruptible wait. Changing the preference
        # wakes the worker without a restart. Shutdown also interrupts startup.
        delay = 20
        while not self._stop.is_set():
            self._wake.clear()
            if self._stop.is_set():
                return
            try:
                if self._wake.wait(delay if self._enabled() else None):
                    delay = 20
                    continue
                self.check_all(only_stale=True)
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("健康检查循环异常: %s", type(exc).__name__)
                self._wake.wait(self.interval)
                delay = 20
                continue
            delay = self.interval
