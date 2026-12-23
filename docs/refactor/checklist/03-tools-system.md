# 03 · 工具层与系统面行为清单

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

> 目的：把「现在能跑通」的行为固化成可逐条核对的清单，供 Rust 侧重写时做等价性验收。
> 口径：每条形如 **行为 → 证据（文件:行）→ 用例（已跑的测试/探针）→ Rust 要点**。
> 只读现有源码，未改动任何既有文件；新增内容全部落在 `docs/refactor/checklist/`。

## 0. 范围、证据与运行记录

**覆盖文件（16/16）**

| 组 | 文件 |
|---|---|
| 工具层 | `webai2api/tools/pipeline.py`、`profile.py`、`prompts.py`、`registry.py` |
| 桥接 | `webai2api/adapters/tool_bridge.py`、`reasoning_bridge.py`、`conv_cache.py` |
| 账号/登录 | `webai2api/login.py`、`login_webview.py`、`health.py` |
| 面板/系统 | `webai2api/admin_api.py`、`system_api.py`、`autostart.py`、`tray.py` |
| 存储 | `webai2api/store.py` |

**新增探针（都在 `docs/refactor/checklist/tools/`，均已真跑）**

- `dsml_15_cases.py` —— DSML 解析器 15 条用例（文末清单的执行体）
- `tool_layer_probe.py` —— 工具层 17 条行为探针（T01–T17）
- `store_system_probe.py` —— 存储/系统面 13 条探针（S01–S13）
- 所有探针用 `tempfile` 建临时库，**不碰 `data/`**；`system_api` 用进程内 `TestClient`，未启动 8800/8801 常驻服务；未调用 `/system/shutdown`（它会 `os._exit(0)`）与 `autostart.enable()`（会写 `HKCU\Run`）。

**运行记录（真实输出，截断）**

1) `./.venv-p0/Scripts/python.exe -m pytest tests/test_dsml_tools.py tests/test_tool_bridge.py tests/test_tool_pipeline.py tests/test_tool_profile.py tests/test_tool_prompts.py tests/test_tool_required_args.py tests/test_tool_result_budget.py tests/test_tool_layer_matrix.py tests/test_reasoning_bridge.py -q`

```
........................................................................ [ 48%]
........................................................................ [ 97%]
...                                                                      [100%]
147 passed in 0.29s
```

2) 同上跑 `test_tool_bridge_param_degraded / test_tool_heal_wiring / test_tool_prompt_trim / test_login_cookie_merge / test_autostart / test_glm_native_tools / test_login_cleanup`

```
.............................................                            [100%]
45 passed in 1.36s
```

3) `python.exe -I docs/refactor/checklist/tools/dsml_15_cases.py .`

```
P01 PASS 1 call; CDATA 内换行/花括号原样
P02 PASS 正文 前文/后文 保留、标记清空
P03 PASS 解析与渲染双向转义对称
P04 PASS 嵌套 parameter → dict
P05 PASS item 列表 → list
P06 PASS true→True、JSON 对象→dict
P07 PASS 反斜杠路径不被吞
P08 PASS 未知工具名 → []; 空清单 → []
P09 PASS Write→write、Bash→bash；无命中→丢弃
P10 PASS 同名嵌套 → {'a': {'a': 'x'}}，闭合成对
P11 PASS command='python a.py'（未被后一条标签污染）
P12 PASS 残片整段删除（两侧粘连，见清单 §1.4 注意项）；表格行不动
P13 PASS 无根闭合仍解析；正文止于 opener
P14 PASS 600 层不爆栈；20000 开标签 2s 内放弃
P15 PASS limit=1；render→parse 参数等价；pipeline 收口一致
SUMMARY 15/15 passed
```

4) `python.exe -I docs/refactor/checklist/tools/tool_layer_probe.py .`

```
T01 PASS 5 内置 profile；未知平台→pseudo/marker/max_calls=1
T02 PASS 非法字段整条丢弃；合法覆盖替换且 accept 去重小写
T03 PASS 注入 1322 字符；空清单→空串；描述截断生效
T04 PASS active=False → 系统段空、调用不解析
T05 PASS opener 跨片扣住；表格行尾 | 保留
T06 PASS 未满 opener 长度→全扣；opener 出现后只放行其前缀
T07 PASS 1000→头 600/尾 250；10→纯截断；0→不限制
T08 PASS tag/dsml 两形态；空结果占位；首轮发最后 user
T09 PASS 缺 filePath 被拦；坏 JSON 视为全缺；pipeline 带 retry_hint
T10 PASS required/函数对象→真；三种示例格式各自匹配
T11 PASS 定义回显丢弃；裸 JSON 认调用；清单外名字进 stray
T12 PASS 唯一命中改名；单形参纯文本映射
T13 PASS 同输入同哈希；加 assistant/salt 即变；首轮判定
T14 PASS 复读 cdef 被剪，只下发 XYZ
T15 PASS 平台控制标记清空；代码块内的 } 保留
T16 PASS 轮次/token/TTL 均轮换；events=['created', 'hit', 'stale']
T17 PASS 裸 JSON 被 require_marker 挡住；完整 DSML 块仍提取
SUMMARY 17/17 passed
```

5) `python.exe -I docs/refactor/checklist/tools/store_system_probe.py .`

```
S01 PASS 5 表 + usage_log 7 个显式索引
S02 PASS journal_mode=wal synchronous=1
S03 PASS 12 个旧列补齐（accounts 6 / api_keys 3 / usage_log 3）；旧 Key 可读
S04 PASS 删 1 条过期用量 + 1 个过期日；retain=0 空转
S05 PASS 快照 1 行可读；4 旧份保留到 2 份（keep=2）
S06 PASS -wal 1977632B → 0B
S07 PASS ON CONFLICT 累加 → 5；get_many 单次往返含默认值
S08 PASS profile dict→JSON；局部更新不动 token/cookie；删净
S09 PASS UA/device/platform/cookie/ch-ua 同源；缺 profile 回退 Firefox、无 hints
S10 PASS False 属性→跳过；pool_of 抛错→放行；无 pool_of→profile.recording
S11 PASS system/clean(0 拒绝、7 删 1)/logs/errors 全通；shutdown 未调用
S12 PASS 8 线程 × 20 条 = 160 行，无死锁
S13 PASS is_enabled=False；命令带 --background；enable/disable 未执行
SUMMARY 13/13 passed
```

---

## 1. 工具层

### 1.0 会话边界（工具链路的地基）

#### E01 · 会话指纹 `conv_fingerprint` / 单条正文指纹 `assistant_fingerprint`

- 行为：会话 key = SHA1(`system[:200] ␀ 首条user[:500] ␀ 首条assistant[:200] ␀ model ␀ key_id ␀ salt`)。首条 assistant 用「tool_calls 规范化 JSON（key 排序）」或「剥标记+空白折叠后的正文」参与哈希，保证「我们发出的调用」与「客户端回传的历史」指纹一致。
- 证据：`webai2api/adapters/tool_bridge.py:120-155`（组装与哈希）、`:85-117`（两条归一分支）、`:107-117`（文本侧剥 DSML 再折叠空白）。
- 用例：`tools/tool_layer_probe.py T13`（同输入同哈希；加 assistant 或 salt 即变）——已跑 PASS。
- Rust：用 `sha1(system[..200] + 0x00 + user[..500] + 0x00 + asst[..200] + 0x00 + model + 0x00 + key + 0x00 + salt)`，assistant 分支必须复刻「tool_calls→排序键 JSON」与「文本→去标记+空白折叠」两条归一，否则跨语言指纹对不上、会话全 miss。

#### E02 · 首轮判定 `is_first_turn`

- 行为：messages 里没有任何 `role=assistant` 即首轮；首轮**必须新建上游会话、绝不复用缓存**（不同客户端新会话的首轮指纹常相同）。
- 证据：`webai2api/adapters/tool_bridge.py:184-195`；调用点 `chatglm/client.py:1060-1064`、`qwen/client.py:732-736`。
- 用例：`tools/tool_layer_probe.py T13`（`is_first_turn` 真/假两侧）——已跑 PASS。
- Rust：首轮与「缓存未命中」要分成两个概念实现，首轮分支在建会话前短路缓存查询。

#### E03 · 续写接缝剪除 `SeamTrimmer`

- 行为：模型「继续」常把断点前最后一段逐字重说。增量开头只要「出现在尾巴里」就继续扣住；分叉时提交最长「尾巴后缀 == 增量前缀」重叠，只下发新内容；窗口 `SEAM_WINDOW=200`。
- 证据：`webai2api/adapters/tool_bridge.py:1542-1587`（窗口与类）、`:1565-1583`（重叠判定）。
- 用例：`tools/tool_layer_probe.py T14`（tail=`abcdef`、增量 `cdefXYZ` → 只下发 `XYZ`，`finish()` 空串）——已跑 PASS。
- Rust：保留 `SEAM_WINDOW=200` 与「先判 `lead ⊆ tail` 继续扣，否则求最长重叠」的顺序；剪掉的字节必须逐字等于已发内容（无损性不变式）。

#### E04 · 长停顿 keepalive 与平台控制标记清扫

- 行为：长停顿按 1s 分片，每片先发 SSE 注释帧 `": keepalive\n\n"`（客户端不可见，网关不当作内容）。正文里漏出的 `</agent>`、`<|im_end|>`、`<|im_start|>` 等模板特殊 token 必须清掉；剥完调用后只剩「空行 + 孤立 `}`/`]`」的尾巴也要清。
- 证据：`webai2api/adapters/tool_bridge.py:64-82`（keepalive）、`:1450-1466`（控制标记正则 + 末尾孤立括号）、调用点 `pipeline.py:190`。
- 用例：`tools/tool_layer_probe.py T15`（`<|im_end|>答案</agent>\n\n}` → `答案`；代码块里的 `}` 不动）——已跑 PASS。
- Rust：keepalive 走 SSE 注释帧不要发空 data；控制标记用「白名单式枚举 token」而不是泛化 `<|...|>`，避免误删正文。

### 1.1 profile 声明

#### E05 · `ToolProfile` 字段面与内置五份

- 行为：一个 provider 一份声明：`mode`(pseudo/native)、`format`(注入用)、`accept`(解析认的格式集合)、`result`(回填形状 tag/dsml/plain)、`stream_mode`(delta/snapshot)、`inject_scope`(session/request)、`max_calls`(默认 1)、`result_budget`(字符)、`one_call_per_turn`、`nudge`(strict/none)、`tool_choice_support`、`reasoning_guard`、`tool_line_style`、`prompt_template`。内置：deepseek=native/dsml/16000；chatglm=dsml/tag/12000/verbose/`glm_dsml`；kimi=dsml/dsml/12000/`kimi_dsml`；qwen=tag/tag/12000/json/`qwen_hermes`；cantrust=marker/tag/`inject_scope=request`/16000。
- 证据：`webai2api/tools/profile.py:35-66`（字段）、`:71-97`（五份内置）。
- 用例：`tools/tool_layer_probe.py T01`（五家键集合、deepseek native+accept 仅 dsml、cantrust request 作用域）——已跑 PASS；`tests/test_tool_profile.py::test_builtin_profiles_cover_five_providers` 同批 147 passed。
- Rust：profile 用 `enum Mode/Format/ResultShape/StreamMode` 建模，禁止字符串散落；内置表用 `const` 五条，字段默认值与 Python 逐一对照。

