# 01 · 线协议契约（冻结版）

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

> 状态：**冻结**。本文只记录当前代码**真实存在**的线上行为，不写「应该如此」。
> 快照日期：2026-12-19；行号对应当日仓库。任何推断都标了依据（`文件:行` 或命令输出）。
> 复现脚本：`docs/refactor/tools/count_routes.py`、`docs/refactor/tools/probe_contract.py`。
>
> **范围边界**：契约只覆盖三个公开端点 `/v1/models`、`/v1/chat/completions`、`/v1/messages`
> 的「客户端 ↔ 网关」这一段，以及「网关 ↔ 适配器」的接口形状（chunk/usage/错误）。
> 「上游网站 ↔ 适配器」的字节（WebSocket、Connect 帧、网页风控参数）不在本文，
> 本文只按源码确认适配器最终吐给网关的形状；未对真实上游录包（本任务只做离线静态分析 +
> 进程内假客户端运行，见 §0.2）。

---

## 0. 证据与自检

### 0.1 读过的文件（全部逐行读过，非摘要）

| 文件 | 行数 | 用途 |
|---|---|---|
| `webai2api/gateway.py` | 1268 | 三端点、鉴权、选号、重试、SSE 透传、错误翻译 |
| `webai2api/anthropic_adapter.py` | 529 | Anthropic 请求/响应/流式翻译、错误体 |
| `webai2api/providers.py` | 472 | 模型目录、provider 路由、禁用、pick 包装、auth 失败计数 |
| `webai2api/store.py` | 810 | Key/账号/用量表结构、find_key、log_usage |
| `webai2api/models_config.py` | 374 | 模型前缀路由、`internal_map`（对外名→上游内部 ID，活代码）、`models.json` 热加载；`aliases`/`canonical_name`/`resolve_model` 在请求链路无调用点（仅 `tests/test_models_config.py:56-59` 断言，面板只编辑配置不回读生效） |
| `webai2api/tools/pipeline.py` | 285 | 工具四步编排 |
| `webai2api/tools/profile.py` | 208 | ToolProfile 字段与五家内置值 |
| `webai2api/adapters/base.py` | 350 | AccountClient/冷却/GenericClientPool.pick |
| `webai2api/transport.py` | 238 | 站点接入契约、GenericPseudoClient 的 chunk 形状 |
| 附加核对 | — | `adapters/deepseek/pool.py`、`adapters/reasoning_bridge.py`、`adapters/tool_bridge.py`、`tools/registry.py`、`tools/prompts.py`、各 provider `client.py` 的 chunk 构造与 `[DONE]` 位置、`app.py` 路由装配 |

### 0.2 自检命令与真实输出

**路由统计**（`.venv-p0/Scripts/python.exe docs/refactor/tools/count_routes.py`，真实输出，10 行）：

```
tmp_dir=<temp>/wapi-routes-bzcx3j2y
headless_route_count=20
full_route_count=64
full_v1_route_count=3
v1_routes:
  GET          /v1/models                   _EffectiveRouteContext
  POST         /v1/chat/completions         _EffectiveRouteContext
  POST         /v1/messages                 _EffectiveRouteContext
gateway_documented_endpoints=3 (/v1/models, /v1/chat/completions, /v1/messages)
match= True
openapi_paths=54
```

结论：`/v1` 下实际注册 **3** 个端点，与文档列出的端点数 **3** 一致（`match=True`）。
全量 app 64 条路由（含 `/admin/*`、`/internal/*`、`/health`、静态挂载），headless app 20 条
（`app.py:199-243`：headless 只挂 gateway + internal + `/health`）。

**契约探针**（`.venv-p0/Scripts/python.exe docs/refactor/tools/probe_contract.py`，真实输出，前 18 行）：

```
[A1 无Key] [401, {"error": {"message": "缺少或无效的 API Key", "type": "authentication_error", "code": "authentication_error"}}]
[A2 错Key] [401, {"error": {"message": "缺少或无效的 API Key", "type": "authentication_error", "code": "authentication_error"}}]
[A2b 脏Bearer清洗] [200, "list"]
[A3 x-api-key鉴权] [200, ["data", "object"]]
[A4 Key禁用] [403, {"error": {"message": "该 API Key 已被禁用", "type": "permission_error", "code": "permission_error"}}]
[A4b 禁用Key仍列模型] [200, "list"]
[A5 坏JSON] [400, {"error": {"message": "请求体不是合法 JSON", "type": "invalid_request_error", "code": "invalid_request_error"}}]
[A6 无messages] [400, {"error": {"message": "缺少 messages 字段", "type": "invalid_request_error", "code": "invalid_request_error"}}]
[A7 模型越权] [403, {"error": {"message": "该 API Key 无权使用模型 deepseek-v4.1-flash", "type": "permission_error", "code": "permission_error"}}]
[A8 模型白名单过滤] [200, ["GLM-5.3"]]
[A9 账号越权] [403, {"error": {"message": "该 API Key 无权使用指定账号", "type": "permission_error", "code": "permission_error"}}]
[B1 无可用账号] [503, {"error": {"message": "没有可用的账号，请先在面板添加并启用账号", "type": "unavailable", "code": "unavailable"}}]
[B2 全冷却] [429, {"error": {"message": "上游限流，账号冷却中，约 2 分钟后自动恢复；也可先换用其他模型", "type": "rate_limit_error", "code": "rate_limit_error"}}]
[C1 流式状态/类型] [200, "text/event-stream; charset=utf-8"]
[C2 逐字节透传] true
[C3 首包是role] {"role": "assistant", "content": ""}
[C4 网关不补[DONE]] [true, false]
（C5 起为多行输出，见 §3.2 原文引用；exit=0）
```

其余探针（D1–D3、E1–E5、F1–F3、G×10、H1–H4）全部 `exit=0`，关键行见 §3/§4/§5/§8。
`G` 系列 10 条错误字符串 → HTTP/分类 → 消息的实测结果见 §5.1。

---

## 1. 端点总览

| # | 方法/路径 | 鉴权 | 请求体 | 成功响应 | 实现 |
|---|---|---|---|---|---|
| 1 | `GET /v1/models` | Key（Bearer / x-api-key / api-key） | 无（query 全忽略） | `{"object":"list","data":[…]}` | `gateway.py:457-477` |
| 2 | `POST /v1/chat/completions` | 同上 | OpenAI Chat Completions JSON | 非流式：适配器响应体原样；流式：`text/event-stream` | `gateway.py:920-922` → `479-918` |
| 3 | `POST /v1/messages` | 同上（Anthropic 习惯 `x-api-key`） | Anthropic Messages JSON | 非流式：Anthropic message；流式：Anthropic SSE | `gateway.py:925-1052` |

三端点共用的前置检查顺序（`/v1/chat/completions` 与 `/v1/messages` 一致）：

1. 提取 Key（`_extract_api_key`，`gateway.py:62-70`）→ 非空才查库（`487-488`）；
2. `store.find_key` 命中且 `enabled`（`501-502`）；
3. `Content-Length` > 32 MiB → 413（`gateway.py:36, 506-512`；Anthropic 路径 `949-958`）；
4. JSON 解析 / 顶层为 dict / `messages` 非空（`513-520`，Anthropic `960-971`）。

**不在契约内**：`/health`（`app.py:205-220`）、`/admin/*`（`app.py:200-241`，仅本机 + Host 白名单，
`app.py:168-197`）、`/internal/*`（仅 headless/带 `internal_token` 时挂载，`app.py:108-114`）。
但注意：`/admin` 与 `/internal` **不受**本契约的 Key 鉴权体系保护，P1 复刻时不要把它们混进 `/v1` 的中间件。

---

## 2. 请求字段表

### 2.1 `POST /v1/chat/completions`（OpenAI 形状）

「采纳」列含义：**网关或至少一个内置适配器真的读了该字段**；只被自定义站点透传的标「部分」。

