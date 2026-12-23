"""Management recovery regressions: temporary files, in-memory HTTP, no vendors."""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from webai2api import app as app_mod
from webai2api import login as login_mod
from webai2api import profile_lock, relay_control
from webai2api.login import LoginManager
from webai2api.platform import procs, secrets as secrets_mod
from webai2api.store import CRED_FIELDS, Store

TOKEN = "security-recovery-test-token"
LOGGER = logging.getLogger("webai2api.test.security_recovery")


class Registry:
    def __init__(self):
        self.refresh = Mock()

    def available(self):
        return []


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    monkeypatch.setenv("WAPI_PLATFORM_BACKEND", "win32")
    for key in ("WAPI_MASTER_KEY", "WAPI_MASTER_PASSPHRASE", "WAPI_INTERNAL_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    secrets_mod.reset_cache()
    monkeypatch.setattr("webai2api.qwen_relay.start_memory_guard", lambda *a, **kw: None)
    monkeypatch.setattr(LoginManager, "_kill_leftover_browsers", lambda *a: None)
    # Individual tests opt into fake termination; never terminate a real process.
    monkeypatch.setattr(procs, "terminate_tree", Mock(side_effect=AssertionError("unexpected termination")))
    monkeypatch.setattr(procs, "kill_tree", Mock(side_effect=AssertionError("unexpected kill")))
    monkeypatch.setattr(relay_control, "_shutdown", Mock())
    yield
    secrets_mod.reset_cache()


@pytest.fixture
def service(tmp_path, monkeypatch):
    store = Store(tmp_path / "data" / "test.db")
    registry = Registry()
    manager = LoginManager(store, registry, LOGGER)
    monkeypatch.setattr(app_mod, "LoginManager", lambda *a: manager)
    app = app_mod.build_app(store, registry, LOGGER, internal_token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000),
                    raise_server_exceptions=False) as client:
        yield SimpleNamespace(store=store, registry=registry, manager=manager, client=client)
    store.close()


