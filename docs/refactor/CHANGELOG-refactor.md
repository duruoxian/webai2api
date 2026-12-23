# webai2api 重构实施变更日志

> 记录每次会话对 `refactor/trim-redundant-defenses` 的代码/脚本改动、执行过的命令与结果、
> 阶段验收结论。只记事实：失败的步骤如实写，不隐瞒红灯。
> 设计基线：`docs/refactor/webai2api-refactor-design-v1.1.md`（v1.1，59/59 核销）。

## 2026-12-20 夜间实施（P0 起）

### 基线（改代码前）

| 项 | 命令 | 结果 |
|---|---|---|
| 全量 pytest | `.venv-p0/Scripts/python.exe -m pytest -q` | **1008 passed**，1 warning，95.53s，exit 0 |
| golden OpenAI | `.venv-p0/Scripts/python.exe tools/golden_openai/replay.py` | **13/13 通过**，exit 0 |
| golden Anthropic | `.venv-p0/Scripts/python.exe tools/golden_anthropic/replay_golden.py` | **12/12 通过，157 项断言**；整链路重录 12 case / 27740 字节逐字节一致，exit 0 |

基线全绿，允许进入 P0 改动。

### P0 交付

| 交付物 | 路径 | 说明 |
|---|---|---|
| 快照层清单 | `tests/snapshot/XFAIL.md` | 5 条已知缺陷，各标目标阶段与升级条件 |
| 快照用例 | `tests/snapshot/test_known_defects.py` | 5 条 `xfail(strict=True)` + 1 条清单一致性守卫；实测 `1 passed, 5 xfailed` |
| 迁移前备份 | `scripts/prebackup.py` | 调 `Store.backup_to()` 在线备份；`--dest/--keep`；只清理自己产出的 `pre-upgrade-*.db` |
| 备份演练 | 临时 `WAPI_DATA_DIR`：建库→加 Key/账号→跑脚本→打开备份 | exit 0；`PRAGMA integrity_check=ok`；keys=1/accounts=1（还原可用） |
| 文档引用校验器 | `scripts/check_doc_refs.py` | R-1/R-2/R-3/R-4；输出 `checked=454 violations=0` |
| 入库前置 B1 | `.gitignore` | 删除 `/tools/`，改 `/tools/shots/`、`/tools/public_key.txt`、`/tools/*.log` |
| 入库前置 B2/B3 | `git add` | `tools/golden_*`、`fixtures/golden`、`docs/refactor`（含设计书 v1.1 与审计签核副本）、`scripts/`、`tests/snapshot` |
| 自检 | `git ls-files tools/golden_openai tools/golden_anthropic fixtures/golden docs/refactor \| wc -l` | **64**（≥20）；`git check-ignore -v tools/golden_openai/replay.py` 无输出 |

### 设计书证据引用修正（随 P0 校验器落地）

`check_doc_refs.py` 首跑 `violations=151`，其中大部分是「未来新建文件/字段列表/命令」误报；
收紧为「只校验带行号的证据型引用」后剩 14 条真实缺陷，逐条修正（`docs/refactor` 副本与
`<design-output>` 原件同步）：

| 原引用 | 修正为 | 原因 |
|---|---|---|
| `login_webview.py:703-726`（§0.3、§7.5） | `:703-720` | 文件 720 行，结束行越界（设计书自己登记的遗留） |
| `app.py:167-197` | `:168-197` | 167 是空行，中间件从 168 起 |
| `plugin/src/sidecar.mjs:84-103` | `:85-103` | 84 是空行，URL 硬编码从 85 起 |
| `webai2api/adapters/openai_compat/client.py:70-82` | `:66-82` | 70 是空行，`_open` 从 66 起 |
| `tray.py:85-95`、`autostart.py:21-23`（§0.3 正文引用） | `tray.py:86-97`、`autostart.py:22-23` | 旧缺陷引用改为已修正区间，避免校验器与正文自相矛盾 |
| `client.py:1051-1054`/`:602-613`/`:273-331`/`:1017` | `adapters/qwen/client.py:…` | R-2 禁止裸写 client.py |
| `client.py:67-82` | `adapters/openai_compat/client.py:67-82` | 同上 |
| `config.py:17-18` | `adapters/openai_compat/config.py:17-18` | R-2 禁止裸写 config.py |

