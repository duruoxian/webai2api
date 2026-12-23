# 05 · OpenAPI 契约导出（机器可读）

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

- 生成命令：`.venv-p0/Scripts/python.exe tools/export_openapi.py --json docs/refactor/openapi.json --md docs/refactor/05-openapi.md`
- 契约文件：`./docs/refactor/openapi.json`（OpenAPI 3.1.0，title=`webai2api`，version=`0.1.53`）
- 应用构造：`build_app(store, registry, logger, headless=False, internal_token=...)`，四个 router 全挂（`webai2api/app.py:199-203` gateway/admin/system，`webai2api/app.py:111-114` internal）。`tests/conftest.py:9-16` 只负责 sys.path 与 `WEBAI2API_EDITION=pro`，测试各自 `build_app`（`tests/test_admin_opencode_api.py:66`、`tests/test_internal_api.py:34`）；本脚本取两者并集，故 headless=False + internal_token 同时给。
- 注意：仓库 `.gitignore:15` 忽略了 `/tools/`，本脚本在该路径下不会自动进版本库；要随 PR 提交需 `git add -f tools/export_openapi.py`，或把脚本副本放到 `docs/refactor/tools/`。
- 隔离措施：临时 SQLite 库（`tempfile.mkdtemp`），未启动常驻服务、未访问网络；构建前把 `qwen_relay.start_memory_guard` 替换为 no-op（运行时替换，不改源码），避免留下扫 relay_state 的守护线程——它不影响路由表。

## 1. 概览

| 指标 | 数值 |
| --- | --- |
| paths 数 | **54** |
| operations 数（含 method 展开） | 59 |
| 不进 schema 的框架路由（app 上可访问，4 条路径 / 8 个 operation） | `/docs`, `/docs/oauth2-redirect`, `/openapi.json`, `/redoc` |
| components.schemas 数 | **2**（`HTTPValidationError`, `ValidationError`） |
| 缺 response_model 的 operations | 59 |
| 请求体裸 dict（无 pydantic）的 operations | 22 |
| 规范中声明了 JSON requestBody 的 operations | 0 |
| path+method 完全重复 | 0 |
| operationId 冲突 | 0 |

按一级前缀分布（业务路由）：`/admin` = 43，`/health` = 1，`/internal` = 12，`/v1` = 3

**结论：业务实体的 schema 数为 0。** `components.schemas` 里只有 FastAPI 自动生成的 `HTTPValidationError` / `ValidationError` 两个校验错误壳，规范里 **0 个 requestBody**。该契约只描述了路径、方法、查询参数与 200 状态的响应类型（业务端点的 `application/json` 的 schema 是空对象 `{}`）。对前端类型生成而言，它只能产出 paths 的 URL/方法表，产不出任何实体类型——这是本次导出最重要的发现。

## 2. paths 全量清单

