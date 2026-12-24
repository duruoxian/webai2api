#!/usr/bin/env python3
"""Local maintainer canary check for webai2api's 5 web platforms.

Runs structured model discovery (and optional minimal ``只回复 OK`` chat smoke
checks) against your locally configured accounts without printing tokens,
cookies, or full prompts.

Examples:
    python scripts/canary_check.py --dry-run
    python scripts/canary_check.py --discover-only --providers yuanbao,chatglm
    python scripts/canary_check.py --chat --json
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webai2api import catalog_sync, models_config
from webai2api.adapters.base import account_ready
from webai2api.paths import user_data_dir
from webai2api.providers import ProviderRegistry
from webai2api.store import Store

ALL_PROVIDERS = ("deepseek", "chatglm", "kimi", "qwen", "yuanbao")


def _parse_providers(raw: str) -> list[str]:
    if not raw.strip():
        return list(ALL_PROVIDERS)
    items = [p.strip().lower() for p in raw.split(",") if p.strip()]
    unknown = [p for p in items if p not in ALL_PROVIDERS]
    if unknown:
        raise ValueError(f"未知平台: {', '.join(unknown)}")
    return list(dict.fromkeys(items))


def _chat_smoke(registry: ProviderRegistry, provider: str, model: str) -> dict[str, Any]:
    ac = registry.pick(model)
    if ac is None:
        return {"ok": False, "model": model, "error": "no_available_account", "latency_ms": 0}
    started = time.perf_counter()
    try:
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "只回复 OK"}],
            "max_tokens": 16,
            "stream": False,
        }
        resp = ac.client.chat_completion(payload)
        latency_ms = int((time.perf_counter() - started) * 1000)
        msg = ((resp or {}).get("choices") or [{}])[0].get("message") or {}
        text = str(msg.get("content") or "").strip()
        ok = bool(text)
        return {
            "ok": ok,
            "model": model,
            "status": 200 if ok else 502,
            "latency_ms": latency_ms,
            "reply_preview": text[:24],
            "error": "" if ok else "empty_response",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "model": model,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "error": type(exc).__name__,
        }


def run_canary(
    store: Any,
    registry: Any,
    *,
    providers: list[str],
    dry_run: bool = False,
    chat: bool = False,
    include_remote_rules: bool = False,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "mode": "dry_run" if dry_run else ("chat" if chat else "discover_only"),
        "providers": {},
        "ok": True,
    }
    catalog_before = models_config.load(force=True).get("models", {})
    for prov in providers:
        try:
            accounts = store.list_accounts(prov) or []
        except Exception:  # noqa: BLE001
            accounts = []
        ready_count = sum(
            1
            for acc in accounts
            if int(acc.get("enabled", 1) or 0) != 0
            and (acc.get("health") or "ok") != "expired"
            and account_ready(acc)
        )
        known_models = sorted(
            mid
            for mid, entry in catalog_before.items()
            if isinstance(entry, dict) and entry.get("provider") == prov
        )
        entry: dict[str, Any] = {
            "accounts_total": len(accounts),
            "accounts_ready": ready_count,
            "known_models": known_models,
            "ok": True,
        }
        if dry_run:
            entry["status"] = "dry_run"
            report["providers"][prov] = entry
            continue
        if ready_count == 0:
            entry["status"] = "skipped_no_account"
            report["providers"][prov] = entry
            continue
        sync_res = catalog_sync.sync(
            store,
            registry,
            provider=prov,
            force=True,
            include_remote_rules=include_remote_rules,
        )
        entry["discovery"] = sync_res["providers"].get(prov, {})
        if sync_res["errors"]:
            entry["ok"] = False
            entry["errors"] = sync_res["errors"]
        if chat and registry is not None:
            model = models_config.default_model(prov) or (known_models[0] if known_models else "")
            if model:
                chat_res = _chat_smoke(registry, prov, model)
                entry["chat"] = chat_res
                if not chat_res["ok"]:
                    entry["ok"] = False
        if not entry["ok"]:
            report["ok"] = False
        report["providers"][prov] = entry
    return report


def _print_human(report: dict[str, Any]) -> None:
    print(f"webai2api canary ({report['mode']})")
    for prov, info in report["providers"].items():
        status = info.get("status") or ("ok" if info.get("ok") else "fail")
        print(
            f"- {prov:8s} ready={info['accounts_ready']}/{info['accounts_total']} "
            f"models={len(info['known_models'])} status={status}"
        )
        disc = info.get("discovery")
        if disc and (disc.get("added") or disc.get("updated")):
            print(f"    added={disc.get('added', [])} updated={disc.get('updated', [])}")
        if info.get("chat"):
            c = info["chat"]
            print(f"    chat[{c['model']}] ok={c['ok']} latency={c['latency_ms']}ms err={c.get('error', '')}")
        if info.get("errors"):
            print(f"    errors={info['errors']}")
    print(f"overall={'PASS' if report['ok'] else 'FAIL'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--providers", default=",".join(ALL_PROVIDERS), help="Comma-separated provider list")
    parser.add_argument("--discover-only", action="store_true", help="Only run model discovery (default)")
    parser.add_argument("--chat", action="store_true", help="Also run minimal OK chat smoke check")
    parser.add_argument("--dry-run", action="store_true", help="Validate local accounts/catalog offline")
    parser.add_argument("--include-remote-rules", action="store_true", help="Include opted-in remote rules")
    parser.add_argument("--json", action="store_true", help="Output JSON report")
    args = parser.parse_args(argv)

    try:
        providers = _parse_providers(args.providers)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    db_path = user_data_dir() / "webai2api.db"
    if args.dry_run and not db_path.exists():
        report = {
            "mode": "dry_run",
            "ok": True,
            "providers": {
                p: {
                    "accounts_total": 0,
                    "accounts_ready": 0,
                    "known_models": models_config.provider_models(p),
                    "status": "dry_run",
                    "ok": True,
                }
                for p in providers
            },
        }
    else:
        store = Store(db_path)
        logger = logging.getLogger("webai2api.canary")
        registry = None if args.dry_run else ProviderRegistry(store, logger)
        try:
            report = run_canary(
                store,
                registry,
                providers=providers,
                dry_run=args.dry_run,
                chat=bool(args.chat and not args.discover_only),
                include_remote_rules=args.include_remote_rules,
            )
        finally:
            store.close()

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_human(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
