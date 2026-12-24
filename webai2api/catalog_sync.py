"""Structured upstream model discovery and safe runtime catalog sync.

Separates volatile model metadata (display names, upstream wire IDs, mode maps,
reasoning variants) from stable adapter code. All parsers are pure functions
so they can be exhaustively tested offline with mock payloads.

All live probers are read-only, short-timeout, fail-closed, and never log or
return credentials.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("webai2api.catalog_sync")

DEFAULT_DISCOVERY_TTL_S = 12 * 3600
ERROR_COOLDOWN_S = 1800.0
RATE_LIMIT_COOLDOWN_S = 7200.0
_PROBE_TIMEOUT_S = 8.0
_MAX_PROBE_BYTES = 2 * 1024 * 1024
_BUILTIN_PROVIDERS = ("deepseek", "chatglm", "kimi", "qwen", "yuanbao")

_YUANBAO_KNOWN_BY_CHAT_ID: dict[str, str] = {
    "hunyuan_gpt_175B_0404": "hy4-flash",
    "hunyuan_t1": "hy4-flash",
    "hunyuan_omnipotent": "hy4",
    "deep_seek_v3": "ds",
    "deep_seek": "ds",
}
_YUANBAO_DEFAULT_LITERAL = "gpt_175B_0404"

_KIMI_AGENT_HINT_RE = re.compile(r"(agent|ok[_-]?computer|research)", re.IGNORECASE)
_KIMI_KNOWN_AGENT_IDS = {"k3", "k3-agent", "k28-agent-preview", "k28-preview"}
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")
_DEEPSEEK_PRIMARY_ID = "deepseek-v4.1-flash"


@dataclass(frozen=True, slots=True)
class DiscoveredModel:
    """Normalized model record emitted by platform parsers or remote rules."""

    id: str
    provider: str
    display: str = ""
    internal: dict[str, Any] = field(default_factory=dict)
    capabilities: dict[str, Any] = field(default_factory=dict)
    limits: dict[str, int] = field(default_factory=dict)
    variants: tuple[str, ...] = ()
    source: str = "discovered"
    usable: bool = True

    def to_upsert_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "provider": self.provider,
            "display": self.display,
            "internal": dict(self.internal),
            "capabilities": dict(self.capabilities),
            "limits": dict(self.limits),
            "variants": list(self.variants),
            "source": self.source,
            "usable": self.usable,
        }


# ── Helpers ──────────────────────────────────────────────────────────────────
def _clean_text(value: Any, limit: int = 256) -> str:
    if isinstance(value, str):
        return value.strip()[:limit]
    return ""


def _pick_text(row: dict[str, Any], *keys: str, limit: int = 256) -> str:
    for key in keys:
        value = _clean_text(row.get(key), limit=limit)
        if value:
            return value
    return ""


def _safe_model_id(raw: str, *, prefix: str = "") -> str:
    cleaned = _SAFE_ID_RE.sub("-", raw.strip()).strip("-._")[:96]
    if not cleaned:
        return ""
    if prefix and not cleaned.lower().startswith(prefix.lower()):
        cleaned = f"{prefix}{cleaned}"[:96]
    return cleaned


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, float) and value.is_integer() and value > 0:
        return int(value)
    return None


def _extract_rows(raw: Any, *keys: str) -> list[dict[str, Any]]:
    cur = raw
    for _ in range(4):
        if isinstance(cur, list):
            return [row for row in cur if isinstance(row, dict)]
        if not isinstance(cur, dict):
            return []
        found = None
        for key in keys:
            if key in cur:
                found = cur[key]
                break
        if found is None:
            return []
        cur = found
    return [row for row in cur if isinstance(row, dict)] if isinstance(cur, list) else []


def _dedupe_models(models: list[DiscoveredModel]) -> list[DiscoveredModel]:
    seen: set[str] = set()
    out: list[DiscoveredModel] = []
    for item in models:
        key = item.id.lower()
        if not item.id or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


# ── Pure platform parsers ────────────────────────────────────────────────────
def parse_yuanbao_catalog(raw_catalog: dict) -> list[DiscoveredModel]:
    """Translate a sanitized Yuanbao catalog dict into DiscoveredModel records.

    Accepts the shape produced by ``yuanbao_browser.sanitize_model_catalog()``
    (``{"models": [{"id": ..., "name": ..., "modes": [...], "sub_models": [...]}]}``)
    as well as raw family/mode lists with equivalent keys.
    """
    if not isinstance(raw_catalog, dict):
        return []
    families = raw_catalog.get("models")
    if not isinstance(families, list):
        families = _extract_rows(raw_catalog, "models", "modelList", "data")
    if not isinstance(families, list):
        return []

    def _walk_families(nodes: list[Any], depth: int = 0) -> list[dict[str, Any]]:
        if depth > 6:
            return []
        flat: list[dict[str, Any]] = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            children = node.get("sub_models") or node.get("subModelList") or []
            if isinstance(children, list) and children:
                flat.extend(_walk_families(children, depth + 1))
            if node.get("modes") or node.get("agentModeModelList") or not children:
                flat.append(node)
        return flat

    def _leaf_modes(family: dict[str, Any]) -> list[dict[str, Any]]:
        raw_modes = family.get("modes") or family.get("agentModeModelList") or []
        out: list[dict[str, Any]] = []
        if not isinstance(raw_modes, list):
            return out
        for leaf in raw_modes:
            if not isinstance(leaf, dict):
                continue
            if leaf.get("disable") is True:
                continue
            chat_id = _pick_text(leaf, "chat_model_id", "modelId", "chatModelId", limit=128)
            if not chat_id:
                continue
            mode_type = leaf.get("mode_type", leaf.get("modeType"))
            if type(mode_type) is not int or mode_type not in (1, 2, 3):
                mode_type = None
            raw_funcs = leaf.get("support_functions", leaf.get("supportFunctions"))
            funcs = (
                [_clean_text(x, 128) for x in raw_funcs if isinstance(x, str) and x.strip()]
                if isinstance(raw_funcs, list)
                else []
            )
            out.append({
                "chat_model_id": chat_id,
                "name": _pick_text(leaf, "name", "modelName", limit=128),
                "mode_type": mode_type,
                "support_functions": funcs,
                "choose_default": leaf.get("choose_default", leaf.get("chooseDefault")) is True,
            })
        return out

    results: list[DiscoveredModel] = []
    for family in _walk_families(families):
        fam_id = _pick_text(family, "id", "chatModelId", limit=128)
        fam_name = _pick_text(family, "name", "modelName", limit=128)
        leaves = _leaf_modes(family)
        if not leaves:
            continue

        # Identify whether this family maps to a known built-in external ID.
        known_ext = ""
        for leaf in leaves:
            mapped = _YUANBAO_KNOWN_BY_CHAT_ID.get(leaf["chat_model_id"])
            if mapped:
                known_ext = mapped
                break

        low_leaf = next((lf for lf in leaves if lf["mode_type"] == 1), None)
        high_leaf = next((lf for lf in leaves if lf["mode_type"] == 2), None)
        expert_leaf = next((lf for lf in leaves if lf["mode_type"] == 3), None)

        if low_leaf or high_leaf:
            primary = low_leaf or high_leaf
        elif expert_leaf:
            primary = expert_leaf
        else:
            primary = next((lf for lf in leaves if lf["choose_default"]), leaves[0])

        if known_ext:
            ext_id = known_ext
        else:
            base = fam_id or primary["chat_model_id"]
            lowered = base.lower()
            if lowered.startswith(("hy4", "yb-")) or lowered == "ds":
                ext_id = _safe_model_id(base)
            else:
                ext_id = _safe_model_id(base, prefix="yb-")
        if not ext_id:
            continue

        model_literal = _pick_text(family, "model_literal", "modelLiteral", limit=128) or _YUANBAO_DEFAULT_LITERAL
        parent_id = (
            _pick_text(family, "parent_model_id", "parentModelId", limit=128)
            or (low_leaf["chat_model_id"] if low_leaf else primary["chat_model_id"])
        )
        internal: dict[str, Any] = {
            "chat_model_id": primary["chat_model_id"],
            "parent_model_id": parent_id,
            "model_literal": model_literal,
            "support_functions": list(primary["support_functions"]),
        }
        if primary["mode_type"] is not None:
            internal["mode_type"] = primary["mode_type"]

        variants: tuple[str, ...] = ()
        if low_leaf and high_leaf:
            internal["modes"] = {
                "low": {
                    "chat_model_id": low_leaf["chat_model_id"],
                    "mode_type": 1,
                    "support_functions": list(low_leaf["support_functions"]),
                },
                "high": {
                    "chat_model_id": high_leaf["chat_model_id"],
                    "mode_type": 2,
                    "support_functions": list(high_leaf["support_functions"]),
                },
            }
            variants = ("low", "high")

        # Keep built-in display names concise when already canonical.
        display = ext_id if known_ext and not fam_name else (fam_name or primary["name"] or ext_id)
        if known_ext:
            display = ext_id

        results.append(DiscoveredModel(
            id=ext_id,
            provider="yuanbao",
            display=display,
            internal=internal,
            capabilities={
                "input": ["text"],
                "output": ["text"],
                "reasoning": {"supported": bool(high_leaf or expert_leaf or variants)},
            },
            variants=variants,
            source="discovered",
            usable=True,
        ))
    return _dedupe_models(results)


def parse_qwen_models(raw: Any) -> list[DiscoveredModel]:
    """Parse OpenWebUI-style ``/api/models`` response into DiscoveredModel list."""
    rows = _extract_rows(raw, "data", "models", "items")
    out: list[DiscoveredModel] = []
    for row in rows:
        raw_id = _pick_text(row, "id", "model", "model_id", limit=128)
        if not raw_id:
            continue
        display = _pick_text(row, "name", "display", "title", limit=128) or raw_id
        info = row.get("info") if isinstance(row.get("info"), dict) else {}
        meta = info.get("meta") if isinstance(info.get("meta"), dict) else {}
        if not meta and isinstance(row.get("meta"), dict):
            meta = row["meta"]
        caps_raw = meta.get("capabilities") if isinstance(meta.get("capabilities"), dict) else {}
        inputs = ["text"]
        if caps_raw.get("vision") is True or caps_raw.get("image") is True or "vl" in raw_id.lower():
            inputs = ["image", "text"]
        reasoning_val = caps_raw.get("thinking")
        if reasoning_val is None:
            reasoning_val = caps_raw.get("reasoning")
        reasoning = reasoning_val if isinstance(reasoning_val, bool) else True

        limits: dict[str, int] = {}
        ctx = (
            _positive_int(meta.get("max_context_length"))
            or _positive_int(row.get("max_context_length"))
            or _positive_int(row.get("context_length"))
        )
        out_tok = (
            _positive_int(meta.get("max_output_tokens"))
            or _positive_int(row.get("max_output_tokens"))
            or _positive_int(meta.get("max_tokens"))
        )
        if ctx:
            limits["context"] = ctx
        if out_tok:
            limits["output"] = out_tok

        out.append(DiscoveredModel(
            id=raw_id,
            provider="qwen",
            display=display,
            internal={"id": raw_id},
            capabilities={
                "input": inputs,
                "output": ["text"],
                "reasoning": {"supported": reasoning},
            },
            limits=limits,
            variants=("low", "medium", "high") if reasoning else (),
            source="discovered",
            usable=True,
        ))
    return _dedupe_models(out)


def parse_chatglm_models(raw: Any) -> list[DiscoveredModel]:
    """Parse ChatGLM model/assistant configuration payloads.

    Retired exact ID ``GLM-5.3`` is explicitly skipped.
    """
    rows = _extract_rows(raw, "models", "model_list", "model_configs", "data", "result")
    out: list[DiscoveredModel] = []
    for row in rows:
        selected = _pick_text(row, "selected_model", "model_code", "code", "id", "model", limit=128)
        raw_id = _pick_text(row, "id", "model_id", "selected_model", "model_code", "code", "model", limit=128)
        if not raw_id and not selected:
            continue
        ext_id = raw_id or selected
        # Never re-advertise retired exact GLM-5.3.
        if ext_id.lower() == "glm-5.3" or (selected and selected.lower() == "glm-5.3"):
            continue
        display = _pick_text(row, "name", "display", "display_name", "title", limit=128) or ext_id
        inputs = ["image", "text"] if row.get("vision") is not False else ["text"]
        reasoning = row.get("reasoning") if isinstance(row.get("reasoning"), bool) else True
        limits: dict[str, int] = {}
        ctx = _positive_int(row.get("context_length")) or _positive_int(row.get("max_context_length"))
        out_tok = _positive_int(row.get("max_output_tokens"))
        if ctx:
            limits["context"] = ctx
        if out_tok:
            limits["output"] = out_tok
        internal: dict[str, Any] = {"selected_model": selected or ext_id.lower()}
        assistant_id = _pick_text(row, "assistant_id", limit=128)
        if assistant_id:
            internal["assistant_id"] = assistant_id

        out.append(DiscoveredModel(
            id=ext_id,
            provider="chatglm",
            display=display,
            internal=internal,
            capabilities={
                "input": inputs,
                "output": ["text"],
                "reasoning": {"supported": reasoning},
            },
            limits=limits,
            variants=("low", "medium", "high") if reasoning else (),
            source="discovered",
            usable=True,
        ))
    return _dedupe_models(out)


def parse_kimi_models(raw: Any) -> list[DiscoveredModel]:
    """Parse Kimi model-list payloads and infer/preserve Connect ``scenario``."""
    rows = _extract_rows(raw, "models", "data", "items", "result")
    out: list[DiscoveredModel] = []
    for row in rows:
        internal_id = _pick_text(row, "internal_id", "model_id", "id", "model", limit=128)
        ext_id = _pick_text(row, "id", "external_id", "model", "internal_id", limit=128)
        if not ext_id or not internal_id:
            continue
        display = _pick_text(row, "display", "display_name", "name", "title", limit=128) or ext_id
        raw_scenario = _pick_text(row, "scenario", limit=64)
        if raw_scenario:
            scenario = raw_scenario
        elif (
            row.get("is_agent") is True
            or row.get("agent") is True
            or internal_id.lower() in _KIMI_KNOWN_AGENT_IDS
            or _KIMI_AGENT_HINT_RE.search(internal_id)
        ):
            scenario = "SCENARIO_OK_COMPUTER"
        else:
            scenario = "SCENARIO_CHAT"

        reasoning = row.get("thinking") if isinstance(row.get("thinking"), bool) else True
        if isinstance(row.get("reasoning"), bool):
            reasoning = row["reasoning"]
        inputs = ["image", "text"] if row.get("vision") is True else ["text"]
        limits: dict[str, int] = {}
        ctx = _positive_int(row.get("context_length")) or _positive_int(row.get("max_context_length"))
        out_tok = _positive_int(row.get("max_output_tokens"))
        if ctx:
            limits["context"] = ctx
        if out_tok:
            limits["output"] = out_tok

        out.append(DiscoveredModel(
            id=ext_id,
            provider="kimi",
            display=display,
            internal={"id": internal_id, "scenario": scenario},
            capabilities={
                "input": inputs,
                "output": ["text"],
                "reasoning": {"supported": reasoning},
            },
            limits=limits,
            source="discovered",
            usable=True,
        ))
    return _dedupe_models(out)


def parse_deepseek_models(raw: Any) -> list[DiscoveredModel]:
    """Parse DeepSeek web model/config payload.

    DeepSeek's web app effectively exposes one flagship model plus toggles.
    When upstream only announces a new version/display name, update the display
    label on the canonical logical ID rather than churning model IDs.
    """
    rows = _extract_rows(raw, "models", "data", "items")
    if not rows and isinstance(raw, dict):
        # Single-model config object shape, e.g. {"model": "DeepSeek-V4.2", "display": "..."}
        data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        biz = data.get("biz_data") if isinstance(data.get("biz_data"), dict) else data
        if isinstance(biz, dict):
            name = _pick_text(biz, "display", "display_name", "name", "model_name", "version", limit=128)
            if name:
                return [DiscoveredModel(
                    id=_DEEPSEEK_PRIMARY_ID,
                    provider="deepseek",
                    display=name,
                    capabilities={
                        "input": ["image", "text"],
                        "output": ["text"],
                        "reasoning": {"supported": True},
                    },
                    source="discovered",
                    usable=True,
                )]
        return []

    if len(rows) == 1:
        row = rows[0]
        display = _pick_text(row, "display", "display_name", "name", "title", limit=128) or _pick_text(row, "id", limit=128)
        raw_id = _pick_text(row, "id", "model", limit=128)
        internal = {"id": raw_id} if raw_id and raw_id != _DEEPSEEK_PRIMARY_ID else {}
        return [DiscoveredModel(
            id=_DEEPSEEK_PRIMARY_ID,
            provider="deepseek",
            display=display or "DeepSeek V4.1 Flash",
            internal=internal,
            capabilities={
                "input": ["image", "text"],
                "output": ["text"],
                "reasoning": {"supported": True},
            },
            source="discovered",
            usable=True,
        )]

    out: list[DiscoveredModel] = []
    for row in rows:
        raw_id = _pick_text(row, "id", "model", limit=128)
        if not raw_id or raw_id == "default":
            continue
        display = _pick_text(row, "display", "display_name", "name", "title", limit=128) or raw_id
        reasoning = row.get("reasoning") if isinstance(row.get("reasoning"), bool) else True
        out.append(DiscoveredModel(
            id=raw_id,
            provider="deepseek",
            display=display,
            internal={"id": raw_id},
            capabilities={
                "input": ["image", "text"],
                "output": ["text"],
                "reasoning": {"supported": reasoning},
            },
            source="discovered",
            usable=True,
        ))
    return _dedupe_models(out)


# ── HTTP helper for live probers ─────────────────────────────────────────────
def _experimental_rest_discovery_enabled() -> bool:
    return os.environ.get("WAPI_EXPERIMENTAL_REST_DISCOVERY", "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _http_get_json(
    url: str,
    headers: dict[str, str] | None = None,
    *,
    timeout_s: float = _PROBE_TIMEOUT_S,
    egress: str = "system",
    proxy: str = "",
) -> Any:
    import urllib.parse

    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        req = urllib.request.Request(url, headers=dict(headers or {}), method="GET")
        with urllib.request.urlopen(req, timeout=float(timeout_s)) as resp:
            raw = resp.read(_MAX_PROBE_BYTES + 1)
    else:
        from .adapters import netutil

        _, path = netutil.split_url(url, default_host=host)
        conn = netutil.open_conn(
            url,
            max(1, int(timeout_s)),
            egress=egress,
            proxy=proxy,
            default_host=host,
        )
        try:
            conn.request("GET", path, headers=dict(headers or {}))
            resp = conn.getresponse()
            if resp.status >= 400:
                raise urllib.error.HTTPError(
                    url, resp.status, resp.reason or "", resp.headers, None
                )
            raw = resp.read(_MAX_PROBE_BYTES + 1)
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    if len(raw) > _MAX_PROBE_BYTES:
        raise ValueError("probe response exceeded size limit")
    return json.loads(raw.decode("utf-8", "replace"))


def _first_ready_account(store: Any, provider: str) -> dict | None:
    if store is None:
        return None
    try:
        from .adapters.base import account_ready

        for acc in store.list_accounts(provider) or []:
            if (
                int(acc.get("enabled", 1) or 0) != 0
                and (acc.get("health") or "ok") != "expired"
                and account_ready(acc)
            ):
                return acc
    except Exception:  # noqa: BLE001
        return None
    return None


def _account_client(registry: Any, provider: str, account_id: str) -> Any:
    if registry is None:
        return None
    try:
        if account_id:
            ac = registry.pick_by_id(account_id)
            if ac is not None:
                return getattr(ac, "client", None)
    except Exception:  # noqa: BLE001
        pass
    return None


# ── Live probers (read-only, short timeout, fail-closed) ─────────────────────
def probe_yuanbao(
    store: Any,
    registry: Any = None,
    *,
    fetcher: Callable[[str, dict[str, str]], Any] | None = None,
    start_relay: bool = False,
) -> list[DiscoveredModel]:
    acc = _first_ready_account(store, "yuanbao")
    if acc is None:
        return []
    acc_id = str(acc.get("id") or "")
    client = _account_client(registry, "yuanbao", acc_id)
    if fetcher is not None:
        raw = fetcher("yuanbao", {"account_id": acc_id})
        return parse_yuanbao_catalog(raw) if isinstance(raw, dict) else []
    if client is not None and hasattr(client, "fetch_model_catalog"):
        raw = client.fetch_model_catalog(start_relay=start_relay, timeout_s=_PROBE_TIMEOUT_S)
        return parse_yuanbao_catalog(raw)
    # Fallback: probe an already-running relay without launching a browser window.
    try:
        from .browser_session import state as relay_state

        st = relay_state.read_state(acc_id)
        port = int(st.get("port") or 0)
        token = relay_state.relay_token(acc_id)
    except Exception:  # noqa: BLE001
        return []
    if not port or not token:
        return []
    raw = _http_get_json(
        f"http://127.0.0.1:{port}/models",
        headers={"X-Relay-Token": token},
        timeout_s=_PROBE_TIMEOUT_S,
    )
    return parse_yuanbao_catalog(raw)


def probe_qwen(
    store: Any,
    registry: Any = None,
    *,
    fetcher: Callable[[str, dict[str, str]], Any] | None = None,
) -> list[DiscoveredModel]:
    acc = _first_ready_account(store, "qwen")
    if acc is None:
        return []
    acc_id = str(acc.get("id") or "")
    base_url = str(acc.get("base_url") or "https://chat.qwen.ai").rstrip("/")
    if fetcher is not None:
        raw = fetcher(f"{base_url}/api/models", {})
        return parse_qwen_models(raw)
    # 1) Prefer an already-running local qwen relay (uses authenticated page context).
    try:
        from .qwen_relay import read_state as load_qwen_state

        st = load_qwen_state(acc_id)
        port = int((st or {}).get("port") or 0)
        token = str((st or {}).get("token") or "")
        if port and token:
            raw = _http_get_json(
                f"http://127.0.0.1:{port}/models",
                headers={"X-Relay-Token": token},
                timeout_s=_PROBE_TIMEOUT_S,
            )
            parsed = parse_qwen_models(raw)
            if parsed:
                return parsed
    except Exception:  # noqa: BLE001
        pass
    # 2) Direct authenticated HTTP probe fallback.
    # On Windows, avoid raw Python HTTP calls to chat.qwen.ai when no WebView2
    # relay is running (anti-ban hygiene); opt in via WAPI_EXPERIMENTAL_REST_DISCOVERY.
    import urllib.parse

    qwen_host = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    if (
        os.name == "nt"
        and (qwen_host == "chat.qwen.ai" or qwen_host.endswith(".qwen.ai"))
        and not _experimental_rest_discovery_enabled()
    ):
        return []
    egress = str(acc.get("egress") or "system")
    proxy = str(acc.get("proxy") or "")
    client = _account_client(registry, "qwen", acc_id)
    if client is not None and hasattr(client, "config"):
        from .adapters.qwen.client import _build_headers

        headers = _build_headers(client.config, stream=False)
        raw = _http_get_json(
            f"{client.config.base_url.rstrip('/')}/api/models",
            headers=headers,
            egress=getattr(client.config, "egress", egress),
            proxy=getattr(client.config, "proxy", proxy),
        )
        return parse_qwen_models(raw)
    token = str(acc.get("auth_token") or "")
    if not token:
        return []
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "Origin": base_url,
        "Referer": f"{base_url}/",
    }
    if acc.get("cookie"):
        headers["Cookie"] = str(acc["cookie"])
    return parse_qwen_models(
        _http_get_json(f"{base_url}/api/models", headers=headers, egress=egress, proxy=proxy)
    )


def probe_chatglm(
    store: Any,
    registry: Any = None,
    *,
    fetcher: Callable[[str, dict[str, str]], Any] | None = None,
) -> list[DiscoveredModel]:
    acc = _first_ready_account(store, "chatglm")
    if acc is None:
        return []
    acc_id = str(acc.get("id") or "")
    base_url = str(acc.get("base_url") or "https://chatglm.cn").rstrip("/")
    url = f"{base_url}/chatglm/backend-api/assistant/models"
    if fetcher is not None:
        return parse_chatglm_models(fetcher(url, {}))
    # Unverified REST path returns 404 on chatglm.cn; opt-in only.
    if not _experimental_rest_discovery_enabled():
        return []
    client = _account_client(registry, "chatglm", acc_id)
    if client is None or not hasattr(client, "config"):
        return []
    from .adapters.chatglm.client import _build_headers

    token = ""
    if hasattr(client, "_get_access_token"):
        token = str(client._get_access_token() or "")
    headers = _build_headers(
        client.config.sign_secret,
        token=token or None,
        device_id=client.config.device_id,
        user_agent=client.config.user_agent,
        device_model=client.config.device_model,
    )
    headers["Accept"] = "application/json"
    return parse_chatglm_models(_http_get_json(
        url, headers=headers,
        egress=getattr(client.config, "egress", str(acc.get("egress") or "system")),
        proxy=getattr(client.config, "proxy", str(acc.get("proxy") or "")),
    ))


def probe_kimi(
    store: Any,
    registry: Any = None,
    *,
    fetcher: Callable[[str, dict[str, str]], Any] | None = None,
) -> list[DiscoveredModel]:
    acc = _first_ready_account(store, "kimi")
    if acc is None:
        return []
    acc_id = str(acc.get("id") or "")
    base_url = str(acc.get("base_url") or "https://www.kimi.com").rstrip("/")
    url = f"{base_url}/api/chat/models"
    if fetcher is not None:
        return parse_kimi_models(fetcher(url, {}))
    # Kimi uses Connect RPC rather than a public REST /models endpoint; opt-in only.
    if not _experimental_rest_discovery_enabled():
        return []
    client = _account_client(registry, "kimi", acc_id)
    if client is None or not hasattr(client, "config"):
        return []
    from .adapters.kimi.client import _build_headers

    headers = _build_headers(client.config, stream=False)
    return parse_kimi_models(_http_get_json(
        url, headers=headers,
        egress=getattr(client.config, "egress", str(acc.get("egress") or "system")),
        proxy=getattr(client.config, "proxy", str(acc.get("proxy") or "")),
    ))


def probe_deepseek(
    store: Any,
    registry: Any = None,
    *,
    fetcher: Callable[[str, dict[str, str]], Any] | None = None,
) -> list[DiscoveredModel]:
    acc = _first_ready_account(store, "deepseek")
    if acc is None:
        return []
    base_url = str(acc.get("base_url") or "https://chat.deepseek.com").rstrip("/")
    url = f"{base_url}/api/v0/chat/models"
    if fetcher is not None:
        return parse_deepseek_models(fetcher(url, {}))
    # DeepSeek web has no public /models REST endpoint and triggers WAF 429; opt-in only.
    if not _experimental_rest_discovery_enabled():
        return []
    token = str(acc.get("auth_token") or "")
    if not token:
        return []
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "Origin": base_url,
        "Referer": f"{base_url}/",
    }
    return parse_deepseek_models(_http_get_json(
        url, headers=headers,
        egress=str(acc.get("egress") or "system"),
        proxy=str(acc.get("proxy") or ""),
    ))


# Injectable structured probes for tests and future extensions.
STRUCTURED_PROBES: dict[str, Callable[..., list[DiscoveredModel]]] = {
    "deepseek": probe_deepseek,
    "chatglm": probe_chatglm,
    "kimi": probe_kimi,
    "qwen": probe_qwen,
    "yuanbao": probe_yuanbao,
}


# ── TTL-cached single-flight sync manager ────────────────────────────────────
def _configured_ttl(store: Any) -> float:
    raw_env = os.environ.get("WAPI_DISCOVERY_TTL_S", "").strip()
    if raw_env:
        try:
            return max(0.0, float(raw_env))
        except ValueError:
            pass
    if store is not None:
        try:
            val = str(store.get_setting("model_discovery_ttl_s", "") or "").strip()
            if val:
                return max(0.0, float(val))
        except Exception:  # noqa: BLE001
            pass
    return float(DEFAULT_DISCOVERY_TTL_S)


class CatalogSyncManager:
    """Single-flight, TTL-cached coordinator for structured discovery & rules."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._meta_lock = threading.Lock()
        self._provider_locks: dict[str, threading.Lock] = {}
        self._last_synced_at: dict[str, float] = {}
        self._cooldown_until: dict[str, float] = {}
        self._last_result: dict[str, dict[str, Any]] = {}

    def _lock_for(self, provider: str) -> threading.Lock:
        with self._meta_lock:
            lock = self._provider_locks.get(provider)
            if lock is None:
                lock = threading.Lock()
                self._provider_locks[provider] = lock
            return lock

    def reset(self) -> None:
        with self._meta_lock:
            self._last_synced_at.clear()
            self._cooldown_until.clear()
            self._last_result.clear()

    def status(self) -> dict[str, Any]:
        with self._meta_lock:
            return {
                "last_synced_at": dict(self._last_synced_at),
                "last_result": json.loads(json.dumps(self._last_result, ensure_ascii=False)),
            }

    def sync(
        self,
        store: Any = None,
        registry: Any = None,
        *,
        provider: str | None = None,
        force: bool = False,
        include_remote_rules: bool = True,
        use_default_remote_rules: bool = False,
        start_relay: bool = False,
        ttl_s: float | None = None,
    ) -> dict[str, Any]:
        from . import models_config

        added: dict[str, list[str]] = {}
        updated: dict[str, list[str]] = {}
        skipped: dict[str, list[str]] = {}
        errors: dict[str, str] = {}
        providers_summary: dict[str, dict[str, Any]] = {}
        remote_summary: dict[str, Any] | None = None

        if include_remote_rules:
            try:
                from . import remote_catalog

                remote_summary = remote_catalog.sync_if_enabled(
                    store, force=force, use_default=use_default_remote_rules
                )
                if remote_summary and remote_summary.get("applied"):
                    for prov, items in (remote_summary.get("added") or {}).items():
                        added.setdefault(prov, []).extend(items)
                    for prov, items in (remote_summary.get("updated") or {}).items():
                        updated.setdefault(prov, []).extend(items)
            except Exception as exc:  # noqa: BLE001
                errors["remote_rules"] = str(exc)[:240]
                log.warning("远程模型规则同步失败（忽略不影响本地）: %s", exc)

        target_providers = (
            [str(provider).strip().lower()]
            if provider and str(provider).strip()
            else list(_BUILTIN_PROVIDERS)
        )
        effective_ttl = _configured_ttl(store) if ttl_s is None else max(0.0, float(ttl_s))

        from concurrent.futures import ThreadPoolExecutor

        def _sync_one(prov: str) -> tuple[str, dict[str, Any], dict[str, Any], str]:
            probe_fn = STRUCTURED_PROBES.get(prov)
            if probe_fn is None:
                return prov, {}, {}, ""
            lock = self._lock_for(prov)
            with lock:
                now = self._clock()
                with self._meta_lock:
                    last_at = self._last_synced_at.get(prov, 0.0)
                    cooldown_until = self._cooldown_until.get(prov, 0.0)
                    cached_res = self._last_result.get(prov)
                if not force and cooldown_until > now:
                    return prov, {
                        "status": "cooldown",
                        "cooldown_until": cooldown_until,
                    }, {}, ""
                if not force and last_at > 0 and (now - last_at) < effective_ttl:
                    return prov, {
                        "status": "cached",
                        "last_synced_at": last_at,
                        "count": int((cached_res or {}).get("count", 0)),
                    }, {}, ""
                try:
                    kwargs: dict[str, Any] = {}
                    if prov == "yuanbao" and probe_fn is probe_yuanbao:
                        kwargs["start_relay"] = start_relay
                    discovered = list(probe_fn(store, registry, **kwargs) or [])
                    payload = [
                        item.to_upsert_dict() if isinstance(item, DiscoveredModel) else item
                        for item in discovered
                    ]
                    if payload:
                        res = models_config.upsert_discovered_models(prov, payload)
                    else:
                        res = {"added": [], "updated": [], "skipped": []}
                    summary = {
                        "status": "ok" if payload else "empty",
                        "count": len(payload),
                        "added": list(res.get("added") or []),
                        "updated": list(res.get("updated") or []),
                        "skipped": list(res.get("skipped") or []),
                        "last_synced_at": now,
                    }
                    with self._meta_lock:
                        self._last_synced_at[prov] = now
                        self._cooldown_until.pop(prov, None)
                        self._last_result[prov] = summary
                    return prov, summary, res, ""
                except Exception as exc:  # noqa: BLE001
                    msg = f"{type(exc).__name__}: {str(exc)[:200]}"
                    cooldown_s = RATE_LIMIT_COOLDOWN_S if "429" in msg else ERROR_COOLDOWN_S
                    with self._meta_lock:
                        self._cooldown_until[prov] = now + cooldown_s
                    log.warning("上游模型结构化探测失败 %s: %s (冷却 %.0fs)", prov, msg, cooldown_s)
                    return prov, {"status": "error", "error": msg, "cooldown_until": now + cooldown_s}, {}, msg

        active_providers = [p for p in target_providers if p in STRUCTURED_PROBES]
        if len(active_providers) > 1:
            with ThreadPoolExecutor(max_workers=min(5, len(active_providers))) as pool:
                outcomes = list(pool.map(_sync_one, active_providers))
        else:
            outcomes = [_sync_one(p) for p in active_providers]

        for prov, summary, res, err_msg in outcomes:
            if summary:
                providers_summary[prov] = summary
            if err_msg:
                errors[prov] = err_msg
                continue
            if res.get("added"):
                added.setdefault(prov, []).extend(res["added"])
            if res.get("updated"):
                updated.setdefault(prov, []).extend(res["updated"])
            if res.get("skipped"):
                skipped.setdefault(prov, []).extend(res["skipped"])

        return {
            "ok": not errors,
            "added": added,
            "updated": updated,
            "skipped": skipped,
            "errors": errors,
            "providers": providers_summary,
            **({"remote_rules": remote_summary} if remote_summary is not None else {}),
        }


_DEFAULT_MANAGER = CatalogSyncManager()


def default_manager() -> CatalogSyncManager:
    return _DEFAULT_MANAGER


def sync(
    store: Any = None,
    registry: Any = None,
    *,
    provider: str | None = None,
    force: bool = False,
    include_remote_rules: bool = True,
    use_default_remote_rules: bool = False,
    start_relay: bool = False,
    ttl_s: float | None = None,
) -> dict[str, Any]:
    return _DEFAULT_MANAGER.sync(
        store,
        registry,
        provider=provider,
        force=force,
        include_remote_rules=include_remote_rules,
        use_default_remote_rules=use_default_remote_rules,
        start_relay=start_relay,
        ttl_s=ttl_s,
    )


def mark_model_smoke_passed(model_id: str) -> bool:
    """Best-effort promote ``discovered`` -> ``smoke_passed`` after a 200 OK chat."""
    try:
        from . import models_config

        return bool(models_config.mark_model_smoke_passed(model_id))
    except Exception:  # noqa: BLE001
        return False