| # | 方法 | 路径 | 源文件:行 | response_model | 响应类型 | 请求体解析 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | GET | `/admin` | `webai2api/app.py:224` | **缺** | 文件、JSONResponse | `—` |
| 2 | POST | `/admin/api/accounts` | `webai2api/admin_api.py:274` | **缺** | JSON 隐式 | `_json(request)` |
| 3 | POST | `/admin/api/accounts/check-all` | `webai2api/admin_api.py:673` | **缺** | JSON 隐式 | `—` |
| 4 | DELETE | `/admin/api/accounts/{account_id}` | `webai2api/admin_api.py:684` | **缺** | JSON 隐式 | `—` |
| 5 | PUT | `/admin/api/accounts/{account_id}` | `webai2api/admin_api.py:597` | **缺** | JSON 隐式 | `_json(request)` |
| 6 | POST | `/admin/api/accounts/{account_id}/check` | `webai2api/admin_api.py:639` | **缺** | JSON 隐式 | `—` |
| 7 | GET | `/admin/api/accounts/{account_id}/login` | `webai2api/admin_api.py:773` | **缺** | JSON 隐式 | `—` |
| 8 | POST | `/admin/api/accounts/{account_id}/login` | `webai2api/admin_api.py:766` | **缺** | JSON 隐式 | `—` |
| 9 | POST | `/admin/api/browser/cleanup` | `webai2api/admin_api.py:780` | **缺** | JSON 隐式 | `—` |
| 10 | POST | `/admin/api/keys` | `webai2api/admin_api.py:894` | **缺** | JSON 隐式 | `_json(request)` |
| 11 | DELETE | `/admin/api/keys/{key_id}` | `webai2api/admin_api.py:1073` | **缺** | JSON 隐式 | `—` |
| 12 | PUT | `/admin/api/keys/{key_id}` | `webai2api/admin_api.py:918` | **缺** | JSON 隐式 | `_json(request)` |
| 13 | GET | `/admin/api/keys/{key_id}/accounts-today` | `webai2api/admin_api.py:991` | **缺** | JSON 隐式 | `—` |
| 14 | GET | `/admin/api/keys/{key_id}/detail` | `webai2api/admin_api.py:979` | **缺** | JSON 隐式 | `—` |
| 15 | POST | `/admin/api/keys/{key_id}/opencode/connect` | `webai2api/admin_api.py:1182` | **缺** | JSON 隐式 | `_json(request)` |
| 16 | POST | `/admin/api/keys/{key_id}/opencode/disconnect` | `webai2api/admin_api.py:1216` | **缺** | JSON 隐式 | `—` |
| 17 | POST | `/admin/api/login` | `webai2api/admin_api.py:182` | **缺** | JSON 隐式 | `_json(request)` |
| 18 | GET | `/admin/api/login/mode` | `webai2api/admin_api.py:174` | **缺** | JSON 隐式 | `—` |
| 19 | POST | `/admin/api/logout` | `webai2api/admin_api.py:215` | **缺** | JSON 隐式 | `—` |
| 20 | GET | `/admin/api/models/config` | `webai2api/admin_api.py:1248` | **缺** | JSON 隐式 | `—` |
| 21 | POST | `/admin/api/models/config` | `webai2api/admin_api.py:1263` | **缺** | JSON 隐式 | `_json(request)` |
| 22 | POST | `/admin/api/models/discover` | `webai2api/admin_api.py:1288` | **缺** | JSON 隐式 | `—` |
| 23 | GET | `/admin/api/opencode/status` | `webai2api/admin_api.py:1234` | **缺** | JSON 隐式 | `—` |
| 24 | GET | `/admin/api/providers` | `webai2api/admin_api.py:397` | **缺** | JSON 隐式 | `—` |
| 25 | POST | `/admin/api/providers/custom` | `webai2api/admin_api.py:304` | **缺** | JSON 隐式 | `_json(request)` |
| 26 | POST | `/admin/api/providers/toggle` | `webai2api/admin_api.py:412` | **缺** | JSON 隐式 | `_json(request)` |
| 27 | POST | `/admin/api/providers/toolproto` | `webai2api/admin_api.py:431` | **缺** | JSON 隐式 | `_json(request)` |
| 28 | POST | `/admin/api/proxy/test` | `webai2api/admin_api.py:706` | **缺** | JSON 隐式 | `_json(request)` |
| 29 | POST | `/admin/api/recorded/create` | `webai2api/admin_api.py:520` | **缺** | JSON 隐式 | `_json(request)` |
| 30 | POST | `/admin/api/recorded/inspect` | `webai2api/admin_api.py:468` | **缺** | JSON 隐式 | `_json(request)` |
| 31 | GET | `/admin/api/risk` | `webai2api/admin_api.py:720` | **缺** | JSON 隐式 | `—` |
| 32 | GET | `/admin/api/sessions` | `webai2api/admin_api.py:799` | **缺** | JSON 隐式 | `—` |
| 33 | POST | `/admin/api/sessions/purge` | `webai2api/admin_api.py:840` | **缺** | JSON 隐式 | `_json(request)` |
| 34 | POST | `/admin/api/settings` | `webai2api/admin_api.py:1082` | **缺** | JSON 隐式 | `_json(request)` |
| 35 | GET | `/admin/api/state` | `webai2api/admin_api.py:220` | **缺** | JSON 隐式 | `—` |
| 36 | GET | `/admin/api/system` | `webai2api/system_api.py:70` | **缺** | JSON 隐式 | `—` |
| 37 | POST | `/admin/api/system/autostart` | `webai2api/system_api.py:88` | **缺** | JSON 隐式 | `await request.json()` |
| 38 | POST | `/admin/api/system/backup` | `webai2api/system_api.py:98` | **缺** | JSON 隐式 | `—` |
| 39 | GET | `/admin/api/system/errors` | `webai2api/system_api.py:140` | **缺** | JSON 隐式 | `—` |
| 40 | GET | `/admin/api/system/logs` | `webai2api/system_api.py:125` | **缺** | JSON 隐式 | `—` |
| 41 | POST | `/admin/api/system/shutdown` | `webai2api/system_api.py:148` | **缺** | JSON 隐式 | `—` |
| 42 | POST | `/admin/api/system/usage/clean` | `webai2api/system_api.py:106` | **缺** | JSON 隐式 | `await request.json()` |
| 43 | GET | `/admin/api/usage/export` | `webai2api/admin_api.py:1003` | **缺** | JSON 隐式 | `—` |
| 44 | GET | `/health` | `webai2api/app.py:205` | **缺** | JSON 隐式 | `—` |
| 45 | GET | `/internal/accounts` | `webai2api/internal_api.py:52` | **缺** | JSON 隐式 | `—` |
| 46 | POST | `/internal/accounts` | `webai2api/internal_api.py:80` | **缺** | JSON 隐式、JSONResponse | `_body(request)` |
| 47 | DELETE | `/internal/accounts/{account_id}` | `webai2api/internal_api.py:128` | **缺** | JSON 隐式 | `—` |
| 48 | POST | `/internal/checkin` | `webai2api/internal_api.py:268` | **缺** | JSON 隐式 | `—` |
| 49 | POST | `/internal/login/cancel/{session}` | `webai2api/internal_api.py:243` | **缺** | JSONResponse | `—` |
| 50 | POST | `/internal/login/claim/{session}` | `webai2api/internal_api.py:211` | **缺** | JSON 隐式、JSONResponse | `—` |
| 51 | GET | `/internal/login/pending/{platform}` | `webai2api/internal_api.py:225` | **缺** | JSON 隐式、JSONResponse | `—` |
| 52 | POST | `/internal/login/start` | `webai2api/internal_api.py:168` | **缺** | JSON 隐式、JSONResponse | `_body(request)` |
| 53 | GET | `/internal/login/status/{session}` | `webai2api/internal_api.py:194` | **缺** | JSON 隐式、JSONResponse | `—` |
| 54 | GET | `/internal/login/{session}` | `webai2api/internal_api.py:251` | **缺** | HTML | `—` |
| 55 | POST | `/internal/refresh` | `webai2api/internal_api.py:275` | **缺** | JSON 隐式、JSONResponse | `_body(request)` |
| 56 | GET | `/internal/usage` | `webai2api/internal_api.py:143` | **缺** | JSON 隐式、JSONResponse | `—` |
| 57 | POST | `/v1/chat/completions` | `webai2api/gateway.py:920` | **缺** | SSE 流、JSONResponse（_chat_core() 内） | `await request.json()（_chat_core() 内）` |
| 58 | POST | `/v1/messages` | `webai2api/gateway.py:925` | **缺** | SSE 流、JSONResponse | `await request.json()` |
| 59 | GET | `/v1/models` | `webai2api/gateway.py:457` | **缺** | JSON 隐式 | `—` |

