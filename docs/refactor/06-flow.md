# 06 · 全流程：把网页版 AI 反代成 OpenAI / Anthropic 兼容 API

> **读者假设**：你要接手这个项目，但没读过它。读完这一篇，你应该能回答：一个 `POST /v1/chat/completions` 从进门到出门经过了哪几层、哪一步会换号、工具调用为什么是「文本模拟」、会话为什么有两套指纹、流式为什么不能重试、接一家新站要动哪几个文件。
>
> **证据约定**：正文每条结论后面跟 `文件:行`；自检结论后面跟「命令 + 真实输出」。图只画代码里真实发生的路径，不画「理想架构」。图文件在 `docs/refactor/flows/01-08-*.mmd`，正文内嵌同一份源码。
>
> **本文与全部图只描述四家**：DeepSeek、智谱清言、Kimi、通义千问。**CanTrustAI 已在下一版移除**，因此不进入任何分层、路由、工具 profile 与接入方法论。

---

## 0. 八张图一句话

| 图 | 回答的问题 | 类型 |
|---|---|---|
| 01 | 请求经过哪五层，每层的职责边界在哪 | flowchart |
| 02 | 一次流式请求从取 Key 到写库的时序 | sequenceDiagram |
| 03 | 网页版比官方 API 多了哪些必须自己造的步骤 | flowchart + 对照表 |
| 04 | 没有 function calling 时，工具调用怎么用文本模拟出来 | flowchart（含回边） |
| 05 | 账号怎么选、失败怎么冷却、重试上限是多少 | flowchart |
| 06 | 两套会话指纹各算什么、什么时候失效 | flowchart |
| 07 | SSE 为什么不重组、错误怎么映射成 HTTP 码 | flowchart |
| 08 | 接入一家新平台的最小改动与上线检查 | flowchart + 步骤表 |

---

## 1. 五层结构（图 01）

```mermaid
flowchart TD
  C["客户端<br/>Claude Code / ZCode / opencode / curl"]

  subgraph L1["L1 协议面 · 职责：验 Key、限体积、定形状 · 判据：零站点知识，只认 OpenAI 与 Anthropic 两套 JSON"]
    E1["POST /v1/chat/completions<br/>gateway.py:920"]
    E2["POST /v1/messages<br/>gateway.py:925"]
    E3["GET /v1/models<br/>gateway.py:457"]
    AUTH["取 Key + 作用域归一<br/>gateway.py:62 / gateway.py:97"]
    ANTH["Anthropic 入口转 OpenAI 形状<br/>anthropic_adapter.py:61"]
  end

  subgraph L2["L2 路由选号 · 职责：模型名→平台→账号 · 判据：只需站点名与模型前缀，不碰请求协议"]
    INF["模型名→provider，前缀降序匹配<br/>models_config.py:264"]
    REG["ProviderRegistry.pick<br/>providers.py:389"]
    POOL["GenericClientPool.pick<br/>adapters/base.py:287"]
  end

  subgraph L3["L3 工具层 · 职责：注入 / 扣留 / 解析 / 回填 · 判据：只碰 profile 与文本渲染；三家走 pipeline，DS 自研"]
    PIPE["ToolPipeline / inject_text / parse_calls<br/>tools/pipeline.py:42"]
    PROF["ToolProfile：format / accept / result_budget<br/>tools/profile.py:44"]
    TC["DeepSeek 自研工具文本层<br/>deepseek/services/tool_calling.py:610"]
  end

  subgraph L4["L4 适配器 · 职责：站点协议 / 鉴权 / 断流续写 / 风控 · 判据：必须写站点 URL、请求字段、流帧语义"]
    DS["DeepSeek<br/>deepseek_client.py"]
    GLM["智谱<br/>chatglm/client.py:608"]
    KM["Kimi<br/>kimi/client.py:432"]
    QW["千问<br/>qwen/client.py:334"]
    TR["Transport 通用契约<br/>transport.py:71"]
  end

  subgraph L5["L5 上游网页 · 职责：真实生成 · 判据：完全站点专属，连帧格式都不统一"]
    UP["网页会话<br/>SSE 或 Connect 帧"]
  end

  RET["回流：SSE 逐行透传 / 非流式 JSON 回译<br/>gateway.py:864 / anthropic_adapter.py:212"]

  C -->|"Bearer sk-…"| E1
  C -->|"x-api-key"| E2
  C -->|"只读模型清单"| E3
  E2 -->|"同一份 payload 内存交接"| ANTH
  ANTH --> AUTH
  E1 --> AUTH
  AUTH -->|"key_row + 账号/模型白名单"| INF
  INF -->|"provider"| REG
  REG -->|"按平台取池"| POOL
  POOL -->|"AccountClient"| PIPE
  TC -->|"提示词 + 解析在本文件内"| DS
  PIPE -->|"命中智谱时"| GLM
  PIPE -->|"命中 Kimi 时"| KM
  PIPE -->|"命中千问时"| QW
  PIPE -->|"接入新站时"| TR
  DS --> UP
  GLM --> UP
  KM --> UP
  QW --> UP
  UP -->|"正文 / 思考 / 原生调用"| RET
  RET -->|"OpenAI chunk 或 Anthropic event"| C

  GLM -.->|"调用 inject_text / parse_calls"| PIPE
  KM -.->|"调用 inject_text / parse_calls"| PIPE
  QW -.->|"调用 inject_text / parse_calls"| PIPE
  DS -.->|"自研实现，不经 pipeline"| TC
  PROF -.->|"按 provider 取一份"| PIPE
```

### 1.1 为什么切成这五层

切层的唯一标准是**「改一家站点要动多少文件」**。项目的真实边界是：

- **L1 协议面不知道任何站点。** `gateway.py` 的模块 docstring 只写「校验 Key → 按 model 选账号 → 调客户端 → 写用量」四步（`webai2api/gateway.py:1-11`），全文出现的站点词只有注释里的排查记录（`:194`、`:370`、`:543`、`:979`、`:1229`），没有一条 URL、没有一个站点 header。Anthropic 支持是在入口做形状翻译，翻译完把 payload 直接以内存交给同一条链路，连 `request._body` 都不改写（`gateway.py:479-486` 的注释解释了为什么不能递归调用）。
- **L2 只知道「站点名 + 模型前缀 + 账号表」。** `providers.py` 里硬编码的是四组池构造与模型清单（`:224-233`、`:38-44`），模型名到平台靠前缀表（`models_config.py:264-276`，按前缀长度降序，防止短前缀抢走长前缀的模型）。这一层没有任何请求体字段知识。
- **L3 只碰 `ToolProfile` 与文本渲染。** `tools/pipeline.py:1-8` 明确写了自己的边界：pipeline 只负责「把内容渲染成上游见过的形状」，会话生命周期归客户端。`ToolProfile` 共 **17** 个字段（`tools/profile.py:44-66`），内置四份覆盖在 `tools/profile.py:71-93`。但实现不是「四家共用一份」：智谱 / Kimi / 千问在各自客户端里调用 `tools/pipeline.py` 的 `inject_text` / `parse_calls` / `clean_text` / `result_budget`（`chatglm/client.py:24`、`kimi/client.py:27`、`qwen/client.py:26`，均传各自 provider 名取 profile）；DeepSeek 不读 `ToolProfile`，走自研的 `deepseek/services/tool_calling.py`（`build_tool_prompt` `:610`、`_build_tool_prompt_impl` `:472`），该文件本身不 import `tools.pipeline` / `tool_bridge`（适配器层的 `deepseek_client.py:64` 仍用 `tool_bridge` 的通用助手）。`ToolPipeline` 类只被 `openai_compat/client.py:150` 与 `recorded/client.py:299` 实例化。
- **L4 才是站点专属。** 这里才有 URL、签名、帧格式、断流续写、风控等待。Kimi 用 Connect 帧（1 字节 flags + 4 字节长度，`kimi/client.py:340-357`），智谱用 SSE（`chatglm/client.py:1011-1032`），千问甚至要给每个账号起一个隐藏 WebView2 中继（`qwen/client.py:717-725`），DeepSeek 要解 PoW。
- **L5 连帧格式都不统一**，所以任何「统一上游解析器」的想法在这里都会破功。

