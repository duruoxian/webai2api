"""工具层关键行为的离线探针（不建池、不发请求、不写 data/）。

用法：
    .venv-p0/Scripts/python.exe -I docs/refactor/checklist/tools/tool_layer_probe.py .

覆盖清单 §1 的七条：profile 校验、注入、流式扣留、白名单、结果预算、
漏参自愈、tool_choice=required。每条一行 PASS/FAIL。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
sys.path.insert(0, str(ROOT))

from webai2api.adapters import tool_bridge as tb  # noqa: E402
from webai2api.tools.pipeline import ToolPipeline  # noqa: E402
from webai2api.tools.profile import (  # noqa: E402
    BUILTIN_PROFILES, default_profile, validate_profile,
)
from webai2api.tools.prompts import render_tools_prompt  # noqa: E402

TOOLS = [
    {"type": "function", "function": {
        "name": "write", "description": "写文件" * 200,
        "parameters": {"type": "object", "required": ["filePath"],
                       "properties": {"filePath": {"type": "string"},
                                      "content": {"type": "string"}}}}},
    {"type": "function", "function": {
        "name": "bash",
        "parameters": {"type": "object", "required": ["command"],
                       "properties": {"command": {"type": "string"}}}}},
]

R: list[tuple[str, bool, str]] = []


def case(cid):
    def deco(fn):
        try:
            R.append((cid, True, str(fn() or "")))
        except AssertionError as exc:
            R.append((cid, False, str(exc) or "assert 失败"))
        except Exception as exc:  # noqa: BLE001
            R.append((cid, False, f"{type(exc).__name__}: {exc}"))
        return fn
    return deco


@case("T01")  # profile：未知平台兜底 + 内置表形状
def _():
    p = default_profile("no_such_site")
    assert (p.mode, p.format, p.accept, p.max_calls) == \
        ("pseudo", "marker", ("dsml", "tag", "marker", "json"), 1), p
    assert set(BUILTIN_PROFILES) == {"deepseek", "chatglm", "kimi", "qwen", "cantrust"}
    ds = BUILTIN_PROFILES["deepseek"]
    assert ds.mode == "native" and ds.accept == ("dsml",), ds
    assert BUILTIN_PROFILES["cantrust"].inject_scope == "request"
    return "5 内置 profile；未知平台→pseudo/marker/max_calls=1"


@case("T02")  # validate_profile：任一字段非法 → 整条 None
def _():
    assert validate_profile("x", {"result_budget": -1}) is None
    assert validate_profile("x", {"result_budget": True}) is None   # bool 不当 int
    assert validate_profile("x", {"max_calls": 0}) is None
    assert validate_profile("x", {"accept": ["dsml", "yaml"]}) is None
    assert validate_profile("x", {"format": "xml"}) is None
    assert validate_profile("x", {"one_call_per_turn": "yes"}) is None
    ok = validate_profile("chatglm", {"result_budget": 999, "accept": ["DSML", "marker"]})
    assert ok and ok.result_budget == 999 and ok.accept == ("dsml", "marker"), ok
    return "非法字段整条丢弃；合法覆盖替换且 accept 去重小写"


@case("T03")  # 注入：本机事实块 + 清单 + 截断 + 具名模板
def _():
    p = BUILTIN_PROFILES["chatglm"]
    txt = render_tools_prompt(TOOLS, p)
    assert "【本机事实" in txt, "缺本机事实块"
    assert "D:\\win_drx\\Desktop" in txt, "桌面真实路径未注入"
    assert "DSML" in txt and "write" in txt and "bash" in txt
    # 描述截断：250 字 + …
    assert ("写文件" * 200)[:250] + "…" in txt or "…" in txt
    assert render_tools_prompt([], p) == ""
    return f"注入 {len(txt)} 字符；空清单→空串；描述截断生效"


@case("T04")  # 旁路：tool_choice=none / 无 tools → 不注入不解析
def _():
    none_pipe = ToolPipeline(BUILTIN_PROFILES["kimi"], tools=TOOLS,
                             tool_choice="none",
                             messages=[{"role": "user", "content": "嗨"}])
    assert none_pipe.active is False
    assert none_pipe.prepare().system_section == ""
    assert none_pipe.finish("<<<TOOL_CALL>>>{\"name\":\"write\",\"arguments\":{}}").calls == []
    empty = ToolPipeline(BUILTIN_PROFILES["kimi"], tools=[])
    assert empty.active is False
    return "active=False → 系统段空、调用不解析"


@case("T05")  # 流式扣留：opener 跨 delta 拆分不外泄；表格行尾 | 不被吃
def _():
    buf = tb.DeltaToolBuffer([tb.DSML_TOOL_CALLS_OPEN])
    out = "".join(buf.feed_delta(p) for p in
                  ["正文", "\n<|DSM", "L|tool_calls>", "\n<|DSML|invoke"])
    assert out == "正文\n", repr(out)
    assert buf.opener_found and buf.text.endswith("<|DSML|invoke")
    # 无 opener 时，正文以单个 | 结尾：flush 不得吞掉
    plain = tb.DeltaToolBuffer([tb.DSML_TOOL_CALLS_OPEN],
                               fragment_re=tb.MARKER_FRAGMENT_RE)
    plain.feed_delta("| a | b |")
    assert plain.flush().endswith("|"), repr(plain.flush())
    return "opener 跨片扣住；表格行尾 | 保留"


@case("T06")  # 快照扣留：先回扣 opener 长度，complete opener 出现后停止放行
def _():
    buf = tb.ToolStreamBuffer(["<<<TOOL_CALL>>>"])
    a = buf.feed("一二三四")
    b = buf.feed("一二三四五")
    assert a == "" and b == "", (a, b)  # 16 字 opener 全扣
    c = buf.feed("一二三四五<<<TOOL_CALL>>>{\"name\":\"write\"}")
    assert c == "一二三四五", repr(c)
    assert buf.opener_found and buf.text.endswith('{"name":"write"}')
    return "未满 opener 长度→全扣；opener 出现后只放行其前缀"


@case("T07")  # 结果预算：≥256 头 60% / 尾 25% + 说明；<256 只截断
def _():
    text = "头" * 300 + "\n" + "尾" * 700
    out = tb.budget_text(text, 1000)
    assert out.startswith("头" * 300 + "\n"), out[:10]
    assert out.endswith("尾" * 250), out[-10:]
    assert "原文 1001 字符" in out and "保留开头 600" in out, out[300:420]
    assert tb.budget_text(text, 0) == text
    assert tb.budget_text(text, 10) == text[:10] + "\n…[已截断]…"
    assert tb.budget_text("短", 100) == "短"
    return "1000→头 600/尾 250；10→纯截断；0→不限制"


@case("T08")  # 回填：increment_text 空结果占位 + 尾部 user 拼接
def _():
    msgs = [
        {"role": "user", "content": "写文件"},
        {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": "write", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": ""},
        {"role": "user", "content": "继续"},
    ]
    out = tb.increment_text(msgs, result_tag="tool_result", budget=100)
    assert out.startswith('<tool_result tool="write">'), out
    assert "（工具执行完成，无输出）" in out and out.endswith("继续")
    dsml = tb.increment_text(msgs, dsml=True)
    assert dsml.startswith('<|DSML|tool_result call_id="call_1" name="write">'), dsml
    first = tb.increment_text([{"role": "user", "content": "首轮"}])
    assert first == "首轮"
    return "tag/dsml 两形态；空结果占位；首轮发最后 user"


@case("T09")  # 漏参：missing_required + incomplete_hint；坏 JSON=全缺
def _():
    calls = [{"id": "c1", "type": "function",
              "function": {"name": "write", "arguments": json.dumps({"content": "x"})}}]
    miss = tb.missing_required(calls, TOOLS)
    assert miss == [{"id": "c1", "name": "write", "missing": ["filePath"]}], miss
    hint = tb.incomplete_hint(miss)
    assert "filePath" in hint and "重新输出一次完整的工具调用" in hint
    bad = [{"id": "c2", "type": "function",
            "function": {"name": "write", "arguments": "not json"}}]
    assert tb.missing_required(bad, TOOLS)[0]["missing"] == ["filePath"]
    # pipeline 侧的包装：有缺参 → incomplete/retry_hint 非空
    pipe = ToolPipeline(BUILTIN_PROFILES["cantrust"], tools=TOOLS,
                        messages=[{"role": "user", "content": "x"}])
    fin = pipe.finish('<<<TOOL_CALL>>>{"name":"write","arguments":{"content":"x"}}')
    assert fin.incomplete and fin.retry_hint
    return "缺 filePath 被拦；坏 JSON 视为全缺；pipeline 带 retry_hint"


@case("T10")  # tool_choice=required：判据 + nudge 文本含平台示例
def _():
    assert tb.is_forced_tool_choice({"tool_choice": "required"})
    assert tb.is_forced_tool_choice({"tool_choice": {"type": "function",
                                                     "function": {"name": "write"}}})
    assert not tb.is_forced_tool_choice({"tool_choice": "auto"})
    assert not tb.is_forced_tool_choice({"tool_choice": "none"})
    d = tb.required_nudge(dsml=True)
    m = tb.required_nudge(marker="<<<TOOL_CALL>>>")
    g = tb.required_nudge(tag="tool_call")
    assert d.count("<|DSML|invoke") == 1 and "<<<TOOL_CALL>>>" in m and "<tool_call>" in g
    assert "必须调用一个工具" in d
    # profile.nudge=none 时客户端不得重试（cntrust 客户端读这个字段）
    assert validate_profile("x", {"nudge": "none"}).nudge == "none"
    return "required/函数对象→真；三种示例格式各自匹配"


@case("T11")  # 白名单：裸 JSON 兜底拒绝「工具定义回显」
def _():
    definition = json.dumps({"name": "write", "parameters": {
        "type": "object", "properties": {"filePath": {"type": "string"}}}})
    assert tb.parse_tool_calls(definition, TOOLS) == [], "定义回显被当调用"
    call = json.dumps({"name": "write", "arguments": {"filePath": "a"}})
    got = tb.parse_tool_calls("正文" + call, TOOLS)
    assert got and got[0]["function"]["name"] == "write", got
    stray = tb.stray_call_names('<tool_call>{"name":"edit_image","arguments":{}}'
                                "</tool_call>", TOOLS, tag="tool_call")
    assert stray == ["edit_image"], stray
    return "定义回显丢弃；裸 JSON 认调用；清单外名字进 stray"


@case("T12")  # 参数纠偏：唯一子串命中才改名（大写/变体）
def _():
    tool = TOOLS[0]
    fixed = tb._fix_arg_names({"FILEPATH": "a", "contents": "b"}, tool)
    assert fixed == {"filePath": "a", "contents": "b"}, fixed
    # 歧义（无命中）保持原样，不猜
    assert tb._fix_arg_names({"zzz": 1}, tool) == {"zzz": 1}
    args = tb.normalize_arguments("a.txt", {"function": {"parameters": {
        "properties": {"filePath": {"type": "string"}}}}})
    assert args == {"filePath": "a.txt"}, args
    return "唯一命中改名；单形参纯文本映射"


@case("T13")  # 会话指纹：首条 assistant 与 salt 都参与
def _():
    base = [{"role": "system", "content": "S"}, {"role": "user", "content": "你好"}]
    h0 = tb.conv_fingerprint(base, "m", "k")
    assert h0 == tb.conv_fingerprint(list(base), "m", "k")
    with_asst = base + [{"role": "assistant", "content": "回答"}]
    assert tb.conv_fingerprint(with_asst, "m", "k") != h0
    assert tb.conv_fingerprint(base, "m", "k", salt="glm|x|a,b") != h0
    assert tb.is_first_turn(base) is True and tb.is_first_turn(with_asst) is False
    return "同输入同哈希；加 assistant/salt 即变；首轮判定"


@case("T14")  # 续写接缝：重叠段剪掉、只放新内容
def _():
    trim = tb.SeamTrimmer("abcdef")
    out = trim.feed("cdefXYZ")
    assert out == "XYZ", repr(out)
    assert trim.committed == "XYZ"
    assert trim.finish() == ""
    return "复读 cdef 被剪，只下发 XYZ"


@case("T15")  # 控制标记清扫：</agent> / <|im_end|> / 孤立闭合括号
def _():
    dirty = "<|im_end|>答案</agent>\n\n}"
    clean = tb.scrub_control_tokens(dirty)
    assert "<|im_end|>" not in clean and "</agent>" not in clean, repr(clean)
    assert clean.strip() == "答案", repr(clean)
    assert tb.scrub_control_tokens("```\n}\n```") == "```\n}\n```"  # 代码块不动
    return "平台控制标记清空；代码块内的 } 保留"


@case("T16")  # 上游会话缓存：TTL / 轮次 / token 三条轮换 + 删除按 session
def _():
    from types import SimpleNamespace

    from webai2api.adapters.conv_cache import ConversationCache

    cfg = SimpleNamespace(session_cache_enabled=True, session_cache_ttl=60,
                          session_cache_max_size=2, max_turns_per_session=2,
                          max_tokens_per_session=100)
    events: list[str] = []
    cache = ConversationCache(config=cfg, logger=__import__("logging").getLogger("t"),
                              tag="t", id_field="conversation_id",
                              bump=events.append)
    cache.store("k1", "s1")
    assert cache.cached("k1") == ("s1", "")
    cache.store("k1", "s1")  # 第 2 轮
    assert cache.cached("k1") == ("", "")  # 达 2 轮 → 换新
    cache.store("k2", "s2", used_tokens=150)
    assert cache.cached("k2") == ("", "")  # token 超限
    cache.store("k1", "s1")
    assert cache.delete_by_session_id("s1") == 1
    assert ("stale" in events) and ("created" in events) and ("hit" in events), events
    return f"轮次/token/TTL 均轮换；events={sorted(set(events))}"


@case("T17")  # require_marker：思考通道只认完整标记块，裸 JSON 不提取
def _():
    bare = '{"name":"write","arguments":{"filePath":"a"}}'
    assert tb.parse_tool_calls(bare, TOOLS) != []          # 正文通道认裸 JSON
    assert tb.parse_tool_calls(bare, TOOLS, require_marker=True) == []
    marked = (tb.DSML_TOOL_CALLS_OPEN + "\n"
              + '<|DSML|invoke name="write">'
              + '<|DSML|parameter name="filePath"><![CDATA[a]]></|DSML|parameter>'
              + "</|DSML|invoke></|DSML|tool_calls>")
    assert tb.parse_tool_calls(marked, TOOLS, dsml=True, require_marker=True)
    return "裸 JSON 被 require_marker 挡住；完整 DSML 块仍提取"


for cid, ok, note in R:
    print(f"{cid} {'PASS' if ok else 'FAIL'} {note}")
n = sum(1 for _, ok, _ in R if ok)
print(f"SUMMARY {n}/{len(R)} passed")
sys.exit(0 if n == len(R) else 1)