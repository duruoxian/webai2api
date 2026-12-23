"""golden 录包 / 回放的公共库（Anthropic 面与 OpenAI 面的合并点）。

本文件只做**格式无关**的事，不 import webai2api，也不认识任何业务字段：

- 主文件行格式的读写（NDJSON，一行一 case）；
- 易变值归一化（uuid 生成的 id / 合成签名 / 随机 Key），保证「同一代码两次
  录制字节相同」；
- SSE 文本 → 事件列表的解析；
- 两个输出的逐字节比较与差异定位。

03-golden-openai 与 04-golden-anthropic 的录包器各自只负责「造 app、造假上游、
发请求」，落盘与比较全走这里。合并清单见 docs/refactor/04-golden-anthropic.md。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable

# 主格式字段顺序即落盘顺序，与 fixtures/golden/openai/chat_completions.ndjson
# 逐键对齐（03-golden-openai 已落盘，实测 11 键）。前 6 键是数据，后 5 键是
# 路由/会话元信息：Anthropic 面只有一个假账号，取值固定，但字段保留以便
# 同一个回放器读两份文件。
REQUIRED_FIELDS = ("case", "request", "upstream_frames", "our_sse_chunks",
                   "our_json", "expect")
OPTIONAL_FIELDS = ("session", "turn", "accounts", "picks", "sticky_seed")
FIELD_ORDER = REQUIRED_FIELDS + OPTIONAL_FIELDS


# ── 归一化：随机值 → 稳定占位符 ────────────────────────────

_VOLATILE = [
    # openai_to_anthropic / 流式 message_start：msg_ + uuid4.hex[:24]
    (re.compile(r"\bmsg_[0-9a-f]{24}\b"), "msg_<VOLATILE_ID>"),
    # tool_use 块无 id 时的兜底：toolu_ + uuid4.hex[:16]
    (re.compile(r"\btoolu_[0-9a-f]{16}\b"), "toolu_<VOLATILE_ID>"),
    # anthropic_to_openai 给 assistant tool_use 补的 id：call_ + uuid4.hex[:16]
    (re.compile(r"\bcall_[0-9a-f]{16}\b"), "call_<VOLATILE_ID>"),
    # thinking 块的合成签名：webai2api_ + uuid4.hex
    (re.compile(r"\bwebai2api_[0-9a-f]{32}\b"), "webai2api_<VOLATILE_SIG>"),
    # Store.gen_id("key")：key- + uuid4.hex[:12]
    (re.compile(r"\bkey-[0-9a-f]{12}\b"), "key-<VOLATILE_ID>"),
    # Store.add_key 默认 key：sk- + uuid4.hex + uuid4.hex[:8]
    (re.compile(r"\bsk-[0-9a-f]{40}\b"), "sk-<API_KEY>"),
]


def normalize_text(value: str) -> str:
    """把随机 id / 随机 Key 替换成占位符（幂等）。"""
    out = str(value)
    for pattern, repl in _VOLATILE:
        out = pattern.sub(repl, out)
    return out


def normalize_obj(value: Any) -> Any:
    """递归归一化 JSON 结构里的所有字符串。"""
    if isinstance(value, str):
        return normalize_text(value)
    if isinstance(value, list):
        return [normalize_obj(v) for v in value]
    if isinstance(value, dict):
        return {k: normalize_obj(v) for k, v in value.items()}
    return value


def canonical_json(value: Any) -> str:
    """比较用的规范序列化（键排序、不转义中文）。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


# ── NDJSON 读写 ────────────────────────────────────────────

