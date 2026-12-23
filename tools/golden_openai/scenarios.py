"""12 类 /v1/chat/completions golden 场景。

每个 case 都是「脚本化上游 + 真实路由」。picks 列表是网关每次
``registry.pick`` 的返回值（None = 没有可选账号）；录制器会记录真实
调用参数，回放器逐项比对。
"""

from __future__ import annotations

from harness import (
    DONE,
    API_KEY_PLACEHOLDER,
    content_frame,
    finish_frame,
    reasoning_frame,
    role_frame,
    tool_call_frame,
)

WRITE_TOOL = {
    "type": "function",
    "function": {
        "name": "write",
        "description": "把内容写入文件",
        "parameters": {
            "type": "object",
            "properties": {
                "filePath": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["filePath"],
        },
    },
}

BASE_HEADERS = {
    "content-type": "application/json",
    "user-agent": "golden-openai/1.0",
}


def _headers(with_key: bool = True) -> dict:
    h = dict(BASE_HEADERS)
    if with_key:
        h["authorization"] = "Bearer " + API_KEY_PLACEHOLDER
    return h


def _json_response(text: str, finish: str = "stop", usage: dict | None = None,
                   created: int = 1700000000) -> dict:
    return {
        "id": "chatcmpl-golden",
        "object": "chat.completion",
        "created": created,
        "model": "deepseek-chat",
        "choices": [{
            "index": 0,
            "finish_reason": finish,
            "message": {"role": "assistant", "content": text},
        }],
        "usage": usage or {
            "prompt_tokens": 12,
            "completion_tokens": 18,
            "total_tokens": 30,
        },
    }


def _json_entry(account: str, payload: dict, call: int = 0) -> dict:
    import json

    return {
        "account": account,
        "call": call,
        "kind": "json",
        "frames": [json.dumps(payload, ensure_ascii=False, separators=(",", ":"))],
    }


CASES: list[dict] = [
    # 1 ───────────────────────────────────────────────────────
    {
        "case": "stream_basic",
        "accounts": ["acct-main"],
        "picks": ["acct-main"],
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "stream": True,
                "messages": [{"role": "user", "content": "你好，介绍一下你自己"}],
            },
        },
        "upstream": [{
            "account": "acct-main",
            "kind": "sse",
            "frames": [
                role_frame(),
                content_frame("你好"),
                content_frame("，我是"),
                content_frame("离线录包用的假上游。"),
                finish_frame("stop", {
                    "prompt_tokens": 9,
                    "completion_tokens": 7,
                    "total_tokens": 16,
                }),
                DONE,
            ],
        }],
        "expect_status": 200,
        "expect_contains": ["你好", "离线录包用的假上游。", "[DONE]"],
    },
    # 2 ───────────────────────────────────────────────────────
    {
        "case": "nonstream_basic",
        "accounts": ["acct-main"],
        "picks": ["acct-main"],
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "messages": [{"role": "user", "content": "用一句话说明什么是 golden 样本"}],
            },
        },
        "upstream": [_json_entry(
            "acct-main",
            _json_response("golden 样本是可逐字节回放的固定输入输出对。"),
        )],
        "expect_status": 200,
        "expect_contains": ["golden 样本是可逐字节回放的固定输入输出对。"],
    },
    # 3 ───────────────────────────────────────────────────────
    {
        "case": "tool_call_first_round",
        "accounts": ["acct-main"],
        "picks": ["acct-main"],
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "stream": True,
                "tools": [WRITE_TOOL],
                "messages": [{"role": "user", "content": "把结论写到 a.md"}],
            },
        },
        "upstream": [{
            "account": "acct-main",
            "kind": "sse",
            "frames": [
                role_frame(),
                tool_call_frame([{
                    "index": 0,
                    "id": "call_golden_1",
                    "type": "function",
                    "function": {"name": "write", "arguments": ""},
                }]),
                tool_call_frame([{
                    "index": 0,
                    "function": {"arguments": "{\"filePath\":\"a.md\","},
                }]),
                tool_call_frame([{
                    "index": 0,
                    "function": {"arguments": "\"content\":\"ok\"}"},
                }]),
                finish_frame("tool_calls", {
                    "prompt_tokens": 21,
                    "completion_tokens": 11,
                    "total_tokens": 32,
                }),
                DONE,
            ],
        }],
        "expect_status": 200,
        "expect_contains": ['"tool_calls"', "call_golden_1", '"finish_reason":"tool_calls"'],
    },
    # 4 ───────────────────────────────────────────────────────
    {
        "case": "tool_result_round",
        "accounts": ["acct-main"],
        # 预置「无 assistant」变体键，模拟工具首轮已经粘到 acct-main；
        # 本轮精确键含 tool_calls 必然 miss，网关应回退变体键并 prefer acct-main。
        "sticky_seed": {
            "mode": "ignore_assistant",
            "account": "acc-acct-main",
            "payload": {
                "model": "deepseek-chat",
                "messages": [{"role": "user", "content": "把结论写到 a.md"}],
            },
        },
        "picks": ["acct-main"],
        "expect_prefer": "acc-acct-main",
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "stream": True,
                "tools": [WRITE_TOOL],
                "messages": [
                    {"role": "user", "content": "把结论写到 a.md"},
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "call_golden_1",
                            "type": "function",
                            "function": {
                                "name": "write",
                                "arguments": "{\"filePath\":\"a.md\",\"content\":\"ok\"}",
                            },
                        }],
                    },
                    {
                        "role": "tool",
                        "tool_call_id": "call_golden_1",
                        "content": "已写入 a.md",
                    },
                ],
            },
        },
        "upstream": [{
            "account": "acct-main",
            "kind": "sse",
            "frames": [
                role_frame(),
                content_frame("已收到工具结果，a.md 写入完成。"),
                finish_frame("stop", {
                    "prompt_tokens": 30,
                    "completion_tokens": 9,
                    "total_tokens": 39,
                }),
                DONE,
            ],
        }],
        "expect_status": 200,
        "expect_contains": ["已收到工具结果", '"finish_reason":"stop"'],
    },
    # 5 ───────────────────────────────────────────────────────
    {
        "case": "reasoning_stream",
        "accounts": ["acct-main"],
        "picks": ["acct-main"],
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "stream": True,
                "reasoning": {"effort": "high"},
                "messages": [{"role": "user", "content": "解释一下粘性会话"}],
            },
        },
        "upstream": [{
            "account": "acct-main",
            "kind": "sse",
            "frames": [
                role_frame(),
                reasoning_frame("先判断"),
                reasoning_frame("：粘性会话的关键是会话指纹。"),
                content_frame("粘性会话是把同一段对话固定到同一个上游账号。"),
                finish_frame("stop", {
                    "prompt_tokens": 14,
                    "completion_tokens": 24,
                    "total_tokens": 38,
                    "completion_tokens_details": {"reasoning_tokens": 11},
                }),
                DONE,
            ],
        }],
        "expect_status": 200,
        "expect_contains": ["reasoning_content", "粘性会话是把同一段对话固定到同一个上游账号。"],
    },
    # 6 ───────────────────────────────────────────────────────
    {
        "case": "empty_response_retry",
        "accounts": ["acct-empty"],
        "picks": ["acct-empty"],
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "stream": True,
                "messages": [{"role": "user", "content": "给我一个非空回答"}],
            },
        },
        # 适配器层「弃会话重试 1/1」：第一次上游正常结束但零内容（yield=false，
        # 网关看不到），第二次换会话拿到正文。
        "upstream": [
            {
                "account": "acct-empty",
                "call": 0,
                "attempt": 0,
                "kind": "sse",
                "yield": False,
                "frames": [
                    role_frame(),
                    finish_frame("stop", {
                        "prompt_tokens": 8,
                        "completion_tokens": 0,
                        "total_tokens": 8,
                    }),
                    DONE,
                ],
            },
            {
                "account": "acct-empty",
                "call": 0,
                "attempt": 1,
                "kind": "sse",
                "yield": True,
                "frames": [
                    role_frame(),
                    content_frame("这次有内容了。"),
                    finish_frame("stop", {
                        "prompt_tokens": 8,
                        "completion_tokens": 6,
                        "total_tokens": 14,
                    }),
                    DONE,
                ],
            },
        ],
        "expect_status": 200,
        "expect_contains": ["这次有内容了。"],
    },
    # 7 ───────────────────────────────────────────────────────
    {
        "case": "upstream_429_failover",
        "accounts": ["acct-dead", "acct-good"],
        "picks": ["acct-dead", "acct-good"],
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "messages": [{"role": "user", "content": "hi"}],
            },
        },
        "upstream": [
            {
                "account": "acct-dead",
                "kind": "error",
                "error": {
                    "type": "RuntimeError",
                    "message": "上游返回 429 Too Many Requests（rate limit）",
                },
            },
            _json_entry("acct-good", _json_response("429 之后由备用账号接住。")),
        ],
        "expect_status": 200,
        "expect_contains": ["429 之后由备用账号接住。"],
    },
    # 8 ───────────────────────────────────────────────────────
    {
        "case": "upstream_401",
        "accounts": ["acct-dead"],
        "picks": ["acct-dead", None],
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "messages": [{"role": "user", "content": "hi"}],
            },
        },
        "upstream": [{
            "account": "acct-dead",
            "kind": "error",
            "error": {
                "type": "RuntimeError",
                "message": "401 Unauthorized: invalid token",
            },
        }],
        "expect_status": 401,
        "expect_contains": ["账号未登录或登录已过期", '"code":"upstream_error"'],
    },
    # 9 ───────────────────────────────────────────────────────
    {
        "case": "upstream_timeout",
        "accounts": ["acct-slow", "acct-good"],
        "picks": ["acct-slow", "acct-good"],
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "messages": [{"role": "user", "content": "hi"}],
            },
        },
        "upstream": [
            {
                "account": "acct-slow",
                "kind": "error",
                "error": {
                    "type": "TimeoutError",
                    "message": "upstream request timed out after 30s",
                },
            },
            _json_entry("acct-good", _json_response("超时后切换到备用账号。")),
        ],
        "expect_status": 200,
        "expect_contains": ["超时后切换到备用账号。"],
    },
    # 10 ──────────────────────────────────────────────────────
    {
        "case": "finish_reason_length",
        "accounts": ["acct-main"],
        "picks": ["acct-main"],
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "max_tokens": 8,
                "messages": [{"role": "user", "content": "把这句话补完：今天天气"}],
            },
        },
        "upstream": [_json_entry(
            "acct-main",
            _json_response(
                "今天天气很好，适合",
                finish="length",
                usage={"prompt_tokens": 8, "completion_tokens": 8, "total_tokens": 16},
            ),
        )],
        "expect_status": 200,
        "expect_contains": ['"finish_reason":"length"', "今天天气很好，适合"],
    },
    # 11 ──────────────────────────────────────────────────────
    {
        "case": "multi_turn_sticky",
        "session": "multi_turn_sticky",
        "turn": 1,
        "accounts": ["acct-a", "acct-b"],
        "picks": ["acct-a"],
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "stream": True,
                "messages": [{"role": "user", "content": "我们聊一个长话题"}],
            },
        },
        "upstream": [{
            "account": "acct-a",
            "kind": "sse",
            "frames": [
                role_frame(),
                content_frame("好的，"),
                content_frame("我们开始。"),
                finish_frame("stop", {
                    "prompt_tokens": 6,
                    "completion_tokens": 5,
                    "total_tokens": 11,
                }),
                DONE,
            ],
        }],
        "expect_status": 200,
        "expect_contains": ["好的，", "我们开始。"],
    },
    # 12 ──────────────────────────────────────────────────────
    {
        "case": "multi_turn_sticky",
        "session": "multi_turn_sticky",
        "turn": 2,
        "accounts": ["acct-a", "acct-b"],
        "picks": ["acct-a"],
        "expect_prefer": "acc-acct-a",
        "request": {
            "headers": _headers(),
            "json": {
                "model": "deepseek-chat",
                "stream": True,
                "messages": [
                    {"role": "user", "content": "我们聊一个长话题"},
                    {"role": "assistant", "content": "好的，我们开始。"},
                    {"role": "user", "content": "继续"},
                ],
            },
        },
        "upstream": [{
            "account": "acct-a",
            "kind": "sse",
            "frames": [
                role_frame(),
                content_frame("继续的第二轮。"),
                finish_frame("stop", {
                    "prompt_tokens": 12,
                    "completion_tokens": 6,
                    "total_tokens": 18,
                }),
                DONE,
            ],
        }],
        "expect_status": 200,
        "expect_contains": ["继续的第二轮。"],
    },
    # 13 ──────────────────────────────────────────────────────
    {
        "case": "no_api_key",
        "accounts": [],
        "picks": [],
        "request": {
            "headers": _headers(with_key=False),
            "json": {
                "model": "deepseek-chat",
                "messages": [{"role": "user", "content": "hi"}],
            },
        },
        "upstream": [],
        "expect_status": 401,
        "expect_contains": ["缺少或无效的 API Key", '"type":"authentication_error"'],
    },
]