说明：响应类型列取自 handler 源码里出现的响应类；`JSON 隐式` 表示直接返回 dict，由 FastAPI 默认 `JSONResponse` 序列化——OpenAPI 里对应的 schema 是 `{}`。

另有 8 个 operation（4 条路径，含 HEAD 镜像）由框架提供、不进 schema（`GET /docs`、`HEAD /docs`、`GET /docs/oauth2-redirect`、`HEAD /docs/oauth2-redirect`、`GET /openapi.json`、`HEAD /openapi.json`、`GET /redoc`、`HEAD /redoc`），由 FastAPI 自带 docs/OpenAPI 端点提供，不做契约统计。

## 3. 缺 response_model 的端点清单（逐条 文件:行）

共 **59** 条，占全部业务 operation 的 100%。FastAPI 在无 response_model 时把响应按 `JSONResponse`/原样返回，OpenAPI 里对应 200 只写 `application/json` 而**不展开字段**——前端无法据此生成类型。

| 方法 | 路径 | 源文件:行 | 建议模型（仅文档，不改源码） | 已核实字段 / 依据 |
| --- | --- | --- | --- | --- |
| GET | `/admin` | `webai2api/app.py:224` | `RootAdminGetResponse` | 未核（返回变量/分支多，AST 无字面量） |
| POST | `/admin/api/accounts` | `webai2api/admin_api.py:274` | `AdminAccountsPostResponse` | `ok, account, error`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/accounts/check-all` | `webai2api/admin_api.py:673` | `AdminAccountsCheckAllPostResponse` | `ok, results, error`（AST 提取自 `return {...}` 字面量） |
| DELETE | `/admin/api/accounts/{account_id}` | `webai2api/admin_api.py:684` | `AdminAccountsAccountIdDeleteResponse` | `ok`（AST 提取自 `return {...}` 字面量） |
| PUT | `/admin/api/accounts/{account_id}` | `webai2api/admin_api.py:597` | `AdminAccountsAccountIdPutResponse` | `ok, error`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/accounts/{account_id}/check` | `webai2api/admin_api.py:639` | `AdminAccountsAccountIdCheckPostResponse` | `ok, error, status, profile`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/accounts/{account_id}/login` | `webai2api/admin_api.py:773` | `AdminAccountsAccountIdLoginGetResponse` | `ok, state`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/accounts/{account_id}/login` | `webai2api/admin_api.py:766` | `AdminAccountsAccountIdLoginPostResponse` | 未核（返回变量/分支多，AST 无字面量） |
| POST | `/admin/api/browser/cleanup` | `webai2api/admin_api.py:780` | `AdminBrowserCleanupPostResponse` | 未核（返回变量/分支多，AST 无字面量） |
| POST | `/admin/api/keys` | `webai2api/admin_api.py:894` | `AdminKeysPostResponse` | `ok, key, error`（AST 提取自 `return {...}` 字面量） |
| DELETE | `/admin/api/keys/{key_id}` | `webai2api/admin_api.py:1073` | `AdminKeysKeyIdDeleteResponse` | `ok`（AST 提取自 `return {...}` 字面量） |
| PUT | `/admin/api/keys/{key_id}` | `webai2api/admin_api.py:918` | `AdminKeysKeyIdPutResponse` | `ok, error`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/keys/{key_id}/accounts-today` | `webai2api/admin_api.py:991` | `AdminKeysKeyIdAccountsTodayGetResponse` | `ok, rows`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/keys/{key_id}/detail` | `webai2api/admin_api.py:979` | `AdminKeysKeyIdDetailGetResponse` | `ok`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/keys/{key_id}/opencode/connect` | `webai2api/admin_api.py:1182` | `AdminKeysKeyIdOpencodeConnectPostResponse` | `ok, config_path, provider, error, snippet`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/keys/{key_id}/opencode/disconnect` | `webai2api/admin_api.py:1216` | `AdminKeysKeyIdOpencodeDisconnectPostResponse` | `ok, error, hint`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/login` | `webai2api/admin_api.py:182` | `AdminLoginResponse` | ok: bool, token?: str, no_password: bool, default_password: bool, error?: str（`webai2api/admin_api.py:204-213`） |
| GET | `/admin/api/login/mode` | `webai2api/admin_api.py:174` | `AdminLoginModeResponse` | ok: bool, no_password: bool（`webai2api/admin_api.py:180`） |
| POST | `/admin/api/logout` | `webai2api/admin_api.py:215` | `AdminLogoutPostResponse` | `ok`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/models/config` | `webai2api/admin_api.py:1248` | `AdminModelsConfigGetResponse` | `ok, config, path, discoverers`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/models/config` | `webai2api/admin_api.py:1263` | `AdminModelsConfigPostResponse` | `ok, config, error`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/models/discover` | `webai2api/admin_api.py:1288` | `AdminModelsDiscoverPostResponse` | `ok`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/opencode/status` | `webai2api/admin_api.py:1234` | `AdminOpencodeStatusGetResponse` | `ok, installed, config_path, has_provider`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/providers` | `webai2api/admin_api.py:397` | `AdminProvidersGetResponse` | `ok, builtin, custom`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/providers/custom` | `webai2api/admin_api.py:304` | `AdminProvidersCustomPostResponse` | `ok, provider, account, models, probed, tool_support, tool_proto, error`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/providers/toggle` | `webai2api/admin_api.py:412` | `AdminProvidersTogglePostResponse` | `ok, provider, enabled, error`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/providers/toolproto` | `webai2api/admin_api.py:431` | `AdminProvidersToolprotoPostResponse` | `ok, provider, proto, error`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/proxy/test` | `webai2api/admin_api.py:706` | `AdminProxyTestPostResponse` | `ok, error`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/recorded/create` | `webai2api/admin_api.py:520` | `AdminRecordedCreatePostResponse` | `ok, error, provider, models`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/recorded/inspect` | `webai2api/admin_api.py:468` | `AdminRecordedInspectPostResponse` | `ok, error, candidates`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/risk` | `webai2api/admin_api.py:720` | `AdminRiskGetResponse` | `ok, accounts`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/sessions` | `webai2api/admin_api.py:799` | `AdminSessionsGetResponse` | `ok, accounts, error`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/sessions/purge` | `webai2api/admin_api.py:840` | `AdminSessionsPurgePostResponse` | `ok, dry_run, accounts, error`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/settings` | `webai2api/admin_api.py:1082` | `AdminSettingsPostResponse` | `ok, error`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/state` | `webai2api/admin_api.py:220` | `AdminStateResponse` | ok, range, version, accounts[], providers[], login{}, keys[], models[], model_providers{}, usage{}, today{}, account_recent_errors[], cooldowns{}, network{}, key_usage{}, recent[], recent_total, recent_limit, recent_offset, settings{}（`webai2api/admin_api.py:240-288`） |
| GET | `/admin/api/system` | `webai2api/system_api.py:70` | `AdminSystemGetResponse` | `ok, autostart, backups, data_dir, usage_db`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/system/autostart` | `webai2api/system_api.py:88` | `AdminSystemAutostartPostResponse` | `ok, autostart`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/system/backup` | `webai2api/system_api.py:98` | `AdminSystemBackupPostResponse` | `ok, file`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/system/errors` | `webai2api/system_api.py:140` | `AdminSystemErrorsGetResponse` | `ok, errors`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/system/logs` | `webai2api/system_api.py:125` | `AdminSystemLogsGetResponse` | `ok, lines`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/system/shutdown` | `webai2api/system_api.py:148` | `AdminSystemShutdownPostResponse` | `ok`（AST 提取自 `return {...}` 字面量） |
| POST | `/admin/api/system/usage/clean` | `webai2api/system_api.py:106` | `AdminSystemUsageCleanPostResponse` | `ok, removed, usage_db, error`（AST 提取自 `return {...}` 字面量） |
| GET | `/admin/api/usage/export` | `webai2api/admin_api.py:1003` | `AdminUsageExportGetResponse` | 未核（返回变量/分支多，AST 无字面量） |
| GET | `/health` | `webai2api/app.py:205` | `HealthResponse` | status: Literal['ok','degraded'], version: str, accounts_available: int, started_at: float（`webai2api/app.py:213-220`） |
| GET | `/internal/accounts` | `webai2api/internal_api.py:52` | `InternalAccountsGetResponse` | `ok, accounts`（AST 提取自 `return {...}` 字面量） |
| POST | `/internal/accounts` | `webai2api/internal_api.py:80` | `InternalAccountsPostResponse` | `ok, account, existing`（AST 提取自 `return {...}` 字面量） |
| DELETE | `/internal/accounts/{account_id}` | `webai2api/internal_api.py:128` | `InternalAccountsAccountIdDeleteResponse` | `ok, deleted`（AST 提取自 `return {...}` 字面量） |
| POST | `/internal/checkin` | `webai2api/internal_api.py:268` | `InternalCheckinPostResponse` | `ok, outcome`（AST 提取自 `return {...}` 字面量） |
| POST | `/internal/login/cancel/{session}` | `webai2api/internal_api.py:243` | `InternalLoginCancelSessionPostResponse` | 未核（返回变量/分支多，AST 无字面量） |
| POST | `/internal/login/claim/{session}` | `webai2api/internal_api.py:211` | `InternalLoginClaimSessionPostResponse` | `ok, account_id`（AST 提取自 `return {...}` 字面量） |
| GET | `/internal/login/pending/{platform}` | `webai2api/internal_api.py:225` | `InternalLoginPendingPlatformGetResponse` | `ok, account_id`（AST 提取自 `return {...}` 字面量） |
| POST | `/internal/login/start` | `webai2api/internal_api.py:168` | `InternalLoginStartPostResponse` | `ok, session, account_id, reused, error`（AST 提取自 `return {...}` 字面量） |
| GET | `/internal/login/status/{session}` | `webai2api/internal_api.py:194` | `InternalLoginStatusSessionGetResponse` | `ok, state, account, started_at`（AST 提取自 `return {...}` 字面量） |
| GET | `/internal/login/{session}` | `webai2api/internal_api.py:251` | `InternalLoginSessionGetResponse` | 未核（返回变量/分支多，AST 无字面量） |
| POST | `/internal/refresh` | `webai2api/internal_api.py:275` | `InternalRefreshPostResponse` | `ok, state, error`（AST 提取自 `return {...}` 字面量） |
| GET | `/internal/usage` | `webai2api/internal_api.py:143` | `InternalUsageGetResponse` | `ok, usage`（AST 提取自 `return {...}` 字面量） |
| POST | `/v1/chat/completions` | `webai2api/gateway.py:920` | `ChatCompletion / ChatCompletionChunk(SSE)` | OpenAI 官方形状；非流式 JSON，流式 text/event-stream（`webai2api/gateway.py:920-922 → _chat_core`） |
| POST | `/v1/messages` | `webai2api/gateway.py:925` | `AnthropicMessage / AnthropicStreamEvent(SSE)` | Anthropic Messages 形状，流式由 AnthropicStreamTranslator 产出（`webai2api/gateway.py:925-940`） |
| GET | `/v1/models` | `webai2api/gateway.py:457` | `ModelList` | object: Literal['list'], data: list[ModelCard]；条目由 `ProviderRegistry._model_entry` 生成：`id, object, owned_by, capabilities{input,output,reasoning}, limit{context,output}`，另有 `models.json` meta 可选 `variants/tag/free/rate`；**无 `created`**（`webai2api/providers.py:370-386`、`webai2api/models_config.py:292-304`；`gateway.py:477` 只是原样返回 catalog） |

