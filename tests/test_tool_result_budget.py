"""工具结果预算（上下文保护）与必填参数自愈。"""
from __future__ import annotations

import json

import pytest

from webai2api.adapters import tool_bridge
from webai2api.tools.pipeline import ToolPipeline
from webai2api.tools.profile import BUILTIN_PROFILES, ToolProfile, validate_profile

TOOLS = [{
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
            "required": ["filePath"],
        },
    },
}]


# ── B1: 结果预算 ──
def test_budget_noop_under_limit():
    assert tool_bridge.budget_text("短内容", 1000) == "短内容"
    assert tool_bridge.budget_text("短内容", 0) == "短内容"


def test_budget_keeps_head_tail_and_reports_size():
    body = "A" * 5000 + "B" * 5000
    out = tool_bridge.budget_text(body, 1000)
    assert len(out) < len(body)
    assert out.startswith("A")
    assert out.endswith("B")
    assert "原文 10000 字符" in out
    assert "重新读取" in out


def test_budget_tiny_limit_uses_short_marker():
    out = tool_bridge.budget_text("x" * 1000, 100)
    assert out.startswith("x" * 100)
    assert "[已截断]" in out


def test_render_tool_result_applies_budget():
    out = tool_bridge.render_tool_result("write", "y" * 5000, budget=500)
    assert "<tool_result tool=\"write\">" in out
    assert len(out) < 5000
    assert "已截断" in out


def test_increment_text_applies_budget_both_shapes():
    msgs = [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "write", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "z" * 8000},
    ]
    tag = tool_bridge.increment_text(msgs, budget=600)
    dsml = tool_bridge.increment_text(msgs, dsml=True, budget=600)
    assert "已截断" in tag and "<tool_result" in tag
    assert "已截断" in dsml and "<|DSML|tool_result" in dsml


def test_pipeline_render_results_uses_profile_budget():
    msgs = [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "write", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "q" * 50000},
    ]
    # 内置 kimi 预算 12000：5 万字符必须被截断
    assert "已截断" in ToolPipeline(
        BUILTIN_PROFILES["kimi"], messages=msgs
    ).render_results()


def test_profile_validates_result_budget():
    assert validate_profile("x", {"result_budget": -1}) is None
    assert validate_profile("x", {"result_budget": True}) is None
    p = validate_profile("kimi", {"result_budget": 500})
    assert p is not None and p.result_budget == 500


# ── B2: 必填参数自愈 ──
def test_missing_required_detected():
    calls = [{"id": "c1", "type": "function",
              "function": {"name": "write", "arguments": '{"content":"x"}'}}]
    missing = tool_bridge.missing_required(calls, TOOLS)
    assert missing == [{"id": "c1", "name": "write", "missing": ["filePath"]}]


def test_missing_required_ok_when_complete():
    calls = [{"id": "c1", "type": "function",
              "function": {"name": "write",
                           "arguments": '{"filePath":"a.md","content":"x"}'}}]
    assert tool_bridge.missing_required(calls, TOOLS) == []


def test_missing_required_treats_bad_json_as_all_missing():
    calls = [{"id": "c1", "type": "function",
              "function": {"name": "write", "arguments": "{not json"}}]
    assert tool_bridge.missing_required(calls, TOOLS)[0]["missing"] == ["filePath"]


def test_finish_sets_retry_hint():
    pipe = ToolPipeline(ToolProfile(provider="x"), tools=TOOLS)
    res = pipe.finish(
        '<<<TOOL_CALL>>>{"name":"write","arguments":{"content":"x"}}'
    )
    assert res.calls and res.incomplete
    assert "缺少必填参数" in res.retry_hint and "filePath" in res.retry_hint


def test_finish_no_hint_when_complete():
    pipe = ToolPipeline(ToolProfile(provider="x"), tools=TOOLS)
    res = pipe.finish(
        '<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}'
    )
    assert res.calls and res.incomplete == [] and res.retry_hint == ""
