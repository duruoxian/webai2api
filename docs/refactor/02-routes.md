# 02 · 后端路由账本（webai2api）

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

> 范围：`webai2api/gateway.py`、`admin_api.py`、`system_api.py`、`internal_api.py`、`app.py` 的挂载。
> 方法：**运行时枚举**（构建真实 app 后遍历 `app.routes`）为主，源码逐条阅读为辅；
> 前端调用面用 `web/index.html` 的字面量静态扫描判定。全部离线，未启动 8800/8801 监听。
>
> 复现：
> ```bash
> cd .
> .venv-p0/Scripts/python.exe docs/refactor/tools/inventory_routes.py
> .venv-p0/Scripts/python.exe -I docs/refactor/tools/scan_frontend_calls.py
> .venv-p0/Scripts/python.exe -I docs/refactor/tools/verify_table.py
> ```

---

## 0. 自检：数字对齐

| 项目 | 数字 | 依据 |
|---|---|---|
| 脚本枚举出的路由条目总数 | **64** | `inventory_routes.py` 输出「总计（含文档 4 条） 64」 |
| 其中 FastAPI 框架自带文档路由 | 4（`/openapi.json`、`/docs`、`/docs/oauth2-redirect`、`/redoc`） | 同上，第 1–4 行 |
| 本表行数（业务 + 页面 + 静态挂载） | **60** | 64 − 4 框架文档 = 60 |
| ├ `/v1`（gateway） | 3 | 脚本分组计数 `/v1  3` |
| ├ `/internal` | 12 | 脚本输出第 5–16 行 |
| ├ `/admin/api`（admin_api 35 + system_api 7） | 42 | 脚本输出第 20–61 行 |
| ├ `/health` | 1 | 脚本输出第 62 行 |
| ├ `/admin` 页面 | 1 | 脚本输出第 63 行 |
| └ `/admin/static` 静态挂载 | 1 | 脚本输出第 64 行（`MOUNT`） |
| 前端独立调用模式（归一化后） | **36** | `scan_frontend_calls.py` 输出「字面量调用点去重后：36 条」 |
| 前端调用了但后端不存在 | **0** | 见清单 a |
| 表格 ↔ 运行时集合差集 | **PASS**（双向差集均为空） | `verify_table.py` 输出「对齐结果： PASS」 |

自检结论：**表格 60 行 ≡ 脚本 60 条（不含 4 条框架文档）**，且由 `verify_table.py` 做了机器校验——从 md 表格抽出的 60 组（方法, 路径）与 `build_app` 实际注册的 60 条路由**互为子集、双向差集为空**，编号 1–60 无重复无缺号。

---

## 1. 三种鉴权机制的真实强度（先看这段，后面的表才有意义）

| 机制 | 实现位置 | 实际校验 | 说明 |
|---|---|---|---|
| **API Key** | `gateway.py:62-70` `_extract_api_key` + `gateway.py:460/488` `store.find_key` | 真校验 | 依次取 `Authorization: Bearer`、`x-api-key`、`api-key`；命中 DB 才放行。**`/v1/models` 只做 `find_key`，不查 `enabled`**（`gateway.py:460-468`；禁用 Key 仍返回 200，见 `01-contract.md` A4/D2）；`/v1/chat/completions` 与 `/v1/messages` 才另查 `enabled`（`gateway.py:501`；messages 入口 940-944 先查非空，再由 `_chat_core` 查库） |
| **本地 token（/internal）** | `internal_api.py:32-37` `_authorized` | 真校验 | `Authorization: Bearer <WAPI_INTERNAL_TOKEN>`，`hmac.compare_digest`；token 为空串时 `bool(want) and ...` → 恒 `False`，即全部拒绝 |
| **管理面板** | `admin_api.py:144-149`、`system_api.py:65-68` `_guard` | **不校验，恒返回 None** | 注释写明「面板不再有密码/登录页，token 校验随之退役」。唯一保护是 `app.py:168-197` 中间件：请求源必须 loopback、`Host` 必须是 `127.0.0.1/::1/[::1]/localhost`，且不得带 `cf-connecting-ip`/`cf-ray`/`x-forwarded-for` |

实测（`inventory_routes.py`，TestClient 客户端 host 为 `testclient`，非 loopback）：

