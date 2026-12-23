"""agent 工具轮的三个失败守卫（2026-12-04 分享会话复盘）。

会话里出现的三种「反代像坏了一样」的现象，各自对应一条守卫：

1. 只输出思考、没有工具调用 → 旧逻辑把思考顶成正文，客户端以为本轮
   结束，agent 停摆（用户连问四次「？」，看到的都是英文思考）。
2. 多行 bash（heredoc）塞进 arguments.command 时带裸换行，JSON 解析
   失败 → 调用被丢 → 模型以为「命令没执行」，反复重试。
3. 平台控制标记（``</agent>``）漏进正文。
"""
from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from webai2api.adapters import tool_bridge
from webai2api.adapters.chatglm.client import (
    EMPTY_TURN_NOTICE,
    ChatGlmWebClient,
    _looks_like_preamble,
)
from webai2api.adapters.chatglm.config import GlmConfig
from webai2api.tools.pipeline import clean_text

TOOLS = [{"type": "function", "function": {
    "name": "Bash", "description": "运行命令",
    "parameters": {"type": "object", "properties": {
        "command": {"type": "string"}}}}}]


# ── 1. 多行命令的 JSON 修复 ──────────────────────────────


def test_multiline_command_parses() -> None:
    cmd = "python - << 'EOF'\nprint('hi')\nEOF"
    text = (
        '<<<TOOL_CALL>>>{"name":"Bash","arguments":{"command":"'
        + cmd  # 裸换行：非法 JSON
        + '"}}'
    )
    calls = tool_bridge.parse_tool_calls(
        text, TOOLS, marker="<<<TOOL_CALL>>>", limit=1
    )
    assert len(calls) == 1
    assert json.loads(calls[0]["function"]["arguments"])["command"] == cmd


def test_multiline_command_with_trailing_comma() -> None:
    text = '<<<TOOL_CALL>>>{"name":"Bash","arguments":{"command":"a\nb",},}'
    calls = tool_bridge.parse_tool_calls(
        text, TOOLS, marker="<<<TOOL_CALL>>>", limit=1
    )
    assert len(calls) == 1
    assert json.loads(calls[0]["function"]["arguments"])["command"] == "a\nb"


def test_unescaped_quotes_in_command_parses() -> None:
    """GLM 把 bash 里的 "..." 原样塞进 JSON（实网 12:55 失败原样）。"""
    text = (
        '<<<TOOL_CALL>>>{"name":"Bash","arguments":{"command":'
        '"ls -la "/d/study/软件项目管理_彭顺顺/" && echo "ok""}}'
    )
    calls = tool_bridge.parse_tool_calls(
        text, TOOLS, marker="<<<TOOL_CALL>>>", limit=1
    )
    assert len(calls) == 1
    cmd = json.loads(calls[0]["function"]["arguments"])["command"]
    assert '"/d/study/软件项目管理_彭顺顺/"' in cmd
    assert '"ok"' in cmd


def test_unescaped_quotes_with_description_key_parses() -> None:
    text = (
        '<<<TOOL_CALL>>>{"name":"Bash","arguments":{"command":'
        '"ls -la "/d/x"","description":"list"}}'
    )
    calls = tool_bridge.parse_tool_calls(
        text, TOOLS, marker="<<<TOOL_CALL>>>", limit=1
    )
    assert len(calls) == 1
    args = json.loads(calls[0]["function"]["arguments"])
    assert args["command"] == 'ls -la "/d/x"'
    assert args["description"] == "list"


def test_has_tool_marker_guard() -> None:
    assert ChatGlmWebClient._has_tool_marker('<<<TOOL_CALL>>>{"name":"Bash"}')
    assert ChatGlmWebClient._has_tool_marker("<|DSML|tool_calls>")
    assert not ChatGlmWebClient._has_tool_marker("税务专用")


# ── 2. 平台控制标记 ──────────────────────────────────────


def test_agent_control_token_stripped() -> None:
    assert clean_text("chatglm", "</agent>") == ""
    assert clean_text("chatglm", "写完了</agent>") == "写完了"
    assert clean_text("chatglm", "a<|im_end|>b") == "ab"


def test_stray_trailing_brace_stripped() -> None:
    """调用 JSON 被剥掉后只剩空行 + } 的尾巴（实网见过）。"""
    assert clean_text("chatglm", "还没写完。\n\n}") == "还没写完。"
    # 没有空行分隔的正常代码闭合不动
    assert clean_text("chatglm", "int main() {\n}") == "int main() {\n}"


# ── 3. 空轮：思考不顶正文，催一次真实产出 ─────────────────


def _sse(events: list) -> bytes:
    return b"".join(
        f"data: {json.dumps(e, ensure_ascii=False)}\n\n".encode() for e in events
    ) + b"data: [DONE]\n\n"