最终 `checked=454 violations=0`（设计书 §0.3 要求的 P0 门禁达成）。
校验器对第三方库路径（`pystray/`、`webview/`、`pywebview/`、`gi/`）与无行号的未来文件
不做 R-1 判定——这是实现口径，已写在脚本 docstring。

### P0 阶段结论

- 契约/快照层：✅ 5 条 xfail（strict）落盘，全量 pytest 将其计入 xfailed、不掩盖红灯。
- golden 接线：✅ 两套回放基线全绿；入库后 CI 可直接引用。
- 备份演练：✅ 在线备份快照可还原。
- 文档入库：✅ 自检 64 个文件；`/tools/` 忽略规则已解除。
- 未完成/留待：`contract-golden.yml` CI workflow 未建（P4 任务，见 §5.4.7）；`prebackup.py`
  尚未接入 bootstrap（P1 交付后由 `ensure_ready()` 调用）。

**P0 退出判定：本文 P-01 的 P0 项全部达成，进入 P1。**

---

## P1 安全地基（2026-12-20 夜）

### 交付

| 交付物 | 路径 | 结果 |
|---|---|---|
| 启动单闸门 | `webai2api/bootstrap.py` | 顺序：目录 0700 → 单实例锁（进程内幂等）→ 停遗留中继 → 迁移前快照 → Store 迁移 → 密钥探针 → 存量明文凭据加密 → checkpoint + 每日备份；`run.py` / `python -m webai2api` / `create_default_app` 共用，进程内单例 Store，删掉 run.py 的第二个 Store 连接 |
| 凭据加密 | `webai2api/platform/secrets.py` | 线格式 `enc:v1:<wire>:<b64url>`；wire=dpapi（Windows，optional entropy=列名）/aesgcm（AAD=列名）；后端顺序 WAPI_SECRET_BACKEND → dpapi → WAPI_MASTER_KEY → keyring → file → exit 77；master.key 0600 + ACL；`WAPI_MASTER_PASSPHRASE` scrypt(n=2^15,r=8,p=1) 包裹；`enc:v0` 明文读受开关控制 |
| Store 读写路径 | `webai2api/store.py` | `add/update/set_account_health/encrypt_credentials` 写入即加密四列；`get_account` 失败抛 `SecretsDecryptError`；`list_accounts` 逐行失败 → 四列空 + `health=keys_lost`；新增 `merge_account_profile`（事务内读-改-写） |
| 权限 | `webai2api/platform/paths.py`、`paths.py` | 数据目录 0700、DB/令牌/状态文件 0600；Windows icacls 去继承只授当前用户；`internal_token_path()` 单一公式 |
| token 单一 canon | `webai2api/internal_token.py`、`plugin/src/sidecar.mjs` | Python 与插件同写 `<WAPI_DATA_DIR>/internal-token`；插件首次启动迁移旧的 `<dataDir>/internal-token` 后删旧文件；目录 0700 / 文件 0600 |
| /state 掩码 + reveal | `webai2api/admin_api.py`、`web/index.html` | `/state.keys[].key` 恒掩码并带 `key_masked:true`；`POST /admin/api/keys/{id}/reveal` 仅回环 + `Cache-Control: no-store` + `key_reveal` 审计日志；面板片段/连通性测试改走 reveal（`revealKeyById`） |
| 管理面 Origin | `webai2api/app.py` | `/admin*` 保留回环 + Host 白名单，新增 Origin/Referer 本机校验（存在且非本机 → 403）；`/internal*` 仅回环 |
| PII 最小化 | `webai2api/health.py`、`admin_api.py` | profile 只写 `has_email/has_phone/has_nickname/has_avatar` 布尔与 uid；`_safe_account` 剥离 email/phone/nickname/avatar/identity_raw 与 `identity.digest`，只回 `identity_bound/identity_src`；面板不再渲染 `pr.email||pr.phone` |
| 协议协商 | `webai2api/internal_api.py` | 新增 `GET /internal/meta`（Bearer required）：`protocol_version=1`、`core_version`、`build_id`、`platform`、`capabilities{qwen_relay,qwen_direct,yuanbao_relay,adapter_kinds,model_fallback:"plugin"}`；`/internal/*` 仅回环 |

