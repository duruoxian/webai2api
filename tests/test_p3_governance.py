"""P3 剩余治理契约测试（任务 E）。

覆盖 4 条原 strict xfail 缺陷升级后的行为级契约：

1. `GenericPseudoClient` 不自发 `[DONE]`（pseudo profile `emit_done=False`），
   经网关正常 EOF 按 A10-prime 补**恰好 1 条** `data: [DONE]`、无重复
   （含 tool_calls 分支）；
2. Kimi/Qwen 工具轮 `allow_promote=not tools` / `promote_empty=not tools`：
   思考不顶正文（非流式 + 流式），无工具纯聊天保持兜底；
3. Kimi/Qwen token 续期落库：新 token 写回 store，重建客户端/配置
   （模拟重启）不回退旧 token；构造注入 `store=` / `on_token_refresh=`
   生效且默认构造签名不变；
4. DeepSeek 池三元比较（`updated_at` + `health` + `auth_token` 任一变化
   重建）、`refresh()` 先 `dispose_client` 再 clear、封禁/限流冷却保留。
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from webai2api import gateway as gw
from webai2api.adapters import wire
from webai2api.store import Store
from webai2api.transport import GenericPseudoClient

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

MARKER_REPLY = '<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}'


# ── 1. pseudo [DONE]（A10-prime）────────────────────────────


class _EchoTransport:
    provider = "snapshot-echo"
    native_tools = False
    supports_image = False

    def __init__(self, reply: str = "ok"):
        self.reply = reply

    def login(self, account: dict) -> dict:
        return account

    def ensure_session(self, conv_key: str):
        return {"conv_key": conv_key}

    def send(self, session, text: str):
        yield {"type": "text", "delta": self.reply}
        yield {"type": "finish", "reason": "stop"}


def _gateway(tmp_path, client, provider: str = "snapshot-echo"):
    store = Store(tmp_path / "p3.db")
    key = store.add_key("p3")["key"]
    ac = SimpleNamespace(account={"id": "acc-1", "name": "p3", "provider": provider})
    ac.mark_ok = lambda: None
    ac.mark_bad = lambda *a, **kw: None
    ac.client = client
    reg = SimpleNamespace(
        pick=lambda *a, **kw: ac,
        pick_by_id=lambda *a: ac,
        note_auth_ok=lambda *a: None,
        note_auth_failure=lambda *a: None,
    )
    router = gw.create_gateway_router(store, reg, logging.getLogger("p3-gateway"))
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), store, key


def _post_stream(http, key, payload):
    return http.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={**payload, "stream": True},
    )


def test_pseudo_profile_does_not_emit_done_and_wire_matches():
    """profile 契约：pseudo emit_done=False；wire 编码自身不发 DONE。"""
    assert wire.PSEUDO_PROFILE.emit_done is False
    frames = list(wire.iter_sse(
        [
            {"type": "text", "delta": "hi"},
            {"type": "finish", "reason": "stop"},
        ],
        wire.PSEUDO_PROFILE,
        model="m",
    ))
    assert frames and all("[DONE]" not in f for f in frames)


def test_pseudo_client_reads_profile_emit_done(monkeypatch):
    """profile 是唯一开关（非空转断言）：transport 真正读取 PSEUDO_PROFILE。

    默认 emit_done=False → 客户端三分支都不发 DONE；
    把 profile 改成 True → 客户端收尾补一条 DONE（网关观测到 done_seen=1
    后不再追加，经网关仍恰好 1 条）。
    """
    from dataclasses import replace

    payload = {"model": "snapshot-echo-1",
               "messages": [{"role": "user", "content": "hi"}]}
    client = GenericPseudoClient(_EchoTransport())
    assert not any("[DONE]" in f for f in client.stream_chat_completion(payload))

    monkeypatch.setattr(
        wire, "PSEUDO_PROFILE", replace(wire.PSEUDO_PROFILE, emit_done=True)
    )
    frames = list(client.stream_chat_completion(payload))
    assert sum("[DONE]" in f for f in frames) == 1
    assert frames[-1] == "data: [DONE]\n\n"

    # tool_calls 分支同样受 profile 控制
    tool_client = GenericPseudoClient(_EchoTransport(MARKER_REPLY))
    tool_payload = {**payload, "tools": TOOLS}
    tool_frames = list(tool_client.stream_chat_completion(tool_payload))
    assert sum("[DONE]" in f for f in tool_frames) == 1
    assert tool_frames[-1] == "data: [DONE]\n\n"


def test_pseudo_client_never_emits_done_itself():
    client = GenericPseudoClient(_EchoTransport())
    payload = {"model": "snapshot-echo-1",
               "messages": [{"role": "user", "content": "hi"}]}
    frames = list(client.stream_chat_completion(payload))
    assert frames and not any("[DONE]" in f for f in frames)


def test_pseudo_text_stream_gets_exactly_one_done_from_gateway(tmp_path):
    client = GenericPseudoClient(_EchoTransport())
    http, store, key = _gateway(tmp_path, client)
    try:
        r = _post_stream(http, key, {
            "model": "snapshot-echo-1",
            "messages": [{"role": "user", "content": "hi"}],
        })
        assert r.status_code == 200
        assert r.text.count("data: [DONE]") == 1, r.text
        assert r.text.endswith("data: [DONE]\n\n")
        assert '"content": "ok"' in r.text
    finally:
        store.close()


def test_pseudo_tool_calls_stream_gets_exactly_one_done_from_gateway(tmp_path):
    client = GenericPseudoClient(_EchoTransport(MARKER_REPLY))
    http, store, key = _gateway(tmp_path, client)
    try:
        r = _post_stream(http, key, {
            "model": "snapshot-echo-1",
            "messages": [{"role": "user", "content": "写文件"}],
            "tools": TOOLS,
        })
        assert r.status_code == 200
        assert r.text.count("data: [DONE]") == 1, r.text
        assert r.text.endswith("data: [DONE]\n\n")
        assert '"tool_calls"' in r.text
        assert '"finish_reason": "tool_calls"' in r.text
    finally:
        store.close()


# ── 2. Kimi/Qwen 工具轮 promote 统一 ────────────────────────


def _done(text: str = "", reasoning: str = "", chat_id: str = "c1"):
    return {
        "__done__": True, "text": text, "reasoning": reasoning,
        "chat_id": chat_id, "finish_seen": True,
    }


class _RecorderCache:
    def __init__(self):
        self.deleted = []

    def delete_by_session_id(self, sid):
        self.deleted.append(sid)
        return 1


def _stub(kind: str, script):
    if kind == "kimi":
        from webai2api.adapters.kimi.client import KimiWebClient as cls
        default_model = "kimi-k2.6"
    else:
        from webai2api.adapters.qwen.client import QwenWebClient as cls
        default_model = "qwen3.8-max"
    c = cls.__new__(cls)
    c.config = SimpleNamespace(
        default_model=default_model,
        legacy_reasoning_in_content=False,
        session_cache_enabled=True,
        delete_conversation=False,
    )
    c.logger = logging.getLogger(f"p3.{kind}")
    c._conv_cache = _RecorderCache()
    it = iter(script)
    c._stream_events = lambda payload: iter(next(it))
    return c


def _sse_objs(chunks):
    out = []
    for sse in chunks:
        sse = sse.strip()
        if sse.startswith("data: ") and sse != "data: [DONE]":
            out.append(json.loads(sse[6:]))
    return out


@pytest.mark.parametrize("kind", ["kimi", "qwen"])
def test_tool_turn_does_not_promote_reasoning_nonstream(kind):
    c = _stub(kind, [[_done("", "英文思考：需要调用工具")]])
    out = c.chat_completion({
        "model": "m",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": TOOLS,
    })
    msg = out["choices"][0]["message"]
    assert not (msg.get("content") or "").strip(), "工具轮思考不得顶成正文"
    assert msg.get("reasoning_content") == "英文思考：需要调用工具"


@pytest.mark.parametrize("kind", ["kimi", "qwen"])
def test_tool_turn_does_not_promote_reasoning_stream(kind):
    c = _stub(kind, [[_done("", "英文思考：需要调用工具")]])
    objs = _sse_objs(list(c.stream_chat_completion({
        "model": "m",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": TOOLS,
        "stream": True,
    })))
    content = "".join(
        (ch.get("delta") or {}).get("content") or ""
        for o in objs for ch in o.get("choices") or []
    )
    reasoning = "".join(
        (ch.get("delta") or {}).get("reasoning_content") or ""
        for o in objs for ch in o.get("choices") or []
    )
    assert content == "", "工具轮流式思考不得补发为 content"
    assert reasoning == "英文思考：需要调用工具"


@pytest.mark.parametrize("kind", ["kimi", "qwen"])
def test_chat_without_tools_still_promotes_reasoning(kind):
    c = _stub(kind, [[_done("", "纯聊天答案")]])
    out = c.chat_completion({
        "model": "m",
        "messages": [{"role": "user", "content": "hi"}],
    })
    assert out["choices"][0]["message"]["content"] == "纯聊天答案"

    c2 = _stub(kind, [[_done("", "流式纯聊天答案")]])
    objs = _sse_objs(list(c2.stream_chat_completion({
        "model": "m",
        "messages": [{"role": "user", "content": "hi"}],
        "stream": True,
    })))
    content = "".join(
        (ch.get("delta") or {}).get("content") or ""
        for o in objs for ch in o.get("choices") or []
    )
    assert content == "流式纯聊天答案"


# ── 3. Kimi/Qwen token 续期落库（A8）────────────────────────


class _FakeConn:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode("utf-8")
        self.closed = False

    def request(self, method, path, headers=None, body=None):
        return None

    def getresponse(self):
        return SimpleNamespace(status=200, read=lambda: self._body)

    def close(self):
        self.closed = True


def test_kimi_refresh_persists_access_and_refresh_and_survives_restart(tmp_path):
    from webai2api.adapters.kimi.client import KimiWebClient
    from webai2api.adapters.kimi.config import build_config

    store = Store(tmp_path / "kimi.db")
    try:
        old_acc = "acc-" + "before"
        old_ref = "ref-" + "before"
        new_acc = "acc-" + "after"
        new_ref = "ref-" + "after"
        acc = store.add_account("kimi", "k", {
            "auth_token": old_acc,
            "settings_token": old_ref,
            "cookie": "c=1",
        })
        saved: list = []
        cfg = build_config(store, acc)
        c = KimiWebClient(
            cfg, logging.getLogger("p3.kimi.refresh"),
            store=store, account_id=acc["id"], on_token_refresh=saved.append,
        )
        c._conn = lambda url, timeout: _FakeConn({
            "access_token": new_acc, "refresh_token": new_ref,
        })
        assert c._valid_token(force=True) == new_acc
        assert saved and saved[0]["auth_token"] == new_acc
        assert saved[0]["settings_token"] == new_ref

        row = store.get_account(acc["id"])
        assert row["auth_token"] == new_acc
        assert row["settings_token"] == new_ref

        # 重启：仅凭库里的账号行重建配置，拿到的仍是新 token
        fresh_cfg = build_config(store, store.get_account(acc["id"]))
        assert fresh_cfg.auth_token == new_acc
        assert fresh_cfg.refresh_token == new_ref
        restarted = KimiWebClient(fresh_cfg, logging.getLogger("p3.kimi.restart"))
        assert restarted._valid_token() == new_acc
    finally:
        store.close()


def test_kimi_refresh_without_rotation_does_not_touch_store(tmp_path):
    from webai2api.adapters.kimi.client import KimiWebClient
    from webai2api.adapters.kimi.config import build_config

    store = Store(tmp_path / "kimi-same.db")
    try:
        acc = store.add_account("kimi", "k", {
            "auth_token": "a0", "settings_token": "r0", "cookie": "c=1",
        })
        saved: list = []
        cfg = build_config(store, acc)
        c = KimiWebClient(
            cfg, logging.getLogger("p3.kimi.same"),
            store=store, account_id=acc["id"], on_token_refresh=saved.append,
        )
        c._conn = lambda url, timeout: _FakeConn({
            "access_token": "a0", "refresh_token": "r0",
        })
        assert c._valid_token(force=True) == "a0"
        assert saved == []
        assert store.get_account(acc["id"])["auth_token"] == "a0"
    finally:
        store.close()


def test_qwen_refresh_persists_and_survives_restart(tmp_path):
    from webai2api.adapters.qwen.client import QwenWebClient
    from webai2api.adapters.qwen.config import build_config

    store = Store(tmp_path / "qwen.db")
    try:
        old = "qwen-" + "before"
        new = "qwen-" + "after"
        acc = store.add_account("qwen", "q", {
            "auth_token": old, "cookie": "sid=1",
        })
        saved: list = []
        cfg = build_config(store, acc)
        c = QwenWebClient(
            cfg, logging.getLogger("p3.qwen.refresh"),
            store=store, account_id=acc["id"], on_token_refresh=saved.append,
        )
        c._conn = lambda url, timeout: _FakeConn({
            "success": True, "data": {"access_token": new},
        })
        assert c._valid_token(force=True) == new
        assert saved == [new]
        assert store.get_account(acc["id"])["auth_token"] == new

        fresh_cfg = build_config(store, store.get_account(acc["id"]))
        assert fresh_cfg.auth_token == new
        restarted = QwenWebClient(fresh_cfg, logging.getLogger("p3.qwen.restart"))
        assert restarted._valid_token() == new
    finally:
        store.close()


def test_token_refresh_uses_bound_store_when_not_injected(tmp_path, monkeypatch):
    """生产路径：客户端未显式注入时从 model_discovery 绑定的 Store 落库。"""
    from webai2api import model_discovery
    from webai2api.adapters.kimi.client import KimiWebClient
    from webai2api.adapters.kimi.config import build_config as kbuild
    from webai2api.adapters.qwen.client import QwenWebClient
    from webai2api.adapters.qwen.config import build_config as qbuild

    store = Store(tmp_path / "bound.db")
    try:
        monkeypatch.setattr(model_discovery, "_store_ref", store)
        k_acc = store.add_account("kimi", "k", {
            "auth_token": "k-" + "old", "settings_token": "kr-" + "old",
        })
        kc = KimiWebClient(kbuild(store, k_acc), logging.getLogger("p3.kimi.bound"))
        kc._conn = lambda url, timeout: _FakeConn({
            "access_token": "k-" + "new", "refresh_token": "kr-" + "new",
        })
        assert kc._valid_token(force=True) == "k-" + "new"
        assert store.get_account(k_acc["id"])["auth_token"] == "k-" + "new"

        q_acc = store.add_account("qwen", "q", {
            "auth_token": "q-" + "old", "cookie": "sid=9",
        })
        qc = QwenWebClient(qbuild(store, q_acc), logging.getLogger("p3.qwen.bound"))
        qc._conn = lambda url, timeout: _FakeConn({
            "success": True, "data": {"access_token": "q-" + "new"},
        })
        assert qc._valid_token(force=True) == "q-" + "new"
        assert store.get_account(q_acc["id"])["auth_token"] == "q-" + "new"
    finally:
        store.close()


def test_default_client_constructors_unchanged():
    """默认构造签名仍为 (config, logger)，不强制要求新参数。"""
    import inspect

    from webai2api.adapters.kimi.client import KimiWebClient
    from webai2api.adapters.qwen.client import QwenWebClient

    for cls in (KimiWebClient, QwenWebClient):
        params = inspect.signature(cls.__init__).parameters
        assert list(params)[:3] == ["self", "config", "logger"]
        assert params["store"].default is None
        assert params["account_id"].default == ""
        assert params["on_token_refresh"].default is None


# ── 4. DeepSeek 池三元比较 + dispose（A7 / W-DS-1 / W-DS-2）──


class _FakeDSClient:
    instances: list = []

    def __init__(self, config, logger):
        self.config = config
        self.closed = 0
        type(self).instances.append(self)

    def close(self):
        self.closed += 1


def _ds_pool(tmp_path, monkeypatch):
    from webai2api.adapters.deepseek import pool as dspool

    _FakeDSClient.instances = []
    monkeypatch.setattr(dspool, "DeepSeekWebClient", _FakeDSClient)
    monkeypatch.setattr(dspool, "_session_store_path", lambda account: "")
    store = Store(tmp_path / "ds.db")
    pool = dspool.ClientPool(store, logging.getLogger("p3.deepseek"))
    return dspool, store, pool


class _Clock:
    """可控时钟：避免 Windows `time.time()` ~15.6ms 粒度导致同 tick 写入
    `updated_at` 相等（A7 要求两池 updated_at 严格递增）。"""

    def __init__(self, start: float = 1800000000.0, step: float = 1.0):
        self.now = start
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def test_deepseek_pool_rebuilds_on_each_of_three_changes(tmp_path, monkeypatch):
    # 确定性时钟：每次 store 写（add_account/update_account/set_account_health）
    # 的 updated_at 严格递增，不依赖真实 time.time() 的 Windows 粒度。
    clock = _Clock()
    monkeypatch.setattr("webai2api.store._now", clock)
    dspool, store, pool = _ds_pool(tmp_path, monkeypatch)
    try:
        acc = store.add_account("deepseek", "一号", {"auth_token": "t0"})
        aid = acc["id"]
        pool.refresh()
        c0 = pool.pick_by_id(aid)
        assert c0 is not None and c0.client.config.auth_token == "t0"

        # 1) updated_at 变化（启用/资料修改）→ 重建
        before = store.get_account(aid)["updated_at"]
        store.update_account(aid, name="改名")
        after = store.get_account(aid)["updated_at"]
        assert after > before, "前置：确定性时钟下 updated_at 必须严格递增"
        pool._last_sync = 0.0
        c1 = pool.pick_by_id(aid)
        assert c1 is not c0
        assert c0.client.closed == 1

        # 2) health 变化 → 重建
        store.update_account(aid, health="error")
        pool._last_sync = 0.0
        c2 = pool.pick_by_id(aid)
        assert c2 is not c1
        assert c2.account["health"] == "error"
        assert c1.client.closed == 1

        # 3) auth_token 变化（set_account_health 不碰 updated_at）→ 重建
        before = store.get_account(aid)["updated_at"]
        store.set_account_health(aid, "error", auth_token="t1")
        after = store.get_account(aid)["updated_at"]
        assert after == before, "前置：set_account_health 不更新 updated_at"
        pool._last_sync = 0.0
        c3 = pool.pick_by_id(aid)
        assert c3 is not c2
        assert c3.client.config.auth_token == "t1"
        assert c2.client.closed == 1

        # 状态未变 → 复用同一实例
        pool._last_sync = 0.0
        assert pool.pick_by_id(aid) is c3
    finally:
        store.close()


def test_deepseek_pool_disposes_when_account_disabled(tmp_path, monkeypatch):
    """停用账号从池里移除时也必须 dispose（不只 pop 丢引用）。"""
    clock = _Clock()
    monkeypatch.setattr("webai2api.store._now", clock)
    dspool, store, pool = _ds_pool(tmp_path, monkeypatch)
    try:
        acc = store.add_account("deepseek", "停用号", {"auth_token": "t0"})
        aid = acc["id"]
        pool.refresh()
        ac = pool.pick_by_id(aid)
        assert ac is not None
        store.update_account(aid, enabled=0)
        pool._last_sync = 0.0
        assert pool.pick_by_id(aid) is None
        assert ac.client.closed == 1, "停用移除时旧 client 必须 dispose"
    finally:
        store.close()


def test_store_now_is_strictly_increasing_on_same_or_warped_clock(monkeypatch):
    from webai2api import store as store_mod

    ticks = iter([100.0, 100.0, 99.5, 100.0])
    monkeypatch.setattr(store_mod.time, "time", lambda: next(ticks))
    monkeypatch.setattr(store_mod, "_NOW_LAST", 0.0)
    vals = [store_mod._now() for _ in range(4)]
    assert all(a < b for a, b in zip(vals, vals[1:])), vals


def test_deepseek_pool_refresh_disposes_old_clients(tmp_path, monkeypatch):
    dspool, store, pool = _ds_pool(tmp_path, monkeypatch)
    try:
        a1 = store.add_account("deepseek", "一号", {"auth_token": "t1"})
        a2 = store.add_account("deepseek", "二号", {"auth_token": "t2"})
        pool.refresh()
        first = {aid: pool.pick_by_id(aid) for aid in (a1["id"], a2["id"])}
        assert all(first.values())
        pool.refresh()
        for ac in first.values():
            assert ac.client.closed == 1, "refresh 必须 dispose 旧 client"
        second = {aid: pool.pick_by_id(aid) for aid in (a1["id"], a2["id"])}
        for aid in first:
            assert second[aid] is not first[aid]
    finally:
        store.close()


def test_deepseek_pool_rebuild_keeps_ban_and_rate_cooldowns(tmp_path, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr("webai2api.store._now", clock)
    dspool, store, pool = _ds_pool(tmp_path, monkeypatch)
    try:
        acc = store.add_account("deepseek", "封禁号", {"auth_token": "t0"})
        aid = acc["id"]
        pool.refresh()
        ac = pool.pick_by_id(aid)
        ac.mark_bad(exc=RuntimeError("账号已被封禁"))
        banned_until = ac.cooldown_until
        assert banned_until > 0

        # 重建后封禁长冷却保留
        store.update_account(aid, health="error")
        pool._last_sync = 0.0
        rebuilt = pool.pick_by_id(aid)
        assert rebuilt is not ac
        assert rebuilt.cooldown_until == banned_until

        # 重建后限流计数保留
        rebuilt.mark_bad(exc=RuntimeError("HTTP 429 rate limit"))
        hits = rebuilt.rate_hits
        assert hits >= 1
        store.update_account(aid, health="ok")
        pool._last_sync = 0.0
        rebuilt2 = pool.pick_by_id(aid)
        assert rebuilt2.rate_hits == hits
    finally:
        store.close()
