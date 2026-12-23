# 00 · 唯一入口审计（P0 交付）

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

> 合并对象：`00-audit-backend.md`（599 行）与 `00-audit-frontend-plugin.md`（748 行）。
> 本文只做 **合并 / 去重 / 排序 / 冲突标注**：不新增任何未见于原始文档的结论，数字一律沿用原审计并标出处。
> 冲突不在本文裁决，集中列在 **附录 A**，由人拍板。
> 仓库：`.`　审计日：2026-12-19　口径：只读源码与打包产物，未起 8800/8801，未发线上请求。

---

## 0. 读法与口径

### 0.1 覆盖与边界

| 端 | 覆盖对象 | 原始审计 |
|---|---|---|
| 端 A 内核 | `webai2api/**/*.py` 78 个 + `run.py`，共 79 文件 29,751 行；`dist/`、`dist-sidecar/` 打包产物 | `00-audit-backend.md:19-24` |
| 端 B 面板 | `webai2api/web/index.html` 3,390 + `app.css` 1,145 + `hyalite.js` 809 | `00-audit-frontend-plugin.md:3-7` |
| 插件 | `plugin/index.mjs` 680 + `plugin/src/{http,providers,sidecar}.mjs` 572 | 同上 |

边界（两份审计共同声明，本文沿用）：

- 端 A 只做静态调用点统计，**未做**并发压测、线程峰值、SQLite 锁等待（需起常驻服务）；未对上游录真实包（`00-audit-backend.md:598-600`）。
- 端 B 未做浏览器/WebView2 渲染验收，`hyalite.supported()` 在 WebView2 的真实返回值未测，Svelte / openapi-typescript / esbuild / zod 均未实跑（`00-audit-frontend-plugin.md:742-748`）。
- 本文**未重跑**任何一项原审计的脚本或测试；引用到的运行结果均为原文档自述，见 §0.4。

### 0.2 数字来源

| 来源 | 用途 | 复跑情况 |
|---|---|---|
| `docs/refactor/tools/audit_metrics.py` → `audit_metrics.out.txt` | A 端 7 项债务的全部计数 | 未由本文复跑（`00-audit-backend.md:11-20` 给命令与首行输出） |
| `docs/refactor/tools/{scan_frontend,dom_map,scan_api2}.mjs`、`fns.json`、`acc.json` | B 端结构、DOM、事件、接口计数 | 未由本文复跑（`00-audit-frontend-plugin.md:628-734` 给命令与输出） |
| `docs/refactor/openapi.json` | 路径/operation/schema 计数 | **本文实跑**，见 §0.4 第 3 行 |

### 0.3 去重记录（两份原始审计的重叠点及合并方式）

| 重复点 | 原文位置 | 本文合并为 |
|---|---|---|
| 线程池调用点最终都撞同一把 DB 锁 | 后端 §2.2（`00-audit-backend.md:102`）与 §5.2（`:247`）讲了两遍 | A-01 只留并发事实，锁的结论归 A-04，交叉引用 |
| 面板「已无密码 / 登录分支是死路径」 | 前端 §1.1 区 1（`:47` 的接口列）与 §3.1 #2（`:226`）、§3.2 末段（`:242`）三处 | B-05 一条，三处证据并列 |
| 面板 79 个 `run_in_threadpool` 跳转的代价 | 后端 §2.1（`:50`）与 §2.2（`:102`） | A-01 保留计数，延迟结论放 B-04 |
| `_conv_key` 的「网关一份 + 适配器三份」 | 后端 §4.1（`:168`）、§4 改法 2（`:207`）与契约 §4.4（`01-contract.md:391-401`） | A-03 只列重复事实；「是否统一」进附录 A 的 X5 |
| 插件测试 68 用例 | 前端 §0（`:27`）、§8.3（`:619`）、§9.4（`:693-704`） | P-06 一条 |
| 工具脚本清单 | 后端 §0（`:11`）与前端 §9.6（`:723-734`） | 全部移入 `README.md` 目录索引，本文不重复列 |
| 未运行项 | 后端 §10（`:598-600`）、前端 §10（`:742-748`） | 附录 B 一张表 |

### 0.4 校验状态台账

| # | 校验 | 结果 | 出处 | 本文是否复跑 |
|---|---|---|---|---|
| 1 | P0 产物存在性 | `exit 0`，缺失：无 | 任务书给定的校验结果 | 否 |
| 2 | `openapi.json` 解析 + paths 计数 | `paths: 54 schemas: 2`，**`exit 4`** | 任务书给定；闸门本体 `p0-pipeline.dwf.ts:372-374`（`sys.exit(0 if len(paths)>=60 else 4)`） | 否（但本文独立读了该 JSON，见第 3 行） |
| 3 | 同上，独立复核 | `paths=54 operations=59 schemas=['HTTPValidationError','ValidationError']`；`/admin/api` paths=38、ops=42 | **本文实跑**：`.venv-p0/Scripts/python.exe -I -c "import json;d=json.load(open('docs/refactor/openapi.json',encoding='utf-8'));ops=sum(1 for p in d['paths'].values() for m in p if m in ('get','post','put','delete','patch'));print(len(d['paths']),ops,sorted(d['components']['schemas']))"` → `54 59 ['HTTPValidationError', 'ValidationError']` | **是** |
| 4 | 全量测试 | `exit 0`（`pytest tests -q --maxfail=3`，闸门 `p0-pipeline.dwf.ts:384`） | 任务书给定 | 否 |
| 5 | 路由表 ↔ 运行时 | `PASS`，双向差集为空，60 行 | `02-routes.md:262-270` | 否 |
| 6 | 03 golden 自检 | 13/13 回放、两次录制逐字节一致、`SELFCHECK GREEN` | `03-golden-openai.md:257-296` | 否 |
| 7 | 04 golden 自检 | 12/12、157 项断言、整链路重录一致、反向验证通过 | `04-golden-anthropic.md:315-365` | 否 |
| 8 | openapi-typescript 生成 | 54 paths / 58 处 `"application/json": unknown` / `tsc` 通过 | `05-openapi.md:220-236` | 否 |