### 兼容与回滚

- 存量明文账号由 `bootstrap.encrypt_credentials()` 一次性迁移；已损坏的 `enc:` 值跳过，读取路径置 `keys_lost` 不阻断启动。
- DPAPI 换机/换用户不可解（预期）；file/env 后端可随 `master.key`/`WAPI_MASTER_KEY` 搬迁。
- token 旧路径由插件一次性迁移；Python 侧路径未变（`<data>/internal-token`），无破坏。
- `/state` 形状保留全部字段，`key` 值改为掩码；面板已改走 reveal，旧面板读到掩码只会显示掩码，不会拿到明文。

### 执行记录

| 命令 | 结果 |
|---|---|
| `pytest -q`（P1 实现后） | 1008 passed / 1 failed（`test_panels_have_anthropic_snippet_section` 断言旧片段文本）；已按新契约更新该断言，目标测试 9 passed |
| `pytest tests/test_p1_security.py tests/test_anthropic_api.py::test_panels_have_anthropic_snippet_section -q` | **9 passed** |
| `node --test`（插件全量） | **65 passed / 0 failed**（token 路径断言同步更新） |
| 密钥后端烟测（file） | encrypt→decrypt 成功；换列名解密 InvalidTag → 包装为 `SecretsDecryptError` |
| `scripts/prebackup.py` 演练 | 已在前节 |

### 已知未完成 / 留给后续阶段

- P1 全量 pytest 最终确认由夜间工作流首道门禁执行（本轮主会话最后一次全量跑在更新面板断言之前）。
- `egress_tun_detect` 设置白名单与 `_network_status(store)` 带参属 §6.1.4，P6 处理。
- `qwen_relay`/浏览器 profile 目录权限在 P4.5 的宿主里统一接管。
- 未提交 git（遵守会话纪律）；新增/修改文件均在 `git status` 未提交区。

---

## P2–P7 实施（2026-12-20 夜间工作流 + 审计修复）

### P2 单源模型目录

- `webai2api/models_config.py`：v2 注册表（`schema_version: 2`、`platforms`/`models` 对象化、
  `quality`/`fallback_chains`/`fallback_policy`）；保真序列化保留未知键；`validate_registry`
  六类规则码；`default_model()` 跳过 degraded；只读拒绝降级写；`migrate_v1_to_v2()` 幂等；
  `internal_spec()`/`internal_id()`；显式空目录/空前缀语义；`default_catalog()` 供静态端对齐。
- `webai2api/providers.py`：能力/限额从注册表读取；`model_catalog()` 以 canonical 目录为准；
  qwen 默认模型从注册表解析（保留用户既有覆盖不静默改写）。
- 面板 `webai2api/web/index.html` 消费 `/state.model_records` 与 `model_defaults`（v2 模型编辑），
  插件 `plugin/src/providers.mjs` 静态兜底表与 Python 代码默认目录对齐（DeepSeek 单模型
  `deepseek-v4.1-flash`）；`scripts/check_catalog_consistency.py` 校验 plugin/前缀/fallback/
  quality/opencode（`--source default` 默认对照代码默认目录，`--source runtime` 查看当前用户目录）。
- `admin_api.py` `/models/config` 校验失败返回 `{ok:false, errors:[...]}`；契约 D17 补
  `quality`/`fallback` 字段。

### P3 适配层治理

