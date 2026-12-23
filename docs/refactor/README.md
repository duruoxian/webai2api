# docs/refactor · P0 历史目录索引与开工清单

> **当前实施范围**：优先完成 Magpie 插件 + Python sidecar，保留 Node ESM 与既有协议；三平台桌面单独排期。本文下方为历史审计快照，不把 Rust/Svelte 迁移建议、旧测试数量或旧缺陷状态当成当前待办。插件入口见 [`../../plugin/README.md`](../../plugin/README.md)，设计背景见 [`webai2api-refactor-design-v1.1.md`](webai2api-refactor-design-v1.1.md)。

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

> 本目录是 P0（冻结契约 + 审计 + 行为清单 + golden 基准）的交付包。
> **入口顺序**：先读 `00-audit.md`（债务与冲突台账）→ 本文件（进度与开工顺序）→ 动手前读 `01-contract.md` + 对应的 `checklist/`。
> 所有数字均来自各产物自述，复跑状态见 §3；本文件不新增结论。

---

## 1. 目录索引

### 1.1 审计与契约（读这三份就够开工）

| 文件 | 一句话 | 规模 |
|---|---|---|
| `00-audit.md` | **唯一入口审计**：合并两份审计，按「端 A 内核 / 端 B 面板 / 插件」三节去重排列，每条带 `文档:行` 证据，末尾十条最该先改的，附录 A 是 12 条冲突台账（X1–X3 已勘误消除，9 条待裁决） | 新建 |
| `00-audit-backend.md` | 端 A 内核债务审计：同步阻塞、巨型函数、跨文件重复、全局状态与锁、隐式替换、错误分类散落、依赖体积 7 项，全部有统计脚本输出 | 599 行 |
| `00-audit-frontend-plugin.md` | 端 B 审计：面板 9 区拆解 + 全局状态/事件/接口清单 + Svelte 5 迁移方案 + 插件生命周期 6 缺口 + sidecar 下载校验缺失 | 748 行 |
| `01-contract.md` | **冻结**的线协议契约：三端点、请求字段采纳表、SSE 事件序列、鉴权/选号/冷却、错误矩阵、工具四步、30 条偏差、20 条必须逐字节复现的断言 | 751 行 |
| `02-routes.md` | 后端路由账本：60 条业务路由逐条给鉴权/字段/响应/函数/行号，附「前端调用但后端不存在（0 条）」「后端有但前端未调用（22 条）」 | 278 行 |
| `03-golden-openai.md` | `/v1/chat/completions` 离线 golden：13 行 NDJSON、12 个 case、31,553 字节，回放逐字节比对 + 自检两次录制一致 | 343 行 |
| `04-golden-anthropic.md` | Anthropic 面 golden：12 个 case、27,740 字节、157 项断言，含反向验证与跨面互操作；另给 03/04 harness 合并点 | 396 行 |
| `05-openapi.md` | OpenAPI 导出：**54 paths / 59 operations / 2 schemas**，逐条列缺 `response_model`（59）与裸 dict 请求体（22），并给 openapi-typescript 验证方法 | 261 行 |
| `openapi.json` | `05-openapi.md` 的机器可读产物（OpenAPI 3.1.0，title=`webai2api`，version=`0.1.53`） | 47,506 B |

### 1.2 行为清单（移植验收用）

| 文件 | 一句话 | 规模 |
|---|---|---|
| `checklist/01-gateway.md` | 网关 93 条可断言行为（鉴权/路由/指纹粘性/SSE 重试），56 条有测试、**37 条无覆盖**逐条列行号；末尾 5 条「容易被简化掉」的硬语义 | 322 行 |
| `checklist/02-adapters.md` | 七个适配器逐家：上游协议、独有逻辑、与别家重复的 `file:line`、测试覆盖、移植风险；横向给「九方法 × 七家」总表与 10 个应抽方法 | 846 行 |
| `checklist/03-tools-system.md` | 工具层/账号登录/存储/系统集成 78 条（E01–E78），含 DSML 必须通过的 15 个用例、53 条有可执行证据、三条 Rust 硬约束 | 766 行 |

### 1.3 脚本与数据（复现用）

