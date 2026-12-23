# 04 — Anthropic 面离线 golden 基准（/v1/messages 与 /v1/models）

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

> 产出者：录包·Anthropic 面
> 产出：`tools/golden_anthropic/`（录包器 / 回放器 / 自检 / 跨面校验）、
> `fixtures/golden/anthropic/anthropic.ndjson`（12 个 case）、本文件。
>
> 一句话：**12 个 case，27740 字节基准，离线回放 12/12 全绿（157 项断言），
> 整链路重录逐字节一致，反向验证能抓到人为篡改。** 全部离线，不碰线上账号、不占 8800/8801。

---

## 1. 为什么需要它

Anthropic 面（`/v1/messages`）不是「另一套业务」，只是入口协议翻译：请求先
`anthropic_to_openai` 变成内部 OpenAI 形状，复用 `/v1/chat/completions` 的
鉴权/选号/重试/记账链路，再把响应翻译回 Anthropic 事件流
（`webai2api/gateway.py:925-1052`、`webai2api/anthropic_adapter.py:61-199`、
`:212-253`、`:300-529`）。

这条链路有两个字节级契约，只有在 P1 换内核时才会被真正检验：

1. **SSE 事件骨架**：`message_start → content_block_start → delta… → content_block_stop → message_delta → message_stop`，
   块索引、thinking 的 `signature_delta`、`stop_reason` 都不能少
   （`anthropic_adapter.py:481-529`）；
2. **错误体形状**：`{"type":"error","error":{"type","message"}}`，且 `error.type`
   必须落在 Anthropic 合法集合内（`anthropic_adapter.py:262-281`）。

grep 出来的单测能证明「函数被调用过」，但证明不了「整条路由吐出来的字节长什么样」。
本基准补的就是后者。

---

## 2. 产物清单

| 路径 | 作用 | 是否入库 |
| --- | --- | --- |
| `tools/golden_anthropic/golden_harness.py` | 公共库：NDJSON 读写、易变值归一化、SSE 解析、字节比较、断言收集、指纹校验 | 否（`tools/` 被忽略，见 §9.5） |
| `tools/golden_anthropic/record_golden.py` | 录包器：真实路由 + 假上游 + TestClient | 否 |
| `tools/golden_anthropic/replay_golden.py` | 回放器：frames 重建 / 逐 case 断言 / 整链路重录 | 否 |
| `tools/golden_anthropic/selfcheck.py` | 自检入口：可重复性 + 一致性 + 回放 + 反向验证 + 跨面 | 否 |
| `tools/golden_anthropic/tools/cross_fixture_check.py` | 用同一 loader 读 03/04 两份 fixture 的互操作验证 | 否 |
| `fixtures/golden/anthropic/anthropic.ndjson` | 基准本体，一行一 case，27740 字节 | 是（untracked，未被忽略） |

---

## 3. 文件格式

### 3.1 主文件：11 键，与 03-golden-openai 逐键对齐

实测（`tools/golden_anthropic/tools/cross_fixture_check.py` 输出）：

```
顶层键（11 个）: ['case', 'request', 'upstream_frames', 'our_sse_chunks', 'our_json',
                 'expect', 'session', 'turn', 'accounts', 'picks', 'sticky_seed']
expect 键（7 个）: ['status', 'content_type_prefix', 'body_bytes', 'body_sha256',
                  'sse_events', 'upstream_calls', 'pick_calls']
```

| 字段 | 语义（Anthropic 面取值） |
| --- | --- |
| `case` | case 名，同时是回放器的断言分派键（`CHECKS[case]`） |
| `request` | `{method, path, headers, json}`；`x-api-key` 写占位符 `{{API_KEY}}`，另 optional `raw_body`（非法 JSON case） |
| `upstream_frames` | 每次上游调用的 envelope 列表；无上游的 case 为 `[]` |
| `our_sse_chunks` | 本网关吐出的 SSE 分块（字符串数组，按 ASGI 实际分块） |
| `our_json` | 非流式响应体（流式 case 为 `null`；首块前失败的流式请求也是 JSON） |
| `expect` | 见 3.2 |
| `session` / `turn` | 会话名 / 轮次（回填 case 的 `turn=2`） |
| `accounts` | 假账号池，本面固定 `["acct-golden"]` |
| `picks` | 每次 `registry.pick` 的调用记录 `{model, exclude, allowed, prefer, return}` |
| `sticky_seed` | 本面恒 `null`（单账号，粘性无意义） |

