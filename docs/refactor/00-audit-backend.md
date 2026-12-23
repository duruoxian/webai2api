# 00 · 后端债务审计（v0.1.53）

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

> 仓库：`.`　审计日：2026-12-19
> 口径：只读源码 + 只读打包产物；不启动 8800/8801 常驻服务，不访问任何线上账号。
> 所有数字来自本次真实运行的统计脚本；每条结论后跟「证据」与「改法（Rust 侧）」。

---

## 0. 可复现性

**统计脚本**：`docs/refactor/tools/audit_metrics.py`（本次新增，只读，不改动既有文件）
**完整输出**：`docs/refactor/tools/audit_metrics.out.txt`

实际执行命令与开头输出：

```
$ .venv-p0/Scripts/python.exe docs/refactor/tools/audit_metrics.py --root "."
# root=.
# py_files=79 total_lines=29751
```

- Python：`3.12.10 (tags/v3.12.10:0cc8128, Apr  8 2025, 12:21:36) [MSC v.1943 64 bit (AMD64)]` —— 脚本本体运行成功，**无降级**。
- 统计范围：`webai2api/**/*.py`（78 个）+ `run.py`，共 **79 文件 29,751 行**；显式排除 `dist/`、`build/`、`.venv*`、`__pycache__`。
- 体积口径：直接读 `dist/webai2api/**` 文件字节数（onedir 产物），非估算。
- 未测量项：运行时并发压测、线程实际峰值、SQLite 锁等待时间（本任务约束为不起常驻服务）；相关结论只基于静态调用点与线程创建点，已逐条标注。

---

## 1. 结论速览

| # | 债务项 | 量化结果（本次实测） | 严重度 |
|---|---|---|---|
| 1 | 同步阻塞 | `run_in_threadpool` **116 个调用点 / 4 文件**；`adapters/` 下 **async 函数 0 个**；每条流式请求 = 首包阶段 1 个 worker + 流全程 1 个裸线程 | **高** |
| 2 | 巨型函数 | 1,119 个函数中 **15 个 >200 行、10 个 >300 行**；最大自有逻辑 **502 行** | **高** |
| 3 | 跨文件重复 | **45 个业务方法名出现在 ≥3 个文件**（另有 `__init__` 33 份）；**5 组函数体 AST 逐字相同** | **高** |
| 4 | 全局可变状态与锁 | **38 个模块级可变容器 / 7 把模块锁 / 31 把实例锁**；1 把 `RLock` 串行全部 SQLite 访问 | **高** |
| 5 | 隐式替换 | **41 处别名导入**（25 处下划线私用）、3 处 `setattr` 动态属性；`_urlopen` 影子实现覆盖 `urllib.request.urlopen` 语义 | **中** |
| 6 | 错误分类散落 | 4 类语义（首包/换号/冷却/429）散落 **6 个文件**；`_is_rate_limited` 有 **2 份逐字相同实现** | **高** |
| 7 | 依赖与体积 | **10 个运行时依赖**；dist **80.5MB**（exe 9.1MB + `_internal` 71.4MB）；`collect_all` 整包拷贝 **50.3MB = 70.4%** | **中** |

---

## 2. [1] 同步阻塞：线程池是唯一并发模型

### 2.1 数字

| 指标 | 数值 |
|---|---|
| `run_in_threadpool(...)` 调用点 | **116**，分布 4 个文件 |
| ├ `admin_api.py` | **79**（line 162 → 1295） |
| ├ `internal_api.py` | **21**（line 56 → 283） |
| ├ `gateway.py` | **10**（line 460 → 1071） |
| └ `system_api.py` | **6**（line 95 → 123） |
| `run_in_threadpool` import 行 | 4（`admin_api.py:17`、`gateway.py:26`、`internal_api.py:15`、`system_api.py:14`） |
| `adapters/` 目录 async 函数 | **0**（sync 606 / async 0） |
| `urllib.request` / `urlopen(` 使用行 | **55 行 / 11 文件**（另有 `urllib` import 行 38 处 / 15 文件） |
| `requests` 库直接使用 | **0 行 / 0 文件** |
| `curl_cffi` 出现 | **13 行 / 3 文件**（真实调用只在 `browser_transport.py`） |
| 裸 `threading.Thread(...)` 创建点 | **13**，其中请求路径 2 处（`gateway.py:799`、`gateway.py:909`） |

`adapters` 的 async 比例来自脚本 `[2]` 行：

```
  async 比例: (root): sync=13 async=0, webai2api: sync=384 async=71, webai2api/adapters: sync=606 async=0, webai2api/recorded: sync=13 async=0, webai2api/tools: sync=32 async=0
```

### 2.2 证据：请求路径上到底发生了什么

非流式（`gateway.py:632`）：

```python
resp = await run_in_threadpool(ac.client.chat_completion, payload)
```

`chat_completion` 是**同步**方法（`deepseek_client.py:1171` / `chatglm/client.py:1659` / `kimi/client.py:1222` / `qwen/client.py:1179`），内部全程 `http.client` + `urllib.request`，一次调用内还包含 `AntiRateLimit` 的 1.5–3.0s 抖动**真实睡眠**——deepseek 走 `_anti_rate_limit_pause` → `time.sleep`（`deepseek_client.py:2549`），chatglm/kimi/qwen 走 `keepalive_sleep`（`chatglm/client.py:1050`、`kimi/client.py:885`、`qwen/client.py:776`）→ `tool_bridge.py:82` 的 `time.sleep`。也就是说：**1 个 worker 线程被整段上游往返 + 抖动睡眠占住**。

流式（`gateway.py:1071`）：

```python
prefix = await run_in_threadpool(_take_until_content, it)
```

首包探测 `_take_until_content`（`gateway.py:1217`）在 worker 里**阻塞消费生成器**，最长 `limit=200` 帧 / `_KEEPALIVE_BUDGET=600` 心跳（`gateway.py:39`）。前缀拿到后，生成器剩余部分交给一个新起的裸线程（`gateway.py:799`）：

```python
threading.Thread(target=_producer, daemon=True).start()
```

客户端断开时再起一条线程写库（`gateway.py:909-911`）：

```python
threading.Thread(target=lambda: store.log_usage(**_log), daemon=True).start()
```

**线程账**：流式请求只在**首包探测阶段**占 1 个 anyio worker（`run_in_threadpool(_take_until_content, it)`，`gateway.py:1071-1077`）；前缀拿到后 worker 释放，剩余流由 1 个裸线程续读到结束（`gateway.py:799`）。非流式请求则整个上游往返都占 1 个 worker（`gateway.py:632`，含 1.5–3.0s 抖动睡眠）。anyio 默认线程上限本次实测：

```
$ .venv-p0/Scripts/python.exe -c "import asyncio, anyio.to_thread as t; ..."
anyio default thread limiter total_tokens = 40
```

即：**40 条同时处于首包探测阶段的流式请求（或 40 条非流式请求）就让 worker 池排队**；健康流拿到前缀后 worker 即释放，稳态并发不受 40 限制。裸线程数量随在飞流式请求线性上涨、无上限，每条各持一条上游长连接。`admin_api.py` 的 79 个调用点每一个都只是一次 `store.*`（如 `admin_api.py:162` `store.list_accounts`、`:190` `store.get_setting`），面板一屏要串行穿越 79 次线程跳转，而每次跳转最终都撞同一把 DB 锁（见 §5）。

### 2.3 改法（Rust 侧）