def dump_records(path: str | Path, records: Iterable[dict]) -> int:
    """通用 NDJSON 写入（不校验字段）；返回字节数。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(rec, ensure_ascii=False, sort_keys=False) for rec in records
    ]
    text = "\n".join(lines) + ("\n" if lines else "")
    p.write_text(text, encoding="utf-8", newline="\n")
    return len(text.encode("utf-8"))


def dump_cases(path: str | Path, cases: Iterable[dict]) -> int:
    """按 FIELD_ORDER 排序写入 NDJSON，返回字节数。"""
    ordered_rows: list[dict] = []
    for case in cases:
        missing = [f for f in REQUIRED_FIELDS if f not in case]
        if missing:
            raise ValueError(f"case {case.get('case')!r} 缺字段: {missing}")
        ordered_rows.append({f: case[f] for f in FIELD_ORDER if f in case})
    return dump_records(path, ordered_rows)


def load_cases(path: str | Path) -> list[dict]:
    """读 NDJSON，逐行校验必需字段；元信息字段给安全缺省。"""
    out: list[dict] = []
    for no, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        obj = json.loads(line)
        missing = [f for f in REQUIRED_FIELDS if f not in obj]
        if missing:
            raise ValueError(f"{path}:{no} 缺字段 {missing}")
        obj.setdefault("session", obj["case"])
        obj.setdefault("turn", 1)
        obj.setdefault("accounts", [])
        obj.setdefault("picks", [])
        obj.setdefault("sticky_seed", None)
        out.append(obj)
    return out


# ── 响应体指纹（与 03-golden-openai 同一算法） ─────────────

def body_fingerprint_sse(chunks: list[str]) -> dict:
    raw = "".join(chunks).encode("utf-8")
    return {"body_bytes": len(raw), "body_sha256": hashlib.sha256(raw).hexdigest()}


def body_fingerprint_json(body: Any) -> dict:
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {"body_bytes": len(raw), "body_sha256": hashlib.sha256(raw).hexdigest()}


def check_fingerprint(expect: dict, actual: dict, checker: "Checker") -> None:
    """expect 里的字节数/哈希必须与录制输出一致（防基准被手改）。"""
    checker.eq(actual.get("body_bytes"), expect.get("body_bytes"), "body_bytes")
    checker.eq(actual.get("body_sha256"), expect.get("body_sha256"), "body_sha256")


# ── SSE 解析 ──────────────────────────────────────────────

def parse_sse(text: str) -> list[tuple[str, str, Any]]:
    """解析 Anthropic 风格 SSE 文本 → [(event, data_raw, parsed_or_None)]。

    兼容两种形态：带 ``event:`` 行的（本网关）与只有 ``data:`` 行的（上游）。
    空行是事件分隔符；同一事件的多行 data 拼接。
    """
    events: list[tuple[str, str, Any]] = []
    name = ""
    data_lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not raw.strip():
            if data_lines:
                data_raw = "\n".join(data_lines)
                try:
                    parsed = json.loads(data_raw)
                except Exception:
                    parsed = None
                events.append((name, data_raw, parsed))
            name, data_lines = "", []
            continue
        if raw.startswith("event:"):
            name = raw[6:].strip()
        elif raw.startswith("data:"):
            data_lines.append(raw[5:].strip())
        # 注释行（: keepalive）忽略
    if data_lines:
        data_raw = "\n".join(data_lines)
        try:
            parsed = json.loads(data_raw)
        except Exception:
            parsed = None
        events.append((name, data_raw, parsed))
    return events


def event_names(text: str) -> list[str]:
    return [name for name, _, _ in parse_sse(text) if name]


def sse_events_by_type(text: str) -> list[tuple[str, dict]]:
    """只要解析成功的 data 对象，按 (type, obj) 返回。"""
    out: list[tuple[str, dict]] = []
    for name, _, parsed in parse_sse(text):
        if not isinstance(parsed, dict):
            continue
        out.append((name or str(parsed.get("type") or ""), parsed))
    return out


# ── 比较 ──────────────────────────────────────────────────

def first_diff(expected: str, actual: str, width: int = 80) -> str:
    """返回首个差异点的可读描述（无差异返回空串）。"""
    if expected == actual:
        return ""
    n = min(len(expected), len(actual))
    i = 0
    while i < n and expected[i] == actual[i]:
        i += 1
    left = max(0, i - width)
    return (
        f"首个差异在字符 {i}（期望长 {len(expected)}，实际长 {len(actual)}）\n"
        f"  期望: ...{expected[left:i + width]}...\n"
        f"  实际: ...{actual[left:i + width]}..."
    )


class Checker:
    """断言收集器：不抛异常，跑完统一报告，便于一次看全部问题。"""

    def __init__(self, case: str) -> None:
        self.case = case
        self.failures: list[str] = []
        self.checks = 0

    def ok(self, cond: bool, message: str) -> bool:
        self.checks += 1
        if not cond:
            self.failures.append(message)
        return bool(cond)

    def eq(self, actual: Any, expected: Any, message: str) -> bool:
        return self.ok(
            canonical_json(actual) == canonical_json(expected)
            if not isinstance(actual, str)
            else actual == expected,
            f"{message}：期望 {expected!r}，实际 {actual!r}",
        )


def compare_case_output(case: dict, rebuilt_sse: str, rebuilt_json: Any,
                        checker: Checker) -> None:
    """把「从 upstream_frames 重建的输出」与录制值逐字节比较。"""
    recorded_sse = "".join(case.get("our_sse_chunks") or [])
    if recorded_sse:
        diff = first_diff(recorded_sse, rebuilt_sse)
        checker.ok(not diff, f"流式输出与重建不一致\n{diff}")
    recorded_json = case.get("our_json")
    if recorded_json is not None:
        checker.ok(
            canonical_json(recorded_json) == canonical_json(rebuilt_json),
            "非流式响应与重建不一致："
            f"期望 {canonical_json(recorded_json)[:200]}，"
            f"实际 {canonical_json(rebuilt_json)[:200]}",
        )


def check_fixture_integrity(case: dict, checker: Checker) -> None:
    """基准自洽：expect 的字节/哈希/事件列表必须与录制输出吻合。

    只依赖 case 的通用字段，Anthropic 与 OpenAI 两份 fixture 都能跑。
    """
    expect = case.get("expect") or {}
    want_stream = bool(((case.get("request") or {}).get("json") or {}).get("stream"))
    sse = case.get("our_sse_chunks") or []
    body = case.get("our_json")
    if want_stream and sse:
        fp = body_fingerprint_sse(sse)
    elif body is not None:
        fp = body_fingerprint_json(body)
    else:
        fp = {"body_bytes": 0,
              "body_sha256": hashlib.sha256(b"").hexdigest()}
    checker.eq(expect.get("body_bytes"), fp["body_bytes"],
               "expect.body_bytes 与录制输出")
    checker.eq(expect.get("body_sha256"), fp["body_sha256"],
               "expect.body_sha256 与录制输出")
    checker.eq(expect.get("sse_events"), sse, "expect.sse_events 与 our_sse_chunks")