#### E06 · `format` 与 `accept` 分离；覆盖文件 + 整条丢弃 + 内容签名热加载

- 行为：注入只给一种格式（模型照抄更稳），解析接受多种（写歪也不丢调用）。`data/tool_profiles.json` 的 `profiles` 可覆盖字段或新增平台；任一字段类型/取值非法 → **整条** `None`，调用方沿用内置并记 error，绝不抛异常。热加载按「内容长度 + hash」判签名（Windows mtime 精度不足）。
- 证据：`webai2api/tools/profile.py:9-13`（设计说明）、`:108-208`（逐字段校验；`bool` 不当 int 见 `:189-200`）；`webai2api/tools/registry.py:26-66`（路径、签名、解析失败回退、非法条目丢弃）。
- 用例：`tools/tool_layer_probe.py T02`（`result_budget=-1/True`、`max_calls=0`、`accept=["dsml","yaml"]` 全 None；合法覆盖生效且 accept 去重小写）——已跑 PASS；`tests/test_tool_profile.py`（8 条：缺文件/坏 JSON/非法条目/热加载）——147 passed。
- Rust：解析后做全字段校验再「整体替换或整体丢弃」；热加载签名用 `(len, hash)` 而不是 mtime，file-watcher 只做触发。

#### E07 · 注入作用域：`session` 只首轮、`request` 每轮

- 行为：有状态网页会话只在首轮注入清单（会话记得）；无状态 OpenAI 兼容上游（cantrust）每次请求都带完整清单。`ToolPipeline.prepare()` 在 `first_turn || inject_scope=="request"` 时返回 `system_section`，否则返回增量文本。
- 证据：`webai2api/tools/pipeline.py:81-90`；`profile.py:52-54`。
- 用例：`tools/tool_layer_probe.py T04`（无工具/`tool_choice=none` 时 `prepare().system_section==""`）——已跑 PASS；`tests/test_tool_pipeline.py::test_request_scope_injects_every_turn`、`::test_first_turn_returns_system_section`、`::test_non_first_turn_returns_increment`——147 passed。
- Rust：把「是否注入」收敛到 pipeline 一个函数，客户端不得各自判断；`inject_scope` 用枚举。

### 1.2 注入

#### E08 · 通用模板：四形态示例 + 单位 + 只输出规则

- 行为：按 `format` 生成 `marker/tag/json/dsml` 四种示例与「EXACTLY ONE line/block/JSON object/DSML block」量词；DSML 额外要求「字符串放 CDATA、不要转义引号换行」。
- 证据：`webai2api/tools/prompts.py:25-55`（示例/单位/规则）、`:203-235`（拼装）。
- 用例：`tools/tool_layer_probe.py T03`（注入 1322 字符、含 DSML 与工具名）——已跑 PASS；`tests/test_tool_prompts.py::test_marker_profile_contains_exact_example` 等——147 passed。
- Rust：模板文本逐字对齐（客户端靠它教模型格式），量词随 `one_call_per_turn` 切换。

#### E09 · 具名模板注册（平台专属指令就近维护）

- 行为：适配器导入时 `register_template(name, fn)` 注册 `glm_dsml` / `kimi_dsml` / `qwen_hermes`；`render_tools_prompt` 命中 `profile.prompt_template` 时用「本机事实 + 具名模板」，未命中走通用模板。避免 prompts ⇄ client 循环导入。
- 证据：`webai2api/tools/prompts.py:57-58`、`:80-81`、`:209-211`；注册点 `chatglm/client.py:265-272`、`kimi/client.py:217-223`、`qwen/client.py:168-172`。
- 用例：`tests/test_tool_prompts.py::test_qwen_registered_template_uses_json_schema_lines`、`::test_dsml_profile_has_cdata_example`——147 passed。
- Rust：注册表用 `HashMap<&str, fn(&[Tool], &Profile)->String>`，在平台模块初始化时插入；渲染入口唯一。

#### E10 · 本机事实块（身份锚定，防「沙盒叙事」幻觉）

- 行为：所有平台注入前置一段「本机事实」：真实桌面路径（读注册表 `User Shell Folders\Desktop`，本机实测 `<desktop>`）、工具直连本机磁盘、写文件必须落盘并验证、禁止「隔离环境/环境的文件区/请你自己下载」等话术、清单外工具名不存在。结果缓存进程内。
- 证据：`webai2api/tools/prompts.py:145-168`（桌面路径）、`:171-200`（事实块文本与缓存）、`:211`（拼接位置）。
- 用例：`tools/tool_layer_probe.py T03`（断言含 `<desktop>`）——已跑 PASS；`tests/test_tool_prompts.py::test_local_facts_bans_sandbox_narrative`——147 passed。
- Rust：桌面路径用 `SHGetKnownFolderPath(FOLDERID_Desktop)`，不要拼 `%USERPROFILE%\Desktop`；事实块作为 `OnceLock<String>` 缓存。

#### E11 · 工具清单三种写法 + 描述截断（250/100）

- 行为：`compact` = `- name(arg:type): desc`；`verbose` = `- name: desc` + 缩进参数行（必填标注「（必填）」）；`json` = 每行一个完整 schema（含嵌套参数描述截断）。工具描述 >250 字截断加 `…`，参数描述 >100 字截断——防止 agent 客户端整篇文档把网页上下文烧穿。
- 证据：`webai2api/tools/prompts.py:69-77`（阈值与 `_clip`）、`:84-142`（三分支）。
- 用例：`tools/tool_layer_probe.py T03`（描述截断生效）——已跑 PASS；`tests/test_tool_prompt_trim.py`（5 条，含 json 嵌套）——45 passed。
- Rust：截断按**字符**（Unicode scalar）计，不是字节；json 分支要深拷贝再替换 description，不能原地改调用方 schema。

#### E12 · 会话盐：工具清单 + 提示词版本进入指纹

- 行为：GLM 的 `_tool_salt = "glm|PROMPT_VERSION|排序后的工具名"` 作为 `conv_fingerprint` 的 salt。清单或提示词一变，旧上游会话立即作废、重新注入；否则模型手里是过时工具表（实测会调平台原生 `edit_image`）。
- 证据：`webai2api/adapters/chatglm/client.py:713-725`；`PROMPT_VERSION` 在 `tools/prompts.py:62`；用法 `chatglm/client.py:709-713`、`:1581-1587`。
- 用例：无独立离线用例（仅静态核对 `conv_fingerprint` salt 参与哈希由 `T13` 覆盖）——salt 装配未单独运行。
- Rust：salt 由平台常量 + 排序后的工具名集合生成，且**必须**进入会话 key；提示词版本号变更要能一键让旧会话失效。

### 1.3 流式扣留

#### E13 · 两种扣留口径：全文快照 `ToolStreamBuffer` / 增量 `DeltaToolBuffer`

- 行为：同一套状态机，两种喂法。快照口径每次喂全文、输出「可安全下发的前缀」（会回扣尾部，非单调）；增量口径累计增量，输出单调。链路纪律：**前缀差只对单调全量做**，扣留器必须用增量口径；快照口径嵌在前缀差链里会错位咬字。
- 证据：`webai2api/adapters/tool_bridge.py:1297-1421`（`_ToolHoldBuffer`）、`:1510-1521`（快照）、`:1524-1536`（增量）；纪律注释 `chatglm/client.py:1902-1905`。
- 用例：`tools/tool_layer_probe.py T05`（增量：`正文`+`\n<|DSM`+`L|tool_calls>`+`\n<|DSML|invoke` → 只下发 `正文\n`，`opener_found` 真）、`T06`（快照：未满 opener 长度全扣，opener 出现后只放行前缀）——已跑 PASS；`tests/test_dsml_tools.py::test_delta_buffer_holds_dsml_opener_split_across_chunks`——147 passed。
- Rust：一个状态机两个 `feed` 适配器；`emitted` 水位单调不减，`flush` 只读未放行区间。

#### E14 · 半截 opener 回扣 + 「单个 `|` / Markdown 表格行」守卫

- 行为：未发现 opener 时回扣「最长 opener 长度」的尾巴，防标记被拆在两次 delta 间漏出；启用 `fragment_re` 时再按「括号弹性前缀」多扣（`<<<TOOL_CA` 这种半截）。但纯括号/竖线尾巴（表格行尾的 `|`、单 `<`）绝不吞——DSML opener 以 `|` 开头，曾把表格结尾吃掉。
- 证据：`webai2api/adapters/tool_bridge.py:1322-1357`（推进与回扣）、`:1359-1387`（`_partial_prefix_len` 守卫）。
- 用例：`tools/tool_layer_probe.py T05`（表格行尾 `|` 经 `flush()` 仍保留）——已跑 PASS；`tests/test_glm_marker_degraded.py` 未运行（降级形态专项），本条只覆盖表格守卫。
- Rust：回扣长度 = `max(len(opener), 半截前缀长)`；守卫规则要写成显式判定（`tail.lstrip('<')` 为空或全 `|` → 不当标记）。

#### E15 · 降级标记形态：`fragment_re` 清洗 / `open_re` 锚点兜底

- 行为：上游吃字符、流被切碎、模型写缺角括号时：`MARKER_FRAGMENT_RE`（允许括号全缺）负责清洗放行段与收尾残迹；`MARKER_OPEN_LOOSE_RE`（必须还剩 `<`）在精确 opener 找不到时兜底认 opener，防正文里的 `TOOL_CALL>` 字样被当标记吞掉。
- 证据：`webai2api/adapters/tool_bridge.py:1424-1438`（两个正则与分工注释）、`:1315-1336`（选择逻辑）、调用点 `chatglm/client.py:1916-1924`。
- 用例：`tools/tool_layer_probe.py T05`（仅覆盖 fragment_re 的表格守卫）；`open_re` 兜底未单独运行——`tests/test_glm_marker_degraded.py` 未运行。
- Rust：两个正则分开建模（`clean_regex` 宽松、`anchor_regex` 严格）；锚点兜底只允许「已见 `<`」的前缀，避免正文误吞。

#### E16 · 终态放行 `flush` / `flush_prefix` + 残片四步清扫

