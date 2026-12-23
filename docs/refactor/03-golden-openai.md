# 03 · /v1/chat/completions 离线 golden 录包

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

> 角色：把当前 Python 网关当作**行为 oracle**，对 `/v1/chat/completions`
> 录制可逐字节回放的 NDJSON 样本，供 P1 的 Rust/TS 实现做对照。
> 录制全程离线：只走进程内 `FastAPI TestClient`，上游是脚本化的假账号客户端，
> 不向 DeepSeek / 智谱 / Kimi / 通义 / CanTrustAI 的线上账号发任何请求。

## 1. 产物清单

| 路径 | 作用 |
| --- | --- |
| `tools/golden_openai/harness.py` | 公共装置：真 app + 脚本化选号/上游、SSE 帧工具、录制/回放单行逻辑 |
| `tools/golden_openai/scenarios.py` | 12 类 / 13 条 case 的请求与上游脚本 |
| `tools/golden_openai/record.py` | 录包器：生成 NDJSON |
| `tools/golden_openai/replay.py` | 回放器：逐行重建场景并比对字节基准 |
| `tools/golden_openai/selfcheck.py` | 自检：连录两次比对、与已提交样本比对、schema 检查、全量回放 |
| `fixtures/golden/openai/chat_completions.ndjson` | 样本本体（13 行，31,553 字节） |

Python：`./.venv-p0/Scripts/python.exe`（3.12.10，已实跑）。

## 2. 文件格式

NDJSON，一行一个 HTTP exchange（一次 `POST /v1/chat/completions`）。
UTF-8、LF、紧凑 JSON、文件末尾有换行；不含时间戳、随机 API Key、随机账号 id，
连录两次字节一致（见第 7 节）。

```json
{
  "case": "stream_basic",
  "request": {
    "method": "POST",
    "path": "/v1/chat/completions",
    "headers": {
      "content-type": "application/json",
      "user-agent": "golden-openai/1.0",
      "authorization": "Bearer {{API_KEY}}"
    },
    "json": { "model": "deepseek-chat", "stream": true, "messages": [ ... ] }
  },
  "upstream_frames": [
    {
      "account": "acct-main",
      "call": 0,
      "attempt": 0,
      "kind": "sse",
      "yield": true,
      "frames": ["data: {...}\n\n", "data: [DONE]\n\n"],
      "payload": { "model": "deepseek-chat", "stream": true, "messages": [ ... ] }
    }
  ],
  "our_sse_chunks": ["data: {...}\n\n", "data: [DONE]\n\n"],
  "our_json": null,
  "expect": { "...": "见下" },
  "session": "stream_basic",
  "turn": 1,
  "accounts": ["acct-main"],
  "picks": [ { "model": "deepseek-chat", "exclude": [], "allowed": null,
               "prefer": "", "return": "acct-main" } ],
  "sticky_seed": null
}
```

### 2.1 顶层字段

| 字段 | 语义 |
| --- | --- |
| `case` | case 名。`multi_turn_sticky` 有两行（`turn=1/2`），其余一行一个 case。 |
| `request` | 回放时要发的请求。`headers.authorization` 里的 Key 是 `{{API_KEY}}` 占位；回放器用本次新建的 Key 替换。 |
| `upstream_frames` | 脚本化上游。每个元素是一段**上游会话**（不是网关一次调用）；`yield=false` 表示适配器内部吞掉、网关看不到。 |
| `our_sse_chunks` | 流式响应的**传输分块**（`TestClient.iter_bytes()` 的逐块 UTF-8 解码）。非流式为 `[]`。 |
| `our_json` | 非流式/JSON 错误的响应对象；流式为 `null`。 |
| `expect` | 字节与调用序列断言，见 2.4。 |
| `session` | 回放分组键。同 `session` 的多行共享一个 app / Store / 粘性状态，按文件顺序执行。 |
| `turn` | 同 session 内的轮次（从 1 起）。 |
| `accounts` | 本次 session 注册的账号名（provider 固定 `deepseek`，`auth_token=tok-<name>`）。 |
| `picks` | 网关每次 `registry.pick` 的真实入参与返回值；回放时逐项比对。 |
| `sticky_seed` | 该行执行前预置的粘性键（`tool_result_round` 用；其余为 `null`）。 |

### 2.2 `upstream_frames[]` 元素

