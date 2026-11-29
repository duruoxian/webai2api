"""Task 3（录制式网页版接入）：回放 Transport 三件套。

覆盖计划 Task 3 Step 1 的五组钉子：
- 1a {{prompt}} 槽位填充：引号/换行 JSON 转义、中文不转 unicode 转义；
- 1b headers 合成：静态头 + cred_slots 槽位（bearer:/cookie/raw:）；
- 1c SSE 解析：`: keepalive` 注释行与 `data: [DONE]` 哨兵跳过不炸；
- 1d ndjson 与单 JSON 解析各一例；
- 1e 伪桥接端到端：GenericPseudoClient 走 chat_completion / stream，
  工具清单每轮注入（inject_scope=request）、文本标记还原 tool_calls、
  /v1 形态响应；
- 池：build_recorded_pool 读首个带录制配置的账号，缺 → ValueError。

HTTP 手法仿 test_openai_compat（FakeResp + monkeypatch client._open）。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from webai2api.adapters.base import GenericClientPool
from webai2api.store import Store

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


class FakeResp:
    """仿 test_openai_compat：只实现 .read()（录制回放攒全量再解析）。"""

    def __init__(self, data: bytes = b""):
        self._data = data

    def read(self) -> bytes:
        return self._data


# ── 夹具 ──────────────────────────────────────────────
def _recording() -> dict:
    """规格 §4 的 RecordingProfile 最小样例（内联，不用 fixtures/ 目录）。"""
    return {
        "version": 1,
        "transport_mode": "http",
        "request": {
            "method": "POST",
            "url": "https://site.example/api/chat",
            "headers": {"x-static": "s1"},
            "cred_slots": {
                "Authorization": "bearer:auth_token",
                "Cookie": "cookie",
            },
            "body_template": '{"message":"{{prompt}}","stream":true}',
            "history_slot": None,
            "conv_slot": None,
        },
        "parser": {
            "type": "sse",
            "text_path": "choices.0.delta.content",
            "event_filter": None,
            "done_marker": None,
        },
        "model": {"default": "web"},
        "capture_meta": {"recorded_at": 0, "source": "har",
                         "site_url": "https://site.example"},
    }


def _account(**over) -> dict:
    acc = {
        "id": "acc_x", "provider": "recsite", "name": "录制号",
        "auth_token": "tok-abc", "cookie": "k=v; k2=v2",
        "egress": "direct", "proxy": "", "enabled": 1,
    }
    acc.update(over)
    return acc


def _transport(recording: dict | None = None, account: dict | None = None):
    from webai2api.adapters.recorded import RecordedConfig, RecordedTransport

    cfg = RecordedConfig(
        provider="recsite",
        profile=recording if recording is not None else _recording(),
        account=account if account is not None else _account(),
    )
    return RecordedTransport(cfg, logging.getLogger("test"))


def _sse_of(text: str) -> bytes:
    """一个 data 事件 + [DONE] 的 SSE 响应体。"""
    payload = json.dumps({"choices": [{"delta": {"content": text}}]},
                         ensure_ascii=False)
    return f"data: {payload}\n\ndata: [DONE]\n".encode("utf-8")


def _client_with_replies(monkeypatch, replies: list[str]):
    """伪桥接客户端 + 逐次应答的假 HTTP；返回 (client, 捕获的请求体列表)。"""
    from webai2api.adapters.recorded import RecordedPseudoClient

    t = _transport()
    bodies: list[str] = []

    def fake_open(url, body_text, headers):
        bodies.append(body_text)
        return FakeResp(_sse_of(replies.pop(0)))

    monkeypatch.setattr(t, "_open", fake_open)
    return RecordedPseudoClient(t, logging.getLogger("test")), bodies


# ── Transport 契约形态 ────────────────────────────────
def test_transport_contract_shape():
    from webai2api.transport import Transport

    t = _transport()
    assert isinstance(t, Transport)
    assert t.provider == "recsite"
    assert t.native_tools is False
    assert t.supports_image is False
    assert t.login({"auth_token": "x"}) == {}
    # 同一指纹复用同一会话（参数残缺自愈重试才能看到上一轮历史）
    assert t.ensure_session("k") is t.ensure_session("k")


def test_invalid_profile_rejected_with_plain_message():
    bad_url = _recording()
    bad_url["request"]["url"] = ""
    with pytest.raises(ValueError, match="request.url"):
        _transport(bad_url)

    bad_parser = _recording()
    bad_parser["parser"]["type"] = "graphql"
    with pytest.raises(ValueError, match="parser.type"):
        _transport(bad_parser)


# ── 1a 槽位填充 ──────────────────────────────────────
def test_prompt_slot_json_escapes_quotes_and_newlines(monkeypatch):
    t = _transport()
    captured: dict = {}

    def fake_open(url, body_text, headers):
        captured["body"] = body_text
        return FakeResp(_sse_of("好"))

    monkeypatch.setattr(t, "_open", fake_open)
    text = "带\"引号\"\n换行"
    list(t.send({"history": []}, text))

    body = captured["body"]
    # 合法 JSON 且文本还原无损（引号/换行必须被转义进字符串字面量）；
    # send 填进槽位的是压平后的 "user: " 行
    assert json.loads(body)["message"] == "user: " + text
    # 裸文本绝不能原样出现在体里（否则体本身已是坏 JSON）
    assert ('"' + text + '"') not in body
    # 未占用的模板部分保持原样
    assert '"stream":true' in body


def test_prompt_slot_keeps_chinese_unescaped(monkeypatch):
    t = _transport()
    captured: dict = {}
    monkeypatch.setattr(
        t, "_open",
        lambda url, body_text, headers: (captured.update(body=body_text),
                                         FakeResp(_sse_of("好")))[1],
    )
    list(t.send({"history": []}, "你好，世界"))
    # ensure_ascii=False：中文原样进体，不转 \uXXXX（与录制的体形态一致）
    assert "你好，世界" in captured["body"]


# ── 1b headers 合成 ──────────────────────────────────
def test_headers_static_plus_cred_slots():
    rec = _recording()
    rec["request"]["cred_slots"] = {
        "Authorization": "bearer:auth_token",
        "Cookie": "cookie",
        "X-Api-Key": "raw:auth_token",
    }
    t = _transport(recording=rec, account=_account())
    headers = t._compose_headers()
    assert headers["Authorization"] == "Bearer tok-abc"
    assert headers["Cookie"] == "k=v; k2=v2"
    assert headers["X-Api-Key"] == "tok-abc"
    assert headers["x-static"] == "s1"


def test_headers_drop_empty_credential_slots():
    rec = _recording()
    rec["request"]["cred_slots"] = {
        "Cookie": "cookie",
        "X-Bad": "bearer:missing_column",
    }
    t = _transport(recording=rec, account=_account(cookie=""))
    headers = t._compose_headers()
    assert "Cookie" not in headers
    assert "X-Bad" not in headers


# ── 1c SSE 解析 ──────────────────────────────────────
def test_sse_parser_skips_keepalive_and_done(monkeypatch):
    t = _transport()
    sse = (
        ": keepalive\n"
        "data: {\"choices\":[{\"delta\":{\"content\":\"你\"}}]}\n"
        "\n"
        ": keepalive\n"
        "data: {\"choices\":[{\"delta\":{\"content\":\"好\"}}]}\n"
        "data: [DONE]\n"
    )
    monkeypatch.setattr(
        t, "_open", lambda *a, **k: FakeResp(sse.encode("utf-8"))
    )
    events = list(t.send({"history": []}, "问"))
    assert [e["delta"] for e in events if e["type"] == "text"] == ["你", "好"]
    assert [e["type"] for e in events] == ["text", "text", "finish"]
    assert events[-1] == {"type": "finish", "reason": "stop"}
    assert not any("keepalive" in json.dumps(e, ensure_ascii=False) for e in events)


# ── 1d ndjson 与单 JSON ──────────────────────────────
def test_ndjson_parser(monkeypatch):
    rec = _recording()
    rec["parser"]["type"] = "ndjson"
    t = _transport(recording=rec)
    body = "\n".join([
        json.dumps({"choices": [{"delta": {"content": "第一"}}]}),
        '{"这不是 JSON',  # 坏行跳过不炸
        json.dumps({"choices": [{"delta": {"content": "二"}}]}),
        "[DONE]",
    ])
    monkeypatch.setattr(
        t, "_open", lambda *a, **k: FakeResp(body.encode("utf-8"))
    )
    events = list(t.send({"history": []}, "问"))
    assert [e["delta"] for e in events if e["type"] == "text"] == ["第一", "二"]
    assert events[-1]["type"] == "finish"


def test_single_json_parser(monkeypatch):
    rec = _recording()
    rec["parser"]["type"] = "json"
    rec["parser"]["text_path"] = "answer.text"
    t = _transport(recording=rec)
    resp = json.dumps({"answer": {"text": "整段回答"}, "meta": 1},
                      ensure_ascii=False).encode("utf-8")
    monkeypatch.setattr(t, "_open", lambda *a, **k: FakeResp(resp))
    events = list(t.send({"history": []}, "问"))
    assert [e["delta"] for e in events if e["type"] == "text"] == ["整段回答"]
    assert events[-1] == {"type": "finish", "reason": "stop"}


def test_single_json_invalid_body_raises_upstream_error(monkeypatch):
    from webai2api.adapters.recorded import RecordedError

    rec = _recording()
    rec["parser"]["type"] = "json"
    t = _transport(recording=rec)
    monkeypatch.setattr(
        t, "_open", lambda *a, **k: FakeResp(b"<html>502</html>")
    )
    with pytest.raises(RecordedError) as ei:
        list(t.send({"history": []}, "问"))
    assert ei.value.kind == "upstream"


# ── 历史压平（全量回放）────────────────────────────────
def test_history_flattened_full_replay(monkeypatch):
    t = _transport()
    bodies: list[str] = []

    def fake_open(url, body_text, headers):
        bodies.append(body_text)
        return FakeResp(_sse_of("答"))

    monkeypatch.setattr(t, "_open", fake_open)
    session = t.ensure_session("conv-1")
    assert session == {"history": []}
    list(t.send(session, "第一问"))
    list(t.send(session, "第二问"))

    # 计划钉死的压平形态：user:/assistant: 行 + 空行 + 当前轮
    assert json.loads(bodies[1])["message"] == (
        "user: 第一问\nassistant: 答\n\nuser: 第二问"
    )
    assert session["history"] == [
        "user: 第一问", "assistant: 答", "user: 第二问", "assistant: 答",
    ]


# ── 1e 伪桥接端到端 ──────────────────────────────────
def test_pseudo_bridge_tool_call_round_trip(monkeypatch):
    client, bodies = _client_with_replies(monkeypatch, [MARKER_REPLY])
    resp = client.chat_completion({
        "model": "web",
        "messages": [{"role": "user", "content": "把内容写进 a.md"}],
        "tools": TOOLS,
    })
    assert resp["object"] == "chat.completion"
    assert resp["id"].startswith("chatcmpl-")
    choice = resp["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    call = choice["message"]["tool_calls"][0]
    assert call["function"]["name"] == "write"
    assert json.loads(call["function"]["arguments"]) == {"filePath": "a.md"}
    # 工具清单随请求注入上游（录制回放无状态，必须每轮都带）；
    # compact 行样式渲染为 "- write(filePath:string): 写文件"
    assert "- write(filePath:string)" in bodies[0]


def test_pseudo_bridge_reinjects_tools_every_turn(monkeypatch):
    client, bodies = _client_with_replies(monkeypatch, ["好的。", "再次好的。"])
    payload = {
        "model": "web",
        "messages": [{"role": "user", "content": "把内容写进 a.md"}],
        "tools": TOOLS,
    }
    client.chat_completion(dict(payload))
    client.chat_completion(dict(payload))
    # inject_scope=request：第二发请求体里工具清单仍然在
    assert "- write(filePath:string)" in bodies[0]
    assert "- write(filePath:string)" in bodies[1]


def test_pseudo_bridge_plain_text_and_stream(monkeypatch):
    client, _ = _client_with_replies(monkeypatch, ["一段普通回答。"])
    resp = client.chat_completion({
        "model": "web",
        "messages": [{"role": "user", "content": "聊聊天气"}],
    })
    assert resp["choices"][0]["finish_reason"] == "stop"
    assert resp["choices"][0]["message"]["content"] == "一段普通回答。"
    assert resp["usage"]["total_tokens"] > 0

    client2, _ = _client_with_replies(monkeypatch, [MARKER_REPLY])
    frames = list(client2.stream_chat_completion({
        "model": "web",
        "messages": [{"role": "user", "content": "把内容写进 a.md"}],
        "tools": TOOLS,
    }))
    assert any('"tool_calls"' in f for f in frames)
    # 标记绝不能当正文漏给客户端
    assert not any("TOOL_CALL" in f for f in frames)


# ── HTTP 组装与 egress ───────────────────────────────
def test_open_builds_request_and_uses_egress_opener(monkeypatch):
    import webai2api.adapters.recorded.client as rc

    captured: dict = {}

    class FakeOpener:
        def open(self, req, timeout=0):
            captured["req"] = req
            captured["timeout"] = timeout
            return FakeResp(_sse_of("好"))

    monkeypatch.setattr(
        rc, "egress_opener", lambda egress, proxy, host: FakeOpener()
    )
    t = _transport()
    events = list(t.send({"history": []}, "问"))
    assert [e["delta"] for e in events if e["type"] == "text"] == ["好"]

    req = captured["req"]
    assert req.get_method() == "POST"
    assert json.loads(req.data.decode("utf-8"))["message"] == "user: 问"
    hd = {k.lower(): v for k, v in req.header_items()}
    assert hd["authorization"] == "Bearer tok-abc"
    assert hd["cookie"] == "k=v; k2=v2"
    assert hd["x-static"] == "s1"
    assert captured["timeout"] == t.config.timeout


# ── 池 ───────────────────────────────────────────────
def _store_with_recording(tmp_path: Path, recording: dict | None) -> Store:
    store = Store(tmp_path / "data" / "webai2api.db")
    acc = store.add_account(
        "recsite", "录制号", {"auth_token": "tok-abc", "cookie": "k=v"}
    )
    if recording is not None:
        # update_account 直写 profile 列（值须为 JSON 字符串）
        store.update_account(
            acc["id"],
            profile=json.dumps({"recording": recording}, ensure_ascii=False),
        )
    return store


def test_build_recorded_pool_wraps_pseudo_client(tmp_path):
    from webai2api.adapters.recorded import build_recorded_pool

    store = _store_with_recording(tmp_path, _recording())
    pool = build_recorded_pool(store, logging.getLogger("test"), "recsite")
    assert isinstance(pool, GenericClientPool)
    # Task 4 的周期健康豁免按本类属性跳过
    assert pool.periodic_health_enabled is False

    pool.refresh()
    items = pool.available()
    assert len(items) == 1
    client = items[0].client
    assert client.transport.provider == "recsite"
    assert client.transport.native_tools is False
    assert client.transport.supports_image is False
    # 账号行随 config 持有，凭证槽位从这里解析
    assert client.transport.config.account["auth_token"] == "tok-abc"


def test_build_recorded_pool_client_chat_roundtrip(tmp_path, monkeypatch):
    from webai2api.adapters.recorded import build_recorded_pool

    store = _store_with_recording(tmp_path, _recording())
    pool = build_recorded_pool(store, logging.getLogger("test"), "recsite")
    pool.refresh()
    client = pool.available()[0].client
    monkeypatch.setattr(
        client.transport, "_open",
        lambda *a, **k: FakeResp(_sse_of(MARKER_REPLY)),
    )
    resp = client.chat_completion({
        "model": "web",
        "messages": [{"role": "user", "content": "把内容写进 a.md"}],
        "tools": TOOLS,
    })
    assert resp["choices"][0]["finish_reason"] == "tool_calls"
    assert resp["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "write"


def test_build_recorded_pool_missing_recording_raises(tmp_path):
    from webai2api.adapters.recorded import build_recorded_pool

    store = _store_with_recording(tmp_path, None)
    with pytest.raises(ValueError, match="录制"):
        build_recorded_pool(store, logging.getLogger("test"), "recsite")


def test_build_recorded_pool_no_accounts_raises(tmp_path):
    from webai2api.adapters.recorded import build_recorded_pool

    store = Store(tmp_path / "data" / "webai2api.db")
    with pytest.raises(ValueError, match="录制"):
        build_recorded_pool(store, logging.getLogger("test"), "recsite")


def test_pool_skips_account_without_recording(tmp_path):
    from webai2api.adapters.recorded import build_recorded_pool

    store = _store_with_recording(tmp_path, _recording())
    store.add_account("recsite", "无录制号", {"auth_token": "tok-2"})
    pool = build_recorded_pool(store, logging.getLogger("test"), "recsite")
    pool.refresh()
    # 缺录制配置的账号初始化失败被池记警告跳过，不影响有配置的账号
    assert len(pool.available()) == 1