还有一处容易误读：图 01 的层序是**职责栈**，不是**调用栈**。真实调用顺序是 协议面 → 选号 → 适配器 `stream_chat_completion` →（适配器内部）工具文本层 → 上游：`gateway.py:1070` 直接调客户端，`kimi/client.py:676-678` 在 `_body()` 里才调 `increment_text`。工具层单列，是因为它承载了与站点无关的全部格式知识，不是因为网关会直接调它。图里用虚线标出「谁调用工具层」：智谱 / Kimi / 千问调 `pipeline`，DeepSeek 调自研 `tool_calling`；四条实线扇出则标了「命中某平台时」——一次请求只走其中一条。

### 1.2 「越往下越站点专属」的可操作判据

不是靠感觉，而是问三个问题，任一为「是」就必须下沉一层：

1. 这段代码是否出现站点域名 / 路径 / 专有 header？出现即 L4。
2. 这段代码是否依赖某家独有的流语义（Connect 帧、parts 增量+finish 快照、WAF 挑战）？是即 L4。
3. 换一家站点时，这段代码是否需要改分支？需要即说明它没被抽象干净，应该在 L2/L3 用数据（前缀、profile）表达。

按这个判据，`transport.py` 的 `Transport` 协议只抽出了 `login / ensure_session / send` 三个方法（`:71-85`），因为这三件事是「传输与会话语义」，无法用数据描述；工具四步则完全可以用 profile 描述，所以留在 L3。

| 层 | 职责 | 判据 | 关键位置 | 接入新站要动 |
|---|---|---|---|---|
| L1 协议面 | 鉴权、体积上限、请求形状、Anthropic 互译 | 零站点知识 | `gateway.py:452-1052`、`anthropic_adapter.py:61-529` | 不动 |
| L2 路由选号 | 模型→平台→账号、平台停用、模型清单 | 只有名字与前缀 | `providers.py:172-472`、`models_config.py:221-283` | 加前缀 + 模型 + 池 |
| L3 工具层 | 注入、扣留、解析、白名单、回填、自愈 | 只读 profile 字段 | `tools/pipeline.py:42-285`、`adapters/tool_bridge.py:618-1641` | 加 1 条 profile |
| L4 适配器 | 登录态、TLS/UA、反风控、会话、流帧、续写 | 站点 URL 与协议字段 | `adapters/*/client.py`、`transport.py:71` | 写 Transport 或 client |
| L5 上游网页 | 真实生成 | 完全站点专属 | 外部 | 无 |

---

## 2. 一次请求的生命周期（图 02）

```mermaid
sequenceDiagram
  autonumber
  participant C as 客户端
  participant G as 网关
  participant S as 存储
  participant R as 选号池
  participant A as 适配器
  participant U as 上游网页

  C->>G: POST /v1/chat/completions · Bearer sk-…
  G->>S: find_key · gateway.py:488
  S-->>G: key_row · 含 enabled / accounts / models
  alt Key 缺失或无效
    G-->>C: 401 authentication_error · gateway.py:500
  else Key 被禁用
    G-->>C: 403 permission_error · gateway.py:502
  end
  G->>G: content-length 先于读 body · 上限 32MB · gateway.py:504-512
  G->>G: request.json + normalize_reasoning + model 缺省 · gateway.py:513-524
  G->>G: _conv_key · sha256 截 32 · 跳过 system 与 tool · gateway.py:361-421
  G->>G: 粘性精查 + 无 assistant 变体兜底 · gateway.py:537-549
  G->>R: pick · model / allowed / prefer · gateway.py:551-557
  R->>R: 健康→冷却→配额→偏好过滤 · base.py:287-337
  R-->>G: AccountClient 或 None
  Note over G: None 时按平台停用 / 冷却中 / 凭证失效分别回 503 / 429 / 401 · gateway.py:561-609
  G->>S: touch_key · gateway.py:612
  G->>A: stream_chat_completion · gateway.py:1070
  A->>U: 建会话或续会话 + 本轮增量 · kimi/client.py:652-725
  U-->>A: 首帧常是空 role 块
  A-->>G: 首个 chunk
  G->>G: _take_until_content 探测真内容 · 200 帧 + 600 心跳预算 · gateway.py:1217-1251
  alt 探测抛错或始终无内容
    G->>R: _apply_failure + pick exclude=tried · gateway.py:1095-1115
    Note over G,A: MAX_ACCOUNT_TRIES=5 是总尝试次数，不是每号 5 次 · gateway.py:449
    G->>A: 换号重新发起
  end
  G-->>C: StreamingResponse · gateway.py:918
  loop 逐行透传
    A-->>G: 已包装好的 SSE 行
    G-->>C: yield line 原样，不重组 chunk · gateway.py:864
    G->>G: 同时解析 usage / finish / error 供记账 · gateway.py:822-863
  end
  opt 客户端断开
    G->>A: cancelled.set + 由迭代线程关闭上游流 · gateway.py:865-873
  end
  G->>G: 缺 usage 时按字符估算 + ttft · gateway.py:736 / gateway.py:876-881
  G->>S: log_usage status / latency / first_token_ms · gateway.py:897-916
  G-->>C: 流结束 · 网关不合成 [DONE]，收尾由适配器发
  Note over G: 非流式走同一选号与重试循环，见 gateway.py:626-717
```

### 2.1 九个阶段与各自的「为什么」

1. **取 Key 与作用域**。`_extract_api_key` 容忍三种客户端习惯：`Authorization: Bearer`、`x-api-key`、`api-key`，还会剥引号与重复 Bearer（`gateway.py:50-70`）。查库走线程池（`:487-488`），因为 Store 是同步 SQLite（`store.py:399-407`）。Key 行里的 `accounts` / `models` 是两张白名单（`gateway.py:97-103`），后面的选号与模型校验都用它。
2. **体积检查先于读 body**。`request.json()` 会把整个 body 读进内存，所以先看 `content-length`，超 32MB 直接 413（`gateway.py:504-512`，上限常量在 `:36`）。同理，`/v1/messages` 也在读 body 前单独做了一次（`:946-958`）——这条路径走 `internal` 分支，原本会绕过 `_chat_core` 的检查。
3. **模型解析与推理档位收敛**。`model` 缺省 `deepseek-v4.1-flash`（`gateway.py:523`，`providers.py:17`）；AI SDK 风格的 `reasoning:{effort}` 被收敛成 `reasoning_effort`，显式字段优先不被覆盖（`:113-125`）。
4. **会话指纹**。在选号前算，因为选号需要一个 `prefer` 参数（`:536-549`）。指纹规则单独在 §6。
5. **选号**。`pick(model, allowed, prefer)` 返回 `AccountClient`；返回 `None` 不是「没有账号」一种情况，网关要区分平台停用（503）、全部冷却（429，带恢复时间）、凭证全失效（401，提示重新登录）、Key 绑定账号不可用（503）（`gateway.py:561-609`）。这段分支是「错误可行动」的关键：用户看到的不是统一 500。
6. **首包探测**。客户端生成器第一块往往只有一个空的 `role` chunk，不能拿它判成功；必须读到 `content` / `reasoning_content` / `tool_calls` / `finish_reason` / 带内 error 才算真内容（`_event_has_payload`，`gateway.py:1172-1194`）。探测预算有两个计数器：200 个无内容块，600 个心跳帧，任一打满就认为前缀可用（`gateway.py:1217-1251`，心跳预算常量 `:40`）。这样做的原因是：心跳不计入 200，否则 DeepSeek 429 重试的几十帧心跳会吃掉正常预算；但心跳又必须有独立上限，否则「只有心跳的挂死流」会在一次线程池调用里无限循环。
7. **流式透传**。`gen()` 用后台线程把同步生成器泵进 `asyncio.Queue`（`gateway.py:763-799`），主协程逐条取、逐条 `yield line`，不改写内容（`:864`）。同步客户端跑在线程里是硬约束，模块 docstring 就写了「否则会阻塞事件循环，导致并发请求全部卡住」（`gateway.py:9-10`）。
8. **结束与取消**。客户端断开有两条路径：任务取消抛 `CancelledError`，生成器 `aclose()` 抛 `GeneratorExit`，两条都捕获并 `cancelled.set()`（`:865-873`）。取消状态下不能再 `await`，所以记账丢给后台线程（`:907-911`）。
9. **记账**。上游没给 usage 时按字符估算（中文 1.5 字/token，`:158-164`）；`completion` 优先用实际输出文本估，没有输出才退回 `max_tokens` 一半（`:179-190`）。所有记账调用都包了 try：对话已成功、token 已消耗，记账失败不能把 200 变 500（`:713-716`）。