| 字段 | 语义 |
| --- | --- |
| `account` | 账号名；同一 session 内唯一。 |
| `call` | 该账号第几次被网关调用（0 基）。 |
| `attempt` | 同一次 `call` 内的上游尝试序号（适配器内部重试时 >0）。 |
| `kind` | `sse` / `json` / `error`。 |
| `yield` | 该会话的帧是否交给网关。`false` 只用于「空响应重试」里被适配器丢弃的第一次会话。 |
| `frames` | `sse`：逐帧原始字符串；`json`：单元素，紧凑 JSON 文本；`error`：空数组。 |
| `error` | `kind=error` 时的 `{type, message}`，回放时实例化成同名异常。 |
| `payload` | 网关实际传给账号客户端的 payload（已去掉 `_` 前缀内部字段，如 `_wapi_key_id`）。回放时逐项比对。 |

### 2.3 `request` 与 Key

* 录制时用 `/admin/api/keys` 新建一个 Key，请求头写 `Bearer <key>`；
  落盘前替换成 `Bearer {{API_KEY}}`（`harness.py:368` 的 `send` 在回放时反向替换）。
* 请求体原样记录；回放时用同一个 dict 重新 `json=` 发送。
* 只记录 `content-type` / `user-agent` / `authorization` 三个头，避免 `host`、
  `content-length` 等由传输层决定的噪声。

### 2.4 `expect`

| 字段 | 断言 |
| --- | --- |
| `status` | HTTP 状态码。 |
| `content_type_prefix` | `text/event-stream` 或 `application/json`。 |
| `body_bytes` / `body_sha256` | 响应原始字节数与 SHA-256（字节基准的主断言）。 |
| `sse_events` | 响应正文按 `\n\n` 切出的事件块序列（语义级 SSE 断言）。 |
| `upstream_calls` | `[{account, call}]`，网关调用上游账号的精确顺序。 |
| `pick_calls` | `registry.pick` 调用次数。 |

回放器实际比较的内容（`harness.py:502` `replay_line`）：

1. status、content-type 前缀；
2. body 字节数 + SHA-256；
3. `our_sse_chunks` 逐块相等（传输分块也是基线的一部分）；
4. `expect.sse_events` 逐事件相等；
5. `our_json` 深度相等；
6. `picks` 的参数与返回值逐项相等（`model/exclude/allowed/prefer/return`）；
7. `upstream_calls` 精确顺序；
8. 每个上游调用的 `payload` 深度相等。

任何一项漂移都会打印 `FAIL <case>#<turn>` 与非零退出码。

## 3. Case 清单与断言

清单与上游脚本来自 `tools/golden_openai/scenarios.py` 的 `CASES`（13 个条目；
`multi_turn_sticky` 用 `turn=1/2` 两行表示一轮 1→2 的粘性过渡）。

共 **13 行 / 12 个不同 case 名**（`multi_turn_sticky` 两轮两行）。
所有 case 都断言上节 1–8 项；下表只写**该 case 特有的**覆盖点。

| # | case | 请求要点 | 上游脚本要点 | 特有断言/目的 |
| --- | --- | --- | --- | --- |
| 1 | `stream_basic` | `stream=true`，单轮 user | role → 3 段正文 → finish(stop)+usage → `[DONE]` | SSE 透传；usage 原样；`[DONE]` 保留；6 个传输块 |
| 2 | `nonstream_basic` | 非流式，单轮 user | 一个 `chat.completion` JSON | JSON 原样返回；`our_json` 字节级一致 |
| 3 | `tool_call_first_round` | `stream=true`，带 `tools=[write]` | tool_calls 参数分 3 帧拼出 `{"filePath":"a.md","content":"ok"}`，finish=tool_calls | 工具首轮：`tools` 原样到达上游；tool_calls 帧不丢不改；`finish_reason` 为 `tool_calls` |
| 4 | `tool_result_round` | 回传 `assistant.tool_calls` + `role=tool` 结果 | 正文一段 → finish(stop) | 工具回填轮：`tool` 消息到达上游；预置「无 assistant」变体键后，`picks[0].prefer == "acc-acct-main"`（精确键含 tool_calls 必 miss，变体键命中） |
| 5 | `reasoning_stream` | `stream=true`，`reasoning={"effort":"high"}` | reasoning_content 两帧 → 正文 → finish+reasoning_tokens | `normalize_reasoning` 后上游 payload 含 `reasoning_effort="high"`；`reasoning_content` 帧原样透传 |
| 6 | `empty_response_retry` | `stream=true` | 同一 `call=0` 两次 attempt：attempt0 零内容 `yield=false`，attempt1 有正文 `yield=true` | 只有重试后的 4 帧到达客户端；零内容会话不泄漏；见 6.1 的口径说明 |
| 7 | `upstream_429_failover` | 非流式 | 死号抛 `429 Too Many Requests`；活号返回 JSON | 分类为 `rate` → 排除死号 → `picks[1].exclude=["acc-acct-dead"]` → 200 由活号接住 |
| 8 | `upstream_401` | 非流式，单死号 | 死号抛 `401 Unauthorized` | 分类为 `auth`；无备号时快速失败：401 JSON `upstream_error`；`picks[1].return=null` |
| 9 | `upstream_timeout` | 非流式 | 慢号抛 `TimeoutError("... timed out ...")`；活号返回 JSON | 分类为 `network` → 换活号；`picks[1].exclude=["acc-acct-slow"]` |
| 10 | `finish_reason_length` | 非流式，`max_tokens=8` | `finish_reason="length"`，正文截断 | 截断原因原样返回；usage 不篡改 |
| 11 | `multi_turn_sticky` (turn1) | `stream=true`，首条 user | 正文两段 → finish(stop) | 成功后按首轮键写入粘性 |
| 12 | `multi_turn_sticky` (turn2) | 同 session，回传 assistant + 继续 | 正文一段 | 第 2 轮精确键 miss → 变体键命中：`picks[0].prefer == "acc-acct-a"`；两行共享同一个 `_STICKY` |
| 13 | `no_api_key` | 无 `authorization` | 无 | 401 `authentication_error`；`pick` / 上游调用均为 0 |

