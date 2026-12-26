"""插件模式每次只允许一轮生成。使用内存 SSE、假中继、Node 模拟 fetch。"""
from __future__ import annotations

import io
import json
import logging
import shutil
import socket
import subprocess
import urllib.request

import pytest

from webai2api import qwen_relay
from webai2api.adapters.base import ToolResponseError
from webai2api.adapters.chatglm.client import ChatGlmWebClient, GlmError
from webai2api.adapters.chatglm.config import GlmConfig
from webai2api.adapters.qwen.client import QwenError, QwenWebClient
from webai2api.adapters.qwen.config import QwenConfig
from webai2api.adapters.yuanbao.config import YuanbaoWebConfig
from webai2api.adapters.yuanbao.web_client import YuanbaoWebClient, YuanbaoWebError


TOOLS = [{"type": "function", "function": {
    "name": name, "parameters": {
        "type": "object", "required": ["key"],
        "properties": {"key": {"type": "string"}, "limit": {"type": "integer"}},
    },
}} for name in ("lookup", "other")]
NAMED = {"type": "function", "function": {"name": "lookup"}}
LOG = logging.getLogger(__name__)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("unexpected network access")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(urllib.request, "urlopen", blocked)


@pytest.fixture(params=["qwen", "chatglm", "yuanbao"])
def provider(request):
    return request.param


@pytest.fixture(params=[False, True], ids=["json", "sse"])
def stream(request):
    return request.param


def _request(**options):
    return {
        "messages": [{"role": "user", "content": "检查输出"}],
        "_wapi_single_send": True,
        **options,
    }


def _call(provider, name="lookup", args=None):
    body = json.dumps({"name": name, "arguments": args if args is not None else {"key": "item"}})
    if provider == "chatglm":
        return "<<<TOOL_CALL>>>" + body
    return "<tool_call>" + body + "</tool_call>"


def _sse(*rows):
    return io.BytesIO("".join("data: " + json.dumps(row) + "\n\n" for row in rows).encode())


def _client(provider, monkeypatch, text="", thought="", *, done=True, error=False):
    """Count calls at actual transport boundaries, below automatic retries."""
    requests = []

    def count():
        requests.append(1)
        if len(requests) > 1:
            pytest.fail("unexpected second generation")

    if provider == "chatglm":
        client = ChatGlmWebClient(GlmConfig(anti_rate_limit_enabled=False), LOG)
        client._access = lambda: ""

        def open_stream(*args):
            count()
            if error:
                return io.BytesIO(), _sse({"status": "error", "code": 429})
            kind = "think" if thought else "text"
            event = {
                "conversation_id": "chat",
                "parts": [{"logic_id": "a", "status": "finish" if done else "init",
                           "content": [{"type": kind, kind: thought or text}]}],
            }
            if done:
                event["status"] = "finish"
            return io.BytesIO(), _sse(event)

        client._open_stream = open_stream
    elif provider == "qwen":
        client = QwenWebClient(QwenConfig(
            account_id="offline", default_model="qwen-offline", anti_rate_limit_enabled=False,
        ), LOG)
        client._ensure_relay = lambda: 1
        client._relay_token = lambda: ""

        def relay(req, **kwargs):
            if req.selector == "/stop":
                return io.BytesIO(b"{}")
            assert req.selector == "/single-chat"
            assert json.loads(req.data)["single_send"] is True
            count()
            if error:
                return _sse({"type": "error", "status": 429, "message": "no raw details"})
            return _sse(
                {"type": "reasoning" if thought else "delta", "content": thought or text},
                {"type": "done", "chat_id": "chat", "response_id": "anchor",
                 "finish_seen": done, "finish": "stop" if done else "length"},
            )

        monkeypatch.setattr(urllib.request, "urlopen", relay)
    else:
        client = YuanbaoWebClient(YuanbaoWebConfig(), LOG)

        def events(_):
            count()
            if error:
                raise YuanbaoWebError("HTTP 429", status_code=429)
            yield "reasoning" if thought else "delta", {"content": thought or text}
            yield "done", {"finish": "stop" if done else "length"}

        client._relay_events = events

    client.opens = requests
    return client


def _run(client, stream, **options):
    request = _request(**options)
    if not stream:
        choice = client.chat_completion(request)["choices"][0]
        return [choice["message"]], choice["finish_reason"]
    frames = list(client.stream_chat_completion(request))
    assert frames.count("data: [DONE]\n\n") == 1
    choices = [json.loads(frame[6:])["choices"][0] for frame in frames if frame.startswith("data: {")]
    return [choice["delta"] for choice in choices], choices[-1]["finish_reason"]


@pytest.mark.parametrize("text,thought", [("", ""), ("", "思考"), ("完成", "")])
@pytest.mark.parametrize("tools", [[], TOOLS], ids=["plain", "tools"])
def test_single_response_no_synthetic_success(monkeypatch, provider, stream, text, thought, tools):
    client = _client(provider, monkeypatch, text, thought)
    parts, finish = _run(client, stream, tools=tools)
    assert len(client.opens) == 1
    assert finish == "stop"
    assert "".join(p.get("content") or "" for p in parts) == text
    assert "".join(p.get("reasoning_content") or "" for p in parts) == thought


def test_no_hidden_continuation(monkeypatch, provider, stream):
    client = _client(provider, monkeypatch, "部分", done=False)
    parts, finish = _run(client, stream)
    assert len(client.opens) == 1
    assert finish == "length"
    assert "".join(p.get("content") or "" for p in parts) == "部分"