### 2.2 失败分支的位置决定用户体验

| 阶段 | 失败后果 | 能否换号 | 代码 |
|---|---|---|---|
| 鉴权 | 401/403，请求未进入上游 | 否 | `gateway.py:487-502` |
| 体积/JSON/messages | 413/400 | 否 | `:504-520` |
| 选号 | 503/429/401，未发上游请求 | 否 | `:561-609` |
| 首包探测 | 可以换号，因为还没给客户端 200 | 是 | `:719-735`、`:1057-1120` |
| 已下发首包后的流内错误 | 已 200，不能换号；冷却 + 记账 | 否 | `:832-841` |
| 记账 | 不影响响应 | — | `:713-716` |

---

## 3. 网页版与官方 API 的本质差异（图 03）

```mermaid
flowchart TD
  Q{"上游有 OpenAI 兼容的官方 API？"}

  Q -->|"有 · 自定义站点"| API["一次 HTTP 透传<br/>openai_compat 池 · providers.py:296-298"]
  API --> STD["官方契约自带：Bearer 鉴权、标准 function calling、usage"]
  STD --> OUT["对外仍是 OpenAI chunk / Anthropic event"]

  Q -->|"没有 · 网页版四家"| LOGIN["① 登录态<br/>WebView2 抓 cookie/token · login_webview.py:1-13"]
  LOGIN --> FP["② UA 与 TLS 同家族<br/>curl_cffi impersonate · browser_transport.py:41-52"]
  FP --> THR["③ 反风控等待<br/>最小间隔 + 长尾抖动 · chatglm/client.py:943-979"]
  THR --> POW{"站点要 PoW？"}
  POW -->|"DeepSeek 要"| SOLVE["取 challenge + wasm 求解<br/>session 与 completion 各一次 · deepseek_client.py:2641-2700"]
  POW -->|"其余三家不要"| SESS
  SOLVE --> SESS["④ 建或续网页会话<br/>chatId / conversation_id / session_id"]
  SESS --> INJ["⑤ 工具清单当文本注入<br/>tools/prompts.py:203-235"]
  INJ --> HOLD["⑥ 流内扣留 + 事后解析<br/>tool_bridge.py:1297 / tool_bridge.py:1077"]
  HOLD --> BACK["⑦ 工具结果当文本回填<br/>tool_bridge.py:618-676"]
  BACK --> ROT["⑧ 会话轮换与清理<br/>conv_cache.py:150-205"]
  ROT --> OUT

  NOTE["① 至 ⑧ 全部是网页版才有的额外步骤<br/>官方 API 一条都不需要"] -.-> LOGIN
  OUT --> DONE(["客户端侧协议无差别"])
```

### 3.1 对照表

| 维度 | 官方 API | 网页版（四家） | 代码位置 |
|---|---|---|---|
| 鉴权 | 长期 API Key | 登录 cookie / 15 分钟 accessToken / refreshToken / WAF token | `login_webview.py:1-13`；Kimi 续期 `kimi/client.py:585-649`（access 15 分钟、refresh 90 天） |
| 会话 | 无状态，每次带全量 messages | **增量**：上游自己存历史，只发「最后一条 assistant 之后」的新内容 | `tool_bridge.py:618-676`；Kimi `chatId`/`parentId`（`kimi/client.py:707-717`）；智谱 `conversation_id`（`chatglm/client.py:934-941`） |
| 工具调用 | 原生 `tools` + `tool_calls` | **没有**，只能注入文本协议 + 解析文本 + 回填文本 | `tool_bridge.py:1-28`；`tools/prompts.py:203-235` |
| 调用格式 | 一家一个标准 | 一家一个训练习惯：DSML / 行内 marker / Hermes 标签 | `tools/profile.py:71-101` |
| 传输指纹 | 无要求 | UA 与 TLS 必须同家族，否则「头像浏览器、TLS 像脚本」 | `browser_transport.py:1-10`、`:41-52` |
| 反机器人 | 无 | 有的要 PoW、有的要 WAF token、有的要隐藏 WebView 中继 | `deepseek_client.py:2641-2700`、`:2972-3004`；`qwen/client.py:717-725` |
| 限流 | 标准 429 + header | 风控式限流：随机长尾停顿、隔 10 分钟才重置计数 | `chatglm/client.py:943-979`；`base.py:16-22` |
| 用量 | 精确 usage | 多数不给，只能估算 | `gateway.py:158-190` |
| 错误 | JSON error 对象 | 有时 HTTP 200 里塞 error 块 | `gateway.py:834-841` |
| 流格式 | SSE `data:` 为主 | SSE / Connect 二进制帧 / 多事件挤一个 chunk | `kimi/client.py:340-357`；`gateway.py:1123-1142` |

### 3.2 为什么这些「额外步骤」必须存在

根因只有一句：**网页版没有对外契约，只有一个给浏览器用的前端**。于是官方 API 由协议保证的东西，这里全部要自己造：

- **会话状态**：官方 API 无状态，服务端按请求里的全量 messages 计费与推理；网页版反过来，历史存在它自己的会话里。所以客户端每轮传全量 messages，网关要算出「上游还没见过的增量」再发（`increment_text`，`tool_bridge.py:618-676`）；算错就会重复上下文、长会话越来越慢。
- **工具**：官方 API 由服务端把 `tools` schema 编进模型输入并产出结构化 `tool_calls`；网页版只认自然语言。于是变成「system 注入协议 → 模型按格式输出文本 → 网关扣留并解析成 JSON → 客户端执行 → 结果再当文本回填」。这条链就是图 04。
- **身份**：官方 API 认 Key；网页版认浏览器会话。DeepSeek 还额外要求两次 PoW（建会话一次、completion 一次，`deepseek_client.py:2641-2700`），并用 curl_cffi 复刻 Chrome/Firefox 的 ClientHello（`browser_transport.py:1-10`）。登录窗口用 WebView2 而不是系统浏览器，是为了拿到 HttpOnly 的 WAF/session cookie（`login_webview.py:35-45`）。
- **节奏**：官方 API 的 429 是明确信号；网页版的风控会在你「打得太整齐」时直接封。所以有最小间隔、对数正态抖动、2% 概率 20~60 秒长停顿（`chatglm/client.py:963-979`）。
- **极端形态**：千问不给每个账号直连，而是起一个隐藏的 WebView2 中继，聊天请求走本地 HTTP 转到中继（`qwen/client.py:717-725`）。这不是架构偏好，是绕阿里风控的妥协；也说明 L5 的差异无法用统一传输层抹平。

---

## 4. 工具调用的文本层模拟（图 04）

```mermaid
flowchart TD
  ST(["请求进入适配器<br/>messages + tools + tool_choice"]) --> ACT{"tools 非空且 tool_choice 不是 none？"}
  ACT -->|"否"| OFF["整层旁路，正文照原样<br/>pipeline.py:65-74"]
  ACT -->|"是"| FT{"首轮 或 inject_scope=request？"}
  FT -->|"是"| INJ["注入完整工具清单<br/>prompts.py:203-235"]
  FT -->|"否"| RES["只回填本轮增量<br/>tool_bridge.py:618-676"]
  INJ --> FEED["流式喂入<br/>pipeline.py:113-130"]
  RES --> FEED
  FEED --> OPEN{"出现可识别 opener？"}
  OPEN -->|"否"| PASS["正文放行，只回扣「最长 opener 长度」的尾巴<br/>tool_bridge.py:1348-1357"]
  OPEN -->|"是"| HOLD["opener 起全部扣住<br/>tool_bridge.py:1337-1347"]
  PASS --> DONE{"流结束"}
  HOLD --> DONE
  DONE --> NAT{"平台给了原生 tool_calls？"}
  NAT -->|"是 · 智谱 part / DeepSeek 内核"| WHITE["白名单过滤 + 名字归一<br/>tool_bridge.py:1038-1074 / 237-258"]
  NAT -->|"否"| PARSE["DSML → tag → marker → 裸 JSON 兜底<br/>tool_bridge.py:1077-1120"]
  PARSE --> GOT{"解析出调用？"}
  GOT -->|"否"| FORCE{"tool_choice=required？"}
  FORCE -->|"是"| NUDGE["required_nudge 强推一次<br/>tool_bridge.py:1275-1294"]
  NUDGE -->|"新一轮上游请求"| FEED
  FORCE -->|"否"| PLAIN["按纯文本结束，剥残留标记<br/>pipeline.py:174-191"]
  GOT -->|"是"| WHITE
  WHITE --> LOST{"有清单外的名字？"}
  LOST -->|"是"| STRAY["stray_nudge 指出错名后重发<br/>tool_bridge.py:1178-1205"]
  STRAY -->|"新一轮上游请求"| FEED
  LOST -->|"否"| MISS{"必填参数齐全？"}
  MISS -->|"否"| HEAL["retry_hint 自愈一次<br/>tool_bridge.py:1590-1641 / pipeline.py:152-160"]
  HEAL -->|"新一轮上游请求"| FEED
  MISS -->|"是"| OUT["下发标准 tool_calls<br/>finish_reason=tool_calls"]
  OUT --> EXEC["客户端执行工具"]
  EXEC --> TOOL["role=tool 结果按预算截断<br/>tool_bridge.py:275-298"]
  TOOL --> RES
  OFF --> PLAIN2(["正文直接下发"])
  PLAIN --> PLAIN2
```