- 行为：`flush()` 吐出仍扣住的尾巴（收尾时半截 opener 丢弃）；`flush_prefix()` 在 calls 成立时取走 opener 之前的正文（native 调用无 opener 时取全部）。正文清洗顺序固定：`normalize_tool_marker`（角括号缺数归一）→ `strip_tool_markup`（精确剥）→ 标签残片正则（负向环视防普通词误删）→ `scrub_marker_fragments` → `scrub_control_tokens` → `strip_truncated_marker_tail`（半截尾巴）。
- 证据：`webai2api/adapters/tool_bridge.py:1389-1413`（两个 flush）、`:1493-1507`（归一）、`:1469-1490`（半截尾巴）、`:1431-1445`（碎片）；顺序在 `tools/pipeline.py:174-200`。
- 用例：`tools/tool_layer_probe.py T06`（快照前缀）、`T05`（增量）；`tests/test_tool_pipeline.py::test_half_marker_never_leaks`、`tests/test_tool_layer_matrix.py::test_half_marker_never_parses_or_leaks`（5 平台参数化）——147 passed。
- Rust：把清洗固化成有序管道（函数数组），每步单测；`clean()` 在「无工具清单」时也必须可用（客户端要能剥标记）。

### 1.4 DSML / CDATA 解析

#### E17 · DSML 语法与 CDATA 取值

- 行为：`<|DSML|tool_calls>` → `<|DSML|invoke name="x">` → `<|DSML|parameter name="k"><![CDATA[...]]></|DSML|parameter>`；字符串走 CDATA（换行/引号/花括号免转义）。`]]>` 在值内按 `]]]]><![CDATA[>` 转义拼接还原。大小写不敏感（`re.I`）。
- 证据：`webai2api/adapters/tool_bridge.py:308-329`（语法与正则）、`:380-385`（CDATA 取值）、`:553-567`（渲染侧转义）。
- 用例：`tools/dsml_15_cases.py P01/P03`——15/15 passed；`tests/test_dsml_tools.py::test_parse_basic_cdata_multiline`、`::test_parse_cdata_escaped_terminator`——147 passed。
- Rust：手写扫描器（不要 regex 递归）；CDATA 结束符转义必须双向对称，round-trip 测试固定。

#### E18 · 嵌套 parameter → 对象；`<item>` → 数组；JSON 字面量还原

- 行为：参数值是「嵌套 parameter」→ dict；「`<item>` 列表」→ list；`true/false/null/数字/对象/数组` 走 `json.loads` 还原类型；都不匹配 → 原样文本（Windows 路径不被吞）。
- 证据：`webai2api/adapters/tool_bridge.py:406-425`（`_dsml_value` 四分支）。
- 用例：`tools/dsml_15_cases.py P04/P05/P06/P07`——15/15 passed。
- Rust：值解析按「CDATA → 嵌套参数 → item 列表 → JSON → 文本」固定优先级，返回 `serde_json::Value`。

#### E19 · 缺 `</parameter>`：截到下一条 DSML 边界，不吞后一条标签

- 行为：`_dsml_param_end` 支持同名嵌套配对；缺闭合时截到「下一条标签形边界」（`<`/`｜` 开头且含 DSML 字样），而不是吃到文末。单个 `|` 与 Markdown 表格行绝不当边界。
- 证据：`webai2api/adapters/tool_bridge.py:428-456`（配对与边界）、`:344-351`（边界正则）。
- 用例：`tools/dsml_15_cases.py P11`（`command` 保持 `python a.py`，未被下一条 parameter 污染）——15/15 passed。
- Rust：参数扫描必须带深度计数；边界判定写成「标签形状」谓词，禁止裸 `|` 当边界。

#### E20 · 降级残片清洗（全角 `｜`、被吃的 `<`）——含已知粘连项

- 行为：值里出现 `<｜｜DSML｜｜ parameter ...>`、`</｜｜DSML｜｜ invoke>` 这类残片时整段删除（正则允许标记核心后 0–300 字符到 `>`），再删残留的裸 `<` 尾巴；含 DSML 字样才处理，表格行/`if a < b` 不动。
- 证据：`webai2api/adapters/tool_bridge.py:337-359`（残片正则）、`:387-403`（清洗）。
- 用例：`tools/dsml_15_cases.py P12`（`python a.py<｜｜DSML｜｜ parameter name="w">D:\study` → `python a.pyD:\study`；表格行原样）——15/15 passed。
- **注意项（移植时必须决策）**：删除整段标签后两侧文本**直接粘连**（实测 `python a.pyD:\study`），没有分隔符也不插空格。Rust 侧建议改为「在 `<`/`｜` 处截断并丢弃其后到 `>` 的标签」，同时把「两侧拼接」作为显式选择写进注释与用例，不要默认继承。
- Rust：残片清洗只在「值含 DSML 字样」时启用；300 字符上限保留，防跨参数误删。

#### E21 · 病态输入护栏（可被提示注入诱导）

- 行为：文本 >1,000,000 字符或开标签计数 >512 → 放弃 DSML 解析返回空（不 502）；嵌套深度 ≥24 → 按文本折叠不再递归；`RecursionError` → 空；开标签计数只用字符串 `count`（线性），禁止用带 lazy 尾段的正则做计数。
- 证据：`webai2api/adapters/tool_bridge.py:330-335`（阈值）、`:362-370`（线性计数）、`:416-421`（深度折叠）、`:494-496`（放弃）、`:523-524`（RecursionError）。
- 用例：`tools/dsml_15_cases.py P14`（600 层不崩、20000 开标签 2s 内返回空）——15/15 passed；`tests/test_dsml_tools.py::test_parse_dsml_deep_nesting_does_not_crash`、`::test_parse_dsml_opener_flood_guard`、`::test_strip_dsml_opener_flood_guard`——147 passed。
- Rust：解析入口先做「长度/开标签数」O(n) 预检，再进递归；递归改显式栈，深度上限写常量。

### 1.5 marker 解析

#### E22 · 行内标记：配平扫描，支持跨行 JSON

- 行为：`<<<TOOL_CALL>>>{json}` 用大括号配平扫描取完整片段（字符串内的花括号不计）；流被截断时返回已见部分交给宽松解析兜底。旧实现按行截取，多行 JSON 只拿到第一个 `{`，调用丢失且 JSON 漏进正文。
- 证据：`webai2api/adapters/tool_bridge.py:816-846`（配平扫描）、`:849-863`（收集所有标记片段）。
- 用例：`tests/test_tool_bridge.py::test_parse_marker_format`、`::test_parse_repairs_fenced_and_trailing_comma`（marker 与宽松修复）——147 passed；跨行 JSON 的配平由 `dsml_15_cases.py P15`（pipeline 收口）间接覆盖。
- Rust：扫描器按字节走状态机（in_string/escape/depth），EOF 未闭合返回已见片段。

#### E23 · 宽松 JSON 修复链（围栏/尾逗号/全角/裸控制字符/内层引号）

- 行为：依次尝试：原样 → 剥 ``` 围栏与 `json` 前缀 → 截 `{...}` → 转义字符串内裸 `\n\r\t` → 去尾逗号 → 全角 `，：` 换半角 → 组合 → 最后 `_repair_inner_quotes`（按「下一个 key 起点」切值，把未转义 `"` 补成 `\"`）。全失败返回 None（调用丢弃，不猜）。
- 证据：`webai2api/adapters/tool_bridge.py:777-813`（候选序列）、`:679-713`（裸控制字符）、`:719-774`（内层引号）。
- 用例：`tests/test_tool_bridge.py::test_parse_repairs_fenced_and_trailing_comma`、`::test_parse_repairs_fullwidth_punct`——147 passed；`tests/test_tool_bridge_param_degraded.py`——45 passed。
- Rust：候选序列按同样顺序短路；`_repair_inner_quotes` 只处理 `{"name":..,"arguments":{..}}` 形状，形状不认必须返回 None。

#### E24 · 裸 JSON 兜底 + 「工具定义回显」排除

- 行为：无任何标记时扫全文花括号块，判据两条都要：`name`/`tool` 命中白名单，且带 `arguments/args/parameters/params/input/tool_input` 之一；「定义回显」（`parameters` 里装 `type/properties`、或带 `input_schema`）不算调用——否则 agent 客户端回显工具定义会被误执行。顶层平铺参数（`{"name":"Bash","command":"ls"}`）只收 schema 里有的键。
- 证据：`webai2api/adapters/tool_bridge.py:866-901`（`_bare_blobs`）、`:970-981`（定义回显）、`:984-1010`（取参）、`:907`（参数键集合）。
- 用例：`tools/tool_layer_probe.py T11`（定义回显 → `[]`；正常裸 JSON → 1 call；清单外名字进 stray）、`T12`（唯一命中改名；单形参纯文本映射）——已跑 PASS。
- 注意项：同族函数 `_fix_arg_names`（`tool_bridge.py:1013-1035`）用「错名是某形参名的大小写不敏感**子串**且唯一命中」纠偏——实测把单字母键 `a` 改成了 `filePath`（`dsml_15_cases.py` P10 首版因此取不到键）。Rust 侧建议收紧为「编辑距离 ≤2 或仅大小写差异」，并对单字符键禁用纠偏。
- Rust：定义回显判定必须保留「parameters 的键与 schema 形参名无交集」这一条，否则工具定义会被当调用。

#### E25 · `require_marker`：思考通道只认完整标记块

- 行为：思考双通道扫描开启 `require_marker=True` 时，只提取完整 DSML/标签/标记块，裸 JSON 一律不提取——思考里「草稿调用」的合法 JSON 绝不能变成真实执行。
- 证据：`webai2api/adapters/tool_bridge.py:1115-1120`；调用点 `kimi/client.py:1282-1289`（正文空时才扫思考）。
- 用例：`tools/tool_layer_probe.py T17`（裸 JSON 被挡、完整 DSML 块仍提取）——已跑 PASS。
- Rust：把 `require_marker` 做成解析入口的必填参数（不要默认 false），思考通道调用点显式传 true。

### 1.6 白名单

#### E26 · 工具名归一与变体匹配

- 行为：精确命中直接用；否则按「小写 + `-`/`.`→`_`」归一匹配；一对多时确定性取「优先逐字相同、其次最短、再字典序」；认不出返回空串（丢弃）。
- 证据：`webai2api/adapters/tool_bridge.py:226-258`。
- 用例：`tools/dsml_15_cases.py P08/P09`（未知工具 → `[]`；`Write→write`、`Bash→bash`；无命中丢弃）——15/15 passed。
- Rust：归一函数与排序键逐字复刻（`(k != name, len, k)`），保证跨进程确定性。

#### E27 · 原生 tool_calls 白名单过滤与形状归一

