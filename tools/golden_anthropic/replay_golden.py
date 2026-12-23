"""Anthropic 面离线回放器：从 upstream_frames 重建输出并与基准逐字节比对。

三种模式（默认全跑）：

1. 离线重建（offline）：只 import 适配层的纯函数/翻译器，把 fixture 里的
   upstream_frames 重新喂一遍，产出必须与录制的 our_sse_chunks / our_json
   **逐字节相同**（随机 id 已归一化）。这条路径不碰 app、不碰网络。
2. 逐 case 断言：每个 case 的语义断言（事件骨架、stop_reason、错误映射、
   工具参数拼装、上游入参指纹）写在 CHECKS 里。
3. 整链路重录（through-app）：用 record_golden 重录到临时目录，两份 NDJSON
   必须与仓库里的基准字节相同——这就是「代码行为没漂移」的判据。

另外每个 case 都先验基准自身的完整性：expect 里的 body_bytes / body_sha256 /
sse_events 必须与录制输出吻合，否则基准被手改过。

退出码：0 全绿；1 有失败。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
for p in (str(ROOT), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

from golden_harness import (  # noqa: E402
    Checker,
    canonical_json,
    check_fixture_integrity,
    compare_case_output,
    first_diff,
    load_cases,
    normalize_obj,
    normalize_text,
    parse_sse,
)

from webai2api.anthropic_adapter import (  # noqa: E402
    AnthropicStreamTranslator,
    _ANTHROPIC_ERROR_TYPES,
    openai_to_anthropic,
)

FIXTURE_DIR = ROOT / "fixtures" / "golden" / "anthropic"
MAIN_FILE = "anthropic.ndjson"


# ── upstream_frames 的两层结构 ────────────────────────────
# 与 03-golden-openai 相同：外层是「每次上游调用」的 envelope，
# 内层 frames 才是真正的帧字符串（sse 帧 / 单个 json / 空）。

def frames_of(case: dict) -> list[str]:
    out: list[str] = []
    for env in case.get("upstream_frames") or []:
        out.extend(env.get("frames") or [])
    return out


def envelope_kinds(case: dict) -> list[str]:
    return [str(env.get("kind") or "") for env in case.get("upstream_frames") or []]


def _is_raise(case: dict) -> bool:
    return "raise" in envelope_kinds(case)


def _frame_objects(frames: list[str]) -> list[dict]:
    """SSE 帧字符串 → OpenAI chat chunk 对象（与 gateway._iter_sse_lines 同口径）。"""
    out: list[dict] = []
    for frame in frames:
        for raw in frame.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            line = raw.strip()
            if not line.startswith("data:"):
                continue
            body = line[5:].strip()
            if not body or body == "[DONE]":
                continue
            try:
                out.append(json.loads(body))
            except Exception:
                continue
    return out


# ── 重建 ──────────────────────────────────────────────────

def rebuild(case: dict) -> tuple[str, Any]:
    """从 upstream_frames 重建 (SSE 文本, 非流式 JSON)，输出已归一化。

    重建不了（无上游帧 / 上游抛异常）时返回 ("", None)，由调用方按白名单处理。
    """
    frames = frames_of(case)
    req_json = (case.get("request") or {}).get("json") or {}
    model = req_json.get("model") or ""
    if not frames or _is_raise(case):
        return "", None
    if req_json.get("stream"):
        tr = AnthropicStreamTranslator(model)
        events: list[str] = []
        for obj in _frame_objects(frames):
            events += tr.feed(obj)
        events += tr.finish()
        return normalize_text("".join(events)), None
    try:
        resp = json.loads(frames[0])
    except Exception:
        return "", None
    if not isinstance(resp, dict) or not resp.get("choices"):
        return "", None
    return "", normalize_obj(openai_to_anthropic(resp, model))


def rebuildable(case: dict) -> bool:
    """能否从 upstream_frames 走翻译器重建。

    不能重建的两种形态：上游直接抛异常、流内带内错误帧——后者在网关里由
    _take_until_content 先抛成异常（gateway.py:1241-1243），根本不会进
    AnthropicStreamTranslator，重建必然与录制不同。
    """
    frames = frames_of(case)
    if not frames or _is_raise(case):
        return False
    return not any(obj.get("error") for obj in _frame_objects(frames))


# ── 断言语义 ─────────────────────────────────────────────

def _events(case: dict) -> list[tuple[str, dict]]:
    text = "".join(case.get("our_sse_chunks") or [])
    out: list[tuple[str, dict]] = []
    for name, _, obj in parse_sse(text):
        if isinstance(obj, dict):
            out.append((name or str(obj.get("type") or ""), obj))
    return out


def _delta_types(evs: list[tuple[str, dict]]) -> list[str]:
    return [
        obj["delta"]["type"]
        for _, obj in evs
        if obj.get("type") == "content_block_delta"
    ]


def _starts(evs: list[tuple[str, dict]]) -> list[dict]:
    return [obj for _, obj in evs if obj.get("type") == "content_block_start"]


def _message_delta(evs: list[tuple[str, dict]]) -> dict:
    got = [obj for _, obj in evs if obj.get("type") == "message_delta"]
    return got[0] if got else {}


def _status(case: dict) -> Any:
    return (case.get("expect") or {}).get("status")


def _assert_error_body(chk: Checker, case: dict, want_status: int,
                      want_type: str, message_part: str) -> None:
    body = case.get("our_json") or {}
    chk.eq(_status(case), want_status, "HTTP 状态")
    chk.eq((case.get("expect") or {}).get("content_type_prefix"),
           "application/json", "错误响应的 content-type")
    chk.eq(body.get("type"), "error", "错误体顶层 type")
    err = body.get("error") or {}
    chk.eq(err.get("type"), want_type, "error.type")
    chk.ok(
        err.get("type") in _ANTHROPIC_ERROR_TYPES,
        f"error.type 必须是 Anthropic 合法集合内的值，实际 {err.get('type')!r}",
    )
    chk.ok(
        message_part in str(err.get("message") or ""),
        f"错误文案应包含 {message_part!r}，实际 {err.get('message')!r}",
    )


def check_stream_text(chk: Checker, case: dict, pin: dict | None) -> None:
    evs = _events(case)
    names = [n for n, _ in evs]
    chk.eq(_status(case), 200, "HTTP 状态")
    chk.eq((case.get("expect") or {}).get("content_type_prefix"),
           "text/event-stream", "content-type")
    chk.ok(bool(evs), "应有 SSE 事件")
    chk.eq(names[0] if names else "", "message_start", "首个事件")
    chk.eq(names[-2:] if names else [], ["message_delta", "message_stop"], "收尾事件")
    chk.ok("error" not in names, "正常流不应出现 error 事件")
    chk.eq(_delta_types(evs),
           ["thinking_delta", "signature_delta", "text_delta", "text_delta"],
           "delta 类型序列（thinking 闭合前必须有 signature_delta）")
    starts = _starts(evs)
    chk.eq([s["index"] for s in starts], [0, 1], "内容块索引")
    chk.eq([s["content_block"]["type"] for s in starts], ["thinking", "text"],
           "内容块类型")
    text = "".join(
        obj["delta"].get("text", "")
        for _, obj in evs
        if obj.get("type") == "content_block_delta"
    )
    chk.eq(text, "你好，世界", "正文拼接")
    md = _message_delta(evs)
    chk.eq((md.get("delta") or {}).get("stop_reason"), "end_turn", "stop_reason")
    chk.eq(md.get("usage"), {"input_tokens": 3, "output_tokens": 4}, "usage")
    sig = [
        obj["delta"]["signature"]
        for _, obj in evs
        if obj.get("type") == "content_block_delta"
        and obj["delta"].get("type") == "signature_delta"
    ]
    chk.ok(bool(sig) and sig[0].startswith("webai2api_"), "thinking 块签名占位")


def check_stream_tool_use(chk: Checker, case: dict, pin: dict | None) -> None:
    evs = _events(case)
    chk.eq(_status(case), 200, "HTTP 状态")
    starts = _starts(evs)
    chk.eq(len(starts), 1, "只应有一个内容块")
    block = starts[0]["content_block"] if starts else {}
    chk.eq(block.get("type"), "tool_use", "块类型")
    chk.eq(block.get("id"), "call_z", "工具调用 id（应沿用上游 id）")
    chk.eq(block.get("name"), "write", "工具名")
    chk.eq(_delta_types(evs), ["input_json_delta", "input_json_delta"],
           "参数分片类型")
    partial = "".join(
        obj["delta"].get("partial_json", "")
        for _, obj in evs
        if obj.get("type") == "content_block_delta"
    )
    chk.eq(partial, '{"filePath": "a.txt"}', "参数分片拼接")
    try:
        parsed = json.loads(partial)
    except Exception:
        parsed = None
    chk.eq(parsed, {"filePath": "a.txt"}, "参数拼装后应为合法 JSON")
    chk.eq((_message_delta(evs).get("delta") or {}).get("stop_reason"), "tool_use",
           "stop_reason")


def check_stream_tool_use_parallel(chk: Checker, case: dict, pin: dict | None) -> None:
    evs = _events(case)
    starts = _starts(evs)
    chk.eq(len(starts), 2, "并行两条调用必须开两个 tool_use 块")
    chk.eq([s["index"] for s in starts], [0, 1], "块索引必须递增")
    chk.eq([s["content_block"]["name"] for s in starts], ["write", "read"],
           "第二条调用的 name 不能丢")
    chk.eq([s["content_block"]["id"] for s in starts], ["call_A", "call_B"],
           "两条调用 id")
    stops = [obj["index"] for _, obj in evs if obj.get("type") == "content_block_stop"]
    chk.eq(stops, [0, 1], "旧块必须先闭合")
    args: dict[int, str] = {}
    for _, obj in evs:
        if obj.get("type") == "content_block_delta" and \
                obj["delta"].get("type") == "input_json_delta":
            idx = obj["index"]
            args[idx] = args.get(idx, "") + obj["delta"]["partial_json"]
    chk.eq(json.loads(args.get(0, "{}")), {"filePath": "a.txt"}, "块0 参数")
    chk.eq(json.loads(args.get(1, "{}")), {"filePath": "b.txt"}, "块1 参数")
    chk.eq((_message_delta(evs).get("delta") or {}).get("stop_reason"), "tool_use",
           "stop_reason")


def check_tool_result_roundtrip(chk: Checker, case: dict, pin: dict | None) -> None:
    body = case.get("our_json") or {}
    chk.eq(_status(case), 200, "HTTP 状态")
    chk.eq(case.get("turn"), 2, "这是第二轮（回填轮）")
    chk.eq(body.get("type"), "message", "响应类型")
    chk.eq(body.get("content"), [{"type": "text", "text": "文件写好了"}], "正文块")
    chk.eq(body.get("stop_reason"), "end_turn", "stop_reason")
    chk.eq(body.get("usage"), {"input_tokens": 12, "output_tokens": 4}, "usage")
    chk.ok(bool(pin), "该 case 应有上游入参指纹")
    if not pin:
        return
    payload = pin["upstream_request"]
    roles = [m["role"] for m in payload["messages"]]
    chk.eq(roles, ["system", "user", "assistant", "tool"],
           "回填轮的消息角色序（tool_result 必须落到 role=tool）")
    tool_msgs = [m for m in payload["messages"] if m["role"] == "tool"]
    chk.eq(tool_msgs[0].get("tool_call_id"), "call_z", "tool_call_id 精确配对")
    chk.eq(tool_msgs[0].get("content"), "写入成功", "tool 结果正文")
    asst = [m for m in payload["messages"] if m["role"] == "assistant"][0]
    chk.eq(asst["tool_calls"][0]["id"], "call_z", "assistant.tool_calls[].id")
    chk.eq(json.loads(asst["tool_calls"][0]["function"]["arguments"]),
           {"filePath": "a.txt"}, "assistant tool_use input 回译")
    system = [m for m in payload["messages"] if m["role"] == "system"][0]
    chk.ok("webai2api" in str(system.get("content")),
           "客户端没带 system 时应补占位 system")
    chk.ok("tool_choice" not in payload, "未指定 tool_choice 时不得注入")


def check_system_prompt(chk: Checker, case: dict, pin: dict | None) -> None:
    body = case.get("our_json") or {}
    chk.eq(_status(case), 200, "HTTP 状态")
    chk.eq(body.get("content"), [{"type": "text", "text": "好的"}], "正文块")
    chk.eq(body.get("stop_reason"), "end_turn", "stop_reason")
    chk.ok(bool(pin), "该 case 应有上游入参指纹")
    if not pin:
        return
    systems = [
        m for m in pin["upstream_request"]["messages"] if m["role"] == "system"
    ]
    chk.eq(len(systems), 1, "只能有客户端那 1 条 system（占位不得挤进来）")
    chk.eq(systems[0]["content"] if systems else "", "客户的真实系统指令",
           "system 正文不得被占位替换")


def check_max_tokens(chk: Checker, case: dict, pin: dict | None) -> None:
    body = case.get("our_json") or {}
    chk.eq(_status(case), 200, "HTTP 状态")
    chk.eq(body.get("stop_reason"), "max_tokens",
           "finish_reason=length 必须映射成 max_tokens")
    chk.eq(body.get("content"), [{"type": "text", "text": "床前明月光，疑是地上霜"}],
           "正文块")
    chk.eq((body.get("usage") or {}).get("output_tokens"), 16, "output_tokens")
    chk.ok(bool(pin) and pin["upstream_request"].get("max_tokens") == 16,
           "max_tokens 应透传到上游")


def check_upstream_429(chk: Checker, case: dict, pin: dict | None) -> None:
    _assert_error_body(chk, case, 429, "rate_limit_error", "限流")
    chk.ok(_is_raise(case), "该 case 的上游 envelope 应是 raise")
    chk.ok(not (case.get("our_sse_chunks") or []),
           "非流式上游失败不应返回 SSE")
    # 失败后排除该账号再选一次 → 无可用账号 → 立即失败（不空转 5 次）
    picks = case.get("picks") or []
    chk.eq(len(picks), 2, "pick 次数（首轮 + 排除后重选）")
    chk.eq((picks[-1] or {}).get("return"), None, "第二次 pick 不应再返回同一账号")


def check_stream_upstream_auth(chk: Checker, case: dict, pin: dict | None) -> None:
    _assert_error_body(chk, case, 401, "authentication_error", "重新登录")
    chk.ok(not (case.get("our_sse_chunks") or []),
           "首块前失败必须回 JSON 错误，而不是已 200 的半截 SSE")


def check_models_list(chk: Checker, case: dict, pin: dict | None) -> None:
    body = case.get("our_json") or {}
    chk.eq(_status(case), 200, "HTTP 状态")
    chk.eq(body.get("object"), "list", "顶层 object")
    data = body.get("data") or []
    chk.ok(isinstance(data, list) and bool(data), "data 必须是非空数组")
    ids = [m.get("id") for m in data if isinstance(m, dict)]
    chk.eq(len(ids), len(data), "每个元素都应有 id")
    chk.eq(len(set(ids)), len(ids), "模型 id 不得重复")
    for m in data:
        chk.ok(m.get("object") == "model", f"{m.get('id')} 的 object 应为 model")
        chk.ok(str(m.get("owned_by") or "").endswith("-web"),
               f"{m.get('id')} 的 owned_by 应形如 <provider>-web")


def check_missing_messages(chk: Checker, case: dict, pin: dict | None) -> None:
    _assert_error_body(chk, case, 400, "invalid_request_error", "缺少 messages 字段")


def check_invalid_json(chk: Checker, case: dict, pin: dict | None) -> None:
    _assert_error_body(chk, case, 400, "invalid_request_error", "请求体不是合法 JSON")


def check_bad_key(chk: Checker, case: dict, pin: dict | None) -> None:
    _assert_error_body(chk, case, 401, "authentication_error", "API Key")
    chk.ok(not (pin or {}), "鉴权失败不得打上游")


# 预期「不经上游」的 case：请求在到达上游之前就被拒（鉴权/校验）或本来就不打上游
# （模型列表）。这些 case 必须没有上游帧，否则说明录制跑偏了。
NO_UPSTREAM_CASES = {
    "models_list",
    "messages_missing_messages",
    "messages_invalid_json_body",
    "messages_bad_key",
}

CHECKS = {
    "messages_stream_text": check_stream_text,
    "messages_stream_tool_use": check_stream_tool_use,
    "messages_stream_tool_use_parallel": check_stream_tool_use_parallel,
    "messages_tool_result_roundtrip": check_tool_result_roundtrip,
    "messages_system_prompt": check_system_prompt,
    "messages_max_tokens_truncation": check_max_tokens,
    "messages_upstream_error_429": check_upstream_429,
    "messages_stream_upstream_auth_error": check_stream_upstream_auth,
    "models_list": check_models_list,
    "messages_missing_messages": check_missing_messages,
    "messages_invalid_json_body": check_invalid_json,
    "messages_bad_key": check_bad_key,
}


# ── 回放主流程 ────────────────────────────────────────────

def load_pins(cases: list[dict]) -> dict[str, dict]:
    """上游入参指纹直接从 envelope.payload 取（与 03-golden-openai 同源）。"""
    out: dict[str, dict] = {}
    for case in cases:
        for env in case.get("upstream_frames") or []:
            payload = env.get("payload")
            if payload is not None:
                out[case["case"]] = {"case": case["case"],
                                     "upstream_request": payload}
                break
    return out


def replay_offline(cases: list[dict], pins: dict[str, dict]) -> tuple[int, int, list[str]]:
    """逐 case 断言 + 从 frames 重建比对。返回 (通过数, checks 数, 失败信息)。"""
    failures: list[str] = []
    passed = 0
    total_checks = 0
    for case in cases:
        name = case["case"]
        chk = Checker(name)
        check_fixture_integrity(case, chk)
        if case.get("our_sse_chunks"):
            # 传输分块也是基线的一部分（与 03 的 replay_line 同口径）：
            # 本网关一个 SSE 事件一次 yield，块数应等于事件数
            chk.eq(len(case["our_sse_chunks"]),
                   len(parse_sse("".join(case["our_sse_chunks"]))),
                   "SSE 传输分块数应等于事件数")
        fn = CHECKS.get(name)
        if fn is None:
            chk.ok(False, "没有登记断言函数")
        else:
            fn(chk, case, pins.get(name))
        frames = frames_of(case)
        if rebuildable(case):
            rebuilt_sse, rebuilt_json = rebuild(case)
            if case.get("our_sse_chunks"):
                chk.ok(bool(rebuilt_sse), "该 case 必须能从 upstream_frames 重建出流")
                compare_case_output(case, rebuilt_sse, None, chk)
            elif case.get("our_json") is not None:
                chk.ok(rebuilt_json is not None,
                       "该 case 必须能从 upstream_frames 重建出非流式响应")
                compare_case_output(case, "", rebuilt_json, chk)
            else:
                chk.ok(False, "case 既无流也无 JSON 输出")
        elif _is_raise(case):
            # 上游一开始就抛：网关链路才能还原（换号/错误映射），
            # 这里只留语义断言 + 整链路重录兜底
            chk.ok(True, "上游抛异常场景：不做 frames 重建")
        elif not frames:
            chk.ok(name in NO_UPSTREAM_CASES,
                   "没有上游帧的 case 必须属于白名单（拒答/列表类）")
        else:
            chk.ok(
                any(obj.get("error") for obj in _frame_objects(frames)),
                "既无法重建又不是「抛异常/带内错误」说明，fixture 不完整",
            )
        total_checks += chk.checks
        if chk.failures:
            failures.append(f"{name}: " + "；".join(chk.failures))
            print(f"FAIL {name}（{chk.checks} 项）")
        else:
            passed += 1
            print(f"PASS {name}（{chk.checks} 项断言）")
    return passed, total_checks, failures


def replay_through_app(fixture_dir: Path, quiet: bool = False) -> tuple[bool, str]:
    """整链路重录并字节比对（真实路由 + 假上游，不联网）。"""
    import record_golden

    logging.getLogger("webai2api").setLevel(logging.ERROR)
    logging.getLogger("webai2api.golden.anthropic").setLevel(logging.ERROR)
    with tempfile.TemporaryDirectory(prefix="wapi-golden-replay-") as tmp:
        out = Path(tmp) / "out"
        count, nbytes = record_golden.record_all(out, Path(tmp) / "db")
        diffs: list[str] = []
        want_bytes = (fixture_dir / MAIN_FILE).read_bytes()
        got_bytes = (out / MAIN_FILE).read_bytes()
        if want_bytes != got_bytes:
            diffs.append(first_diff(want_bytes.decode("utf-8"),
                                    got_bytes.decode("utf-8")))
        # 字段级比较（与 03 的 replay_line 同口径）：picks 逐项、
        # 上游调用序列、每帧 payload 深度相等。字节相等时这些必然相等，
        # 分开比是为了失败时能直接指出是「选号漂了」还是「上游入参漂了」。
        want_cases = {c["case"]: c for c in load_cases(fixture_dir / MAIN_FILE)}
        got_cases = {c["case"]: c for c in load_cases(out / MAIN_FILE)}
        for name, wc in want_cases.items():
            gc = got_cases.get(name)
            chk = Checker(name)
            if gc is None:
                chk.ok(False, "重录缺该 case")
            else:
                chk.eq(gc.get("picks"), wc.get("picks"), "picks 逐项")
                chk.eq(gc.get("upstream_frames"), wc.get("upstream_frames"),
                       "upstream_frames（含 payload）深度相等")
                chk.eq((gc.get("expect") or {}).get("upstream_calls"),
                       (wc.get("expect") or {}).get("upstream_calls"),
                       "upstream_calls 顺序")
                chk.eq(gc.get("expect"), wc.get("expect"), "expect 全字段")
            for f in chk.failures:
                diffs.append(f"{name}: {f}")
        if diffs:
            return False, (f"重录 {count} case（{nbytes} 字节）与基准不一致：\n"
                           + "\n".join(diffs))
    return True, f"重录 {count} 个 case（{nbytes} 字节）与基准逐字节一致"


def replay(fixture_dir: Path, offline_only: bool = False, quiet: bool = False
           ) -> tuple[bool, dict]:
    """公共入口（03-golden-openai 的 harness 合并时可直接调用）。"""
    cases = load_cases(fixture_dir / MAIN_FILE)
    pins = load_pins(cases)
    if not quiet:
        print(f"载入 {len(cases)} 个 case（{len(pins)} 条上游入参指纹）")
    passed, total_checks, failures = replay_offline(cases, pins)
    if not quiet:
        print(f"\n离线回放：{passed}/{len(cases)} 通过，断言 {total_checks} 项，"
              f"失败 {len(failures)}")
    app_ok, msg = True, "跳过"
    if not offline_only:
        app_ok, msg = replay_through_app(fixture_dir, quiet)
        if not quiet:
            print(f"整链路重录：{'OK' if app_ok else 'FAIL'} — {msg}")
        if not app_ok:
            failures.append(msg)
    ok = not failures
    if failures and not quiet:
        print("\n失败明细：")
        for f in failures:
            print(" - " + f)
    if ok and not quiet:
        print("\n全绿。")
    return ok, {
        "cases": len(cases),
        "passed": passed,
        "checks": total_checks,
        "through_app": app_ok,
        "failures": failures,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", default=str(FIXTURE_DIR), help="fixture 目录")
    ap.add_argument("--offline-only", action="store_true", help="跳过整链路重录")
    args = ap.parse_args(argv)
    ok, _summary = replay(Path(args.dir), offline_only=args.offline_only)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())