### 4.1 注入：为什么只在首轮注入一次

有状态站点（四家里的 DeepSeek / 智谱 / Kimi / 千问）首轮把工具清单放进会话，后续轮模型仍能看到，重复注入只是白烧 token、还可能和会话里已有的协议冲突。所以 `ToolPipeline.prepare()` 只在 `first_turn` 或 `profile.inject_scope == "request"` 时渲染清单（`tools/pipeline.py:81-90`）；`session` 与 `request` 的区别在 `profile.py:73-76` 写得很直白：无状态上游每次请求都得带全量。

清单文本本身有三条渲染路径，按平台训练格式选（`prompts.py:84-142`）：`compact`（一行一个函数签名）、`verbose`（函数一行 + 缩进参数行，Kimi/智谱）、`json`（每行一个原始 schema，千问照 Qwen-Agent 的 `<tools>` 段）。描述会被截断到 250 字（工具）/100 字（参数），原因是 agent 客户端会在 description 里塞整篇 markdown 文档，实测一条「你好」的提示词能到 36k token（`prompts.py:64-69`）。另外所有平台共用一段本机事实块，锚定真实桌面路径、禁止「隔离环境」叙事（`prompts.py:174-200`）——这是被网页模型幻觉逼出来的。

### 4.2 扣留：为什么不能边生成边放行

模型输出 `<<<TOOL_CALL>>>{...}` 或 DSML 块时，如果原样透传给客户端，客户端会把这坨标记当正文显示。扣留器 `_ToolHoldBuffer` 的做法是：扫描 opener 首次出现位置，之前照常放行，从 opener 起全部扣住（`tool_bridge.py:1337-1347`，类定义在 `:1297`，推进逻辑在 `_advance` `:1322-1358`）。**关键细节**是没发现 opener 时也要回扣一个「最长 opener 长度」的尾巴（`:1348-1357`）；否则标记被切在两个 delta 之间时，前半截会先漏给客户端。半截 opener 的识别用「括号弹性前缀」（`:1359-1387`），且要求尾部以 `<` 或 `|` 开头——纯 `|`（Markdown 表格行尾）不能被吞掉，这是 2026-11-01 的审计修复。

两种口径不要混：`ToolStreamBuffer` 收全文快照（`:1510-1521`），`DeltaToolBuffer` 收增量（`:1524-1536`）。智谱流里先做前缀差再扣留，必须用增量口径；快照口径会回扣尾部使输出非单调，嵌套在多层前缀差里会错位咬字（`tool_bridge.py:1524-1531` 注释记录了实测）。

### 4.3 解析：四级兜底与「为什么思考里的草稿不能执行」

解析顺序固定为 DSML → tag → marker → 裸 JSON（`tool_bridge.py:1077-1120`）：

- **DSML**：Kimi / 智谱的原生格式，`<|DSML|tool_calls>` + `<|DSML|invoke>` + `<![CDATA[...]]>`（`:308-334`）。CDATA 的价值是命令里的引号、换行不用转义；解析器对漏写闭合、括号降级都有残片清洗（`:337-404`）。
- **tag**：`<tool_call>{json}</tool_call>`，DOTALL 匹配（`:1107-1108`）。
- **marker**：`<<<TOOL_CALL>>>{json}`，配平扫描以支持跨行 JSON（`:1109-1110`、`:849-865`）。
- **裸 JSON**：模型什么标记都不写，直接把 `{"name":...,"arguments":...}` 写进正文（千问高发）。这是最后兜底，且 `require_marker=True` 时禁用——思考双通道扫描只认完整标记，否则思考里自言自语的合法 JSON 会变成真实执行（`:1115-1119`）。

解析出名字后必须过白名单：`resolve_tool_name` 精确命中优先，否则按「小写 + `-`/`.`/`_` 互变」匹配变体，命中时返回**声明名**（`:237-258`）。这一步挡的是模型幻觉出来的平台原生工具（`edit_image`、`execute_sandbox_code`）。但白名单是静默的，模型会以为调过了、下一轮道歉重试同一个错名，所以有 `stray_call_names` + `stray_nudge`（`:1123-1205`）把死轮变成可恢复轮。智谱还会把被挡的名字记下来，下一轮增量前回执一条纠正（`chatglm/client.py:727-746`）。

### 4.4 回填：为什么按预算截断、为什么要写明「原文多少行」

工具结果通过 `increment_text` 渲染成 `<tool_result tool="...">` 或 DSML `tool_result`（`tool_bridge.py:618-676`）。空结果也要渲染占位块，否则模型以为工具没执行过而重调（`:650-653`）。预算截断保留头 60% + 尾 25%，中间写明原文字符数/行数并提示「需要更多请重新读取指定行范围」（`:275-298`）。这样做是因为网页会话的上下文是有限资源：一次读大文件或长 diff 就能把后续轮次挤爆，模型开始忘事或直接报超长；而留头留尾比只留头更能让模型判断「这是同一个文件」。

### 4.5 自愈：三条循环回边，成本从低到高

1. **漏必填参数**：`missing_required` 比对 schema 的 `required`，arguments 不是合法 JSON 时视为「全缺」（`tool_bridge.py:1590-1627`）。命中就带 `retry_hint` 重发一轮；网页模型通常被指出漏了什么后一次就补齐，比让 agent 反复撞错便宜（`:1590-1599` 的 docstring）。
2. **工具名不在清单**：`stray_nudge` 明确列出可用工具与调用示例，并要求「不要道歉、不要解释」（`:1169-1205`）。
3. **`tool_choice=required` 却没调用**：`required_nudge` 强推一次（`:1268-1294`）。Kimi/智谱在流式下还有额外纪律：forced 模式**不直播**，先解析、失败再重试，避免先吐一段注定作废的正文（`kimi/client.py:1364-1400`；`chatglm/client.py:1822-1860`）。

平台还会各自加码：智谱有 `_invalid_tool_retry`（原生调用被白名单挡）、`_stray_retry`（正文写错名）、`_empty_turn_retry`（只思考没产出）、`_preamble_retry`（「好的，马上继续」这类计划性正文）（`chatglm/client.py:1590-1658`）。这些不在 pipeline 里，因为触发条件依赖各家流事件的形态。

| 步骤 | 实现 | 失败兜底 |
|---|---|---|
| 注入 | `render_tools_prompt` `prompts.py:203` | 无工具返回空串 |
| 扣留 | `_ToolHoldBuffer` `tool_bridge.py:1297` | 无可识别 opener 则直通 |
| 解析 | `parse_tool_calls` `:1077` | 四级兜底 + 裸 JSON |
| 白名单 | `_build_calls` `:1038`、`resolve_tool_name` `:237` | 丢弃 + `stray_nudge` |
| 回填 | `increment_text` `:618` | 空结果占位 + 预算截断 |
| 自愈 | `missing_required` `:1590`、`required_nudge` `:1275` | 各平台重试一轮 |

---

## 5. 账号池与选号（图 05）