### 3.2 `expect`：期望值全部是「可重算」的

| 键 | 说明 |
| --- | --- |
| `status` | HTTP 状态码（400/401/429/502 等错误映射必须靠它区分） |
| `content_type_prefix` | `text/event-stream` / `application/json` |
| `body_bytes` / `body_sha256` | **归一化后**响应字节的长度与 sha256 |
| `sse_events` | 与 `our_sse_chunks` 相同的列表（冗余存放，回放器会断言二者相等） |
| `upstream_calls` | 真实打了几次上游：`[{"account": "acct-golden", "call": 0}]` |
| `pick_calls` | 选号次数（429 case 为 2：首轮 + 排除后重选） |

哈希算法与 03 完全一致（用 03 已落盘的 `nonstream_basic` 反推验证过）：
JSON 用 `json.dumps(body, ensure_ascii=False, separators=(",", ":"))` 的 UTF-8 字节，
流式用 `"".join(chunks)` 的 UTF-8 字节。

### 3.3 `upstream_frames` 的两层结构

外层是「一次上游调用」，内层 `frames` 才是帧：

```json
{"account": "acct-golden", "call": 0, "attempt": 0, "kind": "sse",
 "yield": true, "frames": ["data: {...}\n\n", "..."],
 "payload": {"model": "GLM-5.3-Flash", "messages": [...], "stream": true, "_wapi_key_id": "key-<VOLATILE_ID>"}}
```

- `kind`：`sse`（流式帧）/ `json`（非流式响应，`frames` 只有一个 JSON 字符串）/
  `raise`（上游一开始就抛，`frames` 为空，额外带 `raise: {type, message}`）/
  无上游时为 `upstream_frames: []`。
- `payload` 是该次调用**真实收到的上游入参**（归一化后）。tool_result 回填、
  占位 system 这两条最容易漂的行为，断言直接读它，不需要另存 sidecar 文件。

### 3.4 归一化：不归一化就没有可重复的字节基准

网关输出里有 4 类随机值，不替换掉，两次录制必然不同：

| 随机值 | 产生位置 | 替换为 |
| --- | --- | --- |
| `msg_` + 24 hex | `anthropic_adapter.py:241`、`:343` | `msg_<VOLATILE_ID>` |
| `toolu_` + 16 hex | `anthropic_adapter.py:232`、`:389` | `toolu_<VOLATILE_ID>` |
| `call_` + 16 hex | `anthropic_adapter.py:91` | `call_<VOLATILE_ID>` |
| `webai2api_` + 32 hex（thinking 签名） | `anthropic_adapter.py:209` | `webai2api_<VOLATILE_SIG>` |
| `key-` + 12 hex / `sk-` + 40 hex | `store.py:95-96`、`:378` | `key-<VOLATILE_ID>` / `sk-<API_KEY>` |

实现见 `golden_harness.py` 的 `normalize_text` / `normalize_obj`（对 JSON 递归）。
**因此 `body_bytes` / `body_sha256` 是「归一化后」的字节**——这是与 03 唯一的
语义差异（03 的上游 id 本身就是固定的 `chatcmpl-golden`，不需要归一化）。

### 3.5 case 尺寸一览（本次录制真实值）