落地顺序建议：先补 `/v1/models`、`/v1/chat/completions`、`/health`、`/admin/api/state`（前端/插件直接消费），再补其余 admin 端点的`AdminEnvelope{ok: bool, error?: str, ...}` 泛型信封——所有 admin handler 都以 `{"ok": ...}` 开头返回（`webai2api/admin_api.py:180,204-213,240` 可证）。

## 4. 请求体没有 pydantic 模型（裸 dict）的端点清单

共 **22** 条。这些 handler 统一用 `await request.json()` / `_json(request)` / `_body(request)` 手工取值，因此 OpenAPI 中**没有 requestBody**，前端只能靠读源码猜字段。

| 方法 | 路径 | 源文件:行 | 解析方式 | 关键字段（源码取值） |
| --- | --- | --- | --- | --- |
| POST | `/admin/api/accounts` | `webai2api/admin_api.py:274` | `_json(request)` | provider, name, auth_token, device_id, settings_token, cookie, proxy, egress, note（admin_api.py:277-297） |
| PUT | `/admin/api/accounts/{account_id}` | `webai2api/admin_api.py:597` | `_json(request)` | 见源码 |
| POST | `/admin/api/keys` | `webai2api/admin_api.py:894` | `_json(request)` | name, models, limits, note 等（admin_api.py:894 起） |
| PUT | `/admin/api/keys/{key_id}` | `webai2api/admin_api.py:918` | `_json(request)` | 见源码 |
| POST | `/admin/api/keys/{key_id}/opencode/connect` | `webai2api/admin_api.py:1182` | `_json(request)` | 见源码 |
| POST | `/admin/api/login` | `webai2api/admin_api.py:182` | `_json(request)` | password, no_password（admin_api.py:184-188） |
| POST | `/admin/api/models/config` | `webai2api/admin_api.py:1263` | `_json(request)` | 见源码 |
| POST | `/admin/api/providers/custom` | `webai2api/admin_api.py:304` | `_json(request)` | 见源码 |
| POST | `/admin/api/providers/toggle` | `webai2api/admin_api.py:412` | `_json(request)` | 见源码 |
| POST | `/admin/api/providers/toolproto` | `webai2api/admin_api.py:431` | `_json(request)` | 见源码 |
| POST | `/admin/api/proxy/test` | `webai2api/admin_api.py:706` | `_json(request)` | 见源码 |
| POST | `/admin/api/recorded/create` | `webai2api/admin_api.py:520` | `_json(request)` | 见源码 |
| POST | `/admin/api/recorded/inspect` | `webai2api/admin_api.py:468` | `_json(request)` | 见源码 |
| POST | `/admin/api/sessions/purge` | `webai2api/admin_api.py:840` | `_json(request)` | 见源码 |
| POST | `/admin/api/settings` | `webai2api/admin_api.py:1082` | `_json(request)` | 任意设置键（admin_api.py:1082 起） |
| POST | `/admin/api/system/autostart` | `webai2api/system_api.py:88` | `await request.json()` | enabled（system_api.py:88 起） |
| POST | `/admin/api/system/usage/clean` | `webai2api/system_api.py:106` | `await request.json()` | retain_days 等（system_api.py:106 起） |
| POST | `/internal/accounts` | `webai2api/internal_api.py:80` | `_body(request)` | platform + 账号字段（internal_api.py:80 起） |
| POST | `/internal/login/start` | `webai2api/internal_api.py:168` | `_body(request)` | 见源码 |
| POST | `/internal/refresh` | `webai2api/internal_api.py:275` | `_body(request)` | 见源码 |
| POST | `/v1/chat/completions` | `webai2api/gateway.py:920` | `await request.json()（_chat_core() 内）` | messages, model, stream…（OpenAI Chat 入参；gateway.py:516-524 校验 messages） |
| POST | `/v1/messages` | `webai2api/gateway.py:925` | `await request.json()` | model, messages, system, max_tokens, stream（Anthropic Messages 入参） |