```mermaid
flowchart TD
  P(["pick · model / exclude / allowed / prefer"]) --> DIS{"平台被停用？"}
  DIS -->|"是"| NONE["平台停用：返回 None<br/>providers.py:398-399"]
  DIS -->|"否"| SYNC["池同步，最多 5 秒一次<br/>base.py:221-231"]
  SYNC --> CAND["逐个过滤出候选：非 exclude · enabled≠0 · 冷却已过<br/>· health≠expired · auth_token/cookie 就绪 · 当日未超限<br/>base.py:302-305"]
  CAND --> EMPTY1{"候选集合为空？"}
  EMPTY1 -->|"否（有健康号）"| AL{"allowed 非空？"}
  EMPTY1 -->|"是（全都冷却/不可用）"| COOL["改取冷却候选：只留剩余 ≤45 秒的号（主集合全空才回退）<br/>base.py:306-313"]
  COOL --> AL
  AL -->|"是"| AF["只留白名单账号<br/>base.py:314-315"]
  AL -->|"否"| EMPTY2{"集合为空？"}
  AF --> EMPTY2
  EMPTY2 -->|"是"| ENO["无可用账号：返回 None<br/>base.py:316-317"]
  EMPTY2 -->|"否"| GD{"有 health 不属于 error/expired 的号？"}
  GD -->|"是"| ONLY["只留这些号（error/expired 只作兜底）<br/>base.py:323-329"]
  GD -->|"否"| PR
  ONLY --> PR{"prefer 命中？"}
  PR -->|"是"| HIT["返回该号，粘性生效<br/>base.py:330-335"]
  PR -->|"否"| RR["轮询下标 +1 取模<br/>base.py:336-337"]
  RR --> RET(["返回选中的 AccountClient"])
  HIT --> RET

  RET --> RUN["调用适配器 chat_completion 或 stream_chat_completion"]
  RUN --> FAIL{"抛异常？"}
  FAIL -->|"否"| SUCCESS["mark_ok + note_auth_ok + 写粘性<br/>gateway.py:633-636"]
  FAIL -->|"是"| CLS{"错误分类<br/>gateway.py:242-298"}
  CLS -->|"internal"| INT["立即失败，不冷却不换号<br/>gateway.py:304-314"]
  CLS -->|"content"| CEN["mark_ok 后立即失败<br/>gateway.py:325-326"]
  CLS -->|"auth"| AU["note_auth_failure + 600 秒冷却<br/>连续 2 次自动停用 · providers.py:411-423"]
  CLS -->|"rate"| RA["60 秒起，连续翻倍，封顶 300 秒<br/>base.py:101-114"]
  CLS -->|"banned"| BA["DeepSeek 池覆写为 7 天<br/>其余三家走基类默认 300 秒 · deepseek/pool.py:38 / 156-163"]
  CLS -->|"network / server / unknown"| NE["30 秒冷却<br/>gateway.py:327-329"]
  AU --> NEXT{"显式点名账号 或 已到第 5 次？"}
  RA --> NEXT
  BA --> NEXT
  NE --> NEXT
  INT --> STOP(["返回友好错误"])
  CEN --> STOP
  NEXT -->|"是"| STOP
  NEXT -->|"否"| AVAIL{"还有别的账号？"}
  AVAIL -->|"有"| SW["死号加入 exclude 后重新 pick<br/>gateway.py:655-672"]
  SW --> RET
  AVAIL -->|"没有"| BACK{"错误是 network 或 server？"}
  BACK -->|"是"| SAME["同号原地重试，退避 2 的幂，封顶 8 秒<br/>gateway.py:659-666"]
  SAME --> RET
  BACK -->|"否"| STOP

  LIM["MAX_ACCOUNT_TRIES=5 是总尝试次数<br/>换号与原地重试共用这 5 次 · gateway.py:449 / 630"] -.-> NEXT
  BF["冷却回填：池重建时复制 cooldown_until 与 rate_hits<br/>base.py:256-261"] -.-> RET
```

### 5.1 选号顺序为什么这样排

`GenericClientPool.pick`（`adapters/base.py:287-337`）是一个五段式：

1. **硬过滤**：不在 exclude、`enabled != 0`、未冷却、`health != expired`、至少有一种凭证（不是「选了再报错」）、当日未超额（`base.py:302-305`）。六条都是「选了也没用」的条件，先剔掉。
2. **冷却回退**：主集合全空时才把「剩余冷却 ≤ 45 秒」的账号捞回来（`:306-313`）；只要还有一个未冷却的号，冷却号就不进入候选。门槛存在的意义是：完全不放行会让用户在冷却最后半分钟还在等；放行太早又会继续撞限流。45 秒是经验值。
3. **白名单过滤**：`allowed` 非空时只留点名账号（`:314-315`），之后才判空返回 None（`:316-317`）——即「白名单把候选滤空」与「本来就没有候选」走同一个出口。
4. **好号优先**：`health` 不属于 `error`/`expired` 的账号算好号；只要存在好号就只留好号，`error`/`expired` 只在全是坏号时兜底（`:323-329`）。为什么还要留兜底：凭证过期的号只吃 600 秒内存冷却，冷却一过又会被选中；连续两次鉴权失败才自动停用（`providers.py:411-423`），窗口期内仍可能被选中，所以必须有第二道排序。
5. **粘性优先，再轮询**：`prefer` 命中直接返回（`:330-335`）；否则 `_rr = (_rr+1) % len`（`:336-337`）。粘性指向坏号时不再优先，换健康号重建会话，成功后粘性自然更新。

### 5.2 失败分类决定「换号 / 冷却 / 直接失败」

分类在 `gateway.py:242-298`，落地在 `_apply_failure`（`:301-330`）：

| 分类 | 触发关键词（节选） | 动作 | 为什么 |
|---|---|---|---|
| internal | `NameError`/`TypeError`/`KeyError` 等代码级异常 | 不冷却、不换号，直接 500 透出真实异常 | 换任何号都复现；冷却只会一次冻一个号（`:219-239`） |
| content | `sensitive`/`审核`/`违规` | `mark_ok`，立即失败 | 换号也没用，内容问题 |
| auth | 401/unauthorized/refresh_token/登录/凭证 | `note_auth_failure` + 600 秒 | 多号凭证独立，A 号死不代表 B 号死；但连续两次要停用 |
| rate | 429/rate limit/限流/频繁 | 60 秒起翻倍，封顶 300 秒，10 分钟不撞就重置计数 | 避免「偶尔几次限流把冷却越叠越长」（`base.py:17-22`） |
| banned | 封禁/封号/banned/suspended | **DeepSeek 池**覆写为 7 天；智谱/Kimi/千问用基类默认 300 秒 | 对已封账号重试只会加重风控记录（`deepseek/pool.py:38`、`:156-163`；基类 `base.py:101-114`） |
| network/server/unknown | timeout/connection/5xx | 30 秒 | 短冷却，给网络抖动留恢复空间 |

### 5.3 重试上限与「同号重试」

- `MAX_ACCOUNT_TRIES = 5`（`gateway.py:449`）是 `for attempt in range(5)` 的**总次数**（`:630`、`:1067`），不是「每个账号 5 次」。否则 5 个号 × 5 次 = 25 次上游请求，正好是最典型的风控特征。
- 还有别的账号时：死号加入 `tried`，调用 `pick(exclude=tried)` 换号（`:655-672`）。`auth` 不 break，就是为了撞上死号能换下一个把本次请求救回来（`:648-652` 注释记录了 2026-10-29 冒烟实测）。
- 没有别的账号时：只有 `network`/`server`（流式还含 `unknown`）才值得原地重试，退避 `min(2**attempt, 8)` 秒（`:659-666`、`:1104-1109`）。其余分类原地重试没有意义。
- 显式 `x-account-id` 点名账号时，不换号（`:653`、`:1099`）——用户点名就要那个号，换号等于违背请求。

### 5.4 冷却回填与日配额

池重建（面板改账号、连续鉴权失败自动停用后 `refresh`）时，新 `AccountClient` 会继承旧实例的 `cooldown_until` 与 `rate_hits`（`base.py:256-261`）。不复制的话，一次配置改动就把所有冷却清零，等于把刚被限流的号立刻放回池子。

日配额用「持久起点 + 本进程增量」：`_load_daily` 从 `acc_stats` 读当天已用（`base.py:69-75`），`mark_ok` 时内存 +1 并异步落库（`:116-126`）。读路径（`daily_used`）刻意不落库，因为它在 `pick()` 热路径上（`:84-89`）。

---

## 6. 会话指纹与粘性（图 06）

