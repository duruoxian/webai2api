# 录制式网页版站点接入（批次1：HAR 全链路）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用户导入 HAR + 点两下确认，一个无 API 的网页版 AI 站即成为供应商列表正式成员，agent 可对话可调工具。

**Architecture:** 推断服务（纯函数）把 HAR 变成 RecordingProfile（存 accounts.profile 列，无密钥明文）；RecordedTransport 三方法 + GenericPseudoClient 包装接入注册表（`_ensure_pool` 按 profile 分派）；工具走统一工具层 pseudo（inject_scope=request）。回放 = 纯 HTTP 重放，历史全量压平进 `{{prompt}}` 槽。

**Tech Stack:** 纯 Python 标准库（urllib/egress opener）；零新依赖。测试 pytest（全部 `-p no:cacheprovider`）。

**Spec:** `docs/superpowers/specs/2026-11-29-recorded-web-provider-design.md`（本计划从它argue，两者同读）

## Global Constraints

- 批次1 零新依赖：不改 pyproject.toml / webai2api.spec / CI。
- RecordingProfile JSON **永不存密钥明文**：密钥只以 `cred_slots` 槽位引用存在（指向账号列 auth_token/cookie）。
- openai_compat 现有行为**逐点不变**（`_ensure_pool` 无 recording 键的账号走原路径）。
- 回放统一**全量压平**：`conv_slot` v1 恒为 null（对有状态站也正确，只是多花 token）。
- 测试基线 813 全绿；新测试全部 `-p no:cacheprovider`；测试夹具**内联字符串**（tests/fixtures/ 是 gitignore）。
- 面板插值一律 `esc()`；UI 文案中文；供应商名沿用现有校验 `[a-z][a-z0-9_-]{1,23}`。

## Review Focus（每条都有对应测试钉住）

1. HAR 里没有匹配的聊天请求（录错/提示词被站点转写）→ inspect 返回空候选 + 人话错误，不 500 → Task 2 Step 5b。
2. SSE 里的注释行（`: keepalive`）与 `[DONE]` 哨兵 → 解析器跳过不炸 → Task 3 Step 1c。
3. 提示词含引号/换行/中文 → `{{prompt}}` 槽位填充必须 JSON 转义（`json.dumps(text)[1:-1]`）→ Task 3 Step 1a。
4. 同名 provider 重复创建录制配置 → create 拒绝并提示换名 → Task 5 Step 1d。
5. 周期健康检查不烧录制站额度 → check_all 跳过录制式池，仅手动检查 → Task 4 Step 1c。

---

### Task 1: store 收纳 profile（RecordingProfile 的存放位）

**Files:**
- Modify: `webai2api/store.py`（add_account，约 :286-304）
- Test: `tests/test_recorded_store.py`（新建）

**Interfaces:**
- Produces: `store.add_account(provider, name, credentials, note="")` 中 `credentials["profile"]` 为 dict 时整体 json.dumps 写入 profile 列；不传时行为与现状完全一致。

- [ ] **Step 1: 写失败测试** `tests/test_recorded_store.py`：tmp_path 隔离 store（仿 test_provider_toggle_1129 的 store 夹具），断言三件事——(a) `add_account(..., credentials={"auth_token":"x","profile":{"recording":{"version":1}}})` 后 `get_account(id)["profile"]` 反序列化回该 dict；(b) 不带 profile 键的调用 profile 列为 `"{}"`；(c) profile 传字符串时按原样存（向后兼容）。

- [ ] **Step 2: 跑测试确认失败**（`profile` 键被忽略）→ **Step 3: 实现** add_account 里 `prof = credentials.get("profile");` dict 则 `json.dumps` 传入既有 profile 参数位（看 :292 附近现有 INSERT 如何写 profile 列）→ **Step 4: 跑过** → **Step 5: Commit** `feat(store): add_account 支持 profile 字段直写`

### Task 2: 推断服务 `webai2api/recorded/infer.py`