注：`（xxx() 内）` 表示真正的 `request.json()` 在被调用的内部函数里（解析器沿闭包下钻两层），handler 本身只有一行转调，直接搜 handler 源码会漏掉。`见源码` 表示该 handler 按分支从 body 里零散取值，没有稳定的键集合。

## 5. 命名冲突与 schema 复用问题

1. **没有实体 schema，谈不上复用**：`components.schemas` 只有 **2** 个条目（`HTTPValidationError`、`ValidationError`），全部是 FastAPI 的校验错误壳，没有任何业务实体。同一实体（账号、Key、用量行）在 `/admin/api/state`、`/admin/api/accounts`、`/internal/accounts` 三处各返回一份 dict，字段名还不完全一致（internal 版本去掉凭证，见 `webai2api/internal_api.py:52-78`），既没有共享模型可复用，也因为无模型而无法被生成器合并。
2. **path+method 重复**：0 处。无重复，路径互不覆盖。
3. **operationId 冲突**：0 组。FastAPI 生成的 operationId 全局唯一（嵌套函数名 + 路径哈希），可直接生成 TS 方法名。
4. **handler 函数重名**：1 组（`delete_account`×2）。都是各 router 工厂里的嵌套函数（每次新建闭包），不影响运行与 operationId；但读栈/打日志时同名函数无法区分来源路由（如 admin 与 internal 各有一个 `delete_account`）。
5. **同一路径双 router 前缀**：admin 与 system 两个 router 都声明了 `prefix="/admin/api"`（`webai2api/admin_api.py:40`、`webai2api/system_api.py:18`），靠路径不重叠来共存；新增端点时必须确认不与另一边撞名，否则后者注册的会被前者吞掉。