- 行为：`mode=native` 且上游给 `native_calls` 时优先采用：非 dict 跳过、名字过白名单、`arguments` 为 dict/list 时 `json.dumps`、缺失 id 生成 `call_<16hex>`、`max_calls` 截断。
- 证据：`webai2api/tools/pipeline.py:202-226`；`:146-147`（native 优先）。
- 用例：`tests/test_tool_pipeline.py::test_native_mode_uses_upstream_calls`、`::test_native_mode_drops_unknown_tool`；`tests/test_glm_native_tools.py`（10 条，含服务端 part 去重/未声明工具忽略）——147 + 45 passed。
- Rust：native 与 pseudo 两条路径共用「白名单 + 形状归一」函数，避免两套语义漂移。

#### E28 · 清单外名字可恢复：`stray_call_names` / `stray_nudge`

- 行为：白名单过滤对「名字写错」是静默的（模型以为调了，客户端没收到，下轮道歉重试）。解析时同时收集「写了调用标记但名字不在清单」的名字（去重保序），调用方可带「工具不存在 + 可用清单 + 正确示例」重试一次。
- 证据：`webai2api/adapters/tool_bridge.py:1123-1166`（收集）、`:1169-1205`（提示文本）；接线 `chatglm/client.py:1590-1623`。
- 用例：`tools/tool_layer_probe.py T11`（`edit_image` 进 stray）——已跑 PASS。
- Rust：解析结果增加 `stray` 字段（不合并进 calls），重试由客户端决定；提示模板里必须带可用清单。

### 1.7 结果预算

#### E29 · `budget_text`：头 60% / 尾 25% + 原文规模与重读指引

- 行为：`budget<=0` 不限制；`len<=budget` 原样；`budget<256` 只截断加 `…[已截断]…`（注解会喧宾夺主）；否则保留开头 60%、结尾 25%，中间插「原文 N 字符 / M 行，需要更多请重新读取指定行范围」。
- 证据：`webai2api/adapters/tool_bridge.py:275-298`。
- 用例：`tools/tool_layer_probe.py T07`（1000→头 600/尾 250；10→纯截断；0→不限制）——已跑 PASS；`tests/test_tool_result_budget.py`（5 条）——147 passed。
- Rust：按字符切，`lines = text.matches('\n').count()+1`；注解文案逐字对齐（模型据此决定重读）。

#### E30 · 回填形状跟随 profile：`tag` / `dsml` / `plain`，预算统一生效

- 行为：`render_tool_result` 出 `<tool_result tool="x">`；DSML 出 `<|DSML|tool_result call_id=".." name=".."><content><![CDATA[..]]></content>`；`plain` 只拼结果文本。空结果渲染占位「（工具执行完成，无输出）」——静默丢弃会让模型以为没执行而重调。所有形态都过同一预算。
- 证据：`webai2api/adapters/tool_bridge.py:301-305`、`:579-588`、`:618-676`（`increment_text`：首轮发最后 user；assistant 之后 tool 结果 + 尾随 user）；`tools/pipeline.py:229-246`。
- 用例：`tools/tool_layer_probe.py T08`（tag/dsml 两形态、空结果占位、首轮发最后 user）——已跑 PASS；`tests/test_tool_bridge.py::test_increment_renders_empty_tool_results_with_placeholder`、`tests/test_tool_result_budget.py::test_increment_text_applies_budget_both_shapes`——147 passed。
- Rust：结果渲染取 `profile.result` 枚举；`increment_text` 的「最后一条 assistant 之后」扫描顺序必须一致（tool 先、user 后、空结果占位）。

### 1.8 漏参自愈

#### E31 · `missing_required`：坏 JSON = 全部必填都缺

- 行为：按 schema `required` 检查每个 call 的参数：arguments 解析不出 dict 视为「全部必填都缺」（比静默放行安全）；缺任一必填 → `[{id,name,missing[]}]`；工具未声明/无 required → 跳过。
- 证据：`webai2api/adapters/tool_bridge.py:1590-1627`。
- 用例：`tools/tool_layer_probe.py T09`（缺 filePath 被拦；`"not json"` 视为全缺）——已跑 PASS；`tests/test_tool_result_budget.py::test_missing_required_*`（3 条）——147 passed。
- Rust：参数用 `serde_json::Value` 解析失败即 `None` → 走「全缺」分支，不要吞成空对象。

#### E32 · `incomplete_hint` + `FinishResult.incomplete/retry_hint`

- 行为：缺参时 pipeline 在结果里带 `incomplete` 与一段给模型看的提示（「上一次的工具调用参数不完整：write 缺少必填参数：filePath。请重新输出一次完整的工具调用…」）；调用方据此**重试一次**而不是把注定失败的调用交给客户端。
- 证据：`webai2api/tools/pipeline.py:152-160`；`tool_bridge.py:1630-1641`。
- 用例：`tools/tool_layer_probe.py T09`（pipeline `fin.incomplete`/`retry_hint` 非空）——已跑 PASS；`tests/test_tool_result_budget.py::test_finish_sets_retry_hint`、`::test_finish_no_hint_when_complete`——147 passed。
- Rust：`FinishResult` 增加 `incomplete: Vec<Incomplete>` 与 `retry_hint: String`，由 pipeline 统一填充。

#### E33 · 客户端接线：各平台「重试一次」的上下文补全

- 行为：GLM/Kimi/Qwen 的 `_forced_retry` 会先把首轮真实回复作为 assistant 补进重试消息（否则首轮场景只发 nudge，模型看不到原任务，会凭空编调用），再追加 `hint or required_nudge`；重试后仍无 call 按明确错误返回（不静默当文本）；成功后补存交付侧会话 key（重试多了一条 user 轮，指纹对不上）。CanTrust 与 transport 走同一策略。DeepSeek 有自己的 `build_required_nudge`。
- 证据：`webai2api/adapters/chatglm/client.py:1525-1588`、`:1731-1744`；`kimi/client.py:1181-1220`、`:1269-1281`；`qwen/client.py:1155-1165`、`:1226-1231`；`cantrust/client.py:292-300`、`:401-408`；`transport.py:163-168`。
- 用例：`tests/test_tool_heal_wiring.py`（4 条：kimi/qwen/glm forced_retry 接受 hint、deepseek 漏参触发重试）——45 passed；各平台重试与指纹补存为静态核对。
- Rust：把「补 assistant 首轮回复 → 追加 hint → 解析 → 补存会话 key」封成一个可复用 `retry_with_hint`，各 provider 只传格式。

### 1.9 `tool_choice=required` nudge

#### E34 · 判据 `is_forced_tool_choice` 与「强制模式不直播」

- 行为：`tool_choice=="required"` 或函数对象（`type=="function"` 或含 `function`）为强制。强制模式下 GLM 不直播正文：先跑完、解析不出则重试一次，仍失败按 `tool_required_error` 返回（直播一段注定作废的正文没意义）。
- 证据：`webai2api/adapters/tool_bridge.py:1260-1265`；`chatglm/client.py:1822-1900`；`cantrust/client.py:343-344`、`:389-397`。
- 用例：`tools/tool_layer_probe.py T10`（required/函数对象真；auto/none 假）——已跑 PASS；`tests/test_tool_bridge.py::test_is_forced_tool_choice`——147 passed。
- Rust：强制判定返回枚举（None/Required/Named），客户端按枚举分支，不要重复解析 JSON。

#### E35 · `required_nudge` 文本与三种格式示例

- 行为：`REQUIRED_NUDGE` 固定文案 + 对应格式示例（DSML 块 / `<tag>{json}</tag>` / `marker{json}`）；`nudge=="none"` 的平台（profile 可关）不重试。
- 证据：`webai2api/adapters/tool_bridge.py:1268-1294`；`cantrust/client.py:250-257`（`_wants_nudge` 读 `profile.nudge`）。
- 用例：`tools/tool_layer_probe.py T10`（三格式示例各自出现一次）——已跑 PASS；`T02`（`nudge="none"` 可配置）——已跑 PASS。
- Rust：nudge 文案按 format 生成，示例里的占位符必须与解析器实际接受的形状一致（示例即契约）。

### 1.10 思考通道（reasoning_bridge）

#### E36 · 非流式收尾 `finalize_reasoning`

- 行为：`legacy=True` 时思考以 ` thinking\n…\n</think>\n\n{content}` 并入 content、reasoning 清空；否则 `allow_promote=True`（默认）在「正文空白而思考非空」时把思考顶成正文并清空 reasoning；**agent 工具轮必须传 `allow_promote=False`** —— 模型只想了没调工具时，把英文思考当正文下发会让客户端以为本轮结束、agent 直接停摆。
- 证据：`webai2api/adapters/reasoning_bridge.py:24-41`；调用点 `chatglm/client.py:1769-1776`（`allow_promote=not tools`）、`kimi/client.py:1313-1317`、`qwen/client.py:1278-1280`。
- 用例：`tests/test_reasoning_bridge.py`（`test_finalize_rescues_empty_content_from_reasoning`、`test_finalize_legacy_merges_think_into_content`、`test_finalize_no_reasoning_noop` 等 6 条）——147 passed。
- Rust：`finalize(content, reasoning, legacy, allow_promote)` 四参数显式化，工具轮由调用方传 `allow_promote=false`；返回 `(content, reasoning)` 而不是原地改。

#### E37 · 流式分发 `ReasoningStream`（顺序与穿插）

- 行为：正常模式思考走 `reasoning_content`、正文走 `content`；legacy 模式首段思考前发 `" thinking\n"`、正文来临时闭合 `"</think>\n"`，顺序保证 think 块永远在正文之前；正文闭合后再来思考段（GLM 多阶段 think→text→think）**重开**一个 think 块；`close_think()` 只闭合不做空正文兜底（工具调用路径专用）；`finish()` 在「正文全程空白 + 思考非空 + promote_empty」时补发思考为 content。
- 证据：`webai2api/adapters/reasoning_bridge.py:44-99`（feed/close_think）、`:101-111`（finish）；接线 `chatglm/client.py:1873-1883`、`qwen/client.py:1372-1380`、`kimi/client.py:1413-1420`。
- 用例：`tests/test_reasoning_bridge.py`（`test_stream_legacy_mode_think_wraps_content_in_order`、`test_stream_legacy_interleaved_think_reopens_block`、`test_stream_close_think_for_tool_path`、`test_stream_normal_mode_rescue_at_finish` 等 8 条）——147 passed。
- Rust：状态机 `{think_open, think_closed, content_total, reasoning_total}`；补发只允许在 `finish` 一次，且必须已被 `promote_empty` 允许。

#### E38 · 平台一致性缺口：只有 GLM 在工具轮关掉了「思考顶正文」

