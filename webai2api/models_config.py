"""单一模型注册表：v2 catalog、v1 迁移、保真读写与路由访问器。"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from .paths import user_data_dir

log = logging.getLogger("webai2api.models_config")

CONFIG_FILENAME = "models.json"
SCHEMA_VERSION = 2

_DEFAULT_LIMITS: dict[str, dict[str, int]] = {
    "deepseek": {"context": 131_072, "output": 32_768},
    "chatglm": {"context": 1_048_576, "output": 131_072},
    "kimi": {"context": 262_144, "output": 32_768},
    "qwen": {"context": 262_144, "output": 65_536},
    # 元宝网页版 limits 仍是保守占位（真实额度待实测后按证据调整）。
    "yuanbao": {"context": 131_072, "output": 32_768},
}
_DEFAULT_PREFIXES: dict[str, list[str]] = {
    "deepseek": ["deepseek"],
    "chatglm": ["glm"],
    "kimi": ["kimi", "moonshot"],
    "qwen": ["qwen"],
    "yuanbao": ["hy4", "ds", "yb"],
}
_DEFAULT_MODELS: dict[str, list[str]] = {
    "deepseek": ["deepseek-v4.1-flash"],
    "chatglm": ["GLM-5.4", "GLM-5.3-Flash"],
    "kimi": ["kimi-k3", "kimi-k2.8", "kimi-k2.6"],
    "qwen": ["qwen3.7-plus", "qwen3.8-max", "qwen3.8-omni-flash"],
    "yuanbao": ["hy4-flash", "hy4", "ds"],
}
# Yuanbao wire IDs are historical names, not public model versions. Its five
# mode selections come from the authenticated page catalog (build 7ef0b0a1, 2026-12-22).
# Empty support_functions means no optional feature is requested, not a mode flag.
_DEFAULT_INTERNAL: dict[str, dict] = {
    # User-authorized fresh website chats, 2026-12-23, quick/low mode only.
    # Version selector evidence is not general feature or gateway acceptance.
    "GLM-5.4": {"selected_model": "glm-5.4"},
    "GLM-5.3-Flash": {"selected_model": "glm-5.3-flash"},
    "hy4-flash": {
        "chat_model_id": "hunyuan_gpt_175B_0404",
        "parent_model_id": "hunyuan_gpt_175B_0404",
        "model_literal": "gpt_175B_0404",
        "support_functions": [],
        "mode_type": 1,
        "modes": {
            "low": {"chat_model_id": "hunyuan_gpt_175B_0404", "mode_type": 1, "support_functions": []},
            "high": {"chat_model_id": "hunyuan_t1", "mode_type": 2, "support_functions": []},
        },
    },
    "hy4": {
        "chat_model_id": "hunyuan_omnipotent",
        "parent_model_id": "hunyuan_gpt_175B_0404",
        "model_literal": "gpt_175B_0404",
        "support_functions": [],
        "mode_type": 3,
    },
    "ds": {
        "chat_model_id": "deep_seek_v3",
        "parent_model_id": "deep_seek_v3",
        "model_literal": "gpt_175B_0404",
        "support_functions": [],
        "mode_type": 1,
        "modes": {
            "low": {"chat_model_id": "deep_seek_v3", "mode_type": 1, "support_functions": []},
            "high": {"chat_model_id": "deep_seek", "mode_type": 2, "support_functions": []},
        },
    },
}
# v1 internal_map 仅用于 Kimi；v2 未设置 internal.id 的模型仍可原样透传。

def _new_model_entry(provider: str, model: str, *, legacy: bool = False) -> dict:
    """Make a complete v2 record. Legacy migration preserves the former caps."""
    limits = dict(_DEFAULT_LIMITS.get(provider, _DEFAULT_LIMITS["deepseek"]))
    if legacy:
        # The v1 provider-wide vision declaration was deepseek/chatglm. Persist
        # that effective value in every migrated record so capabilities no
        # longer depend on a runtime allowlist.
        inputs = ["image", "text"] if provider in ("deepseek", "chatglm") else ["text"]
        reasoning = model.lower() not in ("deepseek-chat", "deepseek-v4-flash")
    else:
        inputs = ["text"]
        reasoning = True
    return {
        "provider": provider,
        "display": model,
        "capabilities": {
            "input": inputs,
            "output": ["text"],
            "reasoning": {"supported": reasoning},
        },
        "limits": limits,
        "internal": {
            "id": "", "scenario": "", "chat_model_id": "",
            "model_literal": "", "support_functions": [],
        },
        "verified": False,
        "deprecated": False,
    }


def _default_models() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for provider, mids in _DEFAULT_MODELS.items():
        for mid in mids:
            entry = _new_model_entry(provider, mid, legacy=True)
            internal = _DEFAULT_INTERNAL.get(mid)
            if internal:
                entry["internal"].update(json.loads(json.dumps(internal)))
            out[mid] = entry
    return out


_DEFAULT_QUALITY = {
    "qwen3.8-max": {
        "state": "degraded",
        "reason": "candidate_interleave_residual",
        "evidence": "adapters/qwen/client.py:273-331; tests/test_qwen_response_filter.py",
        "since": "2026-10-25",
        "review_by": "2026-12-31",
        "decided_by": "release-0.1.28",
    }
}

# v2 code fallback: the same shape as data/models.json. Runtime user data remains
# authoritative whenever it exists.
DEFAULT_CONFIG: dict = {
    "schema_version": SCHEMA_VERSION,
    "catalog_empty": False,
    "platforms": {
        provider: {
            "kind": "web",
            "prefixes": list(_DEFAULT_PREFIXES[provider]),
            "cookie_hosts": [],
            "default_model": mids[0],
        }
        for provider, mids in _DEFAULT_MODELS.items()
    },
    "models": _default_models(),
    "meta": {
        "GLM-5.4": {"variants": ["low", "medium", "high"]},
        "GLM-5.3-Flash": {"variants": ["low", "medium", "high"]},
        "qwen3.7-plus": {"variants": ["low", "medium", "high"]},
        "qwen3.8-max": {"variants": ["low", "medium", "high"]},
        "qwen3.8-omni-flash": {"variants": ["low", "medium", "high"]},
        "hy4-flash": {"variants": ["low", "high"]},
        "ds": {"variants": ["low", "high"]},
    },
    "aliases": {
        "yb-hunyuan": "hy4-flash",
        "yb-deepseek-v3": "ds",
        "hunyuan-4-flash": "hy4-flash",
        "hunyuan-4": "hy4",
        "yuanbao-deepseek": "ds",
    },
    # Compatibility meaning: provider default model only; never a degradation chain.
    "fallbacks": {
        "deepseek": "deepseek-v4.1-flash",
        "chatglm": "GLM-5.4",
        "kimi": "kimi-k3",
        "qwen": "qwen3.7-plus",
        "yuanbao": "hy4-flash",
    },
    "prefixes": [],
    "internal_map": {},
    "quality": json.loads(json.dumps(_DEFAULT_QUALITY)),
    "fallback_chains": {
        "kimi-k3": ["kimi-k2.8", "kimi-k2.6"],
        "kimi-k2.8": ["kimi-k2.6"],
        "qwen3.8-max": ["qwen3.7-plus"],
        "qwen3.8-omni-flash": ["qwen3.7-plus"],
    },
    "fallback_policy": {
        "deepseek": {"enabled": False, "max_hops": 0},
        "chatglm": {"enabled": False, "max_hops": 0},
        "kimi": {"enabled": True, "max_hops": 2},
        "qwen": {"enabled": True, "max_hops": 1},
        "yuanbao": {"enabled": False, "max_hops": 0},
    },
    # Tracks only prefixes inferred by register_provider; never infer ownership
    # of older/user-authored prefixes from their spelling.
    "_auto_prefixes": {},
}

# Compatibility export for older imports. The authoritative runtime value is in
# config['prefixes'], which is derived from platforms[].prefixes.
DEFAULT_PREFIXES: tuple[tuple[str, str], ...] = tuple(
    (prefix, provider)
    for provider, prefixes in _DEFAULT_PREFIXES.items()
    for prefix in prefixes
)

_lock = threading.RLock()
_cached: dict | None = None
_cached_sig: tuple = ()
_cached_path: Path | None = None
_cached_read_only = False


class UnsupportedSchemaVersionError(ValueError):
    """Raised instead of overwriting a catalog written by a newer program."""


class RegistryValidationError(ValueError):
    """Raised when a candidate registry violates one or more catalog rules."""

    def __init__(self, errors: list[dict]):
        self.errors = errors
        codes = ", ".join(dict.fromkeys(str(e.get("code", "")) for e in errors))
        super().__init__(f"模型注册表校验失败: {codes}")


@dataclass(frozen=True)
class InternalSpec:
    id: str = ""
    scenario: str = ""
    chat_model_id: str = ""
    model_literal: str = ""
    support_functions: tuple[str, ...] = ()
    parent_model_id: str = ""
    mode_type: int | None = None
    modes: dict[str, dict] = field(default_factory=dict)


def config_path() -> Path:
    return user_data_dir() / CONFIG_FILENAME

# v1 save() 的历史位置；v2 高版本只读与写入检查已移至下方 load()/save()。
def _copy(value):
    return json.loads(json.dumps(value, ensure_ascii=False))


def _case_lookup(mapping: dict, key: str):
    if key in mapping:
        return mapping[key]
    target = str(key).lower()
    for name, value in mapping.items():
        if str(name).lower() == target:
            return value
    return None


def _provider_for_legacy_model(mid: str, prefixes: list) -> str:
    lowered = str(mid).lower()
    pairs = []
    for pair in prefixes:
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            pairs.append((str(pair[0]), str(pair[1])))
    for prefix, provider in sorted(pairs, key=lambda item: -len(item[0])):
        if prefix and lowered.startswith(prefix.lower()):
            return provider
    for provider, mids in _DEFAULT_MODELS.items():
        if mid in mids:
            return provider
    return "deepseek"


def migrate_v1_to_v2(raw: dict) -> dict:
    """Migrate a v1 catalog by moving each legacy key without losing data.

    Calling this on the result is a no-op, which makes file migration safe to
    retry. Unknown top-level and nested values are copied verbatim.
    """
    if not isinstance(raw, dict):
        raise TypeError("模型配置必须是 JSON 对象")
    version = raw.get("schema_version", raw.get("version", 1))
    try:
        version_number = int(version)
    except (TypeError, ValueError):
        version_number = 1
    if version_number > SCHEMA_VERSION:
        return _copy(raw)
    if version_number >= SCHEMA_VERSION and all(
        isinstance(item, dict) for item in (raw.get("models") or {}).values()
    ):
        return _copy(raw)

    migrated = _copy(raw)
    # `version` is the v1 spelling of `schema_version`, not an independent field.
    migrated.pop("version", None)
    migrated["schema_version"] = SCHEMA_VERSION

    raw_prefixes = raw.get("prefixes", [])
    pairs: list[list[str]] = []
    for item in raw_prefixes if isinstance(raw_prefixes, list) else []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            prefix, provider = str(item[0]), str(item[1])
            pairs.append([prefix, provider])

    platforms = _copy(raw.get("platforms", {})) if isinstance(raw.get("platforms"), dict) else {}
    for prefix, provider in pairs:
        platform = platforms.setdefault(provider, {})
        if isinstance(platform, dict):
            existing = platform.setdefault("prefixes", [])
            if isinstance(existing, list) and prefix not in existing:
                existing.append(prefix)
    migrated["platforms"] = platforms

    raw_models = raw.get("models", {})
    models: dict = {}
    if isinstance(raw_models, dict):
        for key, value in raw_models.items():
            if isinstance(value, list):
                provider = str(key)
                for item in value:
                    if not isinstance(item, str) or not item.strip():
                        continue
                    mid = item.strip()
                    entry = _new_model_entry(provider, mid, legacy=True)
                    meta = (raw.get("meta") or {}).get(mid) if isinstance(raw.get("meta"), dict) else None
                    if isinstance(meta, dict) and isinstance(meta.get("quality"), dict):
                        entry["quality"] = _copy(meta["quality"])
                    models[mid] = entry
            elif isinstance(value, dict):
                # Some deployed files were partially v2-shaped despite a v1
                # version marker. Preserve all record fields and fill only gaps.
                entry = _copy(value)
                provider = str(entry.get("provider") or _provider_for_legacy_model(str(key), pairs))
                defaults = _new_model_entry(provider, str(key), legacy=True)
                for field, default in defaults.items():
                    entry.setdefault(field, _copy(default))
                models[str(key)] = entry
            else:
                # Retain malformed/unknown values rather than silently deleting
                # data. The registry validator can report routing problems.
                models[str(key)] = _copy(value)
    migrated["models"] = models

    old_internal = raw.get("internal_map", {})
    internal_map = _copy(old_internal) if isinstance(old_internal, dict) else {}
    for mid, spec in internal_map.items():
        model = models.get(mid)
        if not isinstance(model, dict):
            provider = _provider_for_legacy_model(str(mid), pairs)
            model = _new_model_entry(provider, str(mid), legacy=True)
            models[str(mid)] = model
        internal = model.setdefault("internal", {})
        if not isinstance(internal, dict):
            internal = {"id": internal}
            model["internal"] = internal
        if isinstance(spec, dict):
            for field, value in spec.items():
                if internal.get(str(field)) in (None, ""):
                    internal[str(field)] = _copy(value)
        elif internal.get("id") in (None, ""):
            internal["id"] = str(spec)
    migrated["internal_map"] = internal_map
    migrated["prefixes"] = pairs
    migrated.setdefault("aliases", _copy(raw.get("aliases", {})))
    migrated.setdefault("fallbacks", _copy(raw.get("fallbacks", DEFAULT_CONFIG["fallbacks"])))
    migrated.setdefault("meta", _copy(raw.get("meta", {})))
    migrated.setdefault("quality", {
        mid: _copy(item) for mid, item in DEFAULT_CONFIG["quality"].items() if mid in models
    })
    migrated.setdefault("fallback_chains", {
        mid: list(chain) for mid, chain in DEFAULT_CONFIG["fallback_chains"].items()
        if mid in models and all(target in models for target in chain)
    })
    migrated.setdefault("fallback_policy", _copy(DEFAULT_CONFIG["fallback_policy"]))
    # Preserve an existing/default choice in the v2 platform record, while
    # honoring a model-specific legacy fallback when present.
    legacy_fallbacks = raw.get("fallbacks", {})
    legacy_fallbacks = legacy_fallbacks if isinstance(legacy_fallbacks, dict) else {}
    by_provider: dict[str, list[str]] = {}
    for mid, entry in models.items():
        if isinstance(entry, dict):
            by_provider.setdefault(str(entry.get("provider", "")), []).append(str(mid))
    for provider, mids in by_provider.items():
        platform = platforms.setdefault(provider, {})
        if not isinstance(platform, dict):
            continue
        platform.setdefault("kind", "web" if provider in _DEFAULT_PREFIXES else "custom")
        platform.setdefault("prefixes", list(_DEFAULT_PREFIXES.get(provider, [provider])))
        platform.setdefault("cookie_hosts", [])
        if not platform.get("default_model"):
            platform["default_model"] = str(legacy_fallbacks.get(provider) or (mids[0] if mids else ""))
    migrated["platforms"] = platforms
    migrated["prefixes"] = _derive_prefixes(platforms)
    migrated["internal_map"] = _derive_internal_map(models, internal_map)
    return migrated


def _derive_prefixes(platforms: dict) -> list[list[str]]:
    pairs: list[list[str]] = []
    if not isinstance(platforms, dict):
        return pairs
    for provider, platform in platforms.items():
        if not isinstance(platform, dict):
            continue
        prefixes = platform.get("prefixes", [])
        if not isinstance(prefixes, list):
            continue
        for prefix in prefixes:
            value = str(prefix).strip()
            if value and [value, str(provider)] not in pairs:
                pairs.append([value, str(provider)])
    return pairs


def _derive_internal_map(models: dict, fallback: dict | None = None) -> dict:
    result = _copy(fallback) if isinstance(fallback, dict) else {}
    if isinstance(models, dict):
        for mid, entry in models.items():
            if not isinstance(entry, dict):
                continue
            internal = entry.get("internal")
            if isinstance(internal, dict):
                mapped = internal.get("id")
                if mapped not in (None, ""):
                    result[str(mid)] = str(mapped)
    return result


_YUANBAO_RENAMES = {"yb-hunyuan": "hy4-flash", "yb-deepseek-v3": "ds"}
_LEGACY_DEEPSEEK_MODELS = {"deepseek-chat", "deepseek-reasoner", "deepseek-r1"}


def _merge_missing(current: dict, previous: dict) -> dict:
    """Keep explicit canonical values while retaining older extension fields."""
    result = _copy(current)
    for key, value in previous.items():
        if key not in result:
            result[key] = _copy(value)
        elif isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _merge_missing(result[key], value)
    return result


def _upgrade_yuanbao_names(cfg: dict) -> dict:
    """Rename only built-in Yuanbao records; keep overrides and user extensions."""
    models = cfg.get("models")
    if not isinstance(models, dict):
        return cfg
    renamed: dict[str, str] = {}
    for old, new in _YUANBAO_RENAMES.items():
        entry = models.get(old)
        if not isinstance(entry, dict) or entry.get("provider") != "yuanbao":
            continue
        if new in models:
            target = models[new]
            # A same-named custom model is not a destination for built-in data.
            if not isinstance(target, dict) or target.get("provider") != "yuanbao":
                continue
            models[new] = _merge_missing(target, entry)
        else:
            models[new] = entry
            if entry.get("display") == old:
                entry["display"] = new
        del models[old]
        renamed[old] = new
    if not renamed:
        return cfg
    models.setdefault("hy4", _copy(DEFAULT_CONFIG["models"]["hy4"]))
    aliases = cfg.setdefault("aliases", {})
    if isinstance(aliases, dict):
        for name, target in list(aliases.items()):
            if isinstance(target, str):
                aliases[name] = renamed.get(target, target)
        for old, new in renamed.items():
            aliases.setdefault(old, new)
    for field in ("quality", "internal_map", "meta"):
        mapping = cfg.get(field)
        if isinstance(mapping, dict):
            for old, new in renamed.items():
                if old in mapping:
                    value = mapping.pop(old)
                    if isinstance(mapping.get(new), dict) and isinstance(value, dict):
                        mapping[new] = _merge_missing(mapping[new], value)
                    else:
                        mapping.setdefault(new, value)
    defaults = cfg.get("fallbacks")
    if isinstance(defaults, dict):
        for provider, model in list(defaults.items()):
            if provider == "yuanbao" and isinstance(model, str):
                defaults[provider] = renamed.get(model, model)
    platform = (cfg.get("platforms") or {}).get("yuanbao")
    if isinstance(platform, dict):
        default = platform.get("default_model")
        if isinstance(default, str):
            platform["default_model"] = renamed.get(default, default)
    chains = cfg.get("fallback_chains")
    if isinstance(chains, dict):
        updated = {}
        for model, targets in chains.items():
            key = renamed.get(model, model)
            if key in updated and model in renamed:
                continue
            updated[key] = [renamed.get(item, item) for item in targets] if isinstance(targets, list) else targets
        cfg["fallback_chains"] = updated
    return cfg


def _is_retired_chatglm_id(model: str) -> bool:
    return str(model).strip().lower() == "glm-5.3"


def _chatglm_metadata(value):
    """Copy presentation/extensions, never evidence about a different model."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            name = "".join(char for char in str(key).lower() if char.isalnum())
            if (name.startswith("internal")
                    or any(marker in name for marker in (
                        "selector", "selectedmodel", "verified", "verification", "acceptance",
                        "validation", "evidence",
                    ))
                    or name in {"quality", "chatmodelid", "parentmodelid", "modelid", "upstreamid",
                                "modelliteral", "scenario", "modetype", "modes", "supportfunctions"}):
                continue
            result[key] = _chatglm_metadata(item)
        return result
    if isinstance(value, list):
        return [_chatglm_metadata(item) for item in value]
    return _copy(value)


