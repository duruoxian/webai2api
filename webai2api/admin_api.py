"""管理面板后端 API（/admin/api/*），中文界面用。

鉴权：密码登录后发放随机 token，放在 X-Admin-Token 头里。
token 有有效期（默认 12 小时），并且登录失败有简单限速。
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
import time
from logging import Logger
from typing import Any

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from . import __version__
from .health import DESKTOP_BACKGROUND_DEFAULTS, HealthMonitor
from .providers import (
    COMPAT_TOOL_PROTOS,
    MAX_LIMITS,
    PROVIDER_META,
    PROVIDER_MODELS,
    STATIC_PROVIDERS,
    ProviderRegistry,
    compat_tool_proto,
    infer_provider,
    provider_disabled_set,
    set_compat_tool_proto,
    set_provider_enabled,
)
from .store import Store

router = APIRouter(prefix="/admin/api")

TOKEN_TTL = 12 * 3600  # token 有效期
_MAX_FAILS = 8  # 连续失败上限
_FAIL_WINDOW = 300  # 失败统计窗口（秒）


class _TokenStore:
    """进程内 token 表 + 登录失败限速。"""

    def __init__(self) -> None:
        self._tokens: dict[str, float] = {}
        self._fails: list[float] = []

    def issue(self) -> str:
        tok = secrets.token_hex(24)
        self._tokens[tok] = time.time() + TOKEN_TTL
        # 顺手清理过期 token
        now = time.time()
        for k in [k for k, exp in self._tokens.items() if exp < now]:
            self._tokens.pop(k, None)
        return tok

    def valid(self, tok: str) -> bool:
        exp = self._tokens.get(tok)
        if not exp:
            return False
        if exp < time.time():
            self._tokens.pop(tok, None)
            return False
        return True

    def revoke(self, tok: str) -> None:
        self._tokens.pop(tok, None)

    def rate_limited(self) -> bool:
        now = time.time()
        self._fails = [t for t in self._fails if now - t < _FAIL_WINDOW]
        return len(self._fails) >= _MAX_FAILS

    def note_fail(self) -> None:
        self._fails.append(time.time())

    def note_ok(self) -> None:
        self._fails.clear()


_TOKENS = _TokenStore()


def _to_bool(v: Any) -> bool:
    """面板/前端传来的布尔容忍归一：字符串 "false" 不能当真值。

    此前 `1 if v else 0`——JSON 里 "false"/"0" 是非空字符串 → 真值，
    想「禁用」反而变成「启用」（2026-11-02 审查）。
    """
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _range_window(
    range_key: str, start: str = "", end: str = ""
) -> tuple[float | None, float | None]:
    """把面板选择的时间范围换算成 (起始, 结束) 时间戳（本地时区）。"""
    import datetime as _dt

    now = _dt.datetime.now()
    key = (range_key or "all").strip().lower()

    def _end_of(day: _dt.datetime) -> float:
        return (day + _dt.timedelta(days=1)).timestamp() - 0.001

    if key == "today":
        d = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return d.timestamp(), None
    if key == "7d":
        return (now - _dt.timedelta(days=7)).timestamp(), None
    if key == "30d":
        return (now - _dt.timedelta(days=30)).timestamp(), None
    if key == "month":
        d = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return d.timestamp(), None
    if key == "custom":
        try:
            s = _dt.datetime.strptime(start.strip(), "%Y-%m-%d")
        except Exception:
            return None, None
        e = None
        if end.strip():
            try:
                e = _end_of(_dt.datetime.strptime(end.strip(), "%Y-%m-%d"))
            except Exception:
                e = None
        return s.timestamp(), e
    return None, None


def create_admin_router(
    store: Store, registry: ProviderRegistry, login_mgr, logger: Logger
) -> APIRouter:
    # 函数内创建 router（遮蔽模块级单例）：模块级 router 在多个 app 实例
    # 共存时（测试/热重载）闭包捕获旧 store，先注册先匹配 → 泄漏
    router = APIRouter(prefix="/admin/api")
    toks = _TOKENS
    network_lock = threading.Lock()
    network_snapshot = {}
    network_until = 0.0

    def network_status():
        # Network diagnostics can spawn PowerShell and wait on local services.
        # Coalesce concurrent clients, including when the result is empty.
        nonlocal network_snapshot, network_until
        with network_lock:
            if time.monotonic() >= network_until:
                network_snapshot = _network_status()
                network_until = time.monotonic() + 30
            return network_snapshot

    def _guard(request: Request):
        # 2026-11-28 用户拍板：面板不再有密码/登录页。/admin/api 全部由
        # app 中间件限制为本机访问（含 Host 白名单防 DNS 重绑定），
        # 非本机请求根本到不了这里——token 校验随之退役。
        # /login 端点与 token 签发保留（兼容旧面板的请求形状）。
        return None

    async def _json(request: Request) -> dict | None:
        try:
            b = await request.json()
            return b if isinstance(b, dict) else None
        except Exception:
            return None

    async def _incompatible_models(accounts: list[str], models: list[str]) -> str:
        """勾选了账号时，模型必须属于这些账号的平台。"""
        if not accounts or not models:
            return ""
        accs = await run_in_threadpool(store.list_accounts)
        chosen = set(accounts)
        provs = {a["provider"] for a in accs if a["id"] in chosen}
        bad = [m for m in models if infer_provider(m) not in provs]
        if not bad:
            return ""
        return (
            "模型 "
            + "、".join(bad)
            + " 需要对应平台的账号；请先勾选该平台的账号，或取消这些模型。"
        )

    @router.get("/login/mode")
    async def login_mode():
        """登录页公开读取：是否已开启免密（不含任何敏感信息，无需鉴权）。"""
        enabled = str(await run_in_threadpool(
            store.get_setting, "no_password_login", "false"
        )).strip().lower() in ("1", "true", "yes", "on")
        return {"ok": True, "no_password": enabled}

    @router.post("/login")
    async def login(request: Request):
        if toks.rate_limited():
            return {"ok": False, "error": "尝试过于频繁，请稍后再试"}
        body = await _json(request)
        if body is None:
            return {"ok": False, "error": "请求格式错误"}
        pw = str(body.get("password", ""))
        expect = await run_in_threadpool(store.get_setting, "admin_password", "admin")
        no_pw = str(body.get("no_password", "")).strip().lower() in ("1", "true", "yes", "on")
        # 免密登录：必须已在设置里开启，且客户端显式声明 no_password。
        # 开关默认关；只有先用密码登录进面板才能打开它。
        enabled = str(await run_in_threadpool(
            store.get_setting, "no_password_login", "false"
        )).strip().lower() in ("1", "true", "yes", "on")
        bypass = bool(no_pw and enabled)
        if not bypass and not hmac.compare_digest(
            pw.encode("utf-8"), str(expect).encode("utf-8")
        ):
            toks.note_fail()
            return {"ok": False, "error": "密码错误"}
        toks.note_ok()
        return {
            "ok": True,
            "token": toks.issue(),
            "no_password": bypass,
            # 必须 encode：str 对 str 的 compare_digest 遇非 ASCII 密码
            # 抛 TypeError → 正确密码也 500，面板永久锁死（2026-11-01 审计）
            "default_password": hmac.compare_digest(
                str(expect).encode("utf-8"), b"admin"
            ),
        }

    @router.post("/logout")
    async def logout(request: Request):
        toks.revoke(request.headers.get("x-admin-token", ""))
        return {"ok": True}

    @router.get("/state")
    async def state(
        request: Request,
        range: str = "all",
        start: str = "",
        end: str = "",
        limit: int = 50,
        offset: int = 0,
        key_id: str = "",
        account_id: str = "",
        status: str = "",
        include_network: bool = True,
    ):
        g = _guard(request)
        if g:
            return g
        accounts = await run_in_threadpool(store.list_accounts)
        since_ts, until_ts = _range_window(range, start, end)
        limit = max(1, min(int(limit or 50), 500))
        offset = max(0, int(offset or 0))
        catalog = await run_in_threadpool(registry.model_catalog)
        from . import models_config

        model_config = await run_in_threadpool(models_config.load)
        model_records = {
            str(mid): {
                **entry,
                "quality": models_config.quality(str(mid)),
                "meta": models_config.model_meta(str(mid)),
            }
            for mid, entry in (model_config.get("models", {}) or {}).items()
            if isinstance(entry, dict)
        }
        state_settings = await run_in_threadpool(store.get_many, STATE_SETTING_DEFAULTS)
        model_defaults = {
            str(provider): str((platform or {}).get("default_model") or "")
            for provider, platform in (model_config.get("platforms", {}) or {}).items()
            if isinstance(platform, dict)
        }
        for provider in model_defaults:
            if not model_defaults[provider]:
                model_defaults[provider] = await run_in_threadpool(
                    models_config.default_model, provider
                )
        qwen_registry_default = await run_in_threadpool(
            models_config.default_model, "qwen"
        )
        model_defaults["qwen"] = qwen_registry_default or "qwen3.8-max"
        persisted_qwen_default = str(
            state_settings.get("qwen_default_model") or ""
        ).strip()
        if not persisted_qwen_default:
            # Display-only sync: never persist the resolved registry default.
            state_settings["qwen_default_model"] = model_defaults["qwen"]
        elif persisted_qwen_default != model_defaults["qwen"]:
            logger.warning(
                "保留已保存的 Qwen 默认模型 %s；注册表默认值为 %s",
                persisted_qwen_default, model_defaults["qwen"],
            )
        return {
            "ok": True,
            "range": range,
            "catalog_empty": bool(model_config.get("catalog_empty")),
            "version": __version__,
            "accounts": await run_in_threadpool(_safe_accounts, accounts),
            "providers": await run_in_threadpool(_provider_cards, store, accounts),
            "login": {a["id"]: login_mgr.state(a["id"]) for a in accounts},
            # Key 明文只走 /keys/{id}/reveal（回环 + no-store）；列表恒掩码
            "keys": await run_in_threadpool(_panel_keys, store, catalog),
            "models": [m["id"] for m in catalog],
            "model_providers": {m["id"]: infer_provider(m["id"]) for m in catalog},
            # 面板编辑与 OpenCode 片段使用完整 v2 目录，不改变 models 的既有筛选语义。
            "model_records": model_records,
            "model_defaults": model_defaults,
            "usage": await run_in_threadpool(store.usage_summary, since_ts, until_ts),
            "today": await run_in_threadpool(store.today_summary),
            "account_recent_errors": await run_in_threadpool(
                store.recent_account_errors
            ),
            "cooldowns": await run_in_threadpool(registry.cooldowns),
            "network": await run_in_threadpool(network_status) if include_network else {},
            "key_usage": await run_in_threadpool(store.key_usage_map),
            "recent": await run_in_threadpool(
                store.recent_usage, limit, offset, status, "", key_id, account_id
            ),
            "recent_total": await run_in_threadpool(
                store.count_usage, "", status, key_id, account_id
            ),
            "recent_limit": limit,
            "recent_offset": offset,
            "settings": {
                # 设置键一次批量读取；Qwen 空设置显示注册表默认值但不写回用户设置。
                **state_settings,
                "admin_password": "******",
            },
        }

    # ── 账号 ──
    @router.post("/accounts")
    async def add_account(request: Request):
        g = _guard(request)
        if g:
            return g
        b = await _json(request)
        if b is None:
            return {"ok": False, "error": "请求格式错误"}
        from .providers import PUBLIC_PROVIDERS

        if str(b.get("provider", "deepseek")).strip().lower() not in PUBLIC_PROVIDERS:
            return {"ok": False, "error": "该平台暂未开放"}
        acc = await run_in_threadpool(
            store.add_account,
            b.get("provider", "deepseek"),
            b.get("name", "未命名账号"),
            {
                "auth_token": b.get("auth_token", ""),
                "device_id": b.get("device_id", ""),
                "settings_token": b.get("settings_token", ""),
                "cookie": b.get("cookie", ""),
                "proxy": b.get("proxy", ""),
                "egress": b.get("egress", "system"),
            },
            b.get("note", ""),
        )
        await run_in_threadpool(registry.refresh, acc.get("provider"))
        return {"ok": True, "account": await run_in_threadpool(_safe_account, acc)}

    # ── 自定义站点（OpenAI 兼容）──
    @router.post("/providers/custom")
    async def create_custom_provider(request: Request):
        """填 地址 + Key 就能接入一个新站点：自动探测模型、登记路由、建池。

        只收 OpenAI 兼容站（标准 ``/chat/completions``）。网页版站点（无 API）
        不能走这条——它们各有自己的登录态与协议，需要专门适配器。
        """
        g = _guard(request)
        if g:
            return g
        b = await _json(request)
        if b is None:
            return {"ok": False, "error": "请求格式错误"}

        import re as _re

        from . import models_config
        from .adapters.openai_compat.client import OpenAICompatClient
        from .adapters.openai_compat.config import OpenAICompatConfig
        from .providers import STATIC_PROVIDERS

        prov = str(b.get("name") or "").strip().lower()
        if not _re.fullmatch(r"[a-z][a-z0-9_-]{1,23}", prov):
            return {"ok": False, "error": "名称需 2-24 位，字母开头，只含小写字母/数字/-/_"}
        if prov in STATIC_PROVIDERS:
            return {"ok": False, "error": f"{prov} 是内置平台名，换一个"}
        base_url = str(b.get("base_url") or "").strip()
        api_key = str(b.get("api_key") or "").strip()
        if not base_url.startswith(("http://", "https://")):
            return {"ok": False, "error": "地址必须以 http:// 或 https:// 开头"}
        # 工具协议三态（可选）：显式指定则校验后以请求为准
        req_proto = str(b.get("tool_proto") or "").strip().lower()
        if req_proto and req_proto not in COMPAT_TOOL_PROTOS:
            return {
                "ok": False,
                "error": f"tool_proto 必须是 {'/'.join(COMPAT_TOOL_PROTOS)} 之一",
            }

        # 先探测模型：这是「自动识别该站模型」的入口；失败才用请求里手填的清单
        probe = OpenAICompatClient(
            OpenAICompatConfig(provider=prov, base_url=base_url, api_key=api_key),
            logger,
        )
        models = await run_in_threadpool(probe.list_models)
        probed = bool(models)
        if not models:
            models = [
                str(x).strip() for x in (b.get("models") or []) if str(x).strip()
            ]
        if not models:
            return {
                "ok": False,
                "error": "模型清单探测失败（站点无 /models 或 Key 无效），"
                         "请在 models 里手填至少一个模型名",
            }

        # 顺手探测工具支持：发一个带最小 tools 的最小请求，短超时全兜底。
        # 明确 4xx（多半是 chat-only API 不认 tools）且用户没指定协议时，
        # 直接落 pseudo——省得用户接完站还得手动解释「这站不支持工具」。
        tool_support = await run_in_threadpool(
            _probe_tool_support,
            OpenAICompatConfig(
                provider=prov, base_url=base_url, api_key=api_key
            ).chat_url,
            api_key,
            models[0],
        )
        if req_proto:
            await run_in_threadpool(set_compat_tool_proto, store, prov, req_proto)
        elif tool_support is False:
            await run_in_threadpool(set_compat_tool_proto, store, prov, "pseudo")
        actual_proto = await run_in_threadpool(compat_tool_proto, store, prov)

        acc = await run_in_threadpool(
            store.add_account,
            prov,
            b.get("account_name") or prov,
            {"auth_token": api_key, "base_url": base_url},
            b.get("note", ""),
        )
        await run_in_threadpool(models_config.register_provider, prov, models)
        await run_in_threadpool(registry.ensure_pool, prov)
        await run_in_threadpool(registry.refresh, prov)
        return {
            "ok": True,
            "provider": prov,
            "account": await run_in_threadpool(_safe_account, acc),
            "models": models,
            "probed": probed,
            "tool_support": tool_support,
            "tool_proto": actual_proto,
        }

    @router.get("/providers")
    async def list_providers(request: Request):
        """可用平台：内置四家 + 已接入的自定义站点。"""
        g = _guard(request)
        if g:
            return g
        from .providers import STATIC_PROVIDERS

        custom = await run_in_threadpool(store.list_providers)
        return {
            "ok": True,
            "builtin": list(STATIC_PROVIDERS),
            "custom": [p for p in custom if p not in STATIC_PROVIDERS],
        }

    @router.post("/providers/toggle")
    async def toggle_provider(request: Request):
        """供应商卡片上的平台级启停开关。"""
        g = _guard(request)
        if g:
            return g
        b = await _json(request)
        if b is None:
            return {"ok": False, "error": "请求格式错误"}
        prov = str(b.get("provider") or "").strip().lower()
        # 可操作范围：内置四家 ∪ 库里出现过的自定义站点
        db_provs = set(await run_in_threadpool(store.list_providers))
        if prov not in (set(STATIC_PROVIDERS) | db_provs):
            return {"ok": False, "error": "未知平台"}
        enabled = _to_bool(b.get("enabled"))
        await run_in_threadpool(set_provider_enabled, store, prov, enabled)
        logger.info("供应商开关：%s → %s", prov, "启用" if enabled else "停用")
        return {"ok": True, "provider": prov, "enabled": enabled}

    @router.post("/providers/toolproto")
    async def set_tool_proto(request: Request):
        """自定义站点工具协议切换：auto / pseudo / native。

        改完立即触发该平台的池刷新——GenericClientPool.refresh() 会重跑
        build_config（其中从 settings 读最新协议），运行中的客户端即刻按
        新协议工作，无需重启程序。内置四家没有这个概念，一律拒绝。
        """
        g = _guard(request)
        if g:
            return g
        b = await _json(request)
        if b is None:
            return {"ok": False, "error": "请求格式错误"}
        prov = str(b.get("provider") or "").strip().lower()
        proto = str(b.get("proto") or "").strip().lower()
        if prov in STATIC_PROVIDERS:
            return {"ok": False, "error": "内置平台不支持切换"}
        db_provs = set(await run_in_threadpool(store.list_providers))
        if prov not in db_provs:
            return {"ok": False, "error": "未知平台"}
        # 录制式供应商（任一账号 profile 含 recording）固定伪桥接：回放没有
        # 上游 tools 概念（工具清单每轮注入协议），协议不可切换（Task 5）
        accs = await run_in_threadpool(store.list_accounts, prov)
        if any(_account_recording(a) is not None for a in accs):
            return {"ok": False, "error": "录制式供应商固定伪桥接"}
        if proto not in COMPAT_TOOL_PROTOS:
            return {
                "ok": False,
                "error": f"proto 必须是 {'/'.join(COMPAT_TOOL_PROTOS)} 之一",
            }
        await run_in_threadpool(set_compat_tool_proto, store, prov, proto)
        await run_in_threadpool(registry.refresh, prov)
        logger.info("工具协议切换：%s → %s", prov, proto)
        return {"ok": True, "provider": prov, "proto": proto}

    # ── 录制式接入（网页版站点，无 API）──
    @router.post("/recorded/inspect")
    async def recorded_inspect(request: Request):
        """HAR + 提示词样例 → 聊天请求候选（全脱敏，供向导选请求/文本路径）。

        只读纯推断，不落库。prompt_sample 必须非空——空串会匹配所有合格
        POST，向导第一步就被拦下比选出假候选友好。
        """
        g = _guard(request)
        if g:
            return g
        b = await _json(request)
        if b is None:
            return {"ok": False, "error": "请求格式错误"}
        prompt_sample = str(b.get("prompt_sample") or "")
        if not prompt_sample.strip():
            return {"ok": False, "error": "请填入你在该站发送的原话"}
        har, err = _parse_har_payload(b.get("har"))
        if err:
            return {"ok": False, "error": err}

        def _build() -> dict:
            from .recorded.infer import candidate_requests, redact, text_candidates

            cands = candidate_requests(har, prompt_sample)
            if not cands:
                return {
                    "ok": False,
                    "error": "没找到包含该提示词的请求，确认 HAR 来自这次对话",
                }
            out = []
            for i, cand in enumerate(cands):
                preview = "\n".join(
                    cand["resp_text"].splitlines()[:_RECORDED_PREVIEW_LINES]
                )
                out.append({
                    "index": i,
                    "url": cand["url"],
                    "method": "POST",
                    "parser": cand["parser"],
                    "body_masked": redact(cand["body_text"]),
                    "headers_masked": redact(
                        json.dumps(cand["req_headers"], ensure_ascii=False)
                    ),
                    "resp_masked": redact(preview),
                    "text_candidates": text_candidates(
                        cand["resp_text"], cand["parser"]
                    ),
                })
            return {"ok": True, "candidates": out}

        return await run_in_threadpool(_build)

    @router.post("/recorded/create")
    async def recorded_create(request: Request):
        """向导确认后落库：服务端用**未脱敏**原始 HAR 重建 profile → 账号 + 登记 + 建池。

        面板只有脱敏副本，录制配置永远以服务端从原始 HAR 的重建为准；密钥
        只进账号列并以 cred_slots 槽位引用，profile 永无明文。校验链：名/
        非 STATIC/同 provider 已有录制配置拒绝/index 与 text_path 合法。
        """
        g = _guard(request)
        if g:
            return g
        b = await _json(request)
        if b is None:
            return {"ok": False, "error": "请求格式错误"}
        prompt_sample = str(b.get("prompt_sample") or "")
        if not prompt_sample.strip():
            return {"ok": False, "error": "请填入你在该站发送的原话"}
        har, err = _parse_har_payload(b.get("har"))
        if err:
            return {"ok": False, "error": err}
        import re as _re

        from . import models_config

        prov = str(b.get("provider") or "").strip().lower()
        if not _re.fullmatch(r"[a-z][a-z0-9_-]{1,23}", prov):
            return {"ok": False, "error": "名称需 2-24 位，字母开头，只含小写字母/数字/-/_"}
        if prov in STATIC_PROVIDERS:
            return {"ok": False, "error": f"{prov} 是内置平台名，换一个"}
        accounts = await run_in_threadpool(store.list_accounts, prov)
        if any(_account_recording(a) is not None for a in accounts):
            return {"ok": False, "error": "该供应商已有录制配置，换一个名字或先删除"}
        try:
            index = int(b.get("index"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "候选序号无效，请重新从向导列表选择"}
        text_path = str(b.get("text_path") or "").strip()
        models = [str(x).strip() for x in (b.get("models") or []) if str(x).strip()]
        if not models:
            models = ["web"]

        def _wire() -> dict:
            from .recorded.infer import candidate_requests, text_candidates

            cands = candidate_requests(har, prompt_sample)
            if index < 0 or index >= len(cands):
                return {"ok": False, "error": "候选序号无效，请重新从向导列表选择"}
            cand = cands[index]
            paths = {
                t["path"]
                for t in text_candidates(cand["resp_text"], cand["parser"])
            }
            if not text_path or text_path not in paths:
                return {"ok": False, "error": "文本路径不在该候选的路径清单里，请重新选择"}
            recording, auth_token, cookie = _recorded_profile(
                cand, text_path, models, prompt_sample
            )
            store.add_account(
                prov,
                prov,
                {
                    "auth_token": auth_token,
                    "cookie": cookie,
                    # profile 列 = 完整 profile 对象，录制配置在 recording 键下
                    # （Task 1 的 store 契约；分派/守卫都按 profile.recording 判定）
                    "profile": {"recording": recording},
                },
                "录制接入",
            )
            models_config.register_provider(prov, models)
            registry.ensure_pool(prov)
            registry.refresh(prov)
            logger.info("录制式接入：%s（模型 %s）", prov, ",".join(models))
            return {"ok": True, "provider": prov, "models": models}

        return await run_in_threadpool(_wire)

    @router.put("/accounts/{account_id}")
    async def update_account(account_id: str, request: Request):
        g = _guard(request)
        if g:
            return g
        b = await _json(request)
        if b is None:
            return {"ok": False, "error": "请求格式错误"}
        fields = {
            k: b[k]
            for k in (
                "name",
                "auth_token",
                "device_id",
                "settings_token",
                "cookie",
                "enabled",
                "note",
                "proxy",
                "egress",
            )
            if k in b
        }
        acc0 = await run_in_threadpool(store.get_account_metadata, account_id)
        if "egress" in fields:
            from .egress import normalize_egress

            fields["egress"] = normalize_egress(str(fields["egress"]))
        # 凭证有变化 → 重新检查
        if any(
            k in fields for k in ("auth_token", "device_id", "settings_token", "cookie")
        ):
            fields["health"] = ""
            fields["checked_at"] = 0.0
        if "enabled" in fields:
            fields["enabled"] = 1 if _to_bool(fields["enabled"]) else 0
        await run_in_threadpool(
            store.update_account, account_id,
            recover_credentials=any(k in fields for k in (
                "auth_token", "device_id", "settings_token", "cookie"
            )),
            **fields,
        )
        await run_in_threadpool(
            registry.refresh, acc0.get("provider") if acc0 else None
        )
        return {"ok": True}

    @router.post("/accounts/{account_id}/check")
    async def check_account(account_id: str, request: Request):
        g = _guard(request)
        if g:
            return g
        monitor = getattr(request.app.state, "health_monitor", None)
        if monitor is None:
            monitor = HealthMonitor(store, logger)
            monitor.registry = registry
            request.app.state.health_monitor = monitor
        try:
            acc = await run_in_threadpool(store.get_account, account_id)
            if not acc:
                return {"ok": False, "error": "账号不存在"}
            result = await run_in_threadpool(monitor.check_one, acc, manual=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("本机账号检查异常: %s", type(exc).__name__)
            return {"ok": False, "error": "检查失败，请核对本地账号资料",
                    "reason": "internal_error", "health_kept": True}
        if result["status"] == "ok":
            return {"ok": True, "status": "ok", "profile": _sanitize_profile(result["profile"])}
        return {"ok": False, **result}

    @router.post("/accounts/check-all")
    async def check_all_accounts(request: Request):
        g = _guard(request)
        if g:
            return g
        monitor = getattr(request.app.state, "health_monitor", None)
        if monitor is None:
            return {"ok": False, "error": "健康检查未启动"}
        results = await run_in_threadpool(monitor.check_all)
        return {"ok": True, "results": results}

    @router.delete("/accounts/{account_id}")
    async def delete_account(account_id: str, request: Request):
        g = _guard(request)
        if g:
            return g
        from .login import valid_account_id

        if not valid_account_id(account_id):
            return JSONResponse(status_code=400, content={"ok": False, "error": "invalid account id"})
        result = await run_in_threadpool(login_mgr.delete_account, account_id)
        return JSONResponse(status_code=200 if result.get("ok") else 409, content=result)

    # ── 风险指标 ──
    @router.post("/proxy/test")
    async def proxy_test(request: Request):
        """测试代理连通性并返回出口 IP（用于配代理时自检）。"""
        g = _guard(request)
        if g:
            return g
        b = await _json(request)
        if b is None:
            return {"ok": False, "error": "请求格式错误"}
        proxy_url = str(b.get("proxy") or "").strip()
        if not proxy_url:
            return {"ok": False, "error": "请先填写代理地址"}
        return await run_in_threadpool(_proxy_probe, proxy_url)

    @router.get("/risk")
    async def risk_metrics(request: Request):
        """每账号的风控相关指标：会话创建/删除、缓存命中率、限流次数、日用量。"""
        g = _guard(request)
        if g:
            return g
        items: list[dict] = []
        for ac in await run_in_threadpool(registry.all_accounts):
            client = getattr(ac, "client", None)
            # 风险指标：走 AccountClient 的差量持久化（当日累计跨重启保留）
            if hasattr(ac, "persist_and_display_risk"):
                try:
                    stats = await run_in_threadpool(ac.persist_and_display_risk)
                except Exception:  # noqa: BLE001
                    stats = {}
            elif client is not None and hasattr(client, "risk_stats"):
                try:
                    stats = client.risk_stats()
                except Exception:  # noqa: BLE001
                    stats = {}
            else:
                stats = {}
            if hasattr(ac, "daily_used"):
                try:
                    stats["daily_count"] = int(await run_in_threadpool(ac.daily_used))
                except Exception:  # noqa: BLE001
                    stats["daily_count"] = int(getattr(ac, "_daily_count", 0) or 0)
            else:
                stats["daily_count"] = int(getattr(ac, "_daily_count", 0) or 0)
            stats["daily_limit"] = int(getattr(ac, "daily_limit", 0) or 0)
            stats["cooldown_left"] = (
                int(ac.cooldown_left()) if hasattr(ac, "cooldown_left") else 0
            )
            items.append(
                {
                    "id": ac.account.get("id", ""),
                    "name": ac.account.get("name", ""),
                    "provider": ac.account.get("provider", ""),
                    "proxy": bool(ac.account.get("proxy")),
                    "egress": ac.account.get("egress", "system"),
                    "stats": stats,
                }
            )
        return {"ok": True, "accounts": items}

    # ── 浏览器登录 ──
    @router.post("/accounts/{account_id}/login")
    async def browser_login(account_id: str, request: Request):
        g = _guard(request)
        if g:
            return g
        return await run_in_threadpool(login_mgr.start, account_id)

    @router.get("/accounts/{account_id}/login")
    async def login_state(account_id: str, request: Request):
        g = _guard(request)
        if g:
            return g
        return {"ok": True, "state": login_mgr.state(account_id)}

    @router.post("/browser/cleanup")
    async def browser_cleanup(request: Request):
        """清除本机残留的浏览器登录痕迹（一次性登录目录 + 旧版默认 WebView2 存储）。"""
        g = _guard(request)
        if g:
            return g
        from .login_webview import cleanup_browser_residue

        return await run_in_threadpool(cleanup_browser_residue)

    # 会话管理支持的平台 → (注册表模型名, 平台 provider)
    _SESSION_PROVIDERS = {
        "deepseek": "deepseek-chat",
        "glm": "GLM-5.3-Flash",
        "chatglm": "GLM-5.3-Flash",
        "kimi": "kimi-k2.6",
        # qwen：列表接口未探明（被阿里云 WAF 拦截），暂不支持
    }

    @router.get("/sessions")
    async def list_sessions(request: Request, provider: str = "", account_id: str = ""):
        """列出各账号的上游会话数量与标题（只读，用于预览要清理什么）。"""
        g = _guard(request)
        if g:
            return g
        prov = (provider or "deepseek").strip().lower()
        model_key = _SESSION_PROVIDERS.get(prov)
        if not model_key:
            return {
                "ok": False,
                "error": f"暂不支持 {prov} 的会话清理（支持：deepseek / glm / kimi）",
            }

        pool = registry.pool_for_model(model_key)

        def _collect():
            out = []
            for ac in pool.available():
                if account_id and ac.account["id"] != account_id:
                    continue
                row = {
                    "account_id": ac.account["id"],
                    "account": ac.account.get("name", ""),
                }
                try:
                    sessions = ac.client.list_upstream_sessions()
                    row["total"] = len(sessions)
                    row["sessions"] = [
                        {"id": s.get("id"), "title": s.get("title") or ""}
                        for s in sessions[:200]
                    ]
                except Exception as exc:  # noqa: BLE001
                    row["total"] = -1
                    row["error"] = str(exc)[:200]
                out.append(row)
            return out

        rows = await run_in_threadpool(_collect)
        return {"ok": True, "accounts": rows}

    @router.post("/sessions/purge")
    async def purge_sessions(
        request: Request, provider: str = "", account_id: str = ""
    ):
        """删除上游历史会话。

        参数：provider=deepseek、account_id（可空=全部账号）、
        dry_run（true 只统计）、keep_titles（逗号分隔，命中标题的保留）。
        """
        g = _guard(request)
        if g:
            return g
        prov = (provider or "deepseek").strip().lower()
        model_key = _SESSION_PROVIDERS.get(prov)
        if not model_key:
            return {
                "ok": False,
                "error": f"暂不支持 {prov} 的会话清理（支持：deepseek / glm / kimi）",
            }

        body = await _json(request) or {}
        dry_run = bool(body.get("dry_run"))
        keep = [
            str(x).strip()
            for x in str(body.get("keep_titles") or "").split(",")
            if str(x).strip()
        ]

        pool = registry.pool_for_model(model_key)

        def _purge():
            out = []
            for ac in pool.available():
                if account_id and ac.account["id"] != account_id:
                    continue
                row = {
                    "account_id": ac.account["id"],
                    "account": ac.account.get("name", ""),
                }
                try:
                    row.update(
                        ac.client.purge_upstream_sessions(
                            keep_titles=tuple(keep), dry_run=dry_run
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    row["error"] = str(exc)[:200]
                out.append(row)
            return out

        rows = await run_in_threadpool(_purge)
        return {"ok": True, "dry_run": dry_run, "accounts": rows}

    # ── Key ──
    @router.post("/keys")
    async def add_key(request: Request):
        g = _guard(request)
        if g:
            return g
        b = await _json(request) or {}
        accounts = [str(x) for x in (b.get("accounts") or []) if str(x).strip()]
        models = [str(x).strip() for x in (b.get("models") or []) if str(x).strip()]
        bad = await _incompatible_models(accounts, models)
        if bad:
            return {"ok": False, "error": bad}
        k = await run_in_threadpool(
            store.add_key,
            b.get("name", "未命名 Key"),
            None,
            accounts,
            models,
        )
        note = str(b.get("note") or "").strip()
        # 归属人/到期/额度四字段已退役：不再读取请求值，也不再写入
        if note:
            await run_in_threadpool(store.update_key, k["id"], note=note)
        return JSONResponse({"ok": True, "key": k}, headers={"Cache-Control": "no-store"})

    @router.put("/keys/{key_id}")
    async def update_key(key_id: str, request: Request):
        g = _guard(request)
        if g:
            return g
        b = await _json(request) or {}
        if "enabled" in b:
            await run_in_threadpool(store.set_key_enabled, key_id, _to_bool(b["enabled"]))
        name = b.get("name")
        accounts = b.get("accounts")
        models = b.get("models")
        note = b.get("note")
        # 归属人/到期时间/每日与每月 Token 上限四项已退役（2026-10-28 拍板，
        # 2026-11-02 连同 DB 列与网关执行侧一并物理删除）：请求里的这些字段
        # 直接忽略。
        if accounts is not None or models is not None:
            cur = next(
                (
                    k
                    for k in await run_in_threadpool(store.list_keys)
                    if k["id"] == key_id
                ),
                None,
            )
            nacc = (
                [str(x) for x in accounts if str(x).strip()]
                if accounts is not None
                else (cur or {}).get("accounts", [])
            )
            nmod = (
                [str(x).strip() for x in models if str(x).strip()]
                if models is not None
                else (cur or {}).get("models", [])
            )
            bad = await _incompatible_models(nacc, nmod)
            if bad:
                return {"ok": False, "error": bad}
        if (
            name is not None
            or accounts is not None
            or models is not None
            or note is not None
        ):
            await run_in_threadpool(
                store.update_key,
                key_id,
                name=(str(name).strip() or "未命名 Key") if name is not None else None,
                accounts=(
                    [str(x) for x in accounts if str(x).strip()]
                    if accounts is not None
                    else None
                ),
                models=(
                    [str(x).strip() for x in models if str(x).strip()]
                    if models is not None
                    else None
                ),
                note=str(note or "").strip() if note is not None else None,
            )
        return {"ok": True}

    @router.get("/keys/{key_id}/detail")
    async def key_detail(
        key_id: str, request: Request, range: str = "all",
        start: str = "", end: str = "",
    ):
        g = _guard(request)
        if g:
            return g
        since, _ = _range_window(range, start, end)
        data = await run_in_threadpool(store.key_detail, key_id, since)
        return {"ok": True, **data}

    @router.get("/keys/{key_id}/accounts-today")
    async def key_accounts_today(key_id: str, request: Request):
        g = _guard(request)
        if g:
            return g
        import datetime as _dt

        now = _dt.datetime.now()
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        rows = await run_in_threadpool(store.key_daily_by_account, key_id, day0)
        return {"ok": True, "rows": rows}

    @router.post("/keys/{key_id}/reveal")
    async def key_reveal(key_id: str, request: Request):
        """短时揭示 Key 明文：仅回环 + no-store，每次调用都记审计事件。

        /state 列表恒掩码；面板复制/生成片段时按需调用本端点，明文不落缓存。
        """
        g = _guard(request)
        if g:
            return g
        import ipaddress

        client = request.client.host if request.client else ""
        try:
            local = ipaddress.ip_address(client).is_loopback
        except ValueError:
            local = client in ("localhost", "")
        if not local:
            return JSONResponse(
                status_code=403,
                content={"ok": False, "error": "仅允许本机揭示 Key"},
                headers={"Cache-Control": "no-store"},
            )
        raw = await run_in_threadpool(store.find_key_by_id, key_id)
        if not raw:
            return JSONResponse(
                status_code=404, content={"ok": False, "error": "Key 不存在"}
            )
        if not raw.get("enabled"):
            return JSONResponse(status_code=403, content={"ok": False, "error": "Key 已停用"},
                                headers={"Cache-Control": "no-store"})
        logger.info(
            "key_reveal key_id=%s client=%s request_id=%s",
            key_id, client, getattr(request.state, "request_id", ""),
        )
        return JSONResponse(
            {"ok": True, "key": raw.get("key", "")},
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/usage/export")
    async def export_usage(
        request: Request, range: str = "all", start: str = "", end: str = "",
        status: str = "", key_id: str = "", account_id: str = "",
    ):
        g = _guard(request)
        if g:
            return g
        since, until = _range_window(range, start, end)
        rows = await run_in_threadpool(
            store.export_usage, since, until, status, key_id, account_id
        )
        import csv
        import io

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "时间",
                "Key",
                "Key ID",
                "账号",
                "账号 ID",
                "平台",
                "模型",
                "输入",
                "输出",
                "合计",
                "状态",
                "总耗时ms",
                "首Token ms",
                "错误码",
            ]
        )
        def _csv_safe(v):
            # 公式注入防护：= + - @ 开头的单元格在 Excel 里会当公式执行
            sv = str(v)
            return "'" + sv if sv[:1] in ("=", "+", "-", "@") else sv

        for r in rows:
            writer.writerow(
                [
                    _csv_safe(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"]))),
                    _csv_safe(r.get("api_key_name", "")),
                    _csv_safe(r.get("api_key_id", "")),
                    _csv_safe(r.get("account_name", "")),
                    _csv_safe(r.get("account_id", "")),
                    _csv_safe(r.get("provider", "")),
                    _csv_safe(r.get("model", "")),
                    r.get("prompt_tokens", 0),
                    r.get("completion_tokens", 0),
                    r.get("total_tokens", 0),
                    _csv_safe(r.get("status", "")),
                    r.get("latency_ms", 0),
                    r.get("first_token_ms", 0),
                    _csv_safe(r.get("error_code", "")),
                ]
            )
        from fastapi.responses import Response

        data = "\ufeff" + buf.getvalue()
        return Response(
            content=data.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="webai2api-usage.csv"'
            },
        )

    @router.delete("/keys/{key_id}")
    async def delete_key(key_id: str, request: Request):
        g = _guard(request)
        if g:
            return g
        await run_in_threadpool(store.delete_key, key_id)
        return {"ok": True}

    # ── 设置 ──
    @router.post("/settings")
    async def save_settings(request: Request):
        g = _guard(request)
        if g:
            return g
        b = await _json(request)
        if b is None:
            return {"ok": False, "error": "请求格式错误"}
        if not isinstance(b, dict):
            return {"ok": False, "error": "设置须为 JSON 对象"}
        if "usage_retain_days" in b:
            days = str(b["usage_retain_days"]).strip()
            if not (days.isascii() and days.isdecimal() and len(days) <= 16
                    and int(days) <= 2**53 - 1):
                return {"ok": False, "error": "保留天数需为非负整数"}
            b["usage_retain_days"] = str(int(days))
        for key in DESKTOP_BACKGROUND_DEFAULTS:
            if key in b and str(b[key]).strip().lower() not in (
                    "0", "1", "false", "true", "yes", "no", "on", "off"):
                return {"ok": False, "error": "后台任务开关必须是布尔值"}
        for k in (
            "deepseek_wasm_path",
            "admin_password",
            "tray_enabled",
            "no_password_login",
            "deepseek_anti_min",
            "deepseek_anti_max",
            "glm_base_url",
            "glm_default_model",
            "glm_default_effort",
            "glm_anti_min",
            "glm_anti_max",
            "usage_retain_days",
            "deepseek_default_model",
            "kimi_base_url",
            "kimi_default_model",
            "kimi_default_effort",
            "kimi_anti_min",
            "kimi_anti_max",
            "qwen_base_url",
            "qwen_default_model",
            "qwen_default_effort",
            "qwen_anti_min",
            "qwen_anti_max",
        ):
            if k in b and (
                str(b[k]).strip()
                or k not in (
                    "admin_password",
                    "deepseek_base_url", "glm_base_url",
                    "kimi_base_url", "qwen_base_url",
                    # 防风控延迟存空串会让 float('') 炸掉整个平台的池构建
                    # （2026-10-30 审计），空值一律保留旧值
                    "deepseek_anti_min", "deepseek_anti_max",
                    "glm_anti_min", "glm_anti_max",
                    "kimi_anti_min", "kimi_anti_max",
                    "qwen_anti_min", "qwen_anti_max",
                )
            ):
                await run_in_threadpool(store.set_setting, k, str(b[k]).strip())
        # 额度类：夹到该模型允许的上限内，防止填出荒谬值
        for k in (
            "deepseek_context_limit",
            "deepseek_output_limit",
            "glm_context_limit",
            "glm_output_limit",
            "kimi_context_limit",
            "kimi_output_limit",
            "qwen_context_limit",
            "qwen_output_limit",
        ):
            if k not in b:
                continue
            prov = (
                "chatglm"
                if k.startswith("glm")
                else "kimi"
                if k.startswith("kimi")
                else "qwen"
                if k.startswith("qwen")
                else "deepseek"
            )
            kind = "context" if "context" in k else "output"
            cap = MAX_LIMITS[prov][kind]
            try:
                val = int(float(str(b[k]).strip()))
            except Exception:
                continue
            val = max(1, min(val, cap))
            await run_in_threadpool(store.set_setting, k, str(val))
        for bk in (
            "deepseek_session_cache",
            "deepseek_search",
            "glm_search",
            "glm_session_cache",
            "kimi_search",
            "kimi_session_cache",
            "qwen_search",
            "qwen_session_cache",
            "tray_enabled",
            *DESKTOP_BACKGROUND_DEFAULTS,
        ):
            if bk in b:
                await run_in_threadpool(
                    store.set_setting, bk, "true" if _to_bool(b[bk]) else "false"
                )
        monitor = getattr(request.app.state, "health_monitor", None)
        if monitor is not None and "periodic_health_enabled" in b:
            monitor.settings_changed()
        if set(b).difference(DESKTOP_BACKGROUND_DEFAULTS, {"tray_enabled", "usage_retain_days"}):
            try:
                await run_in_threadpool(registry.refresh)
            except Exception:
                pass
        return {"ok": True}

    # ── opencode 接入 ──
    @router.post("/keys/{key_id}/opencode/connect")
    async def opencode_connect(key_id: str, request: Request):
        g = _guard(request)
        if g:
            return g
        keys = await run_in_threadpool(store.list_keys)
        k = next((x for x in keys if x["id"] == key_id), None)
        if not k:
            return {"ok": False, "error": "Key 不存在"}
        if not k.get("enabled"):
            return {"ok": False, "error": "Key 已禁用"}
        body = await _json(request) or {}
        model_override = str(body.get("model") or "").strip()
        raw_key = await run_in_threadpool(lambda: store.find_key_by_id(key_id))
        if not raw_key:
            return {"ok": False, "error": "无法读取 Key 明文"}
        key_text = raw_key.get("key", "")
        models = (
            [model_override]
            if model_override
            else [str(m) for m in (k.get("models") or [])]
        )
        if not models:
            models = [m["id"] for m in await run_in_threadpool(registry.model_catalog)]
        port = request.url.port or _read_current_port() or 8800
        host = f"http://127.0.0.1:{port}"
        snippet = _build_opencode_snippet(host, key_text, models)
        try:
            res = await run_in_threadpool(_write_opencode_config, snippet)
        except Exception as exc:
            logger.warning("写入 opencode 配置失败: %s", exc)
            return JSONResponse(
                {"ok": False, "error": f"自动写入失败：{exc}", "snippet": snippet},
                headers={"Cache-Control": "no-store"},
            )
        return {"ok": True, "config_path": res.get("path"), "provider": "webai2api"}

    @router.post("/keys/{key_id}/opencode/disconnect")
    async def opencode_disconnect(key_id: str, request: Request):
        g = _guard(request)
        if g:
            return g
        try:
            res = await run_in_threadpool(_remove_opencode_provider)
        except Exception as exc:
            return {
                "ok": False,
                "error": f"移除失败：{exc}",
                "hint": '请手动删除 opencode.jsonc 中 provider 下的 "webai2api" 块',
            }
        out = {"ok": True, "config_path": res.get("path")}
        if res.get("not_present"):
            out["not_present"] = True
        return out

    @router.get("/opencode/status")
    async def opencode_status(request: Request):
        g = _guard(request)
        if g:
            return g
        info = await run_in_threadpool(_opencode_status_io)
        return {
            "ok": True,
            "installed": info["installed"],
            "config_path": info["config_path"],
            "has_provider": info["has_provider"],
        }

    # ── 模型配置（外置清单 / 内链映射 / 别名 / 自动发现）──
    @router.get("/models/config")
    async def get_models_config(request: Request):
        g = _guard(request)
        if g:
            return g
        from . import models_config

        cfg = await run_in_threadpool(models_config.load, True)
        return {
            "ok": True,
            "config": cfg,
            "path": str(models_config.config_path()),
            "discoverers": sorted(models_config._DISCOVERERS),
        }

    @router.post("/models/config")
    async def save_models_config(request: Request):
        g = _guard(request)
        if g:
            return g
        from . import models_config

        b = await _json(request)
        if not isinstance(b, dict) or "config" not in b:
            return {"ok": False, "error": "请求格式错误，需要 config 字段"}
        new_cfg = b["config"]
        if not isinstance(new_cfg, dict):
            return {"ok": False, "error": "config 必须是对象"}
        try:
            saved = await run_in_threadpool(models_config.save, new_cfg)
        except models_config.RegistryValidationError as exc:
            logger.warning("保存模型配置校验失败: %s", exc)
            return {"ok": False, "errors": exc.errors}
        except Exception as exc:  # noqa: BLE001
            logger.warning("保存模型配置失败: %s", exc)
            return {"ok": False, "error": f"保存失败：{exc}"}
        # 刷新账号池，让新模型的默认选择即时生效
        try:
            registry.refresh()
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "config": saved}

    @router.post("/models/discover")
    async def discover_models(request: Request):
        g = _guard(request)
        if g:
            return g
        from . import catalog_sync, models_config

        try:
            body = await request.json()
            if not isinstance(body, dict):
                body = {}
        except Exception:  # noqa: BLE001
            body = {}
        provider = str(body.get("provider") or "").strip().lower() or None
        force = _to_bool(body.get("force", True))
        sync_res = await run_in_threadpool(
            lambda: catalog_sync.sync(store, registry, provider=provider, force=force, use_default_remote_rules=bool(getattr(request.app.state, "remote_rules_default", False)))
        )
        legacy = await run_in_threadpool(models_config.discover_all)
        added: dict[str, list[str]] = {}
        for src in (sync_res.get("added") or {}, legacy.get("added") or {}):
            for prov, items in src.items():
                bucket = added.setdefault(prov, [])
                for mid in items:
                    if mid not in bucket:
                        bucket.append(mid)
        errors = dict(legacy.get("errors") or {})
        errors.update(sync_res.get("errors") or {})
        return {
            "ok": not errors,
            "added": added,
            "updated": sync_res.get("updated") or {},
            "errors": errors,
            "providers": sync_res.get("providers") or {},
        }

    return router


# ── 签发记录（仅作者本机） ──────────────────────────
STATE_SETTING_DEFAULTS = {
    **DESKTOP_BACKGROUND_DEFAULTS,
    "deepseek_wasm_path": "",
    "deepseek_session_cache": "true",
    "deepseek_default_model": "deepseek-chat",
    "tray_enabled": "true",
    "no_password_login": "false",
    "deepseek_search": "false",
    "deepseek_anti_min": "1.5",
    "deepseek_anti_max": "3.0",
    "glm_base_url": "https://chatglm.cn",
    "glm_default_model": "GLM-5.4",
    "glm_default_effort": "high",
    "glm_anti_min": "1.5",
    "glm_anti_max": "3.0",
    "glm_search": "false",
    "glm_session_cache": "true",
    "usage_retain_days": "0",
    "deepseek_context_limit": "1000000",
    "deepseek_output_limit": "384000",
    "glm_context_limit": "1000000",
    "glm_output_limit": "128000",
    "kimi_base_url": "https://www.kimi.com",
    "kimi_default_model": "kimi-k3",
    "kimi_default_effort": "",
    "kimi_anti_min": "1.5",
    "kimi_anti_max": "3.0",
    "kimi_search": "false",
    "kimi_session_cache": "true",
    "kimi_context_limit": "262144",
    "kimi_output_limit": "32768",
    "qwen_base_url": "https://chat.qwen.ai",
    "qwen_default_model": "",
    "qwen_default_effort": "",
    "qwen_anti_min": "1.5",
    "qwen_anti_max": "3.0",
    "qwen_search": "false",
    "qwen_session_cache": "true",
    "qwen_context_limit": "262144",
    "qwen_output_limit": "65536",
}


def _proxy_probe(proxy_url: str) -> dict:
    """通过指定代理请求一个回显 IP 的服务，返回出口 IP 与耗时。

    用 http://ip-api.com/json（HTTP，走普通代理）与 https://api.ipify.org（HTTPS，走 CONNECT）
    双通道，任一成功即可判断代理是否可用。
    """
    import json as _json
    import time as _time
    import urllib.error
    import urllib.request

    from .proxy import ProxyConfigError, parse_proxy

    started = _time.perf_counter()
    try:
        px = parse_proxy(proxy_url)
    except ProxyConfigError as exc:
        return {"ok": False, "error": str(exc)}
    if px is None:
        return {"ok": False, "error": "代理地址为空或无法解析"}

    # 直连作为对照（用于识别「代理没生效但能上网」的情况）
    def _direct_ip() -> str:
        try:
            with urllib.request.urlopen("https://api.ipify.org", timeout=8) as r:
                return r.read().decode().strip()
        except Exception:  # noqa: BLE001
            return ""

    direct = _direct_ip()

    handlers = []
    if px.scheme.startswith("socks"):
        try:
            import socks  # noqa: F401
        except Exception:  # noqa: BLE001
            return {
                "ok": False,
                "error": "SOCKS 代理需要 PySocks（已内置，请重启程序）",
                "direct_ip": direct,
            }
        # PySocks 的 urllib 支持走全局 socket 包装，不在本函数内使用
        return {
            "ok": False,
            "error": "SOCKS 代理的连通性测试暂只支持在聊天请求中验证；"
            "HTTP/SOCKS 均已在客户端生效，可直接发一次对话验证",
            "direct_ip": direct,
        }

    auth = px.auth_header()
    proxy_handler = urllib.request.ProxyHandler(
        {
            "http": f"http://{px.host}:{px.port}",
            "https": f"http://{px.host}:{px.port}",
        }
    )
    handlers.append(proxy_handler)
    if auth:

        class _AuthProxyHandler(urllib.request.ProxyHandler):
            def proxy_open(self, req, proxy, type):  # noqa: A003
                req.add_header("Proxy-Authorization", auth)
                return super().proxy_open(req, proxy, type)

        handlers[0] = _AuthProxyHandler(
            {
                "http": f"http://{px.host}:{px.port}",
                "https": f"http://{px.host}:{px.port}",
            }
        )

    opener = urllib.request.build_opener(*handlers)
    exit_ip = ""
    err = ""
    try:
        with opener.open("https://api.ipify.org", timeout=12) as r:
            exit_ip = r.read().decode().strip()
    except Exception as exc:  # noqa: BLE001
        err = str(exc)
        try:
            with opener.open("http://httpbin.org/ip", timeout=10) as r:
                exit_ip = (
                    (_json.loads(r.read().decode()).get("origin") or "")
                    .split(",")[0]
                    .strip()
                )
                err = ""
        except Exception as exc2:  # noqa: BLE001
            err = f"{exc} / {exc2}"

    elapsed = int((_time.perf_counter() - started) * 1000)
    if not exit_ip:
        return {
            "ok": False,
            "error": f"代理不可用：{err}",
            "direct_ip": direct,
            "elapsed_ms": elapsed,
        }

    same = bool(direct) and exit_ip == direct
    return {
        "ok": True,
        "exit_ip": exit_ip,
        "direct_ip": direct,
        "changed": not same,
        "warning": "出口 IP 与直连相同，代理可能未生效" if same else "",
        "proxy": px.describe(),
        "elapsed_ms": elapsed,
    }


def _clash_mixed_port() -> str:
    """探测本机是否有 Clash/Mihomo 混合端口在监听（7890/7891/7897 常见）。"""
    import socket

    for port in (7897, 7890, 7891):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                return f"http://127.0.0.1:{port}"
        except OSError:
            continue
    return ""


def _clash_global_mode():
    """通过 Clash 外部控制 API 判断是否全局模式（None=探测不到）。"""
    import json as _json
    import urllib.request

    class _NoProxy(urllib.request.ProxyHandler):
        def proxy_open(self, req, proxy, type):  # noqa: A003
            return None

    opener = urllib.request.build_opener(_NoProxy({}))
    for port in (9090, 9097):
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/proxies", headers={"User-Agent": "webai2api"}
            )
            with opener.open(req, timeout=0.8) as r:
                mode = str((_json.load(r) or {}).get("mode") or "").lower()
            if mode:
                return mode == "global"
        except Exception:
            continue
    return None


def _network_status() -> dict:
    """网络环境诊断：系统代理、TUN 网卡、Clash 混合端口、全局/规则模式。

    TUN 开启 ≠ 全部走节点：规则模式下国内站点命中 DIRECT 规则，
    「直连」出口仍是家宽 IP；只有切到全局模式才会失效。
    """
    from .egress import detect_tun_interface, system_proxy_enabled

    tun = detect_tun_interface()
    clash = _clash_mixed_port()
    glob = _clash_global_mode() if tun or clash else None
    return {
        "system_proxy": system_proxy_enabled(),
        "tun": tun,
        "clash_proxy": clash,
        "global_mode": bool(glob) if glob is not None else None,
        "tun_note": (
            f"检测到 TUN 网卡「{tun}」：Clash 规则模式下国内站（DeepSeek/Kimi/千问）"
            "命中 DIRECT 规则，「直连」出口仍是真实家宽 IP；若切到「全局模式」，"
            "直连账号也会走节点。"
        )
        if tun
        else "",
    }


def _mask_key(value: str) -> str:
    """Key 掩码：短值只回长度，长值留首 8/末 4。"""
    v = str(value or "")
    if not v:
        return ""
    if len(v) <= 12:
        return f"(len={len(v)})"
    return f"{v[:8]}…{v[-4:]}"


def _panel_keys(store, catalog: list[dict]) -> list[dict]:
    """Scope the local catalog exactly like /v1/models, without triggering discovery."""
    from .gateway import _key_scope, _model_scope_allows

    keys = []
    scoped = {}
    for row in store.list_keys():
        key = _safe_key(row)
        _, allowed = _key_scope(row)
        if allowed:
            scope = frozenset(allowed)
            if scope not in scoped:
                scoped[scope] = [m["id"] for m in catalog if _model_scope_allows(m["id"], scope)]
            key["visible_models"] = scoped[scope]
        keys.append(key)
    return keys


def _safe_key(row: dict) -> dict:
    """列表/state 用：key 只回掩码；内部流程仍用 store.list_keys() 的明文。"""
    out = dict(row)
    out["key"] = _mask_key(row.get("key", ""))
    out["key_masked"] = True
    return out


_PII_PROFILE_KEYS = {
    "email", "phone", "mobile", "mobile_number", "nickname", "name",
    "avatar", "uin", "identity_raw", "realname",
}


def _sanitize_profile(profile: dict) -> dict:
    """profile 出面板前剥离 PII 原值与身份摘要（§5.10.2）。"""
    out = dict(profile or {})
    for key in list(out):
        if str(key).lower() in _PII_PROFILE_KEYS:
            out.pop(key, None)
    ident = out.get("identity")
    if isinstance(ident, dict):
        ident = dict(ident)
        ident.pop("digest", None)
        out["identity"] = ident
        out["identity_bound"] = True
        out["identity_src"] = ident.get("src", "")
    return out


def _safe_account(a: dict) -> dict:
    """返回账号（凭证脱敏）。"""
    import json as _json
    from .adapters.base import account_ready

    try:
        profile = _json.loads(a.get("profile") or "{}")
    except Exception:
        profile = {}
    profile = _sanitize_profile(profile if isinstance(profile, dict) else {})
    proxy = str(a.get("proxy") or "")
    proxy_masked = "@" in proxy
    return {
        "id": a["id"],
        "provider": a["provider"],
        "name": a["name"],
        "enabled": a["enabled"],
        "login_ready": account_ready(a),
        "note": a["note"],
        "has_token": bool(a.get("auth_token")),
        "has_device": bool(a.get("device_id")),
        "has_settings": bool(a.get("settings_token")),
        "has_cookie": bool(a.get("cookie")),
        "health": a.get("health", ""),
        "checked_at": a.get("checked_at", 0),
        "profile": profile,
        "proxy": "" if proxy_masked else proxy,
        "has_proxy": bool(proxy),
        "proxy_masked": proxy_masked,
        "egress": a.get("egress", "system"),
        "created_at": a["created_at"],
        "updated_at": a["updated_at"],
    }


def _safe_accounts(items: list[dict]) -> list[dict]:
    return [_safe_account(a) for a in items]


# ── 录制式接入（网页版站点，无 API）辅助 ──────────────
# HAR 响应预览行数：向导展示用，足够认出响应形态即可
_RECORDED_PREVIEW_LINES = 40

# 敏感头名片段：与 recorded/infer.py 的脱敏规则同款（子串、不区分大小写）。
# 这些头不进静态头（recording.request.headers）；authorization/cookie 之外
# 的（x-api-key 等）v1 也不建槽位，落库即丢弃。
_RECORDED_SENSITIVE_FRAGMENTS = ("authorization", "cookie", "token", "key")


def _account_recording(account: dict) -> dict | None:
    """账号行 profile 列 → recording dict（缺/坏/非对象 → None）。"""
    from .adapters.recorded.pool import account_recording

    return account_recording(account)


def _parse_har_payload(value) -> tuple[dict | None, str]:
    """inspect/create 共用：body.har 字段 → HAR dict。

    对象直用；字符串尝试 json.loads（面板上传的是文件文本）。其余 → 人话错误。
    """
    if isinstance(value, dict):
        return value, ""
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return None, "HAR 文件不是合法 JSON，请重新导出后再试"
        if isinstance(parsed, dict):
            return parsed, ""
    return None, "缺少 HAR 文件内容"


def _recorded_header_is_sensitive(name: str) -> bool:
    low = str(name or "").lower()
    return any(fragment in low for fragment in _RECORDED_SENSITIVE_FRAGMENTS)


def _recorded_profile(
    cand: dict, text_path: str, models: list[str], prompt_sample: str
) -> tuple[dict, str, str]:
    """候选（未脱敏）→ (RecordingProfile, auth_token, cookie)。

    规格 §4：密钥只以 cred_slots 槽位引用账号列（authorization →
    bearer:auth_token、cookie → cookie），profile 永无密钥明文；conv_slot
    v1 恒 null 不写；history 全量压平进 {{prompt}}，history_slot/conv_slot
    均不占位。Authorization 值去 Bearer 前缀作 auth_token、Cookie 头值作
    cookie（连同槽位一起由 add_account 落到账号列）。
    """
    from urllib.parse import urlsplit

    from .recorded.infer import build_body_template

    url = str(cand.get("url") or "")
    auth_value = ""
    cookie_value = ""
    cred_slots: dict[str, str] = {}
    static_headers: dict[str, str] = {}
    for name, value in (cand.get("req_headers") or {}).items():
        low = str(name).lower()
        if low == "authorization":
            auth_value = str(value or "")
            cred_slots[str(name)] = "bearer:auth_token"
            continue
        if low == "cookie":
            cookie_value = str(value or "")
            cred_slots[str(name)] = "cookie"
            continue
        if _recorded_header_is_sensitive(name):
            continue
        static_headers[str(name)] = str(value)
    auth_token = (
        auth_value[7:] if auth_value[:7].lower() == "bearer " else auth_value
    ).strip()
    site = urlsplit(url)
    profile = {
        "version": 1,
        "transport_mode": "http",
        "request": {
            "method": "POST",
            "url": url,
            "headers": static_headers,
            "cred_slots": cred_slots,
            "body_template": build_body_template(
                str(cand.get("body_text") or ""), prompt_sample
            ),
        },
        "parser": {
            "type": str(cand.get("parser") or "json"),
            "text_path": text_path,
            "event_filter": None,
            "done_marker": None,
        },
        "model": {"default": models[0]},
        "capture_meta": {
            "recorded_at": int(time.time()),
            "source": "har",
            "site_url": f"{site.scheme}://{site.netloc}" if site.scheme else "",
        },
    }
    return profile, auth_token, cookie_value


def _provider_cards(store, accounts: list[dict]) -> list[dict]:
    """供应商卡片聚合：每平台 {id,name,url,custom,enabled,accounts_total,accounts_ok,models}。

    accounts 是 store.list_accounts() 的原始行（含 base_url）；内置平台官网取
    PROVIDER_META，自定义站点取首个账号行的 base_url。模型数取 models_config
    里该平台的清单长度，缺配置时回退 PROVIDER_MODELS。
    """
    from . import models_config as _mc

    try:
        catalog = _mc.all_models()
    except Exception:  # noqa: BLE001
        catalog = {}
    disabled = provider_disabled_set(store)
    # 自定义站点 = 账号表 / 库里出现过的、不在内置表里的平台，排序后缀在
    # 内置四家后面（面板卡片顺序稳定）
    seen_provs = {str(a.get("provider") or "").strip() for a in accounts}
    try:
        seen_provs |= {str(p).strip() for p in store.list_providers()}
    except Exception:  # noqa: BLE001
        pass
    custom = sorted(p for p in seen_provs if p and p not in STATIC_PROVIDERS)
    cards: list[dict] = []
    for prov in list(STATIC_PROVIDERS) + custom:
        rows = [
            a for a in accounts
            if str(a.get("provider") or "").strip() == prov
        ]
        is_custom = prov not in STATIC_PROVIDERS
        name, url = PROVIDER_META.get(prov, (prov, ""))
        if is_custom:
            url = str(rows[0].get("base_url") or "") if rows else ""
        ids = catalog.get(prov) or PROVIDER_MODELS.get(prov) or []
        card = {
            "id": prov,
            "name": name,
            "url": url,
            "custom": is_custom,
            "enabled": prov not in disabled,
            "accounts_total": len(rows),
            # 可用口径与账号池一致：enabled 且 health=ok 才算好号
            "accounts_ok": sum(
                1 for a in rows
                if a.get("enabled") and str(a.get("health") or "") == "ok"
            ),
            "models": len(ids),
        }
        if is_custom:
            # 录制式：任一账号 profile 含 recording（网页版站点，无 API）。
            # 工具协议固定伪桥接（回放无上游 tools 概念），卡片带 recorded
            # 标志供面板隐藏协议选择器/画徽标；其余卡片不加新键（保住
            # test_provider_toggle_1129 对内置卡的全等断言）
            if any(_account_recording(a) is not None for a in rows):
                card["recorded"] = True
                card["tool_proto"] = "pseudo"
            else:
                # 工具协议三态，仅自定义站点携带（内置平台没有此概念，卡片
                # 缺这个键 = None 语义；前端据此隐藏协议选择器）
                card["tool_proto"] = compat_tool_proto(store, prov)
        cards.append(card)
    return cards


def _probe_tool_support(chat_url: str, api_key: str, model: str) -> bool | None:
    """探测自定义站点是否支持 function calling（接入面板用）。

    发一个带最小 tools schema 的最小请求，10 秒短超时、全兜底：
    HTTP 200 → True；HTTP 4xx（chat-only API 不认 tools）→ False；
    其它异常（5xx/网络/DNS）→ None（未知，不妄下结论）。
    """
    import io
    import json
    import urllib.error
    import urllib.request

    body = {
        "model": model,
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{
            "type": "function",
            "function": {
                "name": "noop",
                "description": "连通性探测",
                "parameters": {"type": "object", "properties": {}},
            },
        }],
        "max_tokens": 8,
    }
    req = urllib.request.Request(
        chat_url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        resp = urllib.request.urlopen(req, timeout=10)
        try:
            resp.read()
        finally:
            close = getattr(resp, "close", None)
            if callable(close):
                close()
        return True
    except urllib.error.HTTPError as e:
        try:
            e.read()
        except Exception:  # noqa: BLE001
            pass
        return False if 400 <= e.code < 500 else None
    except Exception:  # noqa: BLE001
        return None


# ── opencode 配置辅助 ──────────────────────────────
# 已拆分到 opencode_config.py（纯函数/纯 IO，可独立测试）；这里只
# re-export 端点真用的 5 个名字，其余由测试直连新模块
from .opencode_config import (  # noqa: E402
    _build_opencode_snippet,
    _opencode_status_io,
    _read_current_port,
    _remove_opencode_provider,
    _write_opencode_config,
)