```
GET   /admin/api/state      403  {"error":{"message":"管理面板仅允许本机访问",...}}
GET   /admin/api/system     403  {"error":{"message":"管理面板仅允许本机访问",...}}
GET   /admin/api/providers  403  {"error":{"message":"管理面板仅允许本机访问",...}}
GET   /admin/api/login/mode 403  {"error":{"message":"管理面板仅允许本机访问",...}}
GET   /admin              403  {"error":{"message":"管理面板仅允许本机访问",...}}
client_host  {"client": "testclient", "host_header": "127.0.0.1"}
```

即：**42 条 `/admin/api/*` 没有任何逐路由鉴权，安全性 100% 依赖 loopback + Host 白名单这一层中间件**，且该中间件只覆盖 `/admin` 前缀（`app.py:173`），不覆盖 `/v1` 与 `/internal`。

---

## 2. 全量路由表（60 行）

鉴权列约定：`Key` = API Key；`本地token` = `/internal` Bearer token；`中间件` = 仅 loopback+Host 白名单，无逐路由鉴权；`无` = 完全公开。
「前端」列：`是` + `index.html:行`；`否` = 全文件 grep 无该路径字面量。

### 2.1 网关 `/v1`（gateway.py，3 条）

| # | 方法 | 完整路径 | 鉴权 | 请求模型或字段 | 响应形状 | 函数名 | 文件:行 | 前端 |
|---|---|---|---|---|---|---|---|---|
| 1 | GET | `/v1/models` | Key | 无 body；Key 的 `models` 白名单参与过滤（`gateway.py:470-476`） | `{"object":"list","data":[{"id":...}]}`；401 `{"error":{...}}` | `list_models` | gateway.py:457 | 是（index.html:1404，用真实 key 拉模型清单填接入片段） |
| 2 | POST | `/v1/chat/completions` | Key | 无 Pydantic（裸 `request.json()`）：`model`、`messages[]`(必填)、`stream`、`max_tokens`、`reasoning_effort`/`reasoning.effort`、头 `x-account-id`；内部字段 `_wapi_key_id`（`gateway.py:522-526`） | 非流式：OpenAI 兼容 JSON（原样透传上游）；流式：`text/event-stream`，`data: {...}\n\n` … `data: [DONE]`；错误 `{"error":{"message","type","code"}}` | `chat_completions` → `_chat_core` | gateway.py:920（实现 479-918） | 否（仅在 index.html:3274 作为文本展示 `location.origin+'/v1/chat/completions'`） |
| 3 | POST | `/v1/messages` | Key（`x-api-key` 或 Bearer，`gateway.py:940`） | Anthropic 形状：`model`、`messages[]`、`system`、`max_tokens`、`stream`；入口 `anthropic_to_openai` 转 OpenAI 后复用 chat 链路（`gateway.py:973-996`） | Anthropic 形状：非流式 `openai_to_anthropic(...)`；流式 Anthropic 事件流；错误 `{"type":"error","error":{"type","message"}}` | `anthropic_messages` | gateway.py:925 | 否 |

> 死代码：`gateway.py:32` 的模块级 `router = APIRouter()` 从未被挂载（实际用 `_fresh_router()`，`gateway.py:43-47`、`455`）。

### 2.2 插件内部接口 `/internal`（internal_api.py，12 条；仅 `internal_token` 非空时挂载，`app.py:108-114`）