def migrate_chatglm_catalog(raw: dict) -> dict:
    """Pure, idempotent retirement of an explicitly owned built-in v2 record.

    Unlike normalization/load, this never seeds any absent provider or model.
    An omitted/deleted old model, explicit empty catalog, or custom ownership on
    either ID is not permission to introduce GLM-5.4. Existing GLM-5.4 evidence
    stays authoritative; only safe metadata is carried from GLM-5.3. No request
    alias or degradation hop is invented between different model versions.
    """
    if not isinstance(raw, dict):
        raise TypeError("模型配置必须是 JSON 对象")
    cfg = _copy(raw)
    try:
        version = int(cfg.get("schema_version", cfg.get("version", 1)))
    except (TypeError, ValueError):
        version = 1
    models = cfg.get("models")
    if version > SCHEMA_VERSION or cfg.get("catalog_empty") is True or not isinstance(models, dict):
        return cfg
    old_ids = [mid for mid in models if _is_retired_chatglm_id(mid)]
    new_ids = [mid for mid in models if str(mid).lower() == "glm-5.4"]
    # Ambiguous case-duplicate records are user data too; do not pick an owner.
    if len(old_ids) != 1 or len(new_ids) > 1:
        return cfg
    old = old_ids[0]
    new = new_ids[0] if new_ids else "GLM-5.4"

    def builtin(entry) -> bool:
        return (isinstance(entry, dict) and entry.get("provider") == "chatglm"
                and entry.get("owned_by", "chatglm-web") in ("chatglm", "chatglm-web", ""))

    if not builtin(models[old]) or (new in models and not builtin(models[new])):
        return cfg
    # Capabilities/limits/status are model declarations, not portable metadata.
    safe = _chatglm_metadata({
        key: value for key, value in models[old].items()
        if key not in {"provider", "owned_by", "id", "model", "capabilities", "limits",
                       "limits_source", "limit_source", "limit_unverified", "deprecated"}
    })
    if _is_retired_chatglm_id(safe.get("display", "")):
        safe["display"] = new
    if new in models:
        models[new] = _merge_missing(models[new], safe)
        del models[old]
    else:
        entry = _copy(DEFAULT_CONFIG["models"]["GLM-5.4"])
        entry.update(safe)
        models = {new if mid == old else mid: entry if mid == old else value
                  for mid, value in models.items()}
        cfg["models"] = models

    meta = cfg.get("meta")
    if isinstance(meta, dict):
        for mid in list(meta):
            if _is_retired_chatglm_id(mid):
                previous = meta.pop(mid)
                if isinstance(previous, dict):
                    previous = _chatglm_metadata(previous)
                    if isinstance(meta.get(new), dict):
                        meta[new] = _merge_missing(meta[new], previous)
                    else:
                        meta.setdefault(new, previous)
    for field in ("internal_map", "quality"):
        mapping = cfg.get(field)
        if isinstance(mapping, dict):
            for mid in list(mapping):
                if _is_retired_chatglm_id(mid):
                    del mapping[mid]
    platforms = cfg.get("platforms")
    platform = platforms.get("chatglm") if isinstance(platforms, dict) else None
    if isinstance(platform, dict) and _is_retired_chatglm_id(platform.get("default_model", "")):
        platform["default_model"] = new
    defaults = cfg.get("fallbacks")
    if isinstance(defaults, dict) and _is_retired_chatglm_id(defaults.get("chatglm", "")):
        defaults["chatglm"] = new
    chains = cfg.get("fallback_chains")
    if isinstance(chains, dict):
        for mid in list(chains):
            if _is_retired_chatglm_id(mid):
                del chains[mid]
            elif isinstance(chains[mid], list):
                chains[mid] = [target for target in chains[mid] if not _is_retired_chatglm_id(target)]
    return cfg


