"""kimi / qwen 与 deepseek/GLM 修复对齐的回归（2026-10-29）。

- 用量口径：completion 必须计入思考（此前只算正文导致低估）。
- P0 空响应重试：正文/思考/调用全空且正常结束 → 弃上游会话重跑一次。
- P0 思考双通道：正文可见输出为空时才扫 reasoning 里的完整调用块
  （收紧版——草稿调用绝不提取）。
- P1 续写接缝剪除：SeamTrimmer 上移 tool_bridge 三家共用。
- P1 解析失败可观测性：扣住标记却解析不出调用时留带片段的 warning。
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from webai2api.adapters.kimi.client import KimiWebClient, _estimate_tokens, _tools_protocol
from webai2api.adapters.qwen.client import QwenWebClient
from webai2api.adapters.tool_bridge import SeamTrimmer

KIMI_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "write",
            "description": "写文件",
            "parameters": {
                "type": "object",
                "properties": {
                    "filePath": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["filePath", "content"],
            },
        },
    }
]

KIMI_DSML_CALL = (
    "<|DSML|tool_calls>\n"
    '  <|DSML|invoke name="write">\n'
    '    <|DSML|parameter name="filePath"><![CDATA[t.txt]]></|DSML|parameter>\n'
    '    <|DSML|parameter name="content"><![CDATA[hi]]></|DSML|parameter>\n'
    "  </|DSML|invoke>\n"
    "</|DSML|tool_calls>\n"
)

QWEN_TOOLS = KIMI_TOOLS
QWEN_TOOL_CALL = (
    '<tool_call>{"name": "write", "arguments": '
    '{"filePath": "t.txt", "content": "hi"}}</tool_call>'
)


def _done(text: str, reasoning: str = "", chat_id: str = "c1", finish=True):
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


def _kimi(script):
    """script: 每次 _stream_events 调用返回一组事件（可迭代的可迭代）。"""
    c = KimiWebClient.__new__(KimiWebClient)
    c.config = SimpleNamespace(
        default_model="kimi-k2.6",
        legacy_reasoning_in_content=False,
        session_cache_enabled=True,
        delete_conversation=False,
    )
    c.logger = logging.getLogger("test.kimi.parity")
    c._conv_cache = _RecorderCache()
    it = iter(script)

    def _events(payload):
        return iter(next(it))

    c._stream_events = _events
    return c


def _qwen(script):
    c = QwenWebClient.__new__(QwenWebClient)
    c.config = SimpleNamespace(
        default_model="qwen3.8-max",
        legacy_reasoning_in_content=False,
        session_cache_enabled=True,
    )
    c.logger = logging.getLogger("test.qwen.parity")
    c._conv_cache = _RecorderCache()
    it = iter(script)

    def _events(payload):
        return iter(next(it))

    c._stream_events = _events
    return c


def _payload(**extra):
    base = {
        "model": "m",
        "messages": [{"role": "user", "content": "hi"}],
    }
    base.update(extra)
    return base


def _parse_stream(chunks):
    out = []
    for sse in chunks:
        sse = sse.strip()
        if sse.startswith("data: ") and sse != "data: [DONE]":
            out.append(json.loads(sse[6:]))
    return out


# ── 用量口径 ─────────────────────────────────────────────────────


def test_kimi_usage_counts_reasoning():
    c = _kimi([[_done("a" * 400, "思" * 300)]])  # 100 + 200 token
    out = c.chat_completion(_payload())
    u = out["usage"]
    assert u["completion_tokens"] == 100 + 200


def test_qwen_usage_counts_reasoning():
    c = _qwen([[_done("a" * 400, "思" * 300)]])
    out = c.chat_completion(_payload())
    u = out["usage"]
    assert u["completion_tokens"] == 100 + 200


def test_kimi_stream_usage_chunk_counts_reasoning():
    c = _kimi([[
        {"text": "a" * 400, "reasoning": "思" * 300, "chat_id": "c1"},
        _done("a" * 400, "思" * 300),
    ]])
    chunks = _parse_stream(list(c.stream_chat_completion(_payload())))
    usage = [x.get("usage") for x in chunks if x.get("usage")]
    assert usage and usage[-1]["completion_tokens"] == 100 + 200


# ── P0 思考双通道 ────────────────────────────────────────────────


def test_kimi_tool_call_hidden_in_reasoning_extracted():
    c = _kimi([[_done("", f"先想一下。\n{KIMI_DSML_CALL}")]])
    out = c.chat_completion(_payload(tools=KIMI_TOOLS))
    msg = out["choices"][0]["message"]
    assert msg["tool_calls"][0]["function"]["name"] == "write"
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {
        "filePath": "t.txt",
        "content": "hi",
    }
    assert "DSML" not in (msg.get("reasoning_content") or ""), "块应从思考中剥除"


def test_kimi_stream_tool_call_hidden_in_reasoning_extracted():
    c = _kimi([[
        {"text": "", "reasoning": f"想一想\n{KIMI_DSML_CALL}", "chat_id": "c1"},
        _done("", f"想一想\n{KIMI_DSML_CALL}"),
    ]])
    chunks = _parse_stream(list(c.stream_chat_completion(_payload(tools=KIMI_TOOLS))))
    calls = []
    for x in chunks:
        for t in (x["choices"][0].get("delta") or {}).get("tool_calls") or []:
            calls.append(t["function"]["name"])
    assert calls == ["write"]


def test_qwen_tool_call_hidden_in_reasoning_extracted():
    c = _qwen([[_done("", f"想一想。\n{QWEN_TOOL_CALL}")]])
    out = c.chat_completion(_payload(tools=QWEN_TOOLS))
    msg = out["choices"][0]["message"]
    assert msg["tool_calls"][0]["function"]["name"] == "write"
    assert "<tool_call>" not in (msg.get("reasoning_content") or "")


def test_kimi_reasoning_without_complete_block_still_promoted():
    """思考里没有完整调用块 → 纯聊天仍走空正文兜底；工具轮禁止顶成正文
    （W-SPI-2：allow_promote=not tools，思考留在 reasoning_content）。"""
    # 纯聊天（无工具）：思考就是答案时照常顶上正文
    c = _kimi([[_done("", "答案就在思考里")]])
    out = c.chat_completion(_payload())
    msg = out["choices"][0]["message"]
    assert msg["content"] == "答案就在思考里"
    assert not msg.get("tool_calls")

    # 工具轮：只想没调 → 思考不顶正文，仍走 reasoning_content
    c2 = _kimi([[_done("", "答案就在思考里")]])
    out2 = c2.chat_completion(_payload(tools=KIMI_TOOLS))
    msg2 = out2["choices"][0]["message"]
    assert (msg2.get("content") or "") == ""
    assert msg2.get("reasoning_content") == "答案就在思考里"
    assert not msg2.get("tool_calls")


# ── P0 空响应重试 ────────────────────────────────────────────────


def test_kimi_empty_response_retried_with_fresh_session():
    c = _kimi([
        [_done("", "", chat_id="c1")],
        [_done("重试后的答案", chat_id="c2")],
    ])
    out = c.chat_completion(_payload())
    assert out["choices"][0]["message"]["content"] == "重试后的答案"
    assert c._conv_cache.deleted == ["c1"], "应作废第一次的空会话"


def test_kimi_stream_empty_response_retried():
    c = _kimi([
        [_done("", "", chat_id="c1")],
        [_done("流式重试答案", chat_id="c2")],
    ])
    chunks = _parse_stream(list(c.stream_chat_completion(_payload())))
    content = "".join(
        x["choices"][0]["delta"].get("content", "") for x in chunks if x.get("choices")
    )
    assert content == "流式重试答案"
    assert c._conv_cache.deleted == ["c1"]


def test_kimi_empty_both_rounds_returns_empty():
    c = _kimi([
        [_done("", "", chat_id="c1")],
        [_done("", "", chat_id="c2")],
    ])
    out = c.chat_completion(_payload())
    assert out["choices"][0]["message"]["content"] == ""
    assert c._conv_cache.deleted == ["c1"]  # 只重试一次


def _kimi_output(events):
    c = _kimi([events, [_done("unexpected retry")]])
    chunks = list(c.stream_chat_completion(_payload(tools=KIMI_TOOLS)))
    rows = _parse_stream(chunks)
    choices = [ch for row in rows for ch in row.get("choices", [])]
    deltas = [ch["delta"] for ch in choices]
    assert not c._conv_cache.deleted
    assert chunks.count("data: [DONE]\n\n") == 1
    return SimpleNamespace(
        content="".join(d.get("content", "") for d in deltas),
        reasoning="".join(d.get("reasoning_content", "") for d in deltas),
        calls=[call for d in deltas for call in d.get("tool_calls", [])],
        finish=[ch["finish_reason"] for ch in choices if ch.get("finish_reason")],
        errors=[row["error"] for row in rows if "error" in row],
        deltas=deltas,
    )


@pytest.mark.parametrize("text", ["好", "已完成。", "Heading\n## " + "x" * 14, "第一段\n\n第二段"])
@pytest.mark.parametrize("done", [False, True])
def test_kimi_pending_text_is_part_of_the_reply(text, done):
    output = _kimi_output([_done(text, finish=done)])
    assert output.content == text
    assert output.finish == ["stop" if done else "length"]
    assert not output.errors and not output.calls


@pytest.mark.parametrize("first", [
    "已写入文件，下一步需要核实第二个文件是否存在。",
    "[报告](a.md) 已生成。", "2 < 3，已经确认。", "| 文 | 字 |\n", "a > b",
    "x<y", "A < B", '{"result":"done"}', '[{"name":"report.md"}]',
])
def test_kimi_thought_must_not_split_a_preceding_sentence(first):
    output = _kimi_output([{"text": first, "reasoning": ""},
                           {"text": first, "reasoning": "核对结果"},
                           _done(first + "现在汇报。", "核对结果")])
    split = next(i for i, d in enumerate(output.deltas) if d.get("reasoning_content"))
    assert "".join(d.get("content", "") for d in output.deltas[:split]) == first
    assert output.content == first + "现在汇报。"


def test_kimi_link_and_table_are_not_delayed_or_dropped_by_tool_call():
    first = "[报告](a.md) 已生成。"
    thought = "| 文 | 字 |"
    output = _kimi_output([{"text": first[:1], "reasoning": ""},
                           {"text": first, "reasoning": ""},
                           {"text": first, "reasoning": thought},
                           _done(first + "现在汇报。" + KIMI_DSML_CALL, thought)])
    assert output.content == first + "现在汇报。"
    assert output.reasoning == thought and len(output.calls) == 1
    idx = next(i for i, d in enumerate(output.deltas) if d.get("reasoning_content"))
    assert "".join(d.get("content", "") for d in output.deltas[:idx]) == first


@pytest.mark.parametrize("prefix", ['{"result":"done"}', '[{"name":"report.md"}]', "x<y"])
def test_kimi_preserves_text_before_thought_and_marked_call(prefix):
    thought = "核对文件"
    end = _done(prefix + KIMI_DSML_CALL, thought)
    output = _kimi_output([{"text": prefix[:n], "reasoning": ""} for n in range(1, len(prefix) + 1)]
                          + [{"text": prefix, "reasoning": thought}, end])
    idx = next(i for i, d in enumerate(output.deltas) if d.get("reasoning_content"))
    assert "".join(d.get("content", "") for d in output.deltas[:idx]) == prefix
    assert output.content == prefix and len(output.calls) == 1
    msg = _kimi([[end]]).chat_completion(_payload(tools=KIMI_TOOLS))["choices"][0]["message"]
    assert msg["content"] == prefix and len(msg["tool_calls"]) == 1


@pytest.mark.parametrize("marker", ["<<<TOOL_CALL>>>", "<<TOOL_CALL>>", "<TOOL_CALL>"])
def test_kimi_stream_holds_only_real_split_markers(marker):
    raw = "x<y" + marker + "\n" + KIMI_DSML_CALL
    events = [{"text": raw[:n], "reasoning": ""} for n in range(1, len(raw))]
    output = _kimi_output(events + [_done(raw)])
    assert output.content == "x<y" and len(output.calls) == 1


def test_kimi_split_bare_call_array_keeps_arguments_out_of_text():
    raw = '[{"name":"write","arguments":{"filePath":"t","content":"x<y"}}]'
    output = _kimi_output([{"text": raw[:n], "reasoning": ""} for n in range(1, len(raw))]
                          + [_done(raw)])
    assert not output.content and len(output.calls) == 1
    msg = _kimi([[_done(raw)]]).chat_completion(_payload(tools=KIMI_TOOLS))["choices"][0]["message"]
    assert not msg["content"] and len(msg["tool_calls"]) == 1


def test_kimi_rebuilds_history_only_when_the_remote_conversation_is_missing():
    c = _kimi([])
    c.config.default_effort = ""
    c.config.search_enabled = False
    messages = [
        {"role": "system", "content": "系统约定"},
        {"role": "user", "content": "写一份简报"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c", "function": {"name": "write", "arguments": '{"content":"old-args"}'}}]},
        {"role": "tool", "tool_call_id": "c", "content": "文件保存成功"},
        {"role": "assistant", "content": "简报已写好", "reasoning_content": "private-thought"},
        {"role": "user", "content": "继续"},
    ]

    def body(chat_id, msgs):
        req = c._body(_payload(tools=KIMI_TOOLS, messages=msgs), chat_id=chat_id)
        return req["message"]["blocks"][0]["text"]["content"]

    assert body("live", messages) == "继续"
    fresh = body("", messages)
    for part in ["系统约定", "写一份简报", "文件保存成功", "简报已写好"]:
        assert fresh.count(part) == 1
    assert fresh.endswith("继续") and "private-thought" not in fresh and "old-args" not in fresh
    assert fresh.count(_tools_protocol(KIMI_TOOLS)) == 1
    assert body("", messages[:4]).count("文件保存成功") == 1
    messages[3]["content"] = "x" * 150000
    long_body = body("", messages)
    assert len(long_body) < 60000 and "写一份简报" in long_body and long_body.endswith("继续")


def test_kimi_required_stream_filters_tool_markup_from_thoughts():
    c = _kimi([[_done(KIMI_DSML_CALL, "检查。" + KIMI_DSML_CALL)]])
    chunks = list(c.stream_chat_completion(_payload(tools=KIMI_TOOLS, tool_choice="required")))
    assert "DSML" not in "".join(chunks)
    assert "检查。" in "".join(chunks)
    assert any(ch["delta"].get("tool_calls") for r in _parse_stream(chunks) for ch in r["choices"])


def test_kimi_thought_tool_usage_both_modes():
    event = _done("", KIMI_DSML_CALL)
    payload = _payload(tools=KIMI_TOOLS)
    response = _kimi([[event]]).chat_completion(payload)
    stream = _parse_stream(_kimi([[event]]).stream_chat_completion(payload))
    assert response["usage"]["completion_tokens"] > 0
    assert response["usage"] == next(r["usage"] for r in stream if "usage" in r)


def test_kimi_json_example_in_prose_is_not_executed():
    code = json.dumps({"name": "write", "arguments": {"filePath": "t.txt", "content": "hi"}})
    example = f"示例代码\n```json\n{code}\n```"
    output = _kimi_output([_done(example)])
    assert output.content == example and not output.calls and output.finish == ["stop"]
    msg = _kimi([[_done(example)]]).chat_completion(_payload(tools=KIMI_TOOLS))["choices"][0]["message"]
    assert msg["content"] == example and not msg.get("tool_calls")


def test_kimi_complete_short_text_takes_priority_over_draft_call():
    output = _kimi_output([_done("不要操作。", "draft " + KIMI_DSML_CALL)])
    assert output.content == "不要操作。" and output.finish == ["stop"]
    assert not output.calls and "DSML" not in output.reasoning


@pytest.mark.parametrize("draft,done", [
    (KIMI_DSML_CALL.split("</|DSML|tool_calls>")[0], True),
    (KIMI_DSML_CALL, False),
    (KIMI_DSML_CALL.replace(KIMI_DSML_CALL.splitlines()[3], ""), True),
])
def test_kimi_incomplete_reasoning_is_not_a_tool_request(draft, done):
    event = _done("", "draft " + draft, finish=done)
    output = _kimi_output([event])
    assert not output.calls and not output.content and not output.finish
    assert output.errors[0]["reason"] == "empty_response"
    assert "DSML" not in output.reasoning
    msg = _kimi([[event]]).chat_completion(_payload(tools=KIMI_TOOLS))["choices"][0]["message"]
    assert not msg.get("tool_calls") and not msg.get("content")


def test_kimi_split_tool_markup_is_not_visible_in_reasoning_or_reply():
    raw = "draft " + KIMI_DSML_CALL
    events = [{"text": "", "reasoning": raw[:i]} for i in range(1, len(raw))]
    output = _kimi_output(events + [_done("", raw)])
    assert output.reasoning.strip() == "draft" and not output.content
    assert len(output.calls) == 1 and output.finish == ["tool_calls"]


def test_kimi_bare_call_is_not_also_sent_as_content():
    raw = json.dumps({"name": "write", "arguments": {"filePath": "t.txt", "content": "hi"}})
    output = _kimi_output([{"text": raw[:25], "reasoning": ""}, _done(raw)])
    assert not output.content and len(output.calls) == 1
    assert output.finish == ["tool_calls"]


def test_qwen_prose_mention_of_tool_call_tag_keeps_full_answer_stream():
    """截图回归：模型正文里写 `<tool_call>` 示例时，流式回答不再从该处截断。"""
    answer = (
        "重要说明：\n1. 我运行在您的本地 Windows 电脑上，所有文件操作都会直接"
        "作用于真实本地路径。\n2. 当需要执行操作时，我会严格按照 `<tool_call>` "
        "的格式调用清单中的工具，并在任务完成后给出完整结论。"
    )
    c = _qwen([[{"text": answer, "reasoning": "", "chat_id": "q-prose"}, _done(answer, chat_id="q-prose")]])
    chunks = _parse_stream(list(c.stream_chat_completion(_payload(tools=QWEN_TOOLS))))
    content = "".join(
        x["choices"][0]["delta"].get("content", "") for x in chunks if x.get("choices")
    )
    assert "格式调用清单中的工具" in content
    assert "任务完成后给出完整结论" in content


def test_qwen_prose_mention_of_tool_call_tag_keeps_full_answer_nonstream():
    answer = "严格按照 `<tool_call>` 的格式调用工具，然后输出完整结果。"
    c = _qwen([[_done(answer, chat_id="q-prose2")]])
    out = c.chat_completion(_payload(tools=QWEN_TOOLS))
    content = out["choices"][0]["message"]["content"] or ""
    assert "然后输出完整结果" in content


def test_qwen_empty_response_retried_with_fresh_session():
    c = _qwen([
        [_done("", "", chat_id="q1")],
        [_done("qwen 重试答案", chat_id="q2")],
    ])
    out = c.chat_completion(_payload())
    assert out["choices"][0]["message"]["content"] == "qwen 重试答案"
    assert c._conv_cache.deleted == ["q1"]


# ── P1 解析失败可观测性 ──────────────────────────────────────────


def test_kimi_parse_failure_logs_warning(caplog):
    bad = "<|DSML|tool_calls>\n  <|DSML|invoke name=\"not_a_tool\">\n  </|DSML|invoke>\n</|DSML|tool_calls>\n"
    # 两轮同样的事件：第一轮解析失败会触发空响应重试（可见输出为空）
    c = _kimi([[_done(bad)], [_done(bad)]])
    with caplog.at_level(logging.WARNING, logger="test.kimi.parity"):
        list(c.stream_chat_completion(_payload(tools=KIMI_TOOLS)))
    assert any("未解析成调用" in r.message for r in caplog.records)


# ── P1 SeamTrimmer（共用版）──────────────────────────────────────


def test_seam_trimmer_committed_tracks_passed_text():
    t = SeamTrimmer("……答案是2。")
    assert t.feed("答案是2。") == ""
    assert t.committed == ""
    assert t.feed("，因为1+1=2") == "，因为1+1=2"
    assert t.committed == "，因为1+1=2"


def test_seam_trimmer_pure_repeat_commit_stays_empty():
    t = SeamTrimmer("断点前最后一句。")
    assert t.feed("断点前最后一句。") == ""
    assert t.finish() == ""
    assert t.committed == ""


# ── 防呆：估算函数 sanity ────────────────────────────────────────


def test_estimate_tokens_sanity():
    assert _estimate_tokens("") == 0
    assert _estimate_tokens("a" * 400) == 100