| # | 方法 | 完整路径 | 鉴权 | 请求模型或字段 | 响应形状 | 函数名 | 文件:行 | 前端 |
|---|---|---|---|---|---|---|---|---|
| 4 | GET | `/internal/accounts` | 本地token | query `platform` | `{"ok":true,"accounts":[{id,provider,name,enabled,health,note,created_at,login_pending,hint,today_requests}]}`（`hint` 仅 cantrust 末 4 位，`internal_api.py:71-75`） | `accounts` | internal_api.py:52 | 否 |
| 5 | POST | `/internal/accounts` | 本地token | `{platform, key, name, note}` | `{"ok":true,"account":{id,name,provider}}`，同 key 幂等返回 `existing:true` | `create_account` | internal_api.py:80 | 否 |
| 6 | DELETE | `/internal/accounts/{account_id}` | 本地token | path 参数 | `{"ok":true,"deleted":bool}` | `delete_account` | internal_api.py:128 | 否 |
| 7 | GET | `/internal/usage` | 本地token | query `account`、`platform` | `{"ok":true,"usage":{"windows":[{name,display,aside}]}}` | `usage` | internal_api.py:143 | 否 |
| 8 | POST | `/internal/login/start` | 本地token | `{platform, name}` | `{"ok":true,"session","account_id","reused"?}`；失败 `{"ok":false,"error"}` | `login_start` | internal_api.py:168 | 否 |
| 9 | GET | `/internal/login/status/{session}` | 本地token | path `session`（`valid_account_id` 校验） | `{"ok":true,"state","account":{id,name},"started_at"}`；400/404 | `login_status` | internal_api.py:194 | 否 |
| 10 | POST | `/internal/login/claim/{session}` | 本地token | path `session` | `{"ok":true,"account_id"}`；409 未完成 | `login_claim` | internal_api.py:211 | 否 |
| 11 | GET | `/internal/login/pending/{platform}` | 本地token | path `platform` | `{"ok":true,"account_id"}` | `login_pending` | internal_api.py:225 | 否 |
| 12 | POST | `/internal/login/cancel/{session}` | 本地token | path `session` | `login_mgr.cancel(...)` 原样返回 | `login_cancel` | internal_api.py:243 | 否 |
| 13 | GET | `/internal/login/{session}` | **无**（`internal_api.py:251-266` 全程不调 `_authorized`） | path `session` | `text/html` 静态提示页，`session` 经 `html.escape` | `login_page` | internal_api.py:251 | 否 |
| 14 | POST | `/internal/checkin` | 本地token | 无 body | `{"ok":true,"outcome":"inactive"}`（占位，尚未实现） | `checkin` | internal_api.py:268 | 否 |
| 15 | POST | `/internal/refresh` | 本地token | `{account}` | `{"ok":true,"state"}`；404 | `refresh` | internal_api.py:275 | 否 |

### 2.3 管理面板 `/admin/api`（admin_api.py，35 条；全部 `中间件`）

