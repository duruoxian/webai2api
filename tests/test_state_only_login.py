"""state-only 登录 + 凭据模式 + 身份摘要（P4.5，设计书 §5.10.2 / §7.5）。

不启动 WebView2：只测判据、认领链路、摘要落库与配置编译。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from webai2api import credential_mode, login as login_mod, login_webview
from webai2api.adapters import base as adapter_base
from webai2api.login import LoginManager
from webai2api.platform import secrets as secrets_mod
from webai2api.platform_caps import PlatformCaps, caps_for, effective_caps
from webai2api.store import Store

LOGGER = logging.getLogger("webai2api.test.state_only")


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_PLATFORM_BACKEND", "win32")
    state_dir = tmp_path / "login_state"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(login_mod, "_state_dir", lambda: state_dir)
    return tmp_path


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "data" / "webai2api.db")


def make_profile_account(store: Store, *, provider: str = "yuanbao",
                         login_ok: bool = True, mkdir: bool = True) -> dict:
    acc = store.add_account(provider, "YB", {})
    store.merge_account_profile(acc["id"], {
        "credential_mode": "profile",
        "login": {"mode": "profile", "ok": login_ok,
                  "checked_at": time.time(), "source": "text"},
    })
    if mkdir:
        credential_mode.profile_dir(acc["id"]).mkdir(parents=True, exist_ok=True)
    return store.get_account(acc["id"])


# ── 平台能力表 ─────────────────────────────────────────

def test_yuanbao_caps_match_the_design_table():
    caps = caps_for("yuanbao")
    assert caps == PlatformCaps(
        persist_profile=True, relay_profile_lock=True, login_mode="state_only",
        relay_kind="yuanbao", relay_single_active=True, account_bound=True,
        conv_hold_s=120, session_ttl_s=43200, max_active=1,
    )
    assert caps_for("deepseek") == PlatformCaps()
    assert caps_for("unknown") == PlatformCaps()


def test_effective_caps_are_blanked_off_windows():
    assert effective_caps("yuanbao", platform_os="win32").relay_single_active is True
    for platform in ("darwin", "linux"):
        caps = effective_caps("yuanbao", platform_os=platform)
        assert caps.persist_profile is False
        assert caps.relay_profile_lock is False
        assert caps.relay_single_active is False
        assert caps.relay_kind == ""
        # 登录模式是凭据语义，不随承载平台变化
        assert caps.login_mode == "state_only"


# ── 凭据模式判据 ───────────────────────────────────────

def test_profile_mode_is_ready_without_any_token(store):
    acc = make_profile_account(store)
    assert acc["auth_token"] == "" and acc["cookie"] == ""
    assert credential_mode.mode_for(acc) == "profile"
    assert credential_mode.account_ready(acc) is True
    assert adapter_base.account_ready(acc) is True


def test_profile_mode_requires_the_profile_directory(store):
    acc = make_profile_account(store, mkdir=False)
    assert credential_mode.account_ready(acc) is False
    credential_mode.profile_dir(acc["id"]).mkdir(parents=True)
    assert credential_mode.account_ready(store.get_account(acc["id"])) is True


def test_profile_mode_requires_login_ok(store):
    acc = make_profile_account(store, login_ok=False)
    assert credential_mode.account_ready(acc) is False


def test_credentials_mode_still_needs_token_or_cookie(store):
    acc = store.add_account("deepseek", "DS", {})
    assert credential_mode.mode_for(acc) == "credentials"
    assert credential_mode.account_ready(acc) is False
    store.update_account(acc["id"], cookie="session=1")
    assert credential_mode.account_ready(store.get_account(acc["id"])) is True


# ── 认领链路（claim / is_pending / pending）────────────

def test_claim_accepts_a_profile_account_without_token(store):
    acc = make_profile_account(store)
    login_mod.write_state(acc["id"], "success")
    mgr = LoginManager(store, None, LOGGER)
    assert mgr.is_pending(acc["id"]) is True
    assert mgr.pending("yuanbao") == acc["id"]   # 认领并写 .claimed
    assert mgr.claim(acc["id"]) is True
    assert mgr.claim(acc["id"]) is True          # 幂等
    assert mgr.is_pending(acc["id"]) is False


def test_claim_still_rejects_profile_account_without_directory(store):
    acc = make_profile_account(store, mkdir=False)
    login_mod.write_state(acc["id"], "success")
    mgr = LoginManager(store, None, LOGGER)
    assert mgr.claim(acc["id"]) is False
    assert mgr.pending("yuanbao") == ""


def test_claim_keeps_working_for_credentials_accounts(store):
    acc = store.add_account("deepseek", "DS", {"auth_token": "tok"})
    login_mod.write_state(acc["id"], "success")
    mgr = LoginManager(store, None, LOGGER)
    assert mgr.claim(acc["id"]) is True


def test_pending_skips_accounts_without_login_state(store):
    acc = store.add_account("yuanbao", "YB", {})
    login_mod.write_state(acc["id"], "success")
    assert LoginManager(store, None, LOGGER).pending("yuanbao") == ""


# ── 身份摘要：原值不落库 ───────────────────────────────

def test_identity_digest_is_hmac_prefix_and_keeps_no_raw():
    digest = credential_mode.identity_digest("nick-42", src="text")
    assert digest["algo"] == "hmac-sha256"
    assert digest["v"] == 1
    assert len(digest["digest"]) == 32
    int(digest["digest"], 16)
    assert digest["src"] == "text"
    assert digest == {**secrets_mod.digest_identity("nick-42"), "src": "text"}
    assert credential_mode.identity_digest("") == {}


def test_record_login_stores_only_the_digest_and_clears_credentials(store):
    acc = store.add_account("yuanbao", "YB", {"auth_token": "legacy-token"})
    credential_mode.profile_dir(acc["id"]).mkdir(parents=True, exist_ok=True)
    row = credential_mode.record_login(
        store, acc["id"], ok=True, source="attr", raw="nick-42",
    )
    profile = credential_mode.load_profile(row)
    assert profile["login"]["ok"] is True
    assert profile["login"]["mode"] == "profile"
    assert profile["identity"]["digest"] ==         secrets_mod.digest_identity("nick-42")["digest"]
    assert profile["identity"]["src"] == "attr"
    raw_profile = row["profile"]
    assert "nick-42" not in raw_profile
    assert row["auth_token"] == "" and row["cookie"] == ""


def test_identity_conflict_detects_an_account_reused_by_another(store):
    first = make_profile_account(store)
    credential_mode.record_login(store, first["id"], ok=True, source="attr",
                                 raw="shared-nick")
    second = make_profile_account(store)
    digest = credential_mode.identity_digest("shared-nick")["digest"]
    hit = credential_mode.identity_conflict(store, second, digest)
    assert hit is not None and hit["id"] == first["id"]
    assert credential_mode.identity_conflict(store, second, "0" * 32) is None


# ── state-only 探针 ────────────────────────────────────

def test_state_only_probe_success_condition_truth_table():
    good = {"input": True, "user": True, "login_cta": False,
            "identity_raw": "nick", "guest": False}
    assert login_webview.state_only_probe_ok(good) is True
    for key, value in (("input", False), ("user", False), ("login_cta", True),
                       ("identity_raw", ""), ("guest", True)):
        probe = dict(good)
        probe[key] = value
        assert login_webview.state_only_probe_ok(probe) is False


def test_default_probe_config_has_three_candidates_per_anchor(tmp_path):
    cfg = login_webview.load_login_probe_config("yuanbao", data_dir=tmp_path)
    assert login_webview.validate_probe_config(cfg) == []
    js = login_webview.build_login_probe_js(cfg)
    assert "identity_raw" in js and "selectors" in js
    assert js.lstrip().startswith("(function")


def test_probe_config_file_overrides_and_is_validated(tmp_path):
    target = tmp_path / "login_probe" / "yuanbao.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({
        "selectors": {"input": ["#a", "#b", "#c", "#d"]},
        "identity": {"text": ["#nick"]},
    }), encoding="utf-8")
    cfg = login_webview.load_login_probe_config("yuanbao", data_dir=tmp_path)
    assert cfg["selectors"]["input"] == ["#a", "#b", "#c", "#d"]
    assert cfg["identity"]["text"] == ["#nick"]
    problems = login_webview.validate_probe_config(cfg)
    assert problems == ["identity.text"]  # 其余锚点仍是默认的 3 候选


def test_handle_state_only_probe_writes_login_and_digest(store):
    acc = make_profile_account(store)
    result = login_webview.handle_state_only_probe(
        store, acc["id"], acc,
        {"input": True, "user": True, "login_cta": False,
         "identity_raw": "nick-42", "src": "text", "guest": False},
    )
    assert result["status"] == "success"
    row = store.get_account(acc["id"])
    profile = credential_mode.load_profile(row)
    assert profile["login"]["ok"] is True
    assert profile["identity"]["digest"] == result["digest"]
    assert "nick-42" not in row["profile"]


def test_handle_state_only_probe_treats_reused_identity_as_old_session(store):
    first = make_profile_account(store)
    credential_mode.record_login(store, first["id"], ok=True, source="text",
                                 raw="nick-42")
    second = make_profile_account(store, login_ok=False)
    result = login_webview.handle_state_only_probe(
        store, second["id"], second,
        {"input": True, "user": True, "login_cta": False,
         "identity_raw": "nick-42", "src": "text", "guest": False},
    )
    assert result["status"] == "conflict"
    assert result["other"] == first["id"]
    assert credential_mode.load_profile(store.get_account(second["id"]))["login"]["ok"] is False


def test_handle_state_only_probe_ignores_logged_out_page(store):
    acc = make_profile_account(store, login_ok=False)
    result = login_webview.handle_state_only_probe(
        store, acc["id"], acc,
        {"input": True, "user": False, "login_cta": True,
         "identity_raw": "", "src": "none", "guest": False},
    )
    assert result["status"] == "waiting"
    assert credential_mode.load_profile(store.get_account(acc["id"]))["login"]["ok"] is False


# ── 失败删 profile 的开关 ──────────────────────────────

def test_purge_on_failure_respects_success_and_env():
    acc = {"provider": "yuanbao"}
    assert login_webview.purge_profile_on_failure(acc, status="error") is True
    assert login_webview.purge_profile_on_failure(acc, status="success") is False
    assert login_webview.purge_profile_on_failure(
        acc, status="error", env={"WAPI_LOGIN_PURGE_ON_FAILURE": "0"}) is False
    assert login_webview.purge_profile_on_failure(
        {"provider": "deepseek"}, status="error") is False
    assert credential_mode.purge_enabled({}) is True
    assert credential_mode.purge_enabled({"WAPI_LOGIN_PURGE_ON_FAILURE": "0"}) is False


def test_purge_profile_removes_the_directory(store):
    acc = make_profile_account(store)
    assert credential_mode.profile_dir(acc["id"]).exists()
    assert credential_mode.purge_profile(acc["id"], retries=3, delay=0.01) is True
    assert not credential_mode.profile_dir(acc["id"]).exists()
    assert credential_mode.account_ready(store.get_account(acc["id"])) is False


# ── 登录门：先停中继并等退出，profile 被占则不 Popen ───

def _profile_caps(*_args, **_kwargs):
    return PlatformCaps(persist_profile=True, relay_profile_lock=True,
                        login_mode="state_only", relay_kind="yuanbao",
                        relay_single_active=True)


def test_login_start_blocks_when_relay_does_not_exit(store, monkeypatch):
    acc = store.add_account("yuanbao", "YB", {})
    mgr = LoginManager(store, None, LOGGER)
    calls = {"popen": 0}
    monkeypatch.setattr(login_mod, "effective_caps", _profile_caps)
    monkeypatch.setattr("webai2api.relay_control.stop_relay",
                        lambda *a, **k: False)
    monkeypatch.setattr(mgr, "_kill_leftover_browsers", lambda acc_id: None)
    monkeypatch.setattr(login_mod.subprocess, "Popen",
                        lambda *a, **k: calls.__setitem__("popen", calls["popen"] + 1))

    result = mgr.start(acc["id"])
    assert result["ok"] is False
    assert "中继" in result["error"]
    assert calls["popen"] == 0
    assert login_mod.read_state(acc["id"])["status"] == "error"


def test_login_start_blocks_when_profile_is_locked(store, monkeypatch):
    acc = store.add_account("yuanbao", "YB", {})
    mgr = LoginManager(store, None, LOGGER)
    calls = {"popen": 0}
    monkeypatch.setattr(login_mod, "effective_caps", _profile_caps)
    monkeypatch.setattr("webai2api.relay_control.stop_relay", lambda *a, **k: True)
    monkeypatch.setattr("webai2api.profile_lock.probe",
                        lambda *a, **k: {"busy": True, "holder": {"pid": 1}})
    monkeypatch.setattr(mgr, "_kill_leftover_browsers", lambda acc_id: None)
    monkeypatch.setattr(login_mod.subprocess, "Popen",
                        lambda *a, **k: calls.__setitem__("popen", calls["popen"] + 1))

    result = mgr.start(acc["id"])
    assert result["ok"] is False
    assert calls["popen"] == 0


def test_login_start_proceeds_when_relay_is_stopped_and_profile_free(store, monkeypatch):
    acc = store.add_account("yuanbao", "YB", {})
    mgr = LoginManager(store, None, LOGGER)
    calls = {"popen": 0, "stop": []}
    monkeypatch.setattr(login_mod, "effective_caps", _profile_caps)
    monkeypatch.setattr("webai2api.relay_control.stop_relay",
                        lambda *a, **k: calls["stop"].append((a, k)) or True)
    monkeypatch.setattr("webai2api.profile_lock.probe",
                        lambda *a, **k: {"busy": False})
    monkeypatch.setattr(mgr, "_kill_leftover_browsers", lambda acc_id: None)
    monkeypatch.setattr(
        login_mod.subprocess, "Popen",
        lambda *a, **k: (calls.__setitem__("popen", calls["popen"] + 1)
                         or SimpleNamespace(pid=321, poll=lambda: None)),
    )

    result = mgr.start(acc["id"])
    assert result == {"ok": True}
    assert calls["popen"] == 1
    assert calls["stop"], "登录前必须先停中继"
    assert login_mod.read_state(acc["id"])["status"] == "opening"


def test_cancel_purges_profile_for_persistent_platforms(store, monkeypatch, tmp_path):
    acc = store.add_account("yuanbao", "YB", {})
    credential_mode.profile_dir(acc["id"]).mkdir(parents=True, exist_ok=True)
    login_mod.write_state(acc["id"], "waiting")
    mgr = LoginManager(store, None, LOGGER)
    mgr._procs[acc["id"]] = SimpleNamespace(pid=321, poll=lambda: 0)
    monkeypatch.setattr(login_mod, "effective_caps", _profile_caps)
    monkeypatch.setattr("webai2api.relay_control.stop_relay", lambda *a, **k: True)
    result = mgr.cancel(acc["id"])
    assert result["ok"] is True
    assert not credential_mode.profile_dir(acc["id"]).exists()


# ── 不启动真实 WebView2 ────────────────────────────────

def test_importing_login_webview_does_not_load_pywebview():
    code = (
        "import sys; import webai2api.login_webview; "
        "assert 'webview' not in sys.modules, 'webview imported eagerly'; "
        "import webai2api.browser_session; "
        "assert 'webview' not in sys.modules, 'browser_session imports webview'"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code], cwd=str(Path(__file__).resolve().parents[1]),
        capture_output=True, text=True, encoding="utf-8", timeout=30,
        env={**os.environ, "PYTHONIOENCODING": "utf-8",
             "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert completed.returncode == 0, completed.stderr