@pytest.mark.parametrize("headers", [
    {"Origin": "null"},
    {"Origin": "http://127.0.0.1:9900"},
    {"Origin": "http://localhost:8800"},
    {"Origin": "https://127.0.0.1:8800"},
    {"Origin": "http://untrusted.invalid"},
    {"Origin": "http://user@127.0.0.1:8800"},
    {"Origin": "http://127.0.0.1:8800/path"},
    {"Origin": "http://127.0.0.1:invalid"},
    {"Referer": "http://127.0.0.1:9900/admin"},
    {"Referer": "http://untrusted.invalid/form"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
    {"Sec-Fetch-Site": "same-origin"},  # browser write without a verifiable source
    {"Origin": "http://127.0.0.1:8800", "Sec-Fetch-Site": "cross-site"},
])
def test_admin_rejects_untrusted_browser_writes_without_side_effects(service, headers):
    response = service.client.post("/admin/api/settings", content='{"tray_enabled":false}',
                                   headers={"Content-Type": "text/plain", **headers})
    assert response.status_code == 403
    assert service.store.get_setting("tray_enabled", "missing") == "missing"
    service.registry.refresh.assert_not_called()


@pytest.mark.parametrize("headers", [
    {},  # local non-browser clients remain supported
    {"Origin": "http://127.0.0.1:8800"},
    {"Referer": "http://127.0.0.1:8800/admin"},
    {"Origin": "http://127.0.0.1:8800", "Sec-Fetch-Site": "same-origin"},
])
def test_admin_allows_same_origin_and_local_non_browser_clients(service, headers):
    response = service.client.post("/admin/api/settings", json={"tray_enabled": False}, headers=headers)
    assert response.status_code == 200
    assert service.store.get_setting("tray_enabled") == "false"


@pytest.mark.parametrize("host", ["localhost", "[::1]"])
def test_admin_accepts_exact_local_origin_including_default_port(service, host):
    response = service.client.post("/admin/api/settings", json={"tray_enabled": False},
                                   headers={"Host": host, "Origin": f"http://{host}"})
    assert response.status_code == 200


def test_internal_non_browser_still_requires_bearer(service):
    assert service.client.get("/internal/accounts").status_code == 401
    assert service.client.get("/internal/accounts", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def damaged_account(store, provider="deepseek"):
    account = store.add_account(provider, "synthetic damaged account", {})
    with store._conn() as conn:
        for field in CRED_FIELDS:
            conn.execute(f"UPDATE accounts SET {field}=? WHERE id=?",
                         ("enc:v1:unavailable:synthetic", account["id"]))
    return account


def test_healthy_credential_edit_preserves_other_existing_fields(service):
    account = service.store.add_account("deepseek", "healthy", {
        "auth_token": "synthetic-old", "cookie": "synthetic-cookie", "device_id": "synthetic-device"
    })
    response = service.client.put(f"/admin/api/accounts/{account['id']}", json={"auth_token": "synthetic-new"})
    assert response.status_code == 200
    row = service.store.get_account(account["id"])
    assert row["auth_token"] == "synthetic-new"
    assert row["cookie"] == "synthetic-cookie"
    assert row["device_id"] == "synthetic-device"


def test_management_metadata_does_not_decrypt_or_expose_credentials(service, monkeypatch):
    account = damaged_account(service.store)
    decrypt = Mock(side_effect=AssertionError("metadata must not decrypt"))
    monkeypatch.setattr(secrets_mod, "decrypt", decrypt)
    row = service.store.get_account_metadata(account["id"])
    assert row["name"] == account["name"]
    assert not set(CRED_FIELDS).intersection(row)
    decrypt.assert_not_called()


def test_data_plane_still_fails_closed_for_unreadable_credentials(service):
    account = damaged_account(service.store)
    assert service.store.list_accounts()[0]["health"] == "keys_lost"
    with pytest.raises(secrets_mod.SecretsDecryptError):
        service.store.get_account(account["id"])


@pytest.mark.parametrize("field", CRED_FIELDS)
def test_admin_can_replace_credentials_of_keys_lost_account(service, field):
    account = damaged_account(service.store)
    response = service.client.put(f"/admin/api/accounts/{account['id']}", json={field: "synthetic-new-value"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    row = service.store.get_account(account["id"])
    assert row[field] == "synthetic-new-value"
    assert all(row[f] == "" for f in CRED_FIELDS if f != field)
    assert row["health"] != "keys_lost"


def test_credential_recovery_check_and_replacement_share_write_transaction(service, monkeypatch):
    from webai2api import store as store_mod

    account = damaged_account(service.store)
    original = store_mod._dec_account_row
    transactions = []

    def inspect(row):
        transactions.append(service.store._db.in_transaction)
        return original(row)

    monkeypatch.setattr(store_mod, "_dec_account_row", inspect)
    service.store.update_account(account["id"], recover_credentials=True, auth_token="synthetic-new")
    assert transactions == [True]
    assert service.store.get_account(account["id"])["auth_token"] == "synthetic-new"


def test_failed_credential_recovery_preserves_original_ciphertext(service, monkeypatch):
    account = damaged_account(service.store)
    monkeypatch.setattr(secrets_mod, "encrypt", Mock(side_effect=OSError("synthetic key backend failure")))
    with pytest.raises(OSError, match="synthetic key backend failure"):
        service.store.update_account(account["id"], recover_credentials=True, auth_token="synthetic-new")
    with service.store._conn() as conn:
        row = conn.execute("SELECT auth_token, cookie FROM accounts WHERE id=?", (account["id"],)).fetchone()
    assert row["auth_token"] == row["cookie"] == "enc:v1:unavailable:synthetic"


def test_metadata_edit_does_not_destroy_unreadable_ciphertext(service):
    account = damaged_account(service.store)
    response = service.client.put(f"/admin/api/accounts/{account['id']}", json={"name": "renamed"})
    assert response.status_code == 200
    with service.store._conn() as conn:
        row = conn.execute("SELECT name, auth_token FROM accounts WHERE id=?", (account["id"],)).fetchone()
    assert row["name"] == "renamed"
    assert row["auth_token"] == "enc:v1:unavailable:synthetic"


def test_explicit_relogin_recovers_keys_lost_before_starting_helper(service, monkeypatch):
    account = damaged_account(service.store)
    spawned = []

    def popen(*a, **kw):
        row = service.store.get_account(account["id"])
        assert all(not row[field] for field in CRED_FIELDS)
        spawned.append(True)
        return SimpleNamespace(pid=123456, poll=lambda: None)

    monkeypatch.setattr(login_mod.subprocess, "Popen", popen)
    response = service.client.post(f"/admin/api/accounts/{account['id']}/login")
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert spawned == [True]


def test_internal_metadata_status_survives_keys_lost(service):
    account = damaged_account(service.store)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    for url in (f"/internal/login/status/{account['id']}", f"/internal/usage?account={account['id']}"):
        response = service.client.get(url, headers=auth)
        assert response.status_code == 200
        assert "enc:v1:unavailable:synthetic" not in response.text
        assert '"auth_token"' not in response.text


def test_internal_discovery_handles_completed_login_with_lost_keys(service):
    account = damaged_account(service.store)
    login_mod.write_state(account["id"], "success")
    auth = {"Authorization": f"Bearer {TOKEN}"}
    response = service.client.get("/internal/accounts", headers=auth)
    assert response.status_code == 200
    row = next(a for a in response.json()["accounts"] if a["id"] == account["id"])
    assert row["health"] == "keys_lost"
    assert row["login_pending"] is False
    response = service.client.post(f"/internal/login/claim/{account['id']}", headers=auth)
    assert response.status_code == 409
    assert not login_mod.state_path(account["id"]).with_suffix(".claimed").exists()


@pytest.mark.skipif(os.name != "nt", reason="native Windows process-handle regression")
def test_exited_windows_child_is_dead_while_popen_handle_is_retained():
    child = subprocess.Popen([sys.executable, "-I", "-B", "-c", "pass"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert child.wait(timeout=10) == 0
        assert child.poll() == 0
        assert not profile_lock.pid_alive(child.pid)
        assert child._handle is not None  # retaining the handle is the regression trigger
    finally:
        child._handle.Close()


def account_files(account_id):
    root = Path(os.environ["WAPI_DATA_DIR"])
    profile = root / "browser_profiles" / account_id
    profile.mkdir(parents=True)
    (profile / "synthetic-cookie").write_text("synthetic", encoding="utf-8")
    session = root / "browser_profiles" / "_session" / f"{account_id}-012345abcdef"
    session.mkdir(parents=True)
    (session / "synthetic-cookie").write_text("synthetic", encoding="utf-8")
    login_mod.write_state(account_id, "success")
    login_mod.state_path(account_id).with_suffix(".claimed").write_text("1", encoding="utf-8")
    relay = root / "relay_state" / f"{account_id}.json"
    relay.parent.mkdir(exist_ok=True)
    relay.write_text("{}", encoding="utf-8")
    return profile, session, login_mod.state_path(account_id), relay


@pytest.mark.parametrize("endpoint", ["admin/api", "internal"])
@pytest.mark.parametrize("provider", ["qwen", "yuanbao"])
def test_delete_account_stops_resources_and_cleans_only_target(service, monkeypatch, endpoint, provider):
    target = damaged_account(service.store, provider)
    other = service.store.add_account(provider, "other", {})
    target_paths = account_files(target["id"])
    other_paths = account_files(other["id"])
    events = []
    monkeypatch.setattr(relay_control, "stop_relay", lambda *a, **kw: events.append("relay_stopped") or True)
    original_delete = service.store.delete_account

    def delete(account_id):
        assert events == ["relay_stopped"]
        assert all(not path.exists() for path in target_paths)
        events.append("row_deleted")
        original_delete(account_id)

    monkeypatch.setattr(service.store, "delete_account", delete)
    response = service.client.delete(f"/{endpoint}/accounts/{target['id']}", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert events == ["relay_stopped", "row_deleted"]
    assert all(path.exists() for path in other_paths)
    assert service.store.get_account(other["id"]) is not None
    assert not (target_paths[0].parent / f"{target['id']}.lock").exists()
    assert not login_mod.state_path(target["id"]).with_suffix(".claimed").exists()


@pytest.mark.parametrize("endpoint", ["admin/api", "internal"])
def test_delete_refuses_if_relay_exit_is_not_confirmed(service, monkeypatch, endpoint):
    account = service.store.add_account("yuanbao", "target", {})
    paths = account_files(account["id"])
    monkeypatch.setattr(relay_control, "stop_relay", lambda *a, **kw: False)
    response = service.client.delete(f"/{endpoint}/accounts/{account['id']}", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 409
    assert response.json()["ok"] is False
    assert service.store.get_account(account["id"]) is not None
    assert all(path.exists() for path in paths)


def test_delete_waits_for_managed_login_before_cleanup(service, monkeypatch):
    account = service.store.add_account("deepseek", "target", {})
    paths = account_files(account["id"])
    events = []
    alive = [True]

    class Child:
        pid = 123456

        def poll(self):
            return None if alive[0] else 0

        def wait(self, timeout):
            events.append("wait")
            assert not alive[0]
            return 0

    service.manager._procs[account["id"]] = Child()

    def terminate(pid, **kw):
        assert pid == Child.pid
        assert all(path.exists() for path in paths)
        events.append("terminate")
        alive[0] = False
        return {"ok": True}

    monkeypatch.setattr(procs, "terminate_tree", terminate)
    monkeypatch.setattr(relay_control, "stop_relay", lambda *a, **kw: events.append("relay") or True)
    response = service.client.delete(f"/internal/accounts/{account['id']}", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    assert events == ["terminate", "wait", "relay"]
    assert all(not path.exists() for path in paths)


def test_delete_keeps_data_when_login_does_not_exit(service, monkeypatch):
    account = service.store.add_account("deepseek", "target", {})
    paths = account_files(account["id"])
    child = SimpleNamespace(pid=123456, poll=lambda: None,
                            wait=Mock(side_effect=subprocess.TimeoutExpired("synthetic", 0)))
    service.manager._procs[account["id"]] = child
    monkeypatch.setattr(procs, "terminate_tree", lambda *a, **kw: {"ok": False})
    response = service.client.delete(f"/internal/accounts/{account['id']}", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 409
    assert service.store.get_account(account["id"]) is not None
    assert all(path.exists() for path in paths)


def test_delete_keeps_data_if_login_tree_termination_is_unconfirmed(service, monkeypatch):
    account = service.store.add_account("deepseek", "target", {})
    paths = account_files(account["id"])
    alive = [True]
    child = SimpleNamespace(pid=123456, poll=lambda: None if alive[0] else 0,
                            wait=lambda **kw: 0)
    service.manager._procs[account["id"]] = child

    def failed_tree(*a, **kw):
        alive[0] = False  # root exited, but descendants were not confirmed stopped
        return {"ok": False}

    monkeypatch.setattr(procs, "terminate_tree", failed_tree)
    result = service.manager.delete_account(account["id"])
    assert result["ok"] is False
    assert all(path.exists() for path in paths)
    assert service.store.get_account(account["id"]) is not None
    assert service.manager.delete_account(account["id"])["ok"] is False
    assert all(path.exists() for path in paths)


def test_delete_refuses_untracked_detached_login(service, monkeypatch):
    account = service.store.add_account("deepseek", "target", {})
    paths = account_files(account["id"])
    login_mod.write_state(account["id"], "waiting")
    stop_relay = Mock()
    monkeypatch.setattr(relay_control, "stop_relay", stop_relay)
    result = service.manager.delete_account(account["id"])
    assert result["ok"] is False
    assert all(path.exists() for path in paths)
    stop_relay.assert_not_called()


@pytest.mark.parametrize("lock_kind", ["live", "corrupt", "dead"])
def test_delete_respects_profile_holder_even_for_fresh_lock(service, monkeypatch, lock_kind):
    account = service.store.add_account("yuanbao", "target", {})
    paths = account_files(account["id"])
    lock_path = profile_lock.lock_path(account["id"])
    lock_path.write_text("{" if lock_kind == "corrupt" else json.dumps({
        "role": "login", "pid": 123456, "ts": time.time()
    }), encoding="utf-8")
    monkeypatch.setattr(profile_lock, "pid_alive", lambda pid: lock_kind == "live")
    monkeypatch.setattr(relay_control, "stop_relay", lambda *a, **kw: True)
    result = service.manager.delete_account(account["id"])
    assert result["ok"] is (lock_kind == "dead")
    if lock_kind == "dead":
        assert service.store.get_account(account["id"]) is None
    else:
        assert service.store.get_account(account["id"]) is not None
        assert all(path.exists() for path in paths)


@pytest.mark.parametrize("account_id", ["../other", "..\\other", "", "_session", "CON", "LPT1"])
def test_delete_rejects_unsafe_account_id_before_disk_access(service, account_id, monkeypatch):
    disk = Mock(side_effect=AssertionError("unsafe id must not touch disk"))
    monkeypatch.setattr(login_mod, "user_data_dir", disk)
    result = service.manager.delete_account(account_id)
    assert result["ok"] is False
    disk.assert_not_called()


def test_delete_refuses_profile_link_to_other_account(service, monkeypatch):
    target = service.store.add_account("yuanbao", "target", {})
    other = service.store.add_account("yuanbao", "other", {})
    other_profile = account_files(other["id"])[0]
    target_profile = other_profile.parent / target["id"]
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(other_profile), str(target_profile))
        else:
            target_profile.symlink_to(other_profile, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"cannot create a temporary directory link: {exc}")
    monkeypatch.setattr(relay_control, "stop_relay", lambda *a, **kw: True)
    try:
        result = service.manager.delete_account(target["id"])
        assert result["ok"] is False
        assert (other_profile / "synthetic-cookie").exists()
        assert service.store.get_account(target["id"]) is not None
    finally:
        if os.name == "nt":
            target_profile.rmdir()
        else:
            target_profile.unlink()


def test_relay_stop_rejects_path_traversal_before_reading_state(monkeypatch):
    read = Mock(side_effect=AssertionError("must not read outside account state"))
    monkeypatch.setattr(relay_control.relay_state, "read_state", read)
    assert relay_control.stop_relay("yuanbao", "..\\other") is False
    read.assert_not_called()


@pytest.mark.parametrize("failure", ["login", "relay", "untracked"])
def test_cancel_preserves_placeholder_and_files_until_exit_confirmed(service, monkeypatch, failure):
    account = service.store.add_account("yuanbao", "placeholder", {})
    paths = account_files(account["id"])
    login_mod.write_state(account["id"], "waiting")
    if failure == "login":
        service.manager._procs[account["id"]] = SimpleNamespace(
            pid=123456, poll=lambda: None, terminate=lambda: None,
            wait=Mock(side_effect=subprocess.TimeoutExpired("synthetic", 0)),
        )
        monkeypatch.setattr(procs, "terminate_tree", lambda *a, **kw: {"ok": False})
    elif failure == "relay":
        service.manager._procs[account["id"]] = SimpleNamespace(pid=123456, poll=lambda: 0)
    monkeypatch.setattr(relay_control, "stop_relay", lambda *a, **kw: failure != "relay")
    response = service.client.post(f"/internal/login/cancel/{account['id']}", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 409
    assert response.json()["ok"] is False
    assert service.store.get_account(account["id"]) is not None
    assert all(path.exists() for path in paths)
    assert login_mod.read_state(account["id"])["status"] == "waiting"


def test_cancel_confirmed_placeholder_uses_common_locked_cleanup(service, monkeypatch):
    account = service.store.add_account("yuanbao", "placeholder", {})
    paths = account_files(account["id"])
    login_mod.write_state(account["id"], "waiting")
    service.manager._procs[account["id"]] = SimpleNamespace(pid=123456, poll=lambda: 0)
    monkeypatch.setattr(relay_control, "stop_relay", lambda *a, **kw: True)
    result = service.manager.cancel(account["id"])
    assert result == {"ok": True, "removed": True}
    assert all(not path.exists() for path in paths)
    assert service.store.get_account(account["id"]) is None
    assert not profile_lock.lock_path(account["id"]).exists()


@pytest.mark.parametrize("mode", ["credentials", "completed_profile", "keys_lost"])
def test_cancel_preserves_preexisting_account_login_state(service, monkeypatch, mode):
    account = damaged_account(service.store) if mode == "keys_lost" else service.store.add_account(
        "yuanbao" if mode == "completed_profile" else "deepseek", "existing",
        {"auth_token": "synthetic-existing"} if mode == "credentials" else {},
    )
    paths = account_files(account["id"])
    service.manager._procs[account["id"]] = SimpleNamespace(pid=123456, poll=lambda: 0)
    monkeypatch.setattr(relay_control, "stop_relay", lambda *a, **kw: True)
    result = service.manager.cancel(account["id"])
    assert result == {"ok": True}
    assert service.store.get_account_metadata(account["id"]) is not None
    assert paths[0].exists()
    if mode == "keys_lost":
        with pytest.raises(secrets_mod.SecretsDecryptError):
            service.store.get_account(account["id"])
    if mode == "credentials":
        assert service.store.get_account(account["id"])["auth_token"] == "synthetic-existing"


def test_cancel_can_retry_relay_failure_after_confirmed_login_exit(service, monkeypatch):
    account = service.store.add_account("yuanbao", "placeholder", {})
    paths = account_files(account["id"])
    login_mod.write_state(account["id"], "waiting")
    service.manager._procs[account["id"]] = SimpleNamespace(pid=123456, poll=lambda: 0)
    stopped = iter((False, True))
    monkeypatch.setattr(relay_control, "stop_relay", lambda *a, **kw: next(stopped))
    assert service.manager.cancel(account["id"])["ok"] is False
    assert all(path.exists() for path in paths)
    assert service.manager.cancel(account["id"]) == {"ok": True, "removed": True}
    assert all(not path.exists() for path in paths)


def test_health_advertises_internal_protocol_version(service):
    response = service.client.get("/health")
    assert response.status_code == 200
    assert response.json()["protocol_version"] == 1


def test_run_writes_current_port_in_selected_data_directory(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("security_recovery_run", root / "run.py")
    run = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run)
    handler = logging.NullHandler()
    handler.baseFilename = str(tmp_path / "unused.log")
    monkeypatch.setattr(run, "_open_log", lambda *a: handler)
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    port_file = Path(os.environ["WAPI_DATA_DIR"]) / "current_port.txt"
    published = []

    def interrupt_keepalive(timeout):
        published.extend(port_file.read_text(encoding="utf-8").splitlines())
        raise InterruptedError("stop synthetic keepalive")

    def ready(holder):
        assert holder["instance_id"] == "offline-instance"
        assert not port_file.exists()
        holder["stopped"] = SimpleNamespace(wait=interrupt_keepalive)
        return True

    monkeypatch.setattr(run, "_wait_port", ready)
    monkeypatch.setattr(run.threading, "Thread", lambda *a, **kw: SimpleNamespace(
        start=lambda: None, join=lambda: None, is_alive=lambda: False))
    monkeypatch.setattr("webai2api.bootstrap.ensure_ready", lambda **kw: object())
    monkeypatch.setattr("webai2api.bootstrap.shutdown_ready", Mock())
    fake_app = SimpleNamespace(state=SimpleNamespace(
        instance_id="offline-instance", stop_event=run.threading.Event()))
    monkeypatch.setattr(app_mod, "create_default_app", lambda **kw: fake_app)
    closed = Mock()
    monkeypatch.setattr(app_mod, "shutdown_app", closed)
    opened = Mock()
    monkeypatch.setattr("webbrowser.open", opened)
    tray = Mock(side_effect=AssertionError("headless must not open tray"))
    monkeypatch.setattr(run, "_desktop_tray", tray)
    monkeypatch.setenv("WAPI_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setattr(sys, "argv", ["run.py", "--headless", "--port", "8811"])
    with pytest.raises(InterruptedError, match="synthetic keepalive"):
        run.main()
    assert published == ["8811", "http://127.0.0.1:8811/v1"]
    assert not port_file.exists(), "shutdown must withdraw only its own port publication"
    opened.assert_not_called()
    tray.assert_not_called()
    closed.assert_called_once_with(fake_app)