1. 上游 IO 全部换成 `reqwest`/`rquest` 的 `async` 客户端，适配器 trait 直接返回 `impl Stream<Item = Result<Bytes>>`，**不存在** `spawn_blocking` 包装层。
2. 首包探测改成 `tokio::time::timeout` + `StreamExt::next()` 的纯异步循环，`prefix` 用 `Vec<Bytes>` 缓冲后 `chain` 回原流（对应 `_ChainPrefix`，`gateway.py:1254`）。
3. 每条流式请求占用 = 0 线程；玩家数只受 `tokio` worker 数与上游连接池约束。SQLite 用 `sqlx` 连接池（WAL，读多写少），彻底删掉「一个请求一条线程」的映射。
4. `CancellationToken` 替代 `threading.Event` 的 `cancelled` 标志（`gateway.py:773`），断连即取消，不需要 `_producer` 线程。

**严重度：高**（非流式请求全程占用 worker，首包探测最长可耗 200 帧 / 600 心跳；裸线程无上限、线程数随在飞流式请求线性增长。注意：「41 条健康流吃满 worker」不成立——稳态流只占裸线程）。

---

## 3. [2] 巨型函数：15 个 >200 行，最大自有逻辑 502 行

脚本对 79 文件做 AST 统计：**1,119 个函数，>100 行 34 个，>200 行 15 个，>300 行 10 个，含嵌套 def 的 57 个**。

前 15 名（`行数(自有)` 中「自有」= 扣掉直接嵌套 def/class 后的行数）：

| # | 函数 | 行数 | 自有 | 位置 |
|---|---|---|---|---|
| 1 | `create_admin_router` | 1,163 | 100 | `webai2api/admin_api.py:136` |
| 2 | `DeepSeekWebClient.stream_chat_completion` | 716 | 22 | `webai2api/adapters/deepseek/services/deepseek_client.py:1717` |
| 3 | `DeepSeekWebClient.stream_chat_completion.generate` | 694 | **502** | `deepseek_client.py:1737` |
| 4 | `create_gateway_router` | 603 | 14 | `webai2api/gateway.py:452` |
| 5 | `create_gateway_router._chat_core` | 440 | 286 | `webai2api/gateway.py:479` |
| 6 | `DeepSeekWebClient._chat_completion_loop` | 385 | **385** | `deepseek_client.py:1253` |
| 7 | `ChatGlmWebClient._stream_events` | 356 | 297 | `webai2api/adapters/chatglm/client.py:1034` |
| 8 | `QwenWebClient._stream_via_relay` | 323 | **323** | `webai2api/adapters/qwen/client.py:727` |
| 9 | `KimiWebClient._stream_events` | 307 | **307** | `webai2api/adapters/kimi/client.py:872` |
| 10 | `ChatGlmWebClient.stream_chat_completion` | 301 | 290 | `chatglm/client.py:1801` |
| 11 | `run_webview_login` | 294 | 136 | `webai2api/login_webview.py:407` |
| 12 | `QwenWebClient.stream_chat_completion` | 278 | 267 | `qwen/client.py:1306` |
| 13 | `KimiWebClient.stream_chat_completion` | 277 | 266 | `kimi/client.py:1344` |
| 14 | `main` | 268 | 170 | `run.py:116` |
| 15 | `create_internal_router` | 263 | 35 | `webai2api/internal_api.py:26` |

**口径说明（重要）**：第 1/2/4/15 名的总行数里绝大部分是嵌套的路由/生成器定义——`create_admin_router` 1163 行里自有逻辑只有 100 行；`stream_chat_completion` 716 行里自有只有 22 行，真正的 502 行在嵌套生成器 `generate` 里。按「自有行数」重排前 8：**generate 502、`_chat_completion_loop` 385、`_stream_via_relay` 323、`_stream_events` 307、`_stream_events` 297、`stream_chat_completion` 290、`_chat_core` 286、`stream_chat_completion` 267**。这些函数缺少可注入的接缝（无纯函数边界、无参数化 transport），现有测试只能整段 mock。

### 改法（Rust 侧）

1. 每个巨型函数拆成 **3 段纯逻辑 + 1 个 IO 驱动**：`encode_request`（payload → 上游 body）、`SseFramer`（字节流 → 事件流，实现 `Iterator`/`Stream`）、`classify`（事件 → 成功/错误/工具调用）；驱动层只做 `while let Some(ev) = frames.next().await`。
2. 五家平台各只保留「协议差异」表：URL/字段映射/事件字段名放进 `PlatformSpec` 常量，SSE 拆分、首包、工具拦截共用一份。
3. `criterion` 针对 `SseFramer`/`encode_request` 建基准；`insta` 快照固化「上游原始帧 → OpenAI 帧」的映射，替代现在只能整段 mock 的测试。

**严重度：高**（单测接缝缺失、复用性差、改动即回归）。

---

## 4. [3] 跨文件重复：45 个业务方法名跨 ≥3 文件

脚本输出：**同名跨 ≥3 文件的方法/函数 = 46 个**（其中 `__init__` 覆盖 33 文件；业务方法 **45 个**）。

### 4.1 行为级重复（真正复制了同一套逻辑）

> 下表路径省略了公共前缀 `webai2api/adapters/`（`gateway.py`/`store.py`/`transport.py`/`health.py`/`providers.py` 等除外）；逐字原文见 §10。

| 方法 | 文件数 | 落点（文件:行） |
|---|---|---|
| `chat_completion` | 7 | `cantrust/client.py:260`、`chatglm/client.py:1659`、`deepseek_client.py:1171`、`kimi/client.py:1222`、`openai_compat/client.py:287`、`qwen/client.py:1179`、`transport.py:158` |
| `stream_chat_completion` | 7 | `cantrust/client.py:336`、`chatglm/client.py:1801`、`deepseek_client.py:1717`、`kimi/client.py:1344`、`openai_compat/client.py:402`、`qwen/client.py:1306`、`transport.py:186` |
| `risk_stats` | 6 | `cantrust/client.py:168`、`chatglm/client.py:748`、`deepseek_client.py:2442`、`kimi/client.py:482`、`openai_compat/client.py:50`、`qwen/client.py:376` |
| `_usage` | 6 | `cantrust/client.py:151`、`chatglm/client.py:401`、`kimi/client.py:147`、`openai_compat/client.py:278`、`qwen/client.py:222`、`transport.py:88` |
| `_estimate_tokens` | 5 | `chatglm/client.py:389`、`deepseek_client.py:365`、`kimi/client.py:138`、`qwen/client.py:214`、`gateway.py:158` |
| `_text_of` | 5 | `cantrust/client.py:49`、`chatglm/client.py:120`、`kimi/client.py:125`、`qwen/client.py:77`、`anthropic_adapter.py:38` |
| `_parse_profile` | 5 | `chatglm/config.py:65`、`deepseek/pool.py:84`、`kimi/config.py:64`、`qwen/config.py:66`、`health.py:25` |
| `_conv_key` | 4 | `chatglm/client.py:707`、`kimi/client.py:472`、`qwen/client.py:362`、`gateway.py:361` |
| `cleanup_stale_sessions` | 4 | `chatglm/client.py:983`、`deepseek_client.py:1124`、`kimi/client.py:835`、`qwen/client.py:585` |
| `_conn` | 4 | `chatglm/client.py:778`、`kimi/client.py:513`、`qwen/client.py:412`、`store.py:226` |
| `_cached_conv` | 3 | `chatglm/client.py:701`、`kimi/client.py:461`、`qwen/client.py:370` |
| `_store_conv` | 3 | `chatglm/client.py:704`、`kimi/client.py:467`、`qwen/client.py:402` |
| `_throttle_wait` | 3 | `chatglm/client.py:943`、`kimi/client.py:727`、`qwen/client.py:551` |
| `_forced_retry` | 3 | `chatglm/client.py:1525`、`kimi/client.py:1181`、`qwen/client.py:1137` |
| `_stream_events` | 3 | `chatglm/client.py:1034`、`kimi/client.py:872`、`qwen/client.py:1051` |
| `_valid_token` | 2（未达阈值，同性质） | `kimi/client.py:585`、`qwen/client.py:470`；chatglm 对应 `_access` 在 `chatglm/client.py:836` |

