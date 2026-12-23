# webai2api 重构设计书

**版本**：v1.1（在 v1.0 全文上就地合并 21 份补丁与挑错意见；保留有效 `path:line`，删除被挑错又未改掉的说法）
**日期**：2026-12-20
**代码基线**：`refactor/trim-redundant-defenses`，HEAD `9251ec2`（v1.0 轮 `git rev-parse --short HEAD` 实读；本轮未重新执行）
**读者**：项目负责人
**性质**：设计文档。**本次只做设计，未改任何代码、未运行构建与测试、未启动任何服务、未发起任何上游请求。** 本轮实际执行的只有文件复制与只读检索（`cp`/`ls`/`wc`/`grep`/`sed`）；所有验收条目均为待执行判据，不是已通过结果。

> **v1.1 合并口径**：① 某补丁给了 sections 替换正文的，整段替换旧正文，不留双版本；② §9.1 阶段表统一重写为一张表，合并全部 phaseRows、消解先后冲突、同一阶段多轨改动并成一个版本（含新增 **P4.5**）；③ §9.2 验收 A1–A20 保留原义（与冻结契约 `docs/refactor/01-contract.md` 的 A1–A20 同名不同义，引用时写「契约 A-n」或「本文 A-n」），新增项按 `W-`/`D-`/`P-`/`Y-` 前缀；④ 新增 §0 决策记录与 §12 核销表；⑤ 仍属推测的项集中进 §11.5 待实测清单（评审第七章 V1–V16）。
> **用户已明确的三项要求（冲突处以用户要求为准）**：桌面端须支持 Linux 与 macOS（对应决策 D1 = 复活桌面线，含 Linux/macOS 桌面）；元宝走网页反代（对应决策 D2 = 不允许方案 C 官方 API 顶替元宝网页渠道）。这两条覆盖评审中「桌面线停更」「Linux 不做」「转方案 C」的旧拍板，全文冲突处按此改写并注明。

---

## 0. 证据口径与标注

- 项目事实来自前序勘察轮的静态阅读，以及针对争议点的定向复核。v1.0 轮实读执行过的只读命令只有：`git rev-parse --short HEAD`、`git branch --show-current`、`ls`、`grep -n`、`sed -n`、`wc -l`；v1.1 合并轮新增的只读命令只有：`cp`、`ls`、`wc`、`grep`、`sed`。**未运行** `pytest`、`node --test`、PyInstaller、`run.py`、uvicorn、WebView2 或任何上游请求。
- 标注约定：`【复核】` = 前序轮直接读文件再次确认；`【勘察】` = 前序勘察轮实读，本轮未重复；`【待验证】` = 需运行态、自有账号或联网确认；`【估算】` = 工程量估计，非实测。
- 外部事实（元宝入口、腾讯云文档、用户协议、隐私政策、第三方协议线索）来自勘察轮公开页面抓取。独立复核轮直接抓取用户协议页只得到 SPA 外壳（标题「用户规则中心」），条款正文未出现，且未调用其详情接口。因此**条款号与具体表述一律标为待复核**；风险判断只保留「协议整体对自动化访问、账号共享、异常频率设有限制」这一层。
- 行号是本文档的主要证据形式，所有 `path:line` 均指仓库相对路径；写法、解析规则与机器校验见 §0.3。适配器目录下的文件默认省略 `webai2api/adapters/` 前缀（如 `chatglm/client.py`、`deepseek/services/deepseek_client.py`），但裸 `client.py`/`config.py`/`pool.py` 因同名歧义禁止裸写，必须带 provider 段。
- **编号口径**：本文 §9.2 的 `A1`–`A18` 是本文验收项；`docs/refactor/01-contract.md` 的 `A1`–`A20` 是冻结契约断言，两者同名不同义。引用必须写「契约 A9」（逐字节拼接）或「本文 A9」（token 权限）。新增项一律用 `W-`/`D-`/`P-`/`Y-` 前缀，避免与冻结表撞号。
- **本设计书的入库状态（复核新增事实）**：`git ls-files docs/refactor` 输出为空（0 个文件），`git status --porcelain` 显示 `?? docs/refactor/`；`tools/` 与 `fixtures/` 同为未入库状态。因此「§5.4 第 X 行」只能在工作树上定位，以仓库为基准的 CI 检查无法覆盖本文件，除非先按 §0.3 与 §5.4 的入库前置处理。

### 0.1 术语表

| 术语 | 本文定义 | 首现与回指 |
|---|---|---|
| 表征测试（characterization） | 不改实现，用固定输入记录现状输出（含已知缺陷），产出可回放基线；`xfail`/`todo` 快照是弱化形态 | §1 第 2 条 |
| SPI | Service Provider Interface：适配器必须实现的方法集合与事件契约，见 §5.8 的 `ProviderAdapter` | §3.1 目标 3 |
| HAR | HTTP Archive：浏览器导出的请求/响应归档，`recorded` 适配器以它为回放源 | §1 第 4 条 |
| PoW | Proof of Work：站点下发计算挑战、客户端算出答案后才放行对话请求的握手 | §1 第 1 条 |
| egress | 出网路径：`system` 跟随系统代理、`direct` 强制绕过系统代理（带 TUN 警告）、`custom` 用账号自带 `proxy`（`webai2api/egress.py:1-30`） | §2.4 表头 |
| spike | 限时、以证伪为目的的技术验证，只产出「通过/失败 + 证据」一页结论，不产出产品代码 | §6.1 千问中继行 |
| PII | 个人可识别信息：可直接定位自然人的字段，本文指账号邮箱/手机号等 | §2.2 第 4 条 |

### 0.2 决策记录（D1–D3：默认值、确认人、推翻影响）

> 这三项是需求方拍板项。**用户已在本任务中明确 D1、D2，冲突处以用户要求为准；D3 未明确，采用保守默认值并需需求方确认。** 推翻任何一条必须在本表登记并同步 §9.1/§9.2。

| 编号 | 问题 | 本版默认值 | 谁确认 | 推翻后影响哪些阶段 |
|---|---|---|---|---|
| D1 | 桌面线是否复活（含 Linux/macOS 桌面） | **复活**：桌面端须支持 Linux 与 macOS（用户本任务明确要求）。覆盖 `README.md:8,23` 的「v0.1.53 最后桌面版」与 `HANDOFF.md:950` 的「Linux 版本不做」旧拍板；成本参考 `HANDOFF.md:460-471` | 用户（已确认） | P6（三平台桌面 DoD、打包、CI matrix）；P7（三平台签名/公证/updater）；A15。推翻为「不复活」时 P6 收缩为 API+sidecar、桌面 DoD 记 N/A，总工期按 §5 口径收缩 |
| D2 | 方案 C（TokenHub 混元官方 OpenAI 兼容端点）是否允许作为元宝兜底 | **不允许顶替元宝网页渠道**（用户本任务明确要求：元宝走网页反代）。C 剥离为独立供应商 `hunyuan`，人工在面板自定义站点接入，不计入元宝需求与 A14；`docs/refactor/01-contract.md:113` 的「未知模型回落 deepseek」是现网事实，400 `unknown_model` 是 v2 目标态，需差异表登记 | 用户（已确认） | P5（Phase 0 全失败 → 渠道 `blocked`，不转 C）；附录 C.3/C.8；A14 证据白名单 `channel ∈ {relay,dom}` |
| D3 | 元宝 v1 是否接受单活跃会话 | **接受**（保守默认）：每账号 `MAX_INFLIGHT_PER_ACCOUNT=1`、`max_active=1`、第二路 `409 session_busy`、多会话导航（B 能力）不做、`resume=false`；需需求方在 P3 开工前书面确认 | 需求方（未确认，待办） | P4.5（中继单活跃槽）、P5（`conv_bindings` 硬绑定、索引 schema 2）；A6/A14。翻案为多会话则 I2 作废，`conv_hold_s`/`max_active` 重写并补会话 URL 证据 |

### 0.3 路径写法与引用校验器（P0/P7 门禁）

v1.0 有 216 处 `path:line` 引用、165 个不同路径。v1.1 采用「单一约定 + 机器校验」而非逐处改全路径：

- **R-1（唯一解析）**：每个反引号内的 `path[:line]` 必须解析到 `git ls-files` 中恰好 1 个被跟踪文件（排除 `dist/`、`plugin/bin/`、`.venv`）；命中 0 个（不存在）或 ≥2 个（同名歧义）都算缺陷。
- **R-2（适配器省略约定）**：`webai2api/adapters/` 下默认省略前缀书成 `<provider>/<file>.py` 或 adapters 根下文件名。basename 重名实测：`client.py`=5、`config.py`=6、`pool.py`=6、`__init__.py`=11（禁止裸写）；`base.py`/`tool_bridge.py`/`reasoning_bridge.py`/`transport.py` 及 `webai2api/` 顶层模块各 1（允许裸写）。
- **R-3（行号区间）**：上界 ≤ 文件实际行数；起始行不得是空行（v1.0 曾命中 `tray.py` 与 `autostart.py`，v1.1 已修正为 `webai2api/tray.py:86-97`、`webai2api/autostart.py:22-23`）；跨函数的两个事实拆成两个引用。
- **R-4（豁免清单）**：`data/models.json`、`latest.json`、`internal-token`、`webai2api/yuanbao_relay.py`、`webai2api/adapters/yuanbao/`、`webai2api/platform/`、`packaging/` 允许命中 0 个（本期新建/运行时产物）。

落库脚本 `scripts/check_doc_refs.py`（标准库实现，P0 交付、P7 进 CI）：遍历设计书每行反引号引用，按 R-1 解析（`exact` 匹配优先，否则 `/<ref>` 后缀匹配且命中数必须为 1），按 R-3 检查区间越界与空行起点，输出 `checked=N violations=M` 并以 `M==0` 为退出 0。已知遗留：§7.5 原写行号 703-726（文件 720 行，`_webview_proxy_args` 止于 720），已在本版修正为 `login_webview.py:703-720`；修正前 Y-01 预期 `violations=1`，修正后必须 `violations=0`，不得用豁免清单压掉。

### 0.4 旧契约 A1–A20 → 新契约差异表（H-01）

> 左列为冻结件 `docs/refactor/01-contract.md:714-735` 的 20 条断言（`:714` 表头、`:715` 分隔行、`:716` 起 A1、`:735` 为 A20）。**本文 §9.2 不新增 A 编号**；新增断言一律 `W-`/`D-`/`P-`/`Y-`，避免与冻结表撞号（H-20）。A9/A10/A11 三行定性为**修订**（逐字替换稿见 §5.4.7），A20 保留，其余沿用。

| 旧 ID | 断言摘要 | 处置 | 变化点 |
|---|---|---|---|
| 契约 A1 | `/v1` 只注册 3 条路由 | 保留 | 无 |
| 契约 A2 | 无/错 Key → 401 `authentication_error` | 保留 | 无 |
| 契约 A3 | models 白名单过滤 + 越权 403 | 保留 | 无 |
| 契约 A4 | Key `enabled=0` → 403；`GET /v1/models` 仍 200 | 保留 | 无 |
| 契约 A5 | 非法 JSON / 缺 messages / 超限 413 | 保留 | 无 |
| 契约 A6 | 模型越权 / 账号越权 → 403 | 保留 | 无 |
| 契约 A7 | 选号失败 503 / 全冷却 429 / 平台停用 503 | 保留 | 无 |
| 契约 A8 | 流式首包固定形状 | 保留 | 与终止帧无关 |
| 契约 A9 | 响应体 = 适配器产出行的逐字节拼接 | **修订** | A9-prime + W-01/W-02/W-03：允许末尾追加终止帧（§5.4.1） |
| 契约 A10 | 网关不主动追加 `[DONE]` | **修订** | A10-prime + W-02/W-03/W-04/W-09：正常 EOF 且未转发过 DONE 时补一次 |
| 契约 A11 | 前缀后异常 → error 块 + `[DONE]` + mark_bad | **修订** | A11-prime + W-03：post-DONE 抑制分支不追加、不 mark_bad |
| 契约 A12 | 非流式 usage 估算公式 | 保留 | 无 |
| 契约 A13 | 流式 usage 帧原样落库 | 保留 | 无 |
| 契约 A14 | 一个 chunk 两条 `data:` 事件都解析 | 保留（加约束） | 拆分实现只保留一份 `split_sse_events`，gateway 以 `import ... as` 复用同一对象（`tests/test_sse_split.py`） |
| 契约 A15 | 429 换号、点名不换号 | 保留 | 元宝按 provider 分流不换号（§7.11），通用路径不变 |
| 契约 A16 | 重试总次数上限 5 | 保留 | 落地为单一常量 `ATTEMPT_BUDGET_TOTAL = 5`（§7.11） |
| 契约 A17 | `conv_key` 指纹 | 保留 | 无 |
| 契约 A18 | 粘性键、TTL 6h、容量 2000 | 保留 | 无 |
| 契约 A19 | Anthropic 非流式结构 | 保留 | 无 |
| 契约 A20 | Anthropic 流式事件序 + error 后无 `message_stop` | **保留（逐字不动）** | 只补测边界：error 后也无 `message_delta`/`content_block_stop`（W-05/W-06/W-08） |

### 0.5 入库前置（P0 必须先做）

任何「golden 回放进 CI」都要先解决三件事，否则 `actions/checkout` 之后脚本与基准都不存在（v1.1 复核实读）：

| # | 事实 | 处置 |
|---|---|---|
| B1 | `.gitignore:15` = `/tools/`；`git check-ignore -v tools/golden_openai/replay.py` 命中；`git ls-files tools` → 0 | 删除 `.gitignore` 的 `/tools/` 行，改为 `/tools/shots/`、`/tools/public_key.txt`、`/tools/*.log` 三条窄规则（git 不允许在已忽略目录内再包含文件），再 `git add tools/golden_openai tools/golden_anthropic` |
| B2 | `git ls-files fixtures` → 0；`git status --porcelain` → `?? fixtures/` | `git add fixtures/golden/openai fixtures/golden/anthropic`（只加基准与必要脚本，不加历史录包） |
| B3 | `git ls-files docs/refactor` → 0；`?? docs/refactor/` | `git add docs/refactor`（冻结契约与设计书必须入库，否则 0.4/0.6 的勘误无处落地） |

自检：`git ls-files tools/golden_openai tools/golden_anthropic fixtures/golden docs/refactor | wc -l` ≥ 20，且 `git check-ignore -v tools/golden_openai/replay.py` 必须无输出。

### 0.6 冻结件勘误清单（P4 落地时逐字替换 `docs/refactor/01-contract.md`）

| 位置 | 现状原文 | 必须替换为 |
|---|---|---|
| `01-contract.md:284` | 「网关**不补 `[DONE]`**（探针 `C4=true`）：适配器不发就 EOF 结束」 | 同句后追加：「v1.1 起：正常 EOF 且此前未转发过 `[DONE]` 时补一次，见 A10-prime；带内 error 块之后不补。」 |
| `:724`（A9） | 「流式响应体等于适配器产出行的**逐字节拼接**（网关不重排、不 trim、不改分隔符）」 | 「**A9-prime**：流式响应体 = 适配器产出行的逐字节拼接（不重排、不 trim、不改分隔符）；网关只允许在末尾追加：①正常 EOF 处 0 或 1 条 `data: [DONE]`；②前缀后上游抛异常处 1 条 error 块 + 0 或 1 条 `data: [DONE]`。带内 error 块之后不追加。」 |
| `:725`（A10） | 「网关不主动追加 `[DONE]`：适配器不发则响应体无 `[DONE]`」 | 「**A10-prime**：网关仅在正常 EOF、且此前未转发过 `data: [DONE]`、且未收到带内 error 块时补一次 `data: [DONE]`；异常分支合计至多一次；取消分支 0 次。」 |
| `:726`（A11） | 「前缀已发后适配器抛异常 → 追加 error 块（无 `code`）+ `data: [DONE]`，并 `mark_bad`」 | 「**A11-prime**：前缀已发后适配器抛异常 → 追加 error 块（无 `code`）+ 至多 1 条 `data: [DONE]`，并对未终止的流 `mark_bad`；若此前已转发 `data: [DONE]`，不追加任何帧、不改写、记 `error:post_done` 且 **不** `mark_bad`。」 |

---

## 1. 执行摘要

1. **保留技术栈。** 继续 Python 3.12 + FastAPI + SQLite + PyInstaller onedir，插件保持 Node ESM。网页协议（PoW、Connect 帧、WebView 中继）已沉淀在 Python 适配器里，换语言等于重写已验证层，与跨平台目标都不相容（`pyproject.toml:7-21`、`package.json:1-46`、`plugin/package.json:1-44`【复核】）。
2. **先冻结三层契约，再动内部实现。** 三层是：对外 `/v1`（OpenAI/Anthropic 形状）、插件与 sidecar 的 `/internal`、桌面启动与数据目录。先做表征测试（characterization，见 §0.1），再替换实现；分层与门禁见 §10.1。
3. **模型与平台清单收敛为单一权威源。** 现状至少三份（加面板为四端）在漂移：`data/models.json`、`webai2api/providers.py` 的常量、`plugin/src/providers.mjs` 的静态表；第四端是面板内联静态数组（`webai2api/web/index.html:3257`、`:3346`）。本机 `data/models.json` 的 deepseek 仍是 `deepseek-chat/deepseek-reasoner`，而代码兜底是 `deepseek-v4.1-flash`（`models_config.py:28-35`【复核】）。
4. **供应商不是四家，是 4 个内置网页适配器 + 2 类通用接入。** 内置 deepseek/chatglm/kimi/qwen（`providers.py:61-64`【复核】）；通用 openai_compat 自定义站点与 recorded HAR 回放，且后两者由账号 `profile.recording` 动态决定（`providers.py:245-292`【复核】），因此「provider」是命名空间，**适配器类型属于账号/池层**。
5. **元宝按「网页模型反代 + 每账号受控浏览器会话中继」设计，不以官方对话 API 为前提（用户明确要求）。** 参照 `qwen_relay.py` 的进程模型，但**不照抄它的鉴权兼容分支**：现有中继在无 token 时直接放行（`qwen_relay.py:536-542`【复核】），元宝中继必须改为无 token 即拒绝。方案 C（TokenHub 混元官方 OpenAI 兼容端点）剥离为独立供应商 `hunyuan`，人工在面板自定义站点接入，**不计入元宝需求、不作为元宝兜底**（决策 D2）。
6. **元宝方案的关键前提必须先在 P5-a（采集路线验证）证伪或证实。** 「页面内 fetch 自动继承站点全部安全头」不成立：千问中继的 `Authorization`、`Version`、`source` 都是注入 JS 手工拼的（`qwen_relay.py:195-206`【复核】），页面上下文只稳定贡献 cookie 与站点 SDK 钩子。元宝必须分别验证「驱动站点自身发送函数 / 旁路站点自身请求 / 注入 fetch 自建请求 / UI 驱动（R4 兜底）」四条路线，不能先假定其一。任一条通过即进实现；全部失败则渠道置 `blocked` 并转需求方决策，**不转方案 C**（决策 D2）。
7. **桌面端须支持 Linux 与 macOS（用户明确要求，决策 D1 = 复活桌面线）。** 按「能力矩阵 + 平台兼容层」落地：Windows 首发完整功能；Linux/macOS 交付桌面包、面板与至少一家网页登录可跑，浏览器后端按能力逐项声明（macOS cocoa 单账号/整库隔离、Linux WebKitGTK 单一路线），并补三平台桌面 DoD 与验收（见 §6.1、§6.1.3）。README 宣称 Windows/Linux/macOS（`README.md:86`【勘察】），CI 只在 `windows-latest`（`.github/workflows/build-release.yml:26`、`plugin-test.yml:12,27`【复核】），两者必须收敛为「经 CI 验证的矩阵」。此条覆盖 `README.md:8,23` 与 `HANDOFF.md:950` 的旧停更/「Linux 不做」拍板。
8. **发布补四道闸门：测试门禁、artifact 校验、版本单一来源、三平台构建。** 现状 tag 直达打包且无 pytest（`build-release.yml:5,26,71,105`【复核】），sidecar 下载只校验 zip 魔数 `PK`（`plugin/src/sidecar.mjs:96-103`【复核】），版本号四轨。
9. **安全地基先修：** 管理面无鉴权（`admin_api.py:144-152`【复核】）、`/state` 回传 Key 明文（`admin_api.py:247`、`store.py:363-372`【复核】）、账号凭证明文入库（`store.py:50-68`【复核】）、internal-token 落盘约定分裂（`internal_token.py:26-32` vs `plugin/src/sidecar.mjs:228-250`【复核】）。
10. **已知缺陷先用 xfail 快照隔离、随模块修复，不单开前置阶段。** 5 项缺陷在 P0 以 xfail 记录，随后按归属阶段修：`GenericPseudoClient` 全分支不发 `[DONE]`（`transport.py:204-238`【复核】）、Kimi/Qwen 工具轮把思考顶成正文（现场是调用方未传 `allow_promote`：`adapters/qwen/client.py:1278-1280`、`adapters/kimi/client.py:1313-1318`；GLM 已传 `allow_promote=False`，`adapters/chatglm/client.py:1769-1774`；语义见 `webai2api/adapters/reasoning_bridge.py:26-40`）→ **P3**；刷新模型会删改已有前缀（`models_config.py:232-250`【复核】）→ **P2**；Kimi/Qwen token 续期只写内存（`kimi/client.py:633-637`、`qwen/client.py:511-515`【复核】）→ **P3**；DeepSeek 池只比 `updated_at`、refresh 不 dispose（`adapters/deepseek/pool.py:188-207`、`:212-216`【复核】）→ **P3**。v1 的「必须先于收敛/重构修掉」删除（与 P2/P3 本身就是重构互斥，H-23）；替代口径是「xfail 隔离 → 阶段内修复 → 升级为契约断言」，逐项归属见 §9.1/§9.2。
11. **工期合计 37–59 人日（【估算】）。** 八阶段分项相加即总数（§9.1）；单人 7.4–11.8 周，含 15% 缓冲 8.5–13.6 周；双人日历 4.0–6.5 周，含缓冲 4.6–7.4 周，关键路径 3.6–5.6 周。P3 分解期望 6.0–7.9、P6 分解 8.0–13.0；触发条件 T1–T5 见 §11.4。阶段只用 `P0–P7`（含 `P4.5`）单一序列，旧「阶段 0–4」「Phase 0」按 §6.4 换算；本文 §9.2 的 A1–A18 与冻结契约 `docs/refactor/01-contract.md:716-735` 的 A1–A20 同名不同义，引用一律带「本文」或「契约」。

---

## 2. 当前基线及证据

### 2.1 两条交付线、四个可执行入口

**桌面线状态（v1.1 按决策 D1 改写）**：`README.md:8,13,23` 记 v0.1.53 是「最后一个独立桌面版」、`HANDOFF.md:950` 记 2026-10-29 拍板「Linux 版本不做」。**用户本任务明确要求桌面端支持 Linux 与 macOS，故 D1 = 复活桌面线**，覆盖上述旧拍板。下表四个入口保持，桌面 exe 行在 v1.1 中是活跃交付线（P6 排三平台打包）。版本事实对齐：`webai2api/__init__.py:8`=0.1.55 为开发态版本，`pyproject.toml:7`=0.1.53 为桌面安装包最后发布版本，二者不矛盾；D-1 的 version 基准取自构建注入值（P7 单一版本源），落地前以 `webai2api/__init__.py:8` 为准并记录差异。

```text
源码服务   python -m webai2api → uvicorn → create_default_app(headless=False)
           → /v1 + /admin + /system [+ /internal]（__main__.py 无条件传 token）
桌面 exe   run.py → 单实例锁 → Store → build_app(headless=False)
           → /v1 + /admin + /system + 托盘 + 系统浏览器面板（D1 复活，含 Linux/macOS）
sidecar    run.py --headless → build_app(headless=True)
           → /internal + /v1 + /health（必须带 internal_token）
插件       Magpie → plugin/index.mjs → sidecar.mjs 复用/下载/拉起 → /internal + /v1
```

| 入口 | 证据 | 备注 |
|---|---|---|
| PyInstaller 入口是 `run.py` | `webai2api.spec:80-82` 的 `Analysis(["run.py"])`【复核】 | 不是 `__main__.py` |
| headless 缺 token 直接抛错 | `app.py:99-100`【复核】 | `ValueError("headless 模式必须提供 internal_token")` |
| headless 只挂 `/internal`；admin/system 仅非 headless 挂 | `app.py:108-120`、`app.py:196-203`【复核】 | `/v1` 与 `/health` 无条件挂 |
| 源码入口绕过锁/备份/文件日志 | `__main__.py:16-43`【勘察】；`run.py:237-280`、`run.py:88-113`【复核】 | 两个源码进程可同时打开同一 DB、争同一端口 |
| 子进程分派 | `run.py:221-233`【复核】 | `--login`、`--relay-qwen` |
| 面板用系统浏览器 | `run.py:368-380`【勘察】 | 不是原生窗口；`README.md:199-201` 仍是旧描述 |

### 2.2 数据、凭证与权限边界

- 可写目录优先级：`WAPI_DATA_DIR` → exe 同级 `data/` → `LOCALAPPDATA` 或 `~`（`webai2api/paths.py:52-68`；回退实现 `webai2api/paths.py:35-38`【复核】）。
- SQLite 单连接、`check_same_thread=False`、进程内 `RLock`（`store.py:109-116`、`store.py:236-259`【复核】）；所有写走同一把锁。
- `accounts` 的 `auth_token` / `device_id` / `settings_token` / `cookie` 全是 `TEXT` 明文（`store.py:50-68`【复核】）。加密标识按目录分条检索：`command grep -rn "encrypt\|dpapi\|keyring\|fernet" --include=*.py webai2api/` → 0 命中，同命令对 `plugin/src/` → 0 命中；本机 shell 的 `grep` 是 ugrep 包装（`type grep` 显示 `-G --ignore-files --hidden -I`，按 `.gitignore` 跳目录），`command grep -rl encrypt .` 的 40 行命中全在 `.venv-*` 与 `plugin/bin/`（后者被 `.gitignore:47` 忽略，干净检出不存在）。故「无命中」只对 `webai2api/` 与 `plugin/src/` 源码成立，不能写「全仓」。
- `list_accounts` / `list_keys` 返回原始行（`store.py:271-279`、`store.py:363-372`【复核】）；`/state` 把 `keys` 原样下发（`admin_api.py:247`【复核】），账号走 `_safe_account` 只掩码 token、**保留 profile**（`admin_api.py:1518-1538`【复核】），profile 里有健康检查写入的邮箱/手机号（`health.py:94-95`、`:154`、`:337`【复核】）。
- 备份用 SQLite backup API 复制整库到 `data/backups`（`store.py:234-245`【复核】），备份同样是明文。
- 管理面鉴权：`_guard` 恒返回 `None`（`admin_api.py:144-149`；`:151-152` 是 `_json`）【复核】，注释写明 2026-11-28 已拍板「面板不再有密码/登录页，token 校验退役」，只剩 app 中间件的回环 IP + Host 白名单（`app.py:168-197`，403 在 `:191-196`，`_is_local_client` 在 `:165`）【复核】，且**没有 Origin 校验**。v1.1 只补回环 + Host/Origin 校验与 Key 掩码，不恢复密码流程（决策见 §11.3 Q-1）。

### 2.3 网关与调度

- 同步适配器 + 线程池：`run_in_threadpool` 在 `gateway.py:460,469,488,612,632` 等位置包裹存储与适配器调用【复核】。
- 会话粘性：6 小时 TTL、2000 上限（`gateway.py:334-337`、`gateway.py:424-449`【勘察】）。
- 换号上限 5（`gateway.py:449`、`gateway.py:630`【复核】）；v1.1 统一为 `ATTEMPT_BUDGET_TOTAL = 5`（换号 + 同号重试 + 适配器内部重试共用，§7.11），`MAX_ACCOUNT_TRIES` 在 P4 被取代。
- 取消语义：客户端断开只置 `cancelled` 并 `raise`，没有回调适配器 `abort`（`gateway.py:868-873`【复核】）。
- 首块判据：`_take_until_content` 的预算是「任一打满就返回 prefix 继续，prefix 非空即成功」，注释明确这是为了不误杀 DeepSeek 429 重试流（`gateway.py:1217-1231`【复核】）。这是经过复审的刻意决定，不能简单改成「仅心跳就换号」。
- 错误分类已有 auth/banned/rate/content/network/server/internal（`gateway.py:242-266` 起【复核】），缺 quota 与 challenge 两类。
- `usage_log` 现有列：ts、key/account、provider、model、tokens、status、latency、first_token、error_code（`store.py:51-67`【复核】）；加列走 `PRAGMA table_info` + `ALTER TABLE` 的迁移循环（`store.py:126-131`【复核】）。

### 2.4 供应商的实际形态

供应商是 **4 个内置网页适配器（deepseek/chatglm/kimi/qwen，`providers.py:61-63`）+ 2 类通用接入（openai_compat 自定义站点、recorded HAR 回放，按账号 `profile.recording` 分派，`providers.py:245-292`）**，元宝是 P5 目标（经 `web_providers()` 追加、默认关闭）。完整能力矩阵（接入形态/登录态/会话/真流式/工具调用/图片上行/会话清理/账号级 egress）与逐项证据统一维护在 **§8.1**，本节不再并列第二份表，避免漂移。

### 2.5 面板与插件

- 面板是 3387 行单文件、**2 个内联 script + 1 个外链**（`command grep -n "<script" webai2api/web/index.html` 恰得 `9`（内联）、`27`（外链 `hyalite.js?v=0.1.53.4`）、`845`（内联）；`wc -l` = 3387）【复核】；框架关键字在已检索范围无命中【勘察】。
- 面板把 provider、模型、限额再写一遍【勘察】；新增模型要改多处。
- 插件声明四平台并生成单一 `webai2api` provider（`plugin/src/providers.mjs:3-80` 定义 `PLATFORMS`；`:102-132` 是 `COMBINED_ID`/`PLATFORM_ORDER`/`combinedModels`/`combinedConfigEntry`；`:135-153` 是 `MODEL_PREFIXES`/`MODEL_FALLBACKS`）【复核】；默认 sidecar 端口 18321（`plugin/index.mjs:72-73`【勘察】）。
- 插件推理能力判断有真值 bug：`...(m.capabilities?.reasoning ? { reasoning: true } : {})`，而后端 `reasoning` 是 `{supported: bool}` 对象，恒真（`plugin/index.mjs:602-612`；`providers.py:184-190`）【复核】。
- sidecar 下载 URL 写死 win64、只查前两字节 `PK`、解压后强制找 `webai2api.exe`（`plugin/src/sidecar.mjs:87,96-114`【复核】）；**复用判定是两步**：`sidecar.mjs:186-187` 注释明写「只看 /health 会把端口被占、token 不同误判成可复用」，`isUsableSidecar`（`:194-209`）先 `GET /health` 要 200 且 `version` 为字符串，**再**带 `Bearer` 调 `GET /internal/accounts` 要 200 且 `ok===true`（`sidecar.mjs:196-211`【复核】）。v1 的「只判字符串」是被推翻的说法，已删除。
- 插件通过环境变量 `WAPI_INTERNAL_TOKEN` 与 `WAPI_DATA_DIR=<dataDir>/data` 拉起 sidecar（`sidecar.mjs:246-250`【复核】）；插件自己读写的 token 是 `<dataDir>/internal-token`（`sidecar.mjs:228-243`【复核】）。**正常 spawn 链路不会 401**，因为 token 走环境变量；分裂只发生在手工 headless / 换启动器场景——**这仍是 P1 必须先修的项**，统一路径、幂等迁移与权限验收见 §5.9 与 §9.1 P1（本文 A9 必须限定「同一 `WAPI_DATA_DIR` 下两种启动拿到同一 token」）。

### 2.6 构建、发布与版本

- PyInstaller onedir、`console=False`、hiddenimports 含 `webview.platforms.edgechromium`/`clr_loader`/`pythonnet`（`webai2api.spec:59-78,104`【勘察】）。
- CI 只 Windows：`build-release.yml:26`、`plugin-test.yml:12,27`【复核】；tag 只匹配 `v*`（glob `- "v*"` 在 `build-release.yml:6`，`:5` 是 `tags:`）【复核】；产物固定 `webai2api-win64.zip`（`:71,78,105`）【复核】。
- **插件 CI 是两个 job，口径不能合为「14 个文件」**：`plugin-test.yml:10-23` 的 `plugin` job 跑 `node --test`（`working-directory: plugin`），覆盖 `plugin/test/` **6 个** `*.test.mjs`（`ls plugin/test | wc -l`=6，本轮未复跑）；`:25-40` 的 `sidecar` job 跑 **14 个** `tests/test_*.py`（硬编码列表，`:38-40`）。仓库共 104 个 `tests/test_*.py`（v1.0 轮 `ls | wc -l` 实测）【复核】。两数不得互换。
- 发布 workflow 没有 pytest step【复核】。
- 版本四轨：`pyproject.toml:7`=0.1.53、`webai2api/__init__.py:8`=0.1.55、两份 `package.json:3`=0.3.1、sidecar pin `plugin-v0.1.27`（`plugin/src/sidecar.mjs:10-11`）【复核】。