| # | 方法 | 完整路径 | 鉴权 | 请求模型或字段 | 响应形状 | 函数名 | 文件:行 | 前端 |
|---|---|---|---|---|---|---|---|---|
| 16 | GET | `/admin/api/login/mode` | 中间件（本意公开） | 无 | `{"ok":true,"no_password":bool}` | `login_mode` | admin_api.py:174 | 是（index.html:889） |
| 17 | POST | `/admin/api/login` | 中间件 | `{password, no_password}`（admin_api.py:189-191） | `{"ok":true,"token","no_password","default_password"}` / `{"ok":false,"error"}`；连续失败 8 次/300s 限速 | `login` | admin_api.py:182 | 是（index.html:902） |
| 18 | POST | `/admin/api/logout` | 中间件 | 头 `x-admin-token`（撤销） | `{"ok":true}` | `logout` | admin_api.py:215 | 是（index.html:918） |
| 19 | GET | `/admin/api/state` | 中间件 | query `range,start,end,limit(1-500),offset,key_id,account_id,status` | 巨型聚合体：`ok,range,version,accounts,providers,login,keys,models,model_providers,usage,today,account_recent_errors,cooldowns,network,key_usage,recent,recent_total,recent_limit,recent_offset,settings`（admin_api.py:240-271） | `state` | admin_api.py:220 | 是（index.html:3374 初始化、1378 轮询 `stateQs()`） |
| 20 | POST | `/admin/api/accounts` | 中间件 | `{provider,name,auth_token,device_id,settings_token,cookie,proxy,egress,note}` | `{"ok":true,"account":{...脱敏}}`；未开放平台 `{"ok":false,"error"}` | `add_account` | admin_api.py:274 | 是（index.html:2779） |
| 21 | POST | `/admin/api/providers/custom` | 中间件 | `{name, base_url, api_key, models[], account_name, note, tool_proto}` | `{"ok":true,"provider","account","models","probed","tool_support","tool_proto"}` | `create_custom_provider` | admin_api.py:304 | 是（index.html:2760） |
| 22 | GET | `/admin/api/providers` | 中间件 | 无 | `{"ok":true,"builtin":[...],"custom":[...]}` | `list_providers` | admin_api.py:397 | **否** |
| 23 | POST | `/admin/api/providers/toggle` | 中间件 | `{provider, enabled}` | `{"ok":true,"provider","enabled"}` | `toggle_provider` | admin_api.py:412 | 是（index.html:2120） |
| 24 | POST | `/admin/api/providers/toolproto` | 中间件 | `{provider, proto}`（`auto/pseudo/native`） | `{"ok":true,"provider","proto"}`；内置平台/录制式拒绝 | `set_tool_proto` | admin_api.py:431 | 是（index.html:1900） |
| 25 | POST | `/admin/api/recorded/inspect` | 中间件 | `{prompt_sample, har}` | `{"ok":true,"candidates":[{index,url,method,parser,body_masked,headers_masked,resp_masked,text_candidates}]}` | `recorded_inspect` | admin_api.py:468 | 是（index.html:2017） |
| 26 | POST | `/admin/api/recorded/create` | 中间件 | `{provider, prompt_sample, har, index, text_path, models[]}` | `{"ok":true,"provider","models"}` | `recorded_create` | admin_api.py:520 | 是（index.html:2104） |
| 27 | PUT | `/admin/api/accounts/{account_id}` | 中间件 | `{name,auth_token,device_id,settings_token,cookie,enabled,note,proxy,egress}`（admin_api.py:605-619，凭证变更清空 health） | `{"ok":true}` | `update_account` | admin_api.py:597 | 是（index.html:2779 保存、2783 启停开关） |
| 28 | POST | `/admin/api/accounts/{account_id}/check` | 中间件 | 无 body | `{"ok":true,"status","profile"}` / `{"ok":false,"error"}` | `check_account` | admin_api.py:639 | 是（index.html:2786、2803 批量逐个） |
| 29 | POST | `/admin/api/accounts/check-all` | 中间件 | 无 body | `{"ok":true,"results":...}`；健康监控未启动时 `{"ok":false,"error"}` | `check_all_accounts` | admin_api.py:673 | **否** |
| 30 | DELETE | `/admin/api/accounts/{account_id}` | 中间件 | 无 body（qwen 先停 relay，admin_api.py:692-698） | `{"ok":true}` | `delete_account` | admin_api.py:684 | 是（index.html:2813） |
| 31 | POST | `/admin/api/proxy/test` | 中间件 | `{proxy}` | `{"ok":true,"exit_ip","direct_ip","changed","warning","proxy","elapsed_ms"}` / `{"ok":false,"error"}` | `proxy_test` | admin_api.py:706 | 是（index.html:2529） |
| 32 | GET | `/admin/api/risk` | 中间件 | 无 | `{"ok":true,"accounts":[{id,name,provider,proxy,egress,stats{daily_count,daily_limit,cooldown_left,...}}]}` | `risk_metrics` | admin_api.py:720 | 是（index.html:1101） |
| 33 | POST | `/admin/api/accounts/{account_id}/login` | 中间件 | 无 body；path 参数 | `login_mgr.start(...)` 原样（`{ok,error?}`） | `browser_login` | admin_api.py:766 | 是（index.html:2201） |
| 34 | GET | `/admin/api/accounts/{account_id}/login` | 中间件 | 无 | `{"ok":true,"state"}` | `login_state` | admin_api.py:773 | **否**（前端用 `/state` 的 `login` 映射） |
| 35 | POST | `/admin/api/browser/cleanup` | 中间件 | 无 body | `cleanup_browser_residue()` 原样（含 `removed[]`） | `browser_cleanup` | admin_api.py:780 | 是（index.html:2207） |
| 36 | GET | `/admin/api/sessions` | 中间件 | query `provider`(默认 deepseek)、`account_id` | `{"ok":true,"accounts":[{account_id,account,total,sessions[{id,title}],error?}]}` | `list_sessions` | admin_api.py:799 | **否** |
| 37 | POST | `/admin/api/sessions/purge` | 中间件 | query `provider,account_id`；body `{dry_run, keep_titles}` | `{"ok":true,"dry_run","accounts":[...]}` | `purge_sessions` | admin_api.py:840 | **否** |
| 38 | POST | `/admin/api/keys` | 中间件 | `{name, accounts[], models[], note}` | `{"ok":true,"key":{...}}`；模型/账号平台不匹配时 `{"ok":false,"error"}` | `add_key` | admin_api.py:894 | 是（index.html:2827） |
| 39 | PUT | `/admin/api/keys/{key_id}` | 中间件 | `{enabled, name, accounts[], models[], note}`（归属/到期/额度字段已退役并忽略，admin_api.py:930-932） | `{"ok":true}` | `update_key` | admin_api.py:918 | 是（index.html:2838、2886） |
| 40 | GET | `/admin/api/keys/{key_id}/detail` | 中间件 | query `range,start,end` | `{"ok":true, **store.key_detail(...)}`（含 `daily`、`by_model` 等） | `key_detail` | admin_api.py:979 | 是（index.html:2896） |
| 41 | GET | `/admin/api/keys/{key_id}/accounts-today` | 中间件 | 无 | `{"ok":true,"rows":[...]}` | `key_accounts_today` | admin_api.py:991 | **否** |
| 42 | GET | `/admin/api/usage/export` | 中间件 | query `range,start,end,status,key_id,account_id` | `text/csv` 附件（BOM + 14 列，`Content-Disposition: attachment; filename="webai2api-usage.csv"`） | `export_usage` | admin_api.py:1003 | 是（index.html:2927，裸 fetch 带 `X-Admin-Token`） |
| 43 | DELETE | `/admin/api/keys/{key_id}` | 中间件 | 无 body | `{"ok":true}` | `delete_key` | admin_api.py:1073 | 是（index.html:2938） |
| 44 | POST | `/admin/api/settings` | 中间件 | 白名单键：`deepseek_wasm_path, admin_password, tray_enabled, no_password_login, {deepseek,glm,kimi,qwen}_{anti_min,anti_max,base_url,default_model,default_effort}_*`、`*_context_limit/*_output_limit`（夹到 `MAX_LIMITS`）、布尔键 `*_search/*_session_cache`（admin_api.py:1090-1174） | `{"ok":true}` | `save_settings` | admin_api.py:1082 | 是（index.html:2489、2502、2515、2941、3018、3024、908） |
| 45 | POST | `/admin/api/keys/{key_id}/opencode/connect` | 中间件 | `{model?}` | `{"ok":true,"config_path","provider":"webai2api"}`；写盘失败附 `snippet` | `opencode_connect` | admin_api.py:1182 | 是（index.html:3313） |
| 46 | POST | `/admin/api/keys/{key_id}/opencode/disconnect` | 中间件 | 无 body | `{"ok":true,"config_path","not_present"?}` | `opencode_disconnect` | admin_api.py:1216 | 是（index.html:3323） |
| 47 | GET | `/admin/api/opencode/status` | 中间件 | 无 | `{"ok":true,"installed","config_path","has_provider"}` | `opencode_status` | admin_api.py:1234 | 是（index.html:926） |
| 48 | GET | `/admin/api/models/config` | 中间件 | 无 | `{"ok":true,"config":{...},"path","discoverers[]}` | `get_models_config` | admin_api.py:1248 | 是（index.html:977） |
| 49 | POST | `/admin/api/models/config` | 中间件 | `{config: {...}}`（必需，非对象则 400 语义的 `ok:false`） | `{"ok":true,"config":saved}` / `{"ok":false,"error"}` | `save_models_config` | admin_api.py:1263 | 是（index.html:1077） |
| 50 | POST | `/admin/api/models/discover` | 中间件 | 无 body | `{"ok":true, **discover_all()}` | `discover_models` | admin_api.py:1288 | 是（index.html:1084） |