另有配置/池层同名方法：`build_config` **11 文件**、`build_pool` **6 文件**、`pick`/`pick_by_id`/`refresh`/`cooldowns` 各 3–3 文件（`base.py:287/346/266/339` 与 `deepseek/pool.py:223/295/212/285`）。

**整类复制**：`adapters/base.py:203-349` 的 `GenericClientPool`（7 方法 / 147 行）在 `adapters/deepseek/pool.py:169-298` 有一份 `ClientPool`（7 方法 / 130 行），方法名 7/7 完全相同，`pick` 已分叉成 51 行 vs 61 行——副本已经漂移。

### 4.2 逐字复制（AST 归一化哈希，忽略行号/注释/格式）

```
[3b] 逐字复制函数体（AST 归一化哈希，>=8 行）: 5 组
  组 a3f4097a9957: 3 份 / 3 文件 / 19 行 -> chatglm/client.py:748(risk_stats), kimi/client.py:482(risk_stats), qwen/client.py:376(risk_stats)
  组 971cfba06b90: 3 份 / 3 文件 / 11 行 -> chatglm/client.py:120(_text_of), kimi/client.py:125(_text_of), qwen/client.py:77(_text_of)
  组 3411de0d339d: 2 份 / 2 文件 / 31 行 -> kimi/client.py:727(_throttle_wait), qwen/client.py:551(_throttle_wait)
  组 ee883f374d61: 2 份 / 2 文件 / 9 行 -> kimi/client.py:147(_usage), qwen/client.py:222(_usage)
  组 f152e9891cba: 2 份 / 2 文件 / 9 行 -> kimi/config.py:64(_parse_profile), qwen/config.py:66(_parse_profile)
```

剥掉 docstring 后再比对，重复面更大（本次单独验证）：

```
_throttle_wait: chatglm / kimi / qwen 三份 SHA1 相同（cc82596458）
_cached_conv:   三份相同（e61619055b）
cleanup_stale_sessions: 三份相同（10fe8f4404）
_conv_key:      kimi == qwen（b41ab53257），chatglm 另有一份（fe2418460c）
_store_conv:    三份互不相同（签名已漂移）
_forced_retry:  三份互不相同（c43eeabc15 / 01338350fb / fec71ccadd）
```

### 改法（Rust 侧）

1. 抽一个 `trait WebPlatform`：`fn chat_url(&self)`、`fn encode(&self, req) -> UpstreamBody`、`fn decode(&self, frame) -> Delta`、`fn token_refresh(&self)`。五家平台只实现差异，**`chat_completion` / `stream_chat_completion` / `_throttle_wait` / `_conv_key` 各只剩一份泛型实现**（`fn run<P: WebPlatform>`）。
2. 会话缓存 `conv_key` 用 `sha1(system[:200] + 首 user[:500] + 首 assistant + model + key)` 作为**唯一**实现（现在 `gateway.py:361` 与三家 client 各写一遍），放 `core::conv`。
3. 池层只保留 `Pool<A: AccountClient>` 一份；deepseek 的「封禁 7 天冷却」下沉为 `trait CooldownPolicy` 的实现（`deepseek/pool.py:159-166`），不再复制整个 `ClientPool`。
4. `_valid_token`/`_access` 合并为 `TokenSource`，五家共用刷新窗口与 `RLock` 语义。

**严重度：高**（`HANDOFF-2026-12-04.md` 记录的连续 6 个 sidecar 版本修 GLM，就是这套复制的直接成本）。

---

## 5. [4] 全局可变状态与锁：38 个模块容器 + 38 把锁，1 把 DB 锁串行全部写

脚本统计：**模块级可变容器 38 个；模块级锁 7 把；实例锁 31 把**（实例锁分布：`deepseek_client.py` 5、`qwen_relay.py` 4、`chatglm/client.py` 3、`qwen/client.py` 3、`base.py` 2、`kimi/client.py` 2）。

### 5.1 模块级缓存（进程内、无淘汰或弱淘汰）

| 变量 | 位置 | 形态 | 风险 |
|---|---|---|---|
| `_STICKY` | `gateway.py:336` | `OrderedDict`，`_STICKY_MAX=2000`、TTL 6h（`:334-335`） | 锁 `_STICKY_LOCK`（`:337`）保护；进程级，重启即丢 |
| `_ENSURE_LOCKS` | `qwen_relay.py:882` | `dict[str, Lock]`，**按账号无限增长** | 账号删除后永不回收；`_account_lock` 用 `setdefault`（`:886-888`） |
| `_CA_PATH_CACHE` | `browser_transport.py:83` | 全局字符串 + `_CA_LOCK`（`:85`） | 首用导出系统证书，进程级一次性 |
| `_cached` | `models_config.py:83` | 配置缓存 + `_lock`（`:82`） | 锁是真的（`:154`、`:189`） |
| `_cached` | `tools/registry.py:21` | profile 缓存 + `_lock`（`:20`） | 同一模式第二份 |
| `_TOOL_PARSE_CONFIG` | `tool_calling.py:77` | 模块级 dict，`configure_tool_parsing` 写入（`:88-93`） | 启动期一次性写、运行期只读；未加锁，但仍是可变全局 |
| `__all__` × 4 | `tool_bridge.py:38` 等 | list | 只在 import 期写，无害但计入可变容器 |

### 5.2 锁与保护对象（脚本按 `with <lock>:` 体内属性反推）

| 锁 | 位置 | 保护对象（推断） |
|---|---|---|
| `Store._db_lock` (`RLock`) | `store.py:114` | 单 sqlite 连接：`_conn()` 在 `:236` acquire、`:259` release、`:263` close 再取 |
| `ConcurrentRequestQueue._condition` | `deepseek_client.py:208` | `_serving_ticket` / `_next_ticket` / `_advance_locked` |
| `DeepSeekWebClient._conn_lock` | `deepseek_client.py:510` | `_http_conn` / `_http_host` / `_http_proxy` / `_conn_busy` |
| `DeepSeekWebClient._stats_lock` | `deepseek_client.py:515` | `_stats` |
| `BrowserSession._lock` | `browser_transport.py:164` | `_sessions` / `_impersonate` |
| `CookieJar._lock` | `cookie_jar.py:19` | `_jar` / `_expires` |
| `GenericClientPool._lock` | `base.py:216` | `_clients` / `_sync` / `_rr` / `_last_sync` |
| `ChatGlmWebClient._lock` | `chatglm/client.py:612` | `_access_token` / `_token_expire` |
| `KimiWebClient._token_lock` | `kimi/client.py:437` | token 刷新 |
| `QwenWebClient._relay_lock` | `qwen/client.py:344` | 中继子进程 |
| `_WEBVIEW_PROXY_LOCK` | `login_webview.py:28` | 代理环境变量改写 |

**关键瓶颈**：`store.py:226-269` 用**一条** `sqlite3.Connection` + **一把** `RLock` 串行化全部读写；每次 `_conn()` 都 `commit()`。116 个线程池调用点里绝大部分最终落到这里（`admin_api.py:162/190/239/247/250`、`gateway.py:460/488/612/914`、`internal_api.py:56/98/133`…）。面板一次刷新、一条请求的 `touch_key` + `log_usage`，全部在同一个锁上排队；`timeout=15`（`store.py:240` 的 `sqlite3.connect(...)`；备份路径同样 `:198`）意味着持锁方一慢，整机所有面板接口与记账一起等。

