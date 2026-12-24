"""P0 快照层 → P3 契约升级（见同目录 XFAIL.md）。

P0 时这里用 `xfail(strict=True)` 冻结 5 条已知缺陷；P2/P3 修复后按清单
逐条升级为**正常契约断言**（不再是源码级 grep，而是行为级/网关级断言）：

- #1（P3）：`GenericPseudoClient` 自身不发 `[DONE]`（profile emit_done=False），
  但经网关正常 EOF 后按 A10-prime 补**恰好 1 条** `data: [DONE]`、无重复；
- #2（P3）：Kimi/Qwen 工具轮不把思考顶成正文（allow_promote=not tools）；
- #3（P2）：刷新模型保留用户前缀（断言不变）；
- #4（P3）：Kimi/Qwen token 续期写回账号库，重启不回退旧 token；
- #5（P3）：DeepSeek 池三元比较（updated_at + health + auth_token）重建、
  `refresh()` 先 dispose 旧 client 再 clear，封禁冷却保留。

清单仍是 5 行（`test_snapshot_inventory_is_five` 守卫）。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from webai2api import gateway as gw
from webai2api import models_config
from webai2api.adapters import wire
from webai2api.store import Store
from webai2api.transport import GenericPseudoClient

ROOT = Path(__file__).resolve().parents[2]


class _EchoTransport:
    """最小 Transport：一轮文本 + finish，不发任何 SSE 终止帧。"""

    provider = "snapshot-echo"
    native_tools = False
    supports_image = False

    def login(self, account: dict) -> dict:
        return account

    def ensure_session(self, conv_key: str):
        return {"conv_key": conv_key}

    def send(self, session, text: str):
        yield {"type": "text", "delta": "ok"}
        yield {"type": "finish", "reason": "stop"}


def _gateway_client(tmp_path, client, provider: str = "snapshot-echo"):
    """最小网关装置：内存 Stream 上游（与 test_stream_terminal 同款）。"""
    store = Store(tmp_path / "snapshot.db")
    key = store.add_key("snapshot")["key"]
    ac = SimpleNamespace(account={"id": "acc-1", "name": "snapshot", "provider": provider})
    ac.mark_ok = lambda: None
    ac.mark_bad = lambda *a, **kw: None
    ac.client = client
    reg = SimpleNamespace(
        pick=lambda *a, **kw: ac,
        pick_by_id=lambda *a: ac,
        note_auth_ok=lambda *a: None,
        note_auth_failure=lambda *a: None,
    )
    router = gw.create_gateway_router(store, reg, logging.getLogger("snapshot-gateway"))
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), store, key


def test_01_pseudo_client_has_no_done(tmp_path, monkeypatch):
    """#1 已修复（P3）→ 契约断言：适配器读取 pseudo profile `emit_done=False`
    而不自行发 `[DONE]`；网关 A10-prime 在正常 EOF 补恰好 1 条
    `data: [DONE]`、无重复。"""
    assert wire.PSEUDO_PROFILE.emit_done is False
    client = GenericPseudoClient(_EchoTransport())
    payload = {"model": "snapshot-echo-1", "messages": [{"role": "user", "content": "hi"}]}

    # 适配器自身：transport 读取 PSEUDO_PROFILE.emit_done（默认 False），
    # 不自行写 DONE（否则与 profile 冲突；网关补帧后也会变成重复）
    frames = list(client.stream_chat_completion(payload))
    assert frames, "至少应有首帧与收尾帧"
    assert not any("[DONE]" in frame for frame in frames), (
        "pseudo profile emit_done=False：适配器不应自行发 [DONE]"
    )

    # 经网关：正常 EOF 后网关统一补一次，末尾恰好 1 条、无重复
    http, store, key = _gateway_client(tmp_path, client)
    try:
        r = http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={**payload, "stream": True},
        )
        assert r.status_code == 200
        text = r.text
        assert text.endswith("data: [DONE]\n\n")
        assert text.count("data: [DONE]") == 1, text
        assert '"content": "ok"' in text
        assert text.index('"content": "ok"') < text.index("data: [DONE]")
    finally:
        store.close()

    # profile 开关非空转：emit_done=True 时适配器补一条，经网关仍恰好 1 条
    from webai2api import transport as transport_mod

    monkeypatch.setattr(transport_mod, "_pseudo_emit_done", lambda: True)
    frames_on = list(client.stream_chat_completion(payload))
    assert sum("[DONE]" in f for f in frames_on) == 1
    http2, store2, key2 = _gateway_client(tmp_path, client)
    try:
        r2 = http2.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key2}"},
            json={**payload, "stream": True},
        )
        assert r2.status_code == 200
        assert r2.text.count("data: [DONE]") == 1, r2.text
        assert r2.text.endswith("data: [DONE]\n\n")
    finally:
        store2.close()


def _done(text: str, reasoning: str = "", chat_id: str = "c1", finish: bool = True):
    return {
        "__done__": True,
        "text": text,
        "reasoning": reasoning,
        "chat_id": chat_id,
        "finish_seen": finish,
    }


class _RecorderCache:
    def __init__(self):
        self.deleted = []

    def delete_by_session_id(self, sid):
        self.deleted.append(sid)
        return 1


def _kimi_stub(script):
    from webai2api.adapters.kimi.client import KimiWebClient

    c = KimiWebClient.__new__(KimiWebClient)
    c.config = SimpleNamespace(
        default_model="kimi-k2.6",
        legacy_reasoning_in_content=False,
        session_cache_enabled=True,
        delete_conversation=False,
    )
    c.logger = logging.getLogger("snapshot.kimi")
    c._conv_cache = _RecorderCache()
    it = iter(script)
    c._stream_events = lambda payload: iter(next(it))
    return c


def _qwen_stub(script):
    from webai2api.adapters.qwen.client import QwenWebClient

    c = QwenWebClient.__new__(QwenWebClient)
    c.config = SimpleNamespace(
        default_model="qwen3.8-max",
        legacy_reasoning_in_content=False,
        session_cache_enabled=True,
    )
    c.logger = logging.getLogger("snapshot.qwen")
    c._conv_cache = _RecorderCache()
    it = iter(script)
    c._stream_events = lambda payload: iter(next(it))
    return c


TOOLS = [{
    "type": "function",
    "function": {
        "name": "write",
        "description": "写文件",
        "parameters": {
            "type": "object",
            "properties": {"filePath": {"type": "string"}},
        },
    },
}]


def test_02_tool_turn_does_not_promote_reasoning():
    """#2 已修复（P3）→ 契约断言：Kimi/Qwen 工具轮 allow_promote=not tools，
    只思考不调工具时思考留在 reasoning_content，绝不顶成正文。"""
    for make in (_kimi_stub, _qwen_stub):
        c = make([[_done("", "我只想了想，没有调用工具")]])
        out = c.chat_completion({
            "model": "m",
            "messages": [{"role": "user", "content": "hi"}],
            "tools": TOOLS,
        })
        msg = out["choices"][0]["message"]
        assert not (msg.get("content") or "").strip(), f"{make.__name__} 工具轮思考被顶成正文"
        assert msg.get("reasoning_content") == "我只想了想，没有调用工具"
        assert out["choices"][0]["finish_reason"] == "stop"

    # 无工具纯聊天保持原空正文兜底（思考就是答案时顶上来）
    for make in (_kimi_stub, _qwen_stub):
        c = make([[_done("", "纯聊天的答案")]])
        out = c.chat_completion({
            "model": "m",
            "messages": [{"role": "user", "content": "hi"}],
        })
        assert out["choices"][0]["message"]["content"] == "纯聊天的答案"


def test_03_register_provider_preserves_user_prefixes(tmp_path, monkeypatch):
    path = tmp_path / "models.json"
    monkeypatch.setattr(models_config, "config_path", lambda: path)
    monkeypatch.setattr(models_config, "_cached", None)
    monkeypatch.setattr(models_config, "_cached_path", None)
    monkeypatch.setattr(models_config, "_cached_sig", ())
    models_config.register_provider("provx", ["px-1"], prefix="pxa")
    models_config.register_provider("provx", ["px-1"], prefix="pxb")
    cfg = models_config.load(force=True)
    pairs = [tuple(p) for p in cfg.get("prefixes") or []]
    assert ("pxa", "provx") in pairs
    assert ("pxb", "provx") in pairs


class _FakeConn:
    """假上游连接：只实现 _valid_token 用到的 request/getresponse/close。"""

    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode("utf-8")
        self.closed = False

    def request(self, method, path, headers=None, body=None):
        return None

    def getresponse(self):
        return SimpleNamespace(status=200, read=lambda: self._body)

    def close(self):
        self.closed = True


def test_04_token_refresh_persists_to_store(tmp_path, monkeypatch):
    """#4 已修复（P3）→ 契约断言：Kimi/Qwen 续期后写回 store；
    用库里的账号行重建配置（模拟重启）拿到新 token，不回退旧 token。"""
    from webai2api import model_discovery
    from webai2api.adapters.kimi.client import KimiWebClient
    from webai2api.adapters.kimi.config import build_config as kimi_build
    from webai2api.adapters.qwen.client import QwenWebClient
    from webai2api.adapters.qwen.config import build_config as qwen_build

    # ── Kimi：access + refresh 双轮换 ──
    store = Store(tmp_path / "kimi.db")
    try:
        # 生产路径：build_app 通过 model_discovery.bind_store 绑定 Store，
        # 客户端未显式注入时从该绑定解析落库目标。
        monkeypatch.setattr(model_discovery, "_store_ref", store)
        acc = store.add_account("kimi", "k", {
            "auth_token": "old-access",
            "settings_token": "old-refresh",
            "cookie": "c=1",
        })
        cfg = kimi_build(store, acc)
        c = KimiWebClient(cfg, logging.getLogger("snapshot.kimi.refresh"))
        c._conn = lambda url, timeout: _FakeConn({
            "access_token": "new-access", "refresh_token": "new-refresh",
        })
        assert c._valid_token(force=True) == "new-access"
        row = store.get_account(acc["id"])
        assert row["auth_token"] == "new-access"
        assert row["settings_token"] == "new-refresh"
        # 重启：从库里的账号行重建配置，新 token 仍在（不回退旧 token）
        fresh = kimi_build(store, store.get_account(acc["id"]))
        assert fresh.auth_token == "new-access"
        assert fresh.refresh_token == "new-refresh"
    finally:
        store.close()

    # ── Qwen：cookie 换 access_token ──
    q_old = "qwen-" + "before"
    q_new = "qwen-" + "after"
    store = Store(tmp_path / "qwen.db")
    try:
        monkeypatch.setattr(model_discovery, "_store_ref", store)
        acc = store.add_account("qwen", "q", {
            "auth_token": q_old, "cookie": "sid=1",
        })
        cfg = qwen_build(store, acc)
        c = QwenWebClient(cfg, logging.getLogger("snapshot.qwen.refresh"))
        c._conn = lambda url, timeout: _FakeConn({
            "success": True, "data": {"access_token": q_new},
        })
        assert c._valid_token(force=True) == q_new
        assert store.get_account(acc["id"])["auth_token"] == q_new
        fresh = qwen_build(store, store.get_account(acc["id"]))
        assert fresh.auth_token == q_new
    finally:
        store.close()

    # 显式构造注入（store=/on_token_refresh=）同样生效，且默认签名不变
    store = Store(tmp_path / "explicit.db")
    try:
        acc = store.add_account("qwen", "q2", {
            "auth_token": "old", "cookie": "sid=2",
        })
        seen: list = []
        cfg = qwen_build(store, acc)
        c = QwenWebClient(
            cfg, logging.getLogger("snapshot.qwen.explicit"),
            store=store, on_token_refresh=seen.append,
        )
        c._conn = lambda url, timeout: _FakeConn({
            "success": True, "data": {"access_token": "explicit-new"},
        })
        assert c._valid_token(force=True) == "explicit-new"
        assert seen == ["explicit-new"]
        assert store.get_account(acc["id"])["auth_token"] == "explicit-new"
    finally:
        store.close()


class _FakeDSClient:
    """DeepSeek 池假 client：只记录构造参数与 dispose 调用。"""

    instances: list = []

    def __init__(self, config, logger):
        self.config = config
        self.closed = 0
        type(self).instances.append(self)

    def close(self):
        self.closed += 1


def test_05_deepseek_pool_stale_and_leak(tmp_path, monkeypatch):
    """#5 已修复（P3）→ 契约断言：三元比较（updated_at + health + auth_token）
    任一变化重建；refresh() 先 dispose 旧 client 再 clear；封禁冷却保留。"""
    from webai2api.adapters.deepseek import pool as dspool

    _FakeDSClient.instances = []
    monkeypatch.setattr(dspool, "DeepSeekWebClient", _FakeDSClient)
    monkeypatch.setattr(dspool, "_session_store_path", lambda account: "")
    monkeypatch.setattr("webai2api.store._now", lambda: 1800000000.0)

    store = Store(tmp_path / "deepseek.db")
    try:
        acc = store.add_account("deepseek", "一号", {"auth_token": "tok-old"})
        aid = acc["id"]
        pool = dspool.ClientPool(store, logging.getLogger("snapshot.deepseek"))
        pool.refresh()
        first = pool.pick_by_id(aid)
        assert first is not None
        assert first.client.config.auth_token == "tok-old"

        # health 变化（同 updated_at tick）→ 重建 + 旧 client dispose
        store.update_account(aid, health="error")
        pool._last_sync = 0.0
        second = pool.pick_by_id(aid)
        assert second is not None and second is not first
        assert second.account["health"] == "error"
        assert first.client.closed == 1, "health 变化重建时旧 client 必须 dispose"

        # auth_token 变化（set_account_health 不碰 updated_at）→ 重建
        store.set_account_health(aid, "ok", auth_token="tok-new")
        pool._last_sync = 0.0
        third = pool.pick_by_id(aid)
        assert third is not None and third is not second
        assert third.client.config.auth_token == "tok-new"
        assert second.client.closed == 1, "token 变化重建时旧 client 必须 dispose"

        # 封禁冷却在重建后保留
        third.mark_bad(exc=RuntimeError("账号已被封禁"))
        banned_until = third.cooldown_until
        assert banned_until > 0
        store.update_account(aid, health="error")
        pool._last_sync = 0.0
        fourth = pool.pick_by_id(aid)
        assert fourth is not None and fourth is not third
        assert fourth.cooldown_until == banned_until, "重建必须保留封禁长冷却"
        assert third.client.closed == 1

        # refresh() 先 dispose 旧 client 再 clear
        pool.refresh()
        assert fourth.client.closed == 1, "refresh 必须 dispose 旧 client"
        fifth = pool.pick_by_id(aid)
        assert fifth is not None and fifth is not fourth
    finally:
        store.close()


def test_snapshot_inventory_is_five():
    """五个历史已知缺陷均已升级为本文件内的契约测试（防止静默删减）。"""
    src = Path(__file__).read_text(encoding="utf-8")
    names = [
        "def test_01_",
        "def test_02_",
        "def test_03_",
        "def test_04_",
        "def test_05_",
    ]
    missing = [n for n in names if n not in src]
    assert not missing, f"缺失历史缺陷契约测试: {missing}"