> 死代码：`admin_api.py:36` 模块级 `router` 被函数内 `router`（`admin_api.py:141`）遮蔽，且无任何引用。

### 2.4 本机系统集成 `/admin/api/system*`（system_api.py，7 条；全部 `中间件`）

| # | 方法 | 完整路径 | 鉴权 | 请求模型或字段 | 响应形状 | 函数名 | 文件:行 | 前端 |
|---|---|---|---|---|---|---|---|---|
| 51 | GET | `/admin/api/system` | 中间件 | 无 | `{"ok":true,"autostart","backups":[{name,size}],"data_dir","usage_db"}` | `system_state` | system_api.py:70 | 是（index.html:2946） |
| 52 | POST | `/admin/api/system/autostart` | 中间件 | `{enabled}` | `{"ok":true,"autostart":bool}` | `set_auto` | system_api.py:88 | 是（index.html:2980） |
| 53 | POST | `/admin/api/system/backup` | 中间件 | 无 body | `{"ok":true,"file":name}` | `make_backup` | system_api.py:98 | 是（index.html:2985） |
| 54 | POST | `/admin/api/system/usage/clean` | 中间件 | `{days}`（≤0 拒绝） | `{"ok":true,"removed","usage_db"}` / `{"ok":false,"error"}` | `clean_usage` | system_api.py:106 | 是（index.html:2972） |
| 55 | GET | `/admin/api/system/logs` | 中间件 | query `lines`（1–2000，默认 200） | `{"ok":true,"lines":[...]}` | `logs` | system_api.py:125 | 是（index.html:2990 `?lines=300`） |
| 56 | GET | `/admin/api/system/errors` | 中间件 | 无 | `{"ok":true,"errors":[...]}`（`app.state.recent_errors` 倒序 ≤20） | `errors` | system_api.py:140 | **否** |
| 57 | POST | `/admin/api/system/shutdown` | 中间件 | 无 body | `{"ok":true}`，随后 `os._exit(0)`（system_api.py:156-160） | `shutdown` | system_api.py:148 | 是（index.html:2999） |