| case | status | content-type | chunks | body_bytes | sha256 前 12 | picks | calls | turn |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| messages_stream_text | 200 | text/event-stream | 11 | 1457 | 33825d575f66 | 1 | 1 | 1 |
| messages_stream_tool_use | 200 | text/event-stream | 7 | 1024 | 4f0f6d9e51be | 1 | 1 | 1 |
| messages_stream_tool_use_parallel | 200 | text/event-stream | 9 | 1287 | 12c706d6b070 | 1 | 1 | 1 |
| messages_tool_result_roundtrip | 200 | application/json | 0 | 231 | c64000a22011 | 1 | 1 | 2 |
| messages_system_prompt | 200 | application/json | 0 | 221 | 8dc9f6bdda13 | 1 | 1 | 1 |
| messages_max_tokens_truncation | 200 | application/json | 0 | 251 | fc4751da2e6b | 1 | 1 | 1 |
| messages_upstream_error_429 | 429 | application/json | 0 | 122 | 907fd79c3e58 | 2 | 1 | 1 |
| messages_stream_upstream_auth_error | 401 | application/json | 0 | 126 | 455c476bacb9 | 2 | 1 | 1 |
| models_list | 200 | application/json | 0 | 490 | 86ee80b7e3d8 | 0 | 0 | 1 |
| messages_missing_messages | 400 | application/json | 0 | 92 | 08c17be5a13f | 0 | 0 | 1 |
| messages_invalid_json_body | 400 | application/json | 0 | 96 | 28cb02316cfe | 0 | 0 | 1 |
| messages_bad_key | 401 | application/json | 0 | 95 | 812f95ba3575 | 0 | 0 | 1 |

---

## 4. 每个 case 断言什么

断言函数登记在 `replay_golden.py` 的 `CHECKS`，共 157 项；每个 case 先跑
`check_fixture_integrity`（基准自洽：`body_bytes`/`body_sha256`/`sse_events`
与录制输出一致），再跑语义断言，最后跑「frames → 翻译器 → 字节比对」。

| # | case | 请求要点 | 上游 | 关键断言 | 依据 |
| --- | --- | --- | --- | --- | --- |
| 1 | `messages_stream_text` | 流式、无 tools、带 thinking | 空 role → thinking → 两段正文 → finish=stop → usage 帧 | 首/尾事件为 `message_start` / `message_stop`；delta 序列 `thinking_delta, signature_delta, text_delta, text_delta`；块索引 `[0,1]`；正文 `你好，世界`；`stop_reason=end_turn`；usage `{3,4}`；签名以 `webai2api_` 开头 | `anthropic_adapter.py:355-406`（切块）、`:408-478`（feed）、`:481-529`（finish）；`tests/test_anthropic_api.py:263-291` |
| 2 | `messages_stream_tool_use` | 流式 + 一个 tools 定义 | 两个 `tool_calls` 参数分片 → finish=tool_calls | 单块 `tool_use`，`id=call_z`、`name=write`；两个 `input_json_delta` 拼成合法 `{"filePath": "a.txt"}`；`stop_reason=tool_use` | `anthropic_adapter.py:444-474`；`tests/test_anthropic_api.py:293-346` |
| 3 | `messages_stream_tool_use_parallel` | 流式 + 两个并行调用 | call_A / call_B 先后到场 | 必须开 **两个** `tool_use` 块，索引 `[0,1]`，name 分别 `write`/`read`，`content_block_stop` 顺序 `[0,1]`，参数按块归位 | `anthropic_adapter.py:355-406`（tool→tool 换 id 必切块）；`tests/test_anthropic_nightfix_1101.py:34-71` |
| 4 | `messages_tool_result_roundtrip` | 第二轮：assistant.tool_use + user.tool_result | 非流式 `stop` | 响应正文 `文件写好了`；**上游入参**角色序 `["system","user","assistant","tool"]`；`tool.tool_call_id=call_z`、内容 `写入成功`；assistant 的 `tool_calls[0].id=call_z`、arguments 回译 `{"filePath":"a.txt"}`；未指定 `tool_choice` 时不得注入 | `anthropic_adapter.py:84-128`；`gateway.py:977-992`；`tests/test_anthropic_api.py:494-604` |
| 5 | `messages_system_prompt` | `system: "客户的真实系统指令"` | 非流式 | 响应正文 `好的`；上游入参**有且仅有 1 条** system，内容等于客户端原文（占位不得挤到前面） | `gateway.py:981-992`；`tests/test_anthropic_api.py:640-674` |
| 6 | `messages_max_tokens_truncation` | `max_tokens: 16` | 非流式 `finish_reason=length` | `stop_reason=max_tokens`；`output_tokens=16`；上游入参 `max_tokens=16` 透传 | `anthropic_adapter.py:29-35`、`:239-248` |
| 7 | `messages_upstream_error_429` | 非流式 | 上游 `RuntimeError("429 Too Many Requests…")` | 429 + `rate_limit_error` + 文案含「限流」；无 SSE；`pick_calls=2`（排除后不再返回同号、立即失败不空转） | `gateway.py:630-687`、`:1006-1019`；`gateway.py:254-255` 分类 |
| 8 | `messages_stream_upstream_auth_error` | 流式 | 首块即 `data: {"error":…}` | **首块前失败必须回 JSON**（401 + `authentication_error`），不能是已 200 的半截 SSE | `gateway.py:1217-1251`（带内错误抛异常）、`:737-761`；`tests/test_anthropic_api.py:349-357` |
| 9 | `models_list` | GET `/v1/models` + 有效 Key | 无 | `object=list`；`data` 非空；每项 `object=model`、`owned_by=<provider>-web`；id 唯一 | `gateway.py:457-477` |
| 10 | `messages_missing_messages` | 只有 `model`/`max_tokens` | 无 | 400 + `invalid_request_error` + 「缺少 messages 字段」 | `gateway.py:967-971` |
| 11 | `messages_invalid_json_body` | 原始 body `{"model": …, "messages": [` | 无 | 400 + `invalid_request_error` + 「请求体不是合法 JSON」 | `gateway.py:960-966` |
| 12 | `messages_bad_key` | `x-api-key: sk-wrong-golden` | 无 | 401 + `authentication_error` + 文案含 API Key；不得打上游 | `gateway.py:940-944` |