> 第 2 行与第 3 行的关系：闸门按 `paths>=60` 判，实际 54。两者不是同一口径——60 是路由条目数（含 1 条静态 MOUNT），54 是折叠掉同路径多方法后的 path 数（59 operation − 5 组同路径多方法 = 54；60 − 1 MOUNT = 59）。换算逐项可对上，但「闸门阈值该不该改」属裁决事项，见附录 A 的 X8。第 3 行命令必须带 `encoding='utf-8'`：本机默认 GBK，省略会 `UnicodeDecodeError: 'gbk' codec can't decode byte 0x82 in position 1245`（2026-12-19 实测）。

### 0.5 编号与严重度

- `A-xx` 端 A 内核，`B-xx` 端 B 面板，`P-xx` 插件；附录 A 用 `X1–X12`。
- 严重度沿用原审计：**高 / 中**；`A-09`、`B-0x` 中未在原审计标级的，标「未标级」，不给新级别。

---

## 1. 端 A 内核

### A-01 同步阻塞：线程池是唯一并发模型（严重度 高）

**事实**

| 指标 | 数值 | 出处 |
|---|---|---|
| `run_in_threadpool(...)` 调用点 | **116**，4 文件：`admin_api.py` 79 / `internal_api.py` 21 / `gateway.py` 10 / `system_api.py` 6 | `00-audit-backend.md:49-53` |
| `adapters/` 下 async 函数 | **0**（sync 606 / async 0） | `:55`、`:64` |
| 裸 `threading.Thread(...)` | 13 处，请求路径 2 处：`gateway.py:799`、`gateway.py:909` | `:59` |
| anyio 默认线程上限 | `total_tokens = 40` | `:97-100` |

**请求路径实际发生了什么**（原审计逐行给出）：

- 非流式 `gateway.py:632` `await run_in_threadpool(ac.client.chat_completion, payload)`，而 `chat_completion` 是同步方法，内部 `http.client` + `urllib.request`，还夹着 1.5–3.0s 的真实 `time.sleep` 抖动（`00-audit-backend.md:69-75`）。
- 流式 `gateway.py:1071` 首包探测在 worker 内阻塞消费生成器（最长 200 帧 / 600 心跳），前缀拿到后剩余流交给裸线程 `gateway.py:799`；客户端断开再起一条线程写库 `gateway.py:909-911`（`:77-93`）。
- 线程账：流式只在首包探测期占 1 个 worker（`gateway.py:1071-1077`，前缀到手即释放），其后由 1 个裸线程续流（`gateway.py:799`）；非流式则整个上游往返占 1 个 worker（`gateway.py:632`）。因此 **40 条同时处于首包探测的流式请求（或 40 条非流式请求）才排满 worker 池**；健康流稳态不占 worker，裸线程无上限（`00-audit-backend.md:95-102`）。

**原审计给的改法**（Rust 侧）：上游 IO 全异步、首包探测改 `tokio::time::timeout` + `StreamExt::next()`、`CancellationToken` 替代 `threading.Event`（`:104-111`）。

> 与 A-04 的关系：116 个调用点里绝大部分最终落到同一把 `RLock`，并发瓶颈是「40 worker × 1 锁」叠加，不是单一因素（`:247`）。

### A-02 巨型函数：15 个 >200 行，最大自有逻辑 502 行（严重度 高）

- 79 文件 AST 统计：**1,119 个函数**，>100 行 34 个，>200 行 15 个，>300 行 10 个（`00-audit-backend.md:117`）。
- 前 15 名表见 `:121-137`；按「自有行数」重排前 8：`generate` 502、`_chat_completion_loop` 385、`_stream_via_relay` 323、`_stream_events` 307 / 297、`stream_chat_completion` 290、`_chat_core` 286、`stream_chat_completion` 267（`:139`）。
- 口径提醒（原审计自己点明）：`create_admin_router` 1,163 行里自有逻辑仅 100 行，`stream_chat_completion` 716 行里自有仅 22 行，真正的大块在嵌套生成器（`:139`）。
- 代价：这些函数**没有可注入的接缝**，现有测试只能整段 mock（`:139`）。

### A-03 跨文件重复：45 个业务方法名跨 ≥3 文件（严重度 高）

| 形态 | 结果 | 出处 |
|---|---|---|
| 同名跨 ≥3 文件 | 46 个（`__init__` 覆盖 33 文件；业务方法 **45** 个） | `00-audit-backend.md:153` |
| `chat_completion` / `stream_chat_completion` | 各 **7** 文件 | `:161-162` |
| `cleanup_stale_sessions` | 4 文件 | `:169` |
| `_throttle_wait` / `_forced_retry` | 各 3 文件 | `:173-174` |
| AST 归一化后**逐字相同**的函数体 | **5 组**（`risk_stats`×3、`_text_of`×3、`_throttle_wait`×2、`_usage`×2、`_parse_profile`×2） | `:184-191` |
| 剥 docstring 后再比 | `_throttle_wait` 三份同 SHA1、`_cached_conv` 三份同、`cleanup_stale_sessions` 三份同、`_conv_key` Kimi≡Qwen | `:196-201` |
| 整类复制 | `GenericClientPool`（7 方法/147 行）在 `deepseek/pool.py` 有副本，`pick` 已从 51 行漂到 61 行 | `:180` |

适配器清单侧的同口径结论：七个适配器是「三份引擎 + 四个壳」，`_throttle_wait` / `_cached_conv` 三份逐字相同、`_conv_key` Kimi≡Qwen（`checklist/02-adapters.md:30-33`、`:89-92`、`:125-131`）。

> 注意：这里说的 `_conv_key` 只是**适配器侧**那三份。网关 `gateway.py:361` 另有一套指纹，规则相反，见附录 A 的 X5。