def _registration_ids(provider: str, models: list[str] | None) -> list[str]:
    # This boundary covers probes, usage history, account imports and transports.
    # Exact retired built-in IDs are not rediscovered; custom owners and other
    # GLM-prefixed IDs remain valid. Existing explicit custom records are untouched.
    return [mid for model in (models or []) if (mid := str(model).strip())
            and not (provider == "chatglm" and _is_retired_chatglm_id(mid))]


def _resolve_alias(cfg: dict, model: str) -> str:
    aliases = cfg.get("aliases", {})
    models = cfg.get("models", {})
    current = str(model or "").strip()
    seen: set[str] = set()
    while current and current.lower() not in seen:
        seen.add(current.lower())
        # A deliberately registered ID always wins over a compatibility alias.
        if isinstance(models, dict):
            actual = next((str(mid) for mid in models if str(mid).lower() == current.lower()), None)
            if actual is not None:
                return actual
        target = _case_lookup(aliases, current) if isinstance(aliases, dict) else None
        if not isinstance(target, str) or not target.strip():
            return current
        current = target.strip()
    return str(model or "").strip()


def _normalize(raw: dict) -> dict:
    """Normalize structure while retaining all unknown v2 keys and values."""
    if not isinstance(raw, dict):
        return _copy(DEFAULT_CONFIG)
    try:
        version = int(raw.get("schema_version", raw.get("version", 1)))
    except (TypeError, ValueError):
        version = 1
    if version > SCHEMA_VERSION:
        # Future formats are returned untouched and are made read-only by load/save.
        return _copy(raw)

    legacy_provider_keys: set[str] = set()
    raw_models = raw.get("models")
    is_legacy = version < SCHEMA_VERSION or (
        isinstance(raw_models, dict)
        and any(isinstance(value, list) for value in raw_models.values())
    )
    source = migrate_v1_to_v2(raw) if is_legacy else _copy(raw)
    if is_legacy and isinstance(raw_models, dict):
        legacy_provider_keys = {
            str(provider) for provider, values in raw_models.items()
            if isinstance(values, list)
        }
    if is_legacy:
        migrated_models = source.get("models", {})
        effective_ids = {
            mid for mid, entry in DEFAULT_CONFIG["models"].items()
            if entry.get("provider") not in legacy_provider_keys
        } | set(migrated_models if isinstance(migrated_models, dict) else {})
        if "quality" not in raw:
            source["quality"] = {
                mid: _copy(item) for mid, item in DEFAULT_CONFIG["quality"].items()
                if mid in effective_ids
            }
        if "fallback_chains" not in raw:
            source["fallback_chains"] = {
                mid: list(chain) for mid, chain in DEFAULT_CONFIG["fallback_chains"].items()
                if mid in effective_ids and all(target in effective_ids for target in chain)
            }

    source = migrate_chatglm_catalog(_upgrade_yuanbao_names(source))
    cfg = _copy(DEFAULT_CONFIG)
    # Preserve arbitrary top-level keys before applying type-aware compatibility
    # merges to known fields.
    for key, value in source.items():
        if key not in ("models", "platforms", "prefixes", "internal_map", "meta",
                       "aliases", "fallbacks", "quality", "fallback_chains",
                       "fallback_policy", "schema_version"):
            cfg[key] = _copy(value)
    if not is_legacy and isinstance(raw_models, dict) and not raw_models:
        cfg["catalog_empty"] = True
    elif not is_legacy and "catalog_empty" not in source:
        cfg["catalog_empty"] = False
    cfg["schema_version"] = SCHEMA_VERSION

    raw_platforms = source.get("platforms")
    if not is_legacy and isinstance(raw_platforms, dict):
        # A v2 platform map is complete user data. In particular, an explicit
        # empty map/prefix list must not be re-seeded from DEFAULT_CONFIG.
        platforms = _copy(raw_platforms)
    else:
        platforms = _copy(cfg.get("platforms", {}))
        if isinstance(raw_platforms, dict):
            for provider, item in raw_platforms.items():
                if isinstance(item, dict) and isinstance(platforms.get(provider), dict):
                    merged = _copy(platforms[provider])
                    merged.update(_copy(item))
                    platforms[str(provider)] = merged
                else:
                    platforms[str(provider)] = _copy(item)
    cfg["platforms"] = platforms

    base_models = _copy(cfg.get("models", {}))
    if legacy_provider_keys:
        base_models = {
            mid: entry for mid, entry in base_models.items()
            if not isinstance(entry, dict) or entry.get("provider") not in legacy_provider_keys
        }
    raw_model_entries = source.get("models")
    if isinstance(raw_model_entries, dict):
        if is_legacy:
            base_models.update(_copy(raw_model_entries))
        else:
            # In v2 the object is the complete canonical catalog; omission is
            # meaningful (a model can be deliberately removed).
            base_models = _copy(raw_model_entries)
    for mid, entry in list(base_models.items()):
        if not isinstance(entry, dict):
            continue
        provider = str(entry.get("provider") or _provider_for_legacy_model(str(mid), _derive_prefixes(platforms)))
        defaults = _new_model_entry(provider, str(mid))
        merged = defaults
        merged.update(_copy(entry))
        if not isinstance(merged.get("internal"), dict):
            merged["internal"] = {"id": str(merged.get("internal") or "")}
        internal = merged["internal"]
        for field, default in _new_model_entry(provider, str(mid))["internal"].items():
            internal.setdefault(field, _copy(default))
        selector = _DEFAULT_INTERNAL.get(str(mid), {}).get("selected_model")
        if (selector is not None and entry.get("provider") == "chatglm"
                and entry.get("owned_by", "chatglm-web") in ("chatglm", "chatglm-web", "")
                and internal.get("selected_model") in (None, "")):
            # Only fill an existing, explicitly built-in record; custom selectors
            # and ownership remain authoritative, with no verification upgrade.
            internal["selected_model"] = selector
        known = _DEFAULT_INTERNAL.get(str(mid)) if provider == "yuanbao" else None
        if (known and internal.get("chat_model_id") == known["chat_model_id"]
                and internal.get("model_literal") == known["model_literal"]):
            # Upgrade a recognized pre-mode mapping, but respect custom IDs and
            # explicitly stored modes (including an empty object).
            for field in ("modes", "mode_type", "parent_model_id"):
                if field in known:
                    internal.setdefault(field, _copy(known[field]))
        base_models[mid] = merged
    cfg["models"] = base_models

    for key in ("aliases", "fallbacks"):
        value = source.get(key)
        if isinstance(value, dict):
            merged = _copy(cfg.get(key, {}))
            merged.update(_copy(value))
            cfg[key] = merged
    # These maps intentionally replace defaults when explicitly empty so quality
    # and fallback settings can be rolled back without being re-seeded.
    for key in ("quality", "fallback_chains", "fallback_policy"):
        if key in source and isinstance(source[key], dict):
            cfg[key] = _copy(source[key])

    meta = _copy(cfg.get("meta", {}))
    raw_meta = source.get("meta")
    if isinstance(raw_meta, dict):
        for mid, item in raw_meta.items():
            if isinstance(item, dict) and isinstance(meta.get(mid), dict):
                merged = _copy(meta[mid])
                merged.update(_copy(item))
                meta[str(mid)] = merged
            else:
                meta[str(mid)] = _copy(item)
    cfg["meta"] = meta

    # v2 platforms are canonical for prefixes, except an explicitly stored v2
    # mirror. An empty mirror is valid user data and must not be re-seeded.
    raw_prefixes = source.get("prefixes")
    if not is_legacy and isinstance(raw_prefixes, list):
        cfg["prefixes"] = _copy(raw_prefixes)
    else:
        cfg["prefixes"] = _derive_prefixes(cfg["platforms"])
    raw_internal = source.get("internal_map")
    cfg["internal_map"] = _derive_internal_map(
        cfg["models"], raw_internal if isinstance(raw_internal, dict) else {}
    )
    cfg.setdefault("_auto_prefixes", {})
    if not isinstance(cfg["_auto_prefixes"], dict):
        cfg["_auto_prefixes"] = {}
    return cfg


