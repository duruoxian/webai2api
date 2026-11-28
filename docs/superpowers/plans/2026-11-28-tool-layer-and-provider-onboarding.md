# 工具适配层与站点接入 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增统一的 ToolProfile/ToolPipeline 工具层，把 kimi / chatglm / qwen / cantrust 四家伪桥接与 deepseek 原生全部收编，并让站点模型识别通过 Transport 契约统一。

**Architecture:** 声明式 `ToolProfile` 描述注入格式与解析口径；`ToolPipeline` 是唯一编排实现（注入 → 扣留 → 解析 → 回填）。各站点客户端保留自己的传输与会话语义，只把工具接线换成对 pipeline 的调用。Transport 协议服务新站点，配 `GenericPseudoClient` 基类。

**Tech Stack:** Python 3.12、FastAPI、pytest、stdlib `dataclasses`/`json`/`re`。不引入新依赖。

**Spec:** `docs/superpowers/specs/2026-11-28-tool-layer-and-provider-onboarding-design.md`

## Global Constraints

- Python `>=3.12`；不新增第三方依赖。
- 现有 73 个测试必须保持绿；**不允许**为了迁就新实现而修改既有断言。
- 配置读取永不抛出：文件缺失/损坏/字段非法 → 回退内置默认。
- Windows 兼容：热加载用「内容签名」而非 mtime（见 `models_config.load`）。
- OpenAI 响应形状不变：`tool_calls` 元素必须是 `{"id","type":"function","function":{"name","arguments"}}`。
- 注释与日志沿用项目现有中文风格，解释「为什么」而非「是什么」。

## Review Focus

- **空工具结果**：`role=tool` 的 content 为空时，必须渲染占位说明，否则模型以为未执行、原地重调。
- **半截标记**：流被对手掐断在 `<<<TOOL_CA` 时，绝不能把半截标记漏给客户端。
- **tool_choice=none**：既不注入工具清单也不解析调用，正文原样透传。
- **幻觉调用**：工具名不在清单内一律丢弃；参数名漂移按 schema 纠正，不得执行未知名字。
- **profile 写错**：非法 `mode`/`format`/`max_calls`/`accept` 必须回退内置并记 error，不得让整个工具层失效。

---

### Task 1: ToolProfile 与内置 5 份

**Files:**
- Create: `webai2api/tools/__init__.py`
- Create: `webai2api/tools/profile.py`
- Test: `tests/test_tool_profile.py`

**Interfaces:**
- Consumes: 无
- Produces: `ToolProfile`（frozen dataclass，字段见下）、`BUILTIN_PROFILES: dict[str, ToolProfile]`、`validate_profile(provider: str, raw: dict) -> ToolProfile | None`

```python
@dataclass(frozen=True)
class ToolProfile:
    provider: str
    mode: Literal["pseudo", "native"] = "pseudo"
    format: Literal["dsml", "tag", "marker", "json"] = "marker"
    marker: str = "<<<TOOL_CALL>>>"
    tag: str = "tool_call"
    accept: tuple[str, ...] = ("dsml", "tag", "marker", "json")
    result: Literal["tag", "dsml", "plain"] = "tag"
    stream_mode: Literal["delta", "snapshot"] = "delta"
    max_calls: int = 1
    one_call_per_turn: bool = True
    nudge: Literal["strict", "none"] = "strict"
    tool_choice_support: Literal["full", "none_only", "ignore"] = "full"
    reasoning_guard: bool = True
    prompt_template: str = ""      # TEMPLATES 的 key；空串=按 format 生成
```

- [ ] **Step 1: 写失败测试**