### A-04 全局可变状态与锁：38 容器 + 7 模块锁 + 31 实例锁，1 把 DB 锁串行全部写（严重度 高）

- 计数：模块级可变容器 **38**、模块级锁 **7**、实例锁 **31**（`00-audit-backend.md:216-217`）。
- 模块级缓存样例：`_STICKY`（`gateway.py:336`，2000 条 / 6h）、`_ENSURE_LOCKS`（`qwen_relay.py:882`，**按账号无限增长**）、`_CA_PATH_CACHE`、`models_config._cached`、`tools/registry._cached`、`_TOOL_PARSE_CONFIG`（`:221-230`）。
- **关键瓶颈**：`store.py:226-269` 用**一条** `sqlite3.Connection` + **一把** `RLock` 串行全部读写，每次 `_conn()` 都 `commit()`；`timeout=15`（`store.py:240`）——持锁方一慢，面板接口与记账一起等（`:247`）。
- 无锁竞争点：`base.py:51-53` 的 `cooldown_until` / `rate_hits` / `_rate_last` 在 `mark_bad` 与 `healthy` 之间跨线程读改写，限流翻倍计数会丢更新（`:249`）。

**原审计改法**：不设全局 `_STICKY`/`_ENSURE_LOCKS`，改 `DashMap`/`moka`；SQLite 用 `sqlx` 连接池（WAL + `busy_timeout`），删 `_db_lock`；账号状态用 `AtomicI64`/`AtomicU32` 或 `Mutex<AccountState>`；配置改 `OnceCell` + `RwLock`（`:253-256`）。

### A-05 隐式替换：别名、影子实现、动态属性（严重度 中）

- 41 处 `import … as`（16 处改名、25 处下划线私用）、3 处 `setattr`、0 处 `sys.modules` 改写（`00-audit-backend.md:264`）。
- 最要紧的一处：`browser_transport.py:56` `from curl_cffi import requests as _curl_requests`；调用方 `deepseek_client.py:671` 失败返回 `None` → `_urlopen`（`:726`）静默回退 `http.client`，**一次请求可能走两条不同 TLS 栈**，且回退不进指标（`:268-281`）。
- 第二处：`egress.py:76-82` 动态注入 `ProxyHandler`，`:187` 在 `patch_conn` 内改写连接（`:279`）。
- 3 处 `setattr(self, f"_stat_{name}", …)`（`chatglm/client.py:769`、`kimi/client.py:503`、`qwen/client.py:397`），计数器名是运行期字符串，类型系统失效（`:285-291`）。
- 改名导入里最坑的：`AccountClient as BaseAccountClient` + 同名 `class AccountClient` 覆盖（`deepseek/pool.py:21`、`:155`），读名字看不出哪层生效（`:295-302`）。

### A-06 错误分类散落：同一套语义写了 4 遍（严重度 高）

- 四类标记行数：`first_packet=16, switch_account=22, cooldown=61, 429_retry=29`；同时含 ≥2 类逻辑的文件 5 个（`00-audit-backend.md:319-331`）。
- 换号策略有三套：`gateway._chat_core`、`providers.pick`、`deepseek/pool.pick`，再加 `base.pick` 的 45s 放宽（`:341-343`）。
- 冷却标记有三层：`base.mark_bad` + `_is_rate_limited`（60→300s 翻倍）、`deepseek/pool` 封禁 7 天并**再写一份逐字相同的 `_is_rate_limited`**、`gateway._classify_error` 又维护一份同 8 个封禁词的词表（`:345-349`）。
- 结论句：**「429 该冷却多久」有 4 套答案**——`base.py` 60→300s、`deepseek` 15s 重试 3 次、`gateway` 分类后 600s/默认 300s、`deepseek/pool` 封禁 7 天（`:351`）。

### A-07 依赖与体积：10 个依赖换 80.5MB 目录 + 36.9MB zip（严重度 中）

- `pyproject.toml:10-21`（`dependencies` 块），运行时依赖 **10** 个，dev 3 个（`00-audit-backend.md:368-375`）。
- `dist/webai2api` 总计 **80.5MB**（exe 9.1MB + `_internal` 71.4MB）；`_internal` 里 `wasmtime` 21.9MB（30.6%）、`PIL` 14.0MB、`python312.dll` 6.6MB、`pydantic_core` 5.3MB、`libcrypto-3.dll` 5.0MB、`curl_cffi.libs` 3.9MB（`:381-391`）。
- `collect_all` 覆盖的 13 个包 = 44.96MB = 63.0%；连同 `pydantic_core` 共 50.25MB = 70.4%（`:393-395`）。
- 旁证：`wasmtime` + `PIL` 两项合计 35.82MB = `_internal` 的 50.2%（`:395`）。

### A-08 面规模（供排期用，未标级）

79 文件 29,751 行；`adapters/` 里 sync 606 / async 0，`webai2api` 本体 sync 384 / async 71（`00-audit-backend.md:19`、`:64`）。这条本身不是债务，但它解释了为什么 A-01/A-03 的改动量大。

### A-09 契约面与测试网的空白（严重度 高，跨产物核对）

> 这一节不是新审计，是把 `01-contract.md`、`checklist/*` 里「有行为、无断言」的部分合并到一处，避免 P1 以为「测试全绿 = 行为都被钉住了」。

