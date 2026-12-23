"""No real tokens or processes: all persistent state lives in pytest temp dirs."""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path

import pytest


@pytest.fixture
def private_env(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "private"))
    monkeypatch.delenv("WAPI_INTERNAL_TOKEN", raising=False)
    return tmp_path / "private"


def test_internal_token_persists_and_respects_environment(private_env, monkeypatch):
    token = importlib.import_module("webai2api.internal_token")
    first = token.resolve()
    assert len(first) >= 32
    assert token.resolve() == first
    assert (private_env / "internal-token").read_text(encoding="utf-8").strip() == first
    monkeypatch.setenv("WAPI_INTERNAL_TOKEN", "offline-explicit-token")
    assert token.resolve() == "offline-explicit-token"
    assert (private_env / "internal-token").read_text(encoding="utf-8").strip() == first


def test_token_persistence_failure_is_fail_closed(private_env, monkeypatch):
    token = importlib.import_module("webai2api.internal_token")

    def fail(*args, **kwargs):
        raise OSError("synthetic write denied")

    monkeypatch.setattr(token, "write_private_text", fail)
    with pytest.raises(RuntimeError, match="令牌|token"):
        token.resolve()


def test_private_atomic_write_failure_keeps_previous_file(private_env, monkeypatch):
    from webai2api import paths
    private_env.mkdir(parents=True)
    target = private_env / "state.json"
    target.write_text("previous", encoding="utf-8")

    def fail(*args, **kwargs):
        raise OSError("replace failed")

    monkeypatch.setattr(paths.os, "replace", fail)
    with pytest.raises(OSError):
        paths.write_private_text(target, "next")
    assert target.read_text(encoding="utf-8") == "previous"
    assert sorted(p.name for p in private_env.iterdir()) == ["state.json"]


def test_profile_lock_refuses_second_owner_even_same_pid(private_env):
    module = importlib.import_module("webai2api.profile_lock")
    a = module.ProfileLock("acc-offline", "login")
    b = module.ProfileLock("acc-offline", "relay")
    c = module.ProfileLock("acc-offline", "login")
    try:
        assert a.acquire()
        assert not b.acquire()
        assert not c.acquire()
        assert not c.release()
        assert module.probe("acc-offline")["busy"] is True
    finally:
        a.release()
    assert b.acquire()
    assert b.release()


def test_profile_lock_never_reclaims_live_or_corrupt_record(private_env):
    module = importlib.import_module("webai2api.profile_lock")
    lock = module.ProfileLock("acc-offline", "login")
    lock.path.parent.mkdir(parents=True, exist_ok=True)
    lock.path.write_text(json.dumps({"role": "relay", "pid": os.getpid(), "ts": 1}), encoding="utf-8")
    assert not lock.acquire(reclaim_dead=True)
    lock.path.write_text("{", encoding="utf-8")
    assert not lock.acquire(reclaim_dead=True)


def test_login_and_webview_state_share_binding_and_atomic_writer(private_env, monkeypatch):
    from webai2api import login, login_webview
    login_webview.write_state("acc-offline", "success", "done")
    state = login.read_state("acc-offline")
    assert state["account_id"] == "acc-offline"
    assert isinstance(state["updated_at"], (float, int))
    assert state["status"] == "success"


def test_private_writer_rejects_symlink_target(private_env, tmp_path):
    from webai2api import paths
    private_env.mkdir(parents=True)
    original = tmp_path / "original"
    original.write_text("keep", encoding="utf-8")
    linked = private_env / "linked"
    try:
        linked.symlink_to(original)
    except (NotImplementedError, OSError):
        pytest.skip("symlinks require Windows developer mode")
    with pytest.raises((OSError, ValueError)):
        paths.write_private_text(linked, "must not replace link")
    assert original.read_text(encoding="utf-8") == "keep"