必需 8 类 → case 的对应：流式 text=#1、流式 tool_use=#2、tool_result 回填=#4、
system 提示=#5、max_tokens 截断=#6、上游错误映射=#7+#8、`/v1/models`=#9、
非法请求体拒绝=#10+#11。额外补了 #3（并行工具，A1 回归）与 #12（鉴权拒绝）。

---

## 5. 怎么回放

```bash
PY="./.venv-p0/Scripts/python.exe"
cd .

# 只跑离线回放（不 import app，最快，适合 CI 单测）
"$PY" tools/golden_anthropic/replay_golden.py --offline-only

# 离线回放 + 整链路重录逐字节比对（默认）
"$PY" tools/golden_anthropic/replay_golden.py

# 完整自检（可重复性、基准一致性、回放、反向验证、跨面互操作）
"$PY" tools/golden_anthropic/selfcheck.py

# 重录基准（改了契约/加 case 之后）
"$PY" tools/golden_anthropic/record_golden.py
```

退出码：`0` 全绿，`1` 有失败（失败明细逐条打印 case 名与期望/实际）。

三种模式各管一件事：

1. **离线重建**：只 import `webai2api.anthropic_adapter`，把 `upstream_frames`
   重新喂给 `AnthropicStreamTranslator`（或 `openai_to_anthropic`），产出与
   `our_sse_chunks`/`our_json` 逐字节比对。它锁的是**翻译逻辑**。
2. **逐 case 断言**：锁的是**语义**（事件骨架、stop_reason、错误类型、上游入参）。
3. **整链路重录**：用 `record_golden.record_all` 重新走 FastAPI 路由，两份文件
   字节相等。它锁的是**路由接线**（鉴权、413/400 顺序、system 占位插入点）。

新增 case 的流程：在 `record_golden.build_cases()` 里加一条（`request` +
`upstream` + `kind`），在 `replay_golden.CHECKS` 里登记同名断言函数，重录、
`git diff` 只应看到新增行。

---

## 6. 覆盖了什么

- 协议出口：SSE 事件骨架与块管理（thinking→text、text→tool、tool→tool 换 id）、
  `message_delta.usage`、`stop_reason` 全映射（`anthropic_adapter.py:29-35`）。
- 协议入口：system 字符串、内容块数组、tool_use/tool_result、tools 的
  `input_schema`、`max_tokens` 透传（`anthropic_adapter.py:61-199`）。