> 死代码：`system_api.py:18` 模块级 `router` 被 `system_api.py:63` 遮蔽。

### 2.5 app.py 直挂（3 条）

| # | 方法 | 完整路径 | 鉴权 | 请求模型或字段 | 响应形状 | 函数名 | 文件:行 | 前端 |
|---|---|---|---|---|---|---|---|---|
| 58 | GET | `/health` | 无 | 无 | `{"status":"ok"\|"degraded","version","accounts_available","started_at"}`（app.py:213-220；全池冷却时降级） | `health` | app.py:205 | 否（供插件/监控；`/health` 字面量在 index.html 中 0 次） |
| 59 | GET | `/admin` | 中间件 | 无 | `text/html` `index.html`，`Cache-Control: no-store`（app.py:224-233） | `admin_index` | app.py:224 | 是（面板入口页面本身） |
| 60 | MOUNT | `/admin/static/*` | 中间件 | 无 | 静态文件（`app.css`、`hyalite.js`、`index.html`），`no-cache, must-revalidate`（app.py:235-241） | `_NoCacheStatic` | app.py:241 | 是（index.html:8 `app.css?v=`、:27 `hyalite.js?v=`） |

其余 4 条（`/openapi.json`、`/docs`、`/docs/oauth2-redirect`、`/redoc`）为 FastAPI 自动生成、无鉴权（`fastapi.applications`），不在本表编号内，计入 64 总数。

---

## a) 前端调用了但后端不存在（或路径拼错）的接口

**0 条。** 前端 36 条归一化调用模式逐条比对 60 条后端路由，全部命中（含方法一致性）：

| 前端调用（归一化） | 位置 | 后端命中 |
|---|---|---|
| `/accounts`(POST)、`/accounts/{var}`(PUT/DELETE)、`/accounts/{var}/check`、`/accounts/{var}/login` | index.html:2779、2783、2786、2201 | #20、#27、#30、#28、#33 |
| `/keys`(POST)、`/keys/{var}`(PUT/DELETE)、`/keys/{var}/detail`、`/keys/{var}/opencode/{connect,disconnect}` | 2827、2838、2886、2896、3313、3323 | #38、#39、#43、#40、#45、#46 |
| `/state`、`/settings`、`/system`、`/system/{autostart,backup,usage/clean,logs,shutdown}` | 3374、1378、2489…、2946… | #19、#44、#51–#55、#57 |
| `/providers/{custom,toggle,toolproto}`、`/recorded/{inspect,create}`、`/proxy/test`、`/risk`、`/browser/cleanup`、`/opencode/status`、`/models/{config,discover}` | 2760、2120、1900、2017、2104、2529、1101、2207、926、977、1077、1084 | #21、#23、#24、#25、#26、#31、#32、#35、#47、#48、#49、#50 |
| `/admin/api/login`、`/admin/api/login/mode`、`/admin/api/logout`、`/admin/api/settings`、`/admin/api/usage/export` | 902、889、918、908、2927 | #17、#16、#18、#44、#42 |
| `/v1/models` | 1404 | #1 |
| `/admin/static/app.css`、`/admin/static/hyalite.js` | 8、27 | #60（两文件均存在：`webai2api/web/app.css` 59956B、`hyalite.js` 51559B） |