**Files:**
- Create: `webai2api/recorded/__init__.py`（空）、`webai2api/recorded/infer.py`
- Test: `tests/test_recorded_infer.py`（新建；HAR 样例内联字符串）

**Interfaces:**
- Produces:
  - `detect_parser(resp_mime: str, resp_text: str) -> str` → `"sse"|"ndjson"|"json"`
  - `candidate_requests(har: dict, prompt_sample: str) -> list[dict]`（每项 `{url, req_headers: dict, resp_headers: dict, body_text, resp_text, parser}`；无匹配 → `[]`）
  - `text_candidates(resp_text: str, parser: str) -> list[dict]`（每项 `{path, hits, sample}`，path 为点路径如 `choices.0.delta.content`）
  - `build_body_template(body_text: str, prompt_sample: str) -> str`（提示词子串替换为 `{{prompt}}`；找不到子串返回原体）
  - `redact(value: str) -> str`（authorization/cookie/token/key 头与体中 32+ 位疑似 token 掩码）

- [ ] **Step 1: 写失败测试**（内联 HAR 样例：一条 POST 带 `{"message":"你好"}` 体 + `text/event-stream` 响应含 3 个 `data: {"choices":[{"delta":{"content":"…"}}]}` 事件与末尾 `data: [DONE]` 与一行 `: keepalive`；再放一条干扰 GET）断言：(a) candidate_requests 只返回那条 POST；(b) detect_parser→"sse"；(c) text_candidates 首位 path=="choices.0.delta.content" 且 keepalive/DONE 不炸不入选；(d) build_body_template 产物含 `{{prompt}}`；(e) redact 掩掉 `authorization` 头与体中长 token；(f) 提示词不在任何请求体里时 candidate_requests 返回 `[]`。
- [ ] **Step 2: 跑失败** → **Step 3: 实现**（HAR 结构 `log.entries[]`；headers 是 `[{name,value}]` 数组要转 dict；SSE 逐行 `data: ` 剥前缀，非 JSON 行跳过；点路径 = 逐层 dict 键/数组索引；评分略——v1 只过滤不打分排序，命中即按体长降序）→ **Step 4: 跑过** → **Step 5: Commit** `feat(recorded): HAR 推断服务（候选/文本路径/模板/脱敏）`

### Task 3: 回放客户端 `webai2api/adapters/recorded/`

**Files:**
- Create: `webai2api/adapters/recorded/__init__.py`、`config.py`、`client.py`、`pool.py`
- Test: `tests/test_recorded_client.py`（新建；仿 test_openai_compat 的 FakeResp/monkeypatch `client._open` 手法 + test_transport_contract 的 FakeTransport 桩式）

**Interfaces:**
- Consumes: Transport 契约（transport.py:70-85，dict 事件 `type/delta/calls/reason`）、`GenericPseudoClient`（transport.py:95-238）、`GenericClientPool`（adapters/base.py）、egress opener（对齐 openai_compat/client.py `_open` 的现有取法）。
- Produces:
  - `RecordedConfig(provider: str, profile: dict)`（dataclass）
  - `RecordedTransport`：`provider/native_tools=False/supports_image=False` 属性 + `login(account)->dict`（校验 profile，返回 {}）+ `ensure_session(key)->{"history":[]}` + `send(session, text) -> Iterator[dict]`（追加历史 → 全量压平 `user: …\nassistant: …\n\nuser: 当前` 填 `{{prompt}}` → 发请求 → 三解析器 → `yield {"type":"text","delta":…}`，流尽 `yield {"type":"finish","reason":"stop"}`）
  - `build_recorded_pool(store, logger, prov) -> GenericClientPool`：读该 provider 首个账号的 profile 列（缺 recording → raise ValueError）
- 槽位填充硬规则：`body_template.replace("{{prompt}}", json.dumps(text, ensure_ascii=False)[1:-1])`。