- 行为（现状，逐文件核对）：GLM 非流式传 `allow_promote=not tools`（`chatglm/client.py:1773`）、流式传 `promote_empty=not has_tools`（`:1927`）；而 Kimi 非流式 `finalize_reasoning(..., legacy=...)` 未传 `allow_promote`（`kimi/client.py:1313-1317`）、流式 `ReasoningStream(legacy=...)` 未传 `promote_empty`（`:1413`）；Qwen 同 Kimi（`qwen/client.py:1278-1280`、`:1372`、`:1424`）。即「有工具、模型只思考没调用」时，Kimi/Qwen 仍会把思考提升为正文，客户端会当作正常回答结束本轮。
- 证据：上列四处调用点 + `reasoning_bridge.py:24-41`、`:55-57`（`promote_empty` 语义）。
- 用例：`tests/test_reasoning_bridge.py` 覆盖 `promote_empty=False` 的行为（`test_stream_close_think_for_tool_path` 等）；**跨平台接线一致性未运行**（需各客户端全链路，未构造）。
- Rust：Rust 侧必须统一为「工具轮一律 `allow_promote=false` / `promote_empty=false`」，并把这条写成 pipeline 级默认值，而不是每家客户端各自记得传。

---

## 2. 账号与登录

### 2.1 登录态来源与登录管理器

#### E39 · 账号凭证面（登录态到底存在哪）

- 行为：`accounts` 行承载 `auth_token`、`device_id`、`settings_token`（Kimi refresh）、`cookie`、`base_url`、`proxy`、`egress`、`profile`(JSON：ua/platform/device_id/recording)。「有凭证」判据 = `auth_token` 或 `cookie` 非空（`account_ready`）。
- 证据：`webai2api/store.py:18-37`（列定义）；`adapters/base.py:25-30`（`account_ready`）；`login_webview.py:586-595`（落库字段）。
- 用例：`tools/store_system_probe.py S08`（profile dict→JSON、局部更新不动 token/cookie）——13/13 passed。
- Rust：`Account` 结构体字段与列一一对应；`profile` 用 `serde_json::Value` 存，`ready()` 只认两种凭证。

#### E40 · 登录是独立子进程（WebView2 内嵌，不碰系统浏览器）

- 行为：`--login <acc_id>` 子进程用 pywebview/WebView2 打开平台登录页；`CREATE_NO_WINDOW` 隐藏控制台但**不** SW_HIDE（否则把 WebView2 窗口也隐藏）；`DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP` 脱离父进程生命周期，能 breakaway 出 Job 时优先 breakaway（Magpie 重启不带走登录窗口）。
- 证据：`webai2api/login.py:24-50`（flags）、`:134-137`（命令）、`:303-322`（先 breakaway 再退普通进程）；`run.py:197-201`（`--login` 入口）。
- 用例：无离线用例（子进程行为需真实 GUI）——**未运行**。
- Rust：用 `Command::new(exe).args(["--login", id])` + `CREATE_NO_WINDOW|DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP`；breakaway 失败要回退。

#### E41 · 状态文件 + 进程存活判定（opening/waiting/success/error）

- 行为：登录进度写 `data/login_state/<id>.json`（tmp + `replace` 原子）。`state()` 发现 `opening/waiting` 但子进程已退出 → 立刻改写 `error("登录窗口已关闭，请重试")`，不让插件白等；`success` 只触发一次账号池刷新（`_applied_success` 集合），非 success 时重置，供下次登录再刷。
- 证据：`webai2api/login.py:66-92`（原子写）、`:108-126`（状态机与一次性刷新）。
- 用例：无离线用例——**未运行**（`tests/test_internal_login.py` 未在本批运行）。
- Rust：状态文件用 `tempfile + rename`；「子进程已死但状态未更新」要由读侧兜底纠正（读侧不能只信任文件）。

#### E42 · 认领/进行中/复用窗口：`claim` / `is_pending` / `pending` / `active`

- 行为：`success` 后写 `.claimed` 标记，`claim()` 幂等（重复确认同一结果仍成功）；`is_pending()` 保护「进行中」与「已完成未认领」，sidecar 重启丢句柄时只保护 30 分钟内的状态文件；`pending(platform)` 把「已登录但插件没等到」的结果直接交回，不必重登；`active(platform)` 同平台已有窗口则复用。
- 证据：`webai2api/login.py:198-275`。
- 用例：无离线用例——**未运行**。
- Rust：认领标记与状态文件分离；`is_pending` 的「30 分钟 mtime」阈值写成常量并在文档标注理由（sidecar 重启场景）。

#### E43 · 启动/取消登录：清残留进程、千问中继让位、取消删占位账号

- 行为：`start()` 先停 qwen 中继（同一个 profile，避免互杀）→ 杀该账号残留 `msedgewebview2`（cmdline 命中 `browser_profiles/<acc>`）与上次 `--login` 助手进程 → 删 `.claimed` → 写 `opening` → 起子进程。`cancel()` 终止进程、写 `error`，占位账号（无凭证）一并删除。
- 证据：`webai2api/login.py:277-350`、`:139-196`（两段 PowerShell `Get-CimInstance` + `taskkill /F /T`）。
- 用例：`tests/test_login_cleanup.py::test_kill_only_matching_storage`、`::test_kill_tolerates_powershell_failure`——45 passed（覆盖按路径精确杀进程的匹配逻辑）。
- Rust：进程清理只杀「cmdline 命中本账号 storage 路径」的进程；PowerShell 失败必须静默降级，不能阻塞登录。

### 2.2 WebView2 取 Cookie

#### E44 · `document.cookie` 与 CookieManager 合并（seed 优先）

- 行为：页面 JS 的 `document.cookie` 只能看到非 HttpOnly，WAF（`aws-waf-token`）与会话 cookie 往往 HttpOnly → 从 `window.get_cookies()` 补齐；**seed 优先**（同名不覆盖），按平台域名白名单（`deepseek.com`/`chatglm.cn`/`kimi.com`/`qwen.ai`+`aliyun.com`）过滤；取不到 CookieManager 时原样返回 seed。
- 证据：`webai2api/login_webview.py:35-43`（域名表）、`:46-82`（合并）。
- 用例：`tests/test_login_cookie_merge.py`（3 条：seed 胜出+HttpOnly 补齐、get_cookies 抛错回退、对象式 cookie）——45 passed。
- Rust：`ICoreWebView2CookieManager::GetCookies` 后按 domain 过滤，seed 覆盖顺序一致；`get_cookies` 失败不得吞掉 seed。

#### E45 · 四个平台各自的提取脚本（含游客态排除）

- 行为：DeepSeek 读 `localStorage.userToken`（`{"value":..}` 解包）+ `deepseek-device-id:chat` + `settingsJwt`；智谱读 `chatglm_refresh_token`（cookie 优先、localStorage 兜底），解 JWT `is_guest` 排游客；Kimi/Qwen 用通用 `_jwt_find_js`：遍历 localStorage（含嵌套 `state.accessToken/token/access_token`，深度 ≤3），JWT 形状过滤，排除键名/载荷含 `anonymous|guest|demo|uid=anonymous`，排除 refresh（Kimi 的 refresh 调 `/api/user` 会 401），键名含 `access` 的优先再扫一遍，最后兜底 `window.__INITIAL_STATE__`，找不到用户级 token 但存在游客 token 时置 `guest=true`。
- 证据：`webai2api/login_webview.py:85-105`（DeepSeek）、`:110-138`（智谱）、`:146-249`（通用，含 `isGuestToken`/`isRefreshToken`/`walk`）。
- 用例：无离线用例（JS 需真实页面）——**未运行**。
- Rust：JS 通过 `ExecuteScript` 注入，返回 JSON 字符串；游客/refresh 排除规则必须与解析侧（`kimi/config._is_refresh_jwt`）一致，否则「瞬间登录成功」或 401。

#### E46 · 抓取后的稳定性重读与画像落库

- 行为：拿到 token 后再读 4 次（间隔 1.5s）取最后一个变化值（登录后站点会立刻轮换一次）；等 1.2s 让 WebView2 落盘；`profile.ua`/`profile.platform` 从提取脚本的 `u`/`p` 键落库（曾因取 `ua` 恒空导致 API 请求回退默认 UA）；首次登录生成账号级固定 `profile.device_id`（sha256 前 32 位）。
- 证据：`webai2api/login_webview.py:571-583`（重读）、`:596-624`（画像与设备指纹）。
- 用例：无离线用例——**未运行**（`S09` 只验证了健康检查侧对 `profile.ua/platform` 的消费）。
- Rust：重读循环上限 4 次；`device_id` 派生规则 `sha256("{prefix}-device:{acc_id}:{ua|platform|token[:16]}")[:32]` 必须逐字复刻。

#### E47 · 一次性 profile 与残留清理（绝不带出旧 cookie）

- 行为：非 qwen 每次登录用 `browser_profiles/_session/<acc>-<rand>` 全新目录，用完 rmtree；qwen 固定 `browser_profiles/<acc>`（中继要复用），打开前彻底删除重建、10 次重试仍不行则精准清 cookie/localStorage/IndexedDB；「抓到别的账号的 token」视为旧会话残留 → 清 cookie/localStorage/sessionStorage + reload。
- 证据：`webai2api/login_webview.py:450-481`（目录策略）、`:504-511`（他号 token 集合）、`:553-570`（残留清除）、`:694-700`（一次性目录丢弃）、`:273-338`（杀进程 + 精准清）；`:359-404`（面板「清浏览器痕迹」）。
- 用例：`tests/test_login_cleanup.py::test_purge_login_state_removes_session_files`、`::test_purge_login_state_missing_dir_is_noop`、`::test_egress_badge_js_is_single_expression`——45 passed。
- Rust：一次性目录用随机后缀；qwen 例外要显式标注；清登录态要同时覆盖 `EBWebView/Default/Network/Cookies` 与旧版 `Default/Cookies`。

### 2.3 账号字段

#### E48 · accounts 列与「凭证变更即重置健康」

- 行为：`PUT /accounts/{id}` 只接受 `name/auth_token/device_id/settings_token/cookie/enabled/note/proxy/egress`；其中任一凭证字段变化 → `health=""`、`checked_at=0`（下次必检）；`enabled` 走容忍布尔（字符串 `"false"` 不能当真值）；`egress` 归一化。
- 证据：`webai2api/admin_api.py:597-637`、`:86-96`（`_to_bool`）。
- 用例：无独立用例（`S08` 验证了 store 侧局部更新语义）——本条为静态核对。
- Rust：更新结构体用 `Option<T>` 区分「未传」与「传空」；凭证变更触发健康重置。

#### E49 · 面板脱敏 `_safe_account`

- 行为：`/state` 返回账号时只给 `has_token/has_device/has_settings/has_cookie` 布尔与 `profile`，绝不下发 token/cookie 明文；`admin_password` 恒为 `******`。
- 证据：`webai2api/admin_api.py:1518-1543`、`:266-270`。
- 用例：无离线用例——**未运行**（需起面板路由）。
- Rust：序列化层用独立 DTO（不要给 `Account` 加 `skip_serializing` 后复用同一结构），防未来字段泄漏。