**无锁竞争点**（同一账号对象被多线程改写）：`base.py:51` `cooldown_until`、`:52` `rate_hits`、`:53` `_rate_last` 在 `mark_bad`（`:101-114`）与 `healthy`（`:96`）之间跨线程读写，未加锁；`_daily_count`（`:59`）同样裸读改写。GIL 下单次赋值原子，但「读-改-写」的限流翻倍计数（`:106-110`）会丢更新。

### 改法（Rust 侧）

1. **不设全局 `_STICKY` / `_ENSURE_LOCKS`**：粘性会话与 per-account 状态放进 `DashMap<SessionKey, AccountId>` 或直接落 `sqlx` 表，容量与 TTL 由 `moka` 缓存统一管理（等价 `_STICKY_MAX=2000`/6h）。
2. SQLite 用 `sqlx::SqlitePool`（max_connections 可配、WAL、`busy_timeout`），**删掉 `_db_lock`**；写路径用 `BEGIN IMMEDIATE` 短事务。
3. 账号冷却/日配额做成 `struct AccountState { cooldown_until: AtomicI64, rate_hits: AtomicU32, ... }`，或统一收进 `tokio::sync::Mutex<AccountState>`；限流翻倍用 CAS 循环实现，杜绝丢更新。
4. 配置缓存（`models_config`/`tools/registry`）改成 `OnceCell<Arc<Config>>` + `RwLock` 重载，读路径无锁。

**严重度：高**（单锁 + 单连接把「异步」退化成串行；这是 Rust 化收益最大的一项）。

---

## 6. [5] 隐式替换：别名、影子实现、动态属性

脚本统计：**41 处 `import … as`**（16 处改名、25 处下划线私用别名），**3 处 `setattr`**，0 处 `sys.modules` 改写。

### 6.1 传输层替换（最要紧的一处）

`browser_transport.py:56`：

```python
from curl_cffi import requests as _curl_requests
```

- 同一文件的 `_CURL_AVAILABLE` 开关（`:54-60`）决定是否整体降级；`available()`（`:63-65`）把「curl_cffi 是否存在」暴露给调用方。
- 调用方 `deepseek_client.py:671` `_browser_request(...)`：任何异常返回 `None` → `_urlopen`（`:726`）回退 `http.client`。也就是说**一次请求可能走两条完全不同的 TLS 栈**，且回退是静默的（只 `logger.warning`，`:706`）。
- `deepseek_client.py:739-755` 自定义 `_BufferedResponse` 冒充 urllib 响应对象（`read/status/headers/__enter__`），让上层「零改动」——这就是隐式替换的核心手法。
- `browser_transport.py:1-20` 的模块 docstring 自己写明了「只换传输，不换语义」「错误兼容：HTTP>=400 抛 `urllib.error.HTTPError`」。

`egress.py` 第二处同类手法：`:76-82` 用 `class _AuthProxy(urllib.request.ProxyHandler)` 动态注入代理认证；`:187` `import http.client as _hc` 在 `patch_conn` 内改写连接。

**可观测性代价**：抓不到「这次请求用了哪个 TLS 栈」——`_browser_request` 成功/回退都不进指标（`risk_stats` 只有 `upstream_requests`，`deepseek_client.py:2442`）；测试断言指纹缺少入口，只能 mock 掉整个 `browser_transport`。

### 6.2 动态属性

3 处（`chatglm/client.py:769`、`kimi/client.py:503`、`qwen/client.py:397`）同一句：

```python
setattr(self, f"_stat_{name}", getattr(self, f"_stat_{name}", 0) + 1)
```

计数器名是运行期字符串，静态检查与类型系统全部失效。

### 6.3 改名导入（16 处，节选）

```
from ..base import AccountClient as BaseAccountClient   deepseek/pool.py:21
from . import config as ds_config / glm_config / kimi_config / qwen_config / ct_config
from ...tools import prompts as tool_prompts             chatglm|kimi|qwen client.py:23/26/25
from starlette.exceptions import HTTPException as StarletteHTTPException   app.py:16
```

`AccountClient as BaseAccountClient` + 同名 `class AccountClient` 覆盖（`deepseek/pool.py:155`）是「继承被伪装成替换」的典型：读 `deepseek/pool.py` 时从名字看不出哪层生效。

### 改法（Rust 侧）

1. 传输层做成**显式枚举**：`enum Transport { Fingerprint(RquestClient), Plain(HyperClient) }`，由配置一次性选定；运行期任何回退都显式记录并计入指标（`tracing` span 字段 `transport=plain/fingerprint`），由契约测试锁死唯一路径。
2. 响应体统一为 `struct UpstreamResponse { status: u16, headers: HeaderMap, body: Bytes }`，取消「伪装成 urllib 对象」的兼容层。
3. TLS 指纹放在 `rquest`/`impit` 的 `ClientBuilder`，JA3/JA4 由契约测试（离线录包重放）锁定，而不是运行期 try/except。
4. 统计计数改成 `struct RiskMetrics` 的具名字段 + `AtomicU64`，编译期可查；删除 `setattr` 动态属性。

**严重度：中**（正确性可保，但观测与测试接缝均缺失、回退路径无人验证）。

---

## 7. [6] 错误分类散落：同一套语义写了 4 遍

脚本按 4 类语义扫全仓：

```
四类标记行数: first_packet=16, switch_account=22, cooldown=61, 429_retry=29
同时含 >=2 类逻辑的文件 = 5
  gateway.py -> 429_retry:2, cooldown:19, first_packet:15, switch_account:17
  adapters/base.py -> cooldown:19, switch_account:1
  adapters/deepseek/pool.py -> cooldown:11, switch_account:1
  adapters/deepseek/services/deepseek_client.py -> 429_retry:12, cooldown:5
  providers.py -> cooldown:5, switch_account:3
  first_packet 落点(2 文件): gateway.py=15, tool_bridge.py=1
  switch_account 落点(4 文件): gateway.py=17, providers.py=3, base.py=1, deepseek/pool.py=1
  cooldown 落点(6 文件): base.py=19, gateway.py=19, deepseek/pool.py=11, deepseek_client.py=5, providers.py=5, app.py=2
  429_retry 落点(5 文件): deepseek_client.py=12, qwen/client.py=6, kimi/client.py=5, chatglm/client.py=4, gateway.py=2
```

### 7.1 首包探测

- 实现只有一处：`_take_until_content`（`gateway.py:1217`）、`_chunk_has_payload`（`:1160`）、`_error_of_event`（`:1197`）、`_stream_with_retry`（`:1057`）。
- 但**判定口径被第二处引用**：`tool_bridge.py:68` 的注释明确要求自己与网关 `_chunk_has_payload` 同口径（「网关 `_chunk_has_payload` 也不当作内容」）。口径靠注释同步，代码层无共享。
- 各 client 还要各自决定「什么算首包」：`deepseek_client.py:822`（`finish_reason == "rate_limit_reached"`）、`chatglm/client.py:1034` `_stream_events`、`kimi/client.py:872`、`qwen/client.py:727` 各自解析事件字段。

### 7.2 换号

- 策略在 `gateway.py:479` `_chat_core`（非流式循环 `:620-671`，流式 `_stream_with_retry` `:1057-1121`）：`tried` 集合、`MAX_ACCOUNT_TRIES=5`（`:449`）、`want_acc` 短路、`kind in ("content","internal")` 直接失败、`network/server` 才 `asyncio.sleep(2**attempt)`。
- 第二套在 `providers.py:400` `pick`（跨 provider 汇总）与 `deepseek/pool.py:223` `pick`（副本）。
- 第三套在 `base.py:287` `pick`（冷却 ≤45s 才勉强放行，`:312`）。