两个「看着像调用、实际不是」的点，单独说明以免误判：
- `index.html:2388` / `3274` 只是把 `location.origin+'/v1'`、`+'/v1/chat/completions'` 写进 DOM 文本当接入说明，**不产生请求**。
- `index.html:866-877` 的 `api()` 包装器把首参拼成 `/admin/api'+path`，因此 36 条中有 1 条是 `/admin/api{var}` 这种动态形态；上表已把各调用点的具体 path 列全。

---

## b) 后端存在但前端从未调用的接口（22 条）

| # | 接口 | 未调用证据 | 备注 |
|---|---|---|---|
| 22 | GET `/admin/api/providers` | index.html 无 `/providers'` 字面量（只有 `/providers/custom`、`/providers/toggle`、`/providers/toolproto`） | 平台清单由 `/state.providers` 下发，接口重复 |
| 29 | POST `/admin/api/accounts/check-all` | 无 `check-all` 字面量 | 前端改为逐个调 `/{id}/check`（index.html:2803） |
| 34 | GET `/admin/api/accounts/{account_id}/login` | 只有 `POST .../login`（index.html:2201） | 登录状态走 `/state.login` 映射 |
| 36 | GET `/admin/api/sessions` | 无 `sessions` 路径字面量（`st.sessions_created` 是数据字段，非接口） | 会话清理整块 UI 缺失 |
| 37 | POST `/admin/api/sessions/purge` | 同上 | 同上 |
| 41 | GET `/admin/api/keys/{key_id}/accounts-today` | 无 `accounts-today` 字面量 | — |
| 56 | GET `/admin/api/system/errors` | 无 `system/errors` 字面量 | 前端用 `/state.account_recent_errors` |
| 2 | POST `/v1/chat/completions` | 仅文本展示（index.html:3274） | 面板不代发对话 |
| 3 | POST `/v1/messages` | 无 `/v1/messages` 字面量 | — |
| 58 | GET `/health` | `'/health'`/`"/health"` 在 index.html 出现 0 次 | 供插件/外部监控 |
| 4–15 | `/internal/*` 全部 12 条 | index.html 无 `/internal` 字面量 | 由仓库外的 Magpie 插件调用，非面板职责 |

合计 6（admin）+ 1（system）+ 2（gateway）+ 1（health）+ 12（internal）= **22**。

---

## c) 只靠 /internal 本地 token 保护、暴露面需要收窄的接口（12 条 + 1 条零鉴权）

先给前提事实（决定「收窄」是否紧迫）：
- 默认只绑回环：`run.py:18` `HOST = "127.0.0.1"`；`webai2api/__main__.py:19` `--host` 默认 `127.0.0.1`。
- `/internal` 只在 `internal_token` 非空时挂载（`app.py:108-114`），headless 模式强制要求 token（`app.py:97-98`）。
- 面板中间件只匹配 `/admin` 前缀（`app.py:173`），**不拦 `/internal`**；因此一旦用 `--host 0.0.0.0` 起服务，`/internal` 与 `/v1` 直接暴露到局域网，唯一屏障就是那一个静态 Bearer。