`multi_turn_sticky` 的两行必须按顺序在同一个 session 里回放；单独回放第 2 行
会因为粘性状态缺失而 `prefer` 漂移，这是刻意的（回放器按 `session` 分组）。

## 4. 怎么回放

在仓库根执行：

```bat
.venv-p0\Scripts\python.exe tools\golden_openai\replay.py
REM 或指定样本
.venv-p0\Scripts\python.exe tools\golden_openai\replay.py fixtures\golden\openai\chat_completions.ndjson
```

回放器做的事（`harness.py:306` `Session`）：

1. 每个 `session` 建一个临时目录 + 真 `Store` + 真 `ProviderRegistry` + `build_app`
   （`webai2api/app.py:89`；网关路由在 `app.py:199` 注册）；
2. 按 `accounts` 调 `store.add_account("deepseek", ...)` 并 `registry.refresh()`；
3. 用 `X-Admin-Token` 登录、`/admin/api/keys` 建 Key；
4. 把 `registry.pick` / `pick_by_id` 换成 `PickScript`：
   回放模式逐项校验 `picks` 的入参并按录制的 `return` 返回账号；
5. 每个账号的 `client` 换成 `FakeClient`，按 `upstream_frames` 的
   `account/call/attempt/yield` 重放 `json` / `sse` / `error`；
6. `TestClient.stream("POST", "/v1/chat/completions", ...)` 发请求，
   收集原始字节后按 `expect` 比较。
7. session 结束关 Store、删临时目录。

`sticky_seed` 在发请求前执行：用本轮的 Key id + 录制下来的 payload 重算
`_conv_key(..., ignore_assistant=True)`，再 `_sticky_set`。Key id 每次运行都不同，
但 seed 与网关查询使用同一个 Key id，所以行为可复现；样本里不落 Key id。

回放不需要网络、不启动 uvicorn、不写 `data/`（只用临时目录）。

## 5. 覆盖了什么

* **入口与鉴权**：真 `POST /v1/chat/completions` 路由（`gateway.py:920`）；
  无 Key 的 401（`gateway.py:487`）。
* **请求归一化**：`reasoning.effort` → `reasoning_effort`（`gateway.py:113`）。
* **选号与粘性**：`_conv_key` 指纹（`gateway.py:361`）、精确键/变体键回退
  （`gateway.py:536-549`）、成功后 `_sticky_set`（`gateway.py:439`）、
  1→2 轮与工具轮的变体键命中。
* **失败分类与换号**：`_classify_error`（`gateway.py:242`）、
  `_apply_failure`（`gateway.py:301`）、非流式换号（`gateway.py:626-672`）、
  流式「先拿首块再换号」（`gateway.py:719-761`、`gateway.py:1057-1120`）、
  429/auth/timeout 三条分支。
* **错误映射**：`_friendly_error`（`gateway.py:128`）→ 401 JSON 的
  状态码、`message`、`type/code=upstream_error`。
