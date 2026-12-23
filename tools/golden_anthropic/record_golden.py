"""Anthropic 面离线录包器：走真实 FastAPI 路由，假上游，落 NDJSON。

用法：
    D:/study/项目/webai2api/.venv-p0/Scripts/python.exe \
        tools/golden_anthropic/record_golden.py [--out fixtures/golden/anthropic]

产出：
    fixtures/golden/anthropic/anthropic.ndjson          主基准（一行一 case）
    fixtures/golden/anthropic/upstream_requests.ndjson  上游入参指纹（回填/占位 system）

字段与 fixtures/golden/openai/chat_completions.ndjson 逐键对齐：
    case, request, upstream_frames, our_sse_chunks, our_json, expect,
    session, turn, accounts, picks, sticky_seed
（expect 内同为 status / content_type_prefix / body_bytes / body_sha256 /
  sse_events / upstream_calls / pick_calls，便于 P1 用同一个回放器。）

约束：
- 全程不联网：registry.pick / pick_by_id 换成返回假账号，账号的 client 是本地假上游；
- 不占 8800/8801：只在进程内用 TestClient 跑 ASGI；
- 输出里的随机 id / 合成签名 / 随机 Key 全部归一化（golden_harness.normalize_*）；
  body_bytes / body_sha256 算的是**归一化后**的字节，两次录制必须一致。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from golden_harness import dump_cases, normalize_obj, normalize_text  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from webai2api.app import build_app  # noqa: E402
from webai2api.providers import ProviderRegistry  # noqa: E402
from webai2api.store import Store  # noqa: E402

API_KEY_PLACEHOLDER = "{{API_KEY}}"
ACCOUNT_ID = "acct-golden"
USER_AGENT = "golden-anthropic/1.0"
TOKEN_HDR = "x-admin-token"


# ── 假上游 ────────────────────────────────────────────────

class FakeUpstream:
    """最小上游替身：非流式返回固定 JSON，流式逐帧吐 SSE 字符串。

    两种失败形态都支持：
    - raise：非流式/流式一开始就抛（对应真实上游连不上/429）；
    - 带内错误帧：流里出现 data: {"error": ...}（对应适配器把异常包成块）。
    """

    def __init__(self, frames: list[str] | None = None,
                 response: dict | None = None,
                 raise_message: str | None = None) -> None:
        self.frames = list(frames or [])
        self.response = response
        self.raise_message = raise_message
        self.calls: list[dict] = []

    def chat_completion(self, payload: dict) -> dict:
        self.calls.append(payload)
        if self.raise_message:
            raise RuntimeError(self.raise_message)
        return self.response

    def stream_chat_completion(self, payload: dict):
        self.calls.append(payload)
        if self.raise_message:
            raise RuntimeError(self.raise_message)
        yield from self.frames


class _FakeAccount:
    account = {
        "id": ACCOUNT_ID,
        "name": "录包假账号",
        "provider": "chatglm",
        "enabled": 1,
    }

    def __init__(self, upstream: FakeUpstream) -> None:
        self.client = upstream

    def mark_ok(self) -> None:  # 库内接口
        pass

    def mark_bad(self, *args: Any, **kwargs: Any) -> None:  # 库内接口
        pass

    def cooldown_left(self) -> int:
        return 0

    def healthy(self) -> bool:
        return True


def build_client(tmpdir: Path, upstream: FakeUpstream):
    """建 app + 假账号 + Key；pick/pick_by_id 固定返回同一个假账号并记账。"""
    store = Store(tmpdir / "data" / "webai2api.db")
    logger = logging.getLogger("webai2api.golden.anthropic")
    registry = ProviderRegistry(store, logger)
    app = build_app(store, registry, logger)
    store.add_account("chatglm", "录包假账号", {"auth_token": "golden-tok"})
    registry.refresh()

    ac = _FakeAccount(upstream)
    picks: list[dict] = []

    def _pick(model=None, exclude=None, allowed=None, prefer=None, **_kw):
        rec = {
            "model": model,
            "exclude": sorted(exclude or []),
            "allowed": sorted(allowed) if allowed else None,
            "prefer": prefer or "",
        }
        if exclude and ac.account["id"] in exclude:
            rec["return"] = None
            picks.append(rec)
            return None
        rec["return"] = ac.account["id"]
        picks.append(rec)
        return ac

    registry.pick = _pick  # type: ignore[assignment]
    registry.pick_by_id = lambda *a, **k: ac  # type: ignore[assignment]

    client = TestClient(
        app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)
    )
    client.__enter__()
    return client, store, registry, ac, picks


def make_key(client: TestClient) -> str:
    r = client.post("/admin/api/login", json={"password": "admin"})
    token = r.json()["token"]
    r = client.post(
        "/admin/api/keys", json={"name": "录包Key"}, headers={TOKEN_HDR: token}
    )
    assert r.json().get("ok") is True, r.text
    return r.json()["key"]["key"]


# ── 帧构造 ────────────────────────────────────────────────

def sse(obj: dict) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def chunk(delta: dict, finish: str | None = None) -> dict:
    c: dict = {"delta": delta}
    if finish:
        c["finish_reason"] = finish
    return {"choices": [c]}


TOOLS_BLOCK = [
    {
        "name": "write",
        "description": "写文件",
        "input_schema": {
            "type": "object",
            "properties": {"filePath": {"type": "string"}},
            "required": ["filePath"],
        },
    }
]

ANTHROPIC_HEADERS = {
    "content-type": "application/json",
    "user-agent": USER_AGENT,
    "x-api-key": API_KEY_PLACEHOLDER,
    "anthropic-version": "2023-06-01",
}


def _req(json_body: dict | None, raw_body: str | None = None,
         method: str = "POST", path: str = "/v1/messages",
         headers: dict | None = None) -> dict:
    out = {
        "method": method,
        "path": path,
        "headers": dict(headers or ANTHROPIC_HEADERS),
        "json": json_body,
    }
    if raw_body is not None:
        out["raw_body"] = raw_body
    return out


def _envelope(kind: str, frames: list[str], payload: dict | None = None,
              raise_message: str | None = None) -> dict:
    """一次上游调用的 envelope（键序与 03-golden-openai 一致）。

    payload 是该次调用真实收到的上游入参（归一化后），回放器据此断言
    tool_result 回填 / system 占位，不必另存 sidecar 文件。
    网关在 payload 上挂的尝试预算只存在于进程内，不能写进 wire fixture。
    """
    wire_payload = dict(payload) if isinstance(payload, dict) else payload
    if isinstance(wire_payload, dict):
        for field in ("_wapi_attempt_budget", "_wapi_request_id", "_wapi_conv_key"):
            wire_payload.pop(field, None)
    env: dict = {
        "account": ACCOUNT_ID,
        "call": 0,
        "attempt": 0,
        "kind": kind,
        "yield": True,
        "frames": frames,
        "payload": normalize_obj(wire_payload),
    }
    if kind == "raise":
        env["raise"] = {"type": "RuntimeError", "message": raise_message}
    return env


# ── case 定义 ─────────────────────────────────────────────

def build_cases() -> list[dict]:
    cases: list[dict] = []

    # 1. 流式 text（thinking 前置块 + 两段正文 + usage）
    cases.append({
        "case": "messages_stream_text",
        "request": _req({
            "model": "GLM-5.3-Flash",
            "max_tokens": 64,
            "stream": True,
            "messages": [{"role": "user", "content": "你好"}],
        }),
        "upstream": FakeUpstream(frames=[
            sse(chunk({"role": "assistant", "content": ""})),
            sse(chunk({"reasoning_content": "先想一下"})),
            sse(chunk({"content": "你好"})),
            sse(chunk({"content": "，世界"})),
            sse(chunk({}, "stop")),
            sse({"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 4}}),
        ]),
        "kind": "sse",
    })

    # 2. 流式 tool_use（参数分片 → input_json_delta）
    cases.append({
        "case": "messages_stream_tool_use",
        "request": _req({
            "model": "GLM-5.3-Flash",
            "max_tokens": 128,
            "stream": True,
            "tools": TOOLS_BLOCK,
            "messages": [{"role": "user", "content": "把 a.txt 写上 hi"}],
        }, headers={
            "content-type": "application/json",
            "user-agent": USER_AGENT,
            "x-api-key": API_KEY_PLACEHOLDER,
        }),
        "upstream": FakeUpstream(frames=[
            sse(chunk({"tool_calls": [{
                "index": 0, "id": "call_z", "type": "function",
                "function": {"name": "write", "arguments": '{"file'},
            }]})),
            sse(chunk({"tool_calls": [{
                "index": 0, "function": {"arguments": 'Path": "a.txt"}'},
            }]})),
            sse(chunk({}, "tool_calls")),
        ]),
        "kind": "sse",
    })

    # 3. 流式并行 tool_use（两条调用，A1 回归：不能并进同一块）
    cases.append({
        "case": "messages_stream_tool_use_parallel",
        "request": _req({
            "model": "GLM-5.3-Flash",
            "max_tokens": 128,
            "stream": True,
            "tools": TOOLS_BLOCK,
            "messages": [{"role": "user", "content": "同时读写两个文件"}],
        }, headers={
            "content-type": "application/json",
            "user-agent": USER_AGENT,
            "x-api-key": API_KEY_PLACEHOLDER,
        }),
        "upstream": FakeUpstream(frames=[
            sse(chunk({"tool_calls": [{
                "index": 0, "id": "call_A", "type": "function",
                "function": {"name": "write", "arguments": ""},
            }]})),
            sse(chunk({"tool_calls": [{
                "index": 0, "id": "call_A",
                "function": {"arguments": '{"filePath":"a.txt"}'},
            }]})),
            sse(chunk({"tool_calls": [{
                "index": 1, "id": "call_B", "type": "function",
                "function": {"name": "read", "arguments": '{"filePath":"b.txt"}'},
            }]})),
            sse(chunk({}, "tool_calls")),
        ]),
        "kind": "sse",
    })

    # 4. tool_result 回填（第二轮：assistant.tool_use + user.tool_result → role=tool）
    cases.append({
        "case": "messages_tool_result_roundtrip",
        "request": _req({
            "model": "GLM-5.3-Flash",
            "max_tokens": 100,
            "tools": TOOLS_BLOCK,
            "messages": [
                {"role": "user", "content": "把 a.txt 写上 hi"},
                {
                    "role": "assistant",
                    "content": [{
                        "type": "tool_use",
                        "id": "call_z",
                        "name": "write",
                        "input": {"filePath": "a.txt"},
                    }],
                },
                {
                    "role": "user",
                    "content": [{
                        "type": "tool_result",
                        "tool_use_id": "call_z",
                        "content": "写入成功",
                    }],
                },
            ],
        }, headers={
            "content-type": "application/json",
            "user-agent": USER_AGENT,
            "x-api-key": API_KEY_PLACEHOLDER,
        }),
        "upstream": FakeUpstream(response={
            "model": "GLM-5.3-Flash",
            "choices": [{
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "文件写好了"},
            }],
            "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
        }),
        "kind": "json",
        "turn": 2,
    })

    # 5. system 提示（真实 system 不得被占位挤到第二位）
    cases.append({
        "case": "messages_system_prompt",
        "request": _req({
            "model": "GLM-5.3-Flash",
            "max_tokens": 64,
            "system": "客户的真实系统指令",
            "messages": [{"role": "user", "content": "你好"}],
        }),
        "upstream": FakeUpstream(response={
            "model": "GLM-5.3-Flash",
            "choices": [{
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "好的"},
            }],
            "usage": {"prompt_tokens": 6, "completion_tokens": 2, "total_tokens": 8},
        }),
        "kind": "json",
    })

    # 6. max_tokens 截断（finish_reason=length → stop_reason=max_tokens）
    cases.append({
        "case": "messages_max_tokens_truncation",
        "request": _req({
            "model": "GLM-5.3-Flash",
            "max_tokens": 16,
            "messages": [{"role": "user", "content": "写一首很长的诗"}],
        }, headers={
            "content-type": "application/json",
            "user-agent": USER_AGENT,
            "x-api-key": API_KEY_PLACEHOLDER,
        }),
        "upstream": FakeUpstream(response={
            "model": "GLM-5.3-Flash",
            "choices": [{
                "finish_reason": "length",
                "message": {"role": "assistant", "content": "床前明月光，疑是地上霜"},
            }],
            "usage": {"prompt_tokens": 7, "completion_tokens": 16, "total_tokens": 23},
        }),
        "kind": "json",
    })

    # 7. 上游 429（非流式抛异常 → 429 rate_limit_error）
    cases.append({
        "case": "messages_upstream_error_429",
        "request": _req({
            "model": "GLM-5.3-Flash",
            "max_tokens": 32,
            "messages": [{"role": "user", "content": "你好"}],
        }, headers={
            "content-type": "application/json",
            "user-agent": USER_AGENT,
            "x-api-key": API_KEY_PLACEHOLDER,
        }),
        "upstream": FakeUpstream(
            raise_message="429 Too Many Requests: rate limit exceeded"
        ),
        "kind": "raise",
    })

    # 8. 流式带内上游错误（第一块即 data: {"error":...} → 401 映射）
    cases.append({
        "case": "messages_stream_upstream_auth_error",
        "request": _req({
            "model": "GLM-5.3-Flash",
            "max_tokens": 32,
            "stream": True,
            "messages": [{"role": "user", "content": "你好"}],
        }, headers={
            "content-type": "application/json",
            "user-agent": USER_AGENT,
            "x-api-key": API_KEY_PLACEHOLDER,
        }),
        "upstream": FakeUpstream(frames=[
            sse({"error": {
                "message": "上游凭证失效，请重新登录", "type": "upstream_error",
            }}),
        ]),
        "kind": "sse",
    })

    # 9. /v1/models 列表
    cases.append({
        "case": "models_list",
        "request": _req(None, method="GET", path="/v1/models", headers={
            "user-agent": USER_AGENT,
            "x-api-key": API_KEY_PLACEHOLDER,
        }),
        "upstream": None,
        "kind": "none",
    })

    # 10. 非法请求体：缺 messages
    cases.append({
        "case": "messages_missing_messages",
        "request": _req({"model": "GLM-5.3-Flash", "max_tokens": 16}),
        "upstream": None,
        "kind": "none",
    })

    # 11. 非法请求体：不是合法 JSON
    cases.append({
        "case": "messages_invalid_json_body",
        "request": _req(
            None, raw_body='{"model": "GLM-5.3-Flash", "messages": [',
        ),
        "upstream": None,
        "kind": "none",
    })

    # 12. 错误 Key → 401 authentication_error
    cases.append({
        "case": "messages_bad_key",
        "request": _req(
            {
                "model": "GLM-5.3-Flash",
                "max_tokens": 1,
                "messages": [{"role": "user", "content": "x"}],
            },
            headers={"x-api-key": "sk-wrong-golden", "content-type": "application/json"},
        ),
        "upstream": None,
        "kind": "none",
    })
    return cases


# ── 录制 ─────────────────────────────────────────────────

def _headers(request: dict, key: str) -> dict:
    headers = dict(request["headers"])
    if headers.get("x-api-key") == API_KEY_PLACEHOLDER:
        headers["x-api-key"] = key
    elif str(headers.get("authorization", "")).endswith(API_KEY_PLACEHOLDER):
        headers["authorization"] = str(headers["authorization"]).replace(
            API_KEY_PLACEHOLDER, key
        )
    return headers


def _content_type_prefix(ct: str) -> str:
    return (ct or "").split(";", 1)[0].strip()


def _body_fingerprint(our_sse: list[str], our_json: Any, want_stream: bool) -> dict:
    """归一化后字节的 fingerprint（与 03-golden-openai 的算法一致）。"""
    if want_stream and our_sse:
        raw = "".join(our_sse).encode("utf-8")
    elif our_json is not None:
        raw = json.dumps(
            our_json, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    else:
        raw = b""
    return {"body_bytes": len(raw), "body_sha256": hashlib.sha256(raw).hexdigest()}


def _envelopes_for(case: dict) -> list[dict]:
    """把 case 的假上游固化成可回放的 envelope 列表（无上游则空列表）。"""
    up: FakeUpstream = case["upstream"]
    if not up.calls:
        return []
    payload = up.calls[-1]
    if case.get("kind") == "raise":
        return [_envelope("raise", [], payload, up.raise_message)]
    if case.get("kind") == "sse":
        return [_envelope("sse", list(up.frames), payload)]
    return [_envelope("json", [json.dumps(up.response, ensure_ascii=False)], payload)]


def record_case(case: dict, client: TestClient, key: str,
                picks: list[dict]) -> dict:
    req = case["request"]
    headers = _headers(req, key)
    want_stream = bool((req.get("json") or {}).get("stream"))
    our_sse: list[str] = []
    our_json: dict | None = None
    content_type = ""

    if req.get("raw_body") is not None:
        r = client.request(
            req["method"], req["path"], headers=headers, content=req["raw_body"]
        )
        status = r.status_code
        content_type = _content_type_prefix(r.headers.get("content-type", ""))
        our_json = r.json()
    elif want_stream:
        with client.stream(
            req["method"], req["path"], headers=headers, json=req["json"]
        ) as r:
            status = r.status_code
            content_type = _content_type_prefix(r.headers.get("content-type", ""))
            chunks = [normalize_text(c) for c in r.iter_text() if c]
        if content_type.startswith("text/event-stream"):
            our_sse = chunks
        else:
            our_json = json.loads("".join(chunks)) if chunks else None
    else:
        r = client.request(req["method"], req["path"], headers=headers,
                           json=req["json"])
        status = r.status_code
        content_type = _content_type_prefix(r.headers.get("content-type", ""))
        try:
            our_json = r.json()
        except Exception:
            our_json = None

    our_json = normalize_obj(our_json)
    upstream = case["upstream"]
    expect = {
        "status": status,
        "content_type_prefix": content_type,
        **_body_fingerprint(our_sse, our_json, want_stream),
        "sse_events": list(our_sse),
        "upstream_calls": [
            {"account": ACCOUNT_ID, "call": i} for i in range(len(upstream.calls))
        ],
        "pick_calls": len(picks),
    }
    return {
        "case": case["case"],
        "request": normalize_obj(req),
        "upstream_frames": _envelopes_for(case),
        "our_sse_chunks": our_sse,
        "our_json": our_json,
        "expect": expect,
        "session": case["case"],
        "turn": int(case.get("turn", 1)),
        "accounts": [ACCOUNT_ID],
        "picks": normalize_obj(picks),
        "sticky_seed": None,
    }


def record_all(out_dir: Path, tmpdir: Path) -> tuple[int, int]:
    cases = build_cases()
    lines: list[dict] = []
    for case in cases:
        if case.get("upstream") is None:
            case["upstream"] = FakeUpstream()
        client, store, registry, _ac, picks = build_client(tmpdir, case["upstream"])
        try:
            key = make_key(client)
            line = record_case(case, client, key, picks)
        finally:
            client.__exit__(None, None, None)
            store.close()  # 释放 sqlite 句柄，否则 Windows 上临时目录删不掉
        lines.append(line)

    nbytes = dump_cases(out_dir / "anthropic.ndjson", lines)
    return len(lines), nbytes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(ROOT / "fixtures" / "golden" / "anthropic"))
    args = ap.parse_args(argv)
    logging.getLogger("webai2api").setLevel(logging.ERROR)
    logging.getLogger("webai2api.golden.anthropic").setLevel(logging.ERROR)
    with tempfile.TemporaryDirectory(prefix="wapi-golden-") as tmp:
        count, nbytes = record_all(Path(args.out), Path(tmp))
    print(f"录制完成：{count} 个 case，anthropic.ndjson {nbytes} 字节")
    print(f"输出目录：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())