@pytest.mark.parametrize("case", ["missing", "wrong", "incomplete", "truncated", "unknown"])
def test_invalid_tool_is_not_delivered_or_retried(monkeypatch, provider, stream, case):
    text = {
        "missing": "请稍等",
        "wrong": _call(provider, "other"),
        "incomplete": _call(provider, args={"limit": 1}),
        "truncated": _call(provider),
        "unknown": _call(provider, "unknown"),
    }[case]
    client = _client(provider, monkeypatch, text, done=case != "truncated")
    choice = "required" if case == "missing" else NAMED if case == "wrong" else "auto"
    with pytest.raises(ToolResponseError):
        _run(client, stream, tools=TOOLS, tool_choice=choice)
    assert len(client.opens) == 1


def test_valid_tool_still_works(monkeypatch, provider, stream):
    client = _client(provider, monkeypatch, _call(provider))
    parts, finish = _run(client, stream, tools=TOOLS, tool_choice=NAMED)
    assert len(client.opens) == 1
    assert finish == "tool_calls"
    assert [call["function"]["name"] for p in parts for call in p.get("tool_calls", [])] == ["lookup"]


@pytest.mark.parametrize("required", [False, True])
def test_http_failures_reach_gateway(monkeypatch, provider, stream, required):
    client = _client(provider, monkeypatch, error=True)
    with pytest.raises((GlmError, QwenError, YuanbaoWebError)) as caught:
        _run(client, stream, tools=TOOLS, tool_choice="required" if required else "auto")
    assert caught.value.status_code == 429
    assert len(client.opens) == 1


def test_qwen_direct_401_no_retry(stream):
    client = QwenWebClient(QwenConfig(
        default_model="qwen-offline", relay_enabled=False, anti_rate_limit_enabled=False,
    ), LOG)
    attempts = []

    def fail(*args):
        attempts.append(1)
        raise QwenError("HTTP 401", 401)

    client._open_stream = fail
    client._valid_token = lambda force=False: ""
    with pytest.raises(QwenError, match="401"):
        _run(client, stream)
    assert len(attempts) == 1


def test_glm_preamble_does_not_trigger_nudge(monkeypatch, stream):
    client = _client("chatglm", monkeypatch, "Let me list the directory.")
    parts, _ = _run(client, stream, tools=TOOLS)
    assert len(client.opens) == 1
    assert "".join(p.get("content") or "" for p in parts) == "Let me list the directory."


@pytest.mark.parametrize("single", [False, True])
def test_qwen_relay_missing_chat_single_send(single):
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    script = """
global.window = global;
global.localStorage = {getItem:()=>JSON.stringify({state:{token:'offline.test.invalid'}})};
global.atob = () => JSON.stringify({exp:4102444800});
let opened=0, created=0, terminal='';
global.pywebview = {api:{relay_push:async(_,kind)=>{terminal=kind;}}};
global.fetch = async(url,opts)=>{
  if (url.endsWith('/new')) {
    created++;
    return {text:async()=>JSON.stringify({data:{id:'new'}})};
  }
  opened++;
  return {status:404, headers:{get:()=> 'application/json'},
          text:async()=>JSON.stringify({data:{code:'CHAT_NOT_FOUND'}})};
};
""" + qwen_relay._RELAY_JS + """
window.__qwenRelayStart('one',{chat_id:'stale',prompt:'local',single_send:__SINGLE__})
  .then(()=>console.log(JSON.stringify([opened,created,terminal])));
""".replace("__SINGLE__", json.dumps(single))
    result = subprocess.run([node, "-"], input=script, text=True, encoding="utf-8",
                            capture_output=True, timeout=8, check=True)
    assert json.loads(result.stdout) == ([1, 0, "error"] if single else [2, 1, "error"])



@pytest.mark.parametrize("event,status", [
    ({"status": 429, "message": "login expired"}, 429),
    ({"message": "RATE_LIMITED"}, 429),
    ({"message": "captcha"}, 403),
    ({"error": {"code": "40102"}}, 401),
    ({"reload": True}, 401),
    ({"message": "timeout"}, 504),
    ({"message": "unknown"}, 502),
])
def test_safe_frame_classification(event, status):
    from webai2api.errors import single_send_failure

    event["message"] = event.get("message", "") + " discarded-sample"
    failure = single_send_failure(event)
    assert failure.http_status == status
    assert "discarded-sample" not in repr(failure)


def test_qwen_single_endpoint_enforces_flag():
    # Use the real HTTP dispatcher and queue, replacing the socket and page.
    runtime = qwen_relay._Runtime("offline")
    requests = []

    def start(request_id, body):
        requests.append(body)
        runtime.push(request_id, "done", "{}")

    runtime.start_request = start
    handler = object.__new__(qwen_relay._Handler)
    handler.path = "/single-chat"
    handler.runtime = runtime
    handler._authorized = lambda: True
    handler._read_body = lambda: {"req_id": "sample", "single_send": False}
    handler.wfile = io.BytesIO()
    handler.send_response = lambda code: None
    handler.send_header = lambda *args: None
    handler.end_headers = lambda: None
    handler.do_POST()
    assert requests == [{"req_id": "sample", "single_send": True}]
    assert b'"type": "done"' in handler.wfile.getvalue()
    assert not runtime.has_active()