- 路由行为：`x-api-key` 鉴权（401）、缺字段/坏 JSON（400）、上游 429/流内错误
  映射（429/401）、`/v1/models` 列表结构。
- 选号行为：正常 1 次 pick；失败后排除并重选、无二账号立即失败（`picks` 记录）。

## 7. 明确没覆盖（别把它当全量契约）

| 缺口 | 原因 / 现状 |
| --- | --- |
| 请求体 32MB 上限的 413 | `gateway.py:949-958`；录 32MB 会让基准文件爆炸，未录 |
| Key 被禁用 403、Key 模型白名单 403 | `gateway.py:501-502`、`:529-530`；未录 |
| `/v1/models` 的 Key 模型白名单过滤 | `gateway.py:470-476`；未录（需要带 `models` 的 Key） |
| 多账号换号成功路径（429 后换到健康号） | 假上游只有 1 个账号，只验证了「无二账号立即失败」；换号成功路径由 03 面覆盖 |
| 图片/文档块降级占位（A2） | `anthropic_adapter.py:129-141`；单测覆盖（`test_anthropic_nightfix_1101.py:96-125`），未录端到端 |
| 参数被 thinking 打断后重开 tool_use 块（D8） | `anthropic_adapter.py:466-474`；单测覆盖（`test_anthropic_nightfix_1101.py:74-93`），未录端到端 |
| tool_result 乱序精确配对（B2） | `anthropic_adapter.py:113-121`；单测覆盖（`test_anthropic_nightfix_1101.py:140-160`），未录端到端 |
| `tool_choice` 官方对象形态（B6） | `anthropic_adapter.py:184-194`；单测覆盖，未录端到端 |
| 客户端断开（GeneratorExit）后的内层关闭与记账 | `gateway.py:1041-1050`；TestClient 难以稳定复现 |
| 上游超时（504）与非流式 5xx | 未录；映射规则见 `gateway.py:128-155` |
| `/v1/models` 跨机器一致性 | 清单 = `models_config.all_models()`（`data/models.json`）∪ `PROVIDER_MODELS` 代码兜底（`providers.py:205-216`），再由 `ProviderRegistry.model_catalog()` 按活跃账号/平台开关过滤（`providers.py:334-351`）；本机 `data/models.json` 会影响结果 |

最后一条要特别注意：`models_list` 的 `body_sha256` 是**本机模型清单**的指纹。
换一台机器重录，这一条会红——这不是 bug，是基准记录了录包时的配置。跨机使用时
把该 case 的比较降级为结构断言（`check_models_list` 已只断言结构，`body_sha256`
由整链路重录负责）。

---

## 8. 与 `03-golden-openai` 的 harness 合并点

### 8.1 已实测的互操作性（不是设想）

`tools/golden_anthropic/tools/cross_fixture_check.py` 用**同一个 loader + 同一个
完整性校验器**读了 03 与 04 两份 fixture：

```
openai case 13 条 / anthropic case 12 条
顶层键（11 个）: ['case', 'request', 'upstream_frames', 'our_sse_chunks', 'our_json',
                 'expect', 'session', 'turn', 'accounts', 'picks', 'sticky_seed']
expect 键（7 个）: ['status', 'content_type_prefix', 'body_bytes', 'body_sha256',
                  'sse_events', 'upstream_calls', 'pick_calls']
同一完整性校验器跑了 75 项断言，失败 0
跨面互操作：通过
```

### 8.2 应抽成公共库的函数（现居 `tools/golden_anthropic/golden_harness.py`）

`03-golden-openai.md:326-343` 已点名它那侧的候选部件（`Session` / `FakeClient` /
`FakeAccount` / `PickScript` / `UpstreamCallLog`、`Session.send`、`record_line`、
`split_sse_events`）。两边对照如下：