### 2.7 复核索引（全文唯一证据表，原 §2.7 与附录 A 合并）

本表取代 v1 的 §2.7 复核表与附录 A 断言索引：一行一条断言，比较项放在「复核方式」与「结果」两列，锚点放在证据列；正文引用只写 E 编号。编号不复用、不重排；断言被推翻时保留原行，把结果改为「推翻 + 正确表述」。

| # | 断言 | 复核方式 | 结果 | 证据 |
|---|---|---|---|---|
| E-01 | 千问中继手工拼 `Authorization`/`Version`/`source` | 读 `webai2api/qwen_relay.py:193-206` | 成立 | `webai2api/qwen_relay.py:195-206` |
| E-02 | 千问中继 token 为空即放行 `/chat`、`/delete`、`/shutdown` | 读 `webai2api/qwen_relay.py:534-543` | 成立（fail-open） | `webai2api/qwen_relay.py:536-543` |
| E-03 | 千问中继每 30s 把页面 token 写回账号行 | 读 `webai2api/qwen_relay.py:806-813` | 成立 | `webai2api/qwen_relay.py:808-813` |
| E-04 | 中继无账号级 egress 注入 | `grep -n "os.environ\|WEBVIEW2_ADDITIONAL" webai2api/qwen_relay.py` 无输出 | 成立 | `webai2api/qwen_relay.py` 全文 |
| E-05 | 中继状态文件写入未设权限 | 读 `webai2api/qwen_relay.py:68-75` | 成立（无 chmod） | `webai2api/qwen_relay.py:71-75` |
| E-06 | 登录成功判据必须抽到非空 `auth_token` | 读 `webai2api/login_webview.py:536-546` | 成立（空 token 在 :545-546 `continue`） | `webai2api/login_webview.py:538-546` |
| E-07 | 登录成功把合并后的 cookie 与凭证写入账号行（所有 provider） | 读 `:588-596` 构字段、`:626` 落库 | 成立 | `webai2api/login_webview.py:626` |
| E-08 | 非 qwen 登录结束删整个 profile 目录 | 读 `webai2api/login_webview.py:692-700` | 成立 | `webai2api/login_webview.py:694-699` |
| E-09 | `GenericPseudoClient` 全分支不写 `[DONE]` | `grep -n "\[DONE\]" webai2api/transport.py` 无输出 | 成立 | `webai2api/transport.py:204-238` |
| E-10 | 适配器事件类型为四类 | 读 `webai2api/transport.py:28-32` | 成立 | `webai2api/transport.py:30` |
| E-11 | `_normalize` 按已知键白名单重建，v2 的 `platforms`/per-model 对象会被丢弃 | 读 `webai2api/models_config.py:85-137` | 成立 | `webai2api/models_config.py:101-137` |
| E-12 | `register_provider` 会替换同 provider 旧前缀 | 读 `webai2api/models_config.py:237-241` | 成立 | `webai2api/models_config.py:239-241` |
| E-13 | 未知模型原样透传（已知才直接返回） | 读 `webai2api/models_config.py:307-322` | 成立 | `webai2api/models_config.py:319-322` |
| E-14 | provider 兜底 deepseek | 读 `webai2api/providers.py:55`、`:163-173` | 成立 | `webai2api/providers.py:55` |
| E-15 | capabilities 形状 `input/output` + `reasoning{supported}`；vision 白名单只含 deepseek/chatglm | 读 `webai2api/providers.py:183-191` | 成立 | `webai2api/providers.py:185-190` |
| E-16 | 额度只有平台级 `DEFAULT_LIMITS`，无 per-model | 读 `webai2api/providers.py:22-27`、`:193-194`、`:359-367` | 成立 | `webai2api/providers.py:22-27` |
| E-17 | 插件 reasoning 真值判断恒真 | 读 `plugin/index.mjs:602-612` | 成立 | `plugin/index.mjs:605` |
| E-18 | sidecar 下载 URL 固定 win64、只校验前两字节 `PK` | 读 `plugin/src/sidecar.mjs:85-103` | 成立 | `plugin/src/sidecar.mjs:87,96-100` |
| E-19 | sidecar 复用判定 | 读 `plugin/src/sidecar.mjs:194-211` | 原表述推翻：实为两步（version 是字符串 + 带 token 调 `/internal/accounts` 成功） | `plugin/src/sidecar.mjs:196-211` |
| E-20 | internal-token 路径分裂 | 读 `plugin/src/sidecar.mjs:227-244` 与 `webai2api/internal_token.py:26-46` | 成立（插件读写 `<dataDir>/internal-token`，Python 读 `WAPI_DATA_DIR/internal-token`） | `plugin/src/sidecar.mjs:229-234` |
| E-21 | 管理面 `_guard` 恒返回 `None` | 读 `webai2api/admin_api.py:144-149` | 成立 | `webai2api/admin_api.py:149` |
| E-22 | `/state` 原样下发 keys | 读 `webai2api/admin_api.py:247`、`webai2api/store.py:363-372` | 成立 | `webai2api/admin_api.py:247` |
| E-23 | 账号四列凭证明文 TEXT | 读 `webai2api/store.py:50-68` | 成立 | `webai2api/store.py:22-27` |
| E-24 | 备份整库复制、无列过滤 | 读 `webai2api/store.py:234-245` | 成立 | `webai2api/store.py:202` |
| E-25 | usage 新列走 `PRAGMA table_info` + `ALTER TABLE` 循环 | 读 `webai2api/store.py:158-164` | 成立 | `webai2api/store.py:126-131` |
| E-26 | 托盘与自启按 `os.name` 门禁 | 读 `webai2api/tray.py:86-97`、`webai2api/autostart.py:22-23` | 成立 | `webai2api/autostart.py:23` |
| E-27 | egress 按 `os.name` 门禁 | 读 `webai2api/egress.py:89,196,220` | 成立 | `webai2api/egress.py:89` |
| E-28 | `openai_compat` 直连 `urllib`、不走 egress | 读 `webai2api/adapters/openai_compat/client.py:67-82` | 成立 | `webai2api/adapters/openai_compat/client.py:66-82` |
| E-29 | recorded 走 egress、攒全再切、`cred_slots` 已实现 | 读 `webai2api/adapters/recorded/client.py:153-160,176-190,194-209` | 成立；并更正原文「无通用凭据槽位」 | `webai2api/adapters/recorded/client.py:182-186` |
| E-30 | DeepSeek 专用池只比 `updated_at`，refresh 直接 `clear()` 不 dispose | 读 `webai2api/adapters/deepseek/pool.py:188-215` | 成立（`clear()` 在 :214） | `webai2api/adapters/deepseek/pool.py:197-198,214` |
| E-31 | 通用池比较 health/auth_token，refresh 逐个 dispose | 读 `webai2api/adapters/base.py:241-249,266-278` | 成立 | `webai2api/adapters/base.py:242-249` |
| E-32 | Kimi 未知模型回落 `DEFAULT_INTERNAL_MODEL` | 读 `webai2api/adapters/kimi/client.py:305-318` | 成立（兜底在 :317-318） | `webai2api/adapters/kimi/client.py:317-318` |
| E-33 | chatglm/kimi/qwen 各一份 `_conv_key` 与 `_throttle_wait` | `grep -n` 检索两函数名，命中 chatglm 707/943、kimi 472/727、qwen 362/551 | 成立 | `webai2api/adapters/kimi/client.py:472`、`webai2api/adapters/qwen/client.py:362` |
| E-34 | 健康检查把邮箱/手机号写进 profile | 读 `webai2api/health.py:94-95,154,337` | 成立 | `webai2api/health.py:94-95` |
| E-35 | 版本四轨 | 读 `pyproject.toml:7`、`webai2api/__init__.py:8`、`package.json:3`、`plugin/package.json:3`、`plugin/src/sidecar.mjs:10-11` | 成立 | `pyproject.toml:7` |
| E-36 | CI 只在 `windows-latest`；发布 workflow 无 pytest step | 读 `.github/workflows/build-release.yml:26`、`.github/workflows/plugin-test.yml:12,27`；`grep pytest .github/workflows/build-release.yml` 无输出 | 成立 | `.github/workflows/build-release.yml:26` |
| E-37 | GLM 工具轮传 `allow_promote=False`，Kimi/Qwen 未传 | 读 `webai2api/adapters/chatglm/client.py:1773`、`webai2api/adapters/reasoning_bridge.py:20-40` | 成立；行号更正：713-725 是 `_tool_salt` | `webai2api/adapters/chatglm/client.py:1773` |
| E-38 | 网关 router 由 `app.py:216` include，路由定义在 gateway 内 | 读 `webai2api/app.py:216`、`webai2api/gateway.py:457,920,925` | 成立 | `webai2api/app.py:216` |
| E-39 | PyInstaller 入口是 `run.py` | 读 `webai2api.spec:80-81` 的 `Analysis([run.py])` | 成立 | `webai2api.spec:80-81` |

### 2.8 未验证边界

- 未运行任何测试、构建、服务、WebView2、Magpie 宿主或上游请求；本文所有运行态结论均为静态推导。
- 未联网核对 GitHub Release 资产、tag、签名状态；未确认 `plugin-v0.1.27` 是否存在、是否只有 win64。
- 未在 macOS/Linux 上运行 pywebview、pystray、进程树、代理探测；这些分支的行为来自代码路径与依赖元数据。
- 未复现「Kimi/Qwen 思考顶正文导致 agent 停摆」的真机场景；依据是 `reasoning_bridge.py` 的实网注记（2026-12-04）。
- 未取得元宝登录态，未发送任何元宝对话请求；元宝协议字段全部来自第三方公开源码，属待验证假设。
- 用户协议条款正文本轮未取得（SPA 壳），条款号待复核。

---

## 3. 目标与非目标

### 3.1 目标

1. `/v1/models`、`/v1/chat/completions`、`/v1/messages` 现有字段与流式语义保持兼容，并可回放验证。
2. 模型/平台/能力/限额单源：Python、面板、插件、opencode 片段只消费同一份目录。
3. 供应商适配层统一 SPI：新增一家网页站只写协议差异，不复制节流、会话、重试。
4. 新增元宝网页渠道，作为第 5 个内置网页适配器，复用受控浏览器会话模型。
5. Windows 完整功能；Linux/macOS 交付桌面包、面板与至少一家网页登录可跑（决策 D1，用户明确要求桌面端支持 Linux/macOS），浏览器后端按 capability 表逐项声明（macOS cocoa 单账号/整库隔离、Linux WebKitGTK 单一路线），并有 D-1…D-9 桌面 DoD 验收（§6.1.3）。
6. 发布可复现、可校验、可回滚。
7. 管理面、凭据、备份、日志达到「同机单用户可接受、同机多用户有明确边界」的水平。

### 3.2 非目标

- 不重写为其他语言，不引入 Rust/Go/Node 重写核心。
- 不做多租户 SaaS、不做公网管理面、不做跨账号额度规避。
- 不移除或改语义现有 `/v1` 与 `/v1/models` 字段；只允许新增可选字段，内部 `/internal` 协议可独立演进。
- 不在本设计里承诺「非 Windows 桌面体验与 Windows 完全等价」。
- 不以元宝官方对话 API 为前置条件；官方开放的是搜索类接口与混元 OpenAI 兼容端点，元宝消费端会话走网页渠道设计。
- 不对任何模型质量、限额做无证据断言；一切以自有账号实测与官方页面为准。
- 不在本文件内执行任何代码改动、安装或发版。

### 3.3 硬约束

1. `WAPI_DATA_DIR` 兼容入口保留（插件隔离依赖它）。
2. headless 模式绝不挂 `/admin`、`/system`（`app.py:196-203`）。
3. 插件只依赖 `/internal` 与 `/v1` HTTP 契约，不 import Python、不读 SQLite。
4. 元宝渠道默认关闭、Windows 首发、由用户显式启用。
5. 所有对外错误响应只回 `request_id`，不回原始异常文本。

---

## 4. 推荐技术路线及取舍

| 领域 | 现状 | 推荐 | 替代方案与取舍 |
|---|---|---|---|
| 语言/运行时 | Python ≥3.12；Node ≥18 ESM | **保留** | 换 Go/Rust：并发与分发更好，但 PoW/Connect 帧/WebView 中继/工具桥全部重写，排除 |
| Web 框架 | FastAPI + uvicorn | **保留**，补 Pydantic v2 请求/响应模型 | 换 Litestar/Flask：收益小、迁移面大 |
| 并发 | 同步适配器 + `run_in_threadpool` | **短期保留**；抽 `Executor` 接口与每账号信号量；只对元宝中继/新 HTTP 客户端用异步 | 立刻全量 async：同时改协议与并发模型，回归不可定位 |
| HTTP 客户端 | `curl_cffi`（指纹站）+ `urllib`（兼容站） | 统一 `HttpTransport`：需要 TLS 指纹的用 curl_cffi，普通站点用 httpx；egress 下沉 | 全量 httpx：失去指纹，网页站大概率被拒 |
| 存储 | SQLite 单连接 + RLock + WAL | **保留 SQLite**；短事务 + 单写者队列；`schema_version` + 迁移前快照 | Postgres：单机桌面增加部署负担 |
| 配置 | `models.json` v1 | **schema_version: 2 + 保真序列化 + 迁移函数** | YAML/TOML：团队已用 JSON，收益为零 |
| 前端 | 3387 行单文件 | **先契约化再拆分**：固化 `/state` 与写接口响应，删除本地模型/限额表；构建工具单独立项 | 立刻 React/Vite：无现成管线，收益不确定 |
| 桌面壳 | 系统浏览器 + 托盘 | **保留浏览器面板**；托盘改能力探测；macOS 用 LSUIElement 菜单栏 | 改原生窗口：产品形态变更，单独立项 |
| 浏览器承载 | WebView2 | **抽 `BrowserEngine`**：Windows WebView2；macOS cocoa；Linux WebKitGTK/QtWebEngine | 内嵌 CEF：体积与签名成本高 |
| 打包 | PyInstaller onedir | **保留 onedir**；按平台拆 spec；macOS BUNDLE、Linux AppImage/deb | onefile：启动慢、误报高 |
| 插件 | Node ESM，运行期下载 sidecar | **保留**；manifest + sha256 + 平台资产选择 | 随 npm 内置二进制：多平台包体积爆炸 |
| 测试 | pytest 104 文件；node:test | **pytest + node:test + 契约矩阵 + fixture** | 新框架无必要 |
| 可观测 | 文件日志（仅 exe） | **结构化 JSONL + request id**，本地留存 | OpenTelemetry 全链路：桌面场景过重 |
| 版本 | 四轨漂移 | **单一版本源 + 构建注入 + 一致性检查** | 手工同步：已证明会漂移 |

---

## 5. 目标架构与接口边界

### 5.1 模块与责任

| 模块 | 责任 | 依赖 | 明确不依赖 | 迁移来源 |
|---|---|---|---|---|
| `bootstrap` | 单实例锁、日志、WAL checkpoint、迁移前备份、优雅退出 | platform、storage | FastAPI 路由 | `run.py:237-280` |
| `RuntimeProfile` | 三种模式的显式路由集合与线程启停 | bootstrap | 插件 | `app.py:91-244` |
| `Storage` | 连接、短事务、迁移、备份、权限、敏感列 | platform | provider | `store.py` |
| `ModelRegistry` | 平台/模型/前缀/能力/限额/内部映射，唯一权威 | storage | gateway | `providers.py` + `models_config.py` |
| `ProviderRegistry` | 池构造与按模型选择 | ModelRegistry、adapters | HTTP 协议 | `providers.py:219-292` |
| `Gateway` | `/v1` 协议、鉴权、SSE 编码、错误映射 | dispatcher、usage | 站点字段 | `gateway.py` |
| `Dispatcher` | 选号、粘性、冷却、尝试预算 | ProviderRegistry | 具体站点 | `gateway.py:424-672` |
| `Adapter SPI` | login/ensure_session/send/abort/close + 能力声明 | HttpTransport、BrowserSessionHost | 网关 | `transport.py` + `adapters/*` |
| `ToolPipeline` | 注入、扣留、解析、白名单、回填 | Adapter SPI | provider 内部 | `tools/pipeline.py`、`adapters/tool_bridge.py` |
| `PlatformCapabilities` | 平台的凭据模式、登录模式、profile 保留策略、宿主类型；登录、选号、健康检查、面板共用这一份 | ModelRegistry（P2 落地后读 `platforms`） | gateway、adapters | 新增 `webai2api/platform_caps.py`（代码常量表，不受 models.json 覆盖） |
| `BrowserSessionHost` | 每账号浏览器会话进程的生命周期、状态文件、`/chat`/`/stop`/`/health` 契约、profile 独占与回收 | platform、Storage（只读凭证同步）、PlatformCapabilities | 业务协议、SSE 编码 | `qwen_relay.py`（1172 行）泛化，P4.5 交付 |
| `ProfileIdentity` | 登录态身份锚：探针结果 → 加盐摘要，跨账号冲突检测 | BrowserSessionHost、Storage | 上游协议 | 新增 `webai2api/identity.py` |
| `Admin/Web` | 本地面板、Key、账号、设置、日志视图 | Storage、ModelRegistry、PlatformCapabilities | 上游协议 | `admin_api.py`、`web/` |
| `PluginBridge` | 插件与 sidecar 的 `/internal` 协议 | sidecar 进程 | 内部 SQLite | `plugin/` |

**BrowserSessionHost v1 契约（P4.5 交付，H-06）**：目录 `webai2api/browser_session/`（`__init__.py`/`state.py`/`server.py`/`runtime.py`/`manager.py`/`drivers/{base,qwen,yuanbao}.py`/`spike.py`）。`qwen_relay.py` 保留为薄壳，不得删除 13 个被引用符号（`state_path`/`read_state`/`write_state`/`clear_state`/`relay_token`/`stop_relay`/`stop_all_relays`/`RelayManager`/`start_memory_guard`/`relay_tree_rss_mb`/`_should_recycle`/`_health_payload`/`run_qwen_relay`，被 `adapters/qwen/client.py:641`、`run.py:229`、`admin_api.py:694`、`tests/test_qwen_memguard.py:9` 引用）。进程状态机 absent→spawning→ready→busy→stale→stopping；单实例用「进程内锁 + 跨进程锁文件 `data/relay_state/<account_id>.lock`」双保险；状态文件 `pid/port/provider/started_at/token` 五键原样保留，新增 `kind/login_ok/page_build/stop_capable/egress_mode/host_version`（只加不改），POSIX 0600；HTTP 契约 `/chat`/`/stop`/`/health`/`/shutdown`/`/delete` 全部要求 `X-Relay-Token`；SSE 事件**恰好五类** `meta/delta/reasoning/done/error`（`adapters/qwen/client.py:855-915` 只解析这五种，新增第六种会被静默丢弃），`req_id` 在 `meta` 首帧回显、终帧后进 60s 幂等窗口。P5 不允许新增第二份 `webview.create_window` 或第二份 `ThreadingHTTPServer`（Y-05 用 grep 断言计数分别为 2 与 1）。

### 5.2 依赖方向（硬规则）

```text
Gateway → Dispatcher → ProviderRegistry → Adapter SPI → HttpTransport / BrowserSessionHost
Admin  → Storage / ModelRegistry
Plugin → /internal + /v1（只走 HTTP，不读 SQLite，不 import Python 模块）
ModelRegistry ← 所有展示层（面板、插件、opencode 片段）
```

边界规则：适配器只暴露归一事件，不把站点字段泄进网关；`Storage` 不做业务判断；`ModelRegistry` 不直接发请求。

### 5.3 对外 `/v1` 契约

- 路由保持：`/v1/models`（`gateway.py:457`）、`/v1/chat/completions`（`:920`）、`/v1/messages`（`:925`）【复核】。
- 鉴权：`Authorization: Bearer <api_key>`；Key 行含账号/模型范围【勘察】。
- 归一请求 `ProtocolRequest`：`protocol/model/messages/stream/tools/tool_choice/采样参数/key_id/request_id/session_hint`。
- 归一响应 `ProviderResponse`：事件迭代器 + `usage` + `finish_reason` + `upstream_meta`。
- 归一记账 `UsageRecord`：`request_id/key_id/provider/model/account_id/attempts/retry_reasons/model_effective/fallback_hops/upstream_status/first_token_ms/tokens_in/out/outcome`。`model` 记请求模型（面板统计口径不变），`model_effective` 记实际服务模型，`fallback_hops` 记跳转次数（§5.7 规则 8/§8.5）。`attempts/retry_reasons` 走 `store.py:126-131` 的 ALTER 循环加列，与 `model_effective/fallback_hops` 同批迁移、同批 INSERT（`store.py:455-474` 的列清单须同步）。
- **兼容红线**：`/v1/models` 的 `capabilities` 继续是 `{input: [...], output: [...], reasoning: {supported: bool}}`（`providers.py:184-190`）【复核】，`limit` 继续是 `{context, output}`；新增信息只放在既有对象的字段值或新增可选键里，opencode 片段继续读 `caps["input"]`（`opencode_config.py:131-136`）【复核】。

### 5.4 SSE 与终止契约

**v1.1 变更摘要（H-01/R-5）**：v1.0 把终止帧收归网关单一出口并统一要求各分支「必须写终止帧」，这与冻结件 `docs/refactor/01-contract.md:724-726`（契约 A9/A10/A11）、`:735`（契约 A20）冲突。v1.1 拆成**两套协议各自定义**：OpenAI 面网关只做「缺则补一次」，Anthropic 面终止帧继续由 translator 唯一产出、error 后不补。契约 A9/A10/A11 定性为**修订**（逐字替换稿见本节末），契约 A20 **保留**。

**唯一写者原则（H-03）**：客户端可见的 `data: ...\n\n` 只由 `webai2api/adapters/wire.py::SseWriter` 产出。适配器只产 `Event`，网关只透传，两者都不拼 JSON 帧。v1 原文「各分支必须写终止帧」与「禁止各分支自行拼终止帧」的矛盾按此消解：**适配器不写帧，编码器写且至多写一次**。P3 在适配器边界调用编码器（`gateway.py:1070` 生产调用点不动），P4 上移到网关；A5 判定从 P3 移到 P3×P4 合并门 M-1。

#### 5.4.1 三条冻结契约的处置

| 冻结断言 | 原文位置 | 处置 | 修订后措辞要点 | 替代验收 |
|---|---|---|---|---|
| A9 逐字节透传 | `01-contract.md:724` | **修订**（「保留」是错判） | A9-prime：响应体 = 适配器产出行逐字节拼接；网关只允许在末尾追加 ①正常 EOF 处 0 或 1 条 `data: [DONE]`；②前缀后上游抛异常处 1 条 error 块 + 0 或 1 条 `data: [DONE]`；带内 error 块之后不追加 | W-01 + W-02 + W-03 |
| A10 不补 `[DONE]` | `:725` | **修订（不可保留）** | A10-prime：网关仅在正常 EOF、且此前未转发过 `[DONE]`、且未收到带内 error 块时补一次；异常分支合计至多一次；取消分支 0 次 | W-02 / W-03 / W-04 / W-09 |
| A11 异常 error + DONE + mark_bad | `:726` | **连带修订** | A11-prime：前缀已发后适配器抛异常 → error 块 + 至多 1 条 DONE，并对未终止的流 `mark_bad`；若此前已转发 DONE 则不追加任何帧、记 `error:post_done` 且不 `mark_bad` | W-03 |
| A20 error 后无 `message_stop` | `:735` | **保留（逐字不动）** | 不改编，只补测边界：`finish()` 在 `_errored` 时 `return []`（`anthropic_adapter.py:482-483`），补 `message_stop` 会让严格客户端把错误轮当成功轮收尾 | W-05 / W-06 / W-08 |

**为什么 A10 必须修订**：`recorded`/`GenericPseudoClient` 路径在 `yield chunk({}, finish='stop', ...)`（`transport.py:238`）与 tool_calls 分支（`:231`）后直接结束生成器，全文无 `[DONE]`，保留原文意味着这些路径永远无结束标记。**定性纠正**：A10-prime 相对 A10 是**放宽**（禁止追加 → 允许至多一次），不是「更强」；补偿是新增「唯一性 + 触发条件封闭」两条约束，代价是 `recorded` 路径字节变化，须新基准。

#### 5.4.2 责任表（两套协议）

| 场景 | OpenAI 形状 `/v1/chat/completions` | Anthropic 形状 `/v1/messages` |
|---|---|---|
| 正常结束、适配器自产 DONE | 原样透传，计数 1，网关 0 追加 | 不适用 |
| 正常结束、适配器未产 DONE | 网关在 EOF 追加**恰好 1 条** | `finish()` 产 `message_delta` + `message_stop` |
| 前缀后适配器抛异常 | error 块 + 恰好 1 条 DONE（若已见 DONE 则 0 帧） | 只出 `event: error`，无 `message_stop` |
| 上游带内 error 块 | 透传 error 块，**不追加以 error 结尾的任何终止帧**（error 即终止） | `_errored=True`，`finish()` 返回空 |
| 客户端取消 | 0 帧 | 0 帧 |
| 适配器连发 2 条 DONE | 透传 2 条（不改写），记 `done_repeated` | 不适用 |

#### 5.4.3 OpenAI 规则 R1–R9

- **R1（A9-prime）** 网关不改写任何已转发片段：不重排、不 trim、不合并、不去重、不改分隔符。
- **R2（A10-prime）** 补帧唯一触发：`while` 正常退出（收到 `_DONE` 哨兵）、`done_seen == 0`、`error_terminated == False`，三条同时满足才追加 `data: [DONE]` 加两个 LF。
- **R3** 唯一性：任何路径下网关追加的 DONE 计数 ≤ 1。
- **R4（A11-prime）** 异常分支：未终止时先 `_apply_failure`（冷却与计数不能丢）再产 error 块 + DONE；`terminated` 已置位时改 `status='error:post_done'`、不 `_apply_failure`、不追加任何帧。
- **R5** 已发 DONE 后再抛：只记 `error:post_done` + 日志，不再惩罚一个已完整交付的账号。
- **R6** 带内 error 块（前缀成功后）：网关识别 `obj.get('error')` 时调 `guard.mark_in_band_error()`，此后 EOF **不补 DONE**（OpenAI 客户端见到 DONE 会把错误对象当正常收尾吞掉）；现状 `gateway.py:834` 是识别点。
- **R7（原 R6）** 适配器重复 DONE：原样透传（受 R1 约束），`done_repeated += 1`，**不许去重**。
- **R8（原 R7）** 取消：`CancelledError`/`GeneratorExit` 直接 raise，收尾不可达 → 0 帧；usage 记 `cancelled`（`except` 起于 `gateway.py:865`，`status='cancelled'` 在 `:871`）。
- **R9（原 R8）** 心跳与预算：`: keepalive` 注释行透传、不计入首块。**纠正**：v1 写的 `keepalive_only` 指标全仓零命中，**不存在「维持原样」**；本轨道把它登记为 P4 待实现项：`_take_until_content`（`gateway.py:1217` 定义，预算实现在 `:1233` 之后）打满预算继续返回前缀时计数一次。

#### 5.4.4 Anthropic 规则 S1–S7

- **S1** 终止帧唯一生产者是 `AnthropicStreamTranslator.finish()`（`anthropic_adapter.py:481-528`，`message_stop` 在 `:528`）；`/v1/messages` 分支不得写任何终止帧，更不得写 `[DONE]`。
- **S2** 正常结束：`content_block_stop` → `message_delta` → `message_stop` 各一次。
- **S3** 带内 error：`feed()` 先 `_start_events()` 再判 `obj.get('error')`（`:415-421`）。error 在前 → `message_start, error`；error 在后 → `message_start, content_block_start, content_block_delta, error`。都没有闭合块。冻结，不许补。
- **S4** 前缀后适配器抛异常：网关产 error 块 + DONE，在 `/v1/messages` 侧被 `gateway.py:1031` 过滤掉 DONE，translator 只出 `event: error`。
- **S5** 幂等（新增 `_finished`）：`feed()` 在 `_errored or _finished` 时返回空并 `after_finish_frames += 1`（迟到帧不许静默消失）；`finish()` 第二次返回空。
- **S6** 取消：不写终止帧。
- **S7** 内层生成器直接抛（非 error 块）：保持现状不补帧，记 `anthropic.stream_aborted`；改字节需新基准，列为 P6 前独立项。

#### 5.4.5 落点与关键代码

新增 `webai2api/stream_terminal.py`，含 `OpenAITerminalGuard`（字段 `done_seen/done_repeated/post_done_events/synthesized/terminated/error_terminated`，方法 `observe/mark_in_band_error/at_eof/at_error`）与 `AnthropicTerminalObserver`（只观测不产出）。`_split_sse_events` 从 `gateway.py:1123` 搬入后，gateway 用 `from .stream_terminal import split_sse_events as _split_sse_events` 复用**同一个函数对象**（不写副本），`tests/test_sse_split.py` 的既有导入因此仍指向同一实现。

网关接入（`gateway.py:763` 的 `gen()`）：`guard = OpenAITerminalGuard()` 放函数体首行；异常分支（`:806-812`）改为「`guard.terminated` 则 `status='error:post_done'` 且不 `_apply_failure`、不追加任何帧，否则 `_apply_failure` 后 `for tail in guard.at_error(msg): yield tail`」；带内错误点（`:834`）加 `guard.mark_in_band_error()`；正常收尾 `for tail in guard.at_eof(): yield tail` 放在 `try` 内、`while` 之后、`except` 之前（放到 `except` 之后会在 `GeneratorExit` 后再 yield，必抛 `RuntimeError: async generator ignored GeneratorExit`）。

translator 改动（`anthropic_adapter.py:329` 初始化、`:415`、`:481`）：新增 `self._finished = False` 与 `self.after_finish_frames = 0`；`feed()` 在 `_errored or _finished` 时若 `_finished and obj.get('choices')` 则 `after_finish_frames += 1` 后返回空；`finish()` 在 `_errored or _finished` 时返回空。

`ProviderCapabilities` 字段（P3 契约测试用，不参与运行时补帧）：仓库目前**没有** `ProviderCapabilities`（`grep -rn ProviderCapabilities` 零命中，只有 `providers.py:175` 的 `def model_capabilities(model) -> dict`）。先新增类型别名 `class ProviderCapabilities(TypedDict): sse_terminal: Literal['done','none']`，声明值必须等于适配器直连观测值。

#### 5.4.6 指标

| 指标 | 维度 | 触发点 | 验收 |
|---|---|---|---|
| `terminal.synthesized` | provider、model（用 `gateway.py:617-624` 的 `base` 字段；仓库无 `request_id`，不得假造） | `at_eof`/`at_error` 置位 | W-10 |
| `terminal.done_repeated` | 同上 | `done_seen > 1` | W-07、W-10 |
| `terminal.post_done_events` | 同上 | 首个 DONE 之后其它 data 事件 | W-07 |
| `terminal.error_terminated` | 同上 | `mark_in_band_error()` | W-09 |
| `anthropic.after_stop` | provider、model | `AnthropicTerminalObserver` 与 `after_finish_frames` | W-06 |
| `anthropic.stream_aborted` | provider、model | S7 异常路径 | Y-02 |

落点：`stream_terminal.py` 内模块级 `_COUNTERS: dict[str,int]` + 每条一次 `logger.warning('terminal.%s ...')`；`/health` 暴露（P4）。**不进 `usage_log` 表**，避免与存储轨道撞表结构。

#### 5.4.7 冻结件勘误清单（P4 落地时逐字替换）

| 位置 | 现状原文 | 必须替换为 |
|---|---|---|
| `01-contract.md:284` | 「网关不补 `[DONE]`（探针 C4=true）」 | 同句后追加：「v1.1 起：正常 EOF 且此前未转发过 `[DONE]` 时补一次，见 A10-prime；带内 error 块之后不补。」 |
| `:724`（A9） | 「流式响应体等于适配器产出行的逐字节拼接」 | A9-prime 全文（见 5.4.1） |
| `:725`（A10） | 「网关不主动追加 `[DONE]`」 | A10-prime 全文 |
| `:726`（A11） | 「前缀已发后异常 → error 块 + `[DONE]` 并 `mark_bad`」 | A11-prime 全文 |

