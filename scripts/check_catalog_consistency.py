#!/usr/bin/env python3
"""Check the Python canonical catalog against plugin fallbacks/prefixes and opencode defaults."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webai2api import models_config
from webai2api.opencode_config import _build_opencode_snippet
from webai2api.providers import model_capabilities, model_limits


def _extract_js_object(source: str, export_name: str) -> dict:
    marker = f"export const {export_name} = {{"
    start = source.find(marker)
    if start < 0:
        raise ValueError(f"未找到 {export_name}")
    open_at = source.find("{", start)
    depth = 0
    in_string = False
    quote = ""
    escaped = False
    i = open_at
    while i < len(source):
        char = source[i]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                in_string = False
        elif char in ('"', "'"):
            in_string = True
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                block = source[open_at : i + 1]
                break
        i += 1
    else:
        raise ValueError(f"{export_name} 对象未闭合")

    # Strip // comments outside of quoted strings, then quote JS identifier keys
    # so this restricted data-only object becomes parseable JSON.
    block = _strip_comments(block)
    block = re.sub(r'(?m)(^|[{,]\s*)([A-Za-z_$][\w$-]*)(\s*:)', r'\1"\2"\3', block)
    block = re.sub(r",(\s*[}\]])", r"\1", block)
    return json.loads(block)


def _strip_comments(text: str) -> str:
    out: list[str] = []
    i = 0
    quote = ""
    escaped = False
    while i < len(text):
        char = text[i]
        if quote:
            out.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            i += 1
            continue
        if char in ('"', "'"):
            quote = char
            out.append(char)
            i += 1
        elif text.startswith("//", i):
            newline = text.find("\n", i)
            if newline < 0:
                break
            out.append("\n")
            i = newline + 1
        else:
            out.append(char)
            i += 1
    return "".join(out)


def _plugin_fallbacks(value: dict) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for _provider, entries in value.items():
        if not isinstance(entries, dict):
            continue
        for model, chain in entries.items():
            result[str(model)] = [str(item) for item in chain] if isinstance(chain, list) else []
    return result


def _plugin_prefixes(value: dict) -> dict[str, list[str]]:
    return {
        str(provider): sorted(str(item).lower() for item in prefixes)
        for provider, prefixes in value.items()
        if isinstance(prefixes, list)
    }


def _plugin_models(value: dict) -> dict[str, set[str]]:
    return {
        str(provider): {str(mid) for mid in (entry.get("models", {}) or {})}
        for provider, entry in value.items()
        if isinstance(entry, dict) and isinstance(entry.get("models"), dict)
    }


def _canonical_models(catalog: dict) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for mid, entry in (catalog.get("models", {}) or {}).items():
        if isinstance(entry, dict) and entry.get("provider"):
            result.setdefault(str(entry["provider"]), set()).add(str(mid))
    return result


def _panel_model_ids(html: str | None = None) -> set[str]:
    if html is None:
        html = (ROOT / "webai2api" / "web" / "index.html").read_text(encoding="utf-8")
    # The panel derives its model list from /state.model_records and the
    # filtered /state.models array. There is intentionally no static model ID
    # set to compare; return the dynamic derivation marker as the check result.
    required = ("s.model_records", "s.models", "window.__setModelCatalog", "MODEL_RECORDS")
    return {"__dynamic_state__"} if all(item in html for item in required) else set()


def _canonical_prefixes(catalog: dict) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for prefix, provider in catalog.get("prefixes", []):
        result.setdefault(str(provider), []).append(str(prefix).lower())
    return {provider: sorted(set(prefixes)) for provider, prefixes in result.items()}


def _check_opencode(catalog: dict) -> int:
    models = catalog.get("models", {})
    ids = [str(mid) for mid, entry in models.items() if isinstance(entry, dict)]
    if not ids:
        return 0
    snippet = _build_opencode_snippet("http://127.0.0.1:18321", "catalog-check", ids)
    generated = json.loads("{" + snippet + "}")["webai2api"]["models"]
    checked = 0
    for mid in ids:
        actual = generated.get(mid)
        expected_limits = model_limits(mid)
        expected_caps = model_capabilities(mid)
        if not isinstance(actual, dict):
            raise ValueError(f"opencode 片段缺少模型 {mid}")
        if actual.get("capabilities", {}).get("input") != expected_caps.get("input"):
            raise ValueError(f"opencode capabilities.input 与目录不一致: {mid}")
        if actual.get("capabilities", {}).get("output") != expected_caps.get("output"):
            raise ValueError(f"opencode capabilities.output 与目录不一致: {mid}")
        if actual.get("capabilities", {}).get("reasoning") != expected_caps.get("reasoning"):
            raise ValueError(f"opencode reasoning 与目录不一致: {mid}")
        if actual.get("limit") != {
            "context": expected_limits["context"],
            "output": expected_limits["output"],
        }:
            raise ValueError(f"opencode limit 与目录不一致: {mid}")
        checked += 4
    return checked


def check_catalog(
    catalog: dict | None,
    plugin_source: str,
    checks: set[str],
    panel_html: str | None = None,
) -> tuple[int, list[str]]:
    """Run selected checks against explicit inputs; returns (checked, errors)."""
    if catalog is None:
        catalog = models_config.canonical_catalog()
    checked = 0
    errors: list[str] = []
    try:
        plugin_prefixes = _extract_js_object(plugin_source, "MODEL_PREFIXES")
        plugin_fallbacks = _extract_js_object(plugin_source, "MODEL_FALLBACKS")
        plugin_platforms = _extract_js_object(plugin_source, "PLATFORMS")
    except (ValueError, json.JSONDecodeError) as exc:
        return 0, [f"plugin 静态表解析失败: {exc}"]

    if "quality" in checks:
        quality_records = {
            str(mid): item for mid, item in catalog.get("quality", {}).items()
        }
        for mid, model in catalog.get("models", {}).items():
            if isinstance(model, dict) and isinstance(model.get("quality"), dict):
                quality_records.setdefault(str(mid), model["quality"])
        for mid, quality in quality_records.items():
            if not isinstance(quality, dict) or quality.get("state") not in {"verified", "degraded"}:
                errors.append(f"quality[{mid}] state 非法")
            elif mid not in catalog.get("models", {}):
                errors.append(f"quality[{mid}] 不在模型目录")
            checked += 1
        registry_errors = models_config.validate_registry(catalog)
        errors.extend(
            f"{item.get('code')} {item.get('model', item.get('provider', ''))}".strip()
            for item in registry_errors
        )
        checked += 6
        try:
            checked += _check_opencode(catalog)
        except (ValueError, json.JSONDecodeError) as exc:
            errors.append(str(exc))

    if "fallback" in checks:
        expected_models = _canonical_models(catalog)
        actual_models = _plugin_models(plugin_platforms)
        if actual_models != expected_models:
            errors.append(
                "plugin PLATFORMS.models 与 Python catalog 不一致: "
                f"plugin={actual_models!r}, python={expected_models!r}"
            )
        checked += max(
            1,
            len({mid for mids in actual_models.values() for mid in mids}
                | {mid for mids in expected_models.values() for mid in mids}),
        )
        panel_models = _panel_model_ids(panel_html)
        if panel_models != {"__dynamic_state__"}:
            errors.append("panel 未从 /state.model_records + /state.models 派生模型目录")
        checked += 1
        expected_fallbacks = {
            str(mid): [str(item) for item in chain]
            for mid, chain in catalog.get("fallback_chains", {}).items()
            if isinstance(chain, list) and chain
        }
        actual_fallbacks = _plugin_fallbacks(plugin_fallbacks)
        if actual_fallbacks != expected_fallbacks:
            errors.append(
                "plugin MODEL_FALLBACKS 与 Python fallback_chains 不一致: "
                f"plugin={actual_fallbacks!r}, python={expected_fallbacks!r}"
            )
        checked += max(1, len(set(actual_fallbacks) | set(expected_fallbacks)))
        expected_prefixes = _canonical_prefixes(catalog)
        actual_prefixes = _plugin_prefixes(plugin_prefixes)
        # Empty providers are not useful routing declarations and are ignored.
        expected_prefixes = {k: v for k, v in expected_prefixes.items() if v}
        actual_prefixes = {k: v for k, v in actual_prefixes.items() if v}
        if actual_prefixes != expected_prefixes:
            errors.append(
                "plugin MODEL_PREFIXES 与 Python catalog 不一致: "
                f"plugin={actual_prefixes!r}, python={expected_prefixes!r}"
            )
        checked += max(1, len(set(actual_prefixes) | set(expected_prefixes)))
    return checked, errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", default="quality,fallback",
        help="逗号分隔的检查项：quality,fallback",
    )
    parser.add_argument(
        "--source", choices=("default", "runtime"), default="default",
        help="catalog 来源：default=代码内默认（CI/干净检出契约，默认）；"
             "runtime=当前用户 data/models.json",
    )
    args = parser.parse_args()
    checks = {item.strip() for item in args.check.split(",") if item.strip()}
    unknown = checks - {"quality", "fallback"}
    if unknown:
        parser.error(f"未知检查项: {', '.join(sorted(unknown))}")

    catalog = (
        models_config.default_catalog()
        if args.source == "default"
        else models_config.canonical_catalog()
    )
    plugin_path = ROOT / "plugin" / "src" / "providers.mjs"
    panel_path = ROOT / "webai2api" / "web" / "index.html"
    try:
        plugin_source = plugin_path.read_text(encoding="utf-8")
        panel_html = panel_path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"一致性检查失败: {exc}", file=sys.stderr)
        return 1

    checked, errors = check_catalog(catalog, plugin_source, checks, panel_html)
    if errors:
        print(f"一致性检查失败: checked={checked}", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print(f"checked={checked}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