| 字段 | 是否采纳 | 采纳者 / 证据 | 缺省行为 |
|---|---|---|---|
| `model` | 采纳 | 网关路由 `gateway.py:523`；对外名→上游内部 ID：`models_config.internal_id()`（`models_config.py:286-289`，调用点 `kimi/client.py:293-300`、`openai_compat/config.py:42-47`）；适配器 `kimi/client.py:695`、`qwen/client.py:529`、`chatglm/client.py:1039` | 缺失 → `DEFAULT_MODEL="deepseek-v4.1-flash"`（`providers.py:17`）；未知模型按前缀表推断，全部不命中回落 `deepseek`（`models_config.py:271-283`）；`internal_map` 未配置时内部 ID 原样等于对外名 |
| `messages` | **必填** | 网关 `gateway.py:519-520`；`_conv_key` `372-421`；各适配器 | 缺失或空列表 → 400 `缺少 messages 字段`；非 dict 元素被忽略（`_messages_text` `169-171`） |
| `stream` | 采纳 | 网关 `gateway.py:524` | 假值 → 非流式（一次性 JSON） |
| `tools` | 采纳 | 工具层 `tools/pipeline.py:52,65-74`；kimi `client.py:662`、qwen `client.py:208`、chatglm `client.py:283` | 缺省 `[]` → 工具层整体旁路（`pipeline.py:65-67`）；不校验 schema 合法性 |
| `tool_choice` | 采纳 | `pipeline.py:68-74`；`tool_bridge.py:1262`（forced 判定） | 缺省视为 auto；`"none"` 或 `{"type":"none"}` → 旁路；`required`/`{"type":"function"}` → 「强制」链路（先非流式强校验再翻 SSE：`deepseek_client.py:1665-1700`） |
| `reasoning_effort` | 采纳 | `gateway.py:119-125`（保留）；deepseek `translator.py:180`、chatglm `client.py:1123`、kimi `client.py:697`、qwen `client.py:543` | 缺省用各适配器 `config.default_effort`；deepseek 侧 `none/minimal/low/off/false` 关思考、`medium/high/max` 开思考（`translator.py:180-184`） |
| `reasoning: {effort}` | 采纳（别名） | 网关 `gateway.py:121-125` | 显式 `reasoning_effort` 优先，不被覆盖（`119-120`） |
| `max_tokens` | **部分** | cantrust `client.py:240`（缺省 4096）；openai_compat `client.py:131-134` 透传；网关估算兜底 `gateway.py:188` | deepseek/chatglm/kimi/qwen **不读**（grep 无消费点），对四家网页端等价于「忽略」 |
| `temperature` `top_p` `frequency_penalty` `presence_penalty` | **部分** | cantrust `client.py:246-249`；openai_compat `client.py:131-134` | 四家网页端忽略 |
| `stop` | **忽略** | 无任何消费点（全仓 grep `payload.get("stop")` 无命中） | 静默丢。Anthropic 的 `stop_sequences` 虽被翻译成 `out["stop"]`（`anthropic_adapter.py:158-163`），下游同样无人读 |
| `response_format` | 仅 deepseek | `translator.py:106-110`（`json_object`） | 其他家忽略 |
| `extra_body` | 仅 deepseek | `translator.py:172-183`：`search_enabled`、`thinking_enabled` | 非 OpenAI 字段；`thinking_enabled` 优先级最高（`179`） |
| `user` | 忽略（内置五家） | 仅 `transport.py:129-134` 的 `GenericPseudoClient` 用作会话 salt，内置池不实例化它 | — |
| `seed` `n` `logprobs` `top_logprobs` `stream_options` `max_completion_tokens` `parallel_tool_calls` `metadata` `store` | **忽略** | 全仓无消费点 | `stream_options.include_usage` 无效：所有内置适配器**无条件**下发 usage（`chatglm/client.py:2092-2094` 注释明说） |
| `x-account-id`（header） | 采纳 | `gateway.py:533-535`（越权 403）、`551-557`（直接 `pick_by_id`） | 缺省走池选号；命中即绕过池的冷却/健康/日配额（见 §4.6、§7-D6） |
| `Authorization` / `x-api-key` / `api-key`（header） | 采纳 | `gateway.py:62-70` | 见 §4.1 |
| `_wapi_key_id` | 内部注入，客户端不可伪造 | 网关在读取 payload 后**无条件覆盖**：`gateway.py:526`；供适配器做会话指纹（`deepseek_client.py:884`、`kimi/client.py:479`、`qwen/client.py:367`、`chatglm/client.py:712`） | — |

字段**顺序无关**；网关只做 `dict(payload)` 拷贝，不改写除 `reasoning_effort` / `_wapi_key_id` 外的任何键
（`gateway.py:514, 522, 526`）。

### 2.2 `GET /v1/models`

无请求体。query 参数全部忽略。响应：

```
{"object":"list","data":[{"id","object":"model","owned_by":"<prov>-web",
                          "capabilities":{"input":[…],"output":["text"],"reasoning":{"supported":bool}},
                          "limit":{"context":N,"output":M},
                          ["variants"|"tag"|"free"|"rate"]}]}
```

- 条目来自 `ProviderRegistry.model_catalog`（`providers.py:321-367`）：只列出「有可用账号」的平台
  （`account_ready` + `enabled!=0` + `health!="expired"`，`334-339`），平台全禁用时返回空清单（`367`）。
- Key 的 `models` 白名单过滤发生在**网关**（`gateway.py:470-476`），大小写不敏感（`_key_scope` `100-102`）。
- 非标准字段 `capabilities` / `limit` / `variants` / `tag` / `free` / `rate` 会被严格客户端忽略
  （`providers.py:369-385`，注释自称「OpenAI schema 之外的字段客户端会忽略，加字段安全」）。
- **无 `created` 字段**、**无分页**、**无 `owned_by` 之外的归属信息**。`models.json` 的热加载语义与可断言项见 §10。

### 2.3 `POST /v1/messages`（Anthropic → 内部 OpenAI）

`anthropic_to_openai`（`anthropic_adapter.py:61-199`）的逐字段采纳：

| Anthropic 字段 | 是否采纳 | 转换结果 | 证据 |
|---|---|---|---|
| `model` | 采纳 | `out["model"]`（空串 → 网关回落 DEFAULT_MODEL） | `148`，`gateway.py:523` |
| `messages` | **必填** | 逐块展开 | `75-145`；空/缺失 → 400（`gateway.py:967-971`） |
| `system`（字符串或 text 块数组） | 采纳 | 拼成 `{"role":"system"}` 插到 `messages[0]` | `70-73` |
| `messages[].content` 为 `text` 块 | 采纳 | 拼接后成为一条 user/assistant 文本 | `82` |
| `tool_use` 块（assistant 内） | 采纳 | `tool_calls[{id,type:function,function:{name,arguments=JSON(input)}}]`，`content` 无文本时为 `null` | `84-104` |
| `tool_result` 块（user 内） | 采纳 | `{"role":"tool","tool_call_id",content}`；id 命中队列则精确配对，否则按序弹出 | `109-128` |
| `image` / `document` 块 | 降级 | 替换为 `[图片]` / `[文档]` 文本，保住轮次 | `133-141` |
| 其他块类型 | 丢弃 | 只保留 text/tool_use/tool_result/image/document | `80-82, 133-141` |
| 空 `content` 数组的消息 | 保留轮次 | `{"role": role or "user", "content": ""}` | `144-145` |
| `messages[].role == "system"` | **降级为 user** | 走非 assistant 分支，文本转 `role=user`（Anthropic 规范里 system 只应在顶层） | `75-105, 142-143` |
| `max_tokens` | 采纳（翻译层），下游 cantrust/compat 用 | `out["max_tokens"]` | `152-153`；cantrust `client.py:240`、openai_compat `client.py:131-134` |
| `temperature` / `top_p` | 采纳（翻译层），下游仅 cantrust/compat 用 | 原样转出 | `154-157` |
| `stop_sequences` | 采纳（翻译层），下游无人读 | 转 `out["stop"]`，最多 4 条 | `158-163` |
| `stream` | 采纳 | `bool(body.get("stream"))` | `150` |
| `tools` | 采纳 | `input_schema` → `function.parameters`；无 `name` 的工具被丢弃；缺省 `{"type":"object"}` | `165-178` |
| `tool_choice` | 采纳 | `{"type":"any"}`→`"required"`；`{"type":"tool","name":X}`→`{"type":"function","function":{"name":X}}`；`{"type":"auto"/"none"}`→字符串 | `180-198` |
| `thinking` / `top_k` / `metadata` / `container` / `mcp_servers` / `service_tier` | **忽略** | 无消费点 | 全函数未引用 |
| 顶层 `system` 缺失 | **网关补占位** | `payload["system"]="你是 webai2api 网关转发的助手。"` + `messages.insert(0, system)` | `gateway.py:981-992` |