#### E50 · 新增账号与自定义站点/录制式接入的字段校验

- 行为：`POST /accounts` 只允许 `PUBLIC_PROVIDERS`；自定义站点名 `^[a-z][a-z0-9_-]{1,23}$`、不能撞内置名；录制式接入要求 HAR 含提示词、候选 index/文本路径合法、同 provider 无既有录制配置；密钥只进账号列（`bearer:auth_token`/`cookie` 槽位），`profile` 永无明文。
- 证据：`webai2api/admin_api.py:274-301`、`:304-395`、`:468-595`、`:1589-1651`（`_recorded_profile`）。
- 用例：无离线用例——**未运行**（`tests/test_recorded_store.py` 未跑）。
- Rust：校验分三层（名/冲突/候选合法性）；密钥槽位映射写成枚举，禁止字符串拼。

### 2.4 健康检查

#### E51 · DeepSeek 检查：`/api/v0/users/current` + 真实浏览器头

- 行为：`Authorization: Bearer <auth_token>`、`x-device-id`、`x-device-model=profile.platform`、`x-client-*`（version 取 `web_meta.DEEPSEEK_CLIENT_VERSION=2.10.0`）、UA 取 `profile.ua`（缺失回退 Firefox UA）、有 cookie 就带；Chromium UA 补 `sec-ch-ua*`（Firefox 不伪造）；出口按账号 `egress`（direct 强制忽略系统代理）。`biz_data.id` 缺失即 token 无效。
- 证据：`webai2api/health.py:35-62`、`:83-97`；`ua_hints.py:34-48`；`egress.egress_opener` 见 `health.py:65-80`。
- 用例：`tools/store_system_probe.py S09`（UA/device/platform/cookie/ch-ua 同源；缺 profile 回退 Firefox 且无 hints）——13/13 passed。
- Rust：头集合与 UA 派生逻辑逐字对齐；client hints 只在 Chromium UA 下补。

#### E52 · 其余四家：续期与检查一体，新 token 回写

- 行为：智谱先 `user/refresh`（POST `{}`，账号级固定 device_id）换 access 再 `user/info`，回写轮换后的 refresh；Kimi access 只有 15 分钟，失败用 `settings_token`（或老数据里像 refresh 的 `auth_token`）续期并重试，401/403 视为凭证被拒、网络故障**上抛不当过期**；Qwen 用 cookie `auths/refresh` 换 access，且 HTTP 200 也可能 `{"success":false}` 必须按 body 判；CanTrust 发一次 `max_tokens=1` 的最小 chat 验 Key。
- 证据：`webai2api/health.py:100-159`、`:162-254`、`:257-339`、`:342-370`、`:379-389`。
- 用例：无离线用例（会发真实上游请求，本任务禁止）——**未运行**，仅静态核对。
- Rust：每家一个 `check(account) -> (status, profile, new_access, new_refresh)`；「网络失败 ≠ 凭证过期」必须在类型层区分（`Err(Network)` vs `Err(Auth)`）。

#### E53 · 周期巡检：只查 enabled+就绪+过期，跳过录制池，4 并发

- 行为：`HealthMonitor` 线程启动先 sleep 20s；`interval=max(300, 配置)`；`check_all(only_stale=True)` 只取 `enabled` 且 `account_ready`、`now-checked_at >= interval` 的账号；`periodic_health_enabled=False` 的池（录制回放）跳过并记数（防烧额度、防在账号里留下「健康检查」发言）；池查找抛错按放行处理；`ThreadPoolExecutor(max_workers=min(4,n))` 保序返回。
- 证据：`webai2api/health.py:392-476`、`:511-519`；`app.py:280-288`（非 headless 才启动）。
- 用例：`tools/store_system_probe.py S10`（False 属性→跳过；pool_of 抛错→放行；无 pool_of→profile.recording）——13/13 passed。
- Rust：巡检用 `tokio::interval` + `JoinSet`；「录制池跳过」要读池属性，缺失按允许（向后兼容）。

#### E54 · 失败落库口径：只有 auth 类才写 expired

- 行为：周期与手动检查同口径：`_classify_error(exc)=="auth"` 才 `set_account_health("expired")`；其余（超时/DNS/代理/403 风控/5xx）保持原 health，只回 `status` 与 `error[:200]`——一次网络抖动不能把好号踢出轮询。
- 证据：`webai2api/health.py:491-509`；`admin_api.py:662-671`（手动检查同款）。
- 用例：`tools/store_system_probe.py S10` 覆盖豁免分支，失败口径本身未构造异常跑——**部分覆盖**；`tests/test_panel_health.py` 未运行。
- Rust：错误分类枚举（Auth/RateLimit/Network/Server/Content）作为健康落库的唯一开关。

### 2.5 冷却与配额

#### E55 · 冷却：默认 300s；限流 60s 起翻倍、封顶 300s、10 分钟衰减重计

- 行为：`COOLDOWN_SECONDS=300`；限流错误（含 `429/rate limit/too many/限流/频繁`）走 `60 * 2^(rate_hits-1)` 封顶 300s；距上次限流 >600s 计数重置；`mark_ok()` 清冷却与计数。
- 证据：`webai2api/adapters/base.py:16-22`（常量）、`:101-114`（`mark_bad`）、`:116-126`（`mark_ok`）、`:33-35`（限流判据）。
- 用例：无离线用例——**未运行**（纯逻辑，未单独构造异常）。
- Rust：冷却状态 `struct { until: Instant, rate_hits: u8, last_rate: Instant }`；翻倍用饱和幂，防溢出。

#### E56 · 日配额：`acc_stats` 持久化、按自然日归零、读路径不落库

- 行为：`daily_limit = config.daily_request_limit`（0=不限；内置默认 deepseek 150、chatglm 600、cantrust 1000，可用设置项覆盖）；当日已用 = 持久起点（`acc_stats(account, day, "requests")`）+ 本进程增量；`mark_ok()` 才 `bump_stat(+1)`；`daily_exhausted()` 供选号；跨日 `_roll_day()` 重载起点。
- 证据：`webai2api/adapters/base.py:54-93`、`:116-126`；`store.bump_stat` 在 `store.py:665-671`。
- 用例：`tools/store_system_probe.py S07`（`bump_stat` 两次累加=5）——13/13 passed；`daily_used` 组合逻辑为静态核对。
- Rust：`bump_stat` 用 `INSERT ... ON CONFLICT DO UPDATE SET value=value+excluded.value`；读路径不得写库（选号热路径）。

#### E57 · 选号口径：健康 ∩ enabled ∩ 非 expired ∩ 有凭证 ∩ 未配额 → 好号优先 → 冷却 ≤45s 兜底 → 轮询

- 行为：`pick()` 过滤 `exclude`、`healthy()`、`enabled!=0`、`health!="expired"`、`account_ready`、`!daily_exhausted`；一个都没有时放宽到「冷却剩余 ≤45s」的账号（否则返回 None 让上层说「稍后再试」）；`health` 为 error/expired 的只作兜底（好号全冷却才轮到）；`prefer` 命中即用；否则 `_rr` 轮询。
- 证据：`webai2api/adapters/base.py:287-337`；注册表合并 `providers.py:400-418`。
- 用例：无离线用例（需建池）——**未运行**。
- Rust：选号实现为纯函数（输入快照 + 排除集 + 偏好 → 索引），便于对拍；45s 阈值写常量。

#### E58 · 连续两次鉴权失败 → 自动停用账号

- 行为：`note_auth_failure(id)` 计数，≥2 次 `update_account(enabled=0, health="expired")` 并刷新池；`note_auth_ok` 清零。
- 证据：`webai2api/providers.py:428-440`。
- 用例：无离线用例——**未运行**（`tests/test_gateway_auth_failover.py` 未跑）。
- Rust：失败计数按账号存内存（重启清零可接受），停用要落库。

### 2.6 上游会话缓存（conv_cache）

#### E59 · 五元组缓存 + 三条轮换（TTL / 轮次 / token 累计）

- 行为：`key → (session_id, last_used, turns, extra, tokens)`；`cached()` 命中刷新触达并 `bump(hit)`；TTL 过期、`turns>=max_turns_per_session`（GLM/Kimi 配置默认 80；属性缺失时代码兜底 40）、`tokens>=max_tokens_per_session`（默认 200000）任一触发 → 丢弃并 `bump(stale)`；`store()` 同会话 turns+1、token 累加、空 extra 保留旧值、首见 `bump(created)`。`estimate_tokens` 中文 1 字≈1 token、其它 4 字符≈1。
- 证据：`webai2api/adapters/conv_cache.py:31-42`（估算）、`:150-186`（cached）、`:188-217`（store）；配置默认 `chatglm/config.py:28-30,46-48`、`kimi/config.py:27-29,45-47`。
- 用例：`tools/tool_layer_probe.py T16`（轮次 2 即换、token 150>100 即换、events 含 created/hit/stale）——已跑 PASS。
- Rust：缓存值用结构体；三条轮换判定顺序固定（TTL → 轮次 → token），事件计数用枚举。

#### E60 · 节流落盘 + 原子替换 + 淘汰跳过自身

- 行为：落盘最小间隔 5s（未到则置 dirty 延后）；写 `path.tmp` 后 `os.replace`；载入按 TTL 过滤、超容量按最旧淘汰；`store()` 容量满时淘汰**跳过本次要写的 key**（否则它若恰是最旧条目，turns/tokens 归零、会话提前轮换）；`delete_by_session_id` 删所有指向该上游会话的 key 并强制落盘；`flush()` 关机前强制写。
- 证据：`webai2api/adapters/conv_cache.py:28`（间隔）、`:78-115`（载入）、`:117-147`（落盘）、`:199-206`（跳过自身）、`:219-238`（删除/flush）。
- 用例：`tools/tool_layer_probe.py T16`（覆盖 store/cached/delete_by_session_id；淘汰跳过自身与节流为静态核对）——**部分覆盖**。
- Rust：用 `serde_json` 落盘到 tmp + `rename`；5s 节流用 `last_persist.elapsed()`；淘汰时 `retain(|k,_| k != current)`。

#### E61 · 批量清理 `collect_stale` 与统计

- 行为：`collect_stale()` 弹出 TTL 过期/轮次达上限/token 达上限的 `(key, session_id)` 供低频批量删上游会话；`stats()` 返回 `cache_size/active_sessions`（risk_stats 公共部分）。
- 证据：`webai2api/adapters/conv_cache.py:240-274`。
- 用例：无独立用例（`T16` 覆盖单条轮换）——**未运行**。
- Rust：返回 `Vec<(String,String)>` 并在锁内弹出、锁外删上游（先落盘再删，避免重复删）。