| 文件 | 一句话 | 被谁引用 |
|---|---|---|
| `p0-pipeline.dwf.ts` | 本轮 P0 编排脚本（含产物闸门、openapi 闸门 `paths>=60`、pytest 全量闸门）；**只读**，不属交付物 | §3 校验状态 |
| `tools/audit_metrics.py` | A 端 7 项债务的统计脚本（AST + 行级正则，只读） | `00-audit-backend.md:11` |
| `tools/audit_metrics.out.txt` | 上述脚本的完整输出（184 行） | `00-audit-backend.md:11` |
| `tools/count_routes.py` | 构建真实 app 后统计 `/v1` 端点与总路由数 | `01-contract.md:5`、`:34-48` |
| `tools/probe_contract.py` | 契约探针 A–H（鉴权、错误矩阵、SSE、Anthropic、粘性），进程内 TestClient | `01-contract.md:5`、`:54-78` |
| `tools/inventory_routes.py` | 运行时枚举 `app.routes`，输出 64/60 计数与分组 | `02-routes.md:10` |
| `tools/scan_frontend_calls.py` | 前端调用字面量归一化，36 条模式 | `02-routes.md:11`、`:246` |
| `tools/verify_table.py` | 路由表 ↔ 运行时集合的双向差集校验 | `02-routes.md:12`、`:262-270` |
| `tools/scan_frontend.mjs` | script 块、内联函数、`fetch(` 计数 | `00-audit-frontend-plugin.md:16-18` |
| `tools/dom_map.mjs` | DOM id 声明 vs 访问、监听器、定时器、rAF | `:21-23` |
| `tools/scan_api2.mjs` | `api()` 调用点、方法分布、`window` 写入、存储键 | `:19`、`:25` |
| `tools/fns.json` | 函数名 / 行号 / 类型（前两个脚本的输入） | `:60`、`:728` |
| `tools/acc.json` | DOM id → 访问行号映射 | `:729` |
| `tools/ts_strip_probe.ts` | Node 24 原生类型剥离探针 | `:730`、`:717` |
| `tools/check_tables.mjs` | 本报告 markdown 表格列数自检（忽略 `\|` 转义） | `:731` |
| `tools/fix_pipes.mjs` | 一次性转义表格单元格内裸 `\|` | `:732` |
| `checklist/tools/dup_method_scan.py` | 同名 `def` 分组 + 逐字相同哈希 + `difflib` 相似度 | `checklist/02-adapters.md:13-40` |
| `checklist/tools/body_sim.py` | 剥签名/docstring、归一厂商名后只比函数体的相似度 | `:67-96` |
| `checklist/tools/dsml_15_cases.py` | DSML 解析器 15 条用例（P01–P15） | `checklist/03-tools-system.md:21`、`:709` |
| `checklist/tools/tool_layer_probe.py` | 工具层 17 条探针（T01–T17） | `:22`、`:66-86` |
| `checklist/tools/store_system_probe.py` | 存储/系统面 13 条探针（S01–S13） | `:23`、`:88-105` |

> `fixtures/golden/{openai,anthropic}/*.ndjson` 与 `tools/golden_{openai,anthropic}/` 不在 `docs/refactor/` 下：前者在仓库 `fixtures/`（untracked 可见），后者在仓库根 `tools/`（**被 `.gitignore:15` 忽略**）。见附录 A 的 X7（`00-audit.md`）。

### 1.4 下一版：CanTrustAI 移除（06 / 07 / 08）

| 文件 | 一句话 | 规模 |
|---|---|---|
| `06-flow.md` | **删除后的全流程讲解**：五层职责、请求生命周期、网页版差异、工具文本桥、选号与冷却、两套会话指纹、SSE/错误矩阵、接入新平台方法论；正文内嵌 8 张 Mermaid 图（源文件在 `flows/01-08-*.mmd`），只描述四家 | 726 行 |
| `07-cantrust-removal-plan.md` | **删除前**的影响面盘点：整删/摘片段文件清单、共享机制（`tool_bridge.py` 零改动）的判定证据、孤儿账号行为、删后验证口径 | 420 行 |
| `08-release-note.md` | **下一版发行说明**（breaking change）：移除 CanTrustAI 与 6 个 `ct-` 模型、账号处理、客户端/插件迁移步骤、回滚与发版前验证 | 101 行 |