def _sse_think(text: str = "我需要先看看文件") -> bytes:
    return _sse([
        {"conversation_id": "conv-empty",
         "parts": [{"logic_id": "t", "status": "finish",
                    "content": [{"type": "think", "think": text}]}]},
        {"status": "finish", "parts": []},
    ])


def _sse_call(name: str = "Bash", args: dict | None = None) -> bytes:
    return _sse([
        {"conversation_id": "conv-empty",
         "parts": [{"logic_id": "t", "status": "finish",
                    "content": [{"type": "tool_calls", "tool_calls": {
                        "id": "call_1", "name": name,
                        "arguments": args or {"command": "ls"}}}]}]},
        {"status": "finish", "parts": []},
    ])


def _sse_raw_text(text: str) -> bytes:
    return _sse([
        {"conversation_id": "conv-empty",
         "parts": [{"logic_id": "t", "status": "finish",
                    "content": [{"type": "text", "text": text}]}]},
        {"status": "finish", "parts": []},
    ])


class _Handler(BaseHTTPRequestHandler):
    captured: list = []
    replies: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        cls = type(self)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        if self.path.endswith("/user/refresh"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(
                {"code": 0, "result": {"access_token": "tok"}}).encode())
            return
        cls.captured.append(json.loads(raw or b"{}"))
        idx = min(len(cls.captured) - 1, len(cls.replies) - 1)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(cls.replies[idx])

    do_GET = do_POST


@pytest.fixture()
def server():
    _Handler.captured = []
    _Handler.replies = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _client(base: str) -> ChatGlmWebClient:
    return ChatGlmWebClient(
        GlmConfig(refresh_token="rt", base_url=base,
                  anti_rate_limit_enabled=False,
                  session_store_path="", egress="direct"),
        logging.getLogger("test.glm.guard"),
    )