**回归门**：新建 `.github/workflows/contract-golden.yml`（`contract-replay` job 跑两条 golden 命令，`contract-selfcheck` job 每日重录），`build-release.yml` 加 `contract` job 并给 `build` 加 `needs: contract`。**入库前置（P0）**：`.gitignore:15` 的 `/tools/` 删除改为 `/tools/shots/`、`/tools/public_key.txt`、`/tools/*.log` 三条窄规则，`git add tools/golden_openai tools/golden_anthropic fixtures/golden docs/refactor`；自检 `git ls-files ... | wc -l` ≥ 20 且 `git check-ignore -v tools/golden_openai/replay.py` 无输出。在入库完成前「零代码改动即可转绿」不成立。

**未验证门（T1–T4）**：T1 缺 `[DONE]` 的客户端是否挂/报错（用 opencode/ZCode 接 `recorded`，未验证）；T2 适配器是否真连发两条 DONE（静态看互斥，未验证）；T3 补帧不改变 Anthropic 字节（代码确认，`gateway.py:1031` 过滤，guard 上线后复跑）；T4 带内 error 后不补 DONE 是否符合既有客户端预期（本版选保守值：不补）。

**golden 用例与基准变更**：openai 新增 `pseudo_no_done`（`tools/golden_openai/scenarios.py:80` 的 `CASES`，故意不含 DONE），并在 `replay.py:39 replay_all` 加独立断言（末项 `[DONE]`、计数 1、`events[:-1]` 与 `upstream_expected_events` 逐项相等，不靠基准自证）；anthropic 新增 `messages_stream_inband_error`（`record_golden.py:228 build_cases()`）并在 `replay_golden.py:380 CHECKS` 注册 `check_stream_inband_error`。`messages_stream_raise_after_prefix` 当前 harness 造不出来（`_envelopes_for` 在 `record_golden.py:512-522` 三路 sse/raise/json 分派，一次调用只能全 sse 或全 raise），扩展前只用 W-03 单测覆盖，**不得声称已由 golden 覆盖**。文档同步 `docs/refactor/03-golden-openai.md:15`、`04-golden-anthropic.md:244` 的 case 计数。

### 5.5 错误分类与映射

**v1.1 变更摘要（H-02）**：v1 的 `auth→502` 必须撤回。Anthropic 出口是「先看状态码、再改错误类型」（`gateway.py:999-1013`）：上游账号 auth 失败现网是 401，命中 `:1006` 的 `if resp.status_code == 401: err_type='authentication_error'`，这是 golden case `messages_stream_upstream_auth_error` 成立的全部依据（fixture 第 8 行 `status=401`、`body_bytes=126`）。auth 改 502 后 `:1006` 永不命中，该 golden 转 FAIL。**状态码是客户端的唯一分流开关，能改的只有「同一状态码内部怎么再分」这一层。**

#### 5.5.1 四条冻结不变量

1. **状态码零漂移（两处已声明例外）**：每行的 HTTP 状态与现网 `_friendly_error`（`gateway.py:144-147`）对应分支逐字相同；判定顺序也必须等于 `_friendly_error` 的 if/elif 顺序（401 组在 :139-142、403 在 :143、429 在 :145、504 在 :147、503 在 :149、402 在 :151、400 在 :153、兜底 502 在 :155），不能改用 `_classify_error` 的顺序。例外只有两处，见 5.5.8。
2. **`error.code` 取值冻结**：八个取值全部保留——`upstream_error`/`authentication_error`/`permission_error`/`rate_limit_error`/`unavailable`/`internal_error`/`request_too_large`/`invalid_request_error`。真正被字节基准锁死的是 `upstream_error`（`tools/golden_openai/scenarios.py:371` 断言字面量）与 `authentication_error`（anthropic fixture 第 8 行，126 字节）。
3. **非 200 的 JSON 体不加任何键**：细分只走响应头 `X-Webai-Reason` 与 SSE 带内帧 `error.reason`（`golden_harness.py:131-134` 比对 body_bytes/body_sha256，加键必破基准）。
4. **不改冻结的 characterization 文档**：`docs/refactor/01-contract.md` 记录现网行为与偏差（D1..D4），不是目标契约。本节新增目标矩阵文档 `docs/refactor/05-error-matrix.md`，并在其中逐条标注取代了哪条偏差：D1（流式错误块只有 message/type）、D5（classify 与 friendly 两套顺序）。`01-contract.md` 一个字符都不动。

#### 5.5.2 两条 401 必须拆成两行

现网 `_friendly_error` 的 401 有两条不同文案（`gateway.py:139-142`），两条 golden 各锁一条：`upstream_401` 锁「账号未登录或登录已过期，请到面板重新登录」（走 401/unauthorized/authentication 分支），`messages_stream_upstream_auth_error` 锁「账号凭证已失效，请到面板重新登录该账号」（走 refresh_token/40102/重新登录分支）。把两组关键字并成一行共用一个 message，必然改掉其中一条 golden 的字节；故两行分开，`reason` 同为 `upstream_auth`，只有文案与关键字不同。

#### 5.5.3 单一判定表（顺序即优先级）

合并 `_classify_error`（`gateway.py:242-298`，定换号/冷却）与 `_friendly_error`（`:128-155`，定状态码/文案）为一张表，但**顺序取 `_friendly_error`**，保证状态码不漂。新增 `webai2api/errors.py::UpstreamChallenge`（适配器确认上游要人机/验证码时抛，不只靠文本匹配）与 `Failure` 有序元组 `FAILURE_ORDER`（字段 `reason/http_status/code/template/failover/cooldown_s/auth_action/mark_bad/legacy_kind`）。`_classify_error` 保留为返回旧九个字符串的兼容壳——它被 `admin_api.py:663-670` 与 `health.py:460-463` 直接 import 做 auth→expired 判定，并被 `tests/test_internal_api.py:169-179`、`tests/test_gwfix2_1102.py:164-167`、`tests/test_nightfix_1101.py:509-513` 断言旧字符串，删它等于跨子系统回归。

| # | `reason` | 命中条件（与 `_friendly_error` 对齐） | HTTP | `error.code` | failover | 冷却 | 账号动作 | `legacy_kind` |
|---|---|---|---|---|---|---|---|---|
| 1 | `internal_error` | `_is_code_error(exc)`（`gateway.py:219-241`） | 500 | `upstream_error` | none | 不冷却 | 只记日志 | `internal` |
| 2 | `upstream_auth` | `refresh_token`/`40102`/`token 已过期`/`重新登录` | 401 | `upstream_error` | pool | 600 | `note_auth_failure`+`mark_bad` | `auth` |
| 3 | `upstream_auth` | `401`/`unauthorized`/`authentication`/`40003`/`invalid token`/`token expired`/`登录`/`凭证`（ASCII 数字按非数字边界匹配） | 401 | `upstream_error` | pool | 600 | 同上 | `auth` |
| 4 | `challenge_required` | `验证码`/`captcha`/`人机`（**新增词**） | 403 | `upstream_error` | pool | 30 | `note_auth_ok`+`mark_bad` | `unknown` |
| 5 | `challenge_required` | `403`/`forbidden`/`risk`/`风控`/`verify` | 403 | `upstream_error` | pool | 30 | 同上 | `unknown` |
| 6 | `rate_limited` | `429`/`rate limit`/`too many`/`限流`/`频繁` | 429 | `upstream_error` | pool | `mark_bad` 内部指数 60→300 | `note_auth_ok`+`mark_bad` | `rate` |
| 7 | `upstream_timeout` | `timeout`/`timed out`/`超时` | 504 | `upstream_error` | pool_or_inplace | 30 | `note_auth_ok`+`mark_bad` | `network` |
| 8 | `upstream_network` | `connection`/`connect`/`network`/`网络`/`unreachable`/`ssl`/`握手` | 503 | `upstream_error` | pool_or_inplace | 30 | 同上 | `network` |
| 9 | `quota_exhausted` | `余额`/`quota`/`insufficient`/`额度` | 402 | `upstream_error` | pool | 30 | `note_auth_ok`+`mark_bad` | `unknown` |
| 10 | `content_filtered` | `content`/`sensitive`/`审核`/`违规` | 400 | `upstream_error` | none | 0 | `mark_ok()` | `content` |
| 11 | `account_banned` | `封号`/`封禁`/`被封`/`封停`/`账号已被限制`/`banned`/`suspended` | 502 | `upstream_error` | pool | `mark_bad` 内部（DeepSeek 7 天，其余 300） | 只 `mark_bad`，**不计 auth** | `banned` |
| 12 | `upstream_server` | `5[0-9][0-9]` | 502 | `upstream_error` | pool_or_inplace | 30 | `note_auth_ok`+`mark_bad` | `server` |
| 13 | `unknown_upstream` | 兜底 | 502 | `upstream_error` | pool；流式额外允许原地重试 | 30 | `note_auth_ok`+`mark_bad` | `unknown` |

**为什么 banned 放在 content 之后**：`_friendly_error` 里封禁文本没有专属分支，靠兜底落 502；放在 content 与兜底之间，`封号 违规` 仍 400、`封号 timeout` 仍 504、`封号 401` 仍 401——状态码与现网逐字一致，只改类别。**为什么 challenge 不匹配 `challenge` 这个词**：`deepseek_client` 的 PoW 文案「获取 PoW challenge 失败: … code=40003…」属 auth，不是人机挑战；匹配 `challenge` 会把 PoW 当挑战，并把「…网络失败: Connection refused」从 503 挪到 403。

**`cooldown_s` 只是默认值**：`mark_bad` 内部仍按 `_is_rate_limited`（`adapters/base.py:33-36`）重算指数冷却，DeepSeek 子类按 `_is_banned_exc`（`adapters/deepseek/pool.py:159-165` 才是真正写 cooldown 处）给 7 天；不要把 `ratelimit` 之类新词加进 rate 行（`_is_rate_limited` 不认，会出现「429 但冷却 300s」双源分裂）。

#### 5.5.4 两条 401 的分流与非上游出口

| 判据 | 网关 Key auth | 上游账号 auth |
|---|---|---|
| HTTP / code | 401 / `authentication_error` | 401 / `upstream_error` |
| `X-Webai-Reason` | `api_key_invalid` | `upstream_auth`；该 provider 账号全过期 → `account_unavailable`（`:599`） |
| Key 已禁用 | 403 / `permission_error` / `key_forbidden`（`gateway.py:501-502`） | — |
| 客户端动作 | 换 Key | 不动 Key，去面板重登，或由网关换号续上 |

非上游出口（不经过 `classify`，同样带 reason）：Key 缺失/无效 401 `authentication_error` `api_key_invalid`（`:468,:500`）；Key 禁用 403 `permission_error` `key_forbidden`（`:501-502`）；模型越权 403 `key_model_denied`（`:530`）；账号越权 403 `key_account_denied`（`:535`）；请求超限 413 `request_too_large`（`:509`）；非 JSON/缺 messages 400 `invalid_request_error`（`:516,:518,:520`）；账号池异常 500 `internal_error` `pool_error`（`:560`）；平台停用 503 `unavailable` `provider_disabled`（`:569`）；全池冷却 429 `rate_limit_error` `pool_cooling`（`:582`）；账号全过期 401 `authentication_error` `account_unavailable`（`:599`）；暂无账号 503 `unavailable` `no_account_available`（`:609`）。表内**没有「未知模型 400 unknown_model」**：`resolve_model`（`models_config.py:307`）只是解析函数，gateway 当前无此出口，A2 是 v2 目标态。注意 503 与 429 各有两种来源（503 既是 `upstream_network` 又是 `unavailable`；429 既是限流又是本地池冷却），`reason` 是唯一能分开的字段。

#### 5.5.5 载体与四处落点

1. **非 200 响应头**：`_error()` 加可选 `reason` 参数，写 `X-Webai-Reason` 头；`:685-687` 与 `:757-761` 两处全失败出口必须一起改（否则 W-1 拿不到头）。
2. **SSE 带内错误帧**：只改 `:809-811`，`:808` 的 `_apply_failure` **保留且不得重复调用**（现网已在 :808 调过一次，重复会让单次错误把 `note_auth_failure` 计数 +2，`providers.py:415` 的「连续两次」当场把账号置 expired）。
3. **Anthropic 表面**：非流式走头；流式必须让 `openai_error_to_anthropic`（`anthropic_adapter.py:284-293`）透传 `reason`；`tests/test_anthropic_api.py::test_stream_error_event` 喂的帧没有 `reason`，输出不变；golden 错误都发生在 200 之前，不经过 `feed()`。
4. **不改** `_err_code`（`gateway.py:82-94`，产出 `usage_log.error_code` 的 401/timeout/500 形态；全仓无测试调用它），reason 落库属 §5.11 观测契约后续项。

#### 5.5.6 本改法引入的变更（状态码 2 处，逐条列明）

1. **D5 修正**：文本含 `40003`/`Authorization Failed`/`invalid token` 时，现网分类 auth 但 HTTP 走兜底 502（`01-contract.md:483-495` 记的正是两套顺序偏差）。新表第 3 行命中 → **401**。这会把 `tests/test_gateway_auth_failover.py:198`（断言 502）与 `tests/test_nightfix_1101.py:529`（断言 502）改红，两条一起更新为 401、保留 `calls == 1` 的快速失败语义，测试注释标注引用的偏差条目。
2. **挑战词新增**：`验证码`/`captcha`/`人机` 现网走兜底 502，新表第 4 行 → **403**。这是新增类别的入口，`reason` 使其可被客户端识别。
3. **challenge 取消流式原地重试**：现网风控文本归 unknown、流式无候选时原地重试（`gateway.py:1104-1108`）；新表 `failover=pool`。理由：反复重试被挑战的账号只会加重风控标记。冷却保持 30s（不抬到 600s，抬高需挑战夹具证据，留 P5）。
4. **quota 取消流式原地重试**：现网 unknown 允许（`01-contract.md:493` 明写「无号也原地重试」）；新表 `failover=pool`。额度耗尽的账号已被 `mark_bad(30)` 冷却，原地重试打的是刚冷却的号。
5. **封禁文本同时含 401**：现网 `_friendly_error` 对含 401 的文本返回 401；新表第 3 行先命中 → `upstream_auth`，会额外计一次 auth 失败（banned 分支刻意不计 auth 以保持可观察，`gateway.py:321-324`）。冷却仍是 7 天，只有「连续两次即停用」门槛被启用。这是本设计唯一有副作用的分类变更，已接受。
6. **`403` 与 `429` 同时出现**：状态仍 403（与现网 wire 一致），类别从 rate 变 challenge，冷却由指数变 30s。

凡本表未列的组合，状态与现网 `_friendly_error` 逐字相同。**402 与 429 分工**：quota→402（现网语义，`gateway.py:151-152`；429 已被 rate 与 pool_cooling 占满），额度是账号级属性故 `failover=pool`。§7.11「429/配额直接冷却并回 429」与本节冲突：**以本节为准（配额 402）**，该句在 P5 作文档同步工作项处理。

#### 5.5.7 验收锚点

W-1 两条 401 可区分；W-2 六个冻结状态码（401/402/403/429/503/504）归属不变且 code 恒 `upstream_error`（另两行 banned/unknown 固定 502）；W-3 challenge 唯一新增类别且只改流式行为（`pick` 次数为 1，冷却 25–35s）；W-4 池级四态带 reason；W-5 六处变更逐条固定；W-6 SSE 带内帧带 reason 且 `note_auth_failure` 只调一次；W-7 reason 不顶替 code（十一个非上游出口逐个核对）；D-1 代码表与目标矩阵文档 `05-error-matrix.md` 的 `(http_status,code,reason)` 三元组逐行相等；Y-1/Y-2 两条 golden 仍 PASS 且响应体字节不变（由脚本自带的重录字节比对，不依赖 git）。任何一条红，P4 不退出。

### 5.6 会话身份与粘性

**先分清两个键——v1 把两者都叫 `conv_key`，是本次评审最容易被照抄错的地方。**

| 符号 | 生成函数 | 组成 | 用途 |
|---|---|---|---|
| `sticky_key` | `gateway._conv_key(payload, key_id)`（`gateway.py:274-334`） | Key + model + 首条 user + 首条 assistant，**跳过 system、不含工具盐** | 只驱动账号粘性（`_STICKY`） |
| `session_key` | `tool_bridge.conv_fingerprint(messages, model, key_id, salt)`（`tool_bridge.py:120-155`，`return` 在 :155） | system 前 200 字 + 首条 user 前 500 字 + 首条 assistant 指纹 + model + key_id + salt | 上游会话映射（§7.9）与 `conv_bindings` 绑定（§7.11） |

- `salt` 必须包含工具清单 + `PROMPT_VERSION`。GLM 已有 `_tool_salt`（`chatglm/client.py:716-725`，唯一调用点在 :713）；**Kimi（`kimi/client.py:472-480`）、Qwen（`qwen/client.py:362-368`）、DeepSeek（`session_cache.py:71`）都不传 salt，且 DeepSeek 是另一份独立实现**。P4 工作项：`tool_bridge` 增加 `session_key(payload, key_id)`（内部拼 `tool_names(tools)` + `PROMPT_VERSION`），四家适配器与网关共用；未接的适配器在审计表里列「未覆盖」。
- 粘性只是 `prefer` 提示，不是绑定：`GenericClientPool.pick(prefer=...)` 在目标号不健康/冷却/当日耗尽时静默丢弃（`adapters/base.py:330-336`），换号路径根本不传 `prefer`（`gateway.py:1102`）。硬绑定只给 §7.11 声明 `identity_binding` 的平台（v1 只有元宝）。

**两个 TTL、两个常量名、两个值（v1 同名不同值的成因与改法）**

| 常量 | 值 | 存储 | 管什么 | 过期后果 | 容量上限 |
|---|---|---|---|---|---|
| `ACCOUNT_STICKY_TTL_SECONDS` | `21600`（6h） | 进程内 `OrderedDict`（`gateway.py:334-337`，`_STICKY_TTL = 6*3600`） | `sticky_key → account_id`：这段对话尽量由哪个号服务 | 重新选号；上游会话仍在原账号，按 `session_key` 取不到句柄 → 新建上游会话（上下文重发） | `ACCOUNT_STICKY_MAX = 2000`，LRU（`gateway.py:445-446`） |
| `UPSTREAM_SESSION_TTL_S` | `43200`（12h） | 磁盘 `data/yuanbao_sessions/<account_id>.json`（§7.9） | `session_key → {conversation_id, last_message_id, turns}`：续到哪个上游会话 | 丢弃该条映射，下次新建；账号绑定不受影响 | `UPSTREAM_SESSION_MAX = 2000`，按 `updated_at` 淘汰 |

规则：① 6h 与 12h 是两层不同对象，不是同一个数的两种写法，也不能互相顶替；② 元宝的账号粘性必须与会话映射同寿：`platforms.yuanbao.sticky_ttl_seconds = 43200`，否则 6h 粘性过期时会与 §7.11 硬绑定错配；③ 实现方式（P4）：`_STICKY` 值从 `(account_id, ts)` 改为 `(account_id, ts, ttl)`（`gateway.py:356`、`:439-446`），`_sticky_get` 用条目自带 ttl 判过期（`:432`），`_sticky_set(ck, account_id, ttl)` 由调用点传 `platform_policy.sticky_ttl_seconds(model)`（调用点 `:635`、`:1076`），缺省回落 `ACCOUNT_STICKY_TTL_SECONDS`；④ 两层都不跨进程共享：网关重启后粘性为空，但 §7.11 的 `conv_bindings` 仍在，元宝不会因重启改号。

**自检（W-01/W-02/W-04）**：`ACCOUNT_STICKY_TTL_SECONDS=21600`、`ACCOUNT_STICKY_MAX=2000`、`UPSTREAM_SESSION_TTL_S=43200`、`UPSTREAM_SESSION_MAX=2000` 四个常量各只有一个定义，旧名 `_STICKY_TTL` 零命中；`sticky_key` 与 `session_key` 对同一 payload 不相等，且 `store.get_binding` 的入参来自 `session_key`。不对 `6*3600`/`12*3600` 做字面量扫描（`app.py:32`、`admin_api.py:38` 各有一个同类字面量，与 TTL 无关）。

### 5.7 模型注册表 v2

`data/models.json` 升级为 `schema_version: 2`。**v1 顶层键实测为 `['version','models','internal_map','aliases','fallbacks','prefixes']`（无 `meta`；`meta` 只在 DEFAULT_CONFIG）**。v1.1 结构把 `meta` 保留为顶层、`prefixes`/`internal_map` 降为 save 时重算的派生镜像，并新增 `quality`/`fallback_chains`/`fallback_policy`（质量与降级，M-17）：

```json
{
  "schema_version": 2,
  "platforms": {
    "deepseek": {"kind": "web", "prefixes": ["deepseek"], "cookie_hosts": [".deepseek.com"], "default_model": "deepseek-v4.1-flash"},
    "qwen": {"kind": "web", "prefixes": ["qwen"], "cookie_hosts": [".qwen.ai"], "default_model": "qwen3.7-plus"}
  },
  "models": {
    "deepseek-v4.1-flash": {
      "provider": "deepseek", "display": "DeepSeek V4.1 Flash",
      "capabilities": {"input": ["text"], "output": ["text"], "reasoning": {"supported": true}},
      "limits": {"context": 131072, "output": 32768}, "limits_source": "",
      "internal": {"id": "", "scenario": "", "chat_model_id": ""},
      "verified": false, "deprecated": false
    },
    "qwen3.8-max": {
      "provider": "qwen", "display": "Qwen3.8 Max",
      "capabilities": {"input": ["text"], "output": ["text"], "reasoning": {"supported": true}},
      "limits": {"context": null, "output": null},
      "internal": {"id": "", "scenario": "", "chat_model_id": ""},
      "verified": false, "deprecated": false
    }
  },
  "meta": {},
  "aliases": {},
  "fallbacks": {"deepseek": "deepseek-v4.1-flash", "qwen": "qwen3.7-plus"},
  "prefixes": [["deepseek", "deepseek"], ["qwen", "qwen"]],
  "internal_map": {},
  "quality": {"qwen3.8-max": {"state": "degraded", "reason": "candidate_interleave_residual",
                             "evidence": "adapters/qwen/client.py:273-331; tests/test_qwen_response_filter.py",
                             "since": "2026-10-25", "review_by": "2026-12-31", "decided_by": "release-0.1.28"}},
  "fallback_chains": {"qwen3.8-max": ["qwen3.7-plus"], "kimi-k3": ["kimi-k2.8", "kimi-k2.6"]},
  "fallback_policy": {"qwen": {"enabled": true, "max_hops": 1}, "kimi": {"enabled": true, "max_hops": 2},
                      "deepseek": {"enabled": false, "max_hops": 0}, "chatglm": {"enabled": false, "max_hops": 0}}
}
```

**规则 1–6（结构、序列化、迁移）**：

1. **保真序列化**：`_normalize` 改为「已知键校验 + v2 未知键原样保留」，`save()` 不再把配置裁剪回旧白名单（修 `models_config.py:85-137,180-191`【复核】）；任何面板保存、`register_provider`、刷新模型都走同一序列化器。
2. **前缀只增不删**：`register_provider` 只在该 provider 尚无前缀时补默认，显式 `prefix` 优先，不删除已有前缀（修 `models_config.py:232-250`【复核】）。但注意 `:237-240` 的注释说明「同一 provider 换前缀时替换旧项」是**有意行为**（先按名字登记、后发现真实前缀），不能简单改成只增，否则临时名会把本该换走的模型继续路由到该 provider；改法是保留用户前缀、仅替换自动推导项。
3. **per-model limits**：`model_limits` 先查模型 `limits`，再回退平台默认（修 `providers.py:193-194`）；`limits` 允许 `null`（未标定），对外 `limit` 恒为整数并加可选 `limit_source`/`limit_unverified`（修 `opencode_config.py:134` 与 `web/index.html` 的静态 LIMITS，A4 一致性）。
4. **能力配置化**：`capabilities` 由配置生成，删除 `vision = prov in (...)` 与固定模型名白名单（`providers.py:184-190`）；迁移时把现有白名单结果写入各模型，不得缩水。
5. **未知模型（v2 目标态）**：谓词是「解析后不在目录内」，不是「`internal.id` 为空」。内置网页 provider 且未登记 → 400 `unknown_model`；`openai_compat`/`recorded` 保留透传。**禁止把 `internal.id == ""` 当未映射**：deepseek/chatglm/qwen 现在原样透传（`models_config.py:37` 注释：`internal_map` 只给 kimi 用），把空串判 unknown 会让所有内置模型直接 400。判据改为 `resolved_id == mid`（同名词）。这条与 `docs/refactor/01-contract.md:113` 的「未知模型回落 deepseek」相反，须在文首差异表登记，P2 加谓词/目录标记、P4 开 400，两阶段各有验收。
6. **v1 迁移**：逐键映射、不丢键——`version`→`schema_version`、`models`（provider→list）→ `models`（model→object，逐项补 `provider`）、`meta`→`meta`（顶层保留）、`prefixes`→`platforms[p].prefixes` 并重建镜像、`internal_map`→`models[mid].internal.id` 并保留 v1 回退、`aliases`/`fallbacks` 原样。读到更高 `schema_version` 时**只读加载、拒绝降级写**（`save()` 需显式版本判断，当前 `models_config.py:177-190` 无此分支，属 P2 工作项与 W-01）。

**规则 7–9（质量与降级，M-17）**：

7. **质量状态 `quality`**：字段封闭集 `state ∈ {verified, degraded}`，其余 `reason`(≤120)/`evidence`(≤400)/`since`/`review_by`/`decided_by`。**缺省即未验证**，不误伤存量模型；只有显式 `degraded` 才触发拦截面。禁止写进 `meta`——`_normalize` 的 meta 清洗只保留 `variants/tag/free/rate`（`models_config.py:106-122`），实测传入 `meta[x].quality` 归一化后整块消失。访问器 `models_config.quality(mid) -> dict`（未登记返回 `{}`）。若 H-04 已把 models 改成对象化，则 `quality[mid]` 平移到 `models[mid].quality`，读取顺序 `models[mid].quality` → `quality[mid]` → 空，不允许第三种叫法。
8. **降级链 `fallback_chains` 与 `fallback_policy`**：`fallback_chains[mid]` 是唯一链定义，元素必须是同 provider 的已登记模型；`fallback_policy[p] = {enabled, max_hops≤3}`，未列出 = 不降级。**与 v1 `fallbacks` 消歧**：`fallbacks` 是「请求未带 model 时的平台缺省模型」，只有 `default_model()` 读它（`models_config.py:328-332`），`resolve_model()` 根本不查它（实测 `resolve_model("qwen9-unknown")` 返回原串）；它不是降级链，v2 不新增写入路径。访问器 `fallback_chain(mid)`、`fallback_policy(p)`。
9. **写入即校验**：`validate_registry(cfg) -> list[dict]` 非空则 `save()` 拒绝写盘、`POST /models/config` 返回 `{ok:false, errors:[...]}`。规则码：`FALLBACK_UNKNOWN`（目标不在 models）、`FALLBACK_CROSS_PROVIDER`（跨 provider，会拿错账号池 `providers.py:376-387`）、`FALLBACK_CYCLE`（成环）、`FALLBACK_TOO_LONG`（超 max_hops）、`FALLBACK_TO_DEGRADED`（目标是 degraded）、`DEFAULT_DEGRADED`（缺省模型是 degraded）。注意 `_clean_quality` 对非法 state 直接丢弃，若校验的是归一化后的 cfg，坏 quality 会在校验前消失——实现时校验对象须为归一化前的原始输入（P2 工作项）。

**质量状态语义（要点）**：`degraded` 只影响「缺省选择」与「能否当链目标」，**绝不**把用户点名请求的输出替换成另一个模型（静默替换等于对客户端撒谎）；`default_model()` 跳过 degraded，全平台皆 degraded 时返回空并由调用方给明确错误；`review_by` 到期不自动翻案，只在 `/v1/models` 的 quality 里带 `stale:true` 并在面板出黄标，翻 `verified` 必须有 `decided_by` 记录。`/v1/models` 的 `_model_entry`（`providers.py:359-374`）新增 `quality` 与 `fallback` 两个可选键，同一提交必须把这两个字段名补进 `docs/refactor/01-contract.md:693` 的 D17 行。

**质量判定证据冲突（必须写进 v1.1，不许照抄注释）**：`providers.py:37` 的「qwen3.8-max 稳定性差、生产建议 qwen3.7-plus」只是散文注释，且与其根因修复来自同一提交 `9d0c8f7`（2026-10-25）——多路候选交错由 `UpstreamResponseFilter` 修复（直连 `adapters/qwen/client.py:273-331` 挂 :1094、中继 `qwen_relay.py:286-334`、用例 `tests/test_qwen_response_filter.py`）。故「模型自身问题、适配层无法修复」已被本仓自身推翻，残余质量**未复测**。v1.1 记 `qwen3.8-max: degraded` + `review_by` 复测门（Y-01），不把注释抄成既成事实。同时 `qwen_default_model` 在三处硬编码成 `qwen3.8-max`（`admin_api.py:1333`、`adapters/qwen/config.py:23`、`:114`），与 registry `default_model("qwen")`=`qwen3.7-plus` 相反；P2 改代码默认值从 registry 解析，已持久化的用户设置值不静默改写，只加黄标提示。

### 5.8 Provider SPI v2

SPI 的流式面拆成两层：**语义层（Event）** 与 **线层（WireProfile + 编码器）**。两层都在 `webai2api/adapters/wire.py`，网关不 import 任何站点字段。

```python
class ProviderAdapter(Protocol):
    provider_id: str
    def capabilities(self) -> ProviderCapabilities: ...
    def login(self, account: dict, mode: str) -> LoginResult: ...   # 启动登录子进程并返回会话句柄
    def ensure_session(self, conv_key: str, ctx: SessionContext) -> SessionHandle | None: ...
    def send(self, session: SessionHandle, req: ProtocolRequest, cancel: CancelToken) -> Iterator[Event]: ...
    def abort(self, request_id: str, *, timeout_s: float = 2.0) -> AbortResult: ...  # P4 新增，幂等
    def close(self) -> None: ...
    def list_upstream_sessions(self) -> list[UpstreamSession]: ...   # 可选
    def cleanup_session(self, s: UpstreamSession) -> bool: ...      # 可选
```

- **`abort` 是 P4 新增能力**（H-07）：`AbortResult` 冻结数据类 `{status: Literal['stopped','already_done','unknown_request','unsupported','timeout','error'], request_id, mechanism, upstream_stopped: bool|None, elapsed_ms, detail}`；`stopped` 只表示停止指令被上游接受，`upstream_stopped` 保持 None 或实测值，禁止填 True。`request_id` 由 `_chat_core` 入口生成（`request_id = request.headers.get('x-request-id') or uuid.uuid4().hex`，写入 `payload['_wapi_request_id']`；现仓 `grep -rn request_id webai2api` 零命中），网关取消分支用 `threading.Thread(target=_abort_quietly, daemon=True).start()` 调用，**不 join**（`gen()` 是 async 生成器，`except` 在事件循环线程，join 会阻塞所有并发流）。中继 `/stop` 定义 req_id 生命周期：未知 req_id 返回 404，重复调用幂等，终态保留 30s 墓碑。A6 标「P4 后生效」。
- `login` 明确为「启动登录子进程并返回会话句柄」，不做进程内登录：`run.py:221-233` 的 `--login` 分支独立子进程后 return，`login.py:1-7` docstring 与 `:134-137 _helper_cmd` 佐证；Adapter 只声明 `login_mode`/`persist_profile`，补 `LoginResult` 类型定义。

**Event v2（扩 `transport.py:34`，全部新字段带默认值）**：`EVENT_TYPES` 在现有四类（`transport.py:30`）上增加 `usage`、`chunk`、`keepalive`、`error`，`finish.reason` 扩展 `cancelled`（只属事件层，SSE 取消分支仍 0 帧）；`Event` 增 `usage: dict|None`、`frame: dict|None`（**整帧透传**）、`meta: dict|None`（error 的 `{message,type}`）。`chunk` 类型不是可选项，是 deepseek 硬约束：同一条流 `system_fingerprint` 有两个值（`adapters/deepseek/services/translator.py:431` 造 `fp_<8hex>`，而 `deepseek_client.py:1682`、`:2266` 写 `""`），且 `created` 逐帧变化（`:422`），常量化 profile 必破字节。未知事件继续丢弃降级（`transport.py:49-60`）。

