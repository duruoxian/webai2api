"""P1 安全地基验收（设计书 §9.1 P1 / 本文 A9/A12/A17 + W-01/W-02/W-05）。

覆盖：凭据加密落库与解密读路径、按列绑定、keys_lost、/state Key 掩码与
回环 reveal、/internal/meta 协议协商、Origin/Host 校验、bootstrap 幂等与
internal-token 单一 canon。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webai2api import bootstrap
from webai2api.platform import secrets as secrets_mod
from webai2api.platform import single_instance
from webai2api.providers import ProviderRegistry
from webai2api.store import Store


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    monkeypatch.delenv("WAPI_INTERNAL_TOKEN", raising=False)
    monkeypatch.delenv("WAPI_MASTER_KEY", raising=False)
    secrets_mod.reset_cache()
    yield
    bootstrap.reset_for_tests()
    secrets_mod.reset_cache()


def _raw_token(db: Path, aid: str) -> str:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(
            "SELECT auth_token FROM accounts WHERE id=?", (aid,)
        ).fetchone()[0]
    finally:
        conn.close()


def test_credentials_encrypted_at_rest_and_decrypted_on_read(tmp_path):
    db = tmp_path / "data" / "webai2api.db"
    st = Store(db)
    acc = st.add_account(
        "deepseek", "加密号",
        {"auth_token": "tok-secret-1", "cookie": "c=1", "device_id": "dev-1",
         "settings_token": "set-1"},
    )
    raw = _raw_token(db, acc["id"])
    assert raw.startswith("enc:v1:aesgcm:"), "库里必须是密文"
    assert "tok-secret-1" not in raw
    got = st.get_account(acc["id"])
    assert got["auth_token"] == "tok-secret-1"
    assert st.list_accounts()[0]["cookie"] == "c=1"
    # 更新同样加密
    st.update_account(acc["id"], auth_token="tok-secret-2")
    assert "tok-secret-2" not in _raw_token(db, acc["id"])
    assert st.get_account(acc["id"])["auth_token"] == "tok-secret-2"
    st.close()


def test_field_binding_rejects_cross_column_decrypt():
    cipher = secrets_mod.encrypt("v", field="auth_token")
    with pytest.raises(secrets_mod.SecretsDecryptError):
        secrets_mod.decrypt(cipher, field="cookie")


def test_list_accounts_degrades_to_keys_lost(monkeypatch, tmp_path):
    db = tmp_path / "data" / "webai2api.db"
    st = Store(db)
    acc = st.add_account("deepseek", "坏密钥", {"auth_token": "tok"})
    st.close()
    # 换一个 master.key：解不开，但整表不能炸
    (tmp_path / "data" / "master.key").unlink()
    secrets_mod.reset_cache()
    st2 = Store(db)
    rows = st2.list_accounts()
    assert rows[0]["auth_token"] == ""
    assert rows[0]["health"] == "keys_lost"
    with pytest.raises(secrets_mod.SecretsDecryptError):
        st2.get_account(acc["id"])
    st2.close()


def _client(tmp_path):
    from webai2api.app import build_app
    import logging

    db = tmp_path / "data" / "webai2api.db"
    st = Store(db)
    reg = ProviderRegistry(st, logging.getLogger("t"))
    app = build_app(st, reg, logging.getLogger("t"))
    return st, TestClient(
        app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)
    )


def test_state_masks_key_and_reveal_roundtrip(tmp_path):
    st, client = _client(tmp_path)
    row = st.add_key("面板 Key", key="sk-abcdefghijklmnopqrstuvwxyz")
    state = client.get("/admin/api/state").json()
    entry = next(k for k in state["keys"] if k["id"] == row["id"])
    assert entry["key"] != row["key"]
    assert "…" in entry["key"]
    assert entry.get("key_masked") is True
    got = client.post(f"/admin/api/keys/{row['id']}/reveal").json()
    assert got == {"ok": True, "key": row["key"]}
    assert client.post("/admin/api/keys/not-exist/reveal").status_code == 404
    st.close()


def test_origin_and_host_guard(tmp_path):
    st, client = _client(tmp_path)
    bad_origin = client.get(
        "/admin/api/state", headers={"Origin": "http://evil.example"}
    )
    assert bad_origin.status_code == 403
    ok_origin = client.get(
        "/admin/api/state", headers={"Origin": "http://127.0.0.1:8800"}
    )
    assert ok_origin.status_code == 200
    st.close()


def test_internal_meta_requires_token_and_reports_caps(tmp_path):
    from webai2api.app import build_app
    import logging

    db = tmp_path / "data" / "webai2api.db"
    st = Store(db)
    reg = ProviderRegistry(st, logging.getLogger("t"))
    app = build_app(st, reg, logging.getLogger("t"), internal_token="itok")
    client = TestClient(app, base_url="http://127.0.0.1:8800",
                        client=("127.0.0.1", 50000))
    assert client.get("/internal/meta").status_code == 401
    r = client.get("/internal/meta", headers={"Authorization": "Bearer itok"})
    assert r.status_code == 200
    meta = r.json()
    assert meta["protocol_version"] == 1
    assert meta["core_version"]
    assert meta["capabilities"]["model_fallback"] == "gateway"
    assert {"qwen_relay", "qwen_direct", "yuanbao_relay"} <= set(
        meta["capabilities"]
    )
    st.close()


def test_bootstrap_idempotent_and_migrates_plaintext(tmp_path):
    db = tmp_path / "data" / "webai2api.db"
    st = Store(db)
    acc = st.add_account("deepseek", "旧明文", {"auth_token": "tok-old"})
    # 模拟旧版本：直接写回明文
    with sqlite3.connect(db) as c:
        c.execute("UPDATE accounts SET auth_token='tok-old' WHERE id=?", (acc["id"],))
    st.close()

    first = bootstrap.ensure_ready()
    second = bootstrap.ensure_ready()
    assert first is second
    raw = _raw_token(db, acc["id"])
    assert raw.startswith("enc:v1:"), "bootstrap 必须迁移存量明文"
    assert first.get_account(acc["id"])["auth_token"] == "tok-old"
    assert first.get_setting("schema_version", "") == "2"
    token_path = Path(first.db_path).parent / "internal-token"
    from webai2api.internal_token import resolve

    token = resolve()
    assert token
    assert token_path.read_text(encoding="utf-8").strip() == token
    first.close()


def test_acl_helper_is_noop_on_non_windows(monkeypatch, tmp_path):
    from webai2api.platform.paths import apply_windows_acl, chmod_private_file

    monkeypatch.setattr("os.name", "posix")
    apply_windows_acl(tmp_path)  # 不应抛
    f = tmp_path / "x"
    f.write_text("x", encoding="utf-8")
    chmod_private_file(f)


def test_apply_windows_acl_hides_console_window(monkeypatch, tmp_path):
    import subprocess
    from webai2api.platform import paths as platform_paths

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs

    monkeypatch.setattr("os.name", "nt")
    monkeypatch.setenv("USERNAME", "tester")
    monkeypatch.setattr(platform_paths, "_acl_done", set())
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)

    platform_paths.apply_windows_acl(tmp_path)
    assert captured["cmd"][0] == "icacls"
    assert captured["kwargs"]["creationflags"] == 0x08000000