## 6. 用 openapi-typescript 生成前端类型的验证方法

前提：契约已落盘。用 npx 按需拉取，不写进 package.json，不改前端工程：

```bash
# 1) 从 JSON 生成类型（Node 18+）
npx --yes openapi-typescript@7 docs/refactor/openapi.json -o /tmp/tscheck/schema.d.ts

# 2) 校验生成的 d.ts 能过 tsc（注意：必须用 -p 指定包，npx typescript@5 tsc 会报 could not determine executable）
npx --yes -p typescript@5 tsc --noEmit --strict /tmp/tscheck/schema.d.ts

# 3) 断言（期望值就是本机这次实测出来的数）
grep -c '^    "/' /tmp/tscheck/schema.d.ts                 # 期望 54（paths 键）
grep -c '"application/json": unknown' /tmp/tscheck/schema.d.ts  # 期望 58（59 个 operation 里 58 个 200 是 unknown）
grep -c 'export interface components' /tmp/tscheck/schema.d.ts   # 期望 1，schemas 内仅 2 个校验错误壳
grep -c 'ChatCompletion' /tmp/tscheck/schema.d.ts                # 期望 0（无实体模型）
```

**本机实跑结果（2026-12-19，Node v24.19.0 / openapi-typescript 7.13.0）**：

