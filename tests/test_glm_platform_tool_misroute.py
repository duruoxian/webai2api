"""GLM 平台原生工具误触的防线（2026-12-04 实网复盘）。

复现：客户端只声明 12 个工具（Bash/Read/Write…），模型却在会话里反复
调用智谱清言平台自带的 ``edit_image`` / ``execute_sandbox_code``——它们
不在声明清单里，被白名单静默丢弃；模型看到「调用过、没结果」，思考里
连续道歉重试，白烧 token 还挤占工具调用额度。

四层防线（本文件逐层锁定）：

1. 注入提示点名平台工具不可用、工具名必须逐字照抄；
2. 每轮增量前用一行工具名清单锚定（有状态会话只在首轮注入清单）；
3. 被挡掉的原生调用记下来，下一轮回一条 ``[系统纠正]``；
4. 正文里写了清单外名字 → 带纠正提示重试一次。
"""
from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from webai2api.adapters import tool_bridge
from webai2api.adapters.chatglm.client import (
    TOOL_INSTRUCTION,
    ChatGlmWebClient,
    _GlmParts,
    _collapse_cached_text,
    _turn_reminder,
)
from webai2api.adapters.chatglm.config import GlmConfig

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "Bash",
            "description": "运行命令",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Read",
            "description": "读文件",
            "parameters": {
                "type": "object",
                "properties": {"file_path": {"type": "string"}},
            },
        },
    },
]


def _client() -> ChatGlmWebClient:
    return ChatGlmWebClient(GlmConfig(refresh_token="t"), logging.getLogger("test.glm"))


# ── 1. 清单外工具名识别 ──────────────────────────────────


def test_stray_names_marker() -> None:
    text = '<<<TOOL_CALL>>>{"name":"edit_image","arguments":{}}'
    assert tool_bridge.stray_call_names(
        text, TOOLS, marker="<<<TOOL_CALL>>>"
    ) == ["edit_image"]


def test_stray_names_tag() -> None:
    text = '<tool_call>{"name":"execute_sandbox_code","arguments":{}}</tool_call>'
    assert tool_bridge.stray_call_names(text, TOOLS, tag="tool_call") == [
        "execute_sandbox_code"
    ]


def test_stray_names_dsml() -> None:
    text = (
        "<|DSML|tool_calls>\n"
        '  <|DSML|invoke name="edit_image">\n'
        '    <|DSML|parameter name="prompt"><![CDATA[x]]></|DSML|parameter>\n'
        "  </|DSML|invoke>\n"
        "</|DSML|tool_calls>"
    )
    assert tool_bridge.stray_call_names(text, TOOLS, dsml=True) == ["edit_image"]


def test_stray_names_ignores_declared_and_normalizes() -> None:
    ok = '<<<TOOL_CALL>>>{"name":"Bash","arguments":{"command":"ls"}}'
    assert tool_bridge.stray_call_names(ok, TOOLS, marker="<<<TOOL_CALL>>>") == []
    # 大小写/-/_ 漂移能归一命中，不算错名
    drift = '<<<TOOL_CALL>>>{"name":"bash","arguments":{"command":"ls"}}'
    assert tool_bridge.stray_call_names(drift, TOOLS, marker="<<<TOOL_CALL>>>") == []


def test_stray_nudge_names_both_sides() -> None:
    hint = tool_bridge.stray_nudge(["edit_image"], TOOLS, marker="<<<TOOL_CALL>>>")
    assert "edit_image" in hint
    assert "Bash" in hint and "Read" in hint  # 可用清单
    assert "execute_sandbox_code" in hint  # 点名平台工具一律不可用
    assert "<<<TOOL_CALL>>>" in hint  # 格式示例


# ── 2. 原生调用被挡要留痕 ────────────────────────────────


def _native_part(name: str) -> dict:
    return {
        "logic_id": "t",
        "status": "finish",
        "content": [
            {
                "type": "tool_calls",
                "tool_calls": {"id": "c1", "name": name, "arguments": {}},
            }
        ],
    }


def test_glm_parts_records_dropped_native_name() -> None:
    acc = _GlmParts(allowed_tools={"Bash"})
    acc.consume([_native_part("edit_image")])
    assert acc.tool_calls == []
    assert acc.dropped_names == ["edit_image"]


def test_glm_parts_keeps_declared_native_call() -> None:
    acc = _GlmParts(allowed_tools={"Bash"})
    acc.consume([_native_part("Bash")])
    assert len(acc.tool_calls) == 1
    assert acc.dropped_names == []


# ── 3. 每轮工具名锚定 ────────────────────────────────────


def test_turn_reminder_lists_tools_and_forbids_platform_tools() -> None:
    line = _turn_reminder(TOOLS)
    assert line.startswith("[系统]")
    assert "Bash" in line and "Read" in line
    assert "edit_image" in line and "execute_sandbox_code" in line
    assert _turn_reminder([]) == ""


def test_collapse_cached_text_prepends_reminder() -> None:
    msgs = [
        {"role": "assistant", "content": "x"},
        {"role": "user", "content": "继续"},
    ]
    out = _collapse_cached_text("增量", msgs, TOOLS)
    assert out.startswith("[系统] 本轮可用工具")
    assert out.endswith("增量")
    # 不传 tools 保持旧行为（既有测试依赖）
    assert _collapse_cached_text("增量", msgs) == "增量"


def test_tool_instruction_forbids_platform_tools() -> None:
    assert "edit_image" in TOOL_INSTRUCTION
    assert "execute_sandbox_code" in TOOL_INSTRUCTION
    assert "不可用、禁止调用" in TOOL_INSTRUCTION


# ── 4. 纠正回执与指纹隔离 ────────────────────────────────