| 能力 | 03 侧（现有） | 04 侧（现有） | 合并建议 |
| --- | --- | --- | --- |
| 随机值归一化 | 无（其上游 id 固定） | `normalize_text` / `normalize_obj` | **进公共库**，03 接入后正则不匹配即原样 |
| NDJSON 读写 | 内联在 `record_line` | `dump_cases` / `load_cases` | **进公共库**（`load_cases` 已实跑 03 的 13 条） |
| 任意 JSON 行写入 | `record.py` 内联 | `dump_records` | 合并为 `dump_records` |
| SSE 解析 | `split_sse_events`（`harness.py:119`）按空行切块、**保留分隔符但不暴露 `event:` 名** | `parse_sse` 暴露 `(event, data_raw, parsed)` | 两者互补：块序列比较用 03 的切法，Anthropic 语义断言必须用 `parse_sse`。03 文档说「Anthropic SSE 同样适用」只对「切块」成立 |
| 字节基准 | `body_sha256`（`harness.py:512` 的 `replay_line`） | `body_fingerprint_sse/json` | **进公共库**；03 的 13 条已用同一函数重算通过 |
| 断言收集 | 逐项 `errors.append` | `Checker` | 合并为 `Checker`（失败一次报全） |
| 基准自洽 | 无独立校验 | `check_fixture_integrity` | **进公共库**，已实跑两份文件共 75 项 |
| 重建比对 | 无（整链路重录） | `compare_case_output` | 03 可选用；04 的离线模式必须留 |
| 假账号 / 假上游 / 选号脚本 | `Session` / `FakeClient` / `PickScript` | `_FakeAccount` / `FakeUpstream` / `_pick` 闭包 | **抽 `session.py`**：两边的差异只在「账号池大小」和「是否记录 pick 入参」，我的实现已经记录 `picks`（`{model, exclude, allowed, prefer, return}`），与 03 的 `PickScript.calls` 同构 |
| 发请求的 driver | `Session.send`（`harness.py:368`）、`record_line`（`harness.py:407`）写死 `POST /v1/chat/completions` | `record_case` 读 `request["method"]` + `request["path"]` | **以 04 的 driver 为准**（03 文档 §10 也是这个建议），合并后 03 只需改一处 |
| 上游入参校验 | `replay_line` 逐帧 `payload` 深度相等 + `picks` 逐项 | `replay_through_app` 现在同样做字段级比较（picks / upstream_frames / upstream_calls / expect） | 合并为「字段级比较 + 字节比较」两层，失败信息可读 |

### 8.3 建议的最终目录与接口

```
tools/golden_common/harness.py        # 上表「进公共库」的部分，无业务 import
tools/golden_common/session.py        # Session/FakeAccount/FakeClient/PickScript（从 03 抽，driver 参数化）
tools/golden_common/replay_cli.py     # 遍历 fixtures/golden/*/，按目录选 CHECKS 注册表
tools/golden_openai/{record,replay}.py
tools/golden_anthropic/{record,replay}.py
```

公共 CLI 的接口建议（两面现有函数已满足）：

```python
def replay(fixture_dir: Path, offline_only: bool = False, quiet: bool = False
           ) -> tuple[bool, dict]:
    """返回 (是否全绿, {"cases","passed","checks","through_app","failures"})"""
```

P1 的 Rust 回放器只需要认 11 个键 + 7 个 expect 键；`upstream_frames[].payload`
就是「上游该收到什么」的唯一真相，可以直接和 Rust 侧序列化结果对拍。

### 8.4 三处口径差异（合并时要拍板）

1. **字节哈希的输入**：03 的 `body_sha256` 是「响应原始字节」（`03-golden-openai.md:100-105`）；
   04 是**归一化后**字节，因为 `msg_` / thinking 签名来自 uuid
   （`anthropic_adapter.py:209`、`:241`、`:343`）。建议公共库只提供
   `body_fingerprint_*`，由各面在调用前决定是否先 `normalize_*`。
2. **`split_sse_events` 的语义**：03 的切法保留 `

` 但不解析 `event:` 行；
   04 的 `expect.sse_events` 与 `our_sse_chunks` 是同一份列表（一事件一 chunk）。
   合并后「块序列比较」可直接复用，「事件名/事件类型断言」走 `parse_sse`。
