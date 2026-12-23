"""契约探针：对 docs/refactor/01-contract.md 的每条断言做一次真实运行。

只读仓库源码；数据库落临时目录；不访问任何上游（registry.pick 被替换成
进程内假账号）。运行：
    .venv-p0/Scripts/python.exe docs/refactor/tools/probe_contract.py
"""
from __future__ import annotations

import json
import logging
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from webai2api.app import build_app  # noqa: E402
from webai2api.anthropic_adapter import AnthropicStreamTranslator  # noqa: E402
from webai2api.gateway import _classify_error, _friendly_error  # noqa: E402
from webai2api.providers import ProviderRegistry  # noqa: E402
from webai2api.store import Store  # noqa: E402

LOG = logging.getLogger("probe.contract")
MODEL = "deepseek-v4.1-flash"


class AC:
    def __init__(self, client, aid="acc-1", provider="deepseek"):
        self.account = {
            "id": aid, "name": aid, "provider": provider, "enabled": 1,
            "auth_token": "tok", "health": "ok",
        }
        self.client = client
        self.marked_bad: list = []

    def mark_ok(self):
        pass

    def mark_bad(self, seconds=0, exc=None):
        self.marked_bad.append((seconds, str(exc or "")))


class FakeClient:
    """按脚本产出 SSE 行 / 非流式响应。"""

    def __init__(self, stream_lines=None, resp=None, raise_at=None):
        self.stream_lines = list(stream_lines or [])
        self.resp = resp
        self.raise_at = raise_at
        self.stream_calls = 0
        self.chat_calls = 0

    def chat_completion(self, payload):
        self.chat_calls += 1
        return json.loads(json.dumps(self.resp or {}))

    def stream_chat_completion(self, payload):
        self.stream_calls += 1
        for i, line in enumerate(self.stream_lines):
            if self.raise_at is not None and i == self.raise_at:
                raise RuntimeError(self.raise_at)
            yield line


def sse(obj) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def chunk(delta=None, finish=None, usage=None):
    obj = {
        "id": "chatcmpl-probe",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": MODEL,
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
    }
    if usage is not None:
        obj["usage"] = usage
    return sse(obj)


def build(tmp: Path):
    store = Store(tmp / "webai2api.db")
    registry = ProviderRegistry(store, LOG)
    app = build_app(store, registry, LOG, headless=True, internal_token="sk-internal-probe")
    store.add_key("probe", key="sk-probe-key")
    client = TestClient(app, base_url="http://127.0.0.1:8800",
                        client=("127.0.0.1", 50000))
    return store, registry, client


def set_ac(registry, ac):
    registry.pick = lambda *a, **k: ac          # type: ignore[assignment]
    registry.pick_by_id = lambda *a, **k: ac    # type: ignore[assignment]


def post_chat(client, body, headers=None, key=True):
    h = dict(headers or {})
    if key:
        h.setdefault("Authorization", "Bearer sk-probe-key")
    return client.post("/v1/chat/completions", json=body, headers=h)