---

## 3. SSE 事件序列

### 3.1 共性（先讲清楚「谁产生字节」）

- **网关不产生 chunk**：`/v1/chat/completions` 的流式响应把适配器产出的 SSE 行**原样** `yield line`
  （`gateway.py:763-864`），实测逐字节相等（探针 `C2=true`）。
- 适配器每行格式：`data: <json>\n\n`；deepseek 用紧凑分隔符 `separators=(',',':')`
  （`deepseek_client.py:376-377`），其余五家与网关自造错误块用默认分隔符 `", "` / `": "`
  （`chatglm/client.py:1817`、`kimi/client.py:1359`、`qwen/client.py:1321`、`cantrust/client.py:357`、
  `openai_compat/client.py:414`、`gateway.py:810`）。**P1 逐字节复现必须保留这个差异。**
- `json.dumps(..., ensure_ascii=False)`：中文按 UTF-8 原字节输出（同上）。
- 响应头：`content-type: text/event-stream; charset=utf-8`（`gateway.py:918`，探针 `C1`）。
- 网关不发送自己的心跳/注释帧；适配器的 `: keepalive` 注释行会原样透传（`gateway.py:864` 无条件 yield）。
- 网关对每个片段做**只读解析**：按 `\n` 拆行、`data:` 前缀识别、多行 `data` 续行拼接
  （`_split_sse_events` `1123-1142`），用于统计 usage/finish，不改写输出。

### 3.2 `/v1/chat/completions` 的序列

**通用骨架**（`<PROV>` 指任一内置适配器）：

```
data: {"id":"chatcmpl-<24hex>","object":"chat.completion.chunk",…,"delta":{"role":"assistant","content":""}}   ← 必发首包
data: {… "delta":{"reasoning_content":"…"}}        ← 思考增量，可选、可多次、可与正文交错
data: {… "delta":{"content":"…"}}                  ← 正文增量，可选、可多次
data: {… "delta":{"tool_calls":[{…}]}}             ← 工具调用，可选（head/args 分片形态见下表）
data: {… "choices":[{"delta":{},"finish_reason":null}],"usage":{…}}   ← usage 帧（四家独立帧 / 两家挂在 finish 上）
data: {… "delta":{},"finish_reason":"stop"|"tool_calls"|"length"}     ← 必发收尾帧（含 usage 时同上）
data: [DONE]                                                                  ← 由适配器发；cantrust 不发
```

**role 首包**（五家内置 + 两个通用壳（openai_compat / transport）一致，逐字节 `{"role":"assistant","content":""}`）：

| provider | 位置 |
|---|---|
| deepseek | `translator.py:448-462`（上游 `ready` 事件到达时发）/ `deepseek_client.py:1696`（forced 翻制无条件先发） |
| chatglm | `client.py:1819` |
| kimi | `client.py:1361` |
| qwen | `client.py:1323` |
| cantrust | `client.py:361` |
| openai_compat | `client.py:416` |
| 通用壳 | `transport.py:204` |

**chunk 形状差异（逐字节级）**：

| provider | 顶层字段 | choices 元素字段 | usage 位置 | `[DONE]` |
|---|---|---|---|---|
| deepseek | `id,object,created,model,system_fingerprint(""),choices` | `index,delta,finish_reason,logprobs(null)` | **独立帧** `{"choices":[],"usage":{…}}`（`deepseek_client.py:2262-2286`） | 有（`2297`） |
| chatglm | `id,object,created,model,choices`（+`usage` 仅在有值时，`1816`） | `index,delta,finish_reason` | **独立帧**（`choices:[{delta:{},finish_reason:null}]` + `usage`，`2093-2094`） | 有（`2101`） |
| kimi | 同上 | 同上 | 独立帧（`1616-1617`） | 有（`1620`） |
| qwen | 同上 | 同上 | 独立帧（`1579-1580`）；工具路径为 usage→finish（`1508-1510`） | 有（`1583`） |
| cantrust | 同上 | 同上 | **挂在 finish 帧上**：`chunk({}, finish="stop", usage=…)`（`426-432`） | **无** |
| openai_compat | 同上 | 同上 | **挂在 finish 帧上**（`491-493`） | 有（`493`） |

`deepseek` 的 `logprobs:null` 与 `system_fingerprint:""` 是独有字段；其余五家没有。

**delta 顺序规则**（由适配器的 `ReasoningStream` 决定，`reasoning_bridge.py:44-111`）：

1. 思考与正文各自独立增量；同一上游事件内先思考后正文（`67-89`）。
2. `legacy_reasoning_in_content` 默认 **false**（`kimi/config.py:36`、`chatglm/config.py:37`，
   读设置键同名 `legacy_reasoning_in_content`，`kimi/config.py:140`）。为 true 时思考被包成
   ` thinking…</think>` 塞进 `content`，不再发 `reasoning_content`（`67-88`）。
3. **空正文兜底**：整轮 `content` 空白而 `reasoning` 非空时，收尾补发一条 `content` 增量，
   内容等于整段思考（`101-111`；kimi `1610-1615`、qwen `1571-1578` 调用）。所以「思考已下发、
   结尾又收到一段重复正文」是**契约行为**，不是 bug。
4. 工具轮禁止兜底：`promote_empty=False` / `allow_promote=False`（`reasoning_bridge.py:24-41, 55-57`）。

**finish_reason 取值与来源**：

| 取值 | 何时 | 证据 |
|---|---|---|
| `stop` | 正常结束；上游无 finish 帧时部分家也兜底 stop | deepseek `2290-2298`（`upstream_finish_reason or "stop"`）、chatglm `2100`、kimi `1620`、qwen `1583` |
| `tool_calls` | 本轮下发过工具调用 | deepseek `2287-2288`、qwen `1541`、compat `491` |
| `length` | 上游提前断流、未收到 finish 帧（静默截断检测） | deepseek `2289-2297`、chatglm `2096-2100`、kimi `1618-1620`、qwen `1581-1583` |

不产生 `content_filter`、`function_call`（`STOP_REASON_MAP` 里仍保留映射，`anthropic_adapter.py:29-35`，
用于兼容外部上游）。

**usage 从哪来**：

| 层 | 来源 | 证据 |
|---|---|---|
| 客户端看到的 chunk | 适配器自造：上游给就透传，不给就本地估算 | deepseek 本轮**一律本地估算**（`deepseek_client.py:2243-2260`，注释明确不用上游累计值）；chatglm/kimi/qwen `_usage(payload, text, reasoning)`；compat/cantrust 用上游 `usage`，缺失再 `_usage` |
| 网关落库 | 优先读流内 usage 帧；没有则用估算 | `gateway.py:842-848`（读 usage）、`874-881`（缺失→`_estimate_prompt`/`_estimate_completion`） |
| 估算公式 | CJK 1.5 字/token，其余 4 字符/token；`max(1, …)` | `gateway.py:158-164` |
| 另一套估算 | `len(json.dumps(messages))//3` / `len(text)//3` | 仅 cantrust / openai_compat（`cantrust/client.py:153`、`openai_compat/client.py:282`、`transport.py:88-92`）；chatglm/kimi/qwen/deepseek 与网关同为 CJK 1.5/4 公式（`chatglm/client.py:389-399`、`kimi/client.py:138-144`、`qwen/client.py:214-219`、`deepseek_client.py:369-374`）——**cantrust/compat 的客户端 usage 与库里可能差 2 倍以上** |

**流式异常收尾（网关层）**：

- 前缀已下发后适配器抛异常：追加
  `data: {"error": {"message": "<友好文案>", "type": "upstream_error"}}\n\n` 再 `data: [DONE]\n\n`
  （`gateway.py:805-813`）。探针 `C5` 的真实响应体（假客户端第 2 块抛 `RuntimeError("1")`）：

  ```
  data: {"id": "chatcmpl-probe", "object": "chat.completion.chunk", "created": 1, "model": "deepseek-v4.1-flash", "choices": [{"index": 0, "delta": {"content": "前半"}, "finish_reason": null}]}

  data: {"error": {"message": "上游服务异常：1", "type": "upstream_error"}}

  data: [DONE]

  ```

  同一轮 `C6`：账号被 `mark_bad(30, exc)`（`[[30, "1"]]`）。**该 error 块没有 `code` 字段**，与 REST 错误体不同。