- [ ] **Step 1: 写失败测试**：(1a) 模板含 `{"message":"{{prompt}}"}`，text 为 `带"引号"
换行` → 发出的体是该文本合法 JSON 转义；(1b) headers 合成：静态头 + `cred_slots={"Authorization":"bearer:auth_token","Cookie":"cookie"}` 从账号列解析；(1c) SSE 解析含 `: keepalive` 与 `data: [DONE]` → 只 yield 文本 delta，末尾一个 finish；(1d) ndjson 与单 JSON 各一例；(1e) FakeTransport 桩进 GenericPseudoClient 走 chat_completion：工具清单注入（marker，inject_scope=request 每轮都在）、文本标记还原 tool_calls、`/v1` 形态响应。
- [ ] **Step 2: 跑失败** → **Step 3: 实现**（HTTP 用 `egress` opener；响应读全量再解析——录制站不做真流式透传，v1 攒完按事件序列 yield，TTFT 代价接受并注释）→ **Step 4: 跑过** → **Step 5: Commit** `feat(recorded): 回放 Transport 三件套（模板槽位/三解析器/伪桥接）`

### Task 4: 注册表分派 + 健康检查豁免

**Files:**
- Modify: `webai2api/providers.py`（`_ensure_pool` :252-268）、`webai2api/health.py`（check_all 周期检查处）
- Test: `tests/test_recorded_registry.py`（新建）

**Interfaces:**
- Consumes: Task 3 的 `build_recorded_pool`；store 账号行 profile 列。
- Produces: `_ensure_pool(prov)`——该 provider 任一账号 profile 含 `recording` → `build_recorded_pool`，否则原 openai_compat 路径逐点不变；`GenericClientPool` 子类 `RecordedPool` 带类属性 `periodic_health_enabled=False`。

- [ ] **Step 1: 写失败测试**：(a) 账号 profile 带 recording 的 provider → `registry.ensure_pool(prov)` 后 `registry.available_providers()` 含它且 `pool_for_model(f"{prov}-web")` 路由正确；(b) 无 recording 的自定义站仍走 openai_compat（现有 test_openai_compat 端到端不回归）；(c) `check_all` 对 `periodic_health_enabled=False` 的池跳过（health.py 现循环加 `getattr(pool, "periodic_health_enabled", True)` 守卫）。
- [ ] **Step 2: 跑失败** → **Step 3: 实现**（_ensure_pool 分派 + pool.py 里 `class RecordedPool(GenericClientPool): periodic_health_enabled=False`）→ **Step 4: 跑过**（连带全跑 `test_openai_compat.py test_transport_contract.py` 防回归）→ **Step 5: Commit** `feat(recorded): 注册表分派 + 周期健康豁免`

### Task 5: 管理端点 + /state 卡片

**Files:**
- Modify: `webai2api/admin_api.py`（`_provider_cards` :1414-1466 附近加端点与字段）
- Test: `tests/test_recorded_admin.py`（新建；TestClient `base_url="http://127.0.0.1:8800"` 手法）