def load(force: bool = False) -> dict:
    """Load with content-signature caching; malformed data falls back safely."""
    global _cached, _cached_sig, _cached_path, _cached_read_only
    path = config_path()
    with _lock:
        try:
            raw_text = path.read_text(encoding="utf-8") if path.exists() else ""
        except OSError as exc:
            log.warning("模型配置 %s 无法读取: %s", path, exc)
            raw_text = ""
        sig = (len(raw_text), hash(raw_text))
        if (not force and _cached is not None and _cached_path == path
                and sig == _cached_sig):
            return _cached
        raw: dict = {}
        if raw_text:
            try:
                parsed = json.loads(raw_text)
                raw = parsed if isinstance(parsed, dict) else {}
            except Exception as exc:  # noqa: BLE001
                log.warning("模型配置 %s 读取失败，使用默认清单: %s", path, exc)
        try:
            _cached = _normalize(raw)
        except Exception as exc:  # noqa: BLE001
            log.warning("模型配置 %s 归一化失败，使用默认清单: %s", path, exc)
            _cached = _copy(DEFAULT_CONFIG)
        try:
            _cached_read_only = int(_cached.get("schema_version", 0)) > SCHEMA_VERSION
        except (TypeError, ValueError):
            _cached_read_only = False
        _cached_sig = sig
        _cached_path = path
        return _cached