- 适配器带内错误块（`data: {"error": …}`）在前缀阶段会被 `_error_of_event` 抛成异常去换号
  （`gateway.py:1197-1251`）；前缀成功之后则原样透传给客户端并记 `error:upstream_stream`
  （`gateway.py:834-841`）。
- 网关**不补 `[DONE]`**（探针 `C4=true`）：适配器不发就 EOF 结束（cantrust 常态如此）。
- 首包前失败：不返回 200，走错误矩阵（`gateway.py:737-761`）。
- 客户端断开：`cancelled` + 关上游流 + 后台线程落库（`gateway.py:865-873, 907-911`）。

### 3.3 `/v1/messages` 的序列

**非流式响应体**（`openai_to_anthropic`，`anthropic_adapter.py:212-253`）：

```
{"id":"msg_<24hex>","type":"message","role":"assistant","model":"<请求 model 优先>",
 "content":[{"type":"thinking","thinking":"…","signature":"webai2api_<32hex>"},
            {"type":"text","text":"…"},
            {"type":"tool_use","id":"…","name":"…","input":{…}}],
 "stop_reason":"end_turn|tool_use|max_tokens",
 "stop_sequence":null,
 "usage":{"input_tokens":N,"output_tokens":M}}
```

- 块顺序固定：**thinking → text → tool_use**（`218-236`）；空内容补 `[{"type":"text","text":""}]`（`237-238`）。
- `id` 每次新生成，**不是**上游 id（`242`）；`model` 用请求里的 model（`245`）。
- `usage` 直接取内部 OpenAI `resp.usage`，缺失为 0（`240-252`）。
- `stop_reason` 映射：`stop→end_turn`、`tool_calls/function_call→tool_use`、`length→max_tokens`、
  `content_filter→end_turn`、未知 → `end_turn`（`29-35, 247`）。

**流式事件（逐事件、顺序固定）**：

```
event: message_start
data: {"type":"message_start","message":{"id":"msg_…","type":"message","role":"assistant","model":"…",
      "content":[],"stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":0,"output_tokens":0}}}

event: content_block_start
data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}   # 或 thinking / tool_use

event: content_block_delta
data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"…"}}     # 或 thinking_delta / input_json_delta

event: content_block_stop
data: {"type":"content_block_stop","index":0}

event: message_delta
data: {"type":"message_delta","delta":{"stop_reason":"end_turn","stop_sequence":null},
      "usage":{"input_tokens":N,"output_tokens":M}}

event: message_stop
data: {"type":"message_stop"}
```

实测序列（探针 `E2`）：
`["message_start","content_block_start","content_block_delta","content_block_delta","content_block_stop","message_delta","message_stop"]`。

规则与边界：

1. `message_start` 在**第一次 feed 时**才发（即使该 chunk 只有 usage），整个流只发一次（`332-353`）。
2. 块类型切换时自动闭合旧块、开新块（`355-406`）；`thinking` 块闭合前必发
   `{"type":"signature_delta","signature":"webai2api_<32hex>"}`（`369-380`，收尾 `502-507`）。
3. `tool_use → tool_use` 且 **id 变化**时强制闭合重开；同 id 的后续分片并入当前块（`355-366, 444-474`）。
4. `arguments` 分片映射成 `input_json_delta.partial_json`（`465-474`）。
5. 零内容块（全程没有任何 delta）：`finish()` 补一个空 `text` 块再收尾（`485-500`，探针 `F1`），
   否则严格客户端判畸形流。
6. 收尾顺序：闭合当前块 → `message_delta`（带 stop_reason + 累计 usage）→ `message_stop`（`501-529`）。
7. 流内错误块：`event: error` + `{"type":"error","error":{"type":…,"message":…}}`，随后
   `_errored=True`，**不再发 `message_stop`**（`419-422, 481-483`）。
8. usage 只在 chunk 带 `usage` 时累计（`424-427`）；若适配器只把 usage 挂在 finish 帧，也能捕获，
   但若上游完全不发 usage，`message_delta.usage` 就是 `{"input_tokens":0,"output_tokens":0}`
   （探针 `E3` 实测 0/0）。**Anthropic 端点不做估算**。

---

## 4. 鉴权与选号

### 4.1 Key 提取与清洗

`_extract_api_key`（`gateway.py:62-70`）：

1. `Authorization` 且（大小写不敏感）以 `bearer ` 开头 → 取 `[7:]` 交给 `_clean_key`；
2. 否则依次看 `x-api-key`、`api-key`；
3. 全空 → `""`。

`_clean_key`（`50-59`）：去首尾空白 → **最多 3 轮**剥引号（`"`/`'`）+ 去空白 + 去重复 `Bearer ` 前缀。
实测 `Bearer "Bearer  sk-probe-key "` 能还原成有效 Key（探针 `A2b` 200）。

### 4.2 Key 校验

- `store.find_key(key)` 用**明文等值**查询 `api_keys.key`（`store.py:399-407`；表 `39-49`），无哈希、无前缀规则。
- 未命中 → 401 `authentication_error`（`gateway.py:500`）。
- 命中但 `enabled==0` → 403 `permission_error`（`501-502`）。
- 每次成功选号后 `touch_key` 写 `last_used_at`，失败只记 warning、不影响请求（`611-616`）。
- `/v1/models` 只做「命中即可」，**不检查 enabled**（`460-468`：`if not key or not row`）——
  被禁用的 Key 仍能列模型（偏差，见 §7-D2）。

### 4.3 Key 作用域

`_key_scope(row)`（`gateway.py:97-103`）：

- `accounts`：`{str(a) for a in row["accounts"] if str(a).strip()}` —— 原样字符串，**区分大小写**。
- `models`：小写化集合。空集合 = 不限（`99-102`）。

应用点：

| 位置 | 规则 |
|---|---|
| `/v1/models` | `models` 非空 → 只保留 id 小写命中者（`gateway.py:470-476`） |
| `/v1/chat/completions` | `models` 非空且 `model.strip().lower()` 不在集合 → 403（`528-530`） |
| `/v1/chat/completions` | `x-account-id` 非空且 `accounts` 非空且不在集合 → 403（`533-535`） |
| 选号 | `accounts` 作为 `allowed` 传给 `registry.pick`（`551-557`） |

注意：`accounts` 为空表示「不限」，不是「无账号可用」；此时若池里没号，会落到 503。

### 4.4 会话指纹 `_conv_key`（网关级粘性，公式必须逐字节复现）

`gateway.py:361-421`：

```
first_user      = 第一条 role=="user" 的 _msg_text(content) 截前 2000 字符
first_assistant = 第一条 role=="assistant" 的文本 截前 500 字符
                  若该 assistant 带 tool_calls： "tool_call:" + ",".join(f"{name}:{sha1(规范化参数)[:12]}")
raw = json.dumps([key_id, payload.get("model"), first_user, first_assistant], ensure_ascii=False)
key = sha256(raw.encode("utf-8")).hexdigest()[:32]
```

细则：

- 跳过 `role=="system"` 与 `role=="tool"`（`378-380`）。
- `_msg_text`（`340-358`）：字符串原样；list 段取 `text`（或 `content`）并用 `"\n"` 连接；其他 `str(content)`。
- 工具调用分支：`json.loads` 后 `sort_keys=True` 再序列化取 sha1，保证空白/键序免疫（`389-401`）；
  参数非 JSON 时退化为 `str(raw)`（`398-399`）。
- 两个都拿到即提前 break（`416-417`）；工具分支在已有 first_user 时 break（`407-408`）。
- `ignore_assistant=True` 时，assistant 文本与 tool_calls **都不计入** → 得到「无 assistant 变体键」
  （`385, 413, 547-549`）。

> 与适配器内部的会话指纹**不是同一个**：`tool_bridge.conv_fingerprint` 用
> `system[:200]\x00first_user[:500]\x00asst[:200]\x00model\x00key_id\x00salt` 的 sha1（`tool_bridge.py:120-166`），
> 供上游会话缓存（deepseek `deepseek_client.py:879-887`、kimi/qwen/chatglm 各自 `_conv_key`）。

### 4.5 命中、失效与重选

