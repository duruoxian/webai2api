"""DSML 解析器 15 条用例的执行脚本（离线，不访问任何线上站点）。

用法：
    .venv-p0/Scripts/python.exe docs/refactor/checklist/tools/dsml_15_cases.py .

每条用例只调用 webai2api/adapters/tool_bridge.py 的纯函数，不建池、不发请求。
输出格式：P01 PASS <说明> / FAIL <断言信息>；末尾一行汇总。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
sys.path.insert(0, str(ROOT))

from webai2api.adapters import tool_bridge as tb  # noqa: E402
from webai2api.tools.pipeline import ToolPipeline  # noqa: E402
from webai2api.tools.profile import BUILTIN_PROFILES  # noqa: E402

TOOLS = [{
    "type": "function",
    "function": {
        "name": "write",
        "description": "写文件",
        "parameters": {
            "type": "object",
            "required": ["filePath"],
            "properties": {
                "filePath": {"type": "string"},
                "content": {"type": "string"},
                "options": {"type": "object"},
            },
        },
    },
}, {
    "type": "function",
    "function": {
        "name": "bash",
        "parameters": {"type": "object", "required": ["command"],
                       "properties": {"command": {"type": "string"}}},
    },
}, {
    "type": "function",
    "function": {
        # P10 专用：形参名叫 a，避免 _fix_arg_names 的子串纠偏把 a 改名
        "name": "echo",
        "parameters": {"type": "object", "properties": {"a": {"type": "string"}}},
    },
}]

OPEN = tb.DSML_TOOL_CALLS_OPEN


def block(params: str, name: str = "write") -> str:
    return (f"{OPEN}\n  <|DSML|invoke name=\"{name}\">\n{params}\n"
            f"  </|DSML|invoke>\n</|DSML|tool_calls>")


def param(name: str, raw: str) -> str:
    return f'    <|DSML|parameter name="{name}">{raw}</|DSML|parameter>'


def args_of(call: dict) -> dict:
    return json.loads(call["function"]["arguments"])


RESULTS: list[tuple[str, bool, str]] = []


def case(cid: str):
    def deco(fn):
        try:
            note = fn() or ""
            RESULTS.append((cid, True, str(note)))
        except AssertionError as exc:
            RESULTS.append((cid, False, str(exc) or "assert 失败"))
        except Exception as exc:  # noqa: BLE001
            RESULTS.append((cid, False, f"{type(exc).__name__}: {exc}"))
        return fn
    return deco


# ── 1 基本形态：CDATA 多行 + JSON 免转义 ──────────────────────────
@case("P01")
def _():
    text = "好的，我来写。\n" + block(
        param("filePath", "<![CDATA[D:\\a.md]]>") + "\n" +
        param("content", '<![CDATA[第一行\n{"json": "not parsed"}\n]]>'))
    calls = tb.parse_dsml_tool_calls(text, TOOLS)
    assert len(calls) == 1, calls
    a = args_of(calls[0])
    assert a["filePath"] == "D:\\a.md", a
    assert a["content"] == '第一行\n{"json": "not parsed"}\n', a
    return "1 call; CDATA 内换行/花括号原样"


# ── 2 正文与调用共存：strip 保留正文、删净标记 ────────────────────
@case("P02")
def _():
    text = "前文\n" + block(param("filePath", "<![CDATA[a]]>")) + "\n后文"
    out = tb.strip_tool_markup(text, dsml=True)
    assert out.strip() == "前文\n\n后文", repr(out)
    assert "<|DSML|" not in out
    return "正文 前文/后文 保留、标记清空"


# ── 3 CDATA 终止符转义：a]]]]><![CDATA[>b → a]]>b ────────────────
@case("P03")
def _():
    text = block(param("content", "<![CDATA[a]]]]><![CDATA[>b]]>"))
    a = args_of(tb.parse_dsml_tool_calls(text, TOOLS)[0])
    assert a["content"] == "a]]>b", a
    r = tb.render_dsml_tool_result("write", "a]]>b", "call_1")
    assert "<![CDATA[a]]]]><![CDATA[>b]]>" in r, r
    return "解析与渲染双向转义对称"


# ── 4 嵌套 parameter → 对象 ────────────────────────────────────
@case("P04")
def _():
    text = block(param("options", param("depth", "3") +
                       param("mode", "<![CDATA[append]]>")))
    a = args_of(tb.parse_dsml_tool_calls(text, TOOLS)[0])
    assert a["options"] == {"depth": 3, "mode": "append"}, a
    return "嵌套 parameter → dict"


# ── 5 <item> → 数组 ─────────────────────────────────────────
@case("P05")
def _():
    text = block(param("options", '<|DSML|parameter name="tags">'
                       "<item>a</item><item>b</item></|DSML|parameter>"))
    a = args_of(tb.parse_dsml_tool_calls(text, TOOLS)[0])
    assert a["options"] == {"tags": ["a", "b"]}, a
    return "item 列表 → list"


# ── 6 JSON 字面量还原成原生类型 ─────────────────────────────────
@case("P06")
def _():
    text = block(param("content", "true") + param("options", '{"k": [1, 2]}'))
    a = args_of(tb.parse_dsml_tool_calls(text, TOOLS)[0])
    assert a["content"] is True, a
    assert a["options"] == {"k": [1, 2]}, a
    return "true→True、JSON 对象→dict"


# ── 7 无 CDATA 的纯文本值（Windows 路径）原样保留 ────────────────
@case("P07")
def _():
    text = block(param("filePath", "D:\\没有 CDATA.md"))
    a = args_of(tb.parse_dsml_tool_calls(text, TOOLS)[0])
    assert a["filePath"] == "D:\\没有 CDATA.md", a
    return "反斜杠路径不被吞"


# ── 8 白名单：清单外名字整条丢弃 ────────────────────────────────
@case("P08")
def _():
    text = block(param("filePath", "<![CDATA[a]]>"), name="rm_rf")
    assert tb.parse_dsml_tool_calls(text, TOOLS) == []
    assert tb.parse_tool_calls(text, [], dsml=True) == []
    return "未知工具名 → []; 空清单 → []"


# ── 9 名字漂移归一：大小写 / - _ . 互变 ─────────────────────────
@case("P09")
def _():
    allowed = tb.tool_names(TOOLS)
    assert tb.resolve_tool_name("Write", allowed) == "write"
    assert tb.resolve_tool_name("BASH", allowed) == "bash"
    assert tb.resolve_tool_name("Read-Thu", allowed) == ""
    text = block(param("command", "<![CDATA[ls]]>"), name="Bash")
    calls = tb.parse_dsml_tool_calls(text, TOOLS)
    assert calls and calls[0]["function"]["name"] == "bash", calls
    return "Write→write、Bash→bash；无命中→丢弃"


# ── 10 同名嵌套 parameter：外层取内层对象，不提前配对 ───────────
@case("P10")
def _():
    inner = ('<|DSML|parameter name="a"><![CDATA[x]]></|DSML|parameter>')
    text = block('<|DSML|parameter name="a">' + inner + '</|DSML|parameter>',
                 name="echo")
    a = args_of(tb.parse_dsml_tool_calls(text, TOOLS)[0])
    assert a["a"] == {"a": "x"}, a
    return "同名嵌套 → {'a': {'a': 'x'}}，闭合成对"


# ── 11 缺 </parameter>：值截到下一条 DSML 边界，不吞下一条标签 ────
@case("P11")
def _():
    broken = ('<|DSML|parameter name="command"><![CDATA[python a.py]]>'
              '<|DSML|parameter name="timeout">5</|DSML|parameter>')
    text = block(broken, name="bash")
    calls = tb.parse_dsml_tool_calls(text, TOOLS)
    assert len(calls) == 1, calls
    a = args_of(calls[0])
    assert "DSML" not in a["command"], a
    assert a["command"] == "python a.py", a
    return f"command={a['command']!r}（未被后一条标签污染）"


# ── 12 全角降级残片 <｜<｜place▁holder▁no▁572｜>｜ ...> 从参数值里整段删除，两侧正文都留 ──
@case("P12")
def _():
    # 残片 = 降级标记核心 + 最多 300 字符 + '>'：整段删除，两侧内容保留
    got = tb._strip_marker_residue("python a.py<｜｜DSML｜｜ parameter name=\"w\">D:\\study")
    assert got == "python a.pyD:\\study", got
    # Markdown 表格行与普通 < 不得被误删（无 DSML 字样直接原样返回）
    keep = "| a | b |\nif a < b: pass"
    assert tb._strip_marker_residue(keep) == keep
    return "残片整段删除（两侧粘连，见清单 §1.4 注意项）；表格行不动"


# ── 13 漏写根闭合标签：解析退化到文末，strip 从 opener 截断 ──────
@case("P13")
def _():
    text = ('前文\n' + OPEN + '\n<|DSML|invoke name="write">'
            + param("filePath", "<![CDATA[a]]>") + "\n</|DSML|invoke>")
    calls = tb.parse_dsml_tool_calls(text, TOOLS)
    assert len(calls) == 1, calls
    out = tb.strip_tool_markup(text, dsml=True)
    assert out == "前文", repr(out)
    return "无根闭合仍解析；正文止于 opener"


# ── 14 病态输入护栏：深嵌套折叠、开标签洪泛放弃、耗时 < 2s ───────
@case("P14")
def _():
    deep = '<|DSML|parameter name="a">' * 600 + "v" + "</|DSML|parameter>" * 600
    t0 = time.time()
    calls = tb.parse_dsml_tool_calls(OPEN + '<|DSML|invoke name="write">'
                                     + deep + "</|DSML|invoke>"
                                     + "</|DSML|tool_calls>", TOOLS)
    assert isinstance(calls, list)
    assert time.time() - t0 < 2, time.time() - t0
    flood = OPEN + '<|DSML|invoke name="write">' * 20000
    t1 = time.time()
    assert tb.parse_dsml_tool_calls(flood, TOOLS) == []
    assert tb.strip_tool_markup("前文" + flood, dsml=True) == "前文"
    assert time.time() - t1 < 2, time.time() - t1
    return "600 层不爆栈；20000 开标签 2s 内放弃"


# ── 15 一轮一个调用 + 压平往返（render→parse 语义等价）──────────
@case("P15")
def _():
    two = block(param("filePath", "<![CDATA[a]]>")) + block(
        param("filePath", "<![CDATA[b]]>"))
    assert len(tb.parse_dsml_tool_calls(two, TOOLS)) == 1
    src = [{"id": "call_a", "type": "function",
            "function": {"name": "write",
                         "arguments": json.dumps({"filePath": "a.txt",
                                                  "content": "多行\n内容"},
                                                 ensure_ascii=False)}}]
    back = tb.parse_dsml_tool_calls(tb.render_dsml_assistant_tool_calls(src), TOOLS)
    a = args_of(back[0])
    assert a == {"filePath": "a.txt", "content": "多行\n内容"}, a
    # pipeline 级：chatglm 的 accept 含 dsml+marker+json，一轮仍只出 1 个
    pipe = ToolPipeline(BUILTIN_PROFILES["chatglm"], tools=TOOLS,
                        messages=[{"role": "user", "content": "写"}])
    fin = pipe.finish("好\n" + two)
    assert len(fin.calls) == 1, fin.calls
    return "limit=1；render→parse 参数等价；pipeline 收口一致"


for cid, ok, note in RESULTS:
    print(f"{cid} {'PASS' if ok else 'FAIL'} {note}")
passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"SUMMARY {passed}/{len(RESULTS)} passed")
sys.exit(0 if passed == len(RESULTS) else 1)