"""Tests for scripts/canary_check.py CLI."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from webai2api import catalog_sync, models_config

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import canary_check


def test_canary_dry_run_json_without_db(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(canary_check, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    rc = canary_check.main(["--dry-run", "--providers", "deepseek,yuanbao", "--json"])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    assert report["mode"] == "dry_run"
    assert set(report["providers"].keys()) == {"deepseek", "yuanbao"}


def test_canary_discover_only_with_mock_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    monkeypatch.setattr(catalog_sync, "STRUCTURED_PROBES", {
        "qwen": lambda store, registry: [
            catalog_sync.DiscoveredModel(
                id="qwen4-canary", provider="qwen", display="Qwen4 Canary", internal={"id": "qwen4-canary"},
            )
        ]
    })

    class _FakeStore:
        def list_accounts(self, provider):
            if provider == "qwen":
                return [{"id": "acc-qwen-1", "provider": "qwen", "enabled": 1, "health": "ok", "auth_token": "tok"}]
            return []

    report = canary_check.run_canary(
        _FakeStore(), None, providers=["qwen", "deepseek"], dry_run=False, chat=False
    )
    assert report["ok"] is True
    assert report["providers"]["qwen"]["discovery"]["added"] == ["qwen4-canary"]
    assert report["providers"]["deepseek"]["status"] == "skipped_no_account"