### 7.3 冷却标记

- `base.py:101-117` `mark_bad` + `_is_rate_limited`（`:33-35`，关键词 `429 / rate limit / too many / 限流 / 频繁`）。
- `deepseek/pool.py:158-166` 覆盖 `mark_bad`：封禁 7 天（`BAN_COOLDOWN_SECONDS = 7*24*3600`，`:37`），并**再写一份**逐字相同的 `_is_rate_limited`（`deepseek/pool.py:33-35`）与封禁关键词表 `_is_banned_exc`（`:42-56`）。
- `gateway.py:242-299` `_classify_error` 又维护一份封禁关键词表（`:256-264`，与 `deepseek/pool.py:42-56` 同 8 个词）+ 冷却决策 `_apply_failure`（`:301-334`）。
- 429 的第三层：4 个 client 各自 `_bump("rate_limit")` 后抛异常（`chatglm/client.py:799`、`kimi/client.py:542`、`kimi/client.py:577`、`qwen` 6 处、`deepseek_client.py:1600-1626` 自带 `MAX_RATE_LIMIT_RETRIES` 重试循环）。
- 结果：**「429 该冷却多久」有 4 套答案**——`base.py` 60→300s 翻倍、`deepseek` 15s 重试 3 次（`deepseek_client.py:13`）、`gateway` 分类后 `mark_bad(600)`（auth）或默认 300s、`deepseek/pool` 封禁 7 天。

### 改法（Rust 侧）

1. 单一 `enum Failure { Rate, Banned, Auth, Content, Network, Server, Internal }` + 一张 `MatchSpec { keywords: &[&str], class: Failure }` 表，**全仓只此一份**；`classify(err) -> Failure` 纯函数，`insta` 快照覆盖关键词。
2. `trait Cooldown { fn on_failure(&self, f: Failure) -> Duration }`：deepseek 的 7 天封禁是这条 trait 的一个实现，而不是覆盖整个 `mark_bad`。
3. 429 重试策略下沉到 transport 中间件：`RetryPolicy { max: 3, base: 15s, jitter }`，client 只负责「把 429 变成 `Failure::Rate`」，不再自带重试循环。
4. 换号循环只留 `failover::run(pool, policy)` 一个函数，首包判定由 `StreamProbe` 统一提供（含 `tool_bridge` 共享同一 `is_payload(frame)`）。

**严重度：高**（同一个 429 在不同层被解释成 15s/60s/300s/7 天，线上行为随实现漂移）。

---

## 8. [7] 依赖与体积：10 个依赖换 80.5MB 目录 + 36.9MB zip

### 8.1 依赖

`pyproject.toml:10-21`（`dependencies` 块；`requires-python` 在 `:9`），`requires-python >=3.12`：

```
fastapi>=0.110, uvicorn[standard]>=0.29, websockets>=12, deepseek-pow, wasmtime,
pywebview>=5, pystray>=0.19, pillow>=10, PySocks>=1.7, curl_cffi>=0.7
```

**运行时依赖 10 个**，`requirements-dev.txt` 另 3 个。其中 `wasmtime`（PoW 求值）、`pywebview`+`pystray`+`pillow`（桌面壳）、`curl_cffi`（TLS 指纹）三项直接决定体积。

### 8.2 体积构成（实测字节）

| 项 | 体积 | 占比 |
|---|---|---|
| `dist/webai2api` 总计 | **80.5MB** | 100% |
| ├ `webai2api.exe` | 9.1MB | 11.3% |
| └ `_internal/` | **71.4MB** | 88.7% |
| `_internal/wasmtime` | **21.9MB** | 30.6%（占 internal） |
| `_internal/PIL` | **14.0MB** | 19.6% |
| `_internal/python312.dll` | 6.6MB | 9.2% |
| `_internal/pydantic_core` | 5.3MB | 7.4% |
| `_internal/libcrypto-3.dll` | 5.0MB | 7.0% |
| `_internal/curl_cffi.libs` | 3.9MB | 5.5% |
| `_internal/webview` | 1.5MB | 2.1% |
| `dist-sidecar/webai2api-sidecar-win64.zip` | **36.9MB** | — |

`webai2api.spec` 的 datas 来源：字面量 3 条（`web/index.html`、`app.css`、`hyalite.js`，`:11-14`）+ `datas.append` 2 次（sha3 wasm `:20`、icon `:25`）+ `collect_all` 5 个调用点（`spec:29` 与 `:51` 两个循环共展开 **9 包**：`uvicorn, fastapi, starlette, anyio, click, h11, websockets` + `pystray, PIL`；另有 `:33` wasmtime、`:41` curl_cffi、`:60` webview）+ `collect_data_files("deepseek_pow")`（`:37`）。

按 `_internal` 文件字节精确累加：`collect_all` 覆盖的 **13 个包 = 44.96MB = 63.0%**；连同被 fastapi 拖进来的 `pydantic_core` 共 **50.25MB = 70.4%**。其中 wasmtime（21.86MB）+ PIL（13.96MB）两项合计 **35.82MB**，占 `_internal` 的 **50.2%**。

### 改法（Rust 侧）

1. 单静态 exe：`wasmtime` 换成 `wasmtime` crate 的 `pooling-allocator`（仍在，但不再带 22MB 的 CPython 扩展与 DLL 副本）；PoW 若可复刻则用纯 Rust 求解器 + `wasm` 内嵌，体积目标 ≤12MB。
2. 桌面壳不再打包 Python GUI 栈（`pywebview`/`pystray`/`PIL`/`pythonnet`）；托盘用 `tray-icon`，窗口交给已有外壳（Magpie 插件或系统 WebView2 调用），Pillow 只用于图标预生成。
3. `collect_all` 整包拷贝全部取消：Rust 无 import 图问题；只保留 `include_bytes!` 的必要资源（web 静态文件、wasm）。
4. `curl_cffi.libs`/`libcrypto-3.dll` 由 `rustls` + `rquest` 指纹客户端替代，去掉 OpenSSL DLL 双份。

**严重度：中**（分发成本与杀软误报，非功能正确性）。

---

## 9. 与既有材料数字的口径对齐（避免误引）

`docs/refactor-prompt.md` 里写的是「`run_in_threadpool` 120 处、`urllib.request` 14 处、`deepseek_client._consume` 546 行」。本次实测口径不同，逐条对齐：

| 既有说法 | 本次实测 | 差异原因 |
|---|---|---|
| `run_in_threadpool` 120 处 | **116 调用点 + 4 import 行 = 120 行含 import** | 对方按「出现行」计，本报告按「调用点」计；两者可对齐 |
| `urllib.request` 14 处 | `urllib.request`/`urlopen(` **使用 55 行 / 11 文件**；`urllib` 家族 63 行 / 11 文件；import 38 行 / 15 文件 | 对方可能只数 `import urllib.request` 或某一文件；本次按 AST 外的行级正则逐文件列出行号，见附录 |
| `deepseek_client._consume` 546 行 | `_consume` 存在，`deepseek_client.py:1892-1985` = **94 行**（嵌套生成器内的局部函数，被 `:1987/:2048/:2135/:2213` 调用）；当前单函数最大值是 `generate` **694 行（自有 502）**、`_chat_completion_loop` **385 行** | 546 行应指旧版本的某段上下文；按当前源码，单函数体最大为 694/502，`_consume` 已缩到 94 行 |
| 「`_throttle_wait` 等各 5 份」 | `_throttle_wait` **3 份**（chatglm/kimi/qwen，剥 docstring 后逐字相同）；`chat_completion`/`stream_chat_completion` **各 7 份**（含 cantrust/openai_compat/transport） | 5 家平台里 cantrust/openai_compat 走不同基类，实际复制面按方法不同为 3–7 份 |