**WireProfile（每个 provider 一条，决定字节）**：`WireProfile{name, separators, ensure_ascii, chunk_extra, choice_extra, usage_choices, usage_with_finish, emit_done}`。deepseek 用 `separators=(",", ":")`（`deepseek_client.py:378`）、`usage_choices="empty"`（usage 帧 `choices: []`，`:2267`）；chatglm/kimi/qwen/openai_compat 用默认分隔符；openai_compat 与伪桥 `usage_with_finish=True`（usage 并入 finish）；transport 伪桥 `emit_done=False`（`transport.py:238` 无 DONE）。**序列化必须 profile 化**：实测把 28 条录制帧按紧凑分隔符重序列化 28/28 字节相同，按默认分隔符 0/28（数据来自评审六路记录，本轮未复跑）。帧键序固定 `id, object, created, model, *chunk_extra, choices, usage?`；choice 键序 `index, delta, finish_reason, *choice_extra`。

**编码器 `SseWriter`/`iter_sse`**：`SseWriter.feed(ev)->list[str]`、`finish(reason)->list[str]`、`terminal_emitted` 属性；状态机负责 `terminal_emitted`/`usage_emitted`/`started` 三个单标志去重（本节 §5.4 的 R1–R9 落点），内容去重（前缀差/接缝/扣留/promote）**留在适配器**，不进 shim（落点 `adapters/tool_bridge.py:1524 DeltaToolBuffer`、deepseek `_SeamTrimmer`、`adapters/reasoning_bridge.py:44 ReasoningStream`）；`: keepalive` 节流也在适配器（`tool_bridge.py:64-82`）。

**Event→SSE 兼容层（P3 前置，H-03）**：四家客户端合计约 8.8k 行（`deepseek_client.py` 3474 / `chatglm/client.py` 2101 / `kimi/client.py` 1620 / `qwen/client.py` 1583，v1.0 轮 `wc -l` 实测）都直接产 OpenAI SSE 字符串，网关按 `line.startswith("data:")` 消费（`gateway.py:815`/`:864`）。改造路径：P3 新增 `wire.py` 与 `wire_mode` 开关（settings KV，缺省全 `sse`），池构造点（`adapters/base.py:255`、`adapters/deepseek/pool.py:201`）包装 client，逐家切换 `stream_chat_completion` → `iter_sse(stream_events(payload), PROFILE)`，旧 `chunk()`/`_sse()` 闭包在切换成功的同一 PR 内删除；`stream_chat_completion` 方法保留到 0.3.0（当前 `webai2api/__init__.py:8` = 0.1.55），保留期内实现就是 `iter_sse(...)`，全仓只有一套编码逻辑。逐家切换顺序 chatglm → kimi → qwen → deepseek（deepseek 最后，因为它同时有 compact 分隔符、system_fingerprint 双值、usage 空 choices、工具双帧），每家以逐字节对拍 + 双 golden 为切换门（W-02/W-03）。

**启动自检**：进程启动对每个 `wire_mode=events` 的 provider 调 `wire.selfcheck(profile)`（规范事件编码后与硬编码期望字节比对），任一不等强制回落 `sse` 并写 `wire.profile_mismatch <provider>` error 日志，不带病进请求路径。

**线协议夹具层（必需的第二道门）**：`tools/golden_openai` 13 例与 `tools/golden_anthropic` 12 例只覆盖网关透传（`tools/golden_openai/harness.py:199-201` 的 FakeClient 直接吐录制帧，账号一律注册为 `provider="deepseek"`，`:222`、`:319`），golden 全绿不能证明 chatglm/kimi/qwen 的 shim 字节等价。故新增 `fixtures/wire/<provider>/<case>.ndjson`，每条一个 Event 脚本加该家 profile 下期望帧字节，逐帧对拍（不是拼接后比对）；录制时 `monkeypatch` 冻结 `time.time` 与 `uuid.uuid4`。

### 5.9 `/internal` 与 sidecar 握手

- 认证：`Authorization: Bearer <internal-token>`，`hmac.compare_digest`（`internal_api.py:26` 是 `def create_internal_router`，Bearer 校验在 `:32-37`）【复核】。
- 新增 `GET /internal/meta`（P1 交付物 W-07；本轮 `command grep -rn "/internal/meta" webai2api/ plugin/src/` 零命中，是目标态不是现状）：`protocol_version`、`core_version`、`build_id`、`platform`、`capabilities`（含 `qwen_relay_requires_display`、`yuanbao_relay`、`adapter_kinds`、`model_fallback`）。
- **版本轴分开**：`protocol_version` 只与 `sidecar.mjs` 内的 `EXPECTED_PROTOCOL_VERSION` 常量比较；`core_version` 只作诊断（日志/报错/`/health`），**不得互相比较**（版本治理仍未决，§11.3 Q-2）。插件复用判定用「协议版本 → 版本号 → token」三段（见 §10.3），不再只看 `/health.version` 是字符串。
- **旧 sidecar 降级**：`/internal/meta` 404 或超时 → 记 `protocol_version = 0`，跳过能力协商、只跑两步探针，日志 `deprecated-sidecar/no-meta`，**不判不可复用、不 spawn/下载**；否则升级会把仍在跑的旧实例判死并起第二份进程。
- **token 单一路径**：文件固定为 `<WAPI_DATA_DIR>/internal-token`。JS 与 Python 无共享路径函数，只能约定同一公式：插件 `path.join(WAPI_DATA_DIR, "internal-token")`，Python `user_data_dir() / "internal-token"`。现状分叉（`sidecar.mjs:230,250` 写 `<dataDir>/internal-token`，而 `WAPI_DATA_DIR=<dataDir>/data`，Python 读 `<dataDir>/data/internal-token`，`internal_token.py:32`）；修法：插件改写 `WAPI_DATA_DIR` 下的文件，首次若发现旧 `<dataDir>/internal-token` 则读一次、写新位置、删旧文件（幂等迁移）。**「同一 token」的前提**是插件 spawn 的 sidecar 由插件注入 `WAPI_DATA_DIR`；手工 `--headless` 只有显式传入同一目录才同文件，否则源码态落到仓根 `data/`（`webai2api/paths.py:52-68`），是另一实例另一 token。本文 A9 必须按「同一 `WAPI_DATA_DIR` 下两种启动拿到同一 token」判定，否则永不可通过。
- **权限**：三条写路径都要带权限——`sidecar.mjs:229` 加 `mode:0o700` 并 `chmodSync`；`paths.py:61/67`、`internal_token.py:44` 补 `mode=0o700` + `os.chmod`；`internal_token.py:48`、`sidecar.mjs:239/241` 写完 `chmod 0o600`（构造时的 mode 只在创建时生效）。Windows 用等价 ACL（icacls），不用 mode 自证。
- **挂载条件只看 token 非空**：源码非 reload 恒挂（`__main__.py:35-43` 无条件 resolve）；`--reload` 不挂（factory 无参调用，`__main__.py:31-33`）；桌面在环境无 `WAPI_INTERNAL_TOKEN` 时不挂、有则挂（`run.py:212-219`）；`run.py --headless` 与 `python -m webai2api --headless` 挂。v1「非 headless 不挂 /internal」的说法被推翻，已删除。仍要挂时加回环来源校验。

### 5.10 存储契约

- **每进程单写者**：写走队列或 `RLock` 短事务，事务内不做网络调用（`store.py:236-259`）。跨进程写（中继子进程每 30s 回写 `auth_token`，`qwen_relay.py:808-813`）靠 SQLite 自身锁 + `busy_timeout`；进程内 `RLock` 不跨进程（`connect(timeout=15)` 已把 busy timeout 设为 15000ms，基线非 0，不拿 PRAGMA 返回值当新能力）。
- **迁移 runner 与迁移前快照**：DDL 从 `Store.__init__` 移出为 `migrate()`；保留 `store.py:116` 的 `with self._conn() as c:`，只删 `:117-146`，把 `:148-152` 的 PRAGMA 搬进 `_set_pragmas`（删 116 会留下无 with 头的缩进块）。任何 DDL 前复制 DB + WAL 到 `backups/pre-migrate-<version>-<ts>.db`，失败自动还原并退出码 78 且**不重跑迁移**。快照是明文整库副本（升级自明文库必然如此），创建后立刻 0600/ACL、7 天到期清理。故障注入用 `WAPI_TEST_FAIL_MIGRATION`（monkeypatch 打不进子进程）。`migrate()` 不用 `executescript`（会隐式 COMMIT 打掉 `BEGIN IMMEDIATE`），改逐语句 `c.execute`。
- **bootstrap 单闸门（P1 交付，H-05）**：新增 `webai2api/bootstrap.py::ensure_ready()`，顺序固定：数据目录 → 目录权限 → 单实例锁（幂等）→ 日志 → 停遗留中继（按 pid 判活，不看状态文件；`qwen_relay.py:871` 在 kill 失败时也 `clear_state`）→ 迁移前快照 → `migrate()` → `probe_secrets()` → `encrypt_credentials()` → checkpoint + 每日备份。`run.py` 与 `python -m webai2api` 两入口共用；`create_default_app` 加 `store=None` 参数并删 `app.py:253` 的自建 Store，避免一进程两个连接。
- **权限**：POSIX 下 `data/` 0700、DB 0600、`browser_profiles/` 0700、`relay_state/` 0700 且状态文件 0600（现 `qwen_relay.py:71-75` 写 tmp 后 replace 不设权限）；Windows 用等价 ACL（icacls），不拿 mode 空转当实现。
- **敏感列**：`auth_token`/`settings_token`/`cookie` 加密（四列含 `device_id`），密钥矩阵见 §5.10.1；读写语义分两条——`get_account()` 单行解密失败抛 `SecretsDecryptError`，`list_accounts()` 整表逐行 `try/except`，失败行四列置 `''`、`health='keys_lost'`（只改内存副本、记 warning），不回退返回密文。真正的拦截靠「四列空 → `account_ready` false → `pick()` 跳过」，不用新增 health 值做过滤（`pick()` 只排除 `expired`，`healthy()` 只看冷却）。
- **备份二选一（选 SQL dump 过滤，M-10）**：`store.py:234-245` 的 `src.backup(dst)` 整库复制无列过滤，改为过滤 dump（单读事务、gzip、profile/proxy 脱敏、api_keys 行保留但 `key=''`+`enabled=0`），新增 `restore_from_dump` 与恢复测试；不做「整库加密」（无人值守缺口令）。`auto_backup(keep=7)` 签名不变（`-> Path | None`）。
- **PII**：健康检查只存 `has_email`/`has_phone` 布尔，不存值（修 `health.py:94-95,154,337`）；`_safe_account`（`admin_api.py:1518-1543`）剥离 `identity.digest` 原文，只回 `identity_bound`/`identity_src`。面板 `index.html:2147` 的 `pr.email||pr.phone` 渲染须同步改，否则账号行变空。
- **保留**：沿用 `usage_retain_days`。

#### 5.10.1 跨平台密钥矩阵

后端四个 `dpapi`/`env`/`keyring`/`file`，线格式 `enc:v1:<wire>:<b64url(nonce||ciphertext)>`，`<wire> ∈ {dpapi, aesgcm}`。

| 平台 | 首选 | 降级 | 密钥来源 | 约束 |
|---|---|---|---|---|
| Windows 桌面 | dpapi | env/file | 无密钥文件，CryptProtectData 按当前用户+本机绑定 | 换机/换用户不可解 |
| macOS 桌面 | keyring（Keychain） | file | Keychain `service=webai2api, account=master-key` | 需解锁会话 |
| Linux 桌面 | keyring（Secret Service） | file | 同上 | 无 D-Bus 降级不崩 |
| Linux headless sidecar | file | env | `<WAPI_DATA_DIR>/master.key`（0600）或 `WAPI_MASTER_KEY` | keyring 无后端时必须落 file/env |

选择顺序：`WAPI_SECRET_BACKEND` 显式指定 → Windows dpapi → `WAPI_MASTER_KEY` → keyring（**只读探测** `get_password`，缺失才首次生成并写一次；不每次启动写探测密码）→ file → 失败 exit 77。dpapi 排在 env 前，避免桌面残留 `WAPI_MASTER_KEY` 把后端切走导致 stored/active 不一致 exit 77。`encrypt/decrypt(value, *, field)` 的 `field` 是必需参数：dpapi 的 `pOptionalEntropy` 与 aesgcm 的 AAD 都绑定列名（`b"webai2api.cred.v1:"+field`），单参无法绑定。`cryptography>=42` 进 base dependencies（env/file 后端都要 AES-GCM，否则现有只 `pip install -e .` 的 CI 跑不了加密验收），`keyring` 保持 optional extras；`webai2api/platform/` 需 `__init__.py`（`pyproject.toml:26-28` 的 `include=["webai2api*"]` 才收）。headless 的 `master.key` 来源：Python 用 `paths.user_data_dir()/master.key`，插件用 `path.join(dataDir,"data","master.key")`（与 sidecar 的 `WAPI_DATA_DIR` 同源），`O_CREAT|O_EXCL` 谁先起谁生成，`WAPI_MASTER_PASSPHRASE` 存在时用 scrypt 包裹（固定 `n=2**15,r=8,p=1`）。**换机语义**：dpapi 无密钥文件可拷；file/env 连同 master.key/同一 env 一起拷可解（有意保留的「搬目录」能力，须在 UI/文档提示），只拷 DB 则解不开。

#### 5.10.2 账号 `profile` 列的扩展键（不新增列）

`credential_mode` 是平台能力（§5.1.1），登录态证据落在 `accounts.profile`（TEXT JSON），不新增 DB 列，避免与 P1 迁移快照抢同一段代码。允许键：`ua/platform/device_id/recording` 保留原样，新增 `login={mode, ok, checked_at, source}` 与 `identity={v, algo:"hmac-sha256", digest:<32 hex>, src, first_seen, last_seen}`。规则：① `login.ok` 是 profile 模式账号的静态就绪依据，`checked_at` 只用于展示不判过期（否则中继冷启动永远等不到首次请求）；② `identity.digest` 只允许加盐 HMAC 前 32 位十六进制，原始 `identity_raw`/昵称/邮箱/手机号一律不落库不进日志，`src ∈ {attr,text,avatar,none}`；③ `_safe_account` 剥离 digest，只回布尔与 src；④ 账号删除/取消登录/登录失败三条路径都连带删 `browser_profiles/<acc_id>` 与 `relay_state/<acc_id>.json`。新增 `store.merge_account_profile(account_id, patch, *, delete_keys=())`（事务内读-改-写并递增 `updated_at`），**不允许沿用 `set_account_health(profile=...)` 整列覆盖**（`store.py:343-351`，会抹掉 ua/device_id/identity）。身份摘要密钥名 `identity_hmac_key`，首选 P1 的 `platform/secrets`，过渡实现 `data/identity.key`（0600）；删除即轮换，轮换后旧摘要不可比，提示重新登录一次。

#### 5.10.1 跨平台密钥矩阵

| 平台 | 首选 | 降级 | 约束 |
|---|---|---|---|
| Windows | DPAPI（当前用户） | 0600 口令派生密钥文件 | 密文与用户绑定，换机不可解 |
| macOS | Keychain | 同上 | 需解锁会话 |
| Linux 桌面 | Secret Service | 同上 | 依赖 D-Bus |
| Linux headless sidecar | 0600 口令派生密钥文件 | 环境变量提供的密钥 | 无 D-Bus 时 keyring 无后端，启动即失败，必须降级 |

### 5.11 观测契约

- 一个 request-id 中间件贯穿 gateway → adapter → usage_log；响应只回 `request_id`（修 `app.py:123-140` 回传原始异常【勘察】）。
- 日志字段：`request_id`、`key_id`、`provider`、`model`、`account_id`、`attempts`、`retry_reasons`、`first_token_ms`、`outcome`；不记正文、不记 cookie/token。
- 新增指标：`keepalive_only`、`empty_completed`、`stop_unsupported`、`stop_timeout`、`cancelled_abort_ms`、`challenge_required`、`relay_restart_count`、`catalog_drift`、`anthropic.stream_aborted`、`terminal.synthesized/done_repeated/post_done_events/error_terminated`（§5.4.6）。
- 取消链路新增结构化日志：`event=cancel request_id=... provider=... account_id=... stop_before=<streaming|closed|unknown> action=abort stop_after=<closed|unknown> abort_status=<stopped|stop_unsupported|stop_timeout|stop_failed> abort_elapsed_ms=<int>`。
- 指标落地两条、均有读取入口：账号级计数写 `acc_stats`（`store.bump_stat`/`get_stat`，`store.py:665-681`）；无账号或请求级事件写 JSONL `webai2api/metrics.py::emit(name, **fields)` → `data/metrics/<YYYY-MM-DD>.jsonl`，新增 `GET /admin/api/metrics?name=&since=&limit=` 读取，供测试断言。**不记正文、cookie、token**。审计事件 `key_reveal`（phase/key_id/client/request_id/ts，明文不入日志）。

---

## 6. Windows / Linux / macOS 迁移方案

### 6.1 能力矩阵（目标）

> 决策 D1 = 复活桌面线（含 Linux/macOS），下表是**目标态**，不是现状（现状 CI 只有 Windows）。矩阵不写「待 spike」：要么已判定，要么是带判定标准、期限与失败后果的门（G-L1）。所有 Linux 承诺仅指 **Ubuntu 24.04**（系统 Python 3.12 + webkit2gtk-4.1）；其他发行版不在 v1 范围。

| 能力 | Windows | macOS | Linux（Ubuntu 24.04） | 判定依据 / 验收 |
|---|---|---|---|---|
| 源码 API 服务 | 是 | 是（CI 验证） | 是（CI 验证） | P-5 |
| 桌面包 | onedir + zip | .app/.dmg（仅决策 D1 复活后） | onedir + zip（AppImage/deb 不在清单，另发） | D-1/D-6 |
| 托盘 | pystray win32 | cocoa 菜单栏（LSUIElement） | appindicator/gtk（GNOME 无托盘区则无托盘、服务不停） | D-8 |
| 开机自启 | HKCU Run | LaunchAgent plist | XDG autostart / systemd --user | `webai2api/autostart.py:22-23` |
| 浏览器登录 | WebView2 | WKWebView（pywebview cocoa） | **WebKitGTK 唯一路线**（不做 Qt 分支） | §6.3.1 |
| 每账号 profile 隔离 | 是（`storage_path` 生效） | **否**（cocoa 固定 `defaultDataStore`，`.venv-p0/.../webview/platforms/cocoa.py:626` 无 `storage_path`）；v1 单账号/整库隔离 | 是（gtk `WebsiteDataManager(base_data_directory=storage_path)`，`gtk.py:156-176`） | H-11 |
| 千问中继 | 是（能力探测为真时） | **否**（`reason=no_persistent_profile`，`available=true`） | 条件（门 G-L1：WebKitGTK + display + `gtkwebkit2 ∈ qwen_relay_engines`） | W-1…W-7 |
| **千问直连** | 是 | 是 | 是（`qwen/client.py:1056-1128` 纯 HTTP，与浏览器无关；成功率受风控影响【待验证】） | 路径已存在 |
| 元宝中继 | v1 是（WebView2） | 否（无可用账号 → `503 unavailable`） | 否（同左） | §7.14 |
| 浏览器出口模式 | `system`/`direct`/`custom`（`WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`） | **仅 `system`**（`proxy_support()` 返回 {system}，`egress=custom` 报 `egress_unsupported_on_platform`） | **仅 system**（gtk 后端全文无 proxy，grep 零命中） | H-12 |
| HTTP 请求出口（非浏览器） | system/direct/custom | 同左 | 同左（`netutil` 读账号 egress/proxy） | §6.1.2 |
| sidecar | win64 | darwin-arm64/x64 | linux-x64 | P-2/D-7 |

> **macOS 单账号是产品级限制**：default store 全进程共用（`cocoa.py:626`，`:641/:646` 把同一 store 设进每个窗口），任何两个需要浏览器登录态的账号都不能并存，qwen 中继也算持有者。面板必须写明，不得暗示「多账号各自隔离」。`profile_cookie_files`/`kill_profile_processes` 标为「仅 Windows 进程级语义」（现 `login_webview.py:273` 的 `_kill_webview_processes_for -> None`，新 API 是包装，不删除旧符号）。

#### 6.1.2 浏览器出口模式细则

| 平台/后端 | `proxy_support()` | 机制 | 生效范围 | 未支持时 |
|---|---|---|---|---|
| win32/WebView2 | `{direct,system,custom}` | chromium_args | 单窗口按账号 | — |
| darwin/cocoa | `{system}` | system_only | 全进程跟随系统代理 | `EgressUnsupported`，code `egress_unsupported_on_platform` |
| darwin/wkdatastore（自研，可选） | `{system}` | system_only | 全进程 | 同上 |
| linux/WebKitGTK | `{system}` | process_env（spike 通过后启用 `http_proxy`/`https_proxy`/`no_proxy`） | 登录/中继子进程 | 同上 |

Linux 行三处必须一致（本节表、`PLATFORM_CAPABILITIES` 常量、§6.4）；spike 通过前 `proxy_support()` 返回 `{system}`、`child_egress_env()` 返回 `{}`，`--login` 子进程也不注入 env。

#### 6.1.3 非 Windows 桌面 DoD（D-1…D-9，H-15）

| ID | 判据 | 方法 | 通过条件 |
|---|---|---|---|
| D-1 | macOS 包可启动且不写 bundle | 安装后 `open -a webai2api`，30s 内 `curl -sf 127.0.0.1:8800/health` | 200；`/health.version` 与构建注入值一致；`.app` 内无新文件 |
| D-2 | macOS 面板可开 | `GET /admin`、`/admin/static/app.css`、`/admin/static/hyalite.js` | 均 200，含 `<title>webai2api</title>`，无 console error |
| D-3 | macOS 至少一家网页登录成功 | 面板登录 deepseek（失败退 chatglm/kimi） | 账号行 `auth_token` 非空、`profile.ua` 非空 |
| D-4 | macOS `/v1` 跑通（与终止帧契约解耦） | `GET /v1/models`；`POST /v1/chat/completions` stream=true | 目录含该模型；流收 ≥1 delta 且连接正常关闭；终止帧次数只记观测值，契约断言归 §5.4 |
| D-5 | macOS 千问路径可判定 | `curl -H "Authorization: Bearer $WAPI_INTERNAL_TOKEN" /internal/meta`；发一次 qwen 请求 | `capabilities.qwen_relay={supported:false,reason:no_persistent_profile,engine:cocoa,available:true}`；日志 `event=qwen_transport transport=direct reason=no_persistent_profile` |
| D-6 | Linux deb 可安装启动 | `dpkg -i`；`dpkg -s`；`webai2api --background`；`python3 -c "import gi;gi.require_version('WebKit2','4.1')"` | `/health` 200、`/admin` 200，Depends 全装，import 成功；**不用 ldd**（启动脚本恒报 not a dynamic executable） |
| D-7 | Linux sidecar 冒烟 | 解包后 `--headless --port 18399` | `/health` 200；无 token `/internal/accounts` 401、带 token 200；产物内无 GUI 残留 |
| D-8 | 退出无残留 | 关闭桌面并 `stop_relay(acc_id)` 后 pgrep | `WebKitWebProcess` 与 `--relay-qwen` 均空；`relay_state/*.json` 已清；无中继时记 N/A |
| D-9 | 桌面 DoD 分支 | 决策 D1 已定 = 复活 | D-1…D-8 全绿；D-5 的正向判定在源码服务上仍须绿 |

#### 6.1.4 best-effort 清单（不得作为正确性判据）

- 通知：三平台都可能被系统丢弃（macOS 未打包/权限关闭/专注模式、Linux 无会话总线）；`notify()` 的 `delivered=True` 只表示已提交给后端。macOS 顺序 NSUserNotification → osascript（argv 传参，不拼脚本）→ log_only；不复用 pystray 的 `_notify`（`pystray/_darwin.py:120-126` 只转义 `\` 与 `"`，未处理换行/控制字符，且 `check_call` 无超时阻塞）。
- `proxy_args`/`child_egress_env`：只有 Windows 返回非空；macOS 恒空且 `egress != system` 先抛 `EgressUnsupported`，不许静默退回 system。
- TUN 检测：只用于面板提示，不参与路由与出口决策；失败返回 `method='probe_failed'` 不猜。macOS 判据是「默认路由 interface 匹配 `utun\d+` 且对端非系统保留地址」（遍历全部 `default` 行），**不得用 `is_private`**——本轮 `python -c "import ipaddress; print(ipaddress.ip_address('198.18.0.1').is_private)"` 实测 `True`，而 198.18.0.1 正是 Clash/Mihomo TUN 默认对端，用它恰好漏掉目标；Windows 按 `Get-NetRoute` 取最低度量默认路由再匹配适配器描述，`detect_tun_interface()` 仍返回命中关键字以保留 `tun_note` 文案（`egress.py:233-235`、`admin_api.py:1533-1541`）。开关 `egress_tun_detect` 必须同时进 `STATE_SETTING_DEFAULTS` 与 `/admin/api/settings` 白名单（`admin_api.py:1090-1174`），`_network_status(store)` 带参（`:1492` 无参、经 `:256` 线程池调用拿不到 Store），否则设置写不进去。

#### 6.1.5 与现状的差异（落地必须改）

- `egress.py:212-236` 的 `detect_tun_interface()` 在 `os.name != 'nt'` 时直接返回空（`:220`），macOS 无检测；Windows 只按 `InterfaceDescription` 子串匹配（`:233-235`），适配器在但不在默认路由时误报。
- `login_webview.py:674` 与 `qwen_relay.py:834` 都在向 macOS 传被忽略的 `storage_path`。
- 面板 `index.html:2586-2589` 的 `onEgressChange()` 无条件承诺 custom「出口保持一致」（该句在 `:2588`），macOS 上不成立，须带平台条件。
- 面板 `index.html:3257`/`:3346` 的硬编码模型数组与静态 LIMITS 须按 §5.7/§5.8 契约化改造，断网/无 Key 时渲染空态而非静态表。

### 6.2 平台兼容层（九个模块 + 支撑模块）

`webai2api/platform/` 九模块：`paths`、`autostart`、`tray`、`browser`、`procs`、`proxy`、`notify`、`single_instance`、`logging`；另加 §5.10.1 的 `secrets` 与 §6.1 的 `capabilities` 两个支撑模块。**有平台差异的模块**暴露 `is_available()`；`single_instance`/`logging` 用返回值与异常表达可用性，不硬造 `is_available()`。平台选择用 `WAPI_PLATFORM_BACKEND ∈ {win32,darwin,linux}`（测试用），浏览器后端选择是另一个变量 `WAPI_BROWSER_BACKEND ∈ {auto,gtk}`；两者不得混用，取值域外抛 `ValueError`。

- **paths**：platformdirs；Windows `LOCALAPPDATA`，macOS `~/Library/Application Support/webai2api`（**frozen+darwin 分支跳过 `webai2api/paths.py:63-68` 的 exe 同级探测**，否则写进 `.app` 签名封套；App Translocation 下不可写再落回退目录），Linux `XDG_DATA_HOME`；保留 `WAPI_DATA_DIR`（`webai2api/paths.py:52-68`【复核】）。首次启动探测旧目录并一次性迁移（顺序：探测 → 取锁 → 复制 db+WAL/profiles/login_state/relay_state → `PRAGMA integrity_check` → 写 `migration.done`），`WAPI_DATA_DIR` 显式给出时跳过迁移。
- **tray**：以「后端可导入」判断，不用 `os.name`（修 `webai2api/tray.py:86-97`：`:86 def run_tray`、`:87-91` docstring「Windows 上应放主线程」、`:92-94 os.name != "nt"` 早退、`:95-97 _tray_enabled()` 门禁；`:110` 的 `start_tray()` 有同一条 nt 短路须一并替换）【复核】。**pystray 的 `run()` 要求主线程**（`webai2api/tray.py:87-91`），抽层后保持「主线程跑托盘、uvicorn 在后台线程」；非 Windows 且后端缺失时 `run_tray` 返回 False（服务继续），不 raise。
- **autostart**：`enable/disable/is_enabled` 三方法；Windows winreg，macOS LaunchAgent，Linux desktop 文件或 systemd --user（修 `webai2api/autostart.py:22-23`：`:22 def _supported`、`:23 return os.name == "nt"`，`:21` 是空行不能作区间起点）【复核】。
- **browser**：`open_login/read_cookies/kill_profile_processes/profile_cookie_files/proxy_support/proxy_args/is_available`；Windows 保留 WebView2，macOS cocoa（单账号），Linux **WebKitGTK 唯一**（`WAPI_BROWSER_BACKEND=qt` 直接抛 `UnsupportedBackendError`，`select_backend("auto")` 解析为 `"gtk"`；pywebview 的 `guilib.py:117-127` 有 gtk→qt 回退会掩盖缺依赖，须在入口先调 `select_backend` 阻断）。能力探测 `probe()` 自身不抛异常：Linux 有 gi 但缺 webkit typelib 时两级 `gi.require_version("WebKit2","4.1"/"4.0")` 包 try/except，失败返回 `engine_missing` 而非抛到请求路径（`gtk.py:33-40`）。修 `login_webview.py:273-308` 的 PowerShell/taskkill 硬编码【勘察】。
- **procs**：Windows Toolhelp32/taskkill，Linux `/proc`，macOS `ps`/libproc；POSIX 子进程统一 `start_new_session=True` + `killpg`。现状 `login.py:145-146` 是 `if sys.platform != "win32": return`（POSIX 无收尾）、`qwen_relay.py:861-870` 的 `stop_relay` 只 `os.kill(pid,15)`，且全仓 `grep -rn "start_new_session\|killpg" webai2api/*.py` 零命中——三项均为**新增**，不是「已修」。
- **proxy**：winreg、`scutil --proxy`、环境变量/gsettings；TUN 检测三实现（§6.1.4）。
- **notify**：Windows toast、macOS NSUserNotification→osascript→log_only、Linux notify-send；缺失静默降级，best-effort（§6.1.4）。
- **single_instance**：沿用 `run.py:246-251` 的 msvcrt/fcntl 双实现，锁文件跟随数据目录【复核】。进程内幂等（模块级单例 + 引用计数）：`run.py` 的 `acquire_early()` 与 `create_default_app()` 内的 `acquire()` 拿同一对象，不对同一字节区间重复加 `LK_NBLCK`；`WAPI_SKIP_LOCK` 仅在 `--reload` 时生效，否则单实例保证被一个普通环境变量打穿。
- **logging**：源码、headless、exe 共用初始化，写文件并打印路径（修 `app.py:247-250` 只有 basicConfig【勘察】）；`run.py` 的 `_open_log`（`:88-113`）、调用（`:136-141`）、`root.handlers` 装配（`:194-196`）必须在同一补丁里删掉，`_LogSink`（`:143-192`）整段搬进本模块，否则双 handler + 两处不同路径；macOS 日志与 `system_api` 共用同一路径函数（`run.py:136`、`system_api.py:130-132` 现按 `sys.executable` 推导会落进 bundle）。
- **capabilities**：`PLATFORM_CAPABILITIES` 常量是 §6.1 矩阵的唯一源，每格带 `status: target|current`；面板与 `/state.network` 只展示 `current`，文档展示 `target`，`scripts/export_platform_capabilities.py --check` 在 CI 比对。

### 6.3 打包与 CI

**交付形态分工**：Linux **桌面** = 源码安装 + deb 依赖（系统 `python3` 3.12，不冻结解释器，`python3-gi` 由 `Depends` 提供，PyGObject 不打包不编译）；Linux **sidecar** = PyInstaller onedir（headless 不 import GUI，spec **排除全部 `webview`/`gi`**：`collect_all("webview")` 会把 `edgechromium.py` 内部 import 的 `clr_loader/pythonnet` 带进来，必须改白名单）；Windows 桌面/sidecar = onedir 现状不变。