- `adapters/wire.py` + `transport.py`：`PSEUDO_PROFILE.emit_done` 接进 `GenericPseudoClient`
  两条终止分支（tool_calls/文本），默认 `False` 由网关 A10-prime 补恰好一次 `[DONE]`。
- 四家适配器：Kimi/Qwen `allow_promote=not tools` 统一；Kimi/Qwen token 刷新落库；DeepSeek
  池按 `updated_at`/health/auth_token 三元变化重建并 dispose 旧客户端（保留封禁/限流冷却）；
  `tests/snapshot` 5 条 strict xfail 中归属 P3 项已修复并升级为契约断言（保留清单守卫）。

### P4 网关终止/错误矩阵与可观测

- `gateway.py` / `stream_terminal.py` / `errors.py` / `anthropic_adapter.py`：
  `OpenAITerminalGuard`、`AnthropicStreamTranslator`、跨 chunk `_SSEEventBuffer`（增量 UTF-8
  解码，拆开的多字节字符不产生 U+FFFD）；`AttemptBudget` 跨内部重试共享（总上游尝试 ≤5）；
  DeepSeek 内部重试 reason 传真实原因；取消三段可追溯日志；`AbortResult`/abort daemon 2s；
  请求 `request_id` 贯通与 `usage_log` 增列（`attempts`/`retry_reasons`/`model_effective`/
  `fallback_hops`）；单活跃会话租约冲突 409 `session_busy`。

### P4.5 浏览器会话宿主与 state-only 登录

- 新增 `webai2api/browser_session/`（`runtime.py`/`state.py`/`server.py`/`manager.py`/`drivers/`/
  `spike.py`）：进程状态机、状态文件 0600、五类事件、req_id 60s 幂等、所有端点 fail-closed
  401、`/health` 三键白名单；state-only 登录与 profile 互斥锁；qwen 暂时保留 legacy 薄壳
  （`WAPI_BROWSER_HOST=v2`/Y-07 未迁移，留待后续）。
- spike harness 六步（`--execute` 只连本机假中继）；脱敏按位置规则：头白名单、Cookie 计数、
  URL query/fragment 抹值、敏感键按驼峰/分隔符词元判断（`provider` 等正常键不被裸 `id`
  子串误删）、token/Bearer 字面值抹除。
- `qwen_relay.py` / `browser_session/server.py`：响应固定 `Server: wapi-relay`、`Cache-Control:
  no-store`、`X-Content-Type-Options: nosniff`；`send_error` 也覆盖解析/未实现方法错误。

### P5 元宝渠道（起始脚手架；真实 R1–R4 证据仍未完成）

- P5 初始阶段新增 `yuanbao_relay.py`/`browser_session/drivers/yuanbao.py`/`adapters/yuanbao/`
  的 `yb-*` 占位与 fail-closed 骨架；`--single-active`、`conv_bindings` 索引 schema；spike harness 支持
  计划与本地中继执行。后续代码已继续接入 Web 客户端、插件 provider/model 和登录入口，见本文件
  2026-12-22 审查记录及 `plugin/src/providers.mjs:79-96,124`。**完整真实 Phase 0（R1–R4 / P0-1…P0-6、
  真机登录→对话→追问→删除）证据仍未完成，渠道真实路线结论保持 blocked/未判定。**

### P6 跨平台

- 新增 `webai2api/platform/`（`paths`/`procs`/`secrets`/`logging`/`proxy`/`browser`/`notify`/
  `tray`/`autostart`/`capabilities`/`single_instance`）与非 Windows 路径/后端降级；
  `packaging/{win,macos,linux}.spec`；`scripts/export_platform_capabilities.py`、
  `scripts/check_versions.py`、`scripts/gen_bundle.py`（类型位白名单拒绝链接/FIFO/socket）、
  `scripts/stage_release.py`（落盘前 verify zip bundle）；CI matrix 与 glob 形式 JS 测试；
  `docs/refactor/06-platform-notes.md`、`09-errata.md`。本机仅验证 Windows/离线逻辑，
  三平台 runner、真实打包与 POSIX 权限未实跑。