结论不变，但引用时请用本报告的数字与行号。

---

## 10. 附录：脚本真实输出（每节截断至 20 行）

完整输出见 `docs/refactor/tools/audit_metrics.out.txt`（184 行）。以下为**分节节选**：多数节为连续行截断；`[1]` 的 urllib 列表、`[4]` 的 state/lock 列表、`[5]` 的 risky 列表为同格式行抽样，未列出的行见完整输出。

### [1] BLOCKING

```
[1] BLOCKING
run_in_threadpool 调用点总数 = 116，分布在 4 个文件；另有 import 行 4 处
  tp-import webai2api/admin_api.py:[17]
  tp-import webai2api/gateway.py:[26]
  tp-import webai2api/internal_api.py:[15]
  tp-import webai2api/system_api.py:[14]
  tp webai2api/admin_api.py: 79 处 line=[162, 177, 190, 194, 235, 239, 245, 247, 250, 251, 252, 255, 256, 257, 258, 261, 268, 286, 300, 347, 363, 372, 374, 375, 377, 384, 385, 386, 405, 423, 427, 449, 454, 462, 463, 518, 549, 595, 620, 633, 634, 646, 650, 653, 670, 681, 689, 696, 699, 700, 718, 727, 732, 744, 788, 837, 890, 905, 915, 925, 937, 961, 988, 1000, 1012, 1078, 1129, 1159, 1172, 1176, 1187, 1195, 1205, 1210, 1222, 1239, 1255, 1277, 1295]
  tp webai2api/internal_api.py: 21 处 line=[56, 70, 98, 102, 112, 116, 133, 136, 138, 149, 159, 180, 184, 187, 188, 200, 218, 221, 240, 249, 283]
  tp webai2api/gateway.py: 10 处 line=[460, 469, 488, 612, 632, 675, 704, 743, 914, 1071]
  tp webai2api/system_api.py: 6 处 line=[95, 103, 119, 120, 122, 123]
urllib 家族使用行 63 行 / 11 文件（其中 urllib.request/urlopen 55 行 / 11 文件）
  urllib import 行 38 处 / 15 文件
  urllib.request webai2api/egress.py: 10 行 line=[52, 63, 66, 68, 76, 81, 82, 84, 142, 197]
  urllib.request webai2api/admin_api.py: 9 行 line=[1368, 1394, 1403, 1415, 1473, 1477, 1480, 1742, 1751]
  urllib.request webai2api/health.py: 9 行 line=[65, 86, 132, 144, 187, 228, 271, 310, 358]
  urllib.request webai2api/adapters/deepseek/services/deepseek_client.py: 7 行 line=[726, 2733, 2996, 3078, 3142, 3211, 3259]
  urllib.request webai2api/adapters/qwen/client.py: 6 行 line=[623, 632, 788, 799, 979, 993]
  urllib.request webai2api/adapters/deepseek/services/file_uploader.py: 5 行 line=[68, 71, 154, 202, 254]
  urllib.request webai2api/qwen_relay.py: 3 行 line=[851, 852, 914]
  urllib.request webai2api/adapters/cantrust/client.py: 2 行 line=[194, 200]
  urllib.request webai2api/adapters/openai_compat/client.py: 2 行 line=[77, 82]
  urllib.request webai2api/adapters/deepseek/services/deepseek_auth.py: 1 行 line=[113]
requests 库直接使用: 0 行 / 0 文件 []
curl_cffi 命中 13 行 / 3 文件
```

### [2] LONGEST FUNCTIONS

```
[2] LONGEST FUNCTIONS (top 15, AST)
函数总数 = 1119；>100 行 = 34；>200 行 = 15；>300 行 = 10；含嵌套 def 的 = 57
  async 比例: (root): sync=13 async=0, webai2api: sync=384 async=71, webai2api/adapters: sync=606 async=0, webai2api/recorded: sync=13 async=0, webai2api/tools: sync=32 async=0
   1. create_admin_router                          1163 行(自有  100)  webai2api/admin_api.py:136  (sync, 4 args)
   2. DeepSeekWebClient.stream_chat_completion      716 行(自有   22)  webai2api/adapters/deepseek/services/deepseek_client.py:1717  (sync, 2 args)
   3. DeepSeekWebClient.stream_chat_completion.generate  694 行(自有  502)  webai2api/adapters/deepseek/services/deepseek_client.py:1737  (sync, 0 args)
   4. create_gateway_router                         603 行(自有   14)  webai2api/gateway.py:452  (sync, 3 args)
   5. create_gateway_router._chat_core              440 行(自有  286)  webai2api/gateway.py:479  (async, 2 args)
   6. DeepSeekWebClient._chat_completion_loop       385 行(自有  385)  webai2api/adapters/deepseek/services/deepseek_client.py:1253  (sync, 4 args)
   7. ChatGlmWebClient._stream_events               356 行(自有  297)  webai2api/adapters/chatglm/client.py:1034  (sync, 2 args)
   8. QwenWebClient._stream_via_relay               323 行(自有  323)  webai2api/adapters/qwen/client.py:727  (sync, 2 args)
   9. KimiWebClient._stream_events                  307 行(自有  307)  webai2api/adapters/kimi/client.py:872  (sync, 2 args)
  10. ChatGlmWebClient.stream_chat_completion       301 行(自有  290)  webai2api/adapters/chatglm/client.py:1801  (sync, 2 args)
  11. run_webview_login                             294 行(自有  136)  webai2api/login_webview.py:407  (sync, 1 args)
  12. QwenWebClient.stream_chat_completion          278 行(自有  267)  webai2api/adapters/qwen/client.py:1306  (sync, 2 args)
  13. KimiWebClient.stream_chat_completion          277 行(自有  266)  webai2api/adapters/kimi/client.py:1344  (sync, 2 args)
  14. main                                          268 行(自有  170)  run.py:116  (sync, 0 args)
  15. create_internal_router                        263 行(自有   35)  webai2api/internal_api.py:26  (sync, 5 args)
  按自有行数 top8: generate=502, _chat_completion_loop=385, _stream_via_relay=323, _stream_events=307, _stream_events=297, stream_chat_completion=290, _chat_core=286, stream_chat_completion=267
```

### [3] / [3b] DUPLICATES