def test_empty_turn_retries_and_recovers(server) -> None:
    """只想没调 → 自动催一次，拿到工具调用而不是把思考当回答。"""
    _Handler.replies = [_sse_think(), _sse_call()]
    out = _client(server).chat_completion({
        "model": "GLM-5.3-Flash", "tools": TOOLS,
        "messages": [{"role": "user", "content": "列一下目录"}],
    })
    choice = out["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "Bash"
    assert choice["message"]["content"] is None
    # 第一次上游返回空轮，催了一次
    assert len(_Handler.captured) == 2


def test_empty_turn_notice_when_retry_fails(server) -> None:
    """催了还是只想 → 给可读结论，不把英文思考当正文。"""
    _Handler.replies = [_sse_think(), _sse_think("还是只想")]
    out = _client(server).chat_completion({
        "model": "GLM-5.3-Flash", "tools": TOOLS,
        "messages": [{"role": "user", "content": "列一下目录"}],
    })
    msg = out["choices"][0]["message"]
    assert msg["content"] == EMPTY_TURN_NOTICE
    # 思考仍走 reasoning 通道，用户能看到，但不是「回答」
    assert "我需要先看看文件" in (msg.get("reasoning_content") or "")


def test_reasoning_still_promoted_without_tools(server) -> None:
    """纯聊天（无工具）保持旧行为：思考里就是答案时顶上来。"""
    _Handler.replies = [_sse_think("答案是 42")]
    out = _client(server).chat_completion({
        "model": "GLM-5.3-Flash",
        "messages": [{"role": "user", "content": "答案是多少"}],
    })
    msg = out["choices"][0]["message"]
    assert msg["content"] == "答案是 42"
    assert not msg.get("reasoning_content")


def test_unescaped_quote_call_recovers(server) -> None:
    """实网 12:55：Bash 命令里的 " 没转义 → 现在能解析成真实调用。"""
    raw = (
        '<<<TOOL_CALL>>>{"name":"Bash","arguments":{"command":'
        '"ls -la "/d/study/软件项目管理_彭顺顺/" && echo "ok""}}'
    )
    _Handler.replies = [_sse_raw_text(raw)]
    out = _client(server).chat_completion({
        "model": "GLM-5.3-Flash", "tools": TOOLS,
        "messages": [{"role": "user", "content": "列目录"}],
    })
    choice = out["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    cmd = json.loads(choice["message"]["tool_calls"][0]["function"]["arguments"])["command"]
    assert '"/d/study/软件项目管理_彭顺顺/"' in cmd


def test_broken_marker_fragment_not_delivered(server) -> None:
    """彻底坏掉的调用不能把剥离碎片（「税务专用」）当回答。"""
    broken = '<<<TOOL_CALL>>>{"name":"Bash","arguments":{"command":"ls -la "/d/x"'
    _Handler.replies = [_sse_raw_text(broken), _sse_raw_text(broken)]
    out = _client(server).chat_completion({
        "model": "GLM-5.3-Flash", "tools": TOOLS,
        "messages": [{"role": "user", "content": "列目录"}],
    })
    msg = out["choices"][0]["message"]
    assert msg["content"] == EMPTY_TURN_NOTICE


# ── 4. 「只说要做什么」的计划性正文 ─────────────────────


def test_looks_like_preamble_examples() -> None:
    assert _looks_like_preamble(
        "好的，马上继续。先把目录域、表题和页脚的写法取出来，然后直接生成文档。"
    )
    assert _looks_like_preamble(
        "版式参数全部到手。再确认目录域、表题段落和页脚页码的写法，然后开始生成。"
    )
    assert _looks_like_preamble("Let me list the directory.")
    assert not _looks_like_preamble("报告已生成，共 19 页，请查收。")
    assert not _looks_like_preamble("```python\nprint('hi')\n```")
    assert not _looks_like_preamble("嗯" + "很长的说明" * 60)


def _sse_think_with_platform_finish(text: str = "完整答案在思考里") -> bytes:
    """GLM-5.3-Flash 实网：答案只在 think，同时平台下发内置 finish 完成信号。"""
    return _sse([
        {"conversation_id": "conv-think-finish",
         "parts": [{"logic_id": "t", "status": "finish",
                    "content": [{"type": "think", "think": text}]}]},
        {"status": "finish",
         "parts": [{"logic_id": "f", "status": "finish",
                    "content": [{"type": "tool_calls", "tool_calls": {
                        "id": "finish_1", "name": "finish", "arguments": {}}}]}]},
    ])


def test_platform_finish_is_benign_not_dropped() -> None:
    from webai2api.adapters.chatglm.client import _GlmParts

    acc = _GlmParts(allowed_tools={"Bash"})
    acc.consume([{"logic_id": "f", "status": "finish", "content": [
        {"type": "tool_calls", "tool_calls": {
            "id": "finish_1", "name": "finish", "arguments": {}}}
    ]}])
    assert acc.tool_calls == []
    assert acc.dropped_names == []
    assert acc.platform_finish is True


def test_platform_finish_with_think_only_answer_promotes_without_extra_retry(server) -> None:
    """原生 finish 不算错误工具：不重试；正文空、答案在思考时换位成 content。"""
    _Handler.replies = [_sse_think_with_platform_finish("42 与 43")]
    out = _client(server).chat_completion({
        "model": "GLM-5.3-Flash", "tools": TOOLS,
        "messages": [{"role": "user", "content": "只回答两个连续整数"}],
    })
    assert len(_Handler.captured) == 1, "平台 finish 不应触发清单外工具重试"
    choice = out["choices"][0]
    assert choice["finish_reason"] == "stop"
    assert choice["message"]["content"] == "42 与 43"
    assert not choice["message"].get("reasoning_content")


def test_platform_finish_with_think_only_answer_streams_promoted_content(server) -> None:
    _Handler.replies = [_sse_think_with_platform_finish("流式完整答案")]
    chunks = list(_client(server).stream_chat_completion({
        "model": "GLM-5.3-Flash", "tools": TOOLS,
        "messages": [{"role": "user", "content": "给个答案"}],
    }))
    assert len(_Handler.captured) == 1, "平台 finish 不应触发清单外工具重试"
    reason = ""
    content = ""
    finishes = []
    for raw in chunks:
        if not raw.startswith("data: {"):
            continue
        obj = json.loads(raw[6:].strip())
        delta = obj["choices"][0]["delta"]
        if delta.get("reasoning_content"):
            reason += delta["reasoning_content"]
        if delta.get("content"):
            content += delta["content"]
        if obj["choices"][0].get("finish_reason"):
            finishes.append(obj["choices"][0]["finish_reason"])
    assert reason == "流式完整答案"
    assert content == "流式完整答案"
    assert finishes[-1] == "stop"


def test_glm_prompt_uses_dsml_not_json_marker() -> None:
    """主协议是 DSML（CDATA 免转义），不再让模型手写 JSON。"""
    from webai2api.tools.pipeline import inject_text

    text = inject_text("chatglm", TOOLS)
    assert "<|DSML|tool_calls>" in text
    assert "<![CDATA[" in text
    assert "<<<TOOL_CALL>>>" not in text


def test_preamble_retries_and_recovers(server) -> None:
    """「好的，马上继续」→ 自动催一次，拿到真实工具调用。"""
    _Handler.replies = [
        _sse_raw_text("好的，马上继续。先看目录，然后生成文档。"),
        _sse_call(),
    ]
    out = _client(server).chat_completion({
        "model": "GLM-5.3-Flash", "tools": TOOLS,
        "messages": [{"role": "user", "content": "做个文档"}],
    })
    choice = out["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "Bash"
    assert len(_Handler.captured) == 2


def test_final_answer_not_retried(server) -> None:
    _Handler.replies = [_sse_raw_text("报告已生成，共 19 页，请查收。")]
    out = _client(server).chat_completion({
        "model": "GLM-5.3-Flash", "tools": TOOLS,
        "messages": [{"role": "user", "content": "完成了吗"}],
    })
    assert out["choices"][0]["message"]["content"] == "报告已生成，共 19 页，请查收。"
    assert len(_Handler.captured) == 1