### P7 发布与升级（部分，受凭据/版本决策阻塞）

- `stage_release.py` 产出版本化 manifest（`archive_name`/`archive_root`/`exec_relpath`/
  `bin_name`）+ sha256 + `bundle_verified`；签名缺省登记 `unsigned`；`check_versions.py` 四域
  报告模式 + tag 门（`Q-2` 版本单一源未拍板，`--strict` 仍报差异）；updater/Ed25519 验签/
  三平台签名与公证未实现（无凭据、无版本决策）。根 `package.json` 的 `npm test` 改为
  `node --test "plugin/test/*.test.mjs"` glob 形式。

### 2026-12-21 自做收尾（不依赖用户授权项）

| 项 | 改动 | 验证 |
|---|---|---|
| 根 npm test | `package.json` scripts.test 改 glob 形式 | `npm test` → 66 pass / 0 fail |
| DeepSeek 静态目录对齐 | plugin `PLATFORMS.deepseek` 回到 `deepseek-v4.1-flash`；`models_config.default_catalog()`；一致性脚本默认对照代码默认 | `check_catalog_consistency.py` 默认/空 `WAPI_DATA_DIR` → `checked=61` exit 0；`--source runtime` 如实显示本机旧用户目录仍有 `deepseek-chat/reasoner`（不擅改用户数据） |
| spike 脱敏 low | `_redact` 键名驼峰/分隔符词元化（不再误删 `provider`）；`requestHeaders`/`requestUrl` 等驼峰容器；单 fragment/相对 URL；安全头 token 传播 | 新增回归断言，`test_p4_5_audit_fixes.py` 通过 |
| 中继 send_error | qwen_relay 与 browser_session server 覆盖 `send_error`，错误响应同样 JSON + 固定三头 | 501 `PUT /health` 回归通过 |
| store 时钟粒度 | `_now()` 同进程严格递增（+1µs）避免 Windows 时钟 tick 相同导致 `updated_at` 比较漏检 | `test_p3_governance.py` 新增回归 |
| 启动测试竞态 | `test_unimplemented_driver_host_status_is_not_ready` 轮询终态；a16 先等 `/health` 可用 | 目标测试通过 |
| 注释校准 | `transport.py`「三分支」改为实际两条终止分支（tool_calls/文本） | 文档/注释一致 |

仍留待（不能由我单方面完成）：Q-2 版本单一源决策与 `--strict` 发版门、`WAPI_BROWSER_HOST=v2`/
Y-07 qwen 宿主迁移、元宝完整 R1–R4 Phase 0 证据（最小真实请求记录不等于路线取证）、
三平台 runner/真实打包/签名凭据、真实上游/真实 WebView2/真实插件宿主端到端验证。

本轮收尾最终门禁（2026-12-21）：`pytest -q` **1612 passed / 1 warning**（149.39s）；
OpenAI golden **13/13** exit 0；Anthropic golden **12/12（157 断言）+ 整链路重录逐字节一致**
exit 0；`check_doc_refs.py` `checked=454 violations=0`；`check_catalog_consistency.py
--check=quality,fallback` `checked=61` exit 0；`node --test "plugin/test/*.test.mjs"` 66 pass/0 fail；
`node plugin/scripts/check-plugin.mjs` 全通过；`scripts/smoke_check.py` **SMOKE PASS 6/6** exit 0。
两份 workflow 已补 `check_catalog_consistency.py --check=quality,fallback` 步骤并加文档断言。
工作树 169 路径未提交（遵守不主动 commit/push 纪律，HEAD 仍 `9251ec2`）。

---

## 2026-12-22 后续实现、独立评审与回归门状态