def _candidate_v2(cfg: dict) -> dict:
    if not isinstance(cfg, dict):
        raise TypeError("模型配置必须是 JSON 对象")
    try:
        version = int(cfg.get("schema_version", cfg.get("version", 1)))
    except (TypeError, ValueError):
        version = 1
    if version > SCHEMA_VERSION:
        raise UnsupportedSchemaVersionError(
            f"不支持写入更高 schema_version={version} 的模型目录"
        )
    return _normalize(cfg)


def save(cfg: dict) -> dict:
    """Validate then atomically persist. Existing data is untouched on rejection."""
    global _cached, _cached_sig, _cached_path, _cached_read_only
    path = config_path()
    with _lock:
        if path.exists():
            try:
                current = json.loads(path.read_text(encoding="utf-8"))
                current_version = int(current.get("schema_version", current.get("version", 1))) if isinstance(current, dict) else 1
            except (OSError, ValueError, TypeError):
                current_version = 1
            if current_version > SCHEMA_VERSION:
                raise UnsupportedSchemaVersionError(
                    f"拒绝覆盖 schema_version={current_version} 的更高版本目录"
                )
        # Validate the actual request before normalization can substitute a
        # malformed known field with a default (especially quality.state).
        normalized = _candidate_v2(cfg)
        errors = validate_registry(cfg)
        for error in validate_registry(normalized):
            if error not in errors:
                errors.append(error)
        if errors:
            raise RegistryValidationError(errors)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        text = json.dumps(normalized, ensure_ascii=False, indent=2)
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
        _cached = normalized
        _cached_path = path
        _cached_sig = (len(text), hash(text))
        _cached_read_only = False
    return normalized


def reload() -> dict:
    return load(force=True)


def _model_quality_from(cfg: dict, mid: str) -> dict:
    models = cfg.get("models", {}) if isinstance(cfg, dict) else {}
    model = _case_lookup(models, mid) if isinstance(models, dict) else None
    if isinstance(model, dict) and isinstance(model.get("quality"), dict):
        value = model["quality"]
    else:
        qualities = cfg.get("quality", {}) if isinstance(cfg, dict) else {}
        value = _case_lookup(qualities, mid) if isinstance(qualities, dict) else None
    if not isinstance(value, dict):
        return {}
    result = _copy(value)
    review_by = result.get("review_by")
    if isinstance(review_by, str):
        try:
            result["stale"] = date.fromisoformat(review_by) < date.today()
        except ValueError:
            pass
    return result


def _model_provider(entry: object) -> str:
    return str(entry.get("provider", "")) if isinstance(entry, dict) else ""


def _validate_quality(cfg: dict) -> list[dict]:
    errors: list[dict] = []
    qualities = cfg.get("quality", {})
    items: list[tuple[str, object]] = []
    if not isinstance(qualities, dict):
        errors.append({"code": "QUALITY_INVALID", "path": "quality", "message": "必须是对象"})
    else:
        items.extend((f"quality.{mid}", item) for mid, item in qualities.items())
    records = cfg.get("models", {})
    if isinstance(records, dict):
        for mid, record in records.items():
            if isinstance(record, dict) and "quality" in record:
                items.append((f"models.{mid}.quality", record["quality"]))
    for path, item in items:
        if not isinstance(item, dict) or item.get("state") not in {"verified", "degraded"}:
            errors.append({"code": "QUALITY_INVALID", "path": path, "message": "state 必须是 verified/degraded"})
            continue
        for key, maximum in (("reason", 120), ("evidence", 400)):
            value = item.get(key, "")
            if not isinstance(value, str) or len(value) > maximum:
                errors.append({"code": "QUALITY_INVALID", "path": f"{path}.{key}", "message": f"必须是至多 {maximum} 字符的字符串"})
    return errors