- 存储：进程内 `OrderedDict`，`(_STICKY_MAX=2000, _STICKY_TTL=6h)`，线程锁（`gateway.py:334-337, 424-446`）。
  **不落库**：进程重启粘性全丢；多进程/多实例不共享。
- 查询：先精确键（`537-539`），miss 再查 `ignore_assistant=True` 变体键（`541-549`）。
- 写入：只在**一次成功之后**写精确键（非流式 `635`，流式 `1076`）；失败不写、不更新。
- `x-account-id` 存在时**完全跳过**粘性读写（`538`）。
- 粘性指向坏号/冷却号/已删号时 `prefer` 不生效：`pick` 只在候选集里找 prefer，找不到就轮询
  （`base.py:330-335`），成功后粘性自然改指向。
- TTL 过期即删除并 miss（`424-436`）；容量满踢最旧（`439-446`）。

### 4.6 选号优先级

`ProviderRegistry.pick(model, exclude, allowed, prefer)`（`providers.py:400-410`）：

1. `pool_for_model(model)` 选池：24 位以上纯字母数字 → 智谱智能体（`387-393`）；否则按前缀推断
   （`models_config.provider_for`，`271-283`，前缀按长度降序）；平台被面板停用 → `ProviderDisabledError`
   → 吞掉返回 `None`（`409-410`）。
2. 池 `pick`（通用池 `base.py:287-337`，deepseek 有自己的池 `deepseek/pool.py:223-283`）：
   1. 排除 `exclude`；
   2. `healthy()`：`cooldown_until < now`（`base.py:95-96`）；
   3. `enabled != 0`（库字段）；
   4. `health != "expired"`；
   5. `account_ready`：`auth_token` 或 `cookie` 非空（`base.py:25-30`）；
   6. `not daily_exhausted()`（日配额，`91-93`）；
   7. 全空时放宽冷却：只留 `cooldown_left() <= 45` 秒的（`307-313`）；
   8. `allowed` 过滤（**在冷却放宽之后**）；
   9. 仍空 → `None`；
   10. 两级健康：`health in ("error","expired")` 只在没有好号时作兜底（`323-330`）；
   11. `prefer` 命中即返回；
   12. 轮询：`self._rr = (self._rr+1) % len(items)`（`336-337`）。
   - **deepseek 额外一层**：先挑 `client.request_queue.pending()==0` 的空闲号，全忙才回退轮询
     （`deepseek/pool.py:279-283`）。其余四家没有这层。
3. `pick_by_id(account_id)`：遍历所有池取 `_clients[account_id]`（`providers.py:439-444`），
   **不看冷却、不看健康**；禁用的账号因不在 `_clients` 里而返回 `None`。

### 4.7 冷却与账号状态

`AccountClient.mark_bad(seconds, exc)`（`base.py:101-114`）：

| 情形 | 冷却 | 证据 |
|---|---|---|
| 限流（`429/rate limit/too many/限流/频繁`） | `min(300, 60 * 2^(hits-1))`；间隔 > 600s 重置计数 | `base.py:18-22, 104-113` |
| 封禁关键词（deepseek 专用） | **7 天**（`7*24*3600`） | `deepseek/pool.py:39, 159-165` |
| 封禁关键词（其余四家） | 默认 `COOLDOWN_SECONDS=300` | `base.py:16, 101` |
| auth（`_apply_failure`） | 600 秒 + 计入 `note_auth_failure` | `gateway.py:315-317` |
| 网络/5xx/unknown | 30 秒 | `gateway.py:327-329` |
| 内容审核 | `mark_ok()`（清冷却并 +1 日请求数） | `gateway.py:325-326`，`base.py:116-126` |

`note_auth_failure`：连续 **2** 次 → `store.update_account(enabled=0, health="expired")` 并 `refresh()`
（`providers.py:422-434`）；成功一次即清零（`436-437`）。

日配额：`daily_request_limit`（账号 config），`mark_ok` 累加并持久化到 `acc_stats`（`base.py:54-93, 116-126`）。

---

## 5. 错误矩阵

### 5.1 REST（非流式）错误：分类 → 冷却 → 换号 → HTTP

分类函数 `_classify_error`（`gateway.py:242-298`）与文案映射 `_friendly_error`（`128-155`）
是**两套独立逻辑**，顺序不同，这是偏差来源（§7-D5）。

| 上游情形（异常文本命中） | classify | 账号处理 | 非流式是否换号 | 流式是否换号 | HTTP | 错误体 message |
|---|---|---|---|---|---|---|
| `refresh_token` / `40102` / token 过期 | `auth` | `note_auth_failure` + `mark_bad(600)` | 换（`653`） | 换（`1099`） | 401 | 账号凭证已失效，请到面板重新登录该账号 |
| `401` / `unauthorized` / `authentication` | `auth` | 同上 | 换 | 换 | 401 | 账号未登录或登录已过期，请到面板重新登录 |
| `429` / `rate limit` / `too many` / 限流 / 频繁 | `rate` | `note_auth_ok` + 限流冷却 | 换 | 换 | 429 | 请求过于频繁，已被上游限流，请稍后重试 |
| 风控 / `risk` / `verify` / 403 | **`unknown`**（classify 无风控分支） | `note_auth_ok` + `mark_bad(30)` | 仅「有下一个号」时换，无号即止（`663`） | 无号也**原地重试**（`1106` 含 `unknown`） | 403 | 账号被上游风控拦截，请稍后再试或更换账号 |
| 封禁 / banned / suspended | `banned` | deepseek 7 天；其余 300s | 换 | 换 | 502，除非文本同时含 401/403/429 等更强关键词（`_friendly_error` 先命中先返回） | 上游服务异常：<原文前 200> |
| timeout / timed out / 超时 | `network` | `mark_bad(30)` | 无号可原地重试（`663`） | 同 | 504 | 上游响应超时，请重试或换用其他模型 |
| connection / network / ssl / 握手 | `network` | `mark_bad(30)` | 原地重试 | 原地重试 | 503 | 无法连接上游服务，请检查网络后重试 |
| 5xx 文本 | `server` | `mark_bad(30)` | 原地重试 | 原地重试 | 502 | 上游服务异常：<原文前 200> |
| content / sensitive / 审核 / 违规 | `content` | `mark_ok()` | **不换号，直接失败**（`653`） | 同 | 400 | 内容被上游审核拦截，请调整提问后重试 |
| 余额 / quota / insufficient / 额度 | `unknown` | `mark_bad(30)` | 有号才换 | 无号也原地重试 | 402 | 账号额度不足 |
| 代码级异常（`NameError/TypeError/KeyError/…`） | `internal` | 不冷却（`304-314`） | **不换号**（`653`） | 同 | 500 | 网关内部错误（<ExcType>）：<前 200> |

> 表中「换」= 调 `registry.pick(model, exclude=tried, …)` 取**下一个尚未试过的账号**；
> 池里没有下一个时立即失败（auth/rate/banned/content/internal/unknown 都走 `break`，
> `gateway.py:659-666`）。只有 `network` / `server` 允许「没有别的号就原地重试」；
> 流式额外允许 `unknown` 原地重试（`gateway.py:1106`）。

实测（探针 `G`，10 条）与上表逐条一致，例如：

```
[G RuntimeError:账号被上游风控拦截 risk verify] kind=unknown http=403 msg=账号被上游风控拦截，请稍后再试或更换账号
[G RuntimeError:quota insufficient 余额不足] kind=unknown http=402 msg=账号额度不足
[G KeyError:'messages'] kind=internal http=500 msg=网关内部错误（KeyError）：'messages'
```

**重试上限**：`MAX_ACCOUNT_TRIES = 5`（`gateway.py:449`）；循环覆盖「换号 + 同号重试」的总次数
（非流式 `630`，流式 `1067`）。实测同号网络错误恰好 5 次后 503（探针 `H4`）。

**`x-account-id` 点名**：失败后立刻 break，不换号（`653, 1099`）；实测 429 直出（探针 `H3`）。

**选号失败（ac is None）分支**（`gateway.py:561-609`）：