3. **`tools/` 被 git 忽略**：`.gitignore:15` 是 `/tools/`（实测
   `git check-ignore -v tools/golden_anthropic/record_golden.py` →
   `.gitignore:15:/tools/`），两面的录包器都不会入库；`fixtures/golden/*/` 是
   untracked 可见。是否给 `tools/golden_*/` 加白名单，由仓库主决定
   （本次不动 `.gitignore`）。

---

## 9. 运行记录（真实命令 + 真实输出）

### 9.1 录包

```
$ ./.venv-p0/Scripts/python.exe tools/golden_anthropic/record_golden.py
录制完成：12 个 case，anthropic.ndjson 27740 字节
输出目录：.\fixtures\golden\anthropic
```

### 9.2 回放（离线 + 整链路）

```
$ ./.venv-p0/Scripts/python.exe tools/golden_anthropic/replay_golden.py
载入 12 个 case（8 条上游入参指纹）
PASS messages_stream_text（19 项断言）
PASS messages_stream_tool_use（15 项断言）
PASS messages_stream_tool_use_parallel（14 项断言）
PASS messages_tool_result_roundtrip（19 项断言）
PASS messages_system_prompt（11 项断言）
PASS messages_max_tokens_truncation（10 项断言）
PASS messages_upstream_error_429（14 项断言）
PASS messages_stream_upstream_auth_error（11 项断言）
PASS models_list（13 项断言）
PASS messages_missing_messages（10 项断言）
PASS messages_invalid_json_body（10 项断言）
PASS messages_bad_key（11 项断言）

离线回放：12/12 通过，断言 157 项，失败 0
整链路重录：OK — 重录 12 个 case（27740 字节）与基准逐字节一致

全绿。
```

### 9.3 自检

（摘录：中间两次回放的逐 case PASS 行已省略，结论行全部保留）

```
$ ./.venv-p0/Scripts/python.exe tools/golden_anthropic/selfcheck.py
[1] 基准文件：12 个 case，27740B（anthropic.ndjson）
[2] 两次录制逐字节一致：是
[3] 基准与本次录制一致：是
[4] 反向验证（篡改一个正文 + 同步改哈希）：回放器 抓到漂移
    抓到的失败：messages_stream_text: 正文拼接：期望 '你好，世界'，实际 '你坏，世界'；流式输出与重建不一致
[5] 跨面互操作（同一 loader 读 03/04 两份 fixture）：通过（openai 13 条 + anthropic 12 条，75 项断言）

==== 自检结论 ====
case 数：12
基准字节：27740B（anthropic.ndjson）
整链路重录：全绿
反向验证：通过
跨面互操作：通过
全部通过。
```

反向验证的做法值得强调：篡改时**把 `expect` 的 `sse_events` / `body_bytes` /
`body_sha256` 一起改对**，让基准保持「自洽」。回放器仍然报红——说明抓到它的是
「frames → 翻译器重建」和语义断言，而不是哈希自洽检查的假阳性。

### 9.4 既有测试回归（证明录包环境没改坏仓库）

```
$ ./.venv-p0/Scripts/python.exe -m pytest tests/test_anthropic_api.py \
      tests/test_anthropic_nightfix_1101.py -q -p no:cacheprovider
.......................                                                  [100%]
23 passed, 1 warning in 0.74s
```

### 9.5 `tools/` 的 git 可见性（如实记录）

```
$ git check-ignore -v tools/golden_anthropic/record_golden.py
.gitignore:15:/tools/	tools/golden_anthropic/record_golden.py
```

---

## 10. 维护注意

- 改 `anthropic_adapter.py` 的事件语义 → `replay_golden.py --offline-only` 必红；
  确认新行为合理后重录，并在 §4 表里同步断言。
- 新增随机值来源（比如新的 id 前缀）→ 同步 `golden_harness._VOLATILE`，否则
  「两次录制一致」会立刻失败（自检 [2]）。
- 改 `models.json` 或换机器 → `models_list` 的哈希会变；按 §7 最后一条处理。
- 任何「先改基准再改代码」的做法都会在 `selfcheck.py` 的反向验证与
  `expect` 自洽校验上暴露出来——这是本基准存在的意义。