| # | 接口 | 保护 | 暴露面问题 | 收窄建议（不改现有行为，仅给改造方向） |
|---|---|---|---|---|
| 13 | GET `/internal/login/{session}` | **零鉴权** | 未带 token 即可访问；回显 `session`（虽 `html.escape`），可被用来探测「某 session 是否存在」 | 加 `_authorized`，或改为纯静态页不带参（internal_api.py:251-266） |
| 4 | GET `/internal/accounts` | 本地token | 返回 `note`（Magpie 侧 auth key 名）与 cantrust `hint`（key 末 4 位）（internal_api.py:66-75） | `note`/`hint` 仅在明确用途时下发 |
| 5 | POST `/internal/accounts` | 本地token | 可写入任意 provider 账号（`PUBLIC_PROVIDERS` 白名单内） | 已有白名单，保持 |
| 6 | DELETE `/internal/accounts/{id}` | 本地token | 可直接删账号，无二次确认 | 高危写操作，建议加幂等审计日志 |
| 7 | GET `/internal/usage` | 本地token | 只读计数 | 低危 |
| 8 | POST `/internal/login/start` | 本地token | 起 WebView2 登录进程（本地资源消耗） | 限并发（已有 `login_mgr.active` 复用，internal_api.py:180-182） |
| 9 | GET `/internal/login/status/{session}` | 本地token | 泄露 `started_at`（进程启动时刻） | 可去掉该字段或用相对值 |
| 10 | POST `/internal/login/claim/{session}` | 本地token | 认领登录结果（拿到账号 id） | 中危，保持 |
| 11 | GET `/internal/login/pending/{platform}` | 本地token | 探测某平台是否有已完成登录 | 中危 |
| 12 | POST `/internal/login/cancel/{session}` | 本地token | 可取消他人发起的登录 | 中危 |
| 14 | POST `/internal/checkin` | 本地token | 空实现，返回 `inactive` | 可直接删除 |
| 15 | POST `/internal/refresh` | 本地token | 读账号登录状态 | 低危 |

**同类问题（不属于 /internal，但同一根因，必须一起看）**：42 条 `/admin/api/*` 的 `_guard` 恒 `None`（`admin_api.py:144-149`、`system_api.py:65-68`），保护只有 `app.py:168-197` 一层中间件；且 `POST /admin/api/system/shutdown`（#57）、`POST /admin/api/settings`（#44，能改 `admin_password`）、`POST /admin/api/accounts`（#20，能写凭证）三者都是「本机任意进程即可调用」的高危写接口。中间件判定依赖 `request.client.host`（`app.py:179`）与 `Host` 头（`app.py:183-185`），本机任意进程伪造 `Host: 127.0.0.1` 即可通过。

---

## 3. 命令与真实输出（截断）

**命令 1**：`.venv-p0/Scripts/python.exe docs/refactor/tools/inventory_routes.py`

```
== 分组计数 ==
/v1	3
/admin/api	42
/admin (页面+静态)	44
/health	1
开箱文档路由 (/openapi.json,/docs,/redoc,/docs/oauth2-redirect)	4
总计（含文档 4 条）	64
总计（不含文档 4 条）	60
```
（`/admin (页面+静态) 44` 是把 42 条 API 与 `/admin`、`/admin/static` 合并的桶，别当独立计数用。）

**命令 2**：`.venv-p0/Scripts/python.exe -I docs/refactor/tools/scan_frontend_calls.py`

```
字面量调用点去重后：36 条；文件行数：3390
```

**命令 3**（headless 面）：同上脚本 `headless=True` 段

```
GET	/internal/accounts	accounts
...
POST	/internal/refresh	refresh
GET	/v1/models	list_models
POST	/v1/chat/completions	chat_completions
POST	/v1/messages	anthropic_messages
GET	/health	health
```
结论：sidecar 模式下 `/admin`、`/admin/api/*`、系统集成全部不挂载，只留 `/internal`(12) + `/v1`(3) + `/health`(1) + 框架文档(4)。

**命令 4**（表格↔运行时机器校验）：`.venv-p0/Scripts/python.exe -I docs/refactor/tools/verify_table.py`

```
md 表格路由行：60（去重后 60）
运行时路由（已剔除 4 条框架文档）：60
仅脚本有（表格漏写）： 无
仅表格有（脚本无此路由）： 无
对齐结果： PASS
```

---

## 4. 未做 / 限制

- 未对 `/internal` 接口做带 token 的正向调用（需真实 `WAPI_INTERNAL_TOKEN`，且会触发登录窗口/账号写入），只做了无 token 的 401 反向验证（真实输出见第 1 节）。
- 未对任何上游平台发请求：`/v1/chat/completions`、`/v1/messages` 只验证了「无 Key → 401」这一前置分支，未验证 200 链路。
- 「前端是否调用」是静态字面量判定，**不做运行时网络抓包**；动态拼接已归一化，若将来出现 `eval` 式路径构造本方法会漏报。
- `/admin/api/*` 的真实 200 响应未取（TestClient 客户端非 loopback，被中间件 403）；响应形状来自源码阅读（列内已标行号）。