```mermaid
flowchart LR
  MSG["同一份 messages<br/>gateway.py:536 / kimi/client.py:472"]

  subgraph GW["网关粘性键 _conv_key · sha256 截 32 位"]
    G1["key_id"] --> GH
    G2["model"] --> GH
    G3["首条 user 前 2000 字"] --> GH
    G4["首条 assistant<br/>文本 500 字 / tool_calls 参数摘要"] --> GH
    GS["跳过 system 与 tool 消息<br/>gateway.py:380"] -.-> GH
    GH["sha256 取前 32 hex<br/>gateway.py:418-421"] --> ST["_STICKY 表<br/>TTL 6 小时 · 上限 2000 · LRU"]
    ST --> PICK["选号 prefer<br/>gateway.py:539 / 551"]
  end

  subgraph AD["适配器会话键 conv_fingerprint · sha1 全长"]
    A1["system 前 200 字"] --> AH
    A2["首条 user 前 500 字"] --> AH
    A3["assistant_fingerprint 前 200 字<br/>tool_calls 规范化 JSON / 文本剥标记折叠空白"] --> AH
    A4["model + key_id + salt"] --> AH
    AS["salt = 工具名集合 + PROMPT_VERSION<br/>仅智谱加成 · chatglm/client.py:716-725"] -.-> AH
    AH["sha1 全长 hex<br/>tool_bridge.py:151-155"] --> CC["ConversationCache<br/>chat_id / conversation_id"]
    CC --> SESS["上游会话复用<br/>外加 parentId 等游标"]
  end

  MSG --> G1
  MSG --> A1
  MSG --> A2
  MSG --> A3

  GT["失效：TTL 6 小时 / LRU 淘汰 / 显式 x-account-id<br/>gateway.py:335-336 / gateway.py:538"] -.-> ST
  AT["失效：缓存 TTL / 满 40 轮 / token 阈值<br/>conv_cache.py:150-175"] -.-> CC
  AF["失效：首轮强制新建<br/>is_first_turn · tool_bridge.py:184-195"] -.-> CC
  ACH["失效：客户端回传的 assistant 变了<br/>指纹随之改变 · tool_bridge.py:85-117"] -.-> AH
  AGT["失效：工具清单或提示词版本变了<br/>salt 变，换新会话重新注入"] -.-> AS

  NOTE["两套键输入不同：网关不看 system，适配器把 system 算进去<br/>网关管「哪台账号」，适配器管「哪个上游会话」"] -.-> MSG
```

### 6.1 为什么会有两套，而不是一套

因为它们回答的是两个不同问题：

- **网关 `_conv_key`** 回答「这段对话应该固定在哪台账号」。它影响的是 `pick(prefer=...)`。换号的代价是适配器会话缓存 miss、整段历史重发，所以同一段对话要尽量钉住同一号。输入是 `key_id + model + 首条 user + 首条 assistant`，**跳过所有 system 与 tool 消息**（`gateway.py:380`）。跳过 system 是必须的：客户端（如 opencode）每轮的 system 可能变化，计入指纹会让粘性失效、会话缓存跨号 miss（`:361-370` 注释）。
- **适配器 `conv_fingerprint`** 回答「这轮该复用哪个上游 `chat_id` / `conversation_id`」。输入是 `system[:200] + 首条 user[:500] + assistant_fingerprint[:200] + model + key_id + salt`，用 sha1 全长（`tool_bridge.py:120-155`）。这里**必须**把 system 算进去：上游会话是「从 system 开始的一段上下文」，system 变了就是另一段会话。首条 assistant 是防串台的关键——不同客户端会话的 system 与开场白可能完全相同，而模型对相同输入的回复几乎必然不同（`:125-130` 注释记录了 opencode 撞上几天前旧会话的实测）。

### 6.2 两套键的差异表

| 项 | 网关 `_conv_key` | 适配器 `conv_fingerprint` |
|---|---|---|
| 目的 | 账号粘性 | 上游会话身份 |
| 输入 | key_id、model、首条 user 2000、首条 assistant 500 | system 200、首条 user 500、assistant 200、model、key_id、salt |
| system | **跳过** | **计入** |
| 首条 assistant | 文本或 `tool_call:name:参数sha1前12`（`gateway.py:389-405`） | `assistant_fingerprint`：tool_calls 规范化 JSON，文本剥标记并折叠空白（`tool_bridge.py:85-117`） |
| 哈希 | sha256 截 32 hex（`:421`） | sha1 全长（`:155`） |
| 存储 | 进程内 `_STICKY` OrderedDict，TTL 6 小时，上限 2000（`gateway.py:334-336`） | `ConversationCache`，可落盘，TTL/轮次/token 三重上限（`conv_cache.py:150-205`） |
| 失效 | TTL、LRU、显式 `x-account-id` 不走粘性（`gateway.py:538`） | TTL、满 40 轮、token 阈值、首轮强制新建、salt 变化 |
| 额外变体 | 「无 assistant」变体键兜底 1→2 轮过渡（`gateway.py:541-549`） | 无 |

### 6.3 粘性为什么要一个「无 assistant」变体

首轮请求还没有 assistant，粘性存的是「无 assistant」键。第 2 轮客户端回传首轮回复后，精确键变了，必 miss；miss 就轮询换号，适配器会话缓存永远跨号 miss。所以精确查失败后再用 `ignore_assistant=True` 的变体键查一次（`gateway.py:541-549`）；第 2 轮成功后按回传键重设粘性，第 3 轮起精确命中。注释里写得很具体：GLM 双健康号实测每轮都新建上游会话、全量压平重发（`:543-546`）。

### 6.4 什么时候必须换新会话

- **首轮**：`is_first_turn` 为真时适配器强制 `cached=""`（`tool_bridge.py:184-195`；Kimi `kimi/client.py:876-880`；智谱 `chatglm/client.py:1058-1064`）。原因是不同客户端会话的首轮指纹经常相同（同样的 system + 同样的「你好」），复用会让模型接着旧会话聊，表现为「新会话却记得上一个会话干过什么」。
- **提示词/工具清单变了**：智谱把 `glm|PROMPT_VERSION|工具名集合` 作为 salt 塞进指纹（`chatglm/client.py:716-725`），工具集一换就换新会话、重新注入。不这么做，有状态上游只在首轮注入，模型手里是过时的工具表——实测会把平台原生的 `edit_image` 当成客户端工具（`tool_bridge.py:132-137`）。
- **缓存到期/超轮次/超 token**：`cached()` 里三重判断（`conv_cache.py:150-175`），任一命中就丢缓存并 bump `stale`。token 阈值存在的意义是「快满了就换会话」，否则上下文持续膨胀，既费 token 也是最典型的风控特征。

---

## 7. SSE 与错误（图 07）