**Interfaces:**
- Consumes: Task 2 `infer.*`、Task 1 profile 直写、Task 4 ensure_pool 分派。
- Produces:
  - `POST /admin/api/recorded/inspect` body `{har: object|string, prompt_sample: str}` → `{ok, candidates:[{index,url,method,parser,body_masked,text_candidates,headers_masked}]}`（全脱敏；空候选 → `{ok:false, error:"没找到包含该提示词的请求，确认 HAR 来自这次对话"}`）
  - `POST /admin/api/recorded/create` body `{har, prompt_sample, index:int, text_path:str, provider:str, models:[str]}` → 服务端**重新**从原始 HAR 构建未脱敏 profile → 校验名/非 STATIC/**同 provider 已有录制配置则拒绝** → `add_account(credentials={"auth_token":取自 Authorization 头去 Bearer 前缀|无则空, "cookie":取自 Cookie 头|无则空, "profile":recording})` + `register_provider` + `ensure_pool` + `refresh` → `{ok, provider}`；非法 → `{ok:false,error}`
  - `_provider_cards`：录制式卡片加 `"recorded": true` 并固定 `tool_proto: "pseudo"`；其余卡片无此键（保住 test_provider_toggle_1129 的内置卡全等断言）

- [ ] **Step 1: 写失败测试**：(a) inspect 良 HAR 返回候选且 `authorization` 值被掩码；(b) inspect 空 → ok:false 带人话；(c) create 后 `/state` 的 providers 出卡且 `recorded:true`、models 数对；(d) 重复 create 同名 → ok:false；(e) create 内置名 → ok:false。
- [ ] **Step 2: 跑失败** → **Step 3: 实现**（mirror `/providers/custom` 的校验与调用链，admin_api.py:303-394）→ **Step 4: 跑过**（连带 `test_provider_toggle_1129.py` 全等断言防破）→ **Step 5: Commit** `feat(recorded): inspect/create 端点 + 卡片 recorded 标志`

### Task 6: 面板向导 + 徽标

**Files:**
- Modify: `webai2api/web/index.html`（账号 tab 卡头按钮区、新向导弹窗、renderProviders 徽标、provCardOf 消费 `recorded` 键）、`webai2api/web/app.css`
- Test: `tests/test_panel_contract.py` 等适配（如 DOM 变化触及现有断言）

**Interfaces:**
- Consumes: Task 5 两端点；`/state.providers[].recorded`。
- Produces: 账号 tab 卡头新增「＋ 录制接入」按钮 → 向导弹窗（三步态：上传 HAR 文件 + 提示词样例输入 → 候选单选 + 文本路径单选 → 命名 + 模型逗号分隔（默认 `web`））；创建成功 toast + refresh。供应商行录制式带 `🎥` 徽标；`card.recorded` 时隐藏 `customToolSettings`（工具协议恒 pseudo）。

- [ ] **Step 1: 实现向导 DOM + JS**（文件用 `<input type="file">` 读文本 JSON.parse；两步 api 调用；所有插值 esc()；弹窗复用现有 modal 结构与 magpie 单行表单样式）
- [ ] **Step 2: 跑面板测试** `pytest tests/test_panel_contract.py tests/test_panel_health.py tests/test_row_menu.py tests/test_anthropic_api.py -q -p no:cacheprovider` 全绿（断言受 DOM 影响的改到新结构；不给契约测试加新字段断言）
- [ ] **Step 3: 8811 预览截图自查**（向导三步态 + 徽标 + 1024 视口无溢出；集成方另有全画面验收）
- [ ] **Step 4: Commit** `feat(panel): 录制接入向导 + 录制式徽标`

### Task 7: 集成验收（集成方执行）

- 全量 `pytest tests -q -p no:cacheprovider` 全绿（基线 813 → 预计 +20 左右）
- 8811 预览端到端：真 HAR（手造样例）走完 向导→创建→`/v1/chat/completions` 对话→工具调用
- HANDOFF 0.12 记录 + commit/push + 构建部署 8800

## Self-Review 结论

- 规格覆盖：§3 架构全链路=Task2/3/4；§4 schema=Task1/Task5（服务端构建）；§5 推断=Task2；§6 客户端+health+usage=Task3/4（usage 本地估算由 GenericPseudoClient 既有路径承担，计划已注明）；§7 接线两处核心=Task1/Task4，端点=Task5，面板=Task6；§8 测试策略=各任务；§9 风险（空候选/脱敏/重复创建/改版归 upstream 错误）钉在 Task2/3/5 与 `_classify_error`（属网关既有白名单，录制站错误自然走 upstream 分支，不需要改——批次1 不动 gateway）。
- 型号一致性：`build_recorded_pool`/`periodic_health_enabled`/`recorded` 键在 Task3/4/5/6 间引用一致；`{{prompt}}` 填充规则在 Task2（模板构建）与 Task3（填充）用同一条硬规则。
- 比例：计划 ≈ 规格 1.5 倍，无函数体转写。