本节补充后续工作树状态，不覆盖上文历史 gate，也不代表本次文档任务改了代码。Yuanbao 插件/model 已注册：`plugin/src/providers.mjs:79-96,124`；`plugin/index.mjs:451-455` 按 `PLATFORM_ORDER` 生成登录入口。另有 `plugin/index.mjs:116-160` 的可重试响应 `/internal/meta` 能力协商及静态降级分支，属于实际改动范围，不能只概括成 Yuanbao 客户端/离线测试。模型登记不证明上游可用；`yb-deepseek-v3` 未验证，GitHub release/build8 clean-install 未验证。

### 评审发现（未在本次文档任务修代码）

- **账号 reconcile 仍有高风险缺口**：旧 provider key 通过 `PLATFORMS` ID 识别并兼容 `#suffix`，从 `metadata.account` 或 `access` 取 ID；已识别旧记录解析不安全会返回不可用结果，`plugin/index.mjs:186-208,220-222`。但合并 key `webai2api` 仍只读 `metadata.account`，entry 非对象会跳过而非 fail closed，见 `:191-199`；`ensureAccount` 又接受 `access` fallback，见 `:441-449`。独立评审用临时 auth fixture + mock fetch 重现过合并 key access-only 账号遭 DELETE；这不是对真实账号的操作。未知 provider key 在 `:187-190` 被忽略，当前 provider 集合是否覆盖所有历史 key 未证实。
- **Yuanbao SSE 终止缺口**：`webai2api/adapters/yuanbao/web_client.py:352-393` 按 `readline()` 的 `data:` 行解析，不要求 SSE 空行事件分隔或确认末行完整；未终止的 `done` 行可能设置 `done_seen`，随后按成功结束。评审使用本地 fake relay 复现了非流式成功返回；未观察真实上游产生该 EOF 形状。测试只覆盖空 EOF / delta 后 EOF，没有未终止 done fixture（`tests/test_yuanbao_web.py:244-273`）。另 `HTTPError.read()` 失败后被吞掉且没有关闭 `exc`，见 `web_client.py:311-337`；评审用 fake HTTPError 复现 `close_called=False`，真实上游/真实 HTTPError 资源泄漏未观察。2xx response 则在 `:394-398` finally 关闭。
- **测试与源码基线限制**：独立评审指出 `webai2api/adapters/yuanbao/web_client.py`、`tests/test_yuanbao_web.py` 为未跟踪文件，无法从 Git diff 核验其基线/新增范围；只按当前内容审阅。旧 provider 测试覆盖 `metadata.account`、旧 key `access` 和 opaque access，不覆盖合并 access-only、非对象 entry、非法 metadata、`#suffix` 或未知历史 key（`plugin/test/plugin.test.mjs:371-399`）。

### 回归结果（保留红灯及来源差异）

- 本任务提供的最新 deterministic regression exit codes：`plugin tests=1`（失败；没有提供失败用例、完整输出或精确 gate 命令），`check-plugin=0`，`catalog=0`，`full pytest=0`。不得把 plugin gate 记成通过，也不得据 exit code 补写未提供的测试数量。
- 另有独立评审报告的具体命令结果：`cd /d/study/项目/webai2api/plugin && npm test` → `ℹ tests 69`、`ℹ pass 69`、`ℹ fail 0`；`cd /d/study/项目/webai2api/plugin && npm run check` → `all checks passed`；`cd /d/study/项目/webai2api && ./.venv-p0/Scripts/python.exe scripts/check_catalog_consistency.py` → `checked=72`；`cd /d/study/项目/webai2api && ./.venv-p0/Scripts/python.exe -m pytest tests/test_yuanbao_web.py -q` → `16 passed`。这些报告与 gate 的 `plugin tests=1` 有冲突，来源/时间差异未解释；不能用它们掩盖失败退出码。差异门未在本次文档任务中重跑。
- 同一评审报告的 `git -C /d/study/项目/webai2api diff --check -- plugin/index.mjs plugin/test/plugin.test.mjs` 未报告 whitespace error，仅有 test 文件 CRLF/LF 转换提醒。它不是本次文档 diff 检查结果。
- 没有在本次文档任务中访问真实 sidecar/账号或真实 Yuanbao 上游；未验证 GitHub release 或 build8 clean-install。