- 按平台拆 `packaging/{win,macos,linux}.spec`；Windows 保留根 `webai2api.spec`（三处调用 `build-release.yml:46,54`、`build-release.cmd:14`、`build-sidecar.sh:18` 不动；onedir 由 `EXE(exclude_binaries=True)` `:93-97` 与 `COLLECT` `:107-114` 决定，`:7` 只是 docstring）；macOS BUNDLE + Info.plist + entitlements + hardened runtime + `.icns`（从 `plugin/assets/logo.png` 256×256 生成，仓库只有 `assets/webai2api.ico` 与 `plugin/package.json:34` 的 base64 data URI，后者不能直接喂 sips）；Linux `packaging/linux.spec` + desktop 文件与 hicolor 图标。
- **资产名只有一套**：桌面 `webai2api-desktop-{version}-{platform_id}.zip`、sidecar `webai2api-sidecar-{version}-{platform_id}.zip`；两族前缀互不为前缀。现状 `*-win64.zip` 同时命中两族（`build-release.yml:78` 上传、`:99` 签名回填、`:105` 发布三处都用通配，且 `:99` 是单文件目标 + 通配，dist 两族包并存时必失败），三处一律改显式文件清单。`platform_id` 由 `process.platform + process.arch` 查表：win32/x64→win64、darwin/arm64→macos-arm64、darwin/x64→macos-x64、linux/x64→linux-x64；查不到抛 `SidecarAssetError('unsupported_platform')`，不回落默认资产（回落会让 linux-arm64 拿到 x64 二进制）。
- **归档根契约**：每个包在 `archive_root` 下写 `bundle.json`，`files` 列**全量**条目（不只 exe；实测流式 sha256 处理 38.8MB 归档约 55ms，只列 exe 会让替换 `_internal/*.dll` 的本地篡改通过校验）。同名 sidecar 包实测两种布局：`dist/webai2api-sidecar-win64.zip` 平铺 682 条 38,734,534 字节（`archive_root=""`），`dist-sidecar/webai2api-sidecar-win64.zip` 包裹 `webai2api/` 713 条 38,791,450 字节（`archive_root="webai2api"`）；桌面 `dist/webai2api-win64.zip` 包裹 682 条。故 `archive_root` 必须由清单声明，不能由 kind 推断。仓库无脚本产出 sidecar 包（`build-sidecar.sh:21-25` 只 `cp -R` 到 `plugin/bin`，不生成 zip 也不生成 bundle.json），布局是历史手工产物，v1.1 规定 sidecar 一律平铺、桌面一律包裹。
- **CI matrix**：`windows-latest`、`macos-15`（arm64）、`macos-15-intel`（x64）、`ubuntu-22.04`。**macOS 标签必须用 15 系**：`macos-13`/`macos-14` 已从 actions/runner-images 标签表下线（评审轮 WebFetch 确认，本轮未复跑）。**两段式 job**：每平台 job 只产出自己那行两族 zip + bundle.json + 上传 artifact；单独 aggregate job（`needs` 全部平台 job）下载全部 artifact，跑一次 `scripts/stage_release.py` 生成**单份** `latest.json`+`.sha256`+Linux `.asc`（每 job 各生成一份清单会互相覆盖，其余平台用户 `pickAsset` 拿 0 条）。
- **POSIX 解 zip 不能靠 GNU tar**：`tarBin()` 在非 win32 返回 PATH 里的 `tar`（`sidecar.mjs:72-79`），本机 GNU tar 1.35 对两个 zip 都报 `This does not look like a tar archive`（评审 4 实测，本轮未复跑），ubuntu-22.04 默认也是 GNU tar。改用 `zipTool()`：win32 用 `System32/tar.exe`（bsdtar 3.8.9 可解 zip），POSIX 用 `unzip -Z1`/`unzip -q -o -d`，`unzip` 缺失回退 `python3 -m zipfile -l`/`-e`；ubuntu job 必须实跑这条路径（D-6）。
- 非 Windows 至少跑：import、`/health`（含 `protocol_version`）、路径回退、单实例锁、token 权限、托盘/自启能力探测；GUI 测试用 xvfb（`xvfb-run -a`）。macOS job 额外对产物自检 `codesign --verify --deep --strict`（Y-4）。

#### 6.3.4 macOS 数据落点与签名

frozen+darwin 数据根改 `~/Library/Application Support/webai2api`（`paths.app_support_dir()`），日志走 `paths.log_dir()`；源码运行仍用仓库 `data/`，行为不变。签名由内向外：dylib→so→主可执行文件（**主程序必须自己带 entitlements**，否则 JIT/可写可执行内存权限不在它身上）→ `.app` → dmg，再 `notarytool submit` + `stapler staple` + `spctl`。entitlements 首轮取 `allow-jit`/`allow-unsigned-executable-memory`/`disable-library-validation` 是**首轮取值不是验证结果**，最终以「公证通过且 D-05 冒烟成功」那版为准。Apple Developer 账号与 notarytool 凭据、SignPath 审批列为 P7 进入条件（V11）。清单只索引 zip：dmg/AppImage/deb 是给人下载的附加分发物，不写进 `latest.json`（管线只有一套解包与校验路径，多一种容器多一条无人测的分支）。

### 6.4 迁移顺序（旧编号 → §9.1 的 P 序列映射）

本表只做编号换算，执行顺序与退出标准只由 §9.1 决定。全文禁止把「阶段 0/1/2/3/4」「Phase 0」当阶段标识（仅作历史引用被指对象）：

| v1 原编号 | 原表述 | 新编号 | 说明 |
|---|---|---|---|
| 阶段 0 | 抽平台层，Windows 行为不变 | `P1`（bootstrap、secrets、paths/procs 的 Windows 冻结切片）+ `P6-a`（九模块主体与 POSIX 实现） | 同一模块在 P1 冻结签名、在 P6-a 只新增实现 |
| 阶段 1 | paths、autostart、tray、procs、proxy、logging | `P6-a`（paths/procs/logging POSIX 实现）+ `P6-b`（autostart/tray/proxy/notify） | 拆开因 tray.run() 要求主线程、proxy 依赖平台探测 |
| 阶段 2 | 浏览器引擎，先 macOS 后 Linux | `P6-b`（macOS cocoa 单账号）+ `P6-c` 前的 G-L1 门（Linux WebKitGTK，仅 Ubuntu 24.04） | **Linux 单一路线 WebKitGTK，不做 Qt 分支** |
| 阶段 3 | 打包与 CI matrix | `P6-c` | 资产命名/签名/发布在 P7 |
| 阶段 4 | 签名、公证、更新清单 | `P7` | 证书列 P7 进入条件 |
| Phase 0 | 元宝三条采集路线验证 | `P5-a` | 硬门：全失败则渠道 `blocked`，不转方案 C（D2） |
| 新增 | BrowserSessionHost 泛化 + state-only 登录 | `P4.5` | 排在 P4 之后、P5 之前；执行位置在 P2 之后、P3 之前（P3 的 qwen 复用） |

排序硬约束：① `browser_caps.probe()` 必须在 P3 就位（qwen 分流依赖），P6 只搬运并 re-export，禁止第二份实现；② P6-b 的进入条件不要求 D-6/G-L1 先完成（G-L1 用源码环境取证，是 P6-b 输出而非输入）；③ Linux qwen relay 只有 G-L1 通过才允许把 `gtkwebkit2` 写进 `qwen_relay_engines`，`relay_supported()` 与该设置同源；④ macOS qwen relay 不进任何阶段（已判否），只在 D-5 验「路径可判定」。

---

## 7. 腾讯元宝网页模型反代适配方案

### 7.1 定位

元宝是**网页模型渠道**：入口 `https://yuanbao.tencent.com/chat`，通过用户自有账号的受控浏览器会话发消息，网关把结果归一成 `/v1`。它不是官方 OpenAPI 接入，也不假设存在对话 API。

### 7.2 公开事实（分层陈述）

| 层 | 事实 | 来源 | 口径 |
|---|---|---|---|
| 入口 | 网页入口 `yuanbao.tencent.com`，首页只有品牌与下载入口 | https://yuanbao.tencent.com/ | 勘察轮抓取 |
| 产品形态 | 客服介绍页定位为多端 C 端助手 | https://kf.qq.com/faq/240426FbeY7n240426neUbYj.html | 勘察轮抓取 |
| 搜索 API | 腾讯云 WSA 产品线只列 `SearchPro`，无对话/补全 Action | https://cloud.tencent.com/document/api/1806/121811 | 勘察轮抓取 |
| 混元对话 | TokenHub 提供 OpenAI 兼容 `/chat/completions`（base_url `https://tokenhub.tencentmaas.com/v1`） | https://cloud.tencent.com/document/product/1729/111007 | 勘察轮抓取 |
| 机器人通道 | 元宝开放平台存在 Bot WebSocket 通道（`wss://bot-wss.yuanbao.tencent.com/wss/connection`），属机器人消息通道、非补全 API | 第三方文档命中，官方未核实 | 【待验证】 |
| 用户协议 | 整体约束自动化访问、账号共享、镜像/重现服务、异常频率；具体条款号待复核 | https://rule.tencent.com/rule/202403110001 | SPA，正文本轮未取得 |
| 隐私政策 | 输入输出可能用于质量分析/模型训练，可在设置关闭；境内存储 | https://privacy.qq.com/document/preview/eb9be56572ab4886b6ca124e72abf413 | 勘察轮经详情接口取得，未复核 |
| 协议线索 | 候选字段：`/api/user/agent/conversation/create` 取 id、`/api/chat/{conversationId}` SSE、Cookie `hy_source/hy_user/hy_token`、头 `X-Agentid`、体含 `model/chatModelId/supportFunctions` | https://raw.githubusercontent.com/diegosouzapw/OmniRoute/826a66f2878ac0b275365bbc0423107300334a46/open-sse/executors/yuanbao-web.ts | 第三方源码，全部【待验证】 |

> 结论：官方没有「元宝消费端对话补全 API」。要做的是元宝网页会话与技能，不是混元模型能力；后者应走 TokenHub。

### 7.3 方案对比

| 方案 | 做法 | 结论 | 理由 |
|---|---|---|---|
| A 受控浏览器中继（推荐） | 每账号一个隐藏 WebView，页面内发消息，本机 HTTP+SSE 回传 | **采用** | 与 `qwen_relay.py` 同构；登录态留 profile；不导出 cookie |
| B 裸 HTTP + 粘贴 cookie | 适配器直接 POST 对话接口 | 仅实验分支 | 第三方证据冲突：OmniRoute 只带 Cookie/X-Agentid/UA 即可发流；另一派报告称仅 cookie 会 401。必须在自有账号实测，且不复刻签名 |
| C TokenHub 混元 OpenAI 兼容 | 面板自定义站点接 `https://tokenhub.tencentmaas.com/v1` | **剥离：独立供应商 `hunyuan`，不作元宝兜底**（决策 D2） | 这是官方 API；§3.2 已把「以官方对话 API 为前置」列为非目标。把它当元宝兜底等于用另一条产品线冒充元宝渠道 |
| D recorded 回放 | HAR 重放 | 研究工具 | 静态头遇动态签名/时间戳失效 |
| E Bot WebSocket | 开放平台机器人通道 | 不选 | 是机器人消息通道，不是补全 API；且第三方文档待核实 |

**兜底口径（定死，不留分支）**：P5-a 四条采集路线（R1–R4，§7.8）全部失败 → `platforms.yuanbao.status='blocked'`，`/internal/meta.capabilities.yuanbao_relay={supported:false, reason:"phase0_failed"}`；**不生成任何 TokenHub 配置、不自动建账号、不改写 `data/models.json`**，P5 停止，转需求方决策。混元接入是**人工**动作：用户在面板 `POST /admin/api/providers/custom`（`{name:"hunyuan", base_url:"https://tokenhub.tencentmaas.com/v1", api_key, models:[...]}`），登记由 `register_provider`（`models_config.py:214-236`）完成，模型名 `hunyuan-*`，与 `yb-*` 无命名关系，**永不由系统触发**。A14 的证据白名单限定 `channel ∈ {relay,dom}`；任何 `tokenhub`/`hunyuan` 证据不计入。

### 7.4 组件与数据流

```text
面板/网关 → YuanbaoAdapter → BrowserSessionHost（kind="yuanbao"，yuanbao_relay 子进程，--single-active）
                                 ├─ 127.0.0.1:<port>  POST /chat (SSE；单活跃；冲突 409 session_busy)
                                 ├─ POST /stop  {req_id}
                                 ├─ POST /delete {chat_id}（有在途 chat 时 409）
                                 ├─ GET  /health（X-Relay-Token 必填）
                                 └─ POST /shutdown
                                        ↓ 页面内发送/旁路
                                   yuanbao.tencent.com（用户已登录会话）

进程边界（全部在 WAPI_DATA_DIR 下）：
  data/relay_state/<account_id>.json   {pid,port,provider,started_at,token} + 可选 error（仅启动失败，如 profile_locked），0600/ACL
  data/browser_profiles/<account_id>/  唯一 profile 目录（登录窗口与中继互斥持有）
  data/browser_profiles/<account_id>.lock  {role,pid,ts} 跨进程独占锁（§7.5）
  data/yuanbao_sessions/<account_id>.json  schema 2 会话索引（§7.9，只由适配器写）
```

新增：`webai2api/adapters/yuanbao/{config,client,pool}.py`、`webai2api/yuanbao_relay.py`（**只允许是 `BrowserSessionHost(kind="yuanbao")` 的入口薄壳 + `YuanbaoDriver`**；`drivers/yuanbao.py` 内不得出现 `webview.create_window`、`ThreadingHTTPServer`、状态文件读写）、`webai2api/relay_host.py`、`webai2api/relay_control.py`（provider→relay 分派，只暴露 `stop_relay(provider, acc_id, timeout=10.0, wait_exit=True)->bool` 与 `relay_alive`）、`webai2api/profile_lock.py`、`webai2api/platform_caps.py`、`webai2api/credential_mode.py`。改动：`providers.py` 平台表与 `yb-` 前缀（`infer_provider` 先走 `models_config.provider_for`，只读 `data/models.json` 的 prefixes，`:264-276`，**只改 `providers.MODEL_PREFIXES` 不生效**，必须落 `data/models.json` 的 `['yb','yuanbao']`）；`data/models.json` 的 platforms/prefixes/models 注册（依赖 §5.7 v2 结构）；`run.py` 加 `--relay-yuanbao`（保留 `--relay-qwen` 作 kind=qwen 别名一版）；`login_webview.py` 加 yuanbao 分支与两处 gate；`login.py` 登录门；`health.py` 加 `_yuanbao_check`；`internal_api.py` 加 `GET /internal/meta`（含 `platform_caps`）；`admin_api.py` 删账号停中继改能力驱动；`web/index.html` 选项/卡片/设置块**与用户协议、隐私政策链接**；`plugin/src/providers.mjs` 的 `PLATFORM_ORDER`（`:106`）加 `yuanbao`、**同时**加 `PLATFORMS.yuanbao`（`combinedModels()` 在 `:110-112` 直接取 `PLATFORMS[p].models`，只加 ORDER 会 TypeError）、`MODEL_PREFIXES`（`:135`）加 `yb`、`MODEL_FALLBACKS.yuanbao={}`；`plugin/index.mjs` 的登录方式、tool profile 与能力位消费。

**端点契约（全部要求 `X-Relay-Token`；无 token/错 token 一律 `401 {"error":"unauthorized"}`）**：`conv_key` 只在 `--single-active` host 上必填，qwen host 不带该参数仍接受无 `conv_key` 请求。

| 端点 | 成功 | 冲突/忙 | 其他失败 |
|---|---|---|---|
| `POST /chat` | 200 + SSE（五类事件 meta/reasoning/delta/done/error） | `409 {"error":"session_busy","code":"session_busy","reason":"busy\|conv_hold","same_conv":bool,"retry_after_ms":int}` + `Retry-After: 1` | 400（single-active 缺 conv_key）；413；503 |
| `POST /stop` | `200 {"ok":true}` 幂等 | 404 unknown_req_id | 401 |
| `POST /delete` | `200 {"ok":bool,"status":int}` | 409（有在途 chat/delete） | 401；501 delete_unsupported |
| `GET /health` | 200 + 白名单字段（§7.12） | — | 401（无任何字段） |
| `POST /shutdown` | 200 后退出 | — | 401 |

### 7.5 登录与授权会话

**现有登录实现与元宝需求冲突，必须新增登录模式。** 现状：`login_webview.py:538-546` 取 `creds["auth_token"]`、为空就 `continue`（成功判据硬绑非空 auth_token）；成功后把 `auth_token/device_id/settings_token/cookie` 写账号行（`:586-595,626-629`）；只有 `provider=="qwen"` 保留 profile（`:694-698`，目录选择在 `:464-467`）。

**state-only 登录**：只校验页面登录态（输入框 + 用户区探针），不抽取凭证。其认领链路必须一起改——`claim()`（`login.py:198-212`）、`is_pending()`（`:214-233`）、`pending()`（`:235-258`）与 `account_ready()`（`adapters/base.py:27-34`）现都要求 `auth_token` 或 `cookie`，不改的话元宝登录完成也认领不了（`/internal/login/claim` 恒 409，`internal_api.py:207-218`）。改法：新增 `credential_mode.py`，`profile.credential_mode=="profile"` 时以「`browser_profiles/<acc_id>` 目录存在且 `profile.login.ok`」作凭证判据，`account_ready` 改为其薄包装（保持函数名与调用方不动，6 处调用点自动继承）。

**平台能力表（单一来源 `webai2api/platform_caps.py`，不受 models.json 覆盖）**：

```python
@dataclass(frozen=True)
class PlatformCaps:
    persist_profile: bool = False            # 登录结束后保留 profile
    relay_profile_lock: bool = False         # 登录与宿主互斥占用同一 profile
    login_mode: str = 'credentials'          # credentials | state_only
    relay_kind: str = ''                     # qwen | yuanbao（relay_control 分派键）
    relay_single_active: bool = False        # 单活跃槽
    account_bound: bool = False              # conv_key→account 硬绑定，失败不换号
    conv_hold_s: int = 0; session_ttl_s: int = 0; max_active: int = 0

PLATFORM_CAPS = {
  'deepseek': PlatformCaps(), 'chatglm': PlatformCaps(), 'kimi': PlatformCaps(),
  'qwen': PlatformCaps(persist_profile=True, relay_profile_lock=True, relay_kind='qwen'),
  'yuanbao': PlatformCaps(persist_profile=True, relay_profile_lock=True, login_mode='state_only',
                          relay_kind='yuanbao', relay_single_active=True, account_bound=True,
                          conv_hold_s=120, session_ttl_s=43200, max_active=1),
}
def caps_for(p): ...           # 未知平台返回全 False 默认值（保持一次性目录旧行为）
def effective_caps(p): ...     # 运行期门：非 Windows 把 persist_profile/relay_* 与 False 相与
```

**关键落点（只替换 persist/lock 两处 gate，`login_webview.py:438-446` 的 URL/extract_js 分派必须保留并新增 yuanbao 分支）**：`login.py:289-295` 的 `if provider=="qwen": stop_relay` → `if caps.relay_profile_lock: relay_control.stop_relay(provider, acc_id, timeout=10.0, wait_exit=True)`；`login_webview.py:464-467`/`:633-646`/`:694-698` 的 qwen 判断改 `caps.persist_profile`；`admin_api.py:690-696` 删账号停中继改 `caps.relay_profile_lock`。

**profile 互斥（硬约束）**：同一 `browser_profiles/<acc_id>` 同一时刻只允许 login 或 relay 之一持有。依据不是「WebView2 抛 LevelDB 错误」（它不会），而是 `login.py:141-146` docstring 记录的「上一个登录窗口没完全退出、新窗口挂到同一 WebView2 进程并复用旧 cookie」。用 `profile_lock.py` 文件锁（15s 心跳、180s stale、**活 pid 绝不抢占**、rename 防互删、半截 JSON 按忙处理）；`stop_relay(provider, acc_id, timeout=10.0, wait_exit=True)->bool` 必须确认进程退出才 `clear_state`（现 `qwen_relay.py:843-871` 在 taskkill 后立即 clear_state、不验证退出、返回 None）。登录序列固定顺序：算 `effective_caps` → 停中继并等退出（失败则 `write_state('error', ...)` 返回，不 `Popen`）→ `profile_lock.probe` → `_kill_leftover_browsers` → 写 opening → `Popen`（助手在 `webview.start` 前 `acquire`，失败退出码 3）。

**成功判据与身份锚（H-09）**：state-only 探针为 `input && user && !login_cta && identity_raw != "" && !guest`。登录成功读用户区稳定 DOM 摘要，加盐 HMAC 前 32 位存 `profile.identity.digest`（§5.10.2），原始值不落库；命中其它账号摘要按「旧会话」处理（清页面会话 + waiting），不写 login.ok。失败一律删除并重建 profile（含 qwen 的 `persist_profile=true` 平台——这是行为变化，回滚开关 `WAPI_LOGIN_PURGE_ON_FAILURE=0` 保留旧行为一版）。

**登录探针配置**：`data/login_probe/<provider>.json` 存 `selectors`/`identity`/`stop` 候选数组（每锚点 ≥3 候选），由 `build_login_probe_js(cfg)` 生成通用探针，改版只改配置不改代码。代理复用 `login_webview.py:703-720` 的 `_webview_proxy_args` 与 `:661-668` 的 `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` 注入方式【复核】。登录方式（微信扫码/QQ/手机号）以现场页面为准【待验证】；验证码、设备校验由用户在可见窗口完成。

**spike harness（P4.5 交付，P5 复用）**：`python -m webai2api.browser_session.spike --provider yuanbao --account <acc> --route R1 --show --out data/spikes/yuanbao/<ts>`，六步 SP-1 登录探针（含未登录负向基线）→ SP-2 注入候选路线 → SP-3 固定 prompt `spike:reply-with-one-line` 收 SSE → SP-4 记录 `/stop` 前状态 → SP-5 调 `/stop` 记录前后 → SP-6 落脱敏 fixture 与 report.json；退出码 0 通过 / 2 失败 / 3 证据不足。harness 只读账号与 profile，不写账号行、不写 token 到磁盘。

### 7.6 凭据与隐私（修正初稿的先例）

**基线（按代码实读修正，R-3）**：真实做法是 **cookie 落库 + access token 周期回写**，不是「千问不落 token」。`login_webview.py:592` 登录成功把 `cookie: merged_cookie_header(...)` 写进账号行（所有 provider）；`qwen_relay.py:809-813` 每 30 秒（且 token 变化时）把页面 token 回写 `auth_token`；健康检查用该 token 直连 `_qwen_check`（`health.py:288-312`）。据此定义元宝（不是对千问现状的描述）：

1. 首选：登录态只留 profile，账号行**不存 cookie/token/settings_token/device_id**（对四列写空串清历史遗留），判据由 `credential_mode=profile` 承担，不靠「凭证列为空」隐式表达。
2. 健康检查只走宿主 `/health?detail=1`（带 `X-Relay-Token`），映射 `ok`（login_ok=true）/`expired`（false）/`relay_absent`（宿主未运行，不写库）。**禁止复用 `_qwen_check` 的直连模式，也禁止把 token 从页面导出后再直连**。
3. 身份锚是唯一的身份信息：只存 `profile.identity.digest`（HMAC-SHA256 前 32 位）与 `src`；原始 identity_raw、昵称、邮箱、手机号一律不落库/不进日志/不进状态文件。
4. profile 目录 `data/browser_profiles/<account_id>`，POSIX 0700、Windows ACL；面板一键清理须同时清账号行身份锚（`profile.identity`/`profile.login`），否则下次登录被自己旧摘要判成「旧会话」。
5. 中继状态文件只含 `pid/port/token/provider/kind/started_at` 与布尔探针，不写聊天内容；POSIX 0600（现 `qwen_relay.py:71-75` 未设权限，本阶段补）。
6. 备份：身份摘要是哈希可进备份；cookie/token 的加密与备份排除走 §5.10；profile 目录不进备份（体积大且含站点会话）。
7. 面板展示：`/state` 与 `/internal/accounts` 只回 `credential_mode`/`login_ok`/`identity_bound`/`identity_src`，不回 digest 原文（`_safe_account` 是唯一改动点）。
8. 删除联动：删账号/取消登录/登录失败 → `host.teardown` 删 profile 目录 + 状态文件，不允许留下「没有账号行的 profile」。

隐私边界：加盐摘要防的是「同机数据库或备份被读时直接看到站点昵称/邮箱」，防不了「拿到本机密钥后的重放比对」；密钥强度由 P1 的 `platform/secrets` 决定，`data/identity.key` 只是过渡。

### 7.7 协议转换（请求 / 响应 / 终止）

**请求体候选字段（字段名全部【待验证】，来源在此定死）**：`agentId`（适配器常量，Phase 0 采集）、`model`（固定字面量，占位 `yb-<to_verify>`）、`chatModelId`（按模型映射）、`prompt`/`displayPrompt`/`options`/`multimedia`/`version`（由会话与消息构造）、`supportFunctions`（搜索变体）、`conversationId`（会话映射，§7.9）。

- 关键：`model` 与 `chatModelId` **不是一回事**。`model` 是固定字面量，`chatModelId` 由映射表决定；对外名永远不写进 `model`。**不要**在请求路径上写 `assert body['model'] != external_model`（`python -O` 下断言失效且模型名相同就 500），相等与否只作测试断言（Y-01），运行时靠 `ModelUnmapped` fail-closed。
- 映射结构：v1 `internal_map` 是「名→单字符串」（`models_config.py:279-282`），装不下双值（写对象会被 `str(v)` 变 Python repr，`:97-100`）。统一到 v2 `models[mid].internal.{id, chat_model_id, model_literal, support_functions}`（超集，兼容 §5.7 与 M-15），由 P2 落地；`internal_spec(model) -> InternalSpec(id, chat_model_id, model_literal, support_functions: tuple)`，`support_functions` 在 JSON 里写数组、读取转 tuple，唯一类型。取值优先级：对象 → v1 `internal_map[mid]`（字符串落 id，仅迁移期）→ 全空。名字查找先精确再小写（v1 `internal_map` 精确匹配，客户端写大写不能判未映射）。`scenario` 不设（kimi 的 scenario 由 `_INTERNAL_AGENT_IDS`/`_INTERNAL_CHAT_IDS` 硬编码推断，全仓无读取点）。
- 会话创建：`POST /api/user/agent/conversation/create` → `id`；对话：`POST /api/chat/{conversationId}` → SSE（【待验证】）。
- 事件：`type=think` 取 `content` → reasoning；`type=text` 取 `msg` → text；未知类型丢弃降级（`transport.py:49-60` 的哲学）。原始帧必须先由 `map_yuanbao_event(raw) -> dict|None` 转成四类形状再进 `normalize_event`（后者对四类之外返回 None）。
- **终止判据**：`done`/流关闭/`stopReason` 任一出现即终止，以 reader 关闭兜底；`stopReason` 不参与控制流。对外终止帧沿用 §5.4 两套协议，不另立规则。
- 对外模型名用 `yb-<slug>`，`yb` 是网关自有命名空间，**不注册 `hunyuan` 前缀**（会抢走 TokenHub 官方混元模型名）。slug 与两个上游字面量在 P5-a 取证前一律 `verified:false`、代码只带占位条目 `yb-placeholder`，不写具体第三方模型名进正文。
- v1 纯文本：`capabilities.input=["text"]`、`output=["text"]`、`reasoning.supported=false`（think 事件存在但客户端无对应开关）；limits 保守占位 32768/8192、`verified:false`（对外经 `tag:"待验证"` 表达，不新增字段）。
- `tool_call` 不写进 `/v1/models`（冻结契约 §2.2 无此字段），由插件平台表决定（元宝 false）。

### 7.8 流式采集：四条路线与 P5-a 判定

> 标题沿用 v1（行锚），本节实际定义 **R1–R4 四条**：R1/R2/R3 是 v1 三条，R4 是补充的 UI 驱动兜底。目录与判定表按四条执行。

**先纠正前提**：千问中继的 `Authorization`/`Version`/`source` 是注入 JS 手工拼的（`qwen_relay.py:195-206`【复核】），页面只稳定提供 cookie 与站点 SDK 钩子；不能假定「注入 fetch 就自动带全站点安全头」。判据分两层：**机制可用**（注入/包装手段能否装进目标进程，与站点无关）与**站点可用**（装上后能否真看到/触发元宝请求，与站点实现有关），Phase 0 报告用两列分开记；`tap 为空` 先查机制，机制通过后才允许记「站点不可用」。

| 路线 | 抓取点 | 是否需要 document-start 注入 | 能拿到 | 拿不到 |
|---|---|---|---|---|
| R1 驱动站点自身发送函数 | 页面 store/action、React fiber props | 否（发送函数在模块初始化时已定义，导航后注入即可调用） | 站点签名、设备指纹、原生 message 结构、站点取消入口 | 未导出的私有 action 实参形状 |
| R2 旁路站点自身请求 | `window.fetch`/`XMLHttpRequest` 包装 | **取决于站点是否在初始化时缓存 fetch 引用**（若缓存，导航后包装不被调用，表现为 tap 空而非报错） | 真实 URL/方法/状态/content-type、请求头白名单、clone 后响应块增量 | 站点 AbortController 控制权、Worker/WS 内请求 |
| R3 注入 fetch 自建请求 | 自建请求 | 否 | 完整控制流、自持 AbortController | 站点发送函数内计算的签名/设备校验 |
| R4 UI 驱动 | DOM `MutationObserver` | 否 | 文本增量、思考面板文本 | usage/message_id、原生终止标记、多路候选区分 |

**注入时机（R2 必须赶在站点模块初始化前）**：pywebview 无 content-script/preload，WebView2 在 `NavigationCompleted` 才调 `inject_pywebview`（`.venv-p0/Lib/site-packages/webview/platforms/edgechromium.py:385-389`），`evaluate_js` 走 `ExecuteScriptAsync`（`:136-165`），只作用于当前文档。对象可达性（纠正常见误判）：`window.gui` 是平台**模块**（`webview/__init__.py:248,282`；Windows 下 `guilib.py:70-74` 导入 `webview.platforms.winforms`），不是 `EdgeChrome`；WebView2 控件在 `window.native.webview`（`winforms.py:195` 设 native、`:280-281` 设 browser 与 webview）。`window.gui.webview` 不存在。

三个注入通道（A/B/C，逐条 try/except，B 抛错必须回落 C）：

| 通道 | 实现 | 生效时机 | 依赖 | 状态 |
|---|---|---|---|---|
| A 原生 document-start | `window.native.webview.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync(js)`，注册后 `location.reload()` | 新文档创建前 | `window.native.webview` 可达；pythonnet 已在 hiddenimports（`webai2api.spec:74-75`） | 【待验证】 |
| B CDP document-start | `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` 追加 `--remote-debugging-port=<port>`（注入点 `login_webview.py:661-668`）→ `GET /json/list` 取 `type=page` 的 `webSocketDebuggerUrl` → `Page.enable` → `Page.addScriptToEvaluateOnNewDocument` → `Page.reload` | 新文档创建前 | WebView2 运行时接受该参数 | 【待验证】 |
| C 导航后注入 | `_wait_ready` 同款（`qwen_relay.py:736-760`） | 文档加载后 | 无 | 【复核】已实现 |

helper 契约（harness 内实现，签名固定）：`_invoke_ui(window, fn)` 用 `window.native.webview.Invoke(Func[Object](lambda: fn()))` 投到 UI 线程；`_wait_task(task, timeout)` 在 **worker 线程轮询 Task**（不在 UI 线程同步阻塞——WebView2 完成回调回投 UI 线程，仓库自己的写法是 Invoke 里 ContinueWith、调用线程再 `semaphore.acquire()`，`edgechromium.py:152-160`）；`_wait_js/_reload/_cdp_add_script`。**document-start 成功判据（两条同时成立）**：重载后 `window.__ybTapInstalled===true` **且** `window.__ybTap[0].rs==='loading'`（wrapper 在 DOMContentLoaded 前执行）；只满足第 1 条而 rs 为 interactive/complete 判该通道未生效，记 `s0_effective=false`，不记「站点不支持」。R2 两档先 S1（导航后包装，通道 C）后 S0（document-start，通道 A/B），两档都落盘：S1 有 tap → R2 用 C 落地；S1 无 tap 且 S0 有 tap → 用 A/B；两档都无 → 查 Worker/WS/SW 后仍无则 R2 判死。**A/B 不可用本身不判死 R2**，只说明 S0 档不可得。通道 B 的暴露面必写进报告：端口随机、只在中继启动阶段开启、spike 结束即关窗重启无 CDP 的会话；端口不写入 relay_state、不进 /health；生产优先 A。