```text
$ npx --yes openapi-typescript@7 docs/refactor/openapi.json -o /tmp/tscheck/schema.d.ts
✨ openapi-typescript 7.13.0
🚀 docs/refactor/openapi.json → <temp>/tscheck/schema.d.ts [50.9ms]
EXIT:0

$ grep -c '^    "/' /tmp/tscheck/schema.d.ts
54
$ grep -c '"application/json": unknown' /tmp/tscheck/schema.d.ts
58
$ grep -c 'export interface components' /tmp/tscheck/schema.d.ts
1
$ npx --yes -p typescript@5 tsc --noEmit --strict /tmp/tscheck/schema.d.ts
EXIT:0（无输出）
```

生成物里 `chat_completions_v1_chat_completions_post` 的 200 响应就是 `content: { "application/json": unknown }`，`requestBody?: never`——与「无 response_model、无 requestBody」的结论逐字对应。

预期判读：
- `paths` 应出现 **54** 个键；框架的 4 条路由（/docs 等）不进 schema，不在 paths 里；
- `components.schemas` 只有 2 个：`HTTPValidationError`、`ValidationError`；业务 operation 的 200 响应退化为 `unknown`——**这就是「契约不完整」的可执行证据**；
- 补齐第 3 节的 response_model 后重跑本脚本再跑上面命令，`components.schemas` 计数应 >2 且 TS 里 200 响应变成具体类型；这是验收标准。

在仓库内不落 node_modules 的替代验证（仅本机）：`npx` 会把缓存放到用户 npm 缓存目录，仓库不变；若目标机完全离线，用 `openapi-typescript` 的纯 JS 分发版塞进 `tools/` 子目录，命令换成 `node tools/openapi-typescript/bin/cli.js <json> -o <out>`。

## 7. 自检记录（真实输出）

```text
$ .venv-p0/Scripts/python.exe tools/export_openapi.py --json docs/refactor/openapi.json --md docs/refactor/05-openapi.md
paths 数        : 54（另有 8 个 framework operation 不进 schema）
operations 数   : 59
schemas 数      : 2 ['HTTPValidationError', 'ValidationError']
缺 response_model: 59
裸 dict 请求体   : 22
JSON 回读校验    : ok, paths=54, schemas=2, openapi=3.1.0
json.tool 校验   : returncode=0, stderr=空
JSON 落盘        : .\docs\refactor\openapi.json (47506 bytes)
MD   落盘        : .\docs\refactor\05-openapi.md
```

