"""模型清单外置配置（Magpie 式动态模型层）。

把「对外模型清单 / 内部模型 ID 映射 / 别名」从 Python 代码里抽到
``data/models.json``，改模型不用改代码、不用重新打包、不用重启。

设计要点：
- 文件不存在或损坏 → 回退到代码内默认清单（PROVIDER_MODELS），永不因配置炸掉。
- 基于文件 mtime 热加载：改完文件下次请求自动生效。
- ``resolve_model``：未知模型按前缀/别名猜测并透传，让上游刚出的新模型先能用。
- ``discover_all``：每家一个发现器，抓上游真实模型清单与配置合并（优雅降级）。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Callable

from .paths import user_data_dir

log = logging.getLogger("webai2api.models_config")

CONFIG_FILENAME = "models.json"

# 代码内默认清单 —— 配置文件缺失/损坏时的最终兜底，与原 PROVIDER_MODELS 一致。
DEFAULT_CONFIG: dict = {
    "version": 1,
    "models": {
        "deepseek": ["deepseek-chat", "deepseek-reasoner"],
        "chatglm": ["GLM-5.3", "GLM-5.3-Flash"],
        "kimi": ["kimi-k3", "kimi-k2.8", "kimi-k2.6"],
        "qwen": ["qwen3.7-plus", "qwen3.8-max", "qwen3.8-omni-flash"],
        "cantrust": [
            "ct-deepseek-v4.1-flash", "ct-glm-5.3-flash", "ct-claude-haiku-5.5",
            "ct-gpt-6-luna", "ct-mimo-v2.6-flash", "ct-hy3",
        ],
    },
    # 对外模型名 → 上游内部模型 ID（kimi 需要；qwen/chatglm/deepseek 原样透传，cantrust 由适配器映射）。
    "internal_map": {},
    # 别名 → 对外模型名（如 "latest" → "kimi-k3"）。
    "aliases": {},
    # 未知模型兜底：按前缀猜测时使用的「该平台最新已知模型」。
    "fallbacks": {
        "deepseek": "deepseek-chat",
        "chatglm": "GLM-5.3",
        "kimi": "kimi-k3",
        "qwen": "qwen3.7-plus",
        "cantrust": "ct-deepseek-v4.1-flash",
    },
    # 模型能力/档位元数据：模型名 → {variants, tag, free, rate}。
    # 只给真正支持 reasoning_effort 的模型声明 variants；新增模型只改这里。
    "meta": {
        "GLM-5.3": {"variants": ["low", "medium", "high"]},
        "GLM-5.3-Flash": {"variants": ["low", "medium", "high"]},
        "qwen3.7-plus": {"variants": ["low", "medium", "high"]},
        "qwen3.8-max": {"variants": ["low", "medium", "high"]},
        "qwen3.8-omni-flash": {"variants": ["low", "medium", "high"]},
    },
    # 前缀 → provider（与 providers.MODEL_PREFIXES 保持一致）。
    "prefixes": [
        ["ct-", "cantrust"],
        ["glm", "chatglm"],
        ["kimi", "kimi"],
        ["moonshot", "kimi"],
        ["qwen", "qwen"],
        ["deepseek", "deepseek"],
    ],
}

# 前缀 → provider（与 providers.MODEL_PREFIXES 保持一致，外置后可独立扩充）。
DEFAULT_PREFIXES: tuple[tuple[str, str], ...] = (
    ("ct-", "cantrust"),
    ("glm", "chatglm"),
    ("kimi", "kimi"),
    ("moonshot", "kimi"),
    ("qwen", "qwen"),
    ("deepseek", "deepseek"),
)

_lock = threading.RLock()
_cached: dict | None = None
_cached_sig: tuple = ()
_cached_path: Path | None = None


def config_path() -> Path:
    return user_data_dir() / CONFIG_FILENAME


def _normalize(raw: dict) -> dict:
    """把用户配置与默认值合并，保证结构完整、类型正确。"""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    if not isinstance(raw, dict):
        return cfg
    models = raw.get("models")
    if isinstance(models, dict):
        for prov, ids in models.items():
            if isinstance(ids, list):
                cfg["models"][prov] = [
                    x.strip() for x in ids if isinstance(x, str) and x.strip()
                ]
    for key in ("internal_map", "aliases", "fallbacks"):
        val = raw.get(key)
        if isinstance(val, dict):
            cfg[key].update({str(k): str(v) for k, v in val.items()})
    meta = raw.get("meta")
    if isinstance(meta, dict):
        for mid, item in meta.items():
            if not isinstance(item, dict):
                continue
            clean: dict = {}
            variants = item.get("variants")
            if isinstance(variants, list):
                clean["variants"] = [
                    str(v).strip() for v in variants
                    if isinstance(v, str) and v.strip()
                ]
            tag = item.get("tag")
            if isinstance(tag, str) and tag.strip():
                clean["tag"] = tag.strip()
            if isinstance(item.get("free"), bool):
                clean["free"] = item["free"]
            rate = item.get("rate")
            if isinstance(rate, (int, float)) and not isinstance(rate, bool):
                clean["rate"] = rate
            if clean:
                cfg["meta"][str(mid)] = clean
    for key in ("prefixes",):
        val = raw.get(key)
        if isinstance(val, list):
            pairs = []
            for item in val:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    pairs.append((str(item[0]), str(item[1])))
            if pairs:
                cfg[key] = pairs
    if "version" in raw:
        try:
            cfg["version"] = int(raw["version"])
        except (TypeError, ValueError):
            pass
    return cfg


def load(force: bool = False) -> dict:
    """加载配置；基于内容签名热更新（Windows 下 mtime 精度不足，用内容兜底）。

    任何异常都回退默认，绝不向外抛出。
    """
    global _cached, _cached_sig, _cached_path
    path = config_path()
    with _lock:
        try:
            raw_text = path.read_text(encoding="utf-8") if path.exists() else ""
        except OSError as exc:  # noqa: BLE001
            log.warning("模型配置 %s 无法读取: %s", path, exc)
            raw_text = ""
        try:
            sig = (len(raw_text), hash(raw_text))
        except Exception:  # noqa: BLE001
            sig = (len(raw_text), raw_text[:200])
        if (
            not force
            and _cached is not None
            and _cached_path == path
            and sig == _cached_sig
        ):
            return _cached
        raw: dict = {}
        if raw_text:
            try:
                raw = json.loads(raw_text)
            except Exception as exc:  # noqa: BLE001
                log.warning("模型配置 %s 读取失败，使用默认清单: %s", path, exc)
                raw = {}
        _cached = _normalize(raw)
        _cached_sig = sig
        _cached_path = path
        return _cached


def save(cfg: dict) -> dict:
    """写回配置文件并热加载；返回规范化后的配置。"""
    global _cached, _cached_sig, _cached_path
    path = config_path()
    normalized = _normalize(cfg)
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        text = json.dumps(normalized, ensure_ascii=False, indent=2)
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
        _cached = normalized
        _cached_path = path
        _cached_sig = (len(text), hash(text))
    return normalized


def reload() -> dict:
    return load(force=True)


def _common_model_prefix(ids: list[str]) -> str:
    """从模型名推断路由前缀：只认以 ``-`` / ``_`` 结尾的公共前缀。

    "fs-1"/"fs-2" → "fs-"（可用）；"q-1" 单项 → 空（不可用，会退到 provider 名）。
    不推断到分隔符内部（"GLM-5.3"/"GLM-5.3-Flash" 的共同前缀 "GLM-5.3" 会把
    GLM-5.4 之类挡在外面），宁可保守。
    """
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
    """登记一个新平台：自动补前缀映射、模型清单与兜底模型。

    新站点接入时最容易漏的两项就是 ``prefixes`` 与 ``fallbacks``：
    前者漏了模型名会被路由回退到 deepseek（请求打到别的平台），后者漏了
    ``default_model`` 会返回空串。这里一次性补齐，幂等可重复调用。
    站点名与模型前缀不同时（provider=``mysite``、模型=``fs-1``），前缀从
    模型名推断，不必额外配置。

    任何异常都吞掉并返回当前配置——登记失败最多让模型清单晚一步出现，
    不该把接入流程整体打挂。
    """
    prov = str(name or "").strip()
    out = load(force=True)
    if not prov:
        return out
    try:
        cfg = json.loads(json.dumps(out))  # deep copy
        ids = [str(m).strip() for m in (models or []) if str(m).strip()]
        head = str(prefix or "") or _common_model_prefix(ids) or prov
        pairs = [list(p) for p in (cfg.get("prefixes") or [])]
        if not any(str(p[1]) == prov and str(p[0]) == head for p in pairs):
            # 同一 provider 换前缀（先按名字登记、后发现真实前缀）时替换旧项
            pairs = [p for p in pairs if str(p[1]) != prov]
            pairs.append([head, prov])
        cfg["prefixes"] = pairs

        if ids:
            cur = cfg.setdefault("models", {}).setdefault(prov, [])
            for mid in ids:
                if mid not in cur:
                    cur.append(mid)
            if not str((cfg.get("fallbacks") or {}).get(prov) or ""):
                cfg.setdefault("fallbacks", {})[prov] = ids[0]
        return save(cfg)
    except Exception as exc:  # noqa: BLE001
        log.warning("登记平台 %s 失败: %s", prov, exc)
        return out


def provider_models(provider: str) -> list[str]:
    return list(load().get("models", {}).get(provider, []))


def all_models() -> dict[str, list[str]]:
    return {k: list(v) for k, v in load().get("models", {}).items()}


def provider_for(model: str | None) -> str:
    """模型名 → provider；配置里的 prefixes 优先，否则用默认表，最后 deepseek 兜底。

    按前缀长度降序匹配：新平台可能用很短的前缀（如 ``q``），顺序遍历会让
    它抢走已有的长前缀模型名（``qwen-1`` 被判给 ``q``，请求打到错误平台）。
    """
    m = (model or "").strip().lower()
    cfg = load()
    pairs = cfg.get("prefixes") or DEFAULT_PREFIXES
    for prefix, prov in sorted(pairs, key=lambda p: -len(str(p[0]))):
        if m.startswith(str(prefix).lower()):
            return str(prov)
    return "deepseek"


def internal_id(model: str) -> str:
    """对外模型名 → 上游内部模型 ID（未配置则原样返回）。"""
    model = (model or "").strip()
    return str(load().get("internal_map", {}).get(model, model))


def model_meta(model: str | None) -> dict:
    """模型能力/档位元数据（variants/tag/free/rate）；未配置返回空 dict。"""
    mid = (model or "").strip()
    if not mid:
        return {}
    meta = load().get("meta", {})
    hit = meta.get(mid)
    if hit is None:
        low = mid.lower()
        for key, value in meta.items():
            if str(key).lower() == low:
                hit = value
                break
    return dict(hit) if isinstance(hit, dict) else {}


def canonical_name(model: str) -> str:
    """别名 → 对外模型名（未配置别名则原样返回）。"""
    model = (model or "").strip()
    return str(load().get("aliases", {}).get(model, model))


def resolve_model(model: str | None, default: str = "") -> str:
    """解析客户端传来的模型名：别名展开 + 兜底猜测。

    - 已知模型：返回其对外名（调用方再取 internal_id）。
    - 未知模型：不直接报错；若有别名/映射顺着走，否则返回原模型名让上游透传，
      让「上游刚出的新模型」先能用起来。调用方无法处理时再按 default 兜底。
    """
    raw = (model or "").strip()
    if not raw:
        return canonical_name(default) if default else ""
    name = canonical_name(raw)
    cfg = load()
    known = {m for ids in cfg.get("models", {}).values() for m in ids}
    known.update(cfg.get("internal_map", {}))
    if name in known:
        return name
    # 未知模型：日志提示一次，原样透传（prefix 已由调用方决定 provider）。
    log.info("模型 %s 不在清单内，按未知模型透传上游", raw)
    return name


def default_model(provider: str) -> str:
    cfg = load()
    return str(cfg.get("fallbacks", {}).get(provider, "")) or (
        provider_models(provider) or [""]
    )[0]


# ── 上游自动发现框架 ─────────────────────────────────────
# 每家一个发现器：签名 () -> list[str]，抓当前上游真实可选模型。
# 发现器由各 adapter 模块在导入时注册；失败一律吞掉并保留现有配置。
_DISCOVERERS: dict[str, Callable[[], list[str]]] = {}


def register_discoverer(provider: str, fn: Callable[[], list[str]]) -> None:
    _DISCOVERERS[str(provider)] = fn


def discover_all() -> dict:
    """逐家发现并与现有配置合并（去重、不覆盖用户手改顺序之外的项）。

    返回 {"ok": bool, "added": {provider: [new...]}, "errors": {provider: msg}}
    """
    cfg = load(force=True)
    added: dict[str, list[str]] = {}
    errors: dict[str, str] = {}
    for prov, fn in list(_DISCOVERERS.items()):
        try:
            found = [str(x).strip() for x in fn() if str(x).strip()]
        except Exception as exc:  # noqa: BLE001
            errors[prov] = str(exc)
            log.warning("上游模型发现失败 %s: %s", prov, exc)
            continue
        existing = cfg["models"].setdefault(prov, [])
        fresh = [m for m in found if m not in existing]
        if fresh:
            existing.extend(fresh)
            added[prov] = fresh
    if added:
        save(cfg)
    return {"ok": not errors, "added": added, "errors": errors}