**传输探测（六类覆盖）**：`WRAPPER_JS` 包装 fetch（SSE 响应用 `resp.body.tee()` 旁路一份给 `__ybFrames`，用重建的 `Response` 返回给站点，并用 `defineProperty` 补回 `url`）、XHR（progress 里读 `responseText` 增量，带 id/url）、`EventSource`/`WebSocket`/`Worker` 构造器包装、`navigator.serviceWorker.getRegistrations()`。三源交叉分时：包装法与 CDP `Network.requestWillBeSent/dataReceived` 流进行中可用；`performance.getEntriesByType('resource')` 条目在资源完成后才出现，**只用于流结束后的补充比对**，不得作通过条件。判定表：`fetch` + `fetch-resp.ct` 含 `text/event-stream` 且 `__ybFrames` 增长 → R2 可用；响应是 JSON → 走 §7.12 会话详情轮询；`xhr-progress.len` 递增（带同 id/url）→ XHR 分支；`es`/`ws` → SSE 不在 HTTP 层（`ws` 时 R3 仍可用，自建请求不受站点 WS 影响）；`worker` 且主文档 0 捕获 → R2 失效、R3 仍可用。两条副作用必写进报告：`tee` 返回重建 Response（站点若依赖 Response 身份/clone 语义可能改变行为）、wrapper 未覆盖 `Function.prototype.toString`（站点可检测 fetch 被改写）。

**R1 定位三选一（各 30 分钟时间盒，一次只推一条主路径）**：① 全局 store（遍历 `Object.keys(window)` 找同时含 send/submit/chat 函数与 conversation/messages 数组的对象）；② React fiber（从输入框取 `__reactProps$*`/`__reactFiber$*`，沿 `fiber.return` 上溯 ≤20 层取 onSend/dispatch）；③ 事件派发（原生 setter 写值 + `input` 事件，或 `document.execCommand('insertText')`，再 `button.click()`）。**命中判据统一用 DOM**（assistant 容器节点数/文本增长），**不用 tap**（R2 失败时 tap 为空，用 tap 判据会让 R1 恒假死）。选中手段写 `manifest.r1_strategy ∈ {global-store,react-fiber,event-dispatch,none}`；React 受控组件必须用原生 setter（`Object.getOwnPropertyDescriptor(proto,'value').set.call(el,text); el.dispatchEvent(new Event('input',{bubbles:true}))`）。

**R4 UI 驱动**：选择器由 Python 注入 `window.__ybSel`（不猜），`MutationObserver` 只推新增片段（`text.slice(__ybLast.length)`，不存全量快照，400 条上限）；thinking 面板单独 observer 映射 `reasoning`。终止判据任一成立即 finish：stop 选择器消失 / assistant 节点 `data-streaming="false"` / 连续 **3000ms**（`YB_IDLE_FINISH_MS`，与 P0-4 统一）无新增。停止实现 `window.__ybStop` 返回 `{ok, reason|method}`，空值保护。

**P5-a 步骤清单（P0-1…P0-6）**：执行体 `scripts/yuanbao_spike/harness.py`（**不放 `tools/`**：`.gitignore:15` 是 `/tools/`，`git check-ignore -v tools/yuanbao_spike/harness.py` 命中；裸 `python` 无 pywebview，统一 `.venv-p0/Scripts/python.exe -m scripts.yuanbao_spike.harness`）。原始捕获 `data/yuanbao_spike_raw/<run_id>/`、报告 `docs/refactor/yuanbao-spike/<run_id>/`、脱敏 fixture `fixtures/yuanbao/<build_id>/`（仓库根 `fixtures/` 未被忽略；`tests/fixtures/` 被 `.gitignore:33` 忽略且注释「含真实签发码，绝不入库」，不复用）。

| 编号 | 操作 | 证据落盘 | 通过条件 | 超时 | 判死后果 |
|---|---|---|---|---|---|
| P0-1 | `--step p0-1`（可见窗口登录 + 探针，先测未登录负向基线）、`p0-1b --profile`（新进程冷启动复验） | `p0-1-login.md`、`p0-1b-coldstart.md` | 未登录基线假 + 登录后 3 次真 + 冷启动 3 次真 + Cookie 文件（`EBWebView/Default/Network/Cookies`，`login_webview.py:311-320`）mtime 更新 | 900s+120s | 停全部，登录层不可行 |
| P0-2 | `--step p0-2a`（静态探针）、`p0-2b`（驱动后探 stop，drive_ok） | `p0-2-selectors.json` | 每锚点 candidates ≥3（数组承载）；input/send/assistant ok；stop 生成中 ok 且 `observed_after_ms>0`；drive_ok=true | 120s+180s | 杀 R4 与按钮停止；R1/R3 不受影响 |
| P0-3 | `--step p0-3a`（R1 定位）、`3b`（S1）、`3c`（S0） | `p0-3-inject.jsonl`、`p0-3-r1.json` | 3b/3c 至少一条 POST 捕获且 ct 含 text/event-stream（**不看 `stream:!!resp.body`**，JSON 也有 body）；3c 须 `ready_state='loading'`；3a 落 r1_strategy | 90min+240s×2 | 逐段判死 |
| P0-4 | `--step p0-4 --route R1\|R2\|R3\|R4`（按路线分文件，不共用） | `p0-4-<route>.raw.jsonl`（写 raw 目录）、`.normalized.json` | 首 text ≤30s 通过、15–30s 记 slow 不判死、>60s 判死；含 `2`；终止后 3000ms 静默；含正文帧丢弃 0 | 120s/路线 | 只判死当前路线 |
| P0-5 | `--step p0-5 --route <route>` | `p0-5-<route>.stop.json` | `before.frames>0`（流确实起来）且 `after.new_frames==0` 且 `after.dom_growing==false` 且 `latency≤2000` | 180s | 记 `stop_unsupported`，路线降级 |
| P0-6 | `--step p0-6`（脱敏 + build 指纹）、检查器与回放 | `fixtures/yuanbao/<build_id>/`、`p0-6-manifest.md` | `check_redaction.py` 退出 0；`replay.py --twice` 两次 sha256 相同 | 180s | 阻断交付 |

**判死顺序（一次只判一条，按依赖传播）**：P0-1 死 → 停全部；P0-2 死（input/send/assistant 或 drive_ok=false）→ 杀 R4 与按钮停止及 R2（R2 依赖驱动），R1/R3 继续；P0-3 3a 无命中 → R1 死，3b/3c 无捕获 → 查 Worker/WS/SW 后 R2 死，剩 R3/R4；P0-4 死 → 只死当前路线，按保真度 R1>R2>R3>R4 取第一条通过者；P0-5 死 → 该路线停止能力降级，全部不可停提交需求方决策；P0-6 死 → 阻断后续。**硬上限 2 人日；1.5 人日后无任一 R 通过 → 停止，出「未判定」报告**（已试路线/失败层级/缺证据），不把「未判定」写成「不可行」，且**不转方案 C**（D2）。

**证据落盘、脱敏与 build 指纹**：脱敏按位置不按猜的字段名——请求/响应头只留 content-type/accept/x-requested-with 其余值 REDACTED；Cookie 值全删只留「N 条」；URL query 值全删留键；Body 里键名大小写不敏感匹配 `id|token|key|secret|phone|email|uin|ticket|sid` 的值 REDACTED；低熵值（手机号/邮箱/uin）直接删除不哈希；时间改相对首帧 `ts_rel_ms`。Windows 用 `icacls "data\yuanbao_spike_raw\<run_id>" /inheritance:r /grant:r "%USERNAME%":(OI)(CI)F`（0700 在 NTFS 上不产生约束）。build 指纹三级：tier1 取前 5 个 `document.scripts` 的拼接体哈希（12 位），tier2 用 origin+title+排序后的 scripts 种子，tier3 仅 origin+title 标 `weak:true`；用 `document.scripts` 不用 performance 全量（懒加载 chunk 会污染指纹），tier 写 `/health.page_build` 与 manifest，`compat=stale` 判据是 manifest build_id ≠ 当前计算值（tier3 同样生效）。

**结论矩阵**：P0-1 过 + P0-2 过 + 3a 命中 + R1 过 + 停止过 + fixture 过 → R1 落地（保真最高）；3b/3c 捕获 + R2 过 → R2 落地（S1 或 S0）；3b/3c 无 + R3 过 → R3 落地（签名字段标待验证）；P0-2 死 + R4 过 → R4 落地（先满足 DOM 契约）；P0-1 过 + 全无 → Phase 0 失败（站点层）出「未判定」报告；P0-1 死 → 登录层不可行。

### 7.9 会话映射（v1 选 A，决策 D3 = 接受单活跃）

**先钉住三条不变量（v1 全部硬约束，不做配置项）**：

- **I1 单在途**：每账号中继同一时刻最多一条在途 `/chat`（`MAX_INFLIGHT_PER_ACCOUNT=1`）。第二路不论 `conv_key` 相同与否，立即 `409 session_busy`；不排队、不换号、不冷却。
- **I2 单活动会话**：每账号最多一个活动上游会话（`active.conv_key`）。换成不同 `conv_key` 需当前无在途请求且 `conv_hold_s`（120s）已过；窗口内切换返回 `409 reason=conv_hold`。
- **I3 索引不是缓存**：`data/yuanbao_sessions/<account_id>.json` 是会话索引，`resume` 恒 `false`；只服务 `/delete` 清理与面板观测，不复用上游上下文。

**I1 强制点一（中继 `/chat` 入口，跨进程权威，仅 `--single-active` host）**：现状 `ThreadingHTTPServer`+`daemon_threads=True`（`qwen_relay.py:721-722`），`/chat` 读 body 直接建 `queue.Queue(maxsize=2000)` 并登记（`:625-641`），无在途检查；`has_active()` 只是 `bool(self.queues)`（`:464-466`），`/delete` 也往 queues 登记（`:594-596`）。新增 `ChatSlot`：`try_begin_chat(req_id, conv_key, hold_s)->(ok,reason,retry_ms)`、`try_begin_maint`、`end`、`chat_busy`、`any_busy`、`conv_matches`，全部在 `runtime.lock` 内判定。`has_active()` 改为 `slot.any_busy()`（内存看护用它），`/chat` 准入只看 `try_begin_chat`。`/delete` 用 `try_begin_maint` 在途则 409。qwen host 不带 `--single-active`：不建槽、不要求 conv_key，走现有路径（其请求体无 conv_key，`adapters/qwen/client.py:762-795`；测试桩 `_IdleRuntime` 无 slot）。

**I1 强制点二（适配器 per-account 租约）**：`GenericClientPool.pick` 现只过滤 exclude/冷却/enabled/health/account_ready/日配额（`adapters/base.py:287-337`），无在途维度。新增 `SessionBusyError`（文本以 `session_busy` 开头，网关分类只认该子串）、`Lease{account_id, conv_key, owner, expires_at, release()}`、`AccountClient.try_lease(...)/lease_busy()`；`pick()` 主列表与冷却兜底都加 `and not (single_active and c.lease_busy())`，新增 `all_busy(allowed)`。TTL 640s（relay `_RELAY_STREAM_TIMEOUT=600` + 40s 余量，`qwen_relay.py:29`），**正常路径一律显式释放，TTL 只作崩溃兜底**：非流式 `_chat_core` 整体 try/finally；流式 `gen()` 的 `_producer` finally（`gateway.py:789-797`）与 `first_chunk is None` 错误路径；客户端取消也走该 finally。适配器内再加 `YuanbaoClient._account_lock`（非阻塞 acquire，finally 释放）。

**I1 强制点三（网关语义，三处不改就退化成 502 + 冷却 30s）**：`gateway.py` 在 `low = text.lower()`（`:250`）之后插入 `if 'session_busy' in low or 'relay_busy' in low: return 'busy'`；`_apply_failure`（`:301-330`）加 `if kind=='busy': return kind`（不 mark_bad/不 note_auth_failure/不 note_auth_ok）；`_friendly_error`（`:128-155`）加 `if has('session_busy','relay_busy'): return 409, '该账号正在处理另一条对话，请稍后重试'`；两条循环 break 集合加 `'busy'`，**account_bound 平台额外关闭换号**（`allow_switch=not caps.account_bound`，任何失败都 break，不 pick 下一账号）；`ac is None` 分支在停用 503 之前插 busy 判定返回 409；`_error` 加可选 `headers` 形参（`:106-110`）。

**I2/I3（稳定键、绑定表、索引文件）**：绑定键必须用**排除首条 assistant 的变体键**——精确 `_conv_key` 的哈希输入含首条 assistant（`gateway.py:274-334`），docstring 明写第 2 轮客户端回传首轮回复后键会变，现有代码靠 `ignore_assistant=True` 兜底（`:536-548`）。account-bound 平台一律用变体键，`payload['_wapi_conv_key']=conv` 在 `:536` 计算之后赋值（不能写 `:526` 旁，那里 conv 未定义）。适配器只读该值，禁止二次计算。绑定表建于 `SCHEMA`（`store.py:50-68`，由 `:117 executescript` 执行，不能塞进 `:126-131` 的 usage ALTER 循环）：`conv_bindings(provider, conv_key, account_id, updated_at, PK(provider,conv_key))`；`store` 新增 `get/set/drop/purge_bindings`，清理挂到 `start_memory_guard` 每轮（60s）与 `set_binding` 内部节流。网关在 `:536` 之后判 bound：命中且账号不可用 → 409（不换号）；无绑定且 `caps.account_bound` → `try_lease` 拿不到就 409，拿到即 `set_binding`。终止性失败（auth/banned）才 `drop_binding`，busy/超时保留。

索引文件（**只由适配器进程写**，tmp + `os.replace`，0600/ACL）：`{schema:2, account_id, active:{conv_key,conversation_id,last_message_id,opened_at,turns,state}, index:[{conv_key,conversation_id,updated_at,turns,resume:false}], limits:{max_active:1,max_index:200,ttl_s:43200}}`。`active` 为 null 或恰好 1 条，`index` 不得与 active 同 conv_key；接管时旧 active 整条移入 index（`resume:false`）再写新 active；拿不到锚点不存空 parent（`adapters/qwen/client.py:1022-1031`）。**容量口径修正**：`max_index=200`、`ttl_s=43200`（与 qwen `session_cache_ttl` 同值，`adapters/qwen/config.py:28`）；v1 的「上限 2000」抄自 `session_cache_max_size`（`:29`），那是缓存条数，不是单账号并发——v1.1 全文不再出现「元宝 2000」。**升级到 B（多会话导航）的门槛**：P5-a 给出会话 URL 形态与切换方式的可复现证据；未给前 `resume=false`、`max_active=1`。若 D3 翻案为多会话，则 I2 作废、`conv_hold_s`/`max_active` 重写并补会话 URL 证据，不允许「文档按多会话写、实现按单活跃」。

### 7.10 停止生成

**归属 P4 新增能力（H-07）**：全仓零 `abort`（v1.0 轮 `grep -rn "def abort\|\.abort(" webai2api` 零输出），qwen 中继无 `/stop`（`do_POST` 只有 `/shutdown`/`/delete`/`/chat`，`qwen_relay.py:577-640`），网关取消分支只 `cancelled.set()` 并 raise（`:865-873`）。v1「abort 是现状」的说法已删除。

- 契约见 §5.1.2：`Client.abort(request_id, *, timeout_s=2.0)->AbortResult` 幂等，中继 `/stop` 定义 req_id 生命周期（未知 404、重复幂等、终态 30s 墓碑），网关取消分支用 daemon 线程调用、**不 join**。
- 页面侧停止优先级：站点取消函数 → 停止按钮 → `AbortController`（仅 R3 自建可控）；拿不到确认则终帧 `done{stop:"unsupported"}` 并立即关闭读循环，按截断结束，**不伪造成功**。`mechanism` 由 JS 返回，不假定 stop_button 可用。
- `/stop` 的 req_id 必须在中继日志可追溯，记录「停止前上游状态 → 停止动作 → 停止后状态」；验收 A6 标「P4 后生效」。

### 7.11 超时、重试与配额

- 连接 30s、首事件 60s、空闲 90s、单轮总时长 600s（对齐 `_RELAY_STREAM_TIMEOUT=600`，`qwen_relay.py:29`）。
- **唯一尝试预算常量**：`ATTEMPT_BUDGET_TOTAL = 5`（= `gateway.py:449` 的 `MAX_ACCOUNT_TRIES`，= 冻结契约 A16「重试总次数上限 5」），换号 + 同号重试 + 适配器内部重试（DeepSeek `MAX_RATE_LIMIT_RETRIES=3`，`deepseek_client.py:77`）**共用同一计数**，不再叠乘。v1 的「网关换号 ≤2」作废（≤2 容不下 DeepSeek 内部 3 次，H-22）；§2.3/§8.2 的旧数字改引用该常量名（列入下一次全文修订）。
- **429 行为按 provider 分流（H-10）**：通用路径保持冻结 A15（429 → 换 B → 200 且 A 冷却）；元宝路径设 `no_account_rotate_on_429=true` + `conv_key→account` 硬绑定（§7.9），rate/quota 冷却本号但不换号。这条只对元宝生效，**不能写成全局规则**。§7.16「不做跨账号额度规避」与通用路径的 429 换号本来矛盾，现按此分流消解。
- `usage_log` 记 `attempts/retry_reasons/model_effective/fallback_hops`（加列走 `store.py:126-131` 迁移循环）；`retry_reasons` 定义为**不含首发**，条目数 = `attempts-1`。
- 单账号最小间隔 2–4s 抖动、并发 1（元宝由单活跃槽强制）。不开跨账号轮换规避额度（对元宝，由硬绑定机械保证）；多账号只作为不同用户身份各自独立使用。
- 首块之后不重放，避免会话里重复发言；401 只触发一次重新登录提示。**5xx/网络换号只在首块前**，且 account-bound 平台（元宝）任何失败都不换号。

### 7.12 故障降级与页面变更

`/health` 分两层，字段固定，不允许中途加语义不明的键：

| 层 | 鉴权 | 字段 | 用途 |
|---|---|---|---|
| 公开 | 无 | `ok`、`active`（=`slot.any_busy()`） | 内存看护、`RelayManager._health`、进程存活判定 |
| 明细 | `X-Relay-Token` | `login_ok`、`login_checked_at`、`page_build`、`selectors_ok`、`stop_capable`、`egress_mode`、`host_version`（元宝 11 键，见下） | 健康巡检、登录态判定、面板展示 |

- **元宝 host 11 键白名单**：`ok/logged_in/active/busy_age_ms/compat/page_build/page_ready/selectors_ok/egress_mode/uptime_s/version`；**qwen host 只验 3 键** `{ok, logged_in, active}`（其 `_Runtime` 没有 page_build/selectors_ok/egress_mode 数据源，`qwen_relay.py:451-482`，不得造假字段）。两套都**不返回 `account_id`/`url`/`port`/`pid`/对话 id**（现状 `qwen_relay.py:980-988` 会返回，属越权面）。
- 降级状态机：`login_ok=false` → `login_required`（账号 health=expired、profile.login.ok=false，不自动重试）；`ok=true, selectors_ok=false` 连续两次 → `web_changed`/`compat=stale`（账号 health=error，不换号）；进程不在 → `relay_absent`（不写 health，首次请求冷启动，启动失败才记 network）；`page_build` 变化但探针全绿 → `compat=stale`（只记日志/fixture，不阻断）；`stop_capable=false` → `stop_unsupported`（按截断结束）。
- **内存看护两处一起改**（只改一处仍会杀正在跑流的中继）：`_should_recycle` 用 `health.get('active') is False`（`qwen_relay.py:1107-1110`），回收前二次确认 `if recheck.get('active') is not False: continue`（`:1149-1152`）；`_health` 失败返回 `{}`（`:911-918`）、缺 active 键都算「不许回收」。
- 调用方带 token：`RelayManager._health(port, token, timeout=2.0)` 发 `X-Relay-Token`，`ensure()` 从 `read_state(acc_id)['token']` 取值，`start_memory_guard` 两处（`:1143`、`:1149`）同步改；取不到 token 按 `{}` 处理（不回收、不启动）。
- SSE 采集连续失败 → 会话详情轮询（1s，按 message_id 去重）【待验证】→ 明确错误；轮询同样占用单活跃槽。脱敏 fixture 按 `page_build` 归档到 `tests/fixtures/<provider>/<build>/`。

### 7.13 中继安全（不接受 fail-open）

- **鉴权矩阵：所有端点一视同仁**——`/chat`/`/stop`/`/delete`/`/shutdown`/`/health` 全部要求 `X-Relay-Token`，缺失或不匹配一律 `401 {"error":"unauthorized"}`（`hmac.compare_digest`，不回显期望值、不写日志）。现 `_authorized` 在 token 空时放行（`qwen_relay.py:536-542`）、`do_GET` 对 `/health` 不鉴权（`:571-575`）、`_health_payload` 回 `account_id`/`url`（`:982-988`）——三处 fail-open 要根除；qwen 在 P4.5 同步只改这三处（字段收敛为 3 键），不套元宝白名单。现状 `tests/test_gwfix_1102.py:373-378` 断言 403，统一 401 时同步改。
- **fail-closed 启动**：token 由 `secrets.token_urlsafe(32)` 生成，为空或长度 <32 则 `sys.exit(1)`；`write_state` 抛异常同样退出（不允许「没有 token 也先跑起来」）。状态文件键集合见 §7.4（含可选 `error`），POSIX 0600、Windows icacls 只授当前用户。
- **响应面收敛**：任何响应禁止出现 `account_id`/页面 URL/端口/pid/对话 id；`Server` 头固定 `wapi-relay`，每个响应加 `Cache-Control: no-store`、`X-Content-Type-Options: nosniff`。
- 只绑 `127.0.0.1`、随机端口，端口与 token 写 relay_state；聊天内容、`conv_key`、prompt 不进状态文件与日志。
- **egress（待实现，落点已定，W-7）**：`_helper_cmd` 返回 `(argv, env)`、`Popen(env=env)`（`qwen_relay.py:900-908,933-938`），子进程 env 含 `WAPI_QWEN_EGRESS`/`WAPI_QWEN_PROXY`；日志脱敏（错误截断 500 字，URL 只留 host，查询串与非 127.0.0.1 主机名不入日志）。

### 7.14 跨平台承载

- 元宝中继：v1 仅 Windows（WebView2）。macOS/Linux 上**不注册可服务的元宝账号**（`account_ready` 的 provider-aware 分支对不支持承载直接判不可用），请求落网关既有分支：`503` + `{"error":{"message":"该 Key 绑定的账号暂无可用，请检查账号状态","type":"unavailable","code":"unavailable"}}`（`gateway.py:600-609`）。**不新增错误码、不返回 request_id 单字段**。
- 千问中继：由 `relay_supported("qwen")` 决定（§6.1/§8.2）。Windows 是；macOS 否（`no_persistent_profile`）；Linux 条件（G-L1）。不可用时**自动降级直连**（§8.2），既不报「待 spike」也不空等。
- 无 display 的服务器：qwen 走 direct；元宝同上 503。`/internal/meta.capabilities` 暴露 `qwen_relay`/`qwen_direct`/`yuanbao_relay` 三个 `{supported, reason, engine?}` 对象，`/health` 另带 `qwen_relay` 供面板读。
- **本轮 v1.1 不新建元宝 macOS/Linux 实现**（无自有账号/真机证据，§11.5 V6/V10）；D1 的桌面线复活只保证 API+面板+至少一家网页登录可跑，元宝中继仅 Windows。

### 7.15 可设计 vs 待自有账号验证

| 可设计（本文给出） | 待验证（需自有账号登录后实测） |
|---|---|
| 中继进程生命周期、token、端口、状态文件 | 三条采集路线哪条能通过站点签名/设备校验 |
| 事件词表与归一、SSE 编码、错误映射 | SSE 字段名与终止标记（`think/content`、`text/msg`、`done`、`stopReason`） |
| 会话映射、单活跃会话、TTL/上限 | 会话 URL 形态与切换方式 |
| 超时、尝试预算、冷却、降级状态机 | 停止按钮选择器与站点取消语义 |
| 健康探针、build 指纹、fixture 框架 | 模型清单、`chatModelId`、固定 `model` 字面量、限额 |
| 面板入口、账号卡片、设置项 | 登录方式集合与额外设备验证 |
| 凭据不落库、日志脱敏、profile 清理 | 隐藏窗口是否触发风控；体验优化计划默认状态 |

### 7.16 合规与工程边界

（本节只保留可判定的工程约束；频率、并发、重试、换号的唯一出处在 §7.11 与 §7.9。）

- 定位：元宝渠道 = 单账号、本人授权、本机个人使用；一个 `account_id` 对应一个 profile 目录、一个中继进程、一个活跃会话（§7.9）。
- 凭据只留 profile，账号行不存 cookie/token（§7.6）；不共享凭据、不对外分发、不建立网页镜像。
- 不复刻站点签名/设备指纹，不自动过验证码；challenge 统一上报 `challenge_required`，由用户在可见窗口处理。
- 频率、并发、重试、换号一律由 §7.11 的机制执行：`ATTEMPT_BUDGET_TOTAL`、`YUANBAO_MIN_INTERVAL_S`（2s 抖动）、`MAX_INFLIGHT_PER_ACCOUNT=1`，以及 `conv_bindings` 硬绑定（元宝 rate/quota 不换号）。**删除 v1「不做跨账号配额规避」这类无法判定的表述**——它对元宝由硬绑定机械保证，对其它 provider 不成立（通用路径 429 会换号）。
- 面板展示元宝用户协议与隐私政策链接（与 §7.4 的 `web/index.html` 改动项同一处）；隐私政策提示输入输出可能用于质量分析/训练，关闭入口在元宝设置内。
- 协议条款号与风险评级不在本节：两者属【待复核】（§11.5 V16 相关），风险判断只保留「协议整体对自动化访问、账号共享、异常频率设有限制」这一层，不写未核实的条款号。

---

## 8. 实际已有供应商逐项治理

### 8.1 现有六家 provider 能力矩阵（另附 P5 目标行）

口径：`STATIC_PROVIDERS` 是**四家内置网页适配器**（`providers.py:61-63`）；`openai_compat` 与 `recorded` 是**两种通用接入形态**（按账号 `profile.recording` 分派建池，`providers.py:245-292`），不在 STATIC_PROVIDERS。故矩阵是「4+2」，不是六类能力。元宝**不进 STATIC_PROVIDERS**（那会打红 `tests/test_provider_toggle_1129.py:152-155`），经 `web_providers()` 追加、默认关闭；表内单列并标 P5 目标。

| provider | 接入形态 | 登录态 | 上游会话 | 真流式 | 工具调用 | 图片上行 | 会话清理 | 账号级 egress | 证据 |
|---|---|---|---|---|---|---|---|---|---|
| deepseek | 网页反代 | auth_token+cookie | conversation_id | 是（SSE）【勘察】 | 自研 tool_calling | 是 | 有 | 是 | `providers.py:61-64`、`:185-190` |
| chatglm | 网页反代 | refresh_token 换 access | conversation_id | 是（parts 增量）【勘察】 | 文本协议 | 是 | 有（受 assistant_id 限制） | 是 | 同上 |
| kimi | 网页反代 | access+refresh | chatId/parentId | 是（Connect 帧）【勘察】 | 文本协议 | 否 | 有 | 是 | 同上 |
| qwen | 网页反代 + 浏览器中继 | 页面会话 + token（每 30s 回写） | chat_id | 是（SSE 转发） | 文本协议 | 否 | **delete 已实现**（`qwen/client.py:602-613`、中继 `:619-636`），**list 未实现**（`admin_api.py:795` WAF） | 登录有、中继无 | `qwen_relay.py:808-813` |
| openai_compat | HTTP 兼容站 | API Key | 无 | 是（上游 SSE 直读） | 自动/伪桥（auto/pseudo/native） | 视站点 | 不适用 | **否**（直连 `urllib`，`openai_compat/client.py:67-82`） | `providers.py:245-292` |
| recorded | HAR 回放 | 录制头 + `cred_slots` 槽位（**已实现**，`recorded/client.py:184-190`） | 无 | 否（`resp.read()` 攒全再切，`:156`） | 无 | 否 | 不适用 | 是（`:194-209`） | 同上 |
| yuanbao（P5 目标，未实现） | 网页反代 + 受控浏览器中继 | 仅 profile（state-only）【待验证】 | conversation_id【待验证】 | 是【待验证】 | 文本协议【待验证】 | 否 | 单活跃会话，无 list | 中继 egress 待实现（§7.13） | §7 |

说明：①「图片上行」依据 `providers.py:185-187` 的 vision 白名单（仅 deepseek/chatglm），其余 `input=[text]`；②标【勘察】的单元格来自前序勘察轮，本轮未复读；③ GLM 工具轮传 `allow_promote=False` 是**思考提升策略**（`chatglm/client.py:1769-1774`），不是工具协议；④ §2.4 与 §8.1 内容重叠，本节是唯一矩阵，§2.4 只保留简述。

### 8.2 逐家治理

#### deepseek

- 形态：PoW → create chat_session → `/api/v0/chat/completion` SSE；模型名只折成 `model_type/thinking_enabled`【勘察】。
- 缺陷 1：专用池 `_sync` 只比 `updated_at`，`set_account_health` 写 health/token 不更新 `updated_at`，池里拿旧状态/旧 token（`adapters/deepseek/pool.py:188-207`【复核】）；`refresh()` 直接 `clear()` 不 dispose，泄漏 keep-alive/curl_cffi 会话。
- 缺陷 2：内部重试 `MAX_RATE_LIMIT_RETRIES = 3`（`deepseek_client.py:77`【复核】）+ 上下文重试 + 空响应重试，与网关 5 次换号叠乘。
- 治理：复用 `GenericClientPool`（它已比较 health/auth_token 并 dispose，`adapters/base.py:240-268`【复核】）；或至少复制两处逻辑；补「健康检查改状态后选号立即生效」回归；重试计入请求级预算。

#### chatglm

- 形态：refresh_token 换 access、时间戳/MD5 签名头、`assistant/stream` 增量；模型与 `assistant_id` 映射未显式化【勘察】。
- 已正确：refresh 回调落库；工具轮 `allow_promote=False` 且空轮写 `EMPTY_TURN_NOTICE`（`chatglm/client.py:713-725`、`reasoning_bridge.py:26-40`）【复核】。
- 缺陷：清理固定用默认 `assistant_id`，智能体 ID 会话删除会静默失败（`chatglm/config.py:24,162`【复核】）；签名密钥/assistant_id 是代码常量【勘察】。
- 治理：`assistant_id` 随会话缓存并在清理时按原 ID 删除；密钥/ID 移到可配置并启动校验；模型→assistant_id 显式映射。

#### kimi

- 形态：Connect 协议（`application/connect+json`，5 字节帧头）、`chatId/parentId` 增量；access 15 分钟、refresh 续期【勘察】。
- 缺陷 1：未知模型静默回落到 `DEFAULT_INTERNAL_MODEL`（`kimi/client.py:50,309-312`【复核】）。
- 缺陷 2：`_conv_key` 没有工具盐（`kimi/client.py:472-480`【复核】），工具清单或提示词版本变化后复用旧会话。
- 缺陷 3：token 续期只写内存，重启回退旧 refresh【勘察】。
- 治理：模型→内部 id/scenario 外置到注册表；`_conv_key` 加 salt；refresh 回调落库；未知模型在 `/v1/models` 标 `verified:false` 并写 warning。

#### qwen

- 形态：默认每账号隐藏 WebView2 中继（`relay_enabled=True`，`adapters/qwen/config.py:52`；分流点唯一在 `adapters/qwen/client.py:1051-1054`），直连体从 `:1056` 的 `conv_key = self._conv_key(payload)` 起（`:1056-1128`，纯 HTTP 与浏览器无关）。
- 缺陷 1：中继没有账号级 egress（`grep os.environ` 无命中），用户设置的出口与实际请求出口分离；`_helper_cmd`（`qwen_relay.py:900-908`）只返回 argv，`Popen`（`:933-938`）不传 `env=`。治理见 §7.13 W-7。
- 缺陷 2：token 每 30s 写回库（`qwen_relay.py:809-813`），健康检查走直连（`health.py:288-312`），直连自身也有旧 token 风险；**会话 delete 已实现**（`adapters/qwen/client.py:602-613` + 中继 `/delete`），**list 未实现**（`admin_api.py:795` WAF 拦截，2026-10-29 拍板不做，`HANDOFF.md:950`）；治理只补 list 或文档标注不可管理，不翻案删已实现的 delete。
- 缺陷 3：中继 token 空即放行（`qwen_relay.py:536-542`），且 `/health` 无鉴权回 `account_id`/`url`（`:571-575`、`:980-988`）。治理见 §7.13（P4.5 统一 401）。
- 缺陷 4：POSIX 进程树与 RSS 只读 `/proc`（`qwen_relay.py:1028-1086`），macOS 得 0；`stop_relay` POSIX 只 `os.kill(pid,15)`（`:861-870`），无 killpg。治理归 P6 procs 层。
- **缺陷 5（H-24）：`relay_enabled` 恒为 True，非 Windows 无可用中继却是默认路径**。失败形态两种：子进程立即退出（无 GTK/pythonnet）→ `ensure()` 0.8s 粒度 break 后抛「启动超时」（约 1–2s）；子进程挂住（有 GTK 无 display）→ 等满 45s（`:920`）。两种都抛 RuntimeError → `_classify_error` 归 network（`gateway.py:286-297`）→ `mark_bad` 冷却并换号至 5 次。治理：能力探测 `relay_supported()` + 自动降级直连（§6.1/§8.5），不写「待 spike」。
- 缺陷 6（质量，本段新增）：`qwen3.8-max`「稳定性差」只以散文注释存在（`providers.py:37` + `README.md:144-145`），且该注释与根因修复同属提交 `9d0c8f7`（多路候选交错由 `UpstreamResponseFilter` 修复，直连 `adapters/qwen/client.py:273-331` 挂 `:1094`、中继 `qwen_relay.py:286-334`、用例 `tests/test_qwen_response_filter.py`）；残余质量未复测。治理见 §5.7 规则 7–9 与 §8.5。