---

## 2. P0 完成度表

状态用语：**✅ 完成**＝有机器校验或实跑输出；**◐ 带缺口**＝主体完成、缺口已列；**➕ 本轮新增**。

| # | 产物 | 状态 | 已完成 | 缺口（逐条来自产物自述） |
|---|---|---|---|---|
| 1 | `01-contract.md` | ◐ | 3 端点 / 请求字段 / SSE 序列 / 鉴权选号 / 错误矩阵 / 30 条偏差；20 条断言中 15 条整条实测通过、3 条部分（A5 的 413、A7 的平台停用 503、A20 的「error 后无 stop」子项未运行）、2 条未运行（A17/A18） | A17（`_conv_key` 四条性质）、A18（粘性 TTL/LRU）**整体未运行**；A5 的 413、A7 的平台停用 503、A20 的「error 后无 stop」为子项未运行（`01-contract.md:714-733`、`:749-751`） |
| 2 | `02-routes.md` | ✅ | 60 行表 ≡ 运行时 60 条，双向差集为空（`PASS`）；三种鉴权强度实测 | `/internal` 带 token 正向调用未做；`/admin/api/*` 的 200 响应未取（TestClient 非 loopback 被 403）；前端是否为静态字面量判定（`02-routes.md:274-278`） |
| 3 | `03-golden-openai.md` | ✅ | 13 行 / 12 case / 31,553 B；13/13 回放；两次录制逐字节一致；`SELFCHECK GREEN` | 真实上游协议、适配器翻译层、413/403/白名单/断开/并发/`x-api-key` 变体、非流式 reasoning、流式 length 均未覆盖（`:205-245`） |
| 4 | `04-golden-anthropic.md` | ✅ | 12 case / 27,740 B / 157 项断言；离线+整链路；反向验证能抓篡改；跨面 75 项断言 | 413、Key 禁用/白名单 403、换号成功路径、图片/文档降级、乱序 tool_result、`tool_choice` 官方形态、断开、504/5xx、跨机 `models_list`（`:211-230`） |
| 5 | `05-openapi.md` + `openapi.json` | ◐ | 54 paths / 59 ops / 2 schemas；59 缺 `response_model`、22 裸 dict 逐条行号；openapi-typescript 实跑通过 | **0 实体 schema、0 requestBody**，前端只能靠手写 zod；闸门 `paths>=60` 判为 `exit 4`（口径问题，见 §3） |
| 6 | `checklist/01-gateway.md` | ◐ | 93 条行为，56 条有测试（60.2%），实跑 167 例全通过 | **37 条无测试覆盖**（`:269-313`）；未跑全量 pytest |
| 7 | `checklist/02-adapters.md` | ◐ | 七家逐条 + 九方法对照 + 10 个应抽方法；实跑 33 文件 **317 passed** | 其余 72 个测试文件未跑；PoW 未实跑；部分测试文件只按名字归属（`:836-846`） |
| 8 | `checklist/03-tools-system.md` | ◐ | 78 条，53 条有可执行证据；DSML 15/15、工具层 17/17、存储 13/13 全 PASS | 25 条静态核对/部分覆盖；E38 跨平台思考接线未跑（`:743-761`） |
| 9 | `00-audit-backend.md` | ✅ | 7 项债务全量化，脚本输出在附录 | 并发压测/线程峰值/锁等待未测（`:598-600`） |
| 10 | `00-audit-frontend-plugin.md` | ◐ | 结构/DOM/事件/接口全部计数；插件 68 用例全绿；sha256 精确落点 | 浏览器渲染、hyalite 在 WebView2 的实测、Svelte/esbuild/zod 实跑均未做（`:742-749`） |
| 11 | `00-audit.md` | ➕ | 两份审计合并去重；三节 + 十条 + 12 条冲突台账（3 条已勘误消除）+ 未运行并集 | 无（剩余冲突按设计留给附录 A 裁决） |
| 12 | 本文件 | ➕ | 索引 + 完成度 + P1 依赖顺序 | 无 |