def show(label, value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    print(f"[{label}] {text[:300]}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="wapi-probe-"))
    store, registry, client = build(tmp)
    print(f"tmp_dir={tmp}")

    # ── A. 鉴权 ────────────────────────────────────────────────
    r = client.post("/v1/chat/completions", json={"model": MODEL, "messages": [{"role": "user", "content": "hi"}]})
    show("A1 无Key", (r.status_code, r.json()))
    r = client.get("/v1/models", headers={"Authorization": "Bearer sk-nope"})
    show("A2 错Key", (r.status_code, r.json()))
    r = client.get("/v1/models", headers={"Authorization": 'Bearer "Bearer  sk-probe-key "'})
    show("A2b 脏Bearer清洗", (r.status_code, r.json().get("object")))
    r = client.get("/v1/models", headers={"x-api-key": "sk-probe-key"})
    show("A3 x-api-key鉴权", (r.status_code, sorted(r.json().keys())))

    key_row = store.find_key("sk-probe-key")
    store.set_key_enabled(key_row["id"], False)
    r = post_chat(client, {"model": MODEL, "messages": [{"role": "user", "content": "hi"}]})
    show("A4 Key禁用", (r.status_code, r.json()))
    r = client.get("/v1/models", headers={"Authorization": "Bearer sk-probe-key"})
    show("A4b 禁用Key仍列模型", (r.status_code, r.json().get("object")))
    store.set_key_enabled(key_row["id"], True)

    r = client.post("/v1/chat/completions", content=b"{not json",
                    headers={"Authorization": "Bearer sk-probe-key",
                             "Content-Type": "application/json"})
    show("A5 坏JSON", (r.status_code, r.json()))
    r = post_chat(client, {"model": MODEL})
    show("A6 无messages", (r.status_code, r.json()))

    # 模型白名单
    store.update_key(key_row["id"], models=["GLM-5.3"])
    r = post_chat(client, {"model": MODEL, "messages": [{"role": "user", "content": "hi"}]})
    show("A7 模型越权", (r.status_code, r.json()))
    r = client.get("/v1/models", headers={"Authorization": "Bearer sk-probe-key"})
    ids = [m["id"] for m in r.json()["data"]]
    show("A8 模型白名单过滤", (r.status_code, ids))
    store.update_key(key_row["id"], models=[])

    # 账号白名单
    store.update_key(key_row["id"], accounts=["acc-other"])
    r = post_chat(client, {"model": MODEL, "messages": [{"role": "user", "content": "hi"}]},
                  headers={"x-account-id": "acc-1"})
    show("A9 账号越权", (r.status_code, r.json()))
    store.update_key(key_row["id"], accounts=[])

    # ── B. 选号失败分支 ────────────────────────────────────────
    registry.pick = lambda *a, **k: None       # type: ignore[assignment]
    registry.cooldowns = lambda: {}            # type: ignore[assignment]
    r = post_chat(client, {"model": MODEL, "messages": [{"role": "user", "content": "hi"}]})
    show("B1 无可用账号", (r.status_code, r.json()))
    registry.cooldowns = lambda: {"acc-1": 120}  # type: ignore[assignment]
    r = post_chat(client, {"model": MODEL, "messages": [{"role": "user", "content": "hi"}]})
    show("B2 全冷却", (r.status_code, r.json()))

    # ── C. 流式透传 / 错误块 / [DONE] ─────────────────────────
    lines = [
        chunk({"role": "assistant", "content": ""}),
        chunk({"content": "你"}),
        chunk({"content": "好"}),
        chunk({}, finish="stop"),
        "data: [DONE]\n\n",
    ]
    ac = AC(FakeClient(stream_lines=lines))
    set_ac(registry, ac)
    r = post_chat(client, {"model": MODEL, "stream": True,
                           "messages": [{"role": "user", "content": "hi"}]})
    show("C1 流式状态/类型", (r.status_code, r.headers.get("content-type")))
    show("C2 逐字节透传", r.text == "".join(lines))
    show("C3 首包是role", json.loads(lines[0][5:].strip())["choices"][0]["delta"])

    lines_nodone = [chunk({"role": "assistant", "content": ""}),
                    chunk({"content": "x"}), chunk({}, finish="stop")]
    ac = AC(FakeClient(stream_lines=lines_nodone))
    set_ac(registry, ac)
    r = post_chat(client, {"model": MODEL, "stream": True,
                           "messages": [{"role": "user", "content": "hi"}]})
    show("C4 网关不补[DONE]", (r.text == "".join(lines_nodone), "[DONE]" in r.text))

    lines_err = [chunk({"content": "前半"}), chunk({"content": "后端"})]
    ac = AC(FakeClient(stream_lines=lines_err, raise_at=1))
    set_ac(registry, ac)
    r = post_chat(client, {"model": MODEL, "stream": True,
                           "messages": [{"role": "user", "content": "hi"}]})
    show("C5 流内异常收尾", r.text)
    show("C6 异常后账号冷却", ac.marked_bad)

    # ── D. usage 来源 ─────────────────────────────────────────
    resp = {"id": "chatcmpl-x", "object": "chat.completion", "created": 1,
            "model": MODEL, "choices": [{"index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": "四个字符的回答"}}],
            "usage": {}}
    ac = AC(FakeClient(resp=resp))
    set_ac(registry, ac)
    r = post_chat(client, {"model": MODEL, "messages": [{"role": "user", "content": "你好"}]})
    row = store.recent_usage(limit=1)[0]
    show("D1 非流式无usage→估算", (r.status_code, row["prompt_tokens"],
                                row["completion_tokens"], row["error_code"]))

    lines_u = [chunk({"content": "hi"}),
               chunk({}, usage={"prompt_tokens": 7, "completion_tokens": 5,
                                "total_tokens": 12}),
               chunk({}, finish="stop"), "data: [DONE]\n\n"]
    ac = AC(FakeClient(stream_lines=lines_u))
    set_ac(registry, ac)
    r = post_chat(client, {"model": MODEL, "stream": True,
                           "messages": [{"role": "user", "content": "你好"}]})
    row = store.recent_usage(limit=1)[0]
    show("D2 流式上游usage落库", (row["prompt_tokens"], row["completion_tokens"],
                                row["total_tokens"], row["status"]))

    # 一个 chunk 内挤两条 data: 事件：网关拆分解析（保 usage/ finish 不丢）
    packed = chunk({"content": "a"}) + chunk({}, usage={"prompt_tokens": 11,
                                                       "completion_tokens": 9,
                                                       "total_tokens": 20})
    ac = AC(FakeClient(stream_lines=[packed, "data: [DONE]\n\n"]))
    set_ac(registry, ac)
    r = post_chat(client, {"model": MODEL, "stream": True,
                           "messages": [{"role": "user", "content": "你好"}]})
    row = store.recent_usage(limit=1)[0]
    show("D3 多事件同chunk", (row["prompt_tokens"], row["completion_tokens"],
                              r.text == packed + "data: [DONE]\n\n"))

    # ── E. /v1/messages ──────────────────────────────────────
    resp = {"id": "chatcmpl-y", "object": "chat.completion", "created": 1,
            "model": MODEL,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "答案",
                                     "reasoning_content": "想想"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}
    ac = AC(FakeClient(resp=resp))
    set_ac(registry, ac)
    r = client.post("/v1/messages", headers={"x-api-key": "sk-probe-key"},
                    json={"model": MODEL, "max_tokens": 64, "stream": False,
                          "messages": [{"role": "user", "content": "hi"}]})
    body = r.json()
    show("E1 anthropic非流式", (r.status_code, body.get("type"),
                               [b["type"] for b in body.get("content") or []],
                               body.get("stop_reason"), body.get("usage")))

    ac = AC(FakeClient(stream_lines=[chunk({"content": "答"}), chunk({"content": "案"}),
                                     chunk({}, finish="stop"), "data: [DONE]\n\n"]))
    set_ac(registry, ac)
    r = client.post("/v1/messages", headers={"x-api-key": "sk-probe-key"},
                    json={"model": MODEL, "max_tokens": 64, "stream": True,
                          "messages": [{"role": "user", "content": "hi"}]})
    events = [ln[7:] for ln in r.text.splitlines() if ln.startswith("event: ")]
    show("E2 anthropic流序", events)
    show("E3 message_delta正文", [ln for ln in r.text.splitlines()
                                 if ln.startswith("data: ") and '"type": "message_delta"' in ln][:1])

    r = client.post("/v1/messages", json={"model": MODEL, "messages": [{"role": "user", "content": "hi"}]})
    show("E4 anthropic鉴权错误体", (r.status_code, r.json()))

    # 非流式 tool_calls → tool_use
    resp = {"choices": [{"index": 0, "finish_reason": "tool_calls",
                         "message": {"role": "assistant", "content": None,
                                     "tool_calls": [{"id": "call_1", "type": "function",
                                                     "function": {"name": "read",
                                                                  "arguments": "{\"p\":1}"}}]}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
    ac = AC(FakeClient(resp=resp))
    set_ac(registry, ac)
    r = client.post("/v1/messages", headers={"x-api-key": "sk-probe-key"},
                    json={"model": MODEL, "max_tokens": 64,
                          "messages": [{"role": "user", "content": "hi"}],
                          "tools": [{"name": "read", "input_schema": {"type": "object"}}]})
    body = r.json()
    show("E5 anthropic tool_use", (body.get("stop_reason"),
                                  [b.get("type") for b in body.get("content") or []]))

    # ── F. 翻译器零内容 / 工具分片 ───────────────────────────
    tr = AnthropicStreamTranslator(MODEL)
    evs = tr.feed({"choices": [{"index": 0, "delta": {"role": "assistant"},
                                "finish_reason": "stop"}]}) + tr.finish()
    names = [e.splitlines()[0][7:] for e in evs]
    show("F1 零内容流补空块", names)
    tr = AnthropicStreamTranslator(MODEL)
    evs = tr.feed({"choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": 0, "id": "call_a", "function": {"name": "read", "arguments": "{\"p\":"}}]},
        "finish_reason": None}]}) + tr.finish()
    names = [e.splitlines()[0][7:] for e in evs]
    show("F2 tool分片事件", names)
    show("F3 tool_use块字段", [e for e in evs if "tool_use" in e][:1])

    # ── G. 错误矩阵（纯函数） ────────────────────────────────
    samples = [
        RuntimeError("HTTP 401 unauthorized"),
        RuntimeError("refresh_token 已过期，请重新登录"),
        RuntimeError("429 rate limit exceeded"),
        RuntimeError("账号被上游风控拦截 risk verify"),
        RuntimeError("请求超时 timed out"),
        RuntimeError("connection reset by peer"),
        RuntimeError("内容含敏感词，审核不通过"),
        RuntimeError("quota insufficient 余额不足"),
        RuntimeError("HTTP 502 bad gateway"),
        KeyError("messages"),
    ]
    for exc in samples:
        code, msg = _friendly_error(exc)
        print(f"[G {type(exc).__name__}:{str(exc)[:28]}] kind={_classify_error(exc)} "
              f"http={code} msg={msg}")
    # ── H. 换号重试 ──────────────────────────────────────────
    class Seq:
        def __init__(self, acs):
            self.acs = list(acs)
            self.i = 0

        def __call__(self, *a, **k):
            ac = self.acs[min(self.i, len(self.acs) - 1)]
            self.i += 1
            return ac

    bad = AC(FakeClient(stream_lines=[], raise_at=0))
    good_resp = {"choices": [{"index": 0, "finish_reason": "stop",
                              "message": {"role": "assistant", "content": "好"}}],
                 "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}}
    good = AC(FakeClient(resp=good_resp), aid="acc-2")
    bad.client.stream_lines = []

    def _boom(payload):
        raise RuntimeError("429 rate limit")

    bad.client.chat_completion = _boom
    registry.pick = Seq([bad, good])            # type: ignore[assignment]
    r = post_chat(client, {"model": MODEL, "messages": [{"role": "user", "content": "hi"}]})
    show("H1 非流式换号", (r.status_code, r.json()["choices"][0]["message"]["content"],
                          len(bad.marked_bad)))

    bad2 = AC(FakeClient(stream_lines=[]), aid="acc-1")
    bad2.client.stream_chat_completion = _boom
    good2 = AC(FakeClient(stream_lines=[chunk({"content": "救"}), chunk({}, finish="stop"),
                                        "data: [DONE]\n\n"]), aid="acc-2")
    registry.pick = Seq([bad2, good2])          # type: ignore[assignment]
    r = post_chat(client, {"model": MODEL, "stream": True,
                           "messages": [{"role": "user", "content": "hi"}]})
    show("H2 流式换号", (r.status_code, "救" in r.text, len(bad2.marked_bad)))

    bad3 = AC(FakeClient(stream_lines=[]), aid="acc-9")
    bad3.client.stream_chat_completion = _boom
    registry.pick_by_id = lambda *a, **k: bad3   # type: ignore[assignment]
    r = post_chat(client, {"model": MODEL, "stream": True,
                           "messages": [{"role": "user", "content": "hi"}]},
                  headers={"x-account-id": "acc-9"})
    show("H3 点名账号不换号", (r.status_code, r.json()))

    always = AC(FakeClient(stream_lines=[]), aid="acc-3")
    always.client.stream_chat_completion = lambda p: (_ for _ in ()).throw(
        RuntimeError("connection reset by peer"))
    registry.pick = lambda *a, **k: always       # type: ignore[assignment]
    r = post_chat(client, {"model": MODEL, "stream": True,
                           "messages": [{"role": "user", "content": "hi"}]})
    show("H4 同号重试上限", (r.status_code, len(always.marked_bad)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())