```mermaid
flowchart TD
  subgraph SSE["A · 流式透传：网关不造 chunk，只旁观记账"]
    S1["适配器产出已包装的 data: 行"] --> S2{"行以 data: 开头？"}
    S2 -->|"否 · 心跳或空行"| S3["原样 yield<br/>gateway.py:864"]
    S2 -->|"是"| S4["_split_sse_events 拆多事件帧<br/>gateway.py:1123-1142"]
    S4 --> S5{"帧内带 error？"}
    S5 -->|"是"| S6["status=error:upstream_stream<br/>冷却账号，但已下发不可重试 · gateway.py:834-841"]
    S5 -->|"否"| S7["取 usage / 攒正文估算<br/>gateway.py:842-863"]
    S6 --> EB["错误块只有 message 与 type，没有 code<br/>gateway.py:810"]
    EB --> S3
    S7 --> S3
    S3 --> S8{"流如何结束？"}
    S8 -->|"正常"| S9["缺 usage 就估算，再 log_usage<br/>gateway.py:874-916"]
    S8 -->|"客户端断开"| S10["status=cancelled，后台线程落库<br/>gateway.py:865-911"]
  end

  subgraph TERM["B · 终止符"]
    T1["成功流：网关从不补 [DONE]<br/>收尾的 [DONE] 由适配器自己发 · kimi/client.py:1620"]
    T2["网关自造 [DONE] 的唯一位置：流内错误分支<br/>gateway.py:812"]
  end

  subgraph REST["C · REST 错误映射"]
    E0["上游异常"] --> E1{"代码级异常？"}
    E1 -->|"是"| E2["500 · 真实异常透出，不冷却不换号<br/>gateway.py:130-132"]
    E1 -->|"否"| E3{"_friendly_error 关键词映射<br/>gateway.py:128-155"}
    E3 -->|"401 / token"| E4["401 凭证失效，去面板重登<br/>gateway.py:139-142"]
    E3 -->|"429 / 限流"| E5["429 请求过频，稍后重试<br/>gateway.py:145-146"]
    E3 -->|"403 / risk / 风控"| E6["403 风控拦截<br/>gateway.py:143-144"]
    E3 -->|"超时"| E7["504 上游超时<br/>gateway.py:147-148"]
    E3 -->|"连接 / ssl"| E8["503 连不上上游<br/>gateway.py:149-150"]
    E3 -->|"额度"| E9["402 额度不足<br/>gateway.py:151-152"]
    E3 -->|"审核"| E10["400 内容审核<br/>gateway.py:153-154"]
    E3 -->|"其他"| E11["502 兜底<br/>gateway.py:155"]
  end

  subgraph ANT["D · Anthropic 面"]
    A1["OpenAI 错误体"] --> A2["normalize_error_type 收敛合法 type<br/>anthropic_adapter.py:274-281"]
    A2 --> A3["type=error 的 Anthropic 错误体<br/>anthropic_adapter.py:256-259"]
    A4["流内错误 chunk"] --> A5["发 event: error 后停止后续事件<br/>anthropic_adapter.py:419-422"]
  end

  S6 -.->|"首包未发出时，同一异常走 REST 映射"| E0
  N429["选号阶段另一处 429：全部账号冷却，带恢复时间<br/>gateway.py:573-586"] -.-> E5
  E2 --> BODY["统一错误体<br/>message + type + code · gateway.py:106-110"]
  E4 --> BODY
  E5 --> BODY
  E6 --> BODY
  E7 --> BODY
  E8 --> BODY
  E9 --> BODY
  E10 --> BODY
  E11 --> BODY
  BODY -.->|"Anthropic 入口再翻译一次"| A1
  EB -.-> A4
```

### 7.1 为什么网关不重组成新的 chunk

适配器已经把上游（Connect 帧 / 智谱 parts / 千问 relay 的 SSE）翻译成了 OpenAI chunk。网关若再把 JSON 解析、重组、序列化一遍，除了多一次 CPU，还会破坏两样东西：`tool_calls.arguments` 的分片序列、`reasoning_content` 与 `content` 的穿插顺序。所以 `gen()` 只做三件事：拆多事件帧、旁观解析 usage/finish/error、原样 `yield line`（`gateway.py:814-864`）。**代价**是网关必须能容忍「一个 chunk 里挤了多条 data 事件」，于是有 `_split_sse_events`（`:1123-1142`）：整段只解析第一条会静默丢掉后续的 `tool_calls`/`finish_reason`，Anthropic 端点表现为「回填后再调一次工具」。

唯一的例外是 `/v1/messages` 的流式：它必须把 OpenAI chunk 翻译成 Anthropic 事件，`_iter_sse_lines` 重新切行、`AnthropicStreamTranslator` 重建 content block（`gateway.py:1026-1052`、`anthropic_adapter.py:300-529`）。这是协议转换，不是「重组 chunk」。

### 7.2 `[DONE]` 的真相

- **成功流**：网关从不补 `[DONE]`；收尾的 `[DONE]` 是适配器自己发的（例如 `kimi/client.py:1620`、`chatglm/client.py:2101`、`qwen/client.py:1345`、`deepseek_client.py:1715`）。
- **唯一自造**：流内错误分支先发一个 `data: {"error":...}`，再补一条 `data: [DONE]`（`gateway.py:810-812`）。因为错误发生在已下发 200 之后，客户端需要终止符收尾。

如果按「网关统一收尾」去改，会与四家适配器的既有行为叠加，出现双 `[DONE]`；这是接手时最容易踩的坑之一。

### 7.3 流式错误块为什么没有 `code`

流内错误块结构是 `{"error": {"message": ..., "type": "upstream_error"}}`（`gateway.py:810`），没有 `code`；各适配器的带内错误块同样只有 `message` 与 `type`（`kimi/client.py:1383`、`chatglm/client.py:1840`、`qwen/client.py:1342`）。原因是流内错误只用于展示与记账，不能触发重试（前缀已下发），链路只看 `message` 与 `type`；`code` 只出现在 REST 错误体里（`gateway.py:106-110` 的 `content` 同时给 `type` 与 `code`）。

### 7.4 REST 错误矩阵

| HTTP | 触发 | 用户可见文案要点 | 代码 |
|---|---|---|---|
| 401 | 凭证失效/未登录/refresh_token 过期 | 去面板重新登录该账号 | `gateway.py:139-142` |
| 402 | 余额/额度不足 | 账号额度不足 | `:151-152` |
| 403 | 风控/forbidden/verify；Key 禁用；模型或账号越权 | 被风控拦截 / 无权使用 | `:143-144`、`:501-502`、`:529-535` |
| 413 | body 超 32MB | 请求体过大 | `:508-510` |
| 429 | 限流；账号全冷却 | 冷却中，给出恢复时间 | `:145-146`、`:573-586` |
| 500 | 代码级异常 | 真实异常透出（200 字） | `:130-132` |
| 502 | 其他上游异常 | 上游服务异常 | `:155` |
| 503 | 连不上上游；平台停用；无可用账号 | 检查网络 / 到面板开启 | `:149-150`、`:566-572`、`:604-609` |
| 504 | 上游超时 | 重试或换模型 | `:147-148` |

Anthropic 面在这一层之上再做一次收敛：OpenAI 侧自造的 `internal_error`/`upstream_error`/`unavailable` 不是 Anthropic 合法 `error.type`，`normalize_error_type` 会把它们收成 `api_error`，其余按 401→`authentication_error`、429→`rate_limit_error`、403→`permission_error` 映射（`anthropic_adapter.py:274-281`、`gateway.py:1006-1018`）。不做这一步，严格客户端会把错误体判为畸形。

---

## 8. 接入一家新平台的方法论（图 08）

```mermaid
flowchart TD
  A(["决定接入站点 X"]) --> B["写 Transport 三个方法<br/>login / ensure_session / send · transport.py:71-85"]
  B --> C{"站点能自报模型？"}
  C -->|"能"| D["实现 list_models<br/>自动登记发现器 · transport.py:103-108"]
  C -->|"不能"| E["手填模型清单"]
  D --> F["登记 provider：前缀 + 模型 + fallback<br/>models_config.register_provider · models_config.py:221-260"]
  E --> F
  F --> G["写 1 条 profile<br/>data/tool_profiles.json 覆盖 · tools/registry.py:24-70"]
  G --> H{"要零代码接入吗？"}
  H -->|"录制式"| I["账号 profile.recording<br/>RecordedPool 自动建 · providers.py:272-284"]
  H -->|"自写 Transport"| J["在 ProviderRegistry._ensure_pool 加 build 分支<br/>providers.py:245-292"]
  I --> K["/v1/models 出现该站模型<br/>providers.py:310-356"]
  J --> K
  K --> L["加 golden case<br/>fixtures/golden/*.ndjson · 回放逐字节比对"]
  L --> M{"两次录制字节一致？"}
  M -->|"否"| N["先消除不确定性：随机 id / 签名 / 时间戳归一<br/>golden_harness.py:31-52"]
  N --> L
  M -->|"是"| O["上线检查清单逐项过"]
  O --> P{"清单全绿？"}
  P -->|"否"| Q["回到对应层修：适配器 / profile / 前缀登记"]
  Q --> B
  P -->|"是"| R(["可对外"])
  R --> S["观察日志：auth 失败率 / 首包失败 / 空响应 / 冷却时长"]
```

### 8.1 为什么契约只要三个方法

`Transport` 只声明 `login` / `ensure_session` / `send`（`transport.py:71-85`），因为这三件事是站点唯一不可复用的部分：怎么换凭证、怎么按指纹取会话、怎么把一轮文本发出去并吐归一事件。工具四步由 `tools` 统一提供，新站点「零实现」（`transport.py:9-10`）；模型自报是可选的第 4 个方法，`GenericPseudoClient` 构造时若发现 `list_models` 可调用，就注册进 `model_discovery`（`:103-108`）。