#### openai_compat

- 形态：无状态 OpenAI 兼容反代，`auto/pseudo/native` 三态（`openai_compat/client.py:62-64`【复核】）；每轮发全量 messages。
- 缺陷：`_open` 直接 `urllib.request.urlopen`，不走 egress（`adapters/openai_compat/client.py:67-82`【复核】）；`timeout=120`、`daily_request_limit=0` 是固定值（`adapters/openai_compat/config.py:17-18`【复核】）。
- 治理：统一 `HttpTransport`，补 proxy/egress/timeout/日配额；pseudo 模式的工具结果回填与历史压平加回归。

#### recorded

- 形态：HAR 重放，历史全量压平进 `{{prompt}}`，`resp.read()` 后切段（`recorded/client.py:156,166-174`【复核】）；走 egress（`:194-209`【复核】）。
- 缺陷：非真流式；不重试（刻意，避免重复发言）；只替换 `{{prompt}}`，不支持 `{{model}}` 与通用凭据槽位。
- 治理：升级为可流式解析 + 可选幂等重试 + `{{model}}`/通用槽位；记录录制版本，站点改版快速失败；保持「不做网络重试」的默认。

### 8.3 共享下沉清单

下沉到 `adapters/base.py` 或 mixin：`_throttle_wait`、`_conv_key`、`_cached_conv`、`_store_conv`、`_forced_retry`、`cleanup_stale_sessions`、promote 策略、tool_salt。现状这些方法在 chatglm/kimi/qwen 各有一份（`_conv_key` 三处：`chatglm/client.py:707`、`kimi/client.py:472`、`qwen/client.py:362`；`_throttle_wait` 三处【复核】），任何跨平台修复只能覆盖一份。

**promote 策略必须统一**：GLM 在工具轮传 `allow_promote=False`，Kimi/Qwen 用默认 `True`；模型只思考、不调工具时，思考被当正文下发，客户端以为本轮结束，agent 停摆（`reasoning_bridge.py:26-40` 实网注记【复核】）。统一由 `has_tools` 决定，并决定是否复用 GLM 的 `EMPTY_TURN_NOTICE`。

### 8.4 路由与登记规则

1. 模型 → provider：先查显式 `models[].provider`，再按 `prefixes` 最长匹配，最后才允许平台默认；内置网页 provider 且**未知模型**（谓词见 §5.7 规则 5：`mid` 不在已登记集合，不是 `internal.id` 为空）返回 400 `unknown_model`，`openai_compat`/`recorded` 透传。已登记模型即使 `internal.id` 为空串也照常放行。
2. `register_provider` 只增前缀，不删不改；但同 provider 自身重登记时替换旧自动项是**有意行为**（`models_config.py:237-240` 注释：先按名字登记、后发现真实前缀），保留一版，不简单改成只增。
3. `catalog.owned_by` 用实际路由函数反查，不用池 key（现状 `providers.py:358-374` 用池 key，`pool_for_model` 另走 `infer_provider`，两套口径）；`/internal/meta` 暴露 `adapter_kinds`。
4. 自定义 provider 的适配器类型在池层解析；目录不再声称单一类型。
5. **缺省模型与降级链是两件事，各有唯一入口**：缺省模型只由 `models_config.default_model(provider)` 解析（跳过 degraded）；降级链只由 `fallback_chain(mid)` + `fallback_policy` 提供（§5.7/§8.5）。面板「兜底模型」文案改为「平台默认模型（请求未带 model 时使用）」，现文案 `index.html:1021` 写「未知模型时优先用」而 `resolve_model` 不读该键，属误导，禁止把链写进 `fallbacks`。

### 8.5 模型质量与降级（M-17）

#### 8.5.1 现状与证据（全部为实读/实测）

| # | 事实 | 证据 |
|---|---|---|
| 1 | 「qwen3.8-max 稳定性差、生产建议 qwen3.7-plus」只是一行散文注释，无测量数据/日期/复测口径 | `webai2api/providers.py:37`；`README.md:144-145` |
| 2 | 该判断与根因修复同属提交 `9d0c8f7`（2026-10-25）：多路候选交错由 `UpstreamResponseFilter` 修复（直连 `adapters/qwen/client.py:273-331` 挂 `:1094`；中继 `qwen_relay.py:286-334`；用例 `tests/test_qwen_response_filter.py`）→ 注释依据的现象修复后未复测 | `git show 9d0c8f7`（v1.0 轮记录，本轮未复跑） |
| 3 | 目录不表达质量：`/v1/models` 条目只发 `id/object/owned_by/capabilities/limit` + `variants/tag/free/rate` | `providers.py:359-374` |
| 4 | 两个 default 互相矛盾：qwen 适配器与面板默认 `qwen3.8-max`，registry `default_model("qwen")` 返回 `qwen3.7-plus` | `admin_api.py:1333`、`adapters/qwen/config.py:23`/`:114`；实测 `default_model('qwen')->qwen3.7-plus` |
| 5 | v1 `fallbacks` 是平台缺省模型不是降级链：只有 `default_model()` 读它，`resolve_model()` 不查 | `models_config.py:41-46`、`:328-332`、`:307-322` |
| 6 | 多级链只存在于插件：`MODEL_FALLBACKS` 在 Magpie 侧按 HTTP `{429,500,502,503,504}` 换模型重发，自建 `x-webai2api-fallback` 头 | `plugin/src/providers.mjs:144-159`、`plugin/index.mjs:120-121`、`:492-515` |
| 7 | 网关**无模型级降级**：重试只换账号，模型不变；`grep -n fallback webai2api/gateway.py` 空 | `gateway.py:449`、`:656-658`、`:1102-1103` |
| 8 | 新增字段会被 `_normalize` 静默丢弃：顶层 `fallback_chains/quality/fallback_policy` 三键全丢；`meta` 内 quality 整块消失 | 实测命令见 §8.5.6 |
| 9 | 模型名带 provider 前缀会路由错误：实测 `provider_for('webai2api/qwen3.8-max')->'deepseek'`；插件首包发原始 body | `models_config.py:270-276`、`plugin/index.mjs:454-457`、`:483` |

#### 8.5.2 质量状态语义

| state | `/v1/models` | 可作平台缺省 | 可作链目标 | 显式请求 |
|---|---|---|---|---|
| `verified` | 列出 | 是 | 是 | 正常服务 |
| 未登记（unverified） | 列出 | 是（存量兼容） | 是 | 正常服务 |
| `degraded` | 列出并带 `quality` 字段 | **否**（default_model 跳过） | **否**（校验器拦） | **正常服务，不得静默换模型** |

硬规则：① 质量降级不是错误降级——degraded 只影响缺省选择与链目标，**绝不**把用户点名请求的输出替换；② 状态只能由数据改，不能由代码注释改（`providers.py:37` 改为一行指针）；③ `review_by` 到期不自动翻案，只带 `stale:true` + 面板黄标，翻 verified 必须有 `decided_by` 记录（Y-01）；④ 写入者是发布流程（人工），`register_provider`/模型发现器不得自动写 verified（发现到 ≠ 验证过）。`/v1/models` 的 `_model_entry` 新增 `quality`/`fallback` 两个可选键，同一提交补进 `docs/refactor/01-contract.md:693` 的 D17 行。

#### 8.5.3 谁执行降级：网关唯一执行点

**决策：执行点在网关（sidecar），插件停止自建链。** 理由：① 插件只在 Magpie 生效，桌面面板/opencode/Cherry Studio/Claude Code 直连 `/v1` 完全无降级（事实 7）；② 插件链在 429 上基本无效——网关 429 是「该平台账号全部冷却」（`gateway.py:573-586`），而 kimi/qwen 链目标同平台同账号池，换模型撞同一批冷却号；③ 两层各自重试会叠乘（插件 len(chain) 次 × 网关每次 5 次账号尝试，最坏 15 次上游调用，无共享预算）；④ 网关才知道首字节是否已发出（`_take_until_content`，`gateway.py:1217-1251`），这是能不能换模型的唯一安全边界（A9 逐字节、A11 前缀后只补错误帧）。

触发面（按解析后的错误类，不按 HTTP 码猜）：`_classify_error`（`gateway.py:242-298`）的 `rate`/`server`/`network`/`unknown` 跳模型；`auth`/`banned`/`content`/`internal` 与点名账号 `want_acc` 不跳（auth 由换号解决，换模型只会掩盖登录失效——注意这与「auth 立刻整请求返回」不同，现有多号池刻意让 auth 继续换号，`gateway.py:643-651`/`:1099-1109`）。**注意**：`_classify_error` 无 quota 分支、banned 列表不含「风控」，402/403 都归 unknown 会跳模型，与插件既有覆盖面不等价，须在 P4 明确按 `{rate,server,network,unknown}` 白名单而非「非 auth」黑名单。

#### 8.5.4 网关执行（预算与边界）

预算：总上游调用 ≤ 5，与 A16 同源，不新增常量；跳模型消耗同一计数。新增 `AttemptBudget`（共享 `MAX_ACCOUNT_TRIES=5`）+ `_hop_targets(requested, allowed_models)`（去自指、去 degraded、去越白名单、同 provider）；非流式（`gateway.py:629-681`）与流式（`_stream_with_retry` `:1067-1120`）把 `for attempt in range(MAX_ACCOUNT_TRIES)` 换成 `while budget.take()`，在「本模型已无账号可换」处跳下一模型。边界写死：① **只在首字节之前跳**（流式跳转只在 `_take_until_content` 失败位置 `:1071-1073`，`_ChainPrefix` 已返回 `:1077` 后永不跳）；② `conv` 只算一次（`:536`，跳转不改粘性键）；③ 跳模型会开新上游会话（指纹含 model，`tool_bridge.py:151-154`；`adapters/qwen/client.py:1017`/`:1123`），这是设计结果不是缺陷，适配器本就每轮发全量 messages（`:528-540`）；④ 不改 state 码，跳转失败仍按 `_friendly_error`（`:128-155`）返回原语义，不新增码、不包装成 200；⑤ Key 模型白名单逐跳复查（`:528-530` 的白名单检查在循环前，跳转目标必须先过滤，越白名单跳过该目标而不是返回 403）；⑥ `fallback_policy` 只在同一 provider 内换模型。

#### 8.5.5 观测与插件去重

1. 响应头（**只加头不碰 body**）：200 带 `X-WebAI2API-Model:<实际模型>`、`X-WebAI2API-Fallback:<requested>-><effective>`（未跳不出现）；非 2xx 只带 `X-WebAI2API-Model:<requested>`。落点 `JSONResponse(resp)`（`:717`）与 `StreamingResponse(gen(),...)`（`:918`）都要传 `headers=`；`/v1/messages` 的两条成功返回（`:1023`、`:1052`）复制内层头并把 translator 的 model 改为实际服务模型（`:1027` 现传请求模型，跳转后会撒谎）——**错误分支新建 JSONResponse（`:1014-1019`）同样要复制头**，否则「非 2xx 恒带 Model 头」在 Anthropic 端点不成立。
2. `_error()`（`:106-110`）加可选 `headers` 参数（默认 None，31 处调用不变）。
3. `usage_log` 增 `model_effective`/`fallback_hops`（与 §5.3 的 attempts 等列同批 ALTER、同批 INSERT）；`model` 记请求模型，面板统计口径不变。
4. `/internal/meta.capabilities.model_fallback = "gateway"`。
5. **插件去重**：`plugin/index.mjs:120-121`/`:492-515` 读到 `capabilities.model_fallback === "gateway"` 时 `fallbackChain={}`，只透传 sidecar 的 `x-webai2api-fallback`；读不到才用 `MODEL_FALLBACKS` 兜底。`MODEL_FALLBACKS` 保留为旧 sidecar 兼容表，内容与 `data/models.json` 的 `fallback_chains` 一致（P-02 断言）。注意插件 models() 只消费 `m.limit/capabilities.reasoning/variants/tag/free/rate`（`plugin/index.mjs:600-616`），拿不到能力位——需经 `/internal/meta` 或 `/health` 下发，实现时钉死落点。
6. 插件目录展示：`m.quality?.state === "degraded"` 且无自有 tag 时 `entry.tag="实验"`（复用既有 tag 通道，**不新增未知键**，Magpie 宿主对未知字段容忍度未验证 V4）。opencode 端不承载降级链（片段 `maxRetries:0`，`opencode_config.py:174`），A4 对其显式豁免。

#### 8.5.6 复测与阈值（Y-01）

新增 `scripts/quality_report.py`（只读 usage_log，不发请求；当前不存在，P3 交付）：`.venv-p0/Scripts/python.exe scripts/quality_report.py --days 7 --min-sample 50 --json`，数据源 `usage_log`（`store.py:51-66`，`ts` 为 epoch 秒）。判定表（阈值为【假设】，用 30 天基线校准后写死）：`calls>=50` 且（`empty/calls>=2%` 或 `upstream_err/calls>=5%`）→ 维持/回退 degraded；`calls>=100` 且 `empty<2%`、`upstream_err<5%` 且 12 条固定 prompt 盲评无「多路候选串扰」复发 → 翻 verified；`calls<50` → 维持 degraded（保守）。`qwen3.8-max` 当前 `state=degraded`、`reason=candidate_interleave_residual`、`since=2026-10-25`、`review_by=2026-12-31`。

本次实测（证明注册表今天丢字段，W-01 失败基线）：`mc._normalize({'meta':{'qwen3.8-max':{'quality':{'state':'degraded'},'tag':'x'}}})['meta']['qwen3.8-max']` → `{'tag':'x'}`；传 `fallback_chains/quality/fallback_policy` 三键后 `_normalize` 返回缺三键；`resolve_model('qwen9-unknown')` → `qwen9-unknown`、`default_model('qwen')` → `qwen3.7-plus`、`provider_for('webai2api/qwen3.8-max')` → `deepseek`。

#### 8.5.7 回滚

`fallback_policy[<provider>].enabled=false` 一键恢复「只换账号不换模型」；`quality` 只影响选择面，删除该键即恢复旧目录语义（但注意 `_normalize` 从 DEFAULT_CONFIG 深拷贝起手，种子项删不掉——实现时须允许显式空覆盖，否则回滚不成立）；插件回退一个版本即恢复自建链。

---

## 9. 分阶段路线、交付物与验收标准

### 9.1 阶段表（单一序列 P0–P7，含 P4.5）

> 本表由 21 份补丁的全部 phaseRows 合并而成，消解了先后冲突：同一阶段的多轨改动已并入一行，新增 P4.5。执行顺序与退出标准只由本表决定；§6.4 是旧编号映射，§9.2 是验收判据。人日为【估算】，非实测。

| 阶段 | 前置 | 人日 | 内容（交付物随行） | 退出标准 | 回滚 |
|---|---|---|---|---|---|
| P0 基线冻结 | — | 2-3 | 契约表征测试（`/v1` 三路由、SSE 两套终止帧、`/state`、`/internal` 握手）+ 快照层（`tests/snapshot/XFAIL.md` 5 条，各标目标阶段）+ `scripts/prebackup.py`（调 `Store.backup_to()`，SQLite 在线备份，不裸拷 db+wal）+ golden 13+12 接线 + `scripts/check_doc_refs.py` + 解除 `tools/` 忽略并入库 `tools/golden_*`/`fixtures/golden`/`docs/refactor` | 契约全绿、xfail 计数 5（strict）、备份还原演练一次成功、`git ls-files tools/golden_openai tools/golden_anthropic fixtures/golden docs/refactor \| wc -l` ≥20 且 `git check-ignore -v tools/golden_openai/replay.py` 无输出、`check_doc_refs.py` violations=0（W-01） | 回退 CI/脚本，删新增测试目录；无产品代码改动 |
| P1 安全地基 | P0 | 3-5 | bootstrap（锁/日志/迁移前快照/迁移 runner/优雅退出，两入口共用）；`platform/secrets.py` + 四列加密（读写走解密访问器）；token 单一 canon `<WAPI_DATA_DIR>/internal-token` + 旧路径迁移 + 0600/ACL（代码落点 `sidecar.mjs:229/239/241`、`paths.py:61/67`、`internal_token.py:44/45`）；`/state` 掩码 + 回环短时 reveal；回环 + Host/Origin 校验；data 权限；PII 布尔化 + 旧行清洗；`GET /internal/meta` | 本文 A9（同一 WAPI_DATA_DIR）、A12、A17 + W-01/W-02/W-05/P-02 + 密文入库/换机不可解/加密备份可还原三项（人工门 P-06b） | 旧 token 路径读取开关一版；`enc:v0` 明文读开关；管理面回退 legacy 仅回环 |
| P2 单源模型目录 | P1 | 4-6 | v2 schema（保留 `meta`/prefixes 视图/`internal.id` 回退 + 质量三键 quality/fallback_chains/fallback_policy）；保真序列化 + `validate_registry` + 只读降级；per-model limits/caps；前缀只增（保留同 provider 换前缀有意行为）；canonical 导出 + `scripts/check_catalog_consistency.py`；面板去静态表/KV 编辑器改造；`default_model` 跳过 degraded + qwen 默认值从 registry 解析；修缺陷 5 | 本文 A3/A4（含质量/链一致性，opencode 显式豁免）+ W-01/W-02/W-03/P-02 + `check_catalog_consistency.py --check=quality,fallback` 退出 0 | v1 解析器 + v1 文件快照 + `scripts/downgrade_models_v2.py`；三键缺省视为空 |
| P3 适配层收敛 | P2 | 5-8 | **Event→SSE 兼容层前置**（`adapters/wire.py` + `wire_mode` 开关 + `selfcheck` + 线协议夹具层）；SPI v2；共享 mixin 下沉（保留 `_conv_key` 盐策略差异）；`GenericPseudoClient` 三分支补帧；DeepSeek 池三元比较 + dispose（保留封禁冷却）；Kimi/Qwen token 落库；promote 统一（qwen `:1278-1280`/kimi `:1313-1318` 补 `allow_promote=not tools`）；GLM 清理按原 assistant_id；`account_ready`/`check_all` provider-aware + `browser_caps.probe()` 就位；修缺陷 1/2/3/4 | 本文 A5/A7/A8 + W-01…W-07 + M-1项 + D-13/D-14/D-15/D-34 + 四家 golden 回放通过；P3×P4 合并门 M-1 判 A5 | 适配器逐个切换，旧类 + shim 保留到四家跑通 golden；`WAPI_ADAPTER_SPI=legacy` |
| P4.5 浏览器会话宿主 | P3（执行位置在 P2 后、P3 前） | （含在 P5-b 的 2-3 中划出，总工期不变） | `BrowserSessionHost` 泛化（P2→P4.5→P3→P4→P5 顺序；进程状态机/状态文件 0600/五类事件/req_id 60s 幂等/token 全必填 401）；state-only 登录（探针配置 + 加盐摘要 + 失败删重建 + profile 互斥锁）；单活跃槽 + 401 + `/health` 分层；spike harness 六步；qwen 复用宿主并保留 13 个旧符号薄壳 | W-01…W-06、D-01…D-06、P-01…P-03、Y-01…Y-06（测试）；`WAPI_BROWSER_HOST=v2` 下 Y-07 qwen 等价全绿；`grep -rn "webview.create_window" webai2api` 计数 2、`ThreadingHTTPServer` 计数 1 | `WAPI_BROWSER_HOST=legacy|v2`，默认 legacy 直到 Y-01/Y-07 通过；`qwen_relay.py` 原实现整文件保留一版；状态文件新字段为加法 |
| P4 网关契约 | P3 | 4-6 | quota/challenge 单一判定表（§5.5）；`ATTEMPT_BUDGET_TOTAL=5` 单一常量；`usage_log` 四列（attempts/retry_reasons/model_effective/fallback_hops）；request-id 中间件；`Client.abort(req_id)` + 2s + 三段日志；`keepalive_only` 指标；错误矩阵逐类 status/code；模型跳转（§8.5.4，首字节前）；`X-WebAI2API-Model`/`-Fallback` 头；golden 回放入 CI 的 `contract` job | 本文 A6/A18 + W-01…W-07（错误矩阵）+ D-01…D-05 + 两条 golden 13/13、12/12 保持全绿；`MAX_TOTAL_ATTEMPTS` 三处同名同值 | 错误分类器开关；四列保留不删；abort 未接回退「只置 cancelled」；`fallback_policy.enabled=false` |
| P5 元宝渠道 | P1（P5-a 可并行）；P2（P5-d）；P4（P5-c 起） | 7-12 | P5-a 采集路线验证（R1–R4，P0-1…P0-6，硬上限 2 人日）→ P5-b relay+adapter（复用宿主，只写 driver）→ P5-c 注册表/UI/health/插件（`PLATFORMS.yuanbao`+`MODEL_PREFIXES.yb`+`data/models.json`）→ P5-d 契约/故障；`conv_bindings` 硬绑定 + 索引 schema 2 + `--single-active` | 正常分支 A14/A16 + Y-01…Y-05；T1 分支（R1–R4 全失败）出「未判定」报告 + `blocked`，**不转方案 C**（D2）；两条退出标准互斥，择一勾选 | 平台开关默认关；删 `data/yuanbao_sessions/` 与 `conv_bindings` 中 yuanbao 行；`--single-active` 缺省关 |
| P6 跨平台 | P1（P6-a/b 可并行）；P2（P6-d） | 8-13 | P6-a 平台脊（paths/procs + secrets/logging/single_instance 非 Windows 后端）；P6-b 桌面壳（tray/autostart/notify/proxy/browser 能力探测与降级，覆盖 37 处门禁）；P6-c 三平台打包（Linux WebKitGTK 单一路线 + deb + `packaging/{win,macos,linux}.spec`）；P6-d CI matrix（ubuntu-24.04/macos-15/macos-15-intel）；P6-e 登录 spike。**D1 已定复活桌面线**，三平台桌面 DoD D-1…D-9 全绿 | P-07（4 job 全绿 + 非 Windows 五条冒烟）+ D-1…D-9 + W-04/W-05 + G-L1 判定落盘 | 平台模块按 `WAPI_PLATFORM_BACKEND` 逐后端降级；不可用能力 `/health` 明示；根 spec 保留一版 |
| P7 发布与升级 | P2 + P6-c/d | 4-6 | 版本单一源（tag/pyproject/`__init__`/清单四域相等）；manifest（`archive_name`/`archive_root`/`exec_relpath`/`bin_name`）+ sha256 + Ed25519 清单签名；三平台代码签名（Authenticode/Developer ID+notarytool/GPG）；updater（下载→校验→原子替换→`.prev` 回滚；篡改拒绝）；缓存键 `{version}-{sha12}`；删 `SIDECAR_RELEASE` pin；`latest.json` 聚合 job | 本文 A10/A11 + W-01…W-05 + D-01…D-06 + P-01…P-03 + Y-01…Y-07（Y-3/Y-4/Y-5 需在对应 runner 实跑，未跑按未通过计） | 版本化 manifest 可回退上一版；旧 zip 分发保留；updater 保留 `.prev/` |

> **工期合计（分项相加，非实测）**：2+3+4+5+4+7+8+4 = **37 人日下限**，3+5+6+8+6+12+13+6 = **59 人日上限**（P4.5 人日从 P5-b 划出，不增加总数）。单人 7.4–11.8 周；含 15% 缓冲 8.5–13.6 周；双人日历 (37–59 + 集成 3–6)÷2÷5 = 4.0–6.5 周，含缓冲 4.6–7.4 周，关键路径（P0→P1→P2→P3→P4）18–28 人日 = 3.6–5.6 周（日历下限）。P3 按 LOC/测试数分解期望 6.0–7.9（预算 5–8），P6 分解 8.0–13.0（预算 8–13，外部阻塞 mac 真机与凭据见 V6/V11）。触发条件见 §11.5。
>
> **阶段依赖（无环）**：P0→P1→P2→P3→P4；P4.5 在 P2 后、P3 前执行（编号在 P4 后仅为阶段序列稳定）；P5 前置 P1/P2/P4；P6 前置 P1/P2；P7 前置 P2+P6-c/d。**版本单一源是 P7 交付，P6-c 不等它**（否则成环）。
>
> **阶段 × 交付物 × 验收 ID 矩阵（消除 H-21「交付物无验收」）**：P0→`C-A01`–`C-A20` 回放基线 + `D-02` 快照；P1→`D-05` bootstrap/`D-06` secrets/`D-07` `/state`/`D-08` PII/`D-09` token/`D-32` 管理面 + `W-01…W-05`；P2→`D-10` 注册表/`D-11` canonical/`D-12` 面板插件 + `W-REG-1/2/3`、`W-GLM-3`、`W-KIMI-1/4`、`W-01…W-03`（质量）；P3→`D-13` shim/`D-14` mixin/`D-15` fixture/`D-34` HttpTransport + 18 条 `W-*`；P4.5→`D-20` 宿主/`D-21` state-only/`D-35` 能力探测 + `Y-01…Y-07`；P4→`D-16` 分类器/`D-17` 列/`D-18` abort/`D-19` 可观测 + `W-DS-3` + 错误矩阵 W-1…W-7；P5→`D-22` spike/`D-23` relay/`D-24` 注册 + A14/A16/Y-01…Y-05；P6→`D-25…D-27` + D-1…D-9；P7→`D-28…D-31` + A10/A11 + W/D/P/Y 发布项。每条 `W-*` 恰属一个阶段，三节（§5.5/§8.2/§8.5）的治理项均已挂 ID 或标「不做」。

### 9.2 验收标准

**编号规则**：本文 `A1`–`A18` 保留 v1 原义（与冻结契约 `docs/refactor/01-contract.md:716-735` 的 A1–A20 同名不同义；引用契约时用「契约 A-n」）；新增项按族前缀 `W-`（治理项）/`D-`（交付物）/`P-`（阶段门）/`Y-`（元宝）编号，不复用 A 编号。所有条目须可由命令或人工步骤客观判定。

#### 9.2.1 本文 A1–A18（保留原义，冲突处按 v1.1 修订）