**汇总口径**（不新造指标，只做加法）：**10 份既有产物（11 个文件，`05-openapi.md` 与 `openapi.json` 同属一行）** —— **✅ 4 份**（02/03/04/00-audit-backend）、**◐ 6 份**（01/05/checklist×3/00-audit-frontend）；另有**本轮新增 2 份**（`00-audit.md`、本文件）。

---

## 3. 校验状态（只记录，不复跑）

| 闸门 | 结果 | 说明 |
|---|---|---|
| P0 产物存在性 | `exit 0`，缺失：无 | 任务书给定的校验结果 |
| `openapi.json` 解析 + paths 计数 | `paths: 54 schemas: 2`，**`exit 4`** | 闸门 `p0-pipeline.dwf.ts:374` 要求 `len(paths)>=60`；实际 54。54 与 `05-openapi.md` 自述一致，差额来自「60 条路由 − 1 条静态 MOUNT − 5 组同路径多方法 = 54 paths」。属阈值口径，见 `00-audit.md` 附录 A 的 X8 |
| 全量测试 | `exit 0` | 闸门命令 `pytest tests -q --maxfail=3`（`p0-pipeline.dwf.ts:384`）；本文件**未复跑** |
| 本次新增文档 | 未跑任何闸门 | 新增文档不参与上述三项校验 |

> 各产物自述的局部运行结果（317 例、167 例、68 例、15/17/13 探针、golden 13/13 与 12/12）见 §2 的「已完成」列；它们与全量闸门不是同一次运行，引用时请保留各自的出处。

---

## 4. P1 开工清单（按依赖排序）

> 「今天」列：✅＝无前置、当天可动手；◐＝需要先备料（样本/基线），当天可开工；⛔＝必须先完成前置或先裁决。