| 情形 | HTTP | type/code | message |
|---|---|---|---|
| 平台被停用 | 503 | `unavailable` | 「<平台>」已在供应商处停用，可在面板重新开启 |
| 有账号在冷却（`cooldowns()` 非空） | 429 | `rate_limit_error` | 上游限流，账号冷却中，约 N 分钟后自动恢复；也可先换用其他模型 |
| 有账号但全部过期/停用 | 401 | `authentication_error` | 「<平台>」登录已失效或账号已停用，请在 Magpie 里重新登录该账号 |
| Key 限定账号且无可用 | 503 | `unavailable` | 该 Key 绑定的账号暂无可用，请检查账号状态 |
| 其他 | 503 | `unavailable` | 没有可用的账号，请先在面板添加并启用账号 |

**REST 错误体形状**（`_error`，`gateway.py:106-110`）：

```
{"error": {"message": "...", "type": "<type>", "code": "<同 type>"}}
```

`type` 与 `code` 恒相同。流式错误块没有 `code`（§3.2）。

### 5.2 `/v1/messages` 错误映射

`gateway.py:999-1019`：

| 内部状态 | Anthropic `error.type` |
|---|---|
| 401 | `authentication_error` |
| 429 | `rate_limit_error` |
| 403 | `permission_error` |
| 其余（含 `upstream_error`） | `api_error` |

- HTTP 状态码**原样保留**（`1014-1019`）。
- 错误体：`{"type":"error","error":{"type":"…","message":"…"}}`，无 `code`（`anthropic_adapter.py:256-259`）。
- `normalize_error_type` 白名单：`invalid_request_error, authentication_error, permission_error,
  not_found_error, request_too_large, rate_limit_error, api_error, overloaded_error`；不在表内 → `api_error`
  （`262-281`）。
- 鉴权：`/v1/messages` 先只检查 Key **非空**（`940-944`，未查库）；无效 Key 由 `_chat_core` 返回 401 再转换。

### 5.3 空响应

| 情形 | 行为 | 证据 |
|---|---|---|
| 非流式：上游 200 但正文/思考/调用全空 | **仍返回 200**，原响应体照发；仅落库 `error_code="empty_response"` | `gateway.py:695-712` |
| 流式：首包前拿不到任何「有内容」帧 | 抛 `RuntimeError("上游未返回任何内容")` → 换号 → 最终 502 | `gateway.py:1071-1073` |
| 流式：`finish=stop` 且全文零字节 | 200，落库 `empty_response` | `gateway.py:882-892` |

判定「有内容」：`delta.content` 或 `delta.reasoning_content` 或 `delta.tool_calls` 或 `finish_reason` 非空
（`gateway.py:1172-1194`）；错误块也算「有内容」，但在前缀阶段会先被 `_error_of_event` 抛掉（`1241-1243`）。

### 5.4 用量日志（`usage_log`）

| 路径 | `status` | `error_code` |
|---|---|---|
| 非流式成功 | `ok` | `""` 或 `empty_response` |
| 非流式失败 | `error:<ExcType>` | `_err_code(exc)`：4xx/5xx 数字、`timeout`、`auth`，否则异常类名（`gateway.py:82-94`） |
| 流式首包前失败 | `error:<ExcType>` 或 `error:RuntimeError` | 同上，缺省 `all_accounts_failed`（`744-753`） |
| 流式前缀后错误块 | `error:upstream_stream` | 上游错误消息前 120 字（`885-886`） |
| 流式客户端断开 | `cancelled` | `cancelled`（`893-894`） |
| 流式成功 | `ok` | `""` 或 `empty_response`；`first_token_ms` 有值 |

---

## 6. 工具层四步：注入 → 流式扣留 → 解析 → 回填

### 6.0 开启条件与状态机

- 只在 `pipe.active == True` 时工作：`tools` 非空 **且** `tool_choice` 不为 `"none"`/`{"type":"none"}`
  （`tools/pipeline.py:64-74`）。
- 与首轮判定绑定：`first_turn = tool_bridge.is_first_turn(messages)`（`pipeline.py:55-59`；定义
  `tool_bridge.py:184-193`：messages 里没有 `role=="assistant"` 即首轮）。
- 顺序固定：`prepare()`（注入）→ 流式 `feed()`（扣留）→ `finish()`（解析）→ `render_results()` / 增量文本（回填）。
  状态只有 `_buf`、`_text` 两个字段（`pipeline.py:60-61`），解析用的是**扣留器全文**而不是客户端收到的正文
  （`129, 143`）——这是「模型写了调用但正文里看不到」仍能解析的根本原因。

### 6.1 注入

`prepare()`（`pipeline.py:81-90`）：

| 条件 | system_section | turn_text |
|---|---|---|
| 未激活 | `""` | `increment_text(messages)` |
| 首轮 **或** `profile.inject_scope=="request"` | `render_tools_prompt(tools, profile)` | `increment_text(messages)` |
| 其他（有状态会话的后续轮） | `""` | `render_results()`（只发增量：工具结果 + 尾随 user） |

- `inject_scope` 内置值：cantrust 为 `request`（每轮都带清单），其余 `session`（只首轮）
  （`tools/profile.py:71-97`）。
- 清单渲染：`prompts.render_tools_prompt`（`tools/prompts.py:203-235`）；无可用工具（名字为空）→ 空串；
  `one_call_per_turn` 影响 "EXACTLY ONE" 措辞（`216`）。`tool_line_style` ∈ compact/verbose/json（`12-14`）。
- 适配器实际调用点：chatglm `client.py:283`、kimi `client.py:232/236`、qwen `client.py:184/192`；
  首轮门控 `kimi/client.py:878`、`chatglm/client.py:1060`、`qwen/client.py:733/1060`。

### 6.2 流式扣留

`_openers()`（`pipeline.py:93-102`）按 `profile.accept` 生成可识别起点：

| accept 命中 | opener |
|---|---|
| `dsml` | `tool_bridge.DSML_TOOL_CALLS_OPEN` |
| `tag`（且 `profile.tag` 非空） | `<{tag}>` |
| `marker`（且 `profile.marker` 非空） | `profile.marker` |

- 一个 opener 都没有（纯 `json` 形态）→ 不建缓冲器，`feed` 直接放行并把文本攒进 `_text`
  （`pipeline.py:104-111, 118-123`）。
- `stream_mode=="snapshot"` → `ToolStreamBuffer.feed(piece)`；否则 `DeltaToolBuffer.feed_delta(piece)`
  （`109-111, 124-128`）。内置五家都是 `delta`（`profile.py:71-97` 未覆盖该字段，默认 `delta`，`51`）。
- 扣留语义：从可能组成 opener 的第一个字符起压住不发，直到确认不是调用或调用结束；`_text` 始终是
  **含标记的全文**（`129`），供解析用。

### 6.3 解析

`finish(text=None, native_calls=None, require_marker=False)`（`pipeline.py:136-150`）：

- 未激活 → `FinishResult([], raw)`。
- `profile.mode=="native"` 且给了 `native_calls` → 只做白名单/归一/参数转字符串，**不做文本解析**
  （`146-147, 202-226`）。
- 否则 `tool_bridge.parse_tool_calls(text, tools, tag/marker/dsml, limit=max(1,max_calls),
  require_marker=…)`（`162-172`）。
- 解析后 `_result()` 做必填参数校验：缺参 → `incomplete` + `retry_hint`
  （`152-160`；`tool_bridge.missing_required/incomplete_hint`）。
- 正文清洗 `_clean()`（`174-191`）顺序固定：剥标记 → 标签残片正则 → marker 残片 → 平台控制标记
  → 半截尾巴（`strip_truncated_marker_tail`）。
- 内置 profile：deepseek `native/dsml`；chatglm `pseudo/dsml`（accept dsml+marker+json）；
  kimi `pseudo/dsml`；qwen `pseudo/tag`；cantrust `pseudo/marker`（`profile.py:71-97`）。
- 五家的 `max_calls` 均为默认 1（`profile.py:55`），即一次最多下发 1 个调用。

### 6.4 回填

`render_results(messages=None)`（`pipeline.py:229-246`）：

| `profile.result` | 形状 | 预算 |
|---|---|---|
| `plain` | 每条 `role=="tool"` 的文本用 `budget_text` 截断，`"\n\n"` 连接 | `profile.result_budget` |
| `tag`（默认） | `increment_text(..., result_tag="tool_result")` → `<tool_result>` 块 | 同上 |
| `dsml` | `increment_text(..., dsml=True)` → DSML `tool_result` | 同上 |