| ID | 验收项 | 方法 | 通过条件 |
|---|---|---|---|
| A1 | headless 不挂 `/admin`、`/system`；`/internal` 必须 token | 三种模式请求路由 | 404/401 符合预期 |
| A2 | 内置网页 provider 的**未知模型**不回落实体（谓词见 §5.7 规则 5，不是 `internal.id` 为空） | 请求未登记模型 | 400 `unknown_model`；`openai_compat`/`recorded` 透传；已登记但 `internal.id=""` 的模型照常 200 |
| A3 | 刷新模型前后路由不变 | 对 chatglm/kimi/qwen/deepseek 各跑一次 register | 前缀集合不减少；保留同 provider 换前缀的有意行为 |
| A4 | 四端模型/限额/能力/**质量状态/降级链**一致 | CI diff（Python `/v1/models`/面板/插件/opencode）+ `scripts/check_catalog_consistency.py --check=quality,fallback` | 无差异；`capabilities.input/output` 形状不变；质量与链在三端相同；opencode 显式豁免（不承载链）；degraded 不作缺省或链目标 |
| A5 | 终止帧恰好一次 | 契约测试 stop/tool_calls/error 三分支 + 两套 golden | OpenAI 正常 EOF 补一次、异常至多一次、带内 error 0 追加；Anthropic error 后无 `message_stop`；取消分支 0 帧（§5.4） |
| A6 | 取消触发上游停止（P4 后生效） | 取消后查 `/stop` 日志与 2s 超时 | `abort(req_id)` 被调用且幂等；记录「停止前→动作→停止后」；`stop_unsupported` 可复现；A6 在 P4 前为 N/A |
| A7 | health/token 更新即时生效 | 改状态后立即选号（确定性单测，不依赖 5s 节流） | 命中新状态；两池 `updated_at` 严格递增、refresh dispose 旧 client |
| A8 | Kimi/Qwen token 续期落库 | 重启 sidecar 后请求 | 不回退旧 token |
| A9 | token 单一路径 + 0600 | 插件 spawn 与手工 headless 两种启动（**同一 `WAPI_DATA_DIR`**） | 两者拿同一 token；POSIX 0600/目录 0700，Windows ACL |
| A10 | sidecar 下载校验 | 篡改 sha256 | 拒绝执行并删除（流式 sha256 + 清单签名，§10.3） |
| A11 | 版本一致性 | 发版前检查 | 四域（tag/pyproject/`__init__`/清单）各自一致，不一致即失败 |
| A12 | `/state` 不含明文 Key | 调用管理 API | Key 掩码；profile 无 PII 值；短时 reveal 端点可用（否则面板片段失效） |
| A13 | 迁移前有快照且可还原 | 注入坏迁移（`WAPI_TEST_FAIL_MIGRATION=2`） | 快照写在 DDL 前、失败还原并退出 78 且不重跑迁移 |
| A14 | 元宝网页渠道可判定（**不含方案 C**） | 假 relay 契约 + P5-a 四条路线证据 + 脱敏 fixture，证据 `channel ∈ {relay,dom}` | 事件序列/停止前后/challenge/降级四路径各有时间戳；`tokenhub`/`hunyuan` 证据不计入；R1–R4 全失败 → `blocked` 并出「未判定」报告 |
| A15 | 三平台 CI + 桌面 DoD | matrix 全绿 + D-1…D-9（D1 复活桌面线） | 全绿才允许 release；Linux/macOS 桌面包可启动、面板可开、至少一家网页登录成功 |
| A16 | 元宝中继无 token 即拒绝 | 无 token 请求 `/chat` | 401（所有端点含 `/health` 统一 401，§7.13） |
| A17 | PII 不落库 | 健康检查后查账号 profile | 只有布尔标记与加盐摘要，无 email/phone/nickname 值 |
| A18 | usage attempts 可查 | 迁移后查询 | attempts/retry_reasons/model_effective/fallback_hops 四列存在且写入 |

#### 9.2.2 治理项 W-*（每条可被命令或人工步骤判定）

**终止帧/错误矩阵（P4）**：W-01 两条 golden 回放 13/13、12/12 且去重后字节不变；W-02 适配器未发 DONE 时正文末尾恰好 1 条 DONE 且不靠基准自证；W-03 前缀后异常 error 块 + 至多 1 条 DONE、已发 DONE 时 `error:post_done` 且不 mark_bad；W-04 取消 0 帧且 usage `cancelled`；W-05 Anthropic error 后 `message_stop`/`message_delta`/`content_block_stop` 计数 0；W-06 `finish()` 幂等 + `after_finish_frames` 递增；W-07 连发 2 条 DONE 透传且 `done_seen==2`/`done_repeated==1`；W-08 `/v1/messages` 响应体不含 `[DONE]`；W-09 带内 error 后 0 终止帧且 `error_terminated=true`；W-10 四计数器各递增 1；W-11 `sse_terminal` 声明与直连观测一致；W-12 两条 401 按 `X-Webai-Reason` 可区分；W-13 六个冻结状态码归属不变；W-14 challenge 唯一新增类别且只改流式；W-15 池级四态带 reason；W-16 六处变更逐条固定；W-17 SSE 带内帧带 reason 且 `_apply_failure` 只调一次；W-18 reason 不顶替 code。

**模型注册表与质量（P2）**：W-19 v2 三键往返不丢；W-20 v1 迁移幂等且 `fallbacks` 不混为链；W-21 校验器拦六类非法注册表；W-22 `default_model` 跳过 degraded；W-23 `check_catalog_consistency.py --check=quality,fallback` 退出 0；W-24 插件无二次降级（能力位命中时单次上游调用）。

**逐家治理（P3）**：W-DS-1 池选号用最新 health/token；W-DS-2 refresh dispose 旧客户端；W-DS-3 429 内部重试并入请求级总预算；W-GLM-1 清理按原 assistant_id；W-GLM-2 密钥/ID 外置 + 启动校验；W-GLM-3 模型→assistant_id 映射进注册表（保留 24 位直通分支）；W-KIMI-1 模型→内部 id/scenario 外置；W-KIMI-2 `_conv_key` 加工具盐；W-KIMI-3 refresh 落库；W-KIMI-4 未知模型 verified:false + warning；W-QWEN-1 relay 能力探测、不可用降级直连；W-QWEN-2 中继注入 egress；W-QWEN-3 健康检查走 `/health` 且仍验凭证；W-QWEN-4 会话 list 不做（已标「不做」+替代验收：admin 不渲染 list 入口）；W-QWEN-5 relay token 必填 + 401；W-QWEN-6 procs 平台实现；W-OAI-1 统一 HttpTransport；W-OAI-2 pseudo 回填/历史压平；W-REC-1 可流式切片；W-REC-2 幂等重试默认关；W-REC-3 `{{model}}` 槽位；W-REC-4 录制版本 + 快速失败；W-SPI-1 共享 mixin 单实现（grep 三目录零命中）；W-SPI-2 工具轮 promote 统一（三家，deepseek 不纳入）。

**路由登记（P2）**：W-REG-1 路由顺序与未知模型 400；W-REG-2 前缀登记规则；W-REG-3 owned_by 与 adapter_kinds 同源。

#### 9.2.3 交付物 D-*、阶段门 P-* 与元宝 Y-*

**D-*（逐条命令见各章）**：D-01 三模式路由矩阵；D-02 契约/快照测试套 + XFAIL.md；D-03 golden 回放入 CI；D-04 `check_doc_refs.py` 与迁移前快照；D-05 bootstrap；D-06 secrets + 四列加密 + 解密读路径；D-07 `/state` 掩码 + reveal；D-08 PII 最小化 + 面板文案；D-09 token 单一路径 + 权限；D-10 注册表 v2 + 迁移器；D-11 canonical 导出 + 一致性脚本；D-12 面板/插件去静态表；D-13 Event→SSE shim；D-14 共享 mixin + conv_cache 扩展；D-15 四家 fixture；D-16 错误分类器 + 预算常量；D-17 usage 四列；D-18 abort + `/stop` + req_id；D-19 可观测；D-20 BrowserSessionHost（状态文件 0600、五类事件、req_id 幂等）；D-21 state-only 登录；D-22 元宝 spike 报告 + 脱敏 fixture；D-23 元宝 relay + adapter；D-24 注册表/面板/插件；D-25 平台九模块；D-26 三平台 spec + 资产命名；D-27 CI matrix + 非 Windows 冒烟；D-28 版本三域一致；D-29 manifest + sha256；D-30 签名/公证（unsigned 登记）；D-31 updater（篡改拒绝/回滚）；D-32 管理面边界；D-33 登录 spike；D-34 统一 HttpTransport；D-35 中继能力探测 + token_ok + 401。

**P-*（阶段门）**：P-01 P0 全绿（含契约回放与 xfail 5 条）；P-02 P1；P-03 P2；P-04 P3（本阶段治理项全通过）；P-05 P4.5；P-06 P4（分 P-06a 密文入库/加密备份可还原、P-06b 换机不可解人工门）；P-07 P5；P-08 P6；P-09 P7。

**Y-*（元宝）**：Y-01 质量复测结论落盘；Y-02 方案 C 作为独立供应商可在本地 mock 接入且与元宝隔离（不依赖真凭据）；Y-03 全文不再出现「元宝 2000」；Y-04 `/internal/meta.platform_caps.yuanbao` 固定 8 键；Y-05 真机端到端（登录→对话→追问→删除，人工记录）；Y-06 插件可见可选 `yb-*` 并跑一次工具轮；Y-07 qwen 宿主迁移逐字节等价；Y-08 `web_changed` 快速失败；Y-09 元宝数据落点（profile 0700、状态文件 0600、日志无正文）；Y-10 `/health` 鉴权与字段白名单（无 token 401 且不含 account_id/url）。

#### 9.2.4 撞号对照（本文 A* vs 冻结契约 A*）

| 本文 ID | 同号契约 ID | 冲突 | 现编号 |
|---|---|---|---|
| A5（终止帧） | 契约 A5（400/413） | 同号不同义 | 本文 A5 / 契约 A05 |
| A9（token 路径） | 契约 A9（逐字节拼接） | 同号不同义，H-01 直接对撞 | 本文 A9 / 契约 A09 |
| A10（sidecar sha256） | 契约 A10（网关不补 DONE） | 评审点名撞号 | 本文 A10 / 契约 A10 |
| A12（`/state` 掩码） | 契约 A12（usage 估算） | 同号不同义 | 本文 A12 / 契约 A12 |

**契约域变更程序**：契约判据冻结不得改写；若 §5.4 定稿确需新终止帧口径，由该轨提出 `C-A21` 并在本表登记差异与生效阶段；在登记完成前，P3/P4 的契约 A9/A10/A20 回归按冻结原文判定。凡终止帧语境出现裸「A9/A10/A20」，一律指契约 A09/A10/A20。

---

## 10. 测试与发布策略

### 10.1 测试分层

1. **契约层**：写期望行为（修好之后的正确语义），失败即阻断。
2. **快照层**：只记录现状，已知缺陷标 `xfail`/`todo`，防止「先冻结 bug 再修」；进入 P3/P4 时把对应快照升级为契约断言。
3. **协议夹具**：DeepSeek PoW/SSE、GLM parts、Kimi Connect 帧、Qwen 中继事件、元宝脱敏 SSE；按页面 build 归档。
4. **线协议层（P3-0 交付）**：`fixtures/wire/<provider>/<case>.ndjson`，每条一个 Event 脚本加该家 `WireProfile` 下的期望帧字节，逐帧对拍（拼接后比对会掩盖分块漂移）；`monkeypatch` 冻结 `time.time`/`uuid.uuid4`。golden 13+12 只覆盖网关透传（FakeClient 直接吐录制帧、账号固定 deepseek），**不能证明 chatglm/kimi/qwen 的 shim 字节等价**，线协议层是必需的第二道门。
5. **故障注入**：429/401/5xx/超时/断流/空响应/仅心跳/客户端取消/停止生成/挑战。
5. **平台**：路径回退、单实例锁、token 权限、托盘/自启降级、进程树清理；Linux 用 xvfb。
6. **发布**：artifact 命名、sha256、版本一致性、解压路径穿越。

### 10.2 CI 门禁

- `pytest -q` 全量 + `node --test` 全量作为 release 的前置 job；`release` 显式 `needs` 测试 job（修 `build-release.yml` 无测试【复核】）。
- matrix 增加 macOS/Linux；插件测试不再只跑 14 个文件（`plugin-test.yml:40`【复核】）。
- 发布前只读检查：`pyproject`/`__init__`/两份 `package.json`/`sidecar.mjs`/HTML 缓存串一致，否则失败。
- 新增一致性测试：`capabilities.reasoning.supported` 布尔、`m.capabilities?.reasoning?.supported === true`、sidecar 资产名随 `process.platform` 变化。

### 10.3 构建、签名、发布与升级

- 产物：桌面 `webai2api-desktop-{version}-{platform_id}.zip`、sidecar `webai2api-sidecar-{version}-{platform_id}.zip`（§6.3 两族前缀互不包含），每个附 `.sha256`；包内 `bundle.json` 列全量文件 hash。现状 `*-win64.zip` 通配同时命中两族，`build-release.yml:78/99/105` 改显式清单。
- 签名：Windows SignPath/Authenticode（`:80-99` 现状保留）；macOS Developer ID + hardened runtime + notarytool + stapler（由内向外签 dylib→so→主程序→.app→dmg，主程序自带 entitlements）；Linux GPG detached + deb 元数据签名。**未配置签名则标 `unsigned:true` 且不进自动升级**（推翻 `build-release.yml:15` 的「照常发未签名包」）。
- 清单：`latest.json` 含 `schema_version/key_id/version/protocol_version/release_seq/expires_at/assets[]`，asset 含 `archive_name/archive_root/exec_relpath/bin_name/url/size/signature`；Ed25519 分离签名 `latest.json.sig`（先验签再 JSON.parse），`release_seq` 严格递增 + `expires_at` 防重放。插件按 `process.platform+arch` 查 `platform_id` 选资产，查不到抛 `unsupported_platform` 不回落；流式算 sha256，失败删除；解压前拒绝路径穿越（含符号链接/硬链接条目），POSIX `chmod 0o755`。缓存键 `{version}-{sha256前12}`，**.verified 标记 + exe 存在即复用**（不每次重算全树），当前键永不 GC。
- 升级：下载到临时目录 → L1/L2/L3 校验 → 解压到 staged → 全树校验 → 原子 rename 到 `app/{version}/`，旧版改名 `app/.prev-{version}` 保留 7 天；exe 被占用 → `upgrade_in_use` 不替换运行中的镜像；回滚 = `.prev` 改回。`macOS 客户端不重签不重公证`（无 Developer ID 私钥），只做 `codesign --verify` + `spctl` 校验，失败回滚。
- 插件：`plugin/bin` 不进 npm 包——**两处都改**：`plugin/package.json:7-13` 的 `files` 去 `bin`，根 `package.json:11-13` 的 `files:["plugin"]` 展开成显式列表（否则从根发布仍把 82MB `plugin/bin` 打进去）。源码 checkout 有 `plugin/bin` 时须有 `bundle.json` 并过自校验（`build-sidecar.sh` 现只 `cp -R` 不生成，须补 `gen_bundle.py`）。`WEBAI2API_SIDECAR_URL` 旁路必须同时给 `WEBAI2API_ALLOW_UNVERIFIED=1` 和 `WEBAI2API_SIDECAR_SHA256`（否则 `unverified_override_forbidden`/`override_sha256_required`），不走 L1/L3 但仍过 L2。运行期只信 manifest。

### 10.4 遥测与隐私

- 默认本地结构化 JSONL（request id、provider、model、延迟、错误码、attempts），不记正文与凭据；默认不上传。
- 上传型遥测作为显式 opt-in，独立开关，匿名化；关闭后无外发。
- 数据保留沿用 `usage_retain_days`；提供「清理 profile / 会话缓存 / 日志」入口。
- 元宝隐私提示：展示隐私政策链接与本地留存说明；训练开关由用户在元宝设置内确认。
- 备份默认排除凭证列或整库加密；恢复流程写入文档。

---

## 11. 风险、回滚与待决策

### 11.1 风险登记

| 风险 | 可能性 | 影响 | 缓解 |
|---|---|---|---|
| 元宝页面改版/选择器漂移 | 高 | 渠道不可用 | build 指纹 + 探针 + fixture + `web_changed` 快速失败 |
| R1–R4 全过不了站点校验 | 中 | 网页渠道不可用 | P5-a 硬门；全失败 → `blocked` + 需求方决策，**不转方案 C**（D2）；混元是独立供应商 |
| 登录态有效期未知 | 中 | 频繁重登 | 401 驱动 + 可见窗口重登 + 健康状态区分 |
| 非 Windows 浏览器后端差异 | 高 | 跨平台延期 | D1 已定复活桌面线；macOS cocoa 单账号、Linux WebKitGTK 单一路线，capability 表声明；登录 spike 单独立项 |
| 并发模型改造回归 | 中 | 流式/记账错误 | 分阶段，先抽象后替换；离线桩 + 受控并发 |
| 供应链（sidecar 下载） | 中 | 执行被替换 | manifest + sha256 + 版本比对 + 签名第二层 |
| 凭据泄露（同机多用户） | 中 | Key/账号被读 | 加密列 + 0700/0600 + admin 鉴权 + 备份加密 |
| 条款/频率约束 | 中 | 账号受限 | 单账号本人使用、不共享、不做配额规避、异常即冷却 |
| 模型清单继续漂移 | 中 | 路由错误 | 单源 + CI 一致性 + 未知模型 4xx |
| 无 D-Bus 的 headless keyring 失败 | 中 | sidecar 启动失败 | 密钥矩阵降级到 0600 密钥文件并告警 |

### 11.2 回滚

- P1：保留旧 token 路径读取；鉴权可开关。
- P2：保留 v1 解析器；注册表可回退到旧常量。
- P3：适配器逐个切换，旧类保留一个版本。
- P4：错误分类器开关；attempts 列保留（不删列）。
- P5：平台开关默认关闭；中继进程可单独停。
- P6：平台模块按后端开关降级；不可用能力在 `/health` 明示。
- P7：保留旧 zip 分发；manifest 可回退到上一版本。

### 11.3 待决策与已定项

**已定（推翻走变更记录，见 §0 决策记录与本节）**：

- D1 桌面线复活（含 Linux/macOS 桌面）——用户本任务明确，覆盖 `README.md:8,23`/`HANDOFF.md:950` 旧拍板。
- D2 方案 C 不作元宝兜底——用户本任务明确，剥离为独立供应商 `hunyuan`。
- 元宝默认关闭、Windows 首发、由用户显式启用；遥测默认全本地不上传；元宝凭证只留 profile 不落库（换取健康检查直连的方案否决）。这三项 v1 已定，v1.1 保留，不再是待决策。

**真正未决（拍板时点）**：

1. **Q-1 管理面鉴权形态**：恢复本地会话 token，还是保留 loopback + Host/Origin 校验并只做 Key 掩码？（未决，P1 前；现状 `admin_api.py:144-149` 的 `_guard` 恒 None、注释记 2026-11-28 已拍板无密码流程）
2. **Q-2 版本治理**：core/plugin/sidecar 三元兼容矩阵，还是统一单一版本号？（未决，P7 前；现状四轨）
3. **Q-4 旧数据目录迁移**：exe 同级 `data/`、`~/webai2api/data` 是否一次性迁移到 platformdirs 路径？（未决，P6 前）
4. **D3 元宝 v1 单活跃**：接受 `MAX_INFLIGHT_PER_ACCOUNT=1`/`max_active=1`/`resume=false`（本版默认）还是翻案多会话？（未决，P3 开工前；翻案则 I2 作废并重出 W-05/Y-01/Y-02）

推翻任何已定项必须写变更记录（P0 创建 `docs/refactor/CHANGELOG-refactor.md`，条目写明「改了哪条、影响哪些验收与阶段」），并同步 §0 决策记录与 §9.1/§9.2。

### 11.4 待实测清单（V1–V16）

评审第七章 V1–V16 是**仍属推测的项**，集中于此；每条写测法、判据、失败降级，进入实现前必须补齐证据，不能当作已确认。本轮未执行任何测试/构建/真机验证，全部状态为「未验证」。

| # | 假设 | 测法（命令/步骤） | 判据 | 失败降级 |
|---|---|---|---|---|
| V1 | 全量 pytest 全绿（104 文件） | `pytest -q` | 零 failures/errors；xfail 按预期 | 按失败项回退对应阶段，不放行 release |
| V2 | 元宝 R1/R2/R3 任一条过站点签名/设备校验 | 自有账号 + P5-a harness 四条路线 | 每路线 pass/fail + 证据 + build 指纹 | 全失败 → `blocked` + 需求方决策，不转 C |
| V3 | 元宝 SSE 字段/终止标记/会话 URL/chatModelId/限额 | 真实页面抓包 | 字段与占位一致且稳定 | 字段继续标【待验证】，不进正式 catalog |
| V4 | qwen3.8-max 在 `UpstreamResponseFilter` 后仍有残余质量问题 | `scripts/quality_report.py --days 30` + 12 条 prompt 盲评 | 阈值 2%/5% + 盲评无串扰 | 采样 <50 维持 degraded（保守） |
| V5 | WebView2 profile 跨进程重启保留 HttpOnly `hy_token` | 登录→关窗→中继冷启动→发消息 | 3 次探针为真、Cookie 文件 mtime 更新 | 登录层不可行，P5-a 判死 |
| V6 | 隐藏窗口不触发元宝风控、2–4s 抖动足够 | 真实账号观测 | 无 challenge、无异常冷却 | 记 A14.4 challenge，降 UI 驱动或停 |
| V7 | macOS cocoa 忽略 `storage_path` | 真机 pywebview cocoa | `grep storage_path cocoa.py` 仍 0 命中 | macOS 单账号/整库隔离（§6.1） |
| V8 | `macos-15`/`macos-15-intel` runner 可用、能装 PyGObject/WebKitGTK | 试跑 CI matrix | job 全绿 | P6 收缩 API+sidecar，桌面 DoD 记 N/A（T3） |
| V9 | AppImage/deb 构建可行（typelib、gtk 插件） | Linux 真机构建 | 产物可安装启动 | 只发 deb/源码，放弃 AppImage |
| V10 | `plugin-v0.1.27` 资产存在、是否只有 win64、签名状态 | 查 GitHub Release | 资产与清单一致 | 走 manifest 显式 URL + sha256 旁路 |
| V11 | Magpie 宿主是否发布 macOS/Linux、插件契约允许非 Windows | 查宿主文档/实测 | 宿主列表含三平台 | 桌面端仅 API+面板，插件侧标不支持 |
| V12 | Apple Developer 账号/notarytool 凭据、SignPath 审批 | 组织侧确认 | 凭据就绪 | 未签名产物标 unsigned、不进自动升级（T5） |
| V13 | 人日 37–59 真实性 | 历史同类项目数据 | 偏差 ≤20% | 触发 T2 重估 P3/P6 |
| V14 | Kimi refresh 是否轮换、旧 refresh 失效 | 自有账号 | 轮换后旧 refresh 失效 | 保持落库刷新，不依赖轮换 |
| V15 | pystray Linux 后端、GNOME 无托盘区、Wayland 不可用 | xvfb + 桌面会话 | 三环境行为与 capability 表一致 | 无托盘则服务继续、标 unsupported |
| V16 | WKWebView（Safari UA）不补 `sec-ch-ua`，上游指纹与 Windows 不同 | 真机抓包 | 指纹差异不影响登录 | 按平台声明差异，登录 spike 单独立项 |

**工期变更触发条件**：T1（P5-a 全失败→总工期 32–50）、T2（P3 复用折扣失效→40–62，须 v1.2 变更）、T3（mac 真机/凭据不可得→35.5–56.5，桌面降 API+sidecar）、T4（桌面线不复活→已由 D1 排除，若翻案则 35.5–57.5）、T5（签名凭据不可得→35.5–57，改未签名+校验清单）。每个触发都须同步 §1 摘要与 §9.1 口径，不许静默吸收。

---

## 12. 补丁核销表

> 21 份补丁/挑错的 **59 个项号**逐条列「编号｜问题｜本版处理」，一个不漏。处理栏的「已并入」指该项的 sections/phaseRows/acceptance 已合并进对应章节；「部分」指核心结论采纳、但其中被挑错自身证伪的分支已剔除。所有验收均未运行（见 §13）。

### 12.1 全部 59 项号

| 编号 | 问题（挑错/补丁要点） | 本版处理 |
|---|---|---|
| c8-01 | §5.4 终止帧统一与 A9/A10/A11/A20 冲突；golden 进 CI 前置（tools/ 被忽略） | 已并入 §5.4：双协议拆分、A9/A10/A11 修订 + A20 保留、勘误清单、W-01…W-11、`.gitignore` 解除与入库前置、三条未验证门 |
| c8-02 | §5.5 auth→502 打破 golden；401 两文案合并会改字节 | 已并入 §5.5：状态零漂移、401 拆两行、13 行单一表、四处落点、W-1…W-18 |
| c8-03 | SPI v2 缺 Event→SSE 兼容层，P3 无法单独交付 | 已并入 §5.8：wire.py 唯一写者、WireProfile 序列化、逐家切换顺序、selfcheck、线协议夹具层 |
| c8-05 | A2/A3/A4/A6/A7/A12/A15 按字面不可执行 | 已并入 §9.2：A2 用未知模型谓词、A3 用四家、A7 deterministic、A12 加 reveal、A15 拆三平台 DoD；阶段表同步 |
| c8-06 | §7.10 abort 写成现状（全仓零实现） | 已并入 §5.8/§7.10：abort 为 P4 新增、AbortResult、daemon 不 join、中继 /stop req_id 生命周期、A6 标 P4 后 |
| c8-08 | §7.11 预算三个互斥数字；元宝 429 换号越界 | 已并入 §7.11：`ATTEMPT_BUDGET_TOTAL=5` 单一常量、429 按 provider 分流、元宝硬绑定不换号 |
| m-22 | sticky_key 与 session_key 混用、6h/12h 同名 | 已并入 §5.6：两个键分表、两个 TTL 常量、salt 覆盖 qwen/kimi/deepseek、W-01/W-02/W-04 |
| c8-04 | v2 schema 静默丢 meta/prefixes/internal_map | 已并入 §5.7：meta 顶层保留、prefixes/internal_map 派生镜像、v1 回退、A4 三项不丢断言 |
| m-28 | 面板/host 静态表未改、掩码后片段失效、A15 拆分 | 已并入 §5.7/§5.9/§9.2：面板去静态表、reveal 端点、A15 三平台 DoD |
| c8-07 | 元宝 internal_map 双值不可执行；yb-* 落 deepseek | 已并入 §7.7/§7.4：v2 `internal.{chat_model_id,model_literal}`、`data/models.json` 注册 yb 前缀 |
| c8-15 | 插件平台表写死四家、yb-* 被过滤 | 已并入 §7.4：PLATFORM_ORDER + PLATFORMS.yuanbao + MODEL_PREFIXES.yb 一并改，A14 增插件可见 |
| m-20 | §8.1 六类矩阵与 4+2 冲突、无 yuanbao 行 | 已并入 §8.1：4+2 口径 + P5 目标行 |
| c8-11 | P1 缺 bootstrap / 迁移前快照顺序死循环 | 已并入 §5.10 bootstrap 单闸门、§9.1 P1 交付与 A13 |
| c8-12 | §6.2 无 secrets 模块、加密无验收 | 已并入 §5.10.1 四后端矩阵、secrets 支撑模块、P1 三项密文验收 |
| c8-16 | 备份「排除凭证列」不可实现、单写者跨进程失效 | 已并入 §5.10：SQL dump 过滤 + restore、每进程单写者 + WAL/busy_timeout |
| l-11 | headless master.key 来源/端口分裂未定义 | 已并入 §5.9/§5.10.1：JS 与 Python 同公式、O_CREAT\|O_EXCL、scrypt 包裹 |
| c8-17 | §8.2 二十余条治理项无验收 ID | 已并入 §9.2.2：每条治理项挂 W-*，阶段表「治理项全通过」 |
| c8-18 | 阶段×交付物×验收不对齐；签名/updater/promote 无项 | 已并入 §9.1 矩阵 + §9.2 D-28…D-31/W-SPI-2 |
| c8-28 | 三套阶段编号 + 验收撞号 | 已并入 §9.1 P0–P7（含 P4.5）+ §9.2.4 撞号对照 + §6.4 映射 |
| l-08 | §1「三份」与 A4「四端」口径不一 | 已并入 §1/§6.1：加面板为四端、opencode 派生豁免 |
| c8-30 | 摘要/§2.7/附录 A 四遍重复、术语无定义、元宝前置 | 已并入 §0.1 术语表、§1 去行号、§7.8 保留但压缩；§2.7 与附录 A 保留单表（见附录 A） |
| c8-31 | 术语 6–8 条首现回指 | 已并入 §0.1（7 条） |
| c8-33 | §3.1 空话、§4「短期」、示例限额越界 | 已并入 §3.1/§4 可判定化、§5.7 限额 null 与 limit_source |
| c8-34 | §11.3 把已决项重新列为待决策 | 已并入 §11.3：只留 Q-1/Q-2/Q-4/D3，其余标已定 |
| c8-35 | 适配器路径省略前缀、5 处行号错位 | 已并入 §0.3 R-1/R-2/R-3 + 附录 A 行号修正（store 455-474、build-release:6、tray:86、providers.mjs:102-132） |
| l-01 | 附录 A #20 迁移循环与写入侧混一行 | 已并入附录 A（迁移 :126-131，写入 :455-474 分列） |
| l-02 | build-release:5 是 tags:，glob 在 :6 | 已并入 §2.6/附录 A |
| l-03 | tray 起点空行、autostart 起点空行 | 已并入 §6.2（tray :86-97、autostart :22-23） |
| l-04 | providers.mjs 单一 provider 合并在 :102-132 | 已并入 §2.5/§7.4 |
| c8-36 | 已实现写成未实现（recorded cred_slots、qwen delete、sidecar 两步、/internal 挂载、14 文件口径） | 已并入 §2.2/§2.5/§2.6/§2.7/§5.9/§8.1 |
| m-07 | 面板 script 数 3→2 内联+1 外链 | 已并入 §2.5 |
| m-08 | 「全仓检索无命中」措辞过宽（ugrep 包装） | 已并入 §2.2 |
| l-05 | §5.7 internal_map 术语与 v2 不一致 | 已并入 §5.7/§7.7 统一 `models[mid].internal.id` |
| l-06 | §8.4 缺「未知模型」限定语 | 已并入 §8.4 规则 1 |
| l-09 | §2.5 末句「不会 401」与先修项定性冲突 | 已并入 §2.5 回指 §5.9/P1 |
| c8-19 | macOS 每账号 profile 隔离不成立 | 已并入 §6.1/§6.2：单账号/整库隔离、profile 语义仅 Windows 进程级 |
| c8-20 | macOS 账号级出口无落地路径 | 已并入 §6.1.2：proxy_support、仅 system、egress=custom 报 unsupported |
| m-26 | TUN 按网卡名误判、osascript 通知静默丢弃 | 已并入 §6.1.4：默认路由 utun + 禁 is_private、通知 best-effort 顺序 |
| l-10 | best-effort 集中声明 | 已并入 §6.1.4 |
| c8-21 | Linux sidecar 用 tar 解 zip 当场失败 | 已并入 §6.3：zipTool（unzip/python zipfile）、ubuntu job 真跑 |
| c8-22 | macOS 包往 bundle 写数据、icns/签名缺失 | 已并入 §6.3.4：Application Support、BUNDLE、由内向外签名 + notary |
| l-07 | token/state/db 权限落点不全、Windows mode 空转 | 已并入 §5.10/§5.10.1：三处写路径权限 + Windows ACL |
| c8-23 | qwen relay 非 Windows 硬失败写成「待 spike」 | 已并入 §6.1/§8.2：relay_supported + 自动降级直连 + qwen 直连行 |
| c8-24 | 缺非 Windows 桌面 DoD、待 spike 无门 | 已并入 §6.1.3 D-1…D-9（D1 已定复活） |
| c8-25 | 桌面线停更、HANDOFF 拍板未声明 | 已并入 §0 决策 D1 + §2.1：用户要求复活，覆盖旧拍板 |
| c8-26 | 方案 C 就是官方 API，与需求冲突 | 已并入 §0 决策 D2 + §7.3/§9.2：剥离独立供应商、`blocked` 不转 C |
| c8-27 | onedir 与系统 Python 并存矛盾、Linux 后端二选一 | 已并入 §6.3：桌面 deb+系统 Python、sidecar 冻结、WebKitGTK 唯一 |
| c8-29 | 人日无合计、P3/P6 偏紧无分解 | 已并入 §9.1 工期合计 37–59 + 单人/双人 + P3/P6 分解 + T1–T5 |
| c8-32 | 元宝 150 行前置、阶段表埋 625 行、重复 | 已并入 §9.1 上移 + §7 压缩 + 附录 C 指针（见 §7.4 映射说明） |
| c8-10 | §1「先于收敛」与 P2/P3 排期互斥 | 已并入 §1 第 10 条 + §5.6/§9.1：xfail 隔离→阶段内修复 |
| c8-09 | state-only 撞 account_ready / check_all 选号门槛 | 已并入 §7.5：credential_mode、四处认领链路、6 处调用点 |
| c8-13 | BrowserSessionHost 无阶段归属、P5 硬门无落点 | 已并入 §5.1.2 契约 + §9.1 新增 P4.5 + spike harness |
| c8-14 | 元宝 Phase 0 无步骤、A14 全假 relay | 已并入 §7.8：R1–R4 + P0-1…P0-6 + 判死顺序 + A14 三态 |
| m-23 | R2 注入时机、四路线、UI 驱动 | 已并入 §7.8：document-start A/B/C、六类传输探测、R4 UI 驱动 |
| m-16 | 单活跃槽/租约/硬绑定/409 语义 | 已并入 §7.9：I1/I2/I3、ChatSlot、try_lease/release、conv_bindings、索引 schema 2 |
| m-24 | 登录 profile 锁冲突门只对 qwen 生效 | 已并入 §7.5：platform_caps、profile_lock.py、relay_control.stop_relay 统一签名 |
| m-25 | 中继 /health fail-open 泄露 account_id/url | 已并入 §7.12/§7.13：全端点 401、字段白名单、qwen 3 键 |
| m-14 | 资产三套命名、无签名、exe 硬编码、缓存键 | 已并入 §6.3/§10.3：两族命名、manifest+Ed25519、三层验签、缓存键 version+sha12 |
| m-17 | qwen3.8-max 质量降级与 fallbacks 语义缺失 | 已并入 §5.7 规则 7–9 + §8.5 全节 + A4 行级修订 |

### 12.2 被推翻项 R-1…R-6（v1.1 不照着改）

| # | 原指控 | 复核结论 | 本版处理 |
|---|---|---|---|
| R-1 | §5.7 规则 5 会让所有内置模型 400 | 不成立（规则在「未知模型」下，`resolve_model` 对 known 直接返回） | 仅做术语统一 + §8.4 补「未知模型」限定语；**未**把「无映射原样透传」写成现状 |
| R-2 | `login()` 放进主服务进程与 pywebview 主线程不兼容 | 不成立（`--login` 是独立子进程） | SPI 的 `login` 明确为「启动登录子进程并返回会话句柄」，补 `LoginResult` 类型（§5.8） |
| R-3 | cookie 是否落库 | 评审 5「cookie 不落库」不成立（`login_webview.py:592` 写入） | §7.6 基线改「cookie 落库 + access token 回写」后重写元宝策略 |
| R-4 | 元宝协议字段写成已知 | 窄成立、整体不成立（字段标【待验证】，均为固定 commit 快照） | 固定 model/模型名单改占位 `yb-<to_verify>`，P5-a 后才写正式 catalog（§7.7） |
| R-5 | §5.4「P4 落地即破 golden」 | 收窄成立（排期在 P3；去重则字节不变） | 按 H-01 改法：双协议拆分 + A9/A10/A20 逐条处置（§5.4） |
| R-6 | 设计无 bootstrap / 迁移前备份概念 | 收窄成立（§5.10 已给修法，缺的是模块与验收落阶段） | 按 H-05 补 bootstrap 与三项密文验收（§5.10/§9.1） |

---

## 13. 本次工作声明

**本文件只做设计。未改动任何代码，未执行安装、构建、测试或服务启动，未发起任何上游请求。** 本轮实际执行的是只读命令：`cp`、`ls`、`wc -l`、`grep`、`sed`。因此：

- 所有「现状行为」结论来自源码阅读，属于静态证据；运行态（中间件、端口、WebView2、sidecar spawn、真实上游）未验证。
- 外部链接来自勘察轮抓取；用户协议条款正文本轮未取得。
- 工程量为人日估算，不是实测。
- 文中 `【待验证】` 项在进入实现前必须补齐证据，不能当作已确认。

---

## 附录 A：本轮复核断言索引

**已并入 §2.7。** 断言编号 `E-01`…`E-39`、复核方式、结果与证据锚点统一维护在 §2.7 的单张表内；本附录不再保留第二份表，避免同一断言两处漂移。维护规则：新增断言只在 §2.7 表尾追加 `E-xx`，编号不复用、不重排；断言被推翻时保留原行并改结果，不删行。

## 附录 B：外部来源

- 元宝网页入口：https://yuanbao.tencent.com/
- 腾讯客服元宝介绍：https://kf.qq.com/faq/240426FbeY7n240426neUbYj.html
- 腾讯云元宝搜索 API（WSA SearchPro）：https://cloud.tencent.com/document/api/1806/121811
- 混元 TokenHub OpenAI 兼容接口：https://cloud.tencent.com/document/product/1729/111007
- 元宝用户服务协议：https://rule.tencent.com/rule/202403110001 （SPA，条款正文待复核）
- 元宝隐私政策：https://privacy.qq.com/document/preview/eb9be56572ab4886b6ca124e72abf413
- 第三方元宝网页实现（仅供待验证线索）：https://raw.githubusercontent.com/diegosouzapw/OmniRoute/826a66f2878ac0b275365bbc0423107300334a46/open-sse/executors/yuanbao-web.ts
- 第三方元宝免费 API 线索：https://github.com/chenwr727/yuanbao-free-api
- 第三方元宝 chat2api 线索：https://github.com/juzeon/yuanbao-chat2api