| 序 | 工作项 | 依赖 | 今天 | 依据（出处） |
|---|---|---|---|---|
| 0 | **裁决附录 A 剩余 9 条冲突**（X4–X12；X1–X3 已勘误消除），至少先裁 X5/X11/X12 | 无 | ✅（人） | `00-audit.md` 附录 A |
| 1 | 决定 `tools/golden_*` 是否加 `.gitignore` 白名单（否则 P0 包不可复现） | 0（X7） | ✅（人） | `04-golden-anthropic.md:303-307`、`05-openapi.md:6` |
| 2 | 存储层：`sqlx::SqlitePool` + 迁移器（幂等 `ensure_column`）+ 在线备份 | 无 | ✅ | `00-audit-backend.md:253-256`；`checklist/03-tools-system.md:582-607`（E62–E65） |
| 3 | 错误分类：`enum Failure` + 关键词表 + `CooldownPolicy`；先删 `_is_rate_limited` 两份副本 | 无（X3 已勘误消除：`MAX_ACCOUNT_TRIES=5` 是总次数） | ✅ | `01-contract.md:480-497`；`00-audit-backend.md:353-358` |
| 4 | 适配器三份逐字复制合并（`_throttle_wait` / `_cached_conv` / `_conv_key` Kimi≡Qwen） | 无；**不含**网关 `_conv_key`（X5 只影响是否另起一步统一网关指纹，不阻塞本条） | ✅ | `checklist/02-adapters.md:823-832`；X5 |
| 5 | 无界全局状态：`_ENSURE_LOCKS` 改有界、`_STICKY` 落库或 `moka`、配置 `OnceCell` | 2 | ✅（随 2 同批） | `00-audit-backend.md:221-230`、`:253-256` |
| 6 | 异步传输 + 流式 0 线程（reqwest/rquest、`CancellationToken`、首包纯异步探测） | 2、3、4（4 先合完三份复制，再异步重写同一批适配器文件） | ⛔ | `00-audit-backend.md:104-111`；`checklist/02-adapters.md:823-832` |
| 7 | 巨型函数拆分（`encode_request` / `SseFramer` / `classify`），先 `generate` 与 `_chat_completion_loop` | 3、6 | ⛔ | `00-audit-backend.md:125-145` |
| 8 | 面板 API 层：`okOrThrow` + 每端点 zod schema；`openapi-typescript` 只锁路径 | 无（X1 已勘误消除：`/v1/models` 条目无 `created`）；需先抓一份脱敏 `/state` 样本 | ◐ | `00-audit-frontend-plugin.md:250-252`、`:376-410`；`:748`（样本未采集） |
| 9 | 面板原语（Seg/Select/Modal/Toast/DatePicker/RowMenu） | 8 | ⛔ | `:413-421` 第 3 步 |
| 10 | 面板总览页 → 供应商/账号页 → Key/用量/设置 | 9 | ⛔ | `:413-421` 第 4–6 步 |
| 11 | 面板「防闪/悬停/行菜单/首轮动画」显式契约（与 10 同批验收） | 9、10 | ⛔ | `:132`、`:325`、`:419` |
| 12 | 面板挂载切换（`index.html` 只留主题脚本 + module entry，端 A 改 `app.py:222-233`） | 10、11 + 端 A 同意 | ⛔ | `:421` |
| 13 | 插件 sidecar：sha256 + 缓存标记 + 长度/版本校验 + 流式落盘 | 无 | ✅ | `00-audit-frontend-plugin.md:537-575` |
| 14 | 插件生命周期：pid 读回、kill 升级、SIGINT 不 `exit`、`owned` 改 pid 键、端口重试 | 无 | ✅ | `:503-512` |
| 15 | 插件 TS 化：先定 `engines.node`（唯一破坏性变更），`test` 脚本改 glob | 14（同文件）；需与宿主 Magpie 的 Node 版本对齐 | ⛔ | `:619-624` |
| 16 | golden 公共库合并（`golden_common/{harness,session,replay_cli}`） | 0（X11/X12 定哈希与 SSE 解析接口） | ◐ | `03-golden-openai.md:326-343`；`04-golden-anthropic.md:251-289` |
| 17 | Rust 回放器（只认 11 键 + 7 个 expect 键，用 `upstream_frames[].payload` 对拍） | 6、7、16 + fixtures（回放器对拍对象是 Rust 网关，须先有 6 的异步传输与 7 的拆分） | ⛔ | `04-golden-anthropic.md:289-290` |
| 18 | 契约补 `response_model`（先 `/v1/models`、`/v1/chat/completions`、`/health`、`/admin/api/state`） | 无（X1 已勘误消除；`/v1/models` 字段以 `01-contract.md` §2.2 为准，可与任意阶段并行） | ✅ | `05-openapi.md:161`、`:243` |

**今天就能开工（✅/◐）的 11 项**：0、1、2、3、4、5、8、13、14、16、18 —— 其中 0/1 是人做的决策；2/3/4/5/13/14/18 不依赖任何裁决；8 只需先抓一份 `/state` 样本；16 需先裁 X11/X12。

**必须先裁决才能动的 2 项**：X11/X12（16 的公共库接口）。X5 只决定「是否把网关指纹也一起统一」，不阻塞第 4 项——第 4 项明示只合并适配器侧三份（`checklist/02-adapters.md:823-832`）；X1/X3 已由勘误消除。

---

## 5. 怎么用这套文档

1. **接手当天**：读 `00-audit.md` §1–§3（三节债务）+ §4（十条）+ 附录 A（12 条冲突台账，9 条待裁决）。
2. **写第一行 Rust 前**：读 `01-contract.md` §5（错误矩阵）、§8（20 条断言），把 A10/A11（不补 `[DONE]`、error 块无 `code`）当红线。
3. **写某一家适配器前**：读 `checklist/02-adapters.md` 对应那一节 + `checklist/03-tools-system.md` §1（工具层）。
4. **改面板前**：读 `00-audit-frontend-plugin.md` §4.4（zod 字段依据）+ §5（玻璃/首屏/WebView2 三条禁令）。
5. **动插件前**：读 `00-audit-frontend-plugin.md` §6.2（L1–L6）+ §7（sha256 落点）。
6. **验收**：用 `03`/`04` 的 fixtures 做逐字节比对；用 `checklist/01` 的 37 条无覆盖行为做补充用例。