- 空结果占位：`（工具执行完成，无输出）`（`pipeline.py:19`；`tool_bridge.py:655-657`）。
- 预算截断：`budget<=0` 不限；`limit<256` 只截断加 `…[已截断]…`；否则保留头 60% / 尾 25% + 说明
  （`tool_bridge.py:275-298`）。
- 内置预算：deepseek/cantrust 16000，chatglm/kimi/qwen 12000（`profile.py:71-97`）。
- 增量语义（`increment_text`，`tool_bridge.py:618-690`）：没有 assistant → 最后一条 user；
  否则把最后一条 assistant 之后的 tool 结果渲染成块、尾随 user 文本附后；没有新内容 → 退回最后一条 user。

### 6.5 边界条件清单

| 边界 | 行为 | 证据 |
|---|---|---|
| `tools=[]` | 整层旁路，纯文本直通 | `pipeline.py:65-67` |
| `tool_choice="none"` / `{"type":"none"}` | 旁路（不注入不解析） | `68-74` |
| `tool_choice="required"` | 非流式强校验；失败带 `required_nudge` 重试一次，再失败报错（五家各自实现） | `deepseek_client.py:1665-1700`、`chatglm/client.py:1703,1822`、`kimi/client.py:1266,1366`、`qwen/client.py:1226,1326`、`cantrust/client.py:367-379` |
| 必填参数缺失 | 带 `retry_hint` 再跑一轮（仅 `nudge=="strict"`，默认 strict） | `profile.py:60,152-160`；`transport.py:163-168` |
| 解析出白名单外的工具名 | 丢弃（`resolve_tool_name` 返回空） | `pipeline.py:211-213` |
| 纯 JSON 调用形态 | 无 opener → 无法扣留；靠 `finish` 的文本解析 | `pipeline.py:118-123` |
| 标记被拆包 | 扣留器按字符缓冲，跨 chunk 拼接 | `pipeline.py:104-128` |
| 上游把调用写在思考里 | 只有 qwen 在「正文全空」时扫 reasoning（且 `require_marker=True`） | `qwen/client.py:1523-1539` |
| 空正文但有 reasoning | 默认把思考提升为正文（`promote_empty`） | `reasoning_bridge.py:101-111` |
| 工具轮空正文 | 禁止提升，避免 agent 误判结束 | `reasoning_bridge.py:55-57` |

---

## 7. 偏差清单（代码有、协议/文档没体现）

按「P1 复刻会不会因此走偏」排序；每条给 `文件:行`。

| # | 行为 | 证据 | 为什么算偏差 |
|---|---|---|---|
| D1 | 流式错误块只有 `message`/`type`，**没有 `code`** | `gateway.py:810` | REST 错误体有 `code`；同一服务两种错误形状 |
| D2 | 禁用 Key 仍能 `GET /v1/models`（只判命中） | `gateway.py:460-468`；探针 A4/A4b：chat 403、models 200 `"list"` | 与 chat 端点 403 语义不一致；OpenAI 规范要求 401 |
| D3 | 网关**从不补 `[DONE]`**；cantrust 正常结束也不发 | `gateway.py:864`；`cantrust/client.py:426-432` | OpenAI 约定流以 `data: [DONE]` 结束；cantrust 客户端会见到无 DONE 的 EOF |
| D4 | `stream_options.include_usage` 被忽略，usage 恒发 | 全仓无 `stream_options`；`chatglm/client.py:2092-2094` | OpenAI 规范里 usage 帧需显式请求 |
| D5 | 风控类异常 `_friendly_error`→403，但 `_classify_error`→`unknown`（30s 冷却、流式可原地重试 5 次） | `gateway.py:143-144` vs `254-298, 1106` | 文案与账号处置出自两套不一致的规则 |
| D6 | `x-account-id` 绕过冷却/健康/日配额/平台停用 | `gateway.py:551-557, 561-572`；`providers.py:439-444` | 公开协议无此 header；它改变了选号与限流语义 |
| D7 | `reasoning.effort` 是网关自造的别名 | `gateway.py:121-125` | 非 OpenAI 字段；但被接受并改写 payload |
| D8 | deepseek 支持 `extra_body.search_enabled/thinking_enabled`，其余家不认 | `translator.py:172-183` | 非标准字段，且**仅一家**有效 |
| D9 | `stop`、`max_tokens`、`temperature`、`top_p` 对四家网页端静默无效 | §2.1；`grep` 无消费点 | OpenAI 客户端会以为参数生效；实际只影响 cantrust/compat |
| D10 | cantrust/compat 的客户端可见 usage 用 `len(json)//3`，网关落库用 CJK 1.5/4 | `cantrust/client.py:153`、`openai_compat/client.py:282`、`gateway.py:158-164`；其余四家同公式（§3.2） | 同一请求两处数字可差 2 倍以上（仅这两家） |
| D11 | Anthropic 流式 usage 不估算，缺省 0/0 | `anthropic_adapter.py:424-427,515-526`；探针 E3 | 客户端会看到 0 消耗；OpenAI 端点则恒有数 |
| D12 | Anthropic 非流式 `id` 每次新生成，非上游 id | `anthropic_adapter.py:242` | 无法与上游日志对账 |
| D13 | `/v1/messages` 无 system 时网关注入占位 system | `gateway.py:985-992` | 改变模型行为；协议未提 |
| D14 | Anthropic `messages[].role=="system"` 被降级成 user | `anthropic_adapter.py:75-105,142-143` | 与 Anthropic 语义相反（虽属非法输入） |
| D15 | Anthropic 非流式 `content` 顺序 thinking→text→tool_use；零内容补空 text 块 | `anthropic_adapter.py:218-238` | 官方无「空 text 块」形态 |
| D16 | Anthropic 流式 thinking 块带合成 `signature: webai2api_<32hex>` | `anthropic_adapter.py:202-209,369-380` | 官方签名不可伪造；这里是有意占位 |
| D17 | `/v1/models` 条目带 `capabilities/limit/quality/fallback/variants/tag/free/rate` | `providers.py:369-385` | 非 OpenAI schema |
| D18 | `/v1/models` 只列「有可用账号」的平台，可能为空 | `providers.py:341-367` | 与「静态模型目录」预期不同 |
| D19 | 粘性只存进程内存（6h/2000 条），重启即失效 | `gateway.py:334-337` | 协议层不可见；P1 若用多进程会行为不同 |
| D20 | `_conv_key` 忽略 system、只看首条 user/首条 assistant（含工具参数 sha1 摘要） | `gateway.py:361-421` | 与适配器 `conv_fingerprint`（含 system）是两套指纹 |
| D21 | deepseek 选号多一层「空闲号优先」 | `deepseek/pool.py:279-283` | 其余四家没有；跨 provider 行为不一致 |
| D22 | 封禁冷却：deepseek 7 天，其余 300 秒 | `deepseek/pool.py:39,159-165` vs `base.py:16,101` | 同一错误不同平台不同冷却 |
| D23 | `tool_choice_support`、`reasoning_guard` 字段只被校验、无人读取 | `tools/profile.py:61-62,155-159,202-206` | 文档化配置项实际是死字段 |
| D24 | `accept` 含 `json` 但 `json` 不是 opener，纯 JSON 形态无法扣留 | `pipeline.py:93-111`；`profile.py:26` | 「接受 json」只在解析阶段成立 |
| D25 | 流式「前缀成功」后即使上游零输出也返回 200，只记 `empty_response` | `gateway.py:882-892` | 客户端收到空 200 流；没有错误帧 |
| D26 | 非流式 `content` 为空的成功响应仍可能带 `"（无内容）"` 占位 | `transport.py:175`、`cantrust/client.py:321,425` | 上游 OpenAI 兼容站会收到非空正文 |
| D27 | `_take_until_content` 预算打满（200 非内容帧 / 600 心跳）**返回前缀继续**，不判失败 | `gateway.py:1217-1251` | 心跳-only 挂死流会以「成功」开始 |
| D28 | 请求体上限只按 `Content-Length` 判断，chunked 无上限 | `gateway.py:506-512` | 32MB 限额可被 chunked 绕过 |
| D29 | `x-api-key`/`api-key` 与 `Authorization` 同等有效（三处） | `gateway.py:62-70` | OpenAI 只用 Authorization |
| D30 | `/v1/chat/completions` 允许 `messages` 里 system 为空、无 system 时四家网页端会「不认工具」——只有 Anthropic 入口补占位 | `gateway.py:981-992` 仅 Anthropic 分支 | 两个入口对「缺 system」处理不一致 |