* **响应透传**：非流式 JSON 原样（`gateway.py:717`）；SSE 逐帧透传、
  多事件帧拆分口径（`gateway.py:1123-1142`、`gateway.py:1217-1251`）、
  `[DONE]` 保留、`finish_reason=tool_calls/length/stop` 不改写。
* **工具轮请求形状**：`tools`、`assistant.tool_calls`、`role=tool` 消息到达上游
  （`payload` 断言）。
* **思考字段**：`reasoning_content` 帧透传；`usage.completion_tokens_details.reasoning_tokens`
  原样返回。
* **重试的可观察结果**：空响应重试后只输出第二次会话的字节（见 6.1）。
* **字节基准**：每行 body 的 SHA-256 + SSE 传输分块序列。

## 6. 明确没覆盖什么

### 6.1 「空响应重试」的口径

本录包的上游边界是**账号客户端**（与 `tests/test_gateway_*.py` 的 `_AC.client` 同层），
不是各适配器的 HTTP 传输。`empty_response_retry` 把适配器的「弃会话重试 1/1」
折叠进一次 `stream_chat_completion` 调用：`attempt=0` 的帧 `yield=false`（适配器吞掉），
`attempt=1` 的帧 `yield=true`。因此它锁定的是：

* 网关只看到重试后的流，并按原字节透传；
* 适配器不能把零内容会话的帧泄漏给客户端。

它**不**验证适配器内部「何时判定为空、是否弃会话、重试几次」的逻辑
（真实实现见 `webai2api/adapters/deepseek/services/deepseek_client.py:2159` 起、
`webai2api/adapters/qwen/client.py:1187` 起、`webai2api/adapters/kimi/client.py:1234` 起）。
P1 的适配器需要用自己的重试实现去满足同样的可观察结果。

### 6.2 其余未覆盖

* **各 provider 的真实线上协议**：cookie / PoW / WAF / 浏览器指纹 / 上游
  JSON 形状 / 真实 SSE 编码，一律没有；上游帧是手写的规范 SSE。
* **适配器翻译层**：DeepSeek/GLM/Kimi/Qwen 的 translator、tool_bridge、
  reasoning_bridge、工具标记解析（`<<<TOOL_CALL>>>` 等）、DSML 降级。
* **HTTP 层错误**：上游 4xx/5xx 的 HTTP 响应、`Retry-After`、连接重置、
  DNS/TLS 失败；错误统一建模成账号客户端的异常/带内错误块。
* **超时的原地重试**：`MAX_ACCOUNT_TRIES=5`（`gateway.py:449`）在没有备号时
  会原地重试并 `asyncio.sleep(1/2/4/8)`；本录包的超时 case 有备号，不经过该路径。
* **流式断开/取消**：`CancelledError` / `GeneratorExit`、`cancelled` 记账
  （`gateway.py:865-873`）。
* **多账号真实池行为**：轮询、冷却时间、`note_auth_failure` 连续两次自动停用、
  平台停用、`x-account-id` / `pick_by_id`、Key 的账号/模型白名单。
* **请求体边界**：>32MB 的 413、非法 JSON 400、缺 `messages` 400、被禁用 Key 403。
* **`/v1/messages`（Anthropic 面）与 `/v1/models`**：由 04 号工作流覆盖。
* **DB 记账内容**：`usage_log` 的 token 估算、`empty_response` / `cancelled`
  error_code、latency/ttft；这些不影响响应字节。
* **并发与性能**：多请求并发、线程池、事件循环阻塞、TTFT。
* **真实网络栈**：TestClient 进程内 ASGI，无 uvicorn、无 HTTP/1.1 chunked、
  无 gzip、无 keep-alive。
* **鉴权头变体**：`x-api-key` / `api-key` / 重复 Bearer / 带引号的 Key。
* **非流式的 reasoning_content**、**流式的 finish_reason=length**。
  当前样本只各覆盖了一种形态。

## 7. 自检记录（本次真实运行）

命令（仓库根，Git Bash）：

```bat
"./.venv-p0/Scripts/python.exe" tools/golden_openai/record.py
"./.venv-p0/Scripts/python.exe" tools/golden_openai/replay.py
"./.venv-p0/Scripts/python.exe" tools/golden_openai/selfcheck.py
```

录包器输出（尾部）：

```text
录制完成：.\fixtures\golden\openai\chat_completions.ndjson
  行数=13  case 数=12  字节数=31553
  case 列表=['empty_response_retry', 'finish_reason_length', 'multi_turn_sticky', 'no_api_key', 'nonstream_basic', 'reasoning_stream', 'stream_basic', 'tool_call_first_round', 'tool_result_round', 'upstream_401', 'upstream_429_failover', 'upstream_timeout']
```