def validate_registry(cfg: dict) -> list[dict]:
    """Validate raw input, including quality that normalization must not hide."""
    if not isinstance(cfg, dict):
        return [{"code": "FALLBACK_UNKNOWN", "model": "", "target": "", "message": "registry must be an object"}]
    errors = _validate_quality(cfg)
    raw_models = cfg.get("models", {})
    if "schema_version" not in cfg or (
        isinstance(raw_models, dict) and any(isinstance(item, list) for item in raw_models.values())
    ):
        cfg = _normalize(cfg)
    models = cfg.get("models", {})
    models = models if isinstance(models, dict) else {}
    chains = cfg.get("fallback_chains", {})
    chains = chains if isinstance(chains, dict) else {}
    policies = cfg.get("fallback_policy", {})
    policies = policies if isinstance(policies, dict) else {}
    platforms = cfg.get("platforms", {})
    platforms = platforms if isinstance(platforms, dict) else {}
    defaults = cfg.get("fallbacks", {})
    defaults = defaults if isinstance(defaults, dict) else {}
    edges: dict[str, list[str]] = {}
    canonical_ids = {str(mid).lower(): str(mid) for mid in models}

    def add(code: str, **details) -> None:
        errors.append({"code": code, **details})

    for provider, policy in policies.items():
        max_hops = policy.get("max_hops", 0) if isinstance(policy, dict) else None
        enabled = policy.get("enabled", False) if isinstance(policy, dict) else None
        if (not isinstance(max_hops, int) or isinstance(max_hops, bool)
                or not 0 <= max_hops <= 3 or not isinstance(enabled, bool)):
            add("FALLBACK_TOO_LONG", provider=str(provider), max_hops=max_hops)

    for source, raw_targets in chains.items():
        src = canonical_ids.get(str(source).lower(), str(source))
        source_model = _case_lookup(models, src)
        source_provider = _model_provider(source_model)
        if not isinstance(source_model, dict):
            add("FALLBACK_UNKNOWN", model=src, target=src, role="source")
        targets = raw_targets if isinstance(raw_targets, list) else []
        if not isinstance(raw_targets, list):
            add("FALLBACK_UNKNOWN", model=src, target="", message="降级链必须是数组")
        edges[src] = [canonical_ids.get(str(target).lower(), str(target)) for target in targets]
        policy = policies.get(source_provider, {}) if source_provider else {}
        enabled = isinstance(policy, dict) and policy.get("enabled") is True
        max_hops = policy.get("max_hops", 0) if isinstance(policy, dict) else 0
        if not isinstance(max_hops, int) or isinstance(max_hops, bool) or not 0 <= max_hops <= 3:
            max_hops = 0
        allowed_hops = max_hops if enabled else 3
        if len(targets) > allowed_hops or len(targets) > 3:
            add("FALLBACK_TOO_LONG", model=src, hops=len(targets), max_hops=allowed_hops)
        for target in targets:
            target_id = str(target)
            target_model = _case_lookup(models, target_id)
            if target_model is None:
                add("FALLBACK_UNKNOWN", model=src, target=target_id)
                continue
            target_provider = _model_provider(target_model)
            if source_provider and target_provider and target_provider != source_provider:
                add("FALLBACK_CROSS_PROVIDER", model=src, target=target_id,
                    provider=source_provider, target_provider=target_provider)
            if _model_quality_from(cfg, target_id).get("state") == "degraded":
                add("FALLBACK_TO_DEGRADED", model=src, target=target_id)

    # Detect directed cycles across all configured chains.
    visiting: set[str] = set()
    visited: set[str] = set()
    cycles: set[tuple[str, ...]] = set()

    def walk(node: str, trail: list[str]) -> None:
        if node in visiting:
            start = trail.index(node) if node in trail else 0
            cycle = tuple(sorted(set(trail[start:])))
            if cycle and cycle not in cycles:
                cycles.add(cycle)
                add("FALLBACK_CYCLE", models=list(cycle))
            return
        if node in visited:
            return
        visiting.add(node)
        trail.append(node)
        for target in edges.get(node, []):
            if _case_lookup(models, target) is not None:
                walk(target, trail)
        trail.pop()
        visiting.remove(node)
        visited.add(node)

    for node in edges:
        walk(node, [])

    providers = dict.fromkeys([*platforms, *defaults])
    for provider in providers:
        platform = platforms.get(provider, {})
        explicit = platform.get("default_model") if isinstance(platform, dict) else None
        candidates = list(dict.fromkeys(
            str(value) for value in (explicit, defaults.get(provider)) if value
        ))
        if not candidates:
            candidates = [
                str(mid) for mid, entry in models.items()
                if _model_provider(entry) == str(provider)
            ][:1]
        for default in candidates:
            if _case_lookup(models, default) is not None:
                if _model_quality_from(cfg, default).get("state") == "degraded":
                    add("DEFAULT_DEGRADED", provider=str(provider), model=default)
    return errors


def _common_model_prefix(ids: list[str]) -> str:
    """Infer a conservative shared ``-``/``_``-terminated prefix."""
    if not ids:
        return ""
    head = ids[0]
    for mid in ids[1:]:
        while head and not mid.startswith(head):
            head = head[:-1]
    return head if head.endswith(("-", "_")) else ""


def register_provider(
    name: str, models: list[str] | None = None, *, prefix: str | None = None
) -> dict:
    """Register provider models and prefixes without deleting user-owned prefixes.

    A prefix inferred by a previous call is tracked separately. A later inferred
    value replaces only that exact prior automatic entry; explicitly supplied
    prefixes are treated as user-owned and are append-only.
    """
    provider = str(name or "").strip()
    current = load(force=True)
    if not provider:
        return current
    try:
        cfg = _copy(current)
        ids = _registration_ids(provider, models)
        if provider == "chatglm" and models and not ids:
            return current
        explicit = str(prefix or "").strip()
        platforms = cfg.setdefault("platforms", {})
        platform = platforms.setdefault(provider, {"kind": "custom", "prefixes": [], "cookie_hosts": []})
        if not isinstance(platform, dict):
            raise ValueError(f"platforms[{provider}] 必须是对象")
        current_prefixes = list(platform.get("prefixes") or [])
        ownership = cfg.setdefault("_auto_prefixes", {})
        previous_auto = str(ownership.get(provider) or "")
        head = explicit
        if not head and ids:
            head = _common_model_prefix(ids) or provider
        elif not head and previous_auto:
            # register_transport may re-register without model evidence.
            head = previous_auto
        elif not head and not current_prefixes:
            head = provider

        if head:
            # 同一 provider 换前缀（先按名字登记、后发现真实前缀）时替换旧自动项。
            # This intentional behavior does NOT apply to user-owned prefixes.
            if previous_auto and previous_auto != head:
                current_prefixes = [p for p in current_prefixes if str(p) != previous_auto]
            created = head not in current_prefixes
            if created:
                current_prefixes.append(head)
            if not explicit and (created or previous_auto == head):
                ownership[provider] = head
            else:
                # An explicit prefix is user-owned, including promotion of the
                # previous automatic prefix to an explicit choice.
                ownership.pop(provider, None)
        platform["prefixes"] = current_prefixes
        cfg["prefixes"] = _derive_prefixes(platforms)

        records = cfg.setdefault("models", {})
        fallback = str((cfg.get("fallbacks") or {}).get(provider) or "")
        for mid in ids:
            record = records.get(mid)
            if isinstance(record, dict):
                record.setdefault("provider", provider)
            else:
                records[mid] = _new_model_entry(provider, mid)
            if not fallback:
                fallback = mid
        if fallback:
            cfg.setdefault("fallbacks", {})[provider] = fallback
            platform["default_model"] = platform.get("default_model") or fallback
        elif provider not in cfg.get("fallbacks", {}) and ids:
            cfg.setdefault("fallbacks", {})[provider] = ids[0]
            platform["default_model"] = ids[0]
        return save(cfg)
    except Exception as exc:  # noqa: BLE001
        log.warning("登记平台 %s 失败: %s", provider, exc)
        return current


def model_entry(model: str | None) -> dict:
    cfg = load()
    mid = _resolve_alias(cfg, (model or "").strip())
    models = cfg.get("models", {})
    entry = _case_lookup(models, mid) if isinstance(models, dict) else None
    if isinstance(entry, dict):
        return _copy(entry)
    # Old request IDs remain accepted without advertising duplicate models or
    # changing their original non-thinking/reasoner semantics.
    if mid.lower() in _LEGACY_DEEPSEEK_MODELS and isinstance(models, dict) and any(
        isinstance(item, dict) and item.get("provider") == "deepseek"
        for item in models.values()
    ):
        entry = _new_model_entry("deepseek", mid.lower(), legacy=True)
        entry["deprecated"] = True
        return entry
    return {}


def provider_models(provider: str) -> list[str]:
    cfg = load()
    models = cfg.get("models", {})
    if not isinstance(models, dict):
        return []
    return [
        str(mid) for mid, entry in models.items()
        if isinstance(entry, dict) and _model_provider(entry) == str(provider)
    ]


def all_models() -> dict[str, list[str]]:
    cfg = load()
    result: dict[str, list[str]] = {}
    models = cfg.get("models", {})
    if isinstance(models, dict):
        for mid, entry in models.items():
            if isinstance(entry, dict):
                provider = _model_provider(entry)
                if provider:
                    result.setdefault(provider, []).append(str(mid))
    return result