def test_dropped_note_roundtrip() -> None:
    c = _client()
    c._remember_dropped("conv-1", ["edit_image"])
    note = c._take_dropped("conv-1")
    assert "edit_image" in note and "未执行" in note
    assert c._take_dropped("conv-1") == ""  # 只回执一次
    assert c._take_dropped("conv-x") == ""


def test_dropped_notes_bounded() -> None:
    c = _client()
    for i in range(12):
        c._remember_dropped(f"conv-{i}", ["edit_image"])
    assert len(c._dropped_notes) <= 8


def test_tool_salt_changes_with_tool_list() -> None:
    a = ChatGlmWebClient._tool_salt(TOOLS)
    b = ChatGlmWebClient._tool_salt(TOOLS[:1])
    assert a != b
    assert a.startswith("glm|")


def test_conv_key_changes_when_tool_list_changes() -> None:
    c = _client()
    msgs = [{"role": "user", "content": "hi"}]
    k1 = c._conv_key({"model": "GLM-5.3", "messages": msgs, "tools": TOOLS})
    k2 = c._conv_key({"model": "GLM-5.3", "messages": msgs, "tools": TOOLS[:1]})
    k3 = c._conv_key({"model": "GLM-5.3", "messages": msgs, "tools": TOOLS})
    assert k1 != k2  # 工具清单变了 → 换新上游会话、重新注入
    assert k1 == k3


def test_conv_fingerprint_salt_separates_prompt_versions() -> None:
    msgs = [{"role": "user", "content": "hi"}]
    base = tool_bridge.conv_fingerprint(msgs, "m", "k")
    assert base == tool_bridge.conv_fingerprint(msgs, "m", "k")
    assert base != tool_bridge.conv_fingerprint(msgs, "m", "k", "v2")


def test_native_dropped_call_is_json_serializable_for_logs() -> None:
    """回归护栏：dropped_names 只收字符串，别把上游 dict 带进来。"""
    acc = _GlmParts(allowed_tools={"Bash"})
    acc.consume([_native_part("execute_sandbox_code")])
    assert json.dumps(acc.dropped_names, ensure_ascii=False)


# ── 5. 端到端：原生误触 → 下一轮增量带回执与锚定 ──────────


def _sse(events: list) -> bytes:
    return b"".join(
        f"data: {json.dumps(e, ensure_ascii=False)}\n\n".encode() for e in events
    ) + b"data: [DONE]\n\n"


def _sse_misroute() -> bytes:
    """上游：正文 + 平台原生 edit_image 调用（不在声明清单里）。"""
    return _sse(
        [
            {
                "conversation_id": "conv-misroute",
                "parts": [
                    {
                        "logic_id": "a",
                        "status": "init",
                        "content": [{"type": "text", "text": "我先看看这张图。"}],
                    }
                ],
            },
            {
                "status": "finish",
                "parts": [
                    {
                        "logic_id": "t",
                        "status": "finish",
                        "content": [
                            {
                                "type": "tool_calls",
                                "tool_calls": {
                                    "id": "call_img",
                                    "name": "edit_image",
                                    "arguments": {"prompt": "x"},
                                },
                            }
                        ],
                    }
                ],
            },
        ]
    )


def _sse_text() -> bytes:
    return _sse(
        [
            {
                "conversation_id": "conv-misroute",
                "parts": [
                    {
                        "logic_id": "b",
                        "status": "finish",
                        "content": [{"type": "text", "text": "继续处理。"}],
                    }
                ],
            },
            {"status": "finish", "parts": []},
        ]
    )


class _MisrouteHandler(BaseHTTPRequestHandler):
    captured: list = []
    calls = 0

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
            self.wfile.write(
                json.dumps({"code": 0, "result": {"access_token": "tok"}}).encode()
            )
            return
        cls.captured.append(json.loads(raw or b"{}"))
        cls.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(_sse_misroute() if cls.calls == 1 else _sse_text())

    do_GET = do_POST


@pytest.fixture()
def misroute_server():
    _MisrouteHandler.captured = []
    _MisrouteHandler.calls = 0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _MisrouteHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_misrouted_native_call_feeds_back_in_turn(misroute_server) -> None:
    """平台原生调用被挡 → 同一轮带纠正提示重试，不把死轮留到下一轮。"""
    c = ChatGlmWebClient(
        GlmConfig(
            refresh_token="rt",
            base_url=misroute_server,
            anti_rate_limit_enabled=False,
            session_store_path="",
            egress="direct",
        ),
        logging.getLogger("test.glm.misroute"),
    )
    first = [{"role": "user", "content": "看看这张图"}]
    out = c.chat_completion({"model": "GLM-5.3-Flash", "tools": TOOLS, "messages": first})
    # 第一次上游调用被挡，自愈重试一次拿到正文
    assert _MisrouteHandler.calls == 2
    assert out["choices"][0]["finish_reason"] == "stop"
    assert "继续处理" in (out["choices"][0]["message"]["content"] or "")
    # 重试请求里带着 [系统纠正] 回执
    retry_body = _MisrouteHandler.captured[1]
    retry_content = retry_body["messages"][0]["content"][0]["text"]
    assert "[系统纠正]" in retry_content and "edit_image" in retry_content

    text = out["choices"][0]["message"]["content"]
    second = first + [
        {"role": "assistant", "content": text},
        {"role": "user", "content": "继续"},
    ]
    c.chat_completion({"model": "GLM-5.3-Flash", "tools": TOOLS, "messages": second})

    body = _MisrouteHandler.captured[-1]
    content = body["messages"][0]["content"][0]["text"]
    assert "[系统] 本轮可用工具" in content and "Bash" in content