回放器输出（尾部）：

```text
PASS stream_basic#1
PASS nonstream_basic#1
PASS tool_call_first_round#1
PASS tool_result_round#1
PASS reasoning_stream#1
PASS empty_response_retry#1
PASS upstream_429_failover#1
PASS upstream_401#1
PASS upstream_timeout#1
PASS finish_reason_length#1
PASS multi_turn_sticky#1
PASS multi_turn_sticky#2
PASS no_api_key#1

回放结果：13/13 通过，0 失败
回放全绿
```

selfcheck 输出（尾部 7 行）：

```text
records=13 (run2=13)  cases=12
fixture_bytes=31553  fixture_sha256=b4cc708d48a098e1c16b7e5c6352d1746ac69a2eafb0324140cf425575e16ec0
repeat_byte_identical=True
fixture_matches_fresh_record=True
schema_problems=none
replay=13/13 failures=none
SELFCHECK GREEN
```

附：样本为 LF、13 行、无 CRLF、末尾有换行；最长行 4,212 字节。

## 8. 与现有测试的关系

* `tests/conftest.py:9-14`：仓库根入 `sys.path`、测试固定 `WEBAI2API_EDITION=pro`
  ——录包器沿用同样的做法（`harness.py:24-26`）。
* `tests/test_gateway_auth_failover.py:119-145`：真 `Store` + `ProviderRegistry` +
  `build_app`，`registry.pick` 换成脚本，账号 `client` 换成 `_AC` 假客户端
  ——`harness.py:306-348` 的 `Session` 是同一模式，但把 pick 的入参也记录成基准。
* `tests/test_gateway_sticky_failover_e2e.py:102-130`：换号后粘住幸存者、
  第 2 轮不再碰死号 —— `multi_turn_sticky` 用两行样本固化。
* `tests/test_gateway_sticky_next_round.py:39-100`：变体键跨 1→2 轮、
  工具轮变体键 —— `multi_turn_sticky` / `tool_result_round` 的 `picks.prefer`
  断言直接对应。
* `tests/test_openai_compat.py:24-37`：在适配器内部 fake `urllib.request.urlopen`
  ——本录包不进入适配器内部，而是在**账号客户端边界**替换（`FakeClient`），
  这样同一套 golden 能覆盖任意 provider 的网关行为。

## 9. 新增 case 的写法

1. 在 `scenarios.py` 的 `CASES` 里加一个 dict：
   `case / accounts / picks / request / upstream / expect_status`；
2. `upstream` 里每个 entry 写 `account/kind/frames|error`，需要适配器内部重试时
   用同一 `call` 的两个 `attempt` 并给第一次 `yield: False`；
3. 跑 `record.py` 生成新样本，人审一遍 `our_sse_chunks` / `our_json`；
4. 跑 `replay.py` 与 `selfcheck.py`，必须 GREEN；
5. 把新 case 补进第 3 节表格。新增 case 会改变 `fixture_sha256`，属预期。

## 10. 给 04（Anthropic 面）的合并点

NDJSON 外壳可以直接同构复用；需要抽公共库的是下列部件：

* `harness.py` 的 `Session` / `FakeClient` / `FakeAccount` / `PickScript` /
  `UpstreamCallLog`：与 provider、HTTP 路径无关，`/v1/messages` 同样可用
  （该路由内部复用 `_chat_core`，账号客户端边界一致）。
* `Session.send`（`harness.py:368`）与 `record_line`（`harness.py:407`）
  目前把 `POST /v1/chat/completions` 写死了；建议改成读
  `request["method"]` + `request["path"]`，两个工作流就能共用一个 driver。
* `split_sse_events`（`harness.py:119`）按 `\n\n` 切事件，Anthropic SSE
  同样适用；`expect.sse_events` / `our_sse_chunks` 的语义不变。
* `scenarios.py` 里的 OpenAI 帧构造器（`role_frame` / `content_frame` /
  `tool_call_frame` / `finish_frame`）是 OpenAI 形状，Anthropic 面需要
  自己的 `message_start` / `content_block_delta` / `message_stop` 构造器。
* `sticky_seed` 依赖 `gateway._conv_key`；只要 Anthropic 入口继续复用
  `_chat_core`，同一套 seed 语义成立。
* `record.py` / `replay.py` / `selfcheck.py` 的 CLI 与 `rename` 逻辑可以
  参数化路径与 fixture 路径后共用。