**但要先说实话**：`Transport` 目前只被「录制式」站点消费——`RecordedTransport` 实现三方法，`RecordedPseudoClient` 继承 `GenericPseudoClient`（`adapters/recorded/client.py:111-124`、`:288`；`recorded/pool.py:50-51`）。`ProviderRegistry._ensure_pool` 只有两条分支：有 `recording` 配置走 `RecordedPool`，否则走 `openai_compat`（`providers.py:283-303`）。**自写一个 Transport 不会自动被用到**，必须在 `_ensure_pool` 加一个 build 分支，或者走录制式接入。这是接入方法论的第一个坑，比写三个方法本身更容易漏。

### 8.2 一条 profile 要写什么

`ToolProfile` 的字段各有明确语义（`tools/profile.py:44-88`）：

| 字段 | 取值 | 作用 |
|---|---|---|
| `mode` | `pseudo` / `native` | 文本桥接，还是上游自己给 tool_calls |
| `format` | `dsml` / `tag` / `marker` / `json` | **注入**用哪种格式（只给一种，模型照抄更稳） |
| `accept` | 上述多选 | **解析**接受哪些格式（模型写歪也不丢） |
| `result` | `tag` / `dsml` / `plain` | 工具结果回填形状 |
| `stream_mode` | `delta` / `snapshot` | 扣留器吃增量还是吃全文快照 |
| `inject_scope` | `session` / `request` | 有状态只首轮注入；无状态每次注入 |
| `max_calls` | 整数 | 一轮最多几个调用（网页模型并行不可靠，默认 1） |
| `result_budget` | 字符数 | 单条工具结果预算，0 不限 |
| `nudge` | `strict` / `none` | 是否允许漏参自愈重试 |
| `tool_line_style` | `compact` / `verbose` / `json` | 清单渲染风格 |
| `prompt_template` | 模板名 | 指向 `prompts.TEMPLATES` 的具名模板 |

覆盖方式是在 `data/tool_profiles.json` 写 `profiles: {provider: {...}}`（`tools/registry.py:24-70`）。校验很硬：任一字段非法就整条丢弃并沿用内置，因为「半对的配置比没配置更难查」（`profile.py:108-114`）。

### 8.3 登记 provider / 前缀 / 模型

`models_config.register_provider(name, models, prefix=None)` 一次补齐三样最容易漏的东西（`models_config.py:221-260`）：前缀映射（漏了模型名会被路由回退到 deepseek，请求打到别的平台）、模型清单、`fallbacks` 里的默认模型（漏了 `default_model` 返回空串）。前缀可以从模型名推断，但只认以 `-`/`_` 结尾的公共前缀，不推断到分隔符内部（`:205-218`），避免把 `GLM-5.4` 挡在外面。

模型名到平台按前缀**长度降序**匹配（`:280`），否则新平台的短前缀（如 `q`）会抢走 `qwen-1`。登记后 `/v1/models` 才会出现该站模型；清单只列出「有可用账号且平台未停用」的平台（`providers.py:334-350`）。

### 8.4 golden case：把「行为」变成字节

仓库里已有两套基准：`fixtures/golden/openai/chat_completions.ndjson`（13 行）与 `fixtures/golden/anthropic/anthropic.ndjson`（12 行）。一行一个 case，字段是 `case / request / upstream_frames / our_sse_chunks / our_json / expect`（`tools/golden_anthropic/golden_harness.py:31-45`）。接入新站要加的是「该站的 upstream_frames + 期望输出」，然后回放逐字节比对。

录制必须可重复：uuid 生成的 id、合成签名、随机 Key 全部归一成占位符（`golden_harness.py:46-59`），否则两次录制不可能一致。所以流程图里「两次录制不一致」要先修不确定性，而不是改期望值——改期望值等于把 bug 写进基准。

### 8.5 上线检查清单

| # | 检查项 | 通过标准 | 依据 |
|---|---|---|---|
| 1 | 鉴权失败 | 401 时换下一个号，不整池冻结 | `gateway.py:648-652` |
| 2 | 首包探测 | 空 role 块不算成功；带内 error 能触发换号 | `gateway.py:1172-1194`、`:1241-1243` |
| 3 | 工具单轮 | 注入 → 扣留 → 解析 → 白名单全通 | `tools/pipeline.py:81-191` |
| 4 | 工具多轮 | `role=tool` 结果能回填，模型基于结果继续 | `tool_bridge.py:618-676` |
| 5 | 漏参自愈 | 缺必填时带 hint 重试一次，成功则不回残调用 | `tool_bridge.py:1590-1641` |
| 6 | `tool_choice=required` | 没调用时 nudge 一次；再失败给明确错误 | `tool_bridge.py:1275-1294` |
| 7 | 流式透传 | 多事件帧不丢、reasoning 穿插不乱 | `gateway.py:1123-1142` |
| 8 | Anthropic 面 | `/v1/messages` 非流式与流式都能过；错误 type 合法 | `anthropic_adapter.py:61-529` |
| 9 | 错误矩阵 | 401/429/403/504/503 文案可行动 | `gateway.py:128-155` |
| 10 | 记账 | 成功/失败/取消三条路径都有 usage_log | `gateway.py:673-687`、`:897-916` |
| 11 | 粘性 | 同一段对话 1→2→3 轮不换号 | `gateway.py:537-549` |
| 12 | golden | 两次录制字节一致，回放全绿 | `tools/golden_anthropic/golden_harness.py` |

---

## 9. 自检：.mmd 结构检查（真实输出）

检查脚本：`docs/refactor/tools/check_mmd.py`。它检查：文件非空、首个有效行是合法图类型、逐行引号与 ASCII 括号平衡、`subgraph`/`end` 与 `alt/opt/loop`/`end` 配平、禁用词、并统计节点/边（flowchart）或参与者/消息（sequenceDiagram）。命令与输出：

```text
$ ./.venv-p0/Scripts/python.exe -I docs/refactor/tools/check_mmd.py docs/refactor/flows
目录: .\docs\refactor\flows
文件数: 8

文件                              字节类型                   行      节点/参与者     边/消息   块   配平  结果
01-overview.mmd               2629flowchart           61          18       24   5    0  OK
02-request-lifecycle.mmd      2320sequenceDiagram     49           6       28   4    0  OK
03-web-vs-api.mmd             1409flowchart           22          16       17   0    0  OK
04-tool-text-bridge.mmd       1993flowchart           34          26       33   0    0  OK
05-account-pool.mmd           2919flowchart           60          40       57   0    0  OK
06-session-fingerprint.mmd    1872flowchart           35          23       24   2    0  OK
07-sse-and-errors.mmd         2831flowchart           54          32       39   4    0  OK
08-onboarding.mmd             1378flowchart           23          19       22   0    0  OK

结论: 8/8 通过
```

（表格列宽受中文全角字符影响，输出本身未做对齐处理；`块` 对 flowchart 是 subgraph 数，对 sequenceDiagram 是 alt/opt/loop 数；`配平` 恒为 0 表示块闭合。）

**未做的检查**：本机没有 mermaid 渲染器（`mmdc`/`mermaid` 包），因此没有做「渲染级」语法校验；上面是结构级检查，能挡住括号/引号/块配平与图类型错误，挡不住 mermaid 版本相关的渲染差异。这一点如实标注，未运行的不写成通过。

---

## 10. 图文件清单

| 文件 | 内容 | 字节 |
|---|---|---|
| `docs/refactor/flows/01-overview.mmd` | 五层结构与「越往下越站点专属」判据 | 2629 |
| `docs/refactor/flows/02-request-lifecycle.mmd` | 一次流式请求的完整时序 | 2320 |
| `docs/refactor/flows/03-web-vs-api.mmd` | 网页版才有的 ①–⑧ 额外步骤 | 1409 |
| `docs/refactor/flows/04-tool-text-bridge.mmd` | 工具文本模拟与三条自愈回边 | 1993 |
| `docs/refactor/flows/05-account-pool.mmd` | 选号过滤链 + 失败回填 | 2919 |
| `docs/refactor/flows/06-session-fingerprint.mmd` | 两套指纹的输入与失效条件 | 1872 |
| `docs/refactor/flows/07-sse-and-errors.mmd` | SSE 透传、终止符、REST 错误矩阵 | 2831 |
| `docs/refactor/flows/08-onboarding.mmd` | 新平台接入路径与上线闸门 | 1378 |