---

## 3. 存储（SQLite）

#### E62 · 表结构：accounts / api_keys / usage_log / settings / acc_stats + 7 个显式索引

- 行为：5 张表；`usage_log` 上有 `idx_usage_ts/model/ts_model/ts_account/ts_key/key_ts/status` 共 7 个显式索引（支撑 `/state` 的分页、按模型/账号/Key 聚合与状态筛选）。
- 证据：`webai2api/store.py:18-88`。
- 用例：`tools/store_system_probe.py S01`（5 表 + 7 索引）——13/13 passed。
- Rust：用 `sqlx`/`rusqlite` 迁移脚本建同名列与同名索引；`usage_log` 的 `id INTEGER PRIMARY KEY AUTOINCREMENT` 决定「最近请求」按 id 倒序的稳定性。

#### E63 · 迁移：逐列 `PRAGMA table_info` 检查后 `ALTER TABLE ADD COLUMN`

- 行为：启动时 `executescript(SCHEMA)`（IF NOT EXISTS），再对 `api_keys`（accounts/models/note）、`usage_log`（latency_ms/first_token_ms/error_code）、`accounts`（profile/proxy/egress/health/checked_at/base_url）逐列探缺补齐；老库直接可读，旧 Key 行 `accounts/models` 解析为空列表。
- 证据：`webai2api/store.py:110-152`。
- 用例：`tools/store_system_probe.py S03`（构造老 schema → 12 列补齐、旧 Key 可读）——13/13 passed。
- Rust：迁移器做成幂等「ensure_column(table,col,ddl)」；不要引入版本号表（现有库没有，需要兼容）。

#### E64 · 单连接 + RLock 串行化；WAL + synchronous=NORMAL 常驻

- 行为：进程内共享一个 `sqlite3.Connection`（`check_same_thread=False`），`RLock` 串行化，允许同线程嵌套；每次 `_conn()` 退出时 `commit`，异常路径显式 `rollback`（连接不再关闭，残留事务会污染下一个操作）；连接建立即设 `journal_mode=WAL`、`synchronous=NORMAL`。8 线程并发写不丢行、不死锁。
- 证据：`webai2api/store.py:225-259`、`:147-151`。
- 用例：`tools/store_system_probe.py S02`（wal/NORMAL）、`S12`（8×20=160 行、无死锁）——13/13 passed。
- Rust：`Mutex<Connection>` 或连接池（`max_connections=1`）；每条写操作一个事务，错误必须 rollback。

#### E65 · 备份：在线备份 API + 每日一份保留 N 份

- 行为：`backup_to(dest)` 用 `sqlite3.Connection.backup` 导出**含 WAL 内容**的一致性快照（不复制文件）；`auto_backup(keep=7)` 每天一份 `backups/webai2api-YYYYMMDD.db`，已存在不重写，超出保留数删最旧；面板 `/system` 列最近 10 份。
- 证据：`webai2api/store.py:195-223`；`system_api.py:75-86`（列表）、`:98-104`（手动备份）。
- 用例：`tools/store_system_probe.py S05`（快照可读 1 行；4 旧份 + keep=2 → 2 份）、`S11`（`/system` 返回 backups）——13/13 passed。
- Rust：用 SQLite backup API（`rusqlite::backup`）；保留策略「按文件名排序后删前缀」。

#### E66 · 用量清理：按 ts 删 usage_log + 按天删 acc_stats；retain<=0 空转

- 行为：`prune_usage(retain_days)`：`retain<=0` 直接 0；否则删 `usage_log.ts < now-retain*86400` 与 `acc_stats.day < 今天-retain`，返回删除行数；启动时按设置清一次，后台线程每 6 小时清一次（改设置无需重启）；面板 `/system/usage/clean` 立即清 + `checkpoint` + 非零删除时 `vacuum`。
- 证据：`webai2api/store.py:154-167`；`app.py:35-54`、`:259-275`；`system_api.py:106-123`。
- 用例：`tools/store_system_probe.py S04`（删 1 条过期用量 + 1 个过期日；retain=0 空转）、`S11`（days=0 拒绝、days=7 删 1）——13/13 passed。
- Rust：`DELETE ... WHERE ts < ?` 走 `idx_usage_ts`；`vacuum` 只在确有删除时执行（全库重写很贵）。

#### E67 · WAL checkpoint / vacuum / 关闭

- 行为：`checkpoint()` 执行 `PRAGMA wal_checkpoint(TRUNCATE)` 把 WAL 归零；`vacuum()` 回收空间；`close()` 关闭共享连接（退出前 checkpoint 之后调用）。实测 1.9MB `-wal` → 0。
- 证据：`webai2api/store.py:185-193`、`:261-268`；调用 `run.py:37-52`（`_graceful_exit`）、`:248-256`（启动备份前 checkpoint）。
- 用例：`tools/store_system_probe.py S06`（50 条日志后 `-wal 1977632B → 0B`）——13/13 passed。
- Rust：退出钩子里 `wal_checkpoint(TRUNCATE)` 再 `close`；异常退出时必须保证 checkpoint 至少尝试一次。

#### E68 · 账号级日累计 `acc_stats` 与设置批量读

- 行为：`acc_stats(account_id, day, metric, value)` 用 `ON CONFLICT DO UPDATE value=value+excluded.value` 原子累加；`get_stat` 读当日值；`get_many(defaults)` 单次 `IN` 查询 ~37 个设置键（避免 37 次线程池往返）；`set_setting` upsert。
- 证据：`webai2api/store.py:665-679`、`:791-810`；`admin_api.py:266-270`（一次批量读）。
- 用例：`tools/store_system_probe.py S07`（累加=5；get_many 含默认值）——13/13 passed。
- Rust：累加 SQL 逐字保留（读改写会有并发丢更新）；`get_many` 用动态 `IN (?,?,...)`。

#### E69 · 用量导出：CSV + 公式注入防护 + BOM

- 行为：`/usage/export` 按筛选导出最多 100000 行，中文表头，`= + - @` 开头的单元格前加 `'`（防 Excel 公式执行），UTF-8 BOM 让 Excel 正确识别中文。
- 证据：`webai2api/admin_api.py:1003-1071`（防护 `:1038-1041`）。
- 用例：无离线用例——**未运行**（需起面板路由 + 造数据）。
- Rust：CSV 写出时对首字符 `=+-@\t\r` 做前缀转义；BOM 显式写入。

#### E70 · 用量查询面（供面板与 Rust 侧对齐）

- 行为：`usage_summary`（总览 + by_model/by_account/by_key + last24h + daily 182 天 + daily_by_key + errors top10 + 平均延迟/首 token）、`today_summary`、`recent_usage`（分页 + 筛选，`status="error"` = 一切非 ok）、`count_usage`（与列表同语义）、`recent_account_errors`（7 天内每账号最近一次失败）、`key_usage_map`、`key_detail`、`list_used_models`。
- 证据：`webai2api/store.py:476-783`。
- 用例：无独立用例——**未运行**（`tests/test_admin_perf.py`、`test_account_stats.py` 未跑）。
- Rust：`status="error"` 的「非 ok」语义必须与列表/计数共用一处实现，防分页总数与列表不一致（现有注释即为此审计）。

---

## 4. 系统集成

#### E71 · 托盘：打开面板 / 自启勾选 / 服务地址 / 退出

- 行为：`pystray` 图标（`assets/webai2api.ico`，缺失用纯色块）；菜单四项：打开面板（默认项）、开机自启（勾选态实时读 `autostart.is_enabled()`，切换后重建菜单）、只读服务地址、退出。`run_tray` 阻塞在主线程（纯后台模式），返回 True 表示用户点退出可安全关服务；非 Windows 或 `tray_enabled=false` 返回 False（服务常驻）。
- 证据：`webai2api/tray.py:19-28`（设置开关）、`:31-83`（图标与菜单）、`:86-105`（阻塞式）、`:108-118`（线程式兼容）。
- 用例：无离线用例（需要 GUI 与托盘权限）——**未运行**。
- Rust：用 `tray-icon` + `muda`；菜单勾选态从注册表实时读；退出路径只 stop 事件循环，落盘交给统一退出钩子。

#### E72 · 开机自启：HKCU Run（免管理员）+ 旧 .lnk 迁移

