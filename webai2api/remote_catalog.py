"""Pure-data remote catalog rules loader and validator.

Strictly data-only (never executes code). Users automatically receive updates
from the maintainer's GitHub ``catalog/rules.json`` (with jsDelivr CDN mirror
fallback) once ``create_default_app()`` enables default remote rules.

Explicit overrides:
- Disable completely: ``WAPI_CATALOG_RULES_ENABLED=0`` or DB setting
  ``catalog_rules_enabled="false"``.
- Custom mirror URL: ``WAPI_CATALOG_RULES_URL=https://...`` or DB setting
  ``catalog_rules_url="https://..."``.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Callable

log = logging.getLogger("webai2api.remote_catalog")

RULES_SCHEMA_VERSION = 1
MAX_RULES_BYTES = 512 * 1024
DEFAULT_TIMEOUT_S = 8.0
DEFAULT_RULES_TTL_S = 12 * 3600
RULES_ERROR_COOLDOWN_S = 15 * 60
DEFAULT_RULES_URLS: tuple[str, ...] = (
    "https://raw.githubusercontent.com/duruoxian/webai2api/main/catalog/rules.json",
    "https://cdn.jsdelivr.net/gh/duruoxian/webai2api@main/catalog/rules.json",
)
_SYNC_LOCK = threading.Lock()
_LAST_SYNC_AT = 0.0
_COOLDOWN_UNTIL = 0.0
_ALLOWED_TOP_KEYS = {
    "schema_version", "updated_at", "models", "aliases", "retired", "platforms",
}
_BUILTIN_PROVIDERS = {"deepseek", "chatglm", "kimi", "qwen", "yuanbao"}


def reset_cache() -> None:
    """Clear in-process remote rules TTL and failure cooldown state."""
    global _LAST_SYNC_AT, _COOLDOWN_UNTIL
    with _SYNC_LOCK:
        _LAST_SYNC_AT = 0.0
        _COOLDOWN_UNTIL = 0.0


class RemoteRulesError(ValueError):
    """Raised when a remote catalog rules URL or document fails validation."""


def validate_rules_url(url: str) -> str:
    raw_input = str(url or "")
    if not raw_input or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_input):
        raise RemoteRulesError("远程规则 URL 为空或包含非法字符")
    raw = raw_input.strip()
    if not raw or any(ch.isspace() for ch in raw):
        raise RemoteRulesError("远程规则 URL 为空或包含非法字符")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme != "https":
        raise RemoteRulesError("远程规则 URL 必须使用 https")
    if not parsed.hostname:
        raise RemoteRulesError("远程规则 URL 缺少主机名")
    if parsed.username is not None or parsed.password is not None:
        raise RemoteRulesError("远程规则 URL 不允许包含用户名或密码")
    if parsed.fragment:
        raise RemoteRulesError("远程规则 URL 不允许包含 fragment")
    return raw


def _validate_dict_of_str(value: Any, name: str) -> None:
    if not isinstance(value, dict):
        raise RemoteRulesError(f"{name} 必须是对象")
    for k, v in value.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip():
            raise RemoteRulesError(f"{name}[{k!r}] 必须是非空字符串")


def _validate_limits(value: Any, model_id: str) -> dict[str, int]:
    if not isinstance(value, dict):
        raise RemoteRulesError(f"models.{model_id}.limits 必须是对象")
    out: dict[str, int] = {}
    for key in ("context", "output"):
        if key not in value:
            continue
        item = value[key]
        if type(item) is not int or item <= 0:
            raise RemoteRulesError(f"models.{model_id}.limits.{key} 必须是正整数")
        out[key] = item
    return out


def _validate_capabilities(value: Any, model_id: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RemoteRulesError(f"models.{model_id}.capabilities 必须是对象")
    out: dict[str, Any] = {}
    for key in ("input", "output"):
        if key in value:
            arr = value[key]
            if not isinstance(arr, list) or not all(isinstance(x, str) and x.strip() for x in arr):
                raise RemoteRulesError(f"models.{model_id}.capabilities.{key} 必须是字符串数组")
            out[key] = [x.strip() for x in arr]
    if "reasoning" in value:
        r = value["reasoning"]
        if isinstance(r, dict):
            sup = r.get("supported")
            if sup is not None and not isinstance(sup, bool):
                raise RemoteRulesError(f"models.{model_id}.capabilities.reasoning.supported 必须是布尔值")
            out["reasoning"] = {"supported": sup} if sup is not None else {}
        elif isinstance(r, bool):
            out["reasoning"] = {"supported": r}
        else:
            raise RemoteRulesError(f"models.{model_id}.capabilities.reasoning 类型非法")
    return out


def validate_remote_rules(doc: Any) -> dict[str, Any]:
    """Strictly validate a pure-data remote catalog rules document."""
    if not isinstance(doc, dict):
        raise RemoteRulesError("远程规则必须是 JSON 对象")
    unknown = set(doc.keys()) - _ALLOWED_TOP_KEYS
    if unknown:
        raise RemoteRulesError(f"远程规则包含不支持的顶层字段: {', '.join(sorted(unknown))}")
    version = doc.get("schema_version")
    if type(version) is not int or version != RULES_SCHEMA_VERSION:
        raise RemoteRulesError(f"不支持的 schema_version: {version!r}")

    models = doc.get("models")
    if not isinstance(models, dict):
        raise RemoteRulesError("models 必须是对象")

    clean_models: dict[str, dict[str, Any]] = {}
    for mid, entry in models.items():
        if not isinstance(mid, str) or not mid.strip():
            raise RemoteRulesError("models key 必须是非空字符串")
        if not isinstance(entry, dict):
            raise RemoteRulesError(f"models.{mid} 必须是对象")
        prov = str(entry.get("provider") or "").strip().lower()
        if prov not in _BUILTIN_PROVIDERS:
            raise RemoteRulesError(f"models.{mid}.provider 不受支持: {prov!r}")
        internal = entry.get("internal", {})
        if not isinstance(internal, dict):
            raise RemoteRulesError(f"models.{mid}.internal 必须是对象")
        display = entry.get("display", "")
        if not isinstance(display, str):
            raise RemoteRulesError(f"models.{mid}.display 必须是字符串")
        variants = entry.get("variants", [])
        if not isinstance(variants, list) or not all(isinstance(v, str) and v.strip() for v in variants):
            raise RemoteRulesError(f"models.{mid}.variants 必须是字符串数组")
        usable = entry.get("usable", True)
        if not isinstance(usable, bool):
            raise RemoteRulesError(f"models.{mid}.usable 必须是布尔值")

        clean: dict[str, Any] = {
            "provider": prov,
            "display": display.strip()[:128],
            "internal": json.loads(json.dumps(internal, ensure_ascii=False)),
            "variants": [v.strip() for v in variants],
            "usable": usable,
        }
        if "limits" in entry:
            clean["limits"] = _validate_limits(entry["limits"], mid)
        if "capabilities" in entry:
            clean["capabilities"] = _validate_capabilities(entry["capabilities"], mid)
        clean_models[mid.strip()] = clean

    out: dict[str, Any] = {
        "schema_version": RULES_SCHEMA_VERSION,
        "updated_at": str(doc.get("updated_at") or "")[:64],
        "models": clean_models,
    }
    if "aliases" in doc:
        _validate_dict_of_str(doc["aliases"], "aliases")
        out["aliases"] = dict(doc["aliases"])
    if "retired" in doc:
        retired = doc["retired"]
        if not isinstance(retired, list) or not all(isinstance(x, str) and x.strip() for x in retired):
            raise RemoteRulesError("retired 必须是字符串数组")
        out["retired"] = [x.strip() for x in retired]
    if "platforms" in doc:
        if not isinstance(doc["platforms"], dict):
            raise RemoteRulesError("platforms 必须是对象")
        out["platforms"] = json.loads(json.dumps(doc["platforms"], ensure_ascii=False))
    return out


def fetch_remote_rules(
    url: str,
    *,
    fetcher: Callable[[str], bytes] | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> dict[str, Any]:
    """Fetch, size-cap, parse, and validate a remote catalog rules JSON."""
    clean_url = validate_rules_url(url)
    if fetcher is not None:
        raw = fetcher(clean_url)
    else:
        req = urllib.request.Request(
            clean_url,
            headers={"Accept": "application/json", "User-Agent": "webai2api-catalog-rules/1"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=float(timeout_s)) as resp:
            raw = resp.read(MAX_RULES_BYTES + 1)
    if not isinstance(raw, (bytes, bytearray)):
        raise RemoteRulesError("远程规则响应不是字节流")
    if len(raw) > MAX_RULES_BYTES:
        raise RemoteRulesError(f"远程规则体积超过上限 {MAX_RULES_BYTES} 字节")
    try:
        parsed = json.loads(bytes(raw).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise RemoteRulesError(f"远程规则 JSON 解析失败: {exc}") from None
    return validate_remote_rules(parsed)


def apply_remote_rules(rules: dict[str, Any]) -> dict[str, Any]:
    """Apply validated rules as ``source='remote_rule'`` respecting 4-tier precedence."""
    from . import models_config
    from .catalog_sync import DiscoveredModel

    validated = validate_remote_rules(rules)
    by_provider: dict[str, list[dict[str, Any]]] = {}
    for mid, entry in validated["models"].items():
        model = DiscoveredModel(
            id=mid,
            provider=entry["provider"],
            display=entry.get("display") or "",
            internal=entry.get("internal") or {},
            capabilities=entry.get("capabilities") or {},
            limits=entry.get("limits") or {},
            variants=tuple(entry.get("variants") or ()),
            source="remote_rule",
            usable=bool(entry.get("usable", True)),
        )
        by_provider.setdefault(model.provider, []).append(model.to_upsert_dict())

    added: dict[str, list[str]] = {}
    updated: dict[str, list[str]] = {}
    skipped: dict[str, list[str]] = {}
    for prov, items in by_provider.items():
        res = models_config.upsert_discovered_models(prov, items)
        if res.get("added"):
            added[prov] = res["added"]
        if res.get("updated"):
            updated[prov] = res["updated"]
        if res.get("skipped"):
            skipped[prov] = res["skipped"]
    return {"applied": True, "added": added, "updated": updated, "skipped": skipped}


def fetch_remote_rules_with_fallback(
    urls: list[str],
    *,
    fetcher: Callable[[str], bytes] | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> tuple[str, dict[str, Any]]:
    """Try candidate HTTPS URLs in order (raw GitHub -> jsDelivr mirror)."""
    last_exc: Exception | None = None
    for candidate in urls:
        try:
            rules = fetch_remote_rules(candidate, fetcher=fetcher, timeout_s=timeout_s)
            return candidate, rules
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            log.warning("拉取远程模型规则失败 %s: %s", candidate, exc)
    if last_exc is not None:
        raise last_exc
    raise RemoteRulesError("远程规则 URL 列表为空")


def configured_rules_urls(store: Any = None, *, use_default: bool = False) -> list[str]:
    """Resolve HTTPS rules URLs with env/setting overrides and optional default feed."""
    env_enabled = os.environ.get("WAPI_CATALOG_RULES_ENABLED", "").strip().lower()
    if env_enabled in ("0", "false", "no", "off"):
        return []
    env_url = os.environ.get("WAPI_CATALOG_RULES_URL", "").strip()
    if env_url:
        return [env_url]
    if store is not None:
        try:
            enabled = str(store.get_setting("catalog_rules_enabled", "") or "").strip().lower()
            setting_url = str(store.get_setting("catalog_rules_url", "") or "").strip()
            if enabled in ("0", "false", "no", "off"):
                return []
            if enabled in ("1", "true", "yes", "on"):
                return [setting_url] if setting_url else list(DEFAULT_RULES_URLS)
        except Exception:  # noqa: BLE001
            pass
    return list(DEFAULT_RULES_URLS) if use_default else []


def configured_rules_url(store: Any = None, *, use_default: bool = False) -> str:
    """Return primary configured HTTPS rules URL when enabled, else ''."""
    urls = configured_rules_urls(store, use_default=use_default)
    return urls[0] if urls else ""


def sync_if_enabled(
    store: Any = None,
    *,
    fetcher: Callable[[str], bytes] | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    force: bool = False,
    use_default: bool = False,
    ttl_s: float = DEFAULT_RULES_TTL_S,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Fetch, validate, and apply remote rules with TTL cache & error cooldown."""
    global _LAST_SYNC_AT, _COOLDOWN_UNTIL
    urls = configured_rules_urls(store, use_default=use_default)
    if not urls:
        return {"applied": False, "reason": "disabled"}
    with _SYNC_LOCK:
        now = clock()
        if not force:
            if _COOLDOWN_UNTIL > now:
                return {"applied": False, "reason": "cooldown"}
            if _LAST_SYNC_AT > 0 and (now - _LAST_SYNC_AT) < max(0.0, float(ttl_s)):
                return {"applied": False, "reason": "cached"}
        try:
            used_url, rules = fetch_remote_rules_with_fallback(
                urls, fetcher=fetcher, timeout_s=timeout_s
            )
            res = apply_remote_rules(rules)
        except Exception:
            _COOLDOWN_UNTIL = now + RULES_ERROR_COOLDOWN_S
            raise
        _LAST_SYNC_AT = now
        _COOLDOWN_UNTIL = 0.0
        res["url"] = used_url
        return res