```python
def test_builtin_profiles_cover_five_providers():
    from webai2api.tools.profile import BUILTIN_PROFILES
    assert set(BUILTIN_PROFILES) == {"deepseek", "chatglm", "kimi", "qwen", "cantrust"}
    assert BUILTIN_PROFILES["deepseek"].mode == "native"
    assert BUILTIN_PROFILES["qwen"].format == "tag"
    assert BUILTIN_PROFILES["cantrust"].format == "marker"
    assert all(p.max_calls >= 1 for p in BUILTIN_PROFILES.values())

def test_validate_profile_rejects_bad_mode():
    from webai2api.tools.profile import validate_profile
    assert validate_profile("x", {"mode": "magic"}) is None
    assert validate_profile("x", {"format": "xml"}) is None
    assert validate_profile("x", {"max_calls": 0}) is None
    assert validate_profile("x", {"accept": []}) is None

def test_validate_profile_accepts_partial_override():
    from webai2api.tools.profile import validate_profile
    p = validate_profile("cantrust", {"format": "tag", "max_calls": 2})
    assert p is not None and p.format == "tag" and p.max_calls == 2
    assert p.provider == "cantrust"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_tool_profile.py -v`
Expected: `ModuleNotFoundError: No module named 'webai2api.tools'`

- [ ] **Step 3: 实现 `profile.py`**

内置值按 spec 7.2 表：deepseek `native/dsml/dsml`；chatglm `pseudo/marker/tag`；kimi `pseudo/dsml/dsml`；qwen `pseudo/tag/tag`；cantrust `pseudo/marker/tag`。`validate_profile` 只接受 dict，未知键忽略，非法值返回 `None`，合法则从对应内置 profile 派生（`dataclasses.replace`）。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_tool_profile.py -v`
Expected: 3 passed

---

### Task 2: profile 注册表与数据覆盖

**Files:**
- Create: `webai2api/tools/registry.py`
- Test: `tests/test_tool_profile.py`

**Interfaces:**
- Consumes: `ToolProfile`、`BUILTIN_PROFILES`、`validate_profile`
- Produces: `get_profile(provider: str) -> ToolProfile`、`all_profiles() -> dict[str, ToolProfile]`、`reload_profiles() -> dict[str, ToolProfile]`、`profiles_path() -> Path`

- [ ] **Step 1: 写失败测试**

```python
def test_missing_file_falls_back_to_builtin(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "profiles_path", lambda: tmp_path / "nope.json")
    assert registry.get_profile("qwen").format == "tag"

def test_override_applies_and_hot_reloads(tmp_path, monkeypatch):
    p = tmp_path / "tool_profiles.json"
    monkeypatch.setattr(registry, "profiles_path", lambda: p)
    p.write_text('{"version":1,"profiles":{"qwen":{"max_calls":2}}}', encoding="utf-8")
    assert registry.get_profile("qwen").max_calls == 2
    p.write_text('{"version":1,"profiles":{"qwen":{"max_calls":3}}}', encoding="utf-8")
    assert registry.get_profile("qwen").max_calls == 3

def test_unknown_provider_gets_safe_default(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "profiles_path", lambda: tmp_path / "nope.json")
    p = registry.get_profile("brand-new-site")
    assert p.mode == "pseudo" and p.format == "marker" and p.max_calls == 1