| 空白 | 数字 | 出处 |
|---|---|---|
| 网关行为条目 | **93** 条，有测试 56 条，**无覆盖 37 条（覆盖率 60.2%）** | `checklist/01-gateway.md:29-36`、`:269-273` |
| 无覆盖的典型项 | `MAX_ACCOUNT_TRIES`、粘性 TTL/LRU、`x-account-id` 绕过粘性、content 不换号、客户端断开记账、`first_token_ms` 分计时、Anthropic 流断开 `aclose()` | `checklist/01-gateway.md:275-313` |
| 契约断言 | 20 条；**A17（`_conv_key` 四条性质）/ A18（粘性与 TTL）整体未运行**；A5 的 413、A7 的平台停用、A20 的「error 后无 stop」为子项未运行 | `01-contract.md:714-733` |
| 工具/系统面 | 78 条，**53 条有可执行证据**，其余 25 条为静态核对或部分覆盖 | `checklist/03-tools-system.md:743` |
| 适配器测试 | 33 文件 /**317 passed**，未跑其余 72 文件（`tests/` 共 105 个 `.py`） | `checklist/02-adapters.md:121`、`:842-843` |

---

## 2. 端 B 面板

### B-01 规模与结构（未标级）

| 指标 | 实测 | 出处 |
|---|---|---|
| 内联 JS | **2,536 行**（`<script>` 845–3382） | `00-audit-frontend-plugin.md:16` |
| 内联函数 | **237**（`function` 182 + 箭头 55；唯一名 225） | `:17` |
| `fetch(` | **6**（870/889/902/908/1404/2927） | `:18` |
| `api()` 调用点 | **40**（POST 26 / GET 8 / PUT 4 / DELETE 2），唯一端点 **25** | `:19` |
| DOM `id=` | **198** | `:21` |
| 事件监听 | 17（12 全局 + 5 元素级） | `:22` |
| 定时器 | `setInterval` 1（3375）、`setTimeout` 7、`rAF` 5、`EventSource/WebSocket` 0 | `:23` |
| 内联事件属性 | markup 里 94 `onclick` / 11 `onchange` / 1 `oninput` / 1 `onkeydown`；JS 拼串里 29/6/1 | `:201` |

九个功能区的行号范围、DOM、接口表见 `:45-56`；函数级明细见 `:58-136`（本文不整表搬运）。

### B-02 全局状态与 `window` 双向耦合（未标级，迁移高危）

- 模块级变量全部平铺在内联脚本顶层（含 IIFE 闭包，逐条见 `00-audit-frontend-plugin.md:144-176`），例如 `TOKEN`、`LAST_STATE`、`RANGE*`、`MODEL_CFG`、`CHECKING_ALL`、`_POLL_TIMER`。
- `window.*` 写入 **11** 处；其中 `window.__setLimits`/`__setSnippet` 被 `refresh()`（1400/1403）跨区调用，`window.rebuildOcSel` 被 `renderKeys`（2250）调用——这是「内联脚本两段耦合」的实证：IIFE 内函数只能靠 window 暴露给前面的渲染函数（`:214-215`）。
- 存储键 6 个：`wapi_token`、`ui.seg.*`、`ui.seg.customRange`、`wapi_alert_gone`、`wapi_disclaimer_agreed`、`wapi_theme`（`:212-213`）。

### B-03 事件、轮询与流（未标级）

- 轮询只有一条：`setInterval(…, 15000)`（3375–3380），三重闸门：`document.hidden`、`#mainView` 隐藏、`body.modal-open`（`:205`）。
- 一次性 timeout 7 处（852/911/2575/2662/2818/2934/3136）、rAF 5 处（953/962/1164/1592/3370）（`:206-207`）。
- **面板是纯轮询**：`grep "WebSocket|EventSource|text/event-stream|ReadableStream" index.html` 无输出（`:208`）。

### B-04 API 收口缺陷（未标级，但直接决定迁移成本）

| # | 缺陷 | 证据 |
|---|---|---|
| 1 | `api()` **不收口 `j.ok`**，业务失败由调用方各自 `apiOk` 决定 | `00-audit-frontend-plugin.md:225`（表第 1 行）、`:68-70` |
| 2 | 6 处 `fetch` 里有 4 处整段 `try{…}catch(e){}` 吞异常（889/908/1404 等） | `:226-230` |
| 3 | `loadRisk` **未包 try/catch**，`api()` 抛错会成为未处理 rejection | `:117` |
| 4 | `GET /v1/models` 用启用中 Key 的明文作 Bearer，且**不查 `r.ok`**，只 `if(j&&j.data)` | `:229` |
| 5 | 面板不代发对话；`/v1/messages` 与 `/internal/*` 在面板里零调用 | `02-routes.md:192-195` |

### B-05 登录残留：面板已无密码，登录分支只在 401 兜底（未标级）

三处证据合并：

- 区 1 的接口列把 `/login/mode`、`/login`、`/logout` 列为「登录残留」（`00-audit-frontend-plugin.md:47`）。
- `GET /admin/api/login/mode` 整段 `try{…}catch(e){}` 静默吞；原文注明「面板已无密码（`admin_api.py:145`），属死路径」（`:226`）。
- 启动直接 `api('/state')` 成功即进主界面（3373–3374），登录分支只在 401 时兜底（`:242`）。

> 与后端/清单的说法不一致：`02-routes.md:98` 把 `/admin/api/login` 列为带 8 次/300s 限速的活端点，`checklist/03-tools-system.md:700` 描述其校验 `admin_password` 并签发 12h token。→ 附录 A 的 X6。

### B-06 重渲的隐式契约：迁移最容易回归的三条（未标级，但迁移必看）

| 机制 | 现状 | 迁移风险 | 证据 |
|---|---|---|---|
| `tb.dataset.sig` 签名比对 | 行级重渲前比对签名，是 15s 轮询**不闪的唯一机制** | Svelte keyed `{#each}` 会让它「自动消失」，但它顺带解决的「悬停态每轮闪掉」「no-anim 首轮动画抑制」必须显式重建 | `00-audit-frontend-plugin.md:132`、`:325` |
| 打开中的 `⋯` 行菜单 | 重渲前 `closeRowMenus()` + 回填打开态 | 不保留则轮询每 15s 把用户正用的菜单关掉 | `:114`、`:419` |
| 首轮动画只播一次 | `provList` 首轮动画、`no-anim` | 需 `{#key sig}` 或 `@starting-style` 重新表达 | `:325` |

### B-07 玻璃、首屏与 WebView2 约束（未标级，属「不能改坏」的清单）

- 玻璃三条缺一不可：CSS 侧 `backdrop-filter: var(--hyalite, …)`（`app.css:149-152`、`:227-230`、`:682-684`、`:859-860`）；JS 侧 `Hyalite.watch(document.body,'.hyalite',…)`（`index.html:3166-3171`）；能力门 `supported()` 要求 CSS 支持 `url(#…)` **且** Chromium，不支持时什么都不写、CSS 兜底（`hyalite.js:790-803`）（`00-audit-frontend-plugin.md:429-433`）。
- 首屏：9–26 行主题 IIFE 必须同步、不得改 `type="module"`；`app.css` 必须在 body 渲染前到；`segSlide` 依赖 `document.fonts.ready`（`:450-453`）。
- **面板当前不由 WebView2 承载**：`run.py:364-367` 用 `webbrowser.open`；WebView2 只用于登录窗与千问中继。但 UI 约束照 WebView2 写（`app.css:417`、`:617` 两条注释）（`:458`）。
- 具体风险：`hyalite.supported()` 的 UA 嗅探可能把 WebView2 判成不支持（`vendor` 空串）→ 静默降级；`.modal` 用 `blur(40px)`，`.modal-bg` 刻意不模糊；`.tabs-bar` 是 `sticky`，外壳不许加 `overflow` 裁剪（`:462-466`）。

### B-08 迁移前提：契约产不出实体类型（严重度 高，跨产物）

`docs/refactor/openapi.json` 是 OpenAPI 3.1.0 / `webai2api` 0.1.53，`components.schemas` 只有 `HTTPValidationError` / `ValidationError`，59 个 operation 全缺 `response_model`，`requestBody` 为 0；`/admin/api/state`、`/admin/api/keys`、`/admin/api/settings`、`/v1/models` 的 200 schema 都是 `{}`（`00-audit-frontend-plugin.md:250`，原话引自 `05-openapi.md:24`）。

→ 落点：`openapi-typescript` 只锁「路径 + 方法 + query 名」；实体类型手写 zod 并做运行时校验（`00-audit-frontend-plugin.md:252`，字段依据在 `:376-410`）。本文实跑复核 `schemas=2`、`paths=54`、`operations=59`（§0.4 第 3 行）。

---

## 3. 插件

### P-01 宿主 ↔ sidecar 的链路事实（22 步压缩为 8 条）

原始 22 步见 `00-audit-frontend-plugin.md:477-499`；决定架构的只有 8 条：

| # | 事实 | 证据 |
|---|---|---|
| 1 | 实例键 `[directory, baseUrl, port].join('|')`，模块级 `sharedSidecars` 并发只起一个，失败删键可重试 | `:477`（`index.mjs:31-41`、`:70-74`） |
| 2 | 同时给 `baseUrl` + `token` 则**不 spawn**，直接返回固定外部实例 | `:478`（`index.mjs:77-84`） |
| 3 | 端口**无扫描**，默认 18321，只做 `1..65535` 范围校验；占用即等 15s 超时并报「端口可能被其它实例占用」 | `:481`（`sidecar.mjs:223-227`、`:305-307`） |
| 4 | token 生命周期：显式 `options.token` → 读文件 → `randomUUID()` 写入 `mode:0o600`（Windows 上不生效） | `:483`（`sidecar.mjs:233-242`） |
| 5 | 存活判定 `isUsableSidecar` = `/health` 200 且 `version` 是字符串 **且** `/internal/accounts` 带 Bearer 返回 `ok===true`；只看 `/health` 会误判「别人占了端口」 | `:484`（`sidecar.mjs:194-211`） |
| 6 | Node 分支 `spawn(..., {detached:true})` + `stderr.unref()` + `child.unref()` → **宿主退出后 sidecar 继续活**，这是「孤儿可被下次复用」的前提 | `:491`（`sidecar.mjs:269-281`） |
| 7 | 健康等待 15s / 250ms 一次；超时 `kill()` + `owned.delete(port)`，错误串拼 stderr 尾巴 | `:493-494`（`sidecar.mjs:220-221`、`:293-307`） |
| 8 | 握手在 `auth.loader` 内：解析 `model` 判平台、固定账号、连接拒绝重试一次、Kimi/Qwen 429/5xx 降级链；`usage` 失败顺手 `resetSidecar()` | `:496-498`（`index.mjs:449-603`） |

其余值得记住的两条：请求期掉线只在「连接明确未建立」时重试一次（模糊断线可能已触发生成，不能重放，`index.mjs:531-539`）；账号对账每 60s 最多一轮，读 `plugin-auth.json`，10 分钟内新建的跳过（`:499`、`index.mjs:128-193`）。

### P-02 生命周期 6 个缺口（严重度 中高，按原审计排序）

| # | 缺口 | 证据 | 后果 |
|---|---|---|---|
| L1 | pid 文件**生产代码只写不读** | 写 `sidecar.mjs:288`；读取只出现在测试 `plugin/test/sidecar.test.mjs:397-400` | 崩溃后留陈旧 pid，运行时无法探活/清理 |
| L2 | 退出只 `kill()`，无 SIGKILL 升级、不 `waitpid` | `:169-175`、`:300-302` | `child.kill()` 抛错被吞，失败无感知 |
| L3 | SIGINT/SIGTERM 处理器直接 `process.exit(0)` | `:178-183` | 宿主想自己决定退出码时被强行终止 |
| L4 | `owned` 以 **port 为键** | `:161`、`:289` | 同端口重复 spawn 覆盖句柄，旧子进程失去追踪 |
| L5 | 固定 `baseUrl+token` 模式下 `resetSidecar` 永远返回同一死实例 | `index.mjs:77-84` + `:99` | 外部实例崩了，重试仍打同一 URL |
| L6 | 无端口占用扫描/无自动换端口 | `sidecar.mjs:223-227`、`:305-307` | 18321 被占只能报错，用户手改 port |

（出处：`00-audit-frontend-plugin.md:503-512`。）

### P-03 sidecar 下载：7 项校验全缺（严重度 高，供应链面）

| # | 缺失 | 证据 |
|---|---|---|
| 1 | **无 SHA-256**（全文件无 `createHash`/`sha256`/`digest`） | `00-audit-frontend-plugin.md:537` |
| 2 | 无长度/大小校验（不比对 `Content-Length`，不查 `statSync(zipPath).size`） | `:538` |
| 3 | 无签名校验（Windows 侧无 Authenticode，仓库有 `CODE_SIGNING.md` 但下载路径不用） | `:539` |
| 4 | 无版本自检（不跑 `--version` 确认拿到的是 `SIDECAR_RELEASE`） | `:540` |
| 5 | 缓存信任：`existsSync(exe)` 直接复用，被替换/半截也当真 | `:541`（`sidecar.mjs:83`） |
| 6 | zip 路径未过滤（`tar -xf` 前不查 `..`/绝对路径） | `:542` |
| 7 | 重定向未限主机（`curl -L` 跟随任意重定向） | `:543`（`sidecar.mjs:44`） |

### P-04 sha256 的精确落点（可直接照做）

- 主校验点：`sidecar.mjs:97` 与 `:98` 之间（`downloadTo` 返回后、`PK` 魔数检查前），此时可疑字节全在 `.part` 里、尚未发布（`00-audit-frontend-plugin.md:547`）。
- 三处配套：常量表放 `SIDECAR_RELEASE`（`:10-11`）旁；缓存复用点 `:83` 之前比对 `<cacheDir>/.sha256` 标记，`:117` 发布后立刻写标记；下载兜底 `:62-67` 改流式落盘并随流算 sha256（`:570-574`）。

### P-05 TS 化：两个实测坑 + 一个无效代码

- `node --test plugin/test/`（根 `package.json` 的 `test` 脚本）在 Node 24.19.0 上直接失败：`MODULE_NOT_FOUND … requireStack: []`，`tests 1 / pass 0 / fail 1`；必须用 glob `"plugin/test/*.test.mjs"`（`00-audit-frontend-plugin.md:619-620`、`:708-711`）。
- Node 24 原生类型剥离可用：`node ts_strip_probe.ts` → `ts-strip ok: 18321`（`:717-720`）；代价是把 `engines.node` 从 `>=18` 提到 `>=22.18`/`>=24`，**这是唯一的破坏性变更**，要先跟宿主 Magpie 的 Node 版本对齐（`:622`）。
- token 文件 `mode:0o600` 在 Windows 上不生效（NTFS ACL 不变），属「写了但没用」的代码（`:512`）。

### P-06 规模与测试（未标级）

- 代码 680 + 44 + 210 + 318 = 1,252 行（`00-audit-frontend-plugin.md:5-6`）；导出符号 18（`index.mjs` 2 + `providers` 12 + `sidecar` 3 + `http` 1，`:26`、`:684-690`）。
- `node --test "plugin/test/*.test.mjs"` → **68 pass / 0 fail**（`:693-704`）；原文点名覆盖：`WEBAI2API_BIN` 决定启动命令、内置 bin 优先于下载、CRC 损坏 zip 不留缓存、stderr 管道不阻止退出且回收子进程、host checker 拒绝已退役 per-platform hook（`:624`、`:694-703`）。
- esbuild 打包的隐藏坑：`sidecar.mjs:13-14` 用 `fileURLToPath(import.meta.url)` + `..` 推 `bin/`；`src/` 与 `dist/` 两处「恰好都对」，输出改 `dist/cjs/index.js` 就会指错目录（`:614`）。

---

## 4. 十条最该先改的

排序依据：① 原审计给的严重度；② 是否**阻塞其它改动**（地基先动）；③ 改动是否**已被契约/golden 钉死**（可验收）。不是按「听起来最严重」排。

| # | 动作 | 端 | 证据 | 依赖 | 今天能开工 |
|---|---|---|---|---|---|
| 1 | 存储层换 `sqlx::SqlitePool`（WAL + `busy_timeout` + `BEGIN IMMEDIATE` 短事务），删 `_db_lock` 与单连接 | A | `store.py:114`、`:226-269`；116 个线程池调用点最终落到此锁 `00-audit-backend.md:247` | 无 | ✅ |
| 2 | 单一 `Failure` 枚举 + 一张关键词表 + `CooldownPolicy` trait，先删 `_is_rate_limited` 的两份逐字副本 | A | 4 套 429 答案 `00-audit-backend.md:351`；两份逐字相同 `:348` | 无（契约 §5.1 已给全表 `01-contract.md:480-497`；X3 已勘误消除：5 为总次数） | ✅ |
| 3 | 上游 IO 全异步、流式请求 0 线程、`CancellationToken` 替代 `_producer` 线程 | A | 116 调用点 / adapters async=0 / anyio=40 / `gateway.py:799`、`:909`（`00-audit-backend.md:49-102`） | 1、2 | ⛔ 依赖 1/2 |
| 4 | 先合「零语义风险」的三份逐字复制：`_throttle_wait`、`_cached_conv`、`_conv_key`(Kimi≡Qwen) | A | `checklist/02-adapters.md:30-33`、`:89-92`；`00-audit-backend.md:196-201`；抽取顺序建议 `checklist/02-adapters.md:823-832` | 无（只动适配器侧，不碰网关指纹） | ✅（网关 `_conv_key` 不在本条范围，见 X5） |
| 5 | 巨型函数切三段（`encode_request` / `SseFramer` / `classify`），先切 `generate` 502 行与 `_chat_completion_loop` 385 行 | A | `00-audit-backend.md:125-139`；改法 `:143-145` | 2、3（切分点由分类与流式边界决定） | ⛔ 依赖 2/3 |
| 6 | 收口无界全局状态：`_ENSURE_LOCKS` 按账号无限增长、`_STICKY` 不落库、`_TOOL_PARSE_CONFIG` 可变全局 | A | `qwen_relay.py:882`、`gateway.py:336`、`tool_calling.py:77`（`00-audit-backend.md:221-230`） | 1 | ✅ |
| 7 | 面板 API 层收口：`okOrThrow` + 每端点 zod schema；`openapi-typescript` 只锁路径 | B | 契约 0 实体 schema `00-audit-frontend-plugin.md:250`；字段清单 `:376-410`；`api()` 不收口 ok `:225` | 无（可并行） | ✅ |
| 8 | 面板把「防闪 / 悬停 / 行菜单保持 / 首轮动画」从隐式机制改成显式契约 | B | `:132`、`:325`、`:419` | 7（同一批组件） | ⛔ 依赖 7 |
| 9 | sidecar 加 sha256 + 缓存标记 + 长度/版本校验 | 插件 | 7 项缺失 `:537-543`；落点 `:547-575` | 无 | ✅ |
| 10 | 插件生命周期 6 缺口一次修（pid 读回、kill 升级、SIGINT 不 exit、`owned` 键改 pid） | 插件 | L1–L6 `:503-512` | 无（与 9 同文件，可同批） | ✅ |

**为什么是这十条而不是别的**：

- 1、3 是并发地基——`anyio=40` + 一把 DB 锁意味着现在任何「异步化」都只是把排队换个位置（`00-audit-backend.md:95-102`、`:247`）。
- 2、4 是「行为随实现漂移」的直接来源，且契约已经把正确形状写死（`01-contract.md:480-497`），改动可以被 golden/探针验收。
- 5 排在 2、3 之后：没有稳定的 `Failure` 与流式边界，拆出来的三段仍然会各自长回去。
- 7、8 是面板迁移的唯一顺序（先类型后组件），`00-audit-frontend-plugin.md:413-421` 的迁移顺序也是这个依赖。
- 9、10 与 A/B 两端完全解耦，是「今天不动内核也能交付」的两项。

---

## 附录 A · 冲突台账（12 条；X1–X3 已由勘误消除，9 条待裁决）

> 只列冲突双方出处，不下结论。类型：**实质** = 同一行为两种描述；**口径** = 数字/阈值/范围口径不同；**待定** = 文档自己标了「由人拍板」；**已消除** = 复核时按源码判定一方为笔误或表述不全并已改，不需裁决。

| # | 冲突 | A 方出处 | B 方出处 | 类型 | 影响面 |
|---|---|---|---|---|---|
| X1 | **已消除**：`/v1/models` 条目**是否含 `created`** | `01-contract.md:148`：「**无 `created` 字段**、无分页」；`02-routes.md:70` 响应形状只写 `{"id":...}` | 05 原写 `ModelCard{id, object, created, owned_by}`（`gateway.py:477`）系笔误：条目由 `providers.py:370-386` 生成，只有 `id/object/owned_by/capabilities/limit` + meta 可选键，`gateway.py:477` 仅原样返回 catalog；`05-openapi.md:159` 已改 | 已消除 | P1 字段级 golden、前端类型 |
| X2 | **已消除**：`/v1/models` 的**数据源** | `01-contract.md:143-144`：条目来自 `ProviderRegistry.model_catalog`（`providers.py:321-367`），只列有可用账号的平台 | 04 原写「清单来自 models.json」不完整：`_all_provider_models()` = `models_config.all_models()`（`data/models.json`）∪ `PROVIDER_MODELS`（`providers.py:205-216`），`model_catalog()` 再按活跃账号/平台开关过滤（`providers.py:334-351`）；`04-golden-anthropic.md:225` 已补全为同一链路 | 已消除 | `models_list` 字节基准可移植性 |
| X3 | **已消除**：`MAX_ACCOUNT_TRIES = 5` 是**总尝试次数**还是**5 个账号** | `01-contract.md:507-508`：循环覆盖「换号 + 同号重试」的总次数；实测同号网络错误 5 次后 503（探针 H4 `[503, 5]`） | `checklist/01-gateway.md:92`（GW-038）原写「最多尝试 5 个账号…连续 5 个账号失败后停止」系笔误：源码 `for attempt in range(MAX_ACCOUNT_TRIES)`（`gateway.py:630,1067`），无可换账号时同号原地重试（`gateway.py:646-666`）；GW-038 已改 | 已消除 | 换号循环实现、H4 断言 |
| X4 | **工具轮「思考顶正文」**是否全平台禁止 | `01-contract.md:241`、`:665`：工具轮禁止兜底，`promote_empty=False` / `allow_promote=False` | `checklist/03-tools-system.md:396-399`（E38）：只有 GLM 关掉；Kimi `client.py:1313-1317`/`:1413`、Qwen `client.py:1278-1280`/`:1372` 仍会把思考提升为正文 | 实质 | 跨平台行为、Rust 默认值 |
| X5 | 两套「会话指纹」**是否统一成一份** | `00-audit-backend.md:207`（改法 2）：`conv_key` 用 `sha1(system[:200] + 首 user[:500] + 首 assistant + model + key)` 作为**唯一**实现 | `01-contract.md:391-401`：网关 `_conv_key` = sha256(`[key_id, model, first_user 2000, first_assistant 500]`)，**跳过 system/tool**；`checklist/01-gateway.md:105-118`（GW-044…GW-057）；`checklist/02-adapters.md:790-800`：两套规则相反，统一会一端失效（GLM 还会丢 `_tool_salt`） | 实质 | 粘性 + 适配器会话缓存；照 A 改会同时破坏两套 |
| X6 | 面板 `/admin/api/login` 是**死路径**还是**活端点** | `00-audit-frontend-plugin.md:226`：面板已无密码（`admin_api.py:145`），「属死路径」；`:242` 登录分支只在 401 兜底 | `02-routes.md:98`（#17）：连续失败 8 次/300s 限速、签发 token；`checklist/03-tools-system.md:700`（E78）：校验 `admin_password`、12h TTL | 实质 | P1 是否保留 token 机制与限速 |
| X7 | `tools/` 与 `fixtures/` 的**入库可见性** | `04-golden-anthropic.md:303-307`：`.gitignore:15` 是 `/tools/`，录包器不入库；`fixtures/golden/*/` 是 untracked 可见；「是否加白名单由仓库主决定」 | `05-openapi.md:6`：`.gitignore:15` 忽略 `/tools/`，随 PR 提交需 `git add -f`；`00-audit-backend.md:11` 把脚本放 `docs/refactor/tools/`（不在忽略范围） | 待定 | P0 包可复现性：`tools/golden_*`、`tools/export_openapi.py` 不在版本库 |
| X8 | openapi 闸门 **`paths>=60`** 与实际 54 | 任务书校验结果：`paths: 54 schemas: 2（exit 4）` | `05-openapi.md:251-256`：「JSON 回读校验 ok, paths=54, schemas=2」；闸门 `p0-pipeline.dwf.ts:374`：`sys.exit(0 if len(paths)>=60 else 4)` | 口径 | 「openapi 校验失败」是阈值口径，不是导出错误（本文实跑 54/59/2 与 05 一致） |
| X9 | 前端调用面计数：**36 条模式** vs **40 调用点 / 25 端点** | `02-routes.md:30`、`:246`：字面量调用点去重后 **36** | `00-audit-frontend-plugin.md:19`：`api()` **40** 调用点、唯一端点 **25**；`:18` `fetch` **6** | 口径 | 迁移验收基线（198 id / 25 端点 / 6 fetch 还是 36 模式） |
| X10 | 「前端从未调用的后端路由」**7 条** vs **22 条** | `00-audit-frontend-plugin.md:234-240`：列 7 条（全是 admin） | `02-routes.md:181-197`：列 22 条（7 admin + 1 system + 2 gateway + 1 health + 12 internal） | 口径 | 文档表述统一（非实质矛盾，范围不同） |
| X11 | `body_sha256` 的**输入**是原始字节还是归一化后字节 | `03-golden-openai.md:106`：「响应原始字节数与 SHA-256」 | `04-golden-anthropic.md:116-117`：「`body_bytes`/`body_sha256` 是**归一化后**的字节——这是与 03 唯一的语义差异」；`:294-297` 建议公共库只提供 `body_fingerprint_*`，由各面决定是否先归一化 | 实质 | 03/04 harness 合并 |
| X12 | `split_sse_events` 对 Anthropic SSE **是否同样适用** | `03-golden-openai.md:336-337`：按 `\n\n` 切事件，「Anthropic SSE 同样适用；`expect.sse_events` / `our_sse_chunks` 的语义不变」 | `04-golden-anthropic.md:262`：「03 文档说『Anthropic SSE 同样适用』只对『切块』成立」，事件名/类型断言必须走 `parse_sse`（暴露 `event`） | 实质 | 公共库接口：只切块 vs 解析 event |

**统计**：12 条 = 已消除 3（X1–X3，均为复核时按源码判定的笔误并已改）+ 待裁决 9 = 实质 5（X4–X6、X11、X12）+ 口径 3（X8–X10）+ 待定 1（X7）。

---

## 附录 B · 未运行 / 未验证（两份审计并集）

| 项 | 状态 | 原因 | 出处 |
|---|---|---|---|
| 并发压测 / 线程峰值 / SQLite 锁等待 | 未运行 | 需起常驻服务 | `00-audit-backend.md:598-600` |
| 线上接口抓包回放 | 未运行 | 本任务只做离线录包与静态分析 | 同上 |
| 面板在真实浏览器/WebView2 渲染 | 未运行 | 静态审计，无浏览器会话 | `00-audit-frontend-plugin.md:742` |
| `hyalite.supported()` 在 WebView2 的返回值 | 未验证 | 需目标运行时实测 | `:743` |
| Svelte 5 工程 / `openapi-typescript` / esbuild / zod 实跑 | 未运行 | 仓库无 `node_modules` | `:744-746` |
| `/state` 真实响应样本 | 未采集 | 需起服务 | `:748` |
| 插件 sidecar 真实 spawn（起真进程） | 未运行 | 属运行时行为，依据 68 用例与源码 | `:749` |
| 网关 37 条行为（GW-003…GW-091 中标注项） | 无测试覆盖 | 读源码确认存在，`tests/` 无断言 | `checklist/01-gateway.md:269-313` |
| 契约 A17/A18 与 413/平台停用/error-后无-stop | 未运行 | 本任务未跑 pytest | `01-contract.md:749-751` |
| 适配器其余 72 个测试文件 | 未跑 | 只跑了 33 文件 / 317 例 | `checklist/02-adapters.md:842-843` |
| 工具/系统面 25 条 | 静态核对或部分覆盖 | 需 GUI / 需起路由 / 会写注册表 | `checklist/03-tools-system.md:746-761` |
| PoW 实跑求解 | 未运行 | 需 challenge 与 wasm 时间 | `checklist/02-adapters.md:840` |

---

## 附录 C · 本文引用的输入文档

`00-audit-backend.md`、`00-audit-frontend-plugin.md`、`01-contract.md`、`02-routes.md`、`03-golden-openai.md`、`04-golden-anthropic.md`、`05-openapi.md`、`checklist/01-gateway.md`、`checklist/02-adapters.md`、`checklist/03-tools-system.md`、`openapi.json`、`p0-pipeline.dwf.ts`（仅读闸门实现）。

本文的机器复核只有一处：§0.4 第 3 行的 `openapi.json` 计数，命令与输出已在该行写明。