```
同名跨 >=3 文件的方法/函数 = 46 个（其中 dunder ['__init__'] 共覆盖 33 文件；业务方法 45 个）
  build_config: 11 文件 -> webai2api/adapters/cantrust/config.py:50, webai2api/adapters/cantrust/pool.py:14, webai2api/adapters/chatglm/config.py:136, webai2api/adapters/chatglm/pool.py:14, webai2api/adapters/deepseek/pool.py:107, webai2api/adapters/kimi/config.py:111, webai2api/adapters/kimi/pool.py:14, webai2api/adapters/openai_compat/pool.py:12
  chat_completion: 7 文件 -> webai2api/adapters/cantrust/client.py:260, webai2api/adapters/chatglm/client.py:1659, webai2api/adapters/deepseek/services/deepseek_client.py:1171, webai2api/adapters/kimi/client.py:1222, webai2api/adapters/openai_compat/client.py:287, webai2api/adapters/qwen/client.py:1179, webai2api/transport.py:158
  stream_chat_completion: 7 文件 -> webai2api/adapters/cantrust/client.py:336, webai2api/adapters/chatglm/client.py:1801, webai2api/adapters/deepseek/services/deepseek_client.py:1717, webai2api/adapters/kimi/client.py:1344, webai2api/adapters/openai_compat/client.py:402, webai2api/adapters/qwen/client.py:1306, webai2api/transport.py:186
  _usage: 6 文件 -> webai2api/adapters/cantrust/client.py:151, webai2api/adapters/chatglm/client.py:401, webai2api/adapters/kimi/client.py:147, webai2api/adapters/openai_compat/client.py:278, webai2api/adapters/qwen/client.py:222, webai2api/transport.py:88
  build_pool: 6 文件 -> webai2api/adapters/cantrust/pool.py:18, webai2api/adapters/chatglm/pool.py:18, webai2api/adapters/deepseek/pool.py:151, webai2api/adapters/kimi/pool.py:18, webai2api/adapters/openai_compat/pool.py:32, webai2api/adapters/qwen/pool.py:18
  feed: 6 文件 -> webai2api/adapters/deepseek/services/citation_utils.py:37, webai2api/adapters/deepseek/services/tool_calling.py:1192, webai2api/adapters/reasoning_bridge.py:67, webai2api/adapters/tool_bridge.py:1519, webai2api/adapters/tool_bridge.py:1565, webai2api/anthropic_adapter.py:415, webai2api/tools/pipeline.py:113
  risk_stats: 6 文件 -> webai2api/adapters/cantrust/client.py:168, webai2api/adapters/chatglm/client.py:748, webai2api/adapters/deepseek/services/deepseek_client.py:2442, webai2api/adapters/kimi/client.py:482, webai2api/adapters/openai_compat/client.py:50, webai2api/adapters/qwen/client.py:376
  _bump: 5 文件 -> webai2api/adapters/chatglm/client.py:768, webai2api/adapters/conv_cache.py:74, webai2api/adapters/deepseek/services/deepseek_client.py:2438, webai2api/adapters/kimi/client.py:502, webai2api/adapters/qwen/client.py:396
  _estimate_tokens: 5 文件 -> webai2api/adapters/chatglm/client.py:389, webai2api/adapters/deepseek/services/deepseek_client.py:365, webai2api/adapters/kimi/client.py:138, webai2api/adapters/qwen/client.py:214, webai2api/gateway.py:158
  _parse_profile: 5 文件 -> webai2api/adapters/chatglm/config.py:65, webai2api/adapters/deepseek/pool.py:84, webai2api/adapters/kimi/config.py:64, webai2api/adapters/qwen/config.py:66, webai2api/health.py:25
  _text_of: 5 文件 -> webai2api/adapters/cantrust/client.py:49, webai2api/adapters/chatglm/client.py:120, webai2api/adapters/kimi/client.py:125, webai2api/adapters/qwen/client.py:77, webai2api/anthropic_adapter.py:38
  _body: 4 文件 -> webai2api/adapters/chatglm/client.py:905, webai2api/adapters/kimi/client.py:652, webai2api/adapters/openai_compat/client.py:120, webai2api/adapters/qwen/client.py:528
  _conn: 4 文件 -> webai2api/adapters/chatglm/client.py:778, webai2api/adapters/kimi/client.py:513, webai2api/adapters/qwen/client.py:412, webai2api/store.py:226
  _conv_key: 4 文件 -> webai2api/adapters/chatglm/client.py:707, webai2api/adapters/kimi/client.py:472, webai2api/adapters/qwen/client.py:362, webai2api/gateway.py:361
  _pipeline: 4 文件 -> webai2api/adapters/cantrust/client.py:39, webai2api/adapters/openai_compat/client.py:138, webai2api/adapters/recorded/client.py:295, webai2api/transport.py:111
  _session_store_path: 4 文件 -> webai2api/adapters/chatglm/config.py:123, webai2api/adapters/deepseek/pool.py:97, webai2api/adapters/kimi/config.py:85, webai2api/adapters/qwen/config.py:87
  available: 4 文件 -> webai2api/adapters/base.py:282, webai2api/adapters/deepseek/pool.py:218, webai2api/adapters/deepseek/services/browser_transport.py:63, webai2api/providers.py:458
  chat_url: 4 文件 -> webai2api/adapters/cantrust/config.py:46, webai2api/adapters/kimi/config.py:53, webai2api/adapters/openai_compat/config.py:36, webai2api/adapters/qwen/config.py:55
  cleanup_stale_sessions: 4 文件 -> webai2api/adapters/chatglm/client.py:983, webai2api/adapters/deepseek/services/deepseek_client.py:1124, webai2api/adapters/kimi/client.py:835, webai2api/adapters/qwen/client.py:585
[3b] 逐字复制函数体（AST 归一化哈希，>=8 行）: 5 组
  组 a3f4097a9957: 3 份 / 3 文件 / 19 行 -> webai2api/adapters/chatglm/client.py:748(risk_stats), webai2api/adapters/kimi/client.py:482(risk_stats), webai2api/adapters/qwen/client.py:376(risk_stats)
  组 971cfba06b90: 3 份 / 3 文件 / 11 行 -> webai2api/adapters/chatglm/client.py:120(_text_of), webai2api/adapters/kimi/client.py:125(_text_of), webai2api/adapters/qwen/client.py:77(_text_of)
  组 3411de0d339d: 2 份 / 2 文件 / 31 行 -> webai2api/adapters/kimi/client.py:727(_throttle_wait), webai2api/adapters/qwen/client.py:551(_throttle_wait)
  组 ee883f374d61: 2 份 / 2 文件 / 9 行 -> webai2api/adapters/kimi/client.py:147(_usage), webai2api/adapters/qwen/client.py:222(_usage)
  组 f152e9891cba: 2 份 / 2 文件 / 9 行 -> webai2api/adapters/kimi/config.py:64(_parse_profile), webai2api/adapters/qwen/config.py:66(_parse_profile)
```

### [4] GLOBAL STATE & LOCKS