def provider_for(model: str | None) -> str:
    """Resolve explicit model ownership, then the longest configured prefix."""
    mid = (model or "").strip()
    if not mid:
        return "deepseek"
    cfg = load()
    mid = _resolve_alias(cfg, mid)
    models = cfg.get("models", {})
    entry = _case_lookup(models, mid) if isinstance(models, dict) else None
    if isinstance(entry, dict) and entry.get("provider"):
        return str(entry["provider"])
    pairs = cfg.get("prefixes", [])
    pairs = pairs if isinstance(pairs, list) else []
    low = mid.lower()
    for prefix, provider in sorted(pairs, key=lambda pair: -len(str(pair[0]))):
        normalized_prefix = str(prefix).lower()
        if low == normalized_prefix or (normalized_prefix != "ds" and low.startswith(normalized_prefix)):
            return str(provider)
    return "deepseek"


def internal_spec(model: str | None) -> InternalSpec:
    cfg = load()
    mid = _resolve_alias(cfg, (model or "").strip())
    entry = model_entry(mid)
    raw = entry.get("internal")
    if not isinstance(raw, dict):
        raw = {}
    mapped = _case_lookup(cfg.get("internal_map", {}), mid) if isinstance(cfg.get("internal_map"), dict) else None
    internal_id = raw.get("id")
    if internal_id in (None, "") and mapped not in (None, ""):
        if isinstance(mapped, dict):
            internal_id = mapped.get("id", "")
            raw = {**mapped, **raw}
        else:
            internal_id = mapped
    functions = raw.get("support_functions", ())
    if not isinstance(functions, (list, tuple)):
        functions = ()
    return InternalSpec(
        id=str(internal_id or ""),
        scenario=str(raw.get("scenario") or ""),
        chat_model_id=str(raw.get("chat_model_id") or ""),
        model_literal=str(raw.get("model_literal") or ""),
        support_functions=tuple(str(item) for item in functions),
        parent_model_id=str(raw.get("parent_model_id") or ""),
        mode_type=raw.get("mode_type") if type(raw.get("mode_type")) is int else None,
        modes=_copy(raw["modes"]) if isinstance(raw.get("modes"), dict) else {},
    )


def internal_id(model: str) -> str:
    """Compatibility access to the upstream id (unmapped models pass through)."""
    return internal_spec(model).id or (model or "").strip()


def model_meta(model: str | None) -> dict:
    mid = resolve_model(model)
    if not mid:
        return {}
    meta = load().get("meta", {})
    hit = _case_lookup(meta, mid) if isinstance(meta, dict) else None
    return _copy(hit) if isinstance(hit, dict) else {}


def quality(model: str | None) -> dict:
    mid = resolve_model(model)
    return _model_quality_from(load(), mid) if mid else {}


def fallback_chain(model: str | None) -> list[str]:
    mid = resolve_model(model)
    if not mid:
        return []
    chains = load().get("fallback_chains", {})
    hit = _case_lookup(chains, mid) if isinstance(chains, dict) else None
    return [str(item) for item in hit] if isinstance(hit, list) else []


def fallback_policy(provider: str) -> dict:
    policies = load().get("fallback_policy", {})
    hit = policies.get(str(provider)) if isinstance(policies, dict) else None
    if not isinstance(hit, dict):
        return {"enabled": False, "max_hops": 0}
    return _copy(hit)


def canonical_name(model: str) -> str:
    return _resolve_alias(load(), (model or "").strip())


def resolve_model(model: str | None, default: str = "") -> str:
    raw = (model or "").strip()
    if not raw:
        return canonical_name(default) if default else ""
    return canonical_name(raw)


def is_unknown_model(model: str | None) -> bool:
    """True exactly when the resolved external model is absent from the catalog."""
    resolved = resolve_model(model)
    if not resolved:
        return False
    return not bool(model_entry(resolved))


def default_model(provider: str) -> str:
    cfg = load()
    prov = str(provider or "")
    models = cfg.get("models", {})
    if not isinstance(models, dict):
        return ""
    platform = cfg.get("platforms", {}).get(prov, {}) if isinstance(cfg.get("platforms"), dict) else {}
    explicit = platform.get("default_model") if isinstance(platform, dict) else ""
    candidates = [str(explicit or ""), str((cfg.get("fallbacks") or {}).get(prov, "") or "")]
    candidates.extend(provider_models(prov))
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        entry = _case_lookup(models, candidate)
        if isinstance(entry, dict) and _model_provider(entry) == prov:
            if _model_quality_from(cfg, candidate).get("state") != "degraded":
                return next((str(mid) for mid in models if str(mid).lower() == candidate.lower()), candidate)
    return ""


def _catalog_view(cfg: dict) -> dict:
    return {
        "schema_version": cfg.get("schema_version"),
        "catalog_empty": bool(cfg.get("catalog_empty")),
        "platforms": _copy(cfg.get("platforms", {})),
        "models": _copy(cfg.get("models", {})),
        "prefixes": _copy(cfg.get("prefixes", [])),
        "internal_map": _derive_internal_map(cfg.get("models", {}), cfg.get("internal_map", {})),
        "quality": _copy(cfg.get("quality", {})),
        "fallback_chains": _copy(cfg.get("fallback_chains", {})),
        "fallback_policy": _copy(cfg.get("fallback_policy", {})),
    }


def canonical_catalog() -> dict:
    """Export catalog fields consumed by cross-runtime consistency checks."""
    return _catalog_view(load())


def default_catalog() -> dict:
    """代码内默认目录（不读用户 data/models.json）：静态四端契约对齐用。

    干净检出/CI 没有用户数据目录时等于 canonical_catalog()；用户自定义目录
    只影响运行时，插件静态兜底表不应随单个用户的 models.json 漂移。
    """
    return _catalog_view(_normalize({}))


# ── 上游自动发现框架 ─────────────────────────────────────
_DISCOVERERS: dict[str, Callable[[], list[str]]] = {}


def register_discoverer(provider: str, fn: Callable[[], list[str]]) -> None:
    _DISCOVERERS[str(provider)] = fn


def discover_all() -> dict:
    """Discover through the canonical writer; never claim a rejected save passed."""
    load(force=True)
    added: dict[str, list[str]] = {}
    errors: dict[str, str] = {}
    for provider, fn in list(_DISCOVERERS.items()):
        existing = set(provider_models(provider))
        try:
            # Some legacy discoverers already register their results. Take the
            # snapshot before invoking them, and reload rather than re-saving a
            # stale config snapshot afterwards.
            found = list(dict.fromkeys(_registration_ids(provider, fn() or [])))
            fresh = [mid for mid in found if mid not in existing]
            if fresh:
                register_provider(provider, found)
                persisted = set(provider_models(provider))
                if any(mid not in persisted for mid in fresh):
                    raise ValueError("发现的模型未通过注册表写入校验")
                added[provider] = fresh
        except Exception as exc:  # noqa: BLE001
            errors[provider] = str(exc)
            log.warning("上游模型发现失败 %s: %s", provider, exc)
    return {"ok": not errors, "added": added, "errors": errors}


# ── 结构化模型发现与安全合并（4 级优先级） ────────────────────────────────
_DISCOVERY_SOURCE_RANK = {"builtin": 0, "remote_rule": 1, "discovered": 2}


def _merge_internal_fields(existing: dict, incoming: dict, *, overwrite: bool) -> bool:
    """Merge internal selector dicts; never clobber user-authored values."""
    changed = False
    for key, val in incoming.items():
        if val is None or val == "" or (key == "modes" and not isinstance(val, dict)):
            continue
        cur = existing.get(key)
        if overwrite:
            if cur != val:
                existing[key] = _copy(val)
                changed = True
        else:
            if cur is None or cur == "" or (key == "modes" and not cur):
                existing[key] = _copy(val)
                changed = True
            elif key == "modes" and isinstance(cur, dict) and isinstance(val, dict):
                for mode_name, mode_spec in val.items():
                    if mode_name not in cur and isinstance(mode_spec, dict):
                        cur[mode_name] = _copy(mode_spec)
                        changed = True
    return changed