- 行为：`enable()` 写 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\webai2api = "<exe>" --background`（源码运行时 `pythonw.exe run.py --background`），并删除旧版启动文件夹 `webai2api.lnk`（否则开机仍弹浏览器）；`is_enabled` 认注册表**或**旧 lnk；`disable` 两者都清；非 Windows 返回 `{"ok":False,"error":"仅 Windows 支持开机自启"}`。
- 证据：`webai2api/autostart.py:17-19`（常量）、`:26-34`（命令）、`:49-65`（判定）、`:68-112`（启用/停用）；面板接线 `system_api.py:44-56`、`:88-96`。
- 用例：`tools/store_system_probe.py S13`（只读：`is_enabled=False`、命令含 `--background`；**未**执行 enable/disable，避免改注册表）——13/13 passed；`tests/test_autostart.py`（4 条，用 winreg stub 测 enable/disable/toggle/非 Windows）——45 passed。
- Rust：`HKCU\...\Run` + `REG_SZ`；enable 必须顺手删旧 lnk；非 Windows 返回不可用而不是 panic。

#### E73 · 日志：滚动文件 + 无控制台兜底 + 尾部查询

- 行为：优先写 exe 目录（打包）或仓库根（源码）`webai2api.log`，无权限回退用户数据目录；`RotatingFileHandler(maxBytes=10MB, backupCount=3)`；windowed exe 下 `sys.stdout/stderr` 为 None → 用 `_LogSink` 顶替（线程安全、不递归拿 logging 锁）；`/system/logs?lines=N` 读尾部（夹在 1..2000）。
- 证据：`run.py:88-176`（handler/回退/`_LogSink`）、`:174-176`（root handler 唯一化）；`system_api.py:125-138`。
- 用例：`tools/store_system_probe.py S11`（`/system/logs?lines=5` 返回 ≤5 行）——13/13 passed；日志回退分支为静态核对。
- Rust：`tracing-appender` 滚动（10MB×3）；stdout 为 None 时丢弃或写文件，不得 panic。

#### E74 · 错误上报：未处理异常 → 500 JSON + 最近 20 条环形缓冲

- 行为：`Exception` handler 记 error 日志（带 `exc_info`）、把 `{ts, method, path, error}` 追加进 `app.state.recent_errors` 并只留最近 20 条，返回 `{"error":{"message":"服务内部错误：...","type":"internal_error","code":"internal_error"}}`；`/admin/api` 前缀下的 `HTTPException` 统一返回 `{"ok":false,"error":...}`；`/system/errors` 返回最近 20 条（倒序）。
- 证据：`webai2api/app.py:123-154`；`system_api.py:140-146`。
- 用例：`tools/store_system_probe.py S11`（`/system/errors` 读到注入的 1 条）——13/13 passed。
- Rust：中间件里捕获 panic/error → 统一 JSON + 环形缓冲（`VecDeque` cap 20）；管理端与 API 的错误外壳分开。

#### E75 · 关机接口：先应答再 `os._exit(0)`

- 行为：`POST /system/shutdown` 立即返回 `{"ok":True}`，另起线程 sleep 0.3s 后 `os._exit(0)`（不复归、不触发 atexit）；正常退出路径是托盘「退出」→ `_graceful_exit()`（停中继 → checkpoint → close → `os._exit(0)`）。
- 证据：`webai2api/system_api.py:148-161`；`run.py:37-52`。
- 用例：**未运行**（会杀进程，探针刻意跳过）——仅静态核对。
- Rust：关机接口用 `CancellationToken` + 优雅关闭，避免 `process::exit` 跳过 flush；若保留硬退出，必须先 checkpoint。

#### E76 · 面板仅本机：中间件限制 + Host 白名单 + `/health` 降级

- 行为：`/admin` 与 `/admin/*` 只允许回环客户端，且 Host 必须是 `127.0.0.1/::1/localhost`（防 DNS 重绑定），带 `cf-connecting-ip/cf-ray/x-forwarded-for` 一律 403；API 路径不受此限（局域网/反代可接）。`/health` 按「可用且未冷却」计数，无可用号返回 `degraded`，带 `started_at` 供插件识别 sidecar 重启。
- 证据：`webai2api/app.py:156-197`、`:205-220`。
- 用例：无离线用例——**未运行**（`tests/test_headless_mode.py` 未跑）。
- Rust：中间件用 `ConnectInfo<SocketAddr>` + Host 校验；`/health` 的 `degraded` 语义保留（监控依赖）。

#### E77 · 系统端点聚合：`/system`、`/system/autostart`、`/system/backup`、`/system/usage/clean`

- 行为：`/system` 一次返回自启状态、备份列表（最近 10）、数据目录、用量库规模（字节/行数/最早/最新）；`/system/autostart` 后台线程执行并回读状态；`/system/backup` 触发 `auto_backup` 返回文件名；`/system/usage/clean` 校验 `days>0`、清理后 checkpoint、有删除才 vacuum。
- 证据：`webai2api/system_api.py:70-123`。
- 用例：`tools/store_system_probe.py S11`（`/system` 的 data_dir/backups/autostart；clean 的 0 拒绝与 7 删 1）——13/13 passed。
- Rust：这些端点保持「同步返回 + 重活 `spawn_blocking`」；`/system` 聚合查询要并发（备份目录 stat 与 DB 统计分开）。

#### E78 · 面板登录 token（保留形状）：12 小时 TTL + 8 次/5 分钟限速

- 行为：`/login` 校验 `admin_password`（`hmac.compare_digest`，两侧先 encode 防非 ASCII 抛错），失败记入 5 分钟窗口，≥8 次返回「尝试过于频繁」；成功签发 `token_hex(24)`，TTL 12h，顺手清过期；`no_password_login` 开关默认关，需密码登录后才能打开；`/logout` 撤销。**注意**：当前 `_guard` 已恒放行（2026-11-28 用户拍板面板无密码，靠本机限制）。
- 证据：`webai2api/admin_api.py:38-83`（常量与 `_TokenStore`）、`:144-149`（`_guard` 现状）、`:174-218`（login/logout）。
- 用例：无离线用例——**未运行**（`tests/test_no_password_login.py` 未跑）。
- Rust：若 Rust 侧继续免密，token 机制可作为兼容层保留；`compare_digest` 用 `subtle::ConstantTimeEq`。

---

## 5. DSML 解析器必须逐条通过的 15 个用例

> 执行体：`docs/refactor/checklist/tools/dsml_15_cases.py`；本次实跑 **15/15 PASS**（输出见 §0 运行记录 3）。
> 每条给出「输入要点 → 期望」，Rust 侧单测应一一对应（编号沿用 P01–P15）。

| # | 用例 | 输入要点 | 期望 |
|---|---|---|---|
| P01 | 基本 CDATA 多行 | 正文 + `invoke name="write"`，`filePath` CDATA、`content` CDATA 内含换行与 JSON 花括号 | 1 个 call；`filePath` 原样；`content` 逐字保留换行/花括号（不经 JSON 转义） |
| P02 | 正文与调用共存 | `前文` + 调用块 + `后文` | `strip_tool_markup` 后剩 `前文\n\n后文`，无 `<|DSML|` 残留 |
| P03 | CDATA 终止符转义 | 值 `a]]]]><![CDATA[>b`；渲染 `a]]>b` | 解析回 `a]]>b`；渲染含 `]]]]><![CDATA[>`（双向对称） |
| P04 | 嵌套 parameter → 对象 | `options` 内嵌 `depth=3`、`mode` CDATA | `options == {"depth": 3, "mode": "append"}` |
| P05 | `<item>` → 数组 | `tags` 下两个 `<item>` | `{"tags": ["a","b"]}` |
| P06 | JSON 字面量 | `content=true`、`options={"k":[1,2]}` | 还原为 `True` / `{"k":[1,2]}`（原生类型） |
| P07 | 纯文本值 | `filePath=D:\没有 CDATA.md` | 反斜杠路径逐字保留，不被当转义 |
| P08 | 白名单拒绝 | `invoke name="rm_rf"`；空 tools | 两种都返回 `[]` |
| P09 | 名字漂移归一 | `Write` / `Bash`；`Read-Thu` | `write` / `bash`；无命中丢弃 |
| P10 | 同名嵌套配对 | 外层 `a` 内含内层 `a` | 结果 `{"a": {"a": "x"}}`（不提前配对） |
| P11 | 缺 `</parameter>` | `command` 值后直接跟下一条 `parameter` | `command == "python a.py"`，值内不含 `DSML`、不被后一条污染 |
| P12 | 全角降级残片 | 值内 `<｜｜DSML｜｜ parameter name="w">`；Markdown 表格行 | 残片整段删除（两侧内容保留，当前实现会粘连，见 §1.4 注意项）；表格行与 `if a < b` 不动 |
| P13 | 漏根闭合 | 无 `</|DSML|tool_calls>` | 解析仍得 1 个 call；strip 后正文止于 opener（`前文`） |
| P14 | 病态输入护栏 | 600 层嵌套；20000 个未闭合开标签 | 均不崩、2s 内返回；深嵌套给 list（文本折叠），洪泛给 `[]`，strip 给 `前文` |
| P15 | 一轮一调用 + 往返 | 两个调用块；`render_dsml_assistant_tool_calls` 后回解析；chatglm pipeline 收口 | 均只 1 个 call；往返参数等价（含多行 content） |

---

## 6. 自检

### 6.1 条目总数与覆盖比例

- **条目总数：78 条**（E01–E78），分布：§1 工具层 38 条、§2 账号与登录 23 条、§3 存储 9 条、§4 系统集成 8 条。
- **规格点覆盖：24/24 = 100%**（另加超出规格的思考通道 3 条）
  - §1 九项：profile 声明、注入、流式扣留、DSML/CDATA 解析、marker 解析、白名单、结果预算、漏参自愈、`tool_choice=required` nudge —— 9/9。
  - §2 五项：登录态来源、WebView2 取 Cookie、账号字段、健康检查、冷却与配额 —— 5/5。
  - §3 五项：表结构、迁移、备份、用量清理、WAL —— 5/5。
  - §4 五项：托盘、自启、日志、错误上报、关机接口 —— 5/5。
- **文件覆盖：16/16 = 100%**（清单见 §0）。
- **可执行证据覆盖：53/78 条**有本次真跑的测试或探针用例；其余 **25 条**为静态核对或仅部分覆盖（已在条目里逐条标「未运行/部分覆盖」，没有用推断冒充实测）。
- **发现记录**：本次没有发现「现在就该修的崩溃/数据错误」；有三处需要在 Rust 侧决策的行为事实——① `_strip_marker_residue` 删除降级残片后两侧文本粘连（§1.4 E20）；② `_fix_arg_names` 的单字母键会被子串纠偏改名（实测 `a` → `filePath`，§1.5 E24 关联）；③ Kimi/Qwen 工具轮未关「思考顶正文」（§1.10 E38）。过程中探针首版断言与实现语义不符 7 处（P10、P12、T06、T07×2、S01、S10），均按实测语义修正后复跑，修正的是用例期望、不是源码行为；另有 1 处脚本转义语法错误（T17）已修。

### 6.2 未运行 / 不可运行项（如实列出）

| 条目 | 原因 |
|---|---|
| E12 会话盐装配 | 无独立用例；salt 参与哈希已由 T13 覆盖 |
| E15 `open_re` 兜底 | `tests/test_glm_marker_degraded.py` 未在本批运行 |
| E38 跨平台思考接线一致性 | 需各客户端全链路；本条只静态核对了构造参数 |
| E40/E41/E42/E45/E46 登录子进程与 JS | 需真实 GUI/WebView2 与线上页面；本任务禁止向线上账号发请求 |
| E48/E49/E50 面板账号端点 | 需起面板路由 + 造数据；本批未跑对应测试文件 |
| E52 四家健康检查 | 会向线上发请求，按约束不执行 |
| E55/E57/E58 冷却/选号/自动停用 | 需建池；纯逻辑未单独构造用例 |
| E61 批量清理 | 未单独构造 |
| E69 CSV 导出 / E70 用量查询面 | 需起面板路由 |
| E71 托盘 / E76 面板本机限制 | 需 GUI / 需起中间件 |
| E75 关机接口 | 会 `os._exit(0)`，探针刻意不调用 |
| E78 面板登录 token | `tests/test_no_password_login.py` 未运行 |

### 6.3 给 Rust 侧的三条硬约束（源自本次核对）

1. **指纹与格式是跨语言契约**：`conv_fingerprint` 的字段截断（200/500/200）与分隔符、`_norm_tool_name` 的 `- . _ → _`、`resolve_tool_name` 的排序键 `(k != name, len, k)` —— 任一处偏差都会表现为「会话全 miss / 调用静默丢失」，单测必须用 Python 侧输出做 golden。
2. **扣留器只有一套状态机**：增量口径是链路唯一可用的喂法；半截 opener 回扣长度 = `max(len(opener), 弹性前缀长)`，且「纯 `|`/纯 `<` 尾巴」永不吞。
3. **解析失败绝不变 502**：病态输入按阈值放弃（文本 >1e6、开标签 >512、深度 ≥24），返回空调用 + 原文清洗结果；`tool_choice=required` 的重试失败才允许显式报错。