def test_broken_json_does_not_raise(tmp_path, monkeypatch):
    p = tmp_path / "tool_profiles.json"; p.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(registry, "profiles_path", lambda: p)
    assert registry.get_profile("kimi").format == "dsml"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_tool_profile.py -v`
Expected: `AttributeError: module 'webai2api.tools.registry' has no attribute ...`

- [ ] **Step 3: 实现 `registry.py`**

沿用 `models_config.load` 的内容签名缓存策略；路径 `paths.user_data_dir() / "tool_profiles.json"`。未注册的 provider 返回 `ToolProfile(provider=name)` 默认值。覆盖项经 `validate_profile` 校验，非法则整条丢弃并 `log.error`。

- [ ] **Step 4: 跑测试确认通过并跑全量**

Run: `python -m pytest tests/test_tool_profile.py -v && python -m pytest -q`
Expected: 新增 4 passed；全量仍绿

---

### Task 3: 注入模板

**Files:**
- Create: `webai2api/tools/prompts.py`
- Test: `tests/test_tool_prompts.py`

**Interfaces:**
- Consumes: `ToolProfile`
- Produces: `render_tools_prompt(tools: list, profile: ToolProfile) -> str`

- [ ] **Step 1: 写失败测试**

```python
TOOLS = [{"type": "function", "function": {
    "name": "read_file", "description": "读文件",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}]

def test_marker_profile_contains_exact_example():
    from webai2api.tools.prompts import render_tools_prompt
    from webai2api.tools.profile import BUILTIN_PROFILES
    out = render_tools_prompt(TOOLS, BUILTIN_PROFILES["cantrust"])
    assert '<<<TOOL_CALL>>>{"name":"tool_name","arguments":{"param":"value"}}' in out
    assert "read_file(path:string): 读文件" in out

def test_tag_profile_uses_hermes_tags():
    out = render_tools_prompt(TOOLS, BUILTIN_PROFILES["qwen"])
    assert "<tool_call>" in out and "</tool_call>" in out

def test_dsml_profile_has_cdata_example():
    out = render_tools_prompt(TOOLS, BUILTIN_PROFILES["kimi"])
    assert "<|DSML|tool_calls>" in out and "<![CDATA[" in out

def test_one_call_per_turn_rule_toggle():
    from dataclasses import replace
    p = replace(BUILTIN_PROFILES["cantrust"], one_call_per_turn=False)
    assert "EXACTLY ONE" not in render_tools_prompt(TOOLS, p)

def test_empty_tools_returns_empty_string():
    assert render_tools_prompt([], BUILTIN_PROFILES["kimi"]) == ""
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_tool_prompts.py -v`
Expected: `ModuleNotFoundError: webai2api.tools.prompts`

- [ ] **Step 3: 实现 `prompts.py`**

四个 format 各一套模板；`prompt_template` 非空时优先查 `TEMPLATES`（为迁移期逐字复刻现有各客户端的 prompt 文本预留）。工具行格式固定为 `- name(arg:type, ...): description`，与现有客户端一致。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_tool_prompts.py -v`
Expected: 5 passed

---

### Task 4: ToolPipeline 编排器

**Files:**
- Create: `webai2api/tools/pipeline.py`
- Test: `tests/test_tool_pipeline.py`

**Interfaces:**
- Consumes: `ToolProfile`、`render_tools_prompt`、`tool_bridge.*`
- Produces: `Prepared(system_section: str, turn_text: str)`、`FinishResult(calls: list[dict], content: str)`、`ToolPipeline(profile, tools=None, tool_choice=None, messages=None, first_turn=None)`，方法 `active` / `prepare()` / `feed(piece)` / `finish(text, native_calls=None)` / `render_results(messages=None)`

- [ ] **Step 1: 写失败测试**

```python
TOOLS = [{"type": "function", "function": {
    "name": "write", "description": "写文件",
    "parameters": {"type": "object", "properties": {"filePath": {"type": "string"},
                                                    "content": {"type": "string"}}}}}]

def _pipe(provider="cantrust", **kw):
    from webai2api.tools.pipeline import ToolPipeline
    from webai2api.tools.profile import BUILTIN_PROFILES
    return ToolPipeline(BUILTIN_PROFILES[provider], tools=TOOLS, **kw)

def test_tool_choice_none_bypasses_everything():
    p = _pipe(tool_choice="none")
    assert p.active is False
    prep = p.prepare()
    assert prep.system_section == ""
    assert p.feed("任意正文 { 花括号") == "任意正文 { 花括号"
    assert p.finish("任意正文").calls == []

def test_first_turn_returns_system_section():
    p = _pipe(messages=[{"role": "user", "content": "你好"}])
    prep = p.prepare()
    assert "<<<TOOL_CALL>>>" in prep.system_section
    assert prep.turn_text == "你好"

def test_parse_marker_call():
    p = _pipe()
    out = p.feed('<<<TOOL_CALL>>>{"name":"write","arguments":{"filePath":"a.md"}}')
    assert "TOOL_CALL" not in out
    res = p.finish(p._full_text())
    assert res.calls[0]["function"]["name"] == "write"
    assert json.loads(res.calls[0]["function"]["arguments"])["filePath"] == "a.md"
    assert res.content == ""

def test_hallucinated_tool_is_dropped():
    p = _pipe()
    p.feed('<<<TOOL_CALL>>>{"name":"rm_rf","arguments":{}}')
    assert p.finish(p._full_text()).calls == []

def test_arg_name_is_repaired():
    p = _pipe()
    p.feed('<<<TOOL_CALL>>>{"name":"write","arguments":{"path":"a.md"}}')
    args = json.loads(p.finish(p._full_text()).calls[0]["function"]["arguments"])
    assert args == {"filePath": "a.md"}

def test_half_marker_never_leaks():
    p = _pipe()
    first = p.feed("正文前")
    tail = p.feed("正文前<<<TOOL_CA")
    assert "TOOL" not in (first + tail)
    p.finish(p._full_text())
    assert "TOOL" not in p.finish(p._full_text()).content

def test_tool_result_increment_uses_profile_result_shape():
    msgs = [
        {"role": "user", "content": "写个文件"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "write", "arguments": '{"filePath":"a.md"}'}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": ""},
    ]
    p = _pipe(messages=msgs)
    text = p.render_results()
    assert "（工具执行完成，无输出）" in text

def test_native_mode_uses_upstream_calls():
    p = _pipe("deepseek")
    calls = [{"id": "c1", "type": "function",
              "function": {"name": "write", "arguments": '{"filePath":"a.md"}'}}]
    res = p.finish("", native_calls=calls)
    assert res.calls[0]["id"] == "c1"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_tool_pipeline.py -v`
Expected: `ModuleNotFoundError: webai2api.tools.pipeline`

- [ ] **Step 3: 实现 `pipeline.py`**

- `active`：`bool(tools)` 且 `tool_choice != "none"`。
- `prepare()`：first_turn 由 `tool_bridge.is_first_turn(messages)` 推导（显式传入优先）；首轮 `system_section=render_tools_prompt(...)`、`turn_text=最后一条 user 文本`；非首轮 `turn_text=render_results()`。
- `feed()`：按 `stream_mode` 选 `DeltaToolBuffer` / `ToolStreamBuffer`；opener 列表由 `accept` 生成（dsml→`DSML_TOOL_CALLS_OPEN`、tag→`<tag>`、marker→`marker`）。
- `finish()`：`mode=="native"` 且 `native_calls` 非空 → 直接白名单校验后返回；否则 `tool_bridge.parse_tool_calls(text, tools, tag=..., marker=..., dsml=..., limit=max_calls)`；正文走 `strip_tool_markup` + `scrub_marker_fragments` + `strip_truncated_marker_tail`。
- `_full_text()`：测试与调用方取扣留器累计文本的只读入口。
- `render_results()`：`tool_bridge.increment_text(messages, result_tag=..., dsml=(result=="dsml"))`。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_tool_pipeline.py -v`
Expected: 8 passed

---

### Task 5: 跨 profile 一致性矩阵

**Files:**
- Test: `tests/test_tool_layer_matrix.py`

**Interfaces:**
- Consumes: `ToolPipeline`、`BUILTIN_PROFILES`
- Produces: 回归护栏，无新接口

- [ ] **Step 1: 写测试**

参数化 `provider ∈ {kimi, chatglm, qwen, cantrust}` × `payload ∈ {规范标记, 裸 JSON, 漏闭合, 降级全角, 标记被拆两半, 空结果}`，断言：能解析的都必须解析出同名同参调用；不能解析的 `calls == []` 且 `content` 不残留标记字符。

- [ ] **Step 2: 跑测试**

Run: `python -m pytest tests/test_tool_layer_matrix.py -v`
Expected: 全 PASS（若失败，修 pipeline 而非放宽断言）

---

### Task 6: cantrust 迁移

**Files:**
- Modify: `webai2api/adapters/cantrust/client.py`（删除 `_tool_system_prompt` L33-55、改写 `_upstream_payload` L196-224、`chat_completion` L227-295、`stream_chat_completion` L298-379）
- Test: `tests/test_tool_pipeline.py`（复用）+ 现有 `tests/test_cantrust_*.py`

**Interfaces:**
- Consumes: `ToolPipeline`、`registry.get_profile("cantrust")`
- Produces: 行为等价的 `CanTrustClient`

- [ ] **Step 1: 记录基线**

Run: `python -m pytest tests/ -q -k cantrust`
Expected: 全绿，记录用例数与耗时

- [ ] **Step 2: 迁移实现**

`_tool_system_prompt` 改为 `pipeline.prepare().system_section`；`parse_tool_calls` / `strip_tool_markup` / `scrub_marker_fragments` 三处调用改为 `pipeline.finish()`；`required_nudge` 由 `profile.nudge` 决定是否重试。`_flatten_messages` 保留（它是 cantrust 的上游限制特例，不属于通用层）。

- [ ] **Step 3: 跑测试**

Run: `python -m pytest tests/ -q -k cantrust && python -m pytest -q`
Expected: 用例数与 Step 1 一致，全绿

---

### Task 7: qwen 迁移

**Files:**
- Modify: `webai2api/adapters/qwen/client.py`（删除 `_strip_tool_block` L109、`_parse_tool_calls` L121、`_tools_prompt` L179、`_inject_tools_system` L191、`_inject_tools_messages` L197；替换 L538/L755 注入与 L1014/L1120/L1167/L1200/L1329/L1434/L1485 解析调用）
- Test: 现有 `tests/test_qwen_*.py`

**Interfaces:**
- Consumes: `ToolPipeline`、`registry.get_profile("qwen")`
- Produces: 行为等价的 `QwenClient`

- [ ] **Step 1: 基线** — `python -m pytest tests/ -q -k qwen`，记录通过数与用例名
- [ ] **Step 2: 迁移** — 注入改 `pipeline.prepare()`；解析改 `pipeline.finish()`；`DeltaToolBuffer` 的构造改由 pipeline 内部持有；`require_marker=True` 的思考通道仍走 `tool_bridge.parse_tool_calls(..., require_marker=True)`（pipeline 提供 `finish(..., require_marker=True)` 透传参数）
- [ ] **Step 3: 全量** — `python -m pytest -q`，全绿且 qwen 用例数与基线一致

---

### Task 8: kimi 迁移

**Files:**
- Modify: `webai2api/adapters/kimi/client.py`（删除 `_tools_prompt` L215、`_tools_protocol` L239、`_inject_tools` L244、`_strip_tool_block` L260、`_parse_tool_calls` L270；替换 L687 注入与 L1159/L1229/L1264/L1286/L1389/L1446/L1497/L1550 解析）
- Test: 现有 `tests/test_kimi_*.py`

- [ ] **Step 1: 基线** — `python -m pytest tests/ -q -k kimi`
- [ ] **Step 2: 迁移** — 同上；kimi 的 `require_marker=True` 思考通道与 marker 兜底保持
- [ ] **Step 3: 全量** — `python -m pytest -q`

---

### Task 9: chatglm 迁移

**Files:**
- Modify: `webai2api/adapters/chatglm/client.py`（删除 `_tools_prompt` L209、`_inject_tools` L234、`_strip_tool_block` L286、`_parse_tool_calls` L300；替换 L896 注入与 L1195/L1379/L1427/L1526/L1582/L1635 解析）
- Test: 现有 `tests/test_chatglm_*.py`

- [ ] **Step 1: 基线** — `python -m pytest tests/ -q -k chatglm`
- [ ] **Step 2: 迁移** — 服务端原生 `tool_calls` part 优先逻辑保留在客户端，命中时直接走 `pipeline.finish(..., native_calls=...)`；未命中才走文本解析
- [ ] **Step 3: 全量** — `python -m pytest -q`

---

### Task 10: deepseek native 包裹 + 双跑比对

**Files:**
- Modify: `webai2api/adapters/deepseek/services/tool_calling.py`（仅加接缝，不改解析内部）
- Create: `tests/test_deepseek_dual_run.py`

**Interfaces:**
- Consumes: `ToolProfile(provider="deepseek", mode="native")`
- Produces: `deepseek_tool_profile()` 供客户端取 profile；解析行为零变化

- [ ] **Step 1: 写双跑测试**

同一批固定输入（从 `tests/fixtures/` 读，含 DSML 规范/降级/半截），分别调用现有 `parse_*` 与 `ToolPipeline(mode="native").finish(native_calls=...)`，断言 `calls` 逐字段相等。

- [ ] **Step 2: 跑测试** — 必须全绿才允许继续；任何 diff 即停，回报不一致项
- [ ] **Step 3: 接缝实现** — `tool_calling.py` 末尾加 `def profile(): return registry.get_profile("deepseek")`，客户端只读 profile；**不删**任何 DSML 解析函数（删除留到下一版）
- [ ] **Step 4: 全量** — `python -m pytest -q`

---

### Task 11: 模型识别统一

**Files:**
- Modify: `webai2api/model_discovery.py`（删除 4 个 `discover_*`，改 `register_all` 遍历注册）
- Modify: `webai2api/models_config.py`（`provider_for` 长前缀优先；新增 `register_provider(name, models)` 自动写 `prefixes`/`fallbacks`）
- Test: `tests/test_model_discovery_unified.py`

**Interfaces:**
- Consumes: `registry.all_profiles()`
- Produces: `models_config.register_provider(name: str, models: list[str]) -> None`

- [ ] **Step 1: 写失败测试**

```python
def test_register_provider_adds_prefix_and_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    models_config.register_provider("mysite", ["mysite-1", "mysite-2"])
    cfg = models_config.load(force=True)
    assert ["mysite", "mysite"] in cfg["prefixes"]
    assert cfg["fallbacks"]["mysite"] == "mysite-1"
    assert models_config.provider_for("mysite-1") == "mysite"

def test_longest_prefix_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(models_config, "config_path", lambda: tmp_path / "models.json")
    models_config.register_provider("q", ["q-1"]); models_config.register_provider("qwen", ["qwen-1"])
    assert models_config.provider_for("qwen-1") == "qwen"
```

- [ ] **Step 2: 跑测试确认失败** — `python -m pytest tests/test_model_discovery_unified.py -v`
- [ ] **Step 3: 实现** — `register_provider` 幂等（重复注册不重复追加）；`provider_for` 改为 `sorted(pairs, key=lambda p: -len(p[0]))`；`model_discovery.register_all` 遍历 `all_profiles()`，每家调 `Transport.list_models` 若可用，否则用本机数据
- [ ] **Step 4: 全量** — `python -m pytest -q`

---

### Task 12: 新站点模板与文档

**Files:**
- Create: `webai2api/transport.py`（`Event` 类型、`Transport` Protocol、`GenericPseudoClient` 基类）
- Create: `docs/adding-a-provider.md`
- Test: `tests/test_transport_contract.py`

**Interfaces:**
- Consumes: `ToolPipeline`、`registry.get_profile`
- Produces: `GenericPseudoClient(transport, profile)` 实现 `chat_completion` / `stream_chat_completion`，供新站点直接继承

- [ ] **Step 1: 写契约测试** — 用假 Transport（内存里产出 `text`/`finish` 事件）+ 默认 profile，断言 `GenericPseudoClient.stream_chat_completion` 能产出带 `tool_calls` 的 SSE 帧
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 实现 `transport.py` 与文档** — 文档给出「3 个必需方法 + 1 条 profile」的最小示例与自查清单
- [ ] **Step 4: 全量 + 收尾** — `python -m pytest -q`；确认 `docs/adding-a-provider.md` 里的示例可运行（示例代码即契约测试的假 Transport）