def upsert_discovered_models(provider: str, entries: list[dict | object]) -> dict:
    """Safely upsert structured discovered/remote-rule models into v2 catalog.

    Precedence: user-authored (no ``discovery`` key) > ``discovered`` >
    ``remote_rule`` > ``builtin``. Never hijacks another provider's ID, never
    resurrects ``catalog_empty: true`` or retired ``GLM-5.3``, and never
    auto-promotes discovered models to ``default_model`` or ``fallback_chains``.
    """
    import time as _time

    prov = str(provider or "").strip().lower()
    if not prov or not entries:
        return {"added": [], "updated": [], "skipped": []}

    raw_items: list[dict] = []
    for item in entries:
        if hasattr(item, "to_upsert_dict"):
            data = item.to_upsert_dict()
        elif isinstance(item, dict):
            data = dict(item)
        else:
            continue
        mid = str(data.get("id") or "").strip()
        if not mid:
            continue
        raw_items.append(data)
    if not raw_items:
        return {"added": [], "updated": [], "skipped": []}

    with _lock:
        current = load(force=True)
        if current.get("catalog_empty"):
            return {
                "added": [],
                "updated": [],
                "skipped": [str(item["id"]) for item in raw_items],
            }
        allowed_ids = set(_registration_ids(prov, [str(item["id"]) for item in raw_items]))
        cfg = _copy(current)
        records = cfg.setdefault("models", {})
        meta = cfg.setdefault("meta", {})
        platforms = cfg.setdefault("platforms", {})
        platform = platforms.setdefault(prov, {
            "kind": "web" if prov in _DEFAULT_PREFIXES else "custom",
            "prefixes": list(_DEFAULT_PREFIXES.get(prov, [prov])),
            "cookie_hosts": [],
        })

        added: list[str] = []
        updated: list[str] = []
        skipped: list[str] = []
        dirty = False
        now_ts = int(_time.time())

        for item in raw_items:
            mid = str(item["id"]).strip()
            if mid not in allowed_ids:
                skipped.append(mid)
                continue
            source = str(item.get("source") or "discovered").strip().lower()
            if source not in _DISCOVERY_SOURCE_RANK:
                source = "discovered"
            display = str(item.get("display") or "").strip()[:128]
            internal_in = item.get("internal") if isinstance(item.get("internal"), dict) else {}
            caps_in = item.get("capabilities") if isinstance(item.get("capabilities"), dict) else {}
            limits_in = item.get("limits") if isinstance(item.get("limits"), dict) else {}
            variants_in = item.get("variants") if isinstance(item.get("variants"), (list, tuple)) else ()
            usable = bool(item.get("usable", True))

            existing_key = next(
                (k for k in records if str(k).lower() == mid.lower()),
                None,
            )
            if existing_key is not None:
                rec = records[existing_key]
                if not isinstance(rec, dict):
                    skipped.append(mid)
                    continue
                owner = str(rec.get("provider") or "").strip().lower()
                if owner and owner != prov:
                    skipped.append(mid)
                    continue
                rec_disc = rec.get("discovery") if isinstance(rec.get("discovery"), dict) else None
                rec_internal = rec.setdefault("internal", {})
                if not isinstance(rec_internal, dict):
                    rec_internal = {}
                    rec["internal"] = rec_internal

                if rec_disc is None:
                    # User-authored or built-in record: never overwrite explicit values.
                    entry_changed = _merge_internal_fields(rec_internal, internal_in, overwrite=False)
                    cur_display = str(rec.get("display") or "").strip()
                    if display and display != existing_key and (not cur_display or cur_display == existing_key):
                        if source == "discovered":
                            rec["display"] = display
                            entry_changed = True
                    if entry_changed:
                        updated.append(str(existing_key))
                        dirty = True
                    else:
                        skipped.append(str(existing_key))
                    continue

                old_source = str(rec_disc.get("source") or "builtin").strip().lower()
                if _DISCOVERY_SOURCE_RANK.get(source, 0) < _DISCOVERY_SOURCE_RANK.get(old_source, 0):
                    skipped.append(str(existing_key))
                    continue

                entry_changed = False
                if _merge_internal_fields(rec_internal, internal_in, overwrite=True):
                    # Upstream wire mapping changed: require a fresh smoke pass.
                    rec_disc["status"] = "discovered"
                    rec_disc.pop("verified_at", None)
                    entry_changed = True
                if display and rec.get("display") != display:
                    rec["display"] = display
                    entry_changed = True
                if caps_in and rec.get("capabilities") != caps_in:
                    rec["capabilities"] = _copy(caps_in)
                    entry_changed = True
                if limits_in:
                    rec_limits = rec.setdefault("limits", {})
                    if isinstance(rec_limits, dict):
                        for lk, lv in limits_in.items():
                            if type(lv) is int and lv > 0 and rec_limits.get(lk) != lv:
                                rec_limits[lk] = lv
                                entry_changed = True
                if variants_in:
                    new_variants = [str(v) for v in variants_in if str(v).strip()]
                    meta_entry = meta.setdefault(str(existing_key), {})
                    if isinstance(meta_entry, dict) and meta_entry.get("variants") != new_variants:
                        meta_entry["variants"] = new_variants
                        entry_changed = True
                if rec_disc.get("source") != source:
                    rec_disc["source"] = source
                    entry_changed = True
                if rec_disc.get("usable") != usable:
                    rec_disc["usable"] = usable
                    entry_changed = True
                if entry_changed:
                    rec_disc["discovered_at"] = now_ts
                    updated.append(str(existing_key))
                    dirty = True
                else:
                    skipped.append(str(existing_key))
                continue

            # A v2 catalog is complete. A remote feed can introduce new IDs,
            # but must respect the user's omission of a known built-in ID.
            if source == "remote_rule" and _case_lookup(DEFAULT_CONFIG["models"], mid) is not None:
                skipped.append(mid)
                continue

            # Brand-new discovered model: add safely without promoting to default/fallback.
            entry = _new_model_entry(prov, mid)
            if display:
                entry["display"] = display
            if caps_in:
                entry["capabilities"] = _copy(caps_in)
            if limits_in:
                for lk, lv in limits_in.items():
                    if type(lv) is int and lv > 0:
                        entry["limits"][lk] = lv
            _merge_internal_fields(entry["internal"], internal_in, overwrite=True)
            entry["discovery"] = {
                "source": source,
                "status": "discovered",
                "discovered_at": now_ts,
                "usable": usable,
            }
            records[mid] = entry
            if variants_in:
                new_variants = [str(v) for v in variants_in if str(v).strip()]
                if new_variants:
                    meta_entry = meta.setdefault(mid, {})
                    if isinstance(meta_entry, dict):
                        meta_entry["variants"] = new_variants
            if isinstance(platform, dict) and not platform.get("default_model"):
                platform["default_model"] = mid
            added.append(mid)
            dirty = True

        if dirty:
            save(cfg)
        return {"added": added, "updated": updated, "skipped": skipped}


def mark_model_smoke_passed(model_id: str) -> bool:
    """Promote ``discovery.status`` from ``discovered`` to ``smoke_passed``."""
    import time as _time

    target = str(model_id or "").strip()
    if not target:
        return False
    with _lock:
        current = load()
        if _cached_read_only:
            return False
        models = current.get("models", {})
        if not isinstance(models, dict):
            return False
        key = next((k for k in models if str(k).lower() == target.lower()), None)
        if key is None:
            return False
        entry = models[key]
        if not isinstance(entry, dict):
            return False
        disc = entry.get("discovery")
        if not isinstance(disc, dict) or disc.get("status") != "discovered":
            return False
        cfg = _copy(current)
        cfg["models"][key]["discovery"]["status"] = "smoke_passed"
        cfg["models"][key]["discovery"]["verified_at"] = int(_time.time())
        try:
            save(cfg)
        except Exception as exc:  # noqa: BLE001
            log.debug("更新模型冒烟状态失败 %s: %s", key, exc)
            return False
        return True