---

## 8. P1 必须逐字节复现的 20 条断言

每条都可由测试直接验证；「实测」列给出本次真实运行/探针编号，未跑的标「未运行」。

| # | 断言 | 验证方式 | 本次实测 |
|---|---|---|---|
| A1 | `/v1` 下只注册 3 条路由：`GET /v1/models`、`POST /v1/chat/completions`、`POST /v1/messages` | `tools/count_routes.py` 打印 `v1` 集合 | ✅ `match=True`，full=64/headless=20 |
| A2 | 无 Key / 错 Key 调 `/v1/chat/completions` 或 `GET /v1/models` → `401`，体为 `{"error":{"message":"缺少或无效的 API Key","type":"authentication_error","code":"authentication_error"}}` | 直接 POST/GET | ✅ A1/A2 |
| A3 | 有效 Key 且 `models` 白名单 = `["GLM-5.3"]` 时，`/v1/models.data` 只剩 GLM；请求其他模型 → 403 `permission_error` | 改 Key 后各发一次 | ✅ A7/A8 |
| A4 | Key `enabled=0` → 403 `permission_error`；**但 `GET /v1/models` 仍 200**（D2） | 先禁用再分别请求 | ✅ A4（403）/ A4b（200 `"list"`） |
| A5 | 非法 JSON → 400 `invalid_request_error`；缺 `messages` → 400 同型；`Content-Length` > 32MiB → 413 `request_too_large` | 三种请求各一次 | ✅ A5/A6；413 未运行 |
| A6 | 模型越权 → 403「该 API Key 无权使用模型 <model>」；`x-account-id` 不在 Key 白名单 → 403「该 API Key 无权使用指定账号」 | 改 Key 作用域 | ✅ A7/A9 |
| A7 | 选号失败：无账号 → 503 `unavailable`；全冷却 → 429 `rate_limit_error` 且 message 含「冷却」；平台停用 → 503 含「已…停用」 | 桩 registry | ✅ B1/B2（停用未运行） |
| A8 | 流式首包（去掉 `data: ` 与空行）恒为 `{"role":"assistant","content":""}`，且每个 chunk 都含 `id/object/created/model/choices` | 抓首行 json | ✅ C3 |
| A9 | 流式响应体等于适配器产出行的**逐字节拼接**（网关不重排、不 trim、不改分隔符） | 假客户端产固定串，比对 `resp.text` | ✅ C2 |
| A10 | 网关不主动追加 `[DONE]`：适配器不发则响应体无 `[DONE]` | 假适配器省略 DONE | ✅ C4 |
| A11 | 前缀已发后适配器抛异常 → 追加 `data: {"error":{"message":"…","type":"upstream_error"}}`（无 `code`）+ `data: [DONE]`，并 `mark_bad` | 假适配器第 2 块抛错 | ✅ C5/C6 |
| A12 | 非流式上游无 usage → 落库 `prompt_tokens=max(1,cjk/1.5+other/4)`、`completion_tokens` 同公式；客户端响应体不被改 | 假响应 `usage:{}` + 查 `usage_log` | ✅ D1（1/4） |
| A13 | 流式 usage 帧数值原样落库（7/5/12），`status=ok`；客户端收到的 usage 帧不被改写 | 假流带 usage | ✅ D2 |
| A14 | 一个 chunk 里两条 `data:` 事件仍全部解析（usage 11/9 不丢） | 假流把两事件塞一份 | ✅ D3 |
| A15 | 换号：A 429 → B 成功 → 200 且 A 被冷却；`x-account-id` 点名失败 → 不换号直接错误 | 桩 pick 序列 | ✅ H1/H2/H3 |
| A16 | 重试总次数上限 5（同号网络错误连续 5 次后 503） | 桩池永远返回同号 | ✅ H4 |
| A17 | `_conv_key`：同轮不同 tool 结果 → 同 key；带 `tool_calls` 的轮 → 不同 key；system 变化 → 同 key；`ignore_assistant` 变体 → 与精确键不同 | 单测/直接调用 | 未运行（仓内 `tests/test_gateway_conv_key.py` 覆盖前两条，未在本任务执行） |
| A18 | 粘性：首轮写「无 assistant」键；第二轮精确键 miss 后变体命中；成功后按精确键重设；TTL 6h、容量 2000 | 单测 `_sticky_get/_sticky_set` + 时间桩 | 未运行（代码 `gateway.py:536-549,424-446`） |
| A19 | Anthropic 非流式：`type="message"`，`content` 顺序 thinking→text（→tool_use），`stop_reason` 按映射表，`usage` 取自 `resp.usage`，`stop_sequence=null` | POST `/v1/messages` 非流式 | ✅ E1/E5 |
| A20 | Anthropic 流式事件序固定；零内容补空 `text` 块；流内 error 后**没有** `message_stop` | POST 流式 + 直接喂 translator | ✅ E2/F1/F2；error 后无 stop 未运行（代码 `anthropic_adapter.py:481-483`） |

**P1 实施提示**（不改变断言，只是落地顺序）：先做 A1–A7（鉴权/作用域/错误体，全部是纯 HTTP 语义），
再做 A8–A14（SSE 透传与 usage），最后 A15–A20（重试、指纹、Anthropic 翻译）。
A17/A18 建议直接照抄公式实现后与仓内现有测试对跑；A11 的「error 块无 code」和 A10 的「不补 DONE」
是最容易被“顺手修正”的两条，必须当契约钉死。

---

## 9. 未验证 / 无法在本任务验证的部分

- **上游网站 → 适配器**的真实字节（DeepSeek PoW、GLM DSML、Kimi Connect、Qwen WebView 中继、
  CanTrust 的 SSE/JSON）只按源码与适配器注释确认，**未录真实包**；本任务约束只做离线静态分析。
- `/v1/models` 在「平台停用 + Key 白名单」组合下的输出未运行（代码路径 `gateway.py:469-476` +
  `providers.py:341-367`）。
- 413（`Content-Length` 超限）、平台停用 503、账号全过期 401 三条分支未运行，仅代码确认。
- A17/A18（指纹与粘性）未在本任务执行测试；仓内已有 `tests/test_gateway_conv_key.py`、
  `tests/test_gateway_sticky_*.py` 可作为对跑基线，但本次未运行 pytest。
- `AdaptedStreamTranslator` 的 thinking 块在**多个思考段交错正文**时的 index 递增未单独构造用例；
  代码按 `_switch` 规则处理（`anthropic_adapter.py:355-406`）。

---

## 10. `models.json` 热加载语义（补录）

- 路径 `user_data_dir()/models.json`（`models_config.py:88-89`）；文件缺失/损坏时用内置 `DEFAULT_CONFIG` 兜底（`:28-63`、`:169-181`）。
- **每次 `load()` 都重读整个文件**（`:147-181`）：先 `read_text(encoding="utf-8")`，再算签名 `(len(raw_text), hash(raw_text))`；签名与上次相同才复用缓存，否则 `json.loads` 后 `_normalize` 与默认值合并。**不依赖 mtime**（注释明说 Windows 下精度不足，`:148-149`）。
- 任何读取/解析异常只记 warning 并回退默认配置，不向上抛（`:151-181`）。
- `save()` 写同目录临时文件再 `replace`，并在锁内同步更新缓存与签名（`:184-199`）。
- 消费点：`all_models()`（`:267-268`）→ `_all_provider_models()` ∪ `PROVIDER_MODELS`（`providers.py:205-216`）→ `model_catalog()` 再按活跃账号过滤（`providers.py:334-351`）；`internal_id()`（`:286-289`）；`model_meta()`（`:292-304`）；`provider_for()`（`:271-283`）；`default_model()`（`:335-340`）。
- Rust 端口必须保持「按内容签名检查、改文件下一次请求即生效」；改用 mtime 或常驻缓存会改变自定义模型的热更新行为。
- 可断言（P1 验收）：同进程内改 `data/models.json` 后，下一次 `/v1/models` 立即反映新清单；把文件改成非法 JSON 后仍返回默认清单且不 5xx；两种情况都不需要重启进程（`models_config.py:147-181`）。