```
[4] GLOBAL STATE & LOCKS
模块级可变容器 = 38；模块级锁 = 7；实例锁 = 31
  state webai2api/adapters/deepseek/services/tool_calling.py:77 _TOOL_PARSE_CONFIG kind=Dict mut@[92, 93]
  state webai2api/gateway.py:336 _STICKY kind=OrderedDict mut@[433, 443]
  state webai2api/model_discovery.py:27 _TRANSPORT_PROBES kind=Dict mut@[141]
  state webai2api/model_discovery.py:30 _EXTRA_SOURCES kind=Dict mut@[102]
  state webai2api/models_config.py:345 _DISCOVERERS kind=Dict mut@[349]
  state webai2api/qwen_relay.py:882 _ENSURE_LOCKS kind=Dict mut@[888]
  modlock webai2api/adapters/deepseek/services/browser_transport.py:85 _CA_LOCK kind=lock:Lock guarded=['_CA_PATH_CACHE', '_CA_LOCK']
  modlock webai2api/gateway.py:337 _STICKY_LOCK kind=lock:Lock guarded=['_STICKY', '_STICKY_LOCK', '_STICKY_TTL', '_STICKY_MAX']
  modlock webai2api/login_webview.py:28 _WEBVIEW_PROXY_LOCK kind=lock:Lock guarded=['_WEBVIEW_PROXY_LOCK']
  modlock webai2api/models_config.py:82 _lock kind=lock:RLock guarded=[]
  modlock webai2api/qwen_relay.py:883 _ENSURE_GUARD kind=lock:Lock guarded=['_ENSURE_GUARD', '_ENSURE_LOCKS']
  modlock webai2api/qwen_relay.py:1113 _GUARD_STARTED kind=lock:Event guarded=[]
  modlock webai2api/tools/registry.py:20 _lock kind=lock:RLock guarded=['BUILTIN_PROFILES']
  实例锁文件分布 top: [('webai2api/adapters/deepseek/services/deepseek_client.py', 5), ('webai2api/qwen_relay.py', 4), ('webai2api/adapters/chatglm/client.py', 3), ('webai2api/adapters/qwen/client.py', 3), ('webai2api/adapters/base.py', 2), ('webai2api/adapters/kimi/client.py', 2), ('webai2api/adapters/conv_cache.py', 1), ('webai2api/adapters/deepseek/pool.py', 1)]
  lock webai2api/adapters/base.py:60 AccountClient.self._risk_lock guarded=['self._persist_and_display_risk_locked']
  lock webai2api/adapters/base.py:216 GenericClientPool.self._lock guarded=['self._clients', 'self._sync', 'self._rr', 'self._last_sync']
  lock webai2api/adapters/chatglm/client.py:612 ChatGlmWebClient.self._lock guarded=['self._access_token', 'self._token_expire', 'self._post_json', 'ACCESS_TOKEN_TTL']
  lock webai2api/adapters/deepseek/services/deepseek_client.py:208 ConcurrentRequestQueue.self._condition guarded=['self._condition', 'self._serving_ticket', 'self._next_ticket', 'self._advance_locked']
  lock webai2api/adapters/deepseek/services/deepseek_client.py:510 DeepSeekWebClient.self._conn_lock guarded=['self._conn_busy', 'self._http_conn', 'self._http_host', 'self._http_proxy']
  lock webai2api/adapters/deepseek/services/deepseek_client.py:515 DeepSeekWebClient.self._stats_lock guarded=['self._stats']
```

### [5] IMPLICIT SUBSTITUTION

```
[5] IMPLICIT SUBSTITUTION
别名导入总数 = 41（其中风险别名 16，下划线私用别名 25）
  risky webai2api/adapters/cantrust/pool.py:8 from . import config as ct_config
  risky webai2api/adapters/chatglm/client.py:23 from ...tools import prompts as tool_prompts
  risky webai2api/adapters/deepseek/pool.py:21 from ..base import AccountClient as BaseAccountClient
  risky webai2api/adapters/deepseek/pool.py:22 from . import config as ds_config
  risky webai2api/adapters/kimi/client.py:26 from ...tools import prompts as tool_prompts
  risky webai2api/adapters/qwen/client.py:25 from ...tools import prompts as tool_prompts
  risky webai2api/app.py:16 from starlette.exceptions import HTTPException as StarletteHTTPException
  shadow webai2api/adapters/deepseek/services/browser_transport.py:56 from curl_cffi import requests as _curl_requests
  shadow webai2api/egress.py:187 import http.client as _hc
setattr/sys.modules/urlopen 重绑定 = 3 处
  patch webai2api/adapters/chatglm/client.py:769 [setattr] setattr(self, f"_stat_{name}", getattr(self, f"_stat_{name}", 0) + 1)
  patch webai2api/adapters/kimi/client.py:503 [setattr] setattr(self, f"_stat_{name}", getattr(self, f"_stat_{name}", 0) + 1)
  patch webai2api/adapters/qwen/client.py:397 [setattr] setattr(self, f"_stat_{name}", getattr(self, f"_stat_{name}", 0) + 1)
```

### [6] ERROR CLASSIFICATION SCATTER

```
[6] ERROR CLASSIFICATION SCATTER
四类标记行数: first_packet=16, switch_account=22, cooldown=61, 429_retry=29
同时含 >=2 类逻辑的文件 = 5
  webai2api/gateway.py -> 429_retry:2, cooldown:19, first_packet:15, switch_account:17
  webai2api/adapters/base.py -> cooldown:19, switch_account:1
  webai2api/adapters/deepseek/pool.py -> cooldown:11, switch_account:1
  webai2api/adapters/deepseek/services/deepseek_client.py -> 429_retry:12, cooldown:5
  webai2api/providers.py -> cooldown:5, switch_account:3
  first_packet 落点(2 文件): webai2api/gateway.py=15, webai2api/adapters/tool_bridge.py=1
  switch_account 落点(4 文件): webai2api/gateway.py=17, webai2api/providers.py=3, webai2api/adapters/base.py=1, webai2api/adapters/deepseek/pool.py=1
  cooldown 落点(6 文件): webai2api/adapters/base.py=19, webai2api/gateway.py=19, webai2api/adapters/deepseek/pool.py=11, webai2api/adapters/deepseek/services/deepseek_client.py=5, webai2api/providers.py=5, webai2api/app.py=2
  429_retry 落点(5 文件): webai2api/adapters/deepseek/services/deepseek_client.py=12, webai2api/adapters/qwen/client.py=6, webai2api/adapters/kimi/client.py=5, webai2api/adapters/chatglm/client.py=4, webai2api/gateway.py=2
```

### [7] DEPS & SIZE

```
[7] DEPS & SIZE
version=0.1.53 requires-python=>=3.12 runtime_deps=10 dev_deps=3
  deps: fastapi>=0.110, uvicorn[standard]>=0.29, websockets>=12, deepseek-pow, wasmtime, pywebview>=5, pystray>=0.19, pillow>=10, PySocks>=1.7, curl_cffi>=0.7
spec datas 字面量=3 append=2 collect_all=['<pkg>', 'curl_cffi', 'wasmtime', 'webview'] + loop=['uvicorn', 'fastapi', 'starlette', 'anyio', 'click', 'h11', 'websockets', 'pystray', 'PIL']
dist total=80.5MB internal=71.4MB exe=9.1MB
  _internal top: wasmtime=21.9MB, PIL=14.0MB, python312.dll=6.6MB, pydantic_core=5.3MB, libcrypto-3.dll=5.0MB, curl_cffi.libs=3.9MB, webview=1.5MB, sqlite3.dll=1.5MB, base_library.zip=1.3MB, unicodedata.pyd=1.1MB
sidecar zip: webai2api-sidecar-win64.zip = 36.9MB
```

---

## 11. 附：本次额外执行的验证命令（原文）

| 目的 | 命令 | 真实输出 |
|---|---|---|
| anyio 默认线程上限 | `.venv-p0/Scripts/python.exe -c "import asyncio, anyio.to_thread as t; ..."` | `anyio default thread limiter total_tokens = 40` |
| 剥 docstring 比对重复 | `.venv-p0/Scripts/python.exe -c`（ast 哈希，见 §4.2） | `_throttle_wait` 3 份 `cc82596458`；`_cached_conv` 3 份 `e61619055b`；`cleanup_stale_sessions` 3 份 `10fe8f4404` |
| 池类复制行数 | `.venv-p0/Scripts/python.exe -c`（ast 类内方法区间） | `GenericClientPool 7 方法 203-349`；`ClientPool 7 方法 169-298`；`pick` 51 vs 61 行 |
| collect_all 包体积 | `.venv-p0/Scripts/python.exe -c`（对 `_internal/<pkg>` 逐文件 sum(stat.st_size)） | wasmtime 21.86MB、PIL 13.96MB、pydantic_core 5.29MB、curl_cffi.libs 3.92MB…；13 包 44.96MB / 含 pydantic_core 50.25MB / internal 71.38MB |

未运行项（明确声明）：
- 并发压测 / 线程峰值 / SQLite 锁等待：需起常驻服务，本任务约束为不起常驻服务。
- 线上接口抓包回放：本任务约束只做离线录包与静态分析，本次未发任何线上请求。