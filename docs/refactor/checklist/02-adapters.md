# 02 · 七个上游适配器：行为与重复度清单

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

> 范围：`webai2api/adapters/{deepseek,chatglm,kimi,qwen,cantrust,openai_compat,recorded}/`
> 只读分析：本轮没有改动任何既有文件。新增的两个统计脚本在
> `docs/refactor/checklist/tools/`，本文件是新产物。

---

## 0. 口径、脚本与自检数字

### 0.1 扫描脚本（本轮真实运行）

`docs/refactor/checklist/tools/dup_method_scan.py` —— 用 `ast` 找同名 `def`，
按「去注释/空白后的整段源文本」分组，再用 `difflib` 给两两相似度。

```
$ .venv-p0/Scripts/python.exe docs/refactor/checklist/tools/dup_method_scan.py
== 1) 方法出现次数（def 计数 / 文件数） ==
_throttle_wait             defs=3  files=3
_conv_key                  defs=3  files=3
_cached_conv               defs=3  files=3
_store_conv                defs=3  files=3
_valid_token               defs=2  files=2
cleanup_stale_sessions     defs=4  files=4
_forced_retry              defs=3  files=3
chat_completion            defs=6  files=6
stream_chat_completion     defs=6  files=6
...
== 2) 逐字相同（normalize 后同哈希）分组 ==
_throttle_wait: 1 组逐字相同
    SAME -> webai2api/adapters/kimi/client.py:727 == webai2api/adapters/qwen/client.py:551
_cached_conv: 1 组逐字相同
    SAME -> webai2api/adapters/chatglm/client.py:701 == webai2api/adapters/kimi/client.py:461 == webai2api/adapters/qwen/client.py:370
== 4) 汇总 ==
扫描 py 文件数: 46
10+4 个候选方法 def 总数: 40
在 ≥3 个文件里重复定义的方法: 9 -> [_throttle_wait, _conv_key, _cached_conv,
  _store_conv, cleanup_stale_sessions, _forced_retry, chat_completion,
  stream_chat_completion, _stream_events]
```

口径说明：后文凡写「逐字相同」，指 **函数体逐字相同**（剥 docstring 与注释后）。
整段源文本只有 `_cached_conv` 与 Kimi/Qwen 的 `_throttle_wait` 同哈希；GLM 的
`_throttle_wait` 只因 docstring 不同而在整段比较里落单，函数体与另两份一 token 不差
（对照本节末尾 `body_sim.py` 的输出：0.962 是含 docstring 的整段相似度，
1.000 是函数体相似度）。

同脚本换成整包范围（`recorded` 的 `chat_completion` 继承自 `transport.py`，
只扫 `adapters/` 会漏掉它）：

```
$ .venv-p0/Scripts/python.exe docs/refactor/checklist/tools/dup_method_scan.py webai2api
chat_completion            defs=7  files=7
    webai2api/transport.py:158
    webai2api/adapters/cantrust/client.py:260
    webai2api/adapters/chatglm/client.py:1659
    webai2api/adapters/deepseek/services/deepseek_client.py:1171
    webai2api/adapters/kimi/client.py:1222
    webai2api/adapters/openai_compat/client.py:287
    webai2api/adapters/qwen/client.py:1179
stream_chat_completion     defs=7  files=7
== 4) 汇总 ==
扫描 py 文件数: 78
10+4 个候选方法 def 总数: 43
```

`docs/refactor/checklist/tools/body_sim.py` —— 剥掉签名与 docstring、把
`GlmError/KimiError/QwenError` 和厂商名归一成 `<P>` 后，**只比可执行语句**：

```
$ .venv-p0/Scripts/python.exe docs/refactor/checklist/tools/body_sim.py
## _forced_retry（3 份，仅比函数体）
  0.486 near      webai2api/adapters/chatglm/client.py:1525 ~ webai2api/adapters/kimi/client.py:1181
  0.443 near      webai2api/adapters/chatglm/client.py:1525 ~ webai2api/adapters/qwen/client.py:1137
  0.963 near      webai2api/adapters/kimi/client.py:1181 ~ webai2api/adapters/qwen/client.py:1137
## cleanup_stale_sessions（4 份，仅比函数体）
  0.107 near      …chatglm/client.py:983 ~ …deepseek/services/deepseek_client.py:1124
  0.571 near      …chatglm/client.py:983 ~ …kimi/client.py:835
  0.429 near      …chatglm/client.py:983 ~ …qwen/client.py:585
  0.091 near      …deepseek/services/deepseek_client.py:1124 ~ …kimi/client.py:835
  0.060 near      …deepseek/services/deepseek_client.py:1124 ~ …qwen/client.py:585
  0.539 near      …kimi/client.py:835 ~ …qwen/client.py:585
## _conv_key（3 份）
  0.828 near      …chatglm/client.py:707 ~ …kimi/client.py:472
  0.828 near      …chatglm/client.py:707 ~ …qwen/client.py:362
  1.000 IDENTICAL …kimi/client.py:472 ~ …qwen/client.py:362
## _store_conv（3 份）
  0.890 / 0.899 / 0.911 near（glm~kimi / glm~qwen / kimi~qwen）
## _throttle_wait（3 份）
  1.000 IDENTICAL ×3（glm:943 / kimi:727 / qwen:551 两两）
## _cached_conv（3 份）
  1.000 IDENTICAL ×3（glm:701 / kimi:461 / qwen:370 两两）
## stream_chat_completion（6 份）
  0.904 near      …kimi/client.py:1344 ~ …qwen/client.py:1306
  （其余 14 对全部 <0.50：glm~qwen 0.440、cantrust~openai_compat 0.384、ds~kimi 0.038 …）
```

（输出已按行截断；数字与 file:line 逐字保留，未改写）

### 0.2 本轮跑过的测试（真实输出，非估算）

```
$ .venv-p0/Scripts/python.exe -m pytest -q tests/test_glm_antiban.py tests/test_kimi_qwen.py \
    tests/test_session_token_cap.py tests/test_session_fingerprint.py tests/test_gateway_conv_key.py \
    tests/test_cantrust_message_cap.py tests/test_openai_compat.py tests/test_recorded_client.py \
    tests/test_transport_contract.py
91 passed, 1 warning in 2.97s

$ ... tests/test_glm_post_answer_fixes.py test_glm_continuation test_glm_native_tools \
    test_glm_increment test_glm_seam test_glm_token_lifetime test_glm_vision \
    test_glm_agent_failure_guards test_kimi_qwen_parity test_kimi_qwen_continuation \
    test_kimi_tools test_qwen_tools test_qwen_response_filter
118 passed in 24.14s

$ ... test_glm_parts test_glm_dedup test_glm_marker_degraded test_glm_platform_tool_misroute \
    test_multiplatform_session_purge test_session_cleaner test_pool_two_tier \
    test_deepseek_pow_robust test_deepseek_p0p1 test_deepseek_resilience test_deepseek_usage_accounting
108 passed in 3.74s
```

合计 **317 passed / 0 failed**，33 个文件，全部离线（无线上请求、未占 8800/8801）。

### 0.3 一句话结论

**七个适配器不是七份实现，而是三份引擎 + 四个壳**：

| 谱系 | 成员 | 判据 |
|---|---|---|
| A · 有状态网页三兄弟 | chatglm / kimi / qwen | `conv_cache.ConversationCache` 共用（`conv_cache.py:45`），`_throttle_wait` 三份逐字相同，`_cached_conv` 三份逐字相同，`_conv_key` Kimi≡Qwen |
| B · 有状态网页重型 | deepseek | 同一套「会话复用 + 增量 + 续写」思路，但缓存结构、节奏控制、重试阶梯全部独立演化，同名方法几乎不复用（`cleanup_stale_sessions` 相似度 0.06~0.11） |
| C · 无状态单发 | cantrust / openai_compat / recorded | 没有 `_throttle_wait/_conv_key/_cached_conv/_valid_token/cleanup_stale_sessions/_forced_retry` 任何一个（grep 零命中），只有 `chat_completion` / `stream_chat_completion` |

---

## 1. DeepSeek（`adapters/deepseek/`）

规模：`deepseek_client.py` 3474 行，另有 `tool_calling.py` 1567、`translator.py` 618、
`session_cache.py` 290、`file_uploader.py` 312、`browser_transport.py` 266、
`deepseek_auth.py` 234、`pow_solver.py` 100。

### 1.1 上游协议

**登录与会话**：适配器内**没有登录流程，也没有 token 刷新**（命令
`grep -rn "refresh" webai2api/adapters/deepseek/` 只命中 `pool.py:180`（注释）与
`pool.py:212`（`pool.refresh` 池重建），没有 token 续期代码；登录在包外
`webai2api/login_webview.py` 完成后把凭证写进账号行）。
账号行直接给
`auth_token` / `settings_token` / `cookie`（`deepseek_auth.py:64-82`），
`CookieJar` 从每个响应的 `Set-Cookie` 增量吸收（`cookie_jar.py:28-79`，
调用点 `deepseek_client.py:3003`、`3085`）。另有 HIF 双 token
`x-hif-leim` / `x-hif-dliq`，600s TTL（`deepseek_auth.py:20-29`、`181-196`）。

**对话端点**（`deepseek/config.py:82-105`）：
- `POST /api/v0/chat/create_pow_challenge`
- `POST /api/v0/chat_session/create`
- `POST /api/v0/chat/completion`
- `POST /api/v0/chat_session/delete`
- `POST /api/v0/chat_session/fetch_page`

**SSE 帧形状**：`data: {json}` 块，块间空行；带 `event:` 行时事件类型是
`ready / title / close / hint / update_session`（`_iter_sse_events`
`3311-3364`，类型特判 `3339-3349`）。读取用 `read1(4096)`（`3375`），
`IncompleteRead` 当断流降级（`3376-3393`），跨块 `\r\n` 用 `crlf_carry`
兜住（`3369`、`3382-3387`）。业务负载里有 `parent_message_id`、
`accumulated_token_usage`（BATCH 累计值，`842`、`1061`）。

**鉴权头**：`get_auth_headers()` = `Bearer <auth_token>` + `x-device-id` +
`x-device-model` + `x-client-bundle-id/platform/version/locale/timezone-offset`
+ `x-settings-token` + `Cookie`（`deepseek_auth.py:64-82`）；
`build_full_headers()` 再叠 `x-hif-leim/dliq` 与 `x-ds-pow-response`（`181-196`）。
UA 为 Chromium 系时补 `sec-ch-ua*`（`ua_hints.add_chromium_hints`，`61`）。

**风控与 PoW**：这是七家里唯一有真 PoW 的。
`_get_pow_challenge()`（`2983-3067`）拿 challenge → `PoWSolver.solve()`
（`pow_solver.py:26-80`，wasmtime + `deepseek_pow.registry`）→ Base64 塞进
`x-ds-pow-response`。WAF 挑战识别 `_waf_challenge_reason`（`2944`，认
`x-amzn-waf-action` / `cf-mitigated` / 裸 202/405）、`_raise_if_waf_challenged`
（`2972`）。并发用 `ConcurrentRequestQueue` 槽位（`203-284`），防风控停顿
`_anti_rate_limit_pause`（`2539-2549`）。

### 1.2 该家独有逻辑

1. **PoW 全链路**：challenge → wasm 求解 → session create → completion（`2641-2663`）。
2. **并发槽 + 队列租约**：`QueueLease`（`191-201`）、`acquire`（`213`），
   且限流 sleep 必须在释放槽位之后（注释 `1268-1270`）。
3. **WAF 挑战分类**（`2944-2981`）。
4. **HIF 双 token + CookieJar 动态 Cookie**（`deepseek_auth.py:85-99`、`165-180`）。
5. **浏览器兜底传输**：`services/browser_transport.py`（266 行），
   `_browser_request`（`671`）在 HTTP 被风控时走 WebView2。
6. **引用剥离** `CitationStripper`（`citation_utils.py`，用于 `1768`）。
7. **prompt 打包翻译层**：OpenAI messages → `[系统指令]/【历史对话】/[当前用户消息]`
   单一 `prompt`（`translator.py:192-277`），增量版 `280+`。
8. **双守卫会话复用**：`msg_count` 回退检测（`892-901`）+ `history_hash`
   前缀碰撞检测（`909-922`）——另六家都没有。
9. **上游累计 token 整体替换**（`1061-1065`，不与本地估算相加）。
10. **面板会话管理**：`list_upstream_sessions`（`3129`）/ `purge_upstream_sessions`（`3167`）。
11. **文件上传**：`file_uploader.py` + `ref_file_ids` 注入（`873`、`955`）。

### 1.3 与别家重复的逻辑（file:line）

| 方法 | DeepSeek 的位置 | 形态 |
|---|---|---|
| `_throttle_wait` | `_anti_rate_limit_wait` `2503`；配 `_min_interval_slot` `2474`、`_min_interval_wait` `2492`、`_anti_rate_limit_pause` `2539` | **算法同构、代码不同**：同样的 lognorm(0.6) + 20~60s 长尾 + `max*3` 上限（`2522-2537`），但多 `context` 参数、min-interval 拆成独立方法 |
| `_conv_key` | `_resolve_conversation` `867` 内调 `conv_fingerprint`（`session_cache.py:71`） | 同函数、不同调用（Kimi/Qwen 也是调这个函数） |
| `_cached_conv` | `session_cache.get(conv)` `888` / `SessionCache.get` `session_cache.py:214` | 返回 `SessionState` 而非 `str` |
| `_store_conv` | `_store_after_response` `1008` / `SessionCache.put` `session_cache.py:227` | 7 个入参、写 6 个字段（`1066-1076`） |
| `_valid_token` | 无。等价物 `DeepSeekAuthManager.get_auth_headers` `deepseek_auth.py:64`（静态 token，不刷新） | — |
| `cleanup_stale_sessions` | `1124-1150` | **语义不同**：来源是 `_proxy_sessions - active_session_ids`（`1125-1133`）而非 `collect_stale()` |
| `_forced_retry` | 无方法；内联在 `chat_completion` `1177-1214`；流式另有 `_stream_forced` `1670` | 机制不同：重入 `_chat_completion_impl` 整条管线，不是重入 `_stream_events` |
| `chat_completion` | `1171-1244` → `_chat_completion_impl` `1246` → `_chat_completion_loop` `1253` | 名字同、骨架不同 |
| `stream_chat_completion` | `1717`（`generate()` 内 1758-2437） | 名字同、骨架不同 |

### 1.4 测试覆盖条目

`tests/` 下 25 个文件引用 deepseek（`grep -l "adapters.deepseek"`）：本轮逐条读过
名字/断言的有：
- `tests/test_deepseek_pow_robust.py:52`（challenge 形状异常 → `UpstreamAPIError`）、
  `:59`（`code=40003` → 403，便于换号）
- `tests/test_deepseek_waf.py:14/19/24/29/34/38`（amzn challenge / captcha /
  cloudflare / 裸 202·405 / 正常 200 不误判 / 抛可读错误）
- `tests/test_session_purge.py:81-121`（分页、dry-run、批 20）
- `tests/test_session_fingerprint.py:25-64`（指纹稳定性、key_id/model 隔离、
  `msg_count` 守卫）
- 本轮实跑：`test_deepseek_pow_robust` / `test_deepseek_p0p1` /
  `test_deepseek_resilience` / `test_deepseek_usage_accounting`（属 108 passed 批次）。
其余（`test_deepseek_dual_run`、`test_deepseek_think_only_retry`、
`test_deepseek_translator_fragments`、`test_deepseek_waf`、`test_deepseek_account_safety`、
`test_deepseek_dsml_degraded`、`test_deepseek_parallel_tool_index`、
`test_deepseek_defaults`、`test_deepseek_nightfix2_1101`、`test_dsml_tools` 等）
只按文件名归属，未逐条阅读。

### 1.5 移植风险

1. **四步链路会被「一次 POST」抽象切断**。抽底座若把 `chat_completion` 定义成
   「造 body → 发一次」，PoW 求解（`2648-2655`）、session create（`2659`）、
   `parent_message_id` 注入（`2670-2680`）无处安放。
2. **队列租约生命周期跨重试阶梯**。`_chat_completion_loop` 注释明确写
   「sleep 前必须先释放槽位再睡醒重拿」（`1268-1270`），`finally` 必须释放当前
   lease。把重试循环搬进基类，槽位泄漏会直接把 `max_concurrency=1` 的账号堵死。
3. **`SessionCache` 与 `ConversationCache` 数据模型不兼容**：前者是 6 字段
   dataclass（`session_cache.py:28-38`），后者是五元组（`conv_cache.py:65-67`）。
   统一成五元组就会丢掉 `msg_count`/`history_hash`，串台防线（`909-922`）随之失效。

---

## 2. 智谱清言 ChatGLM（`adapters/chatglm/`）

规模：`client.py` 2101 行、`uploader.py` 241、`config.py` 185。

### 2.1 上游协议

**登录与会话**：`refresh_token` 是 HS256 JWT，有效期固定约 6 个月（刷新不延长，
`config.py:16-19`、`client.py:651-656`）。换 access_token：
`POST {base}/chatglm/user-api/user/refresh`（`config.py:53-55`），
以 refresh_token 作 Bearer 并带签名头（`842-846`）；access_token 本地缓存
`3600-60` 秒（`53`、`858-859`）。若上游轮换 refresh_token，回调写回数据库
（`860-874`，接线在 `config.py:148-159`）。

**对话端点**：`POST /chatglm/backend-api/assistant/stream`（`config.py:57-59`）、
`POST /chatglm/backend-api/assistant/conversation/delete`（`61-63`）。

**SSE 帧形状**：`data: {json}`，一个事件可能跨多个 `data:` 行（`_iter_events`
`1011-1032` 把行拼进 buffer，空行才解析）。事件体关键字段：
`conversation_id`、`parts[]`、`status == "finish"`（`1197-1206`）。
`parts` 语义抓帧实测写在 `_GlmParts` docstring（`450-466`）：**普通帧是该 part 的
增量 delta，`status=finish` 帧的 content 是全量快照**（`497-502` 的
`_calibrate`）；思考/正文/代码是不同 `logic_id` 的 part 交错到达；服务端原生
工具调用以 `content` 项 `type=tool_calls` 下发（`504-542`）。

**鉴权头**（`34-51`、`75-106`）：`Bearer <access_token>` + 自研时间戳签名
`X-Sign = md5(f"{ts}-{nonce}-{secret}")`、`X-Timestamp`、`X-Nonce`
（`_make_sign` `63-72`，secret 默认 `8a1317a7468aa3ad86e997d08f3f31cb`
`config.py:9`）+ `X-Device-Id` + `App-Name: chatglm` 等站点头。

**风控**：设备指纹必须稳定（`config.py:102-120` `_stable_device_id`：
profile > token 内 device_id > 账号派生；`client.py:84-85` 明确写
「同 token 反复换设备是强风控信号」）；`_throttle_wait` 随机节奏；
`daily_request_limit=600`、`max_turns_per_session=80`、
`max_tokens_per_session=200000`（`config.py:45-48`）。**无 PoW**。

### 2.2 该家独有逻辑

1. **请求签名** `_make_sign`（`63-72`）——七家唯一。
2. **三档思考映射 + deep research**：`_resolve_mode`（`883-903`），
   五档 → 快速/深度/极致；`deepresearch` 走 `deep_research`。
3. **原生 tool_calls + 白名单丢弃 + 下一轮纠正回执**：`_native_call`
   （`504-542`）、`dropped_names`（`488`）、`_remember_dropped`/`_take_dropped`
   （`727-746`，注入点 `1092-1094`）。
4. **图片 part 上传**：`GlmImageUploader`（`uploader.py`）、
   `_upload_image_items`（`675-694`）、字段逐字对齐网页端（`928-933`）。
5. **多阶段思考穿插透传**（`1955-1966`，2026-11-01 拍板恢复）。
6. **GLM 自愈链**比别家多两条：`_preamble_retry`（`1642`，只宣布「我这就去」
   不出调用）、残留标记当空轮（`1721-1725`）。
7. **silent 模型**：`is_silent = "silent" in model`（`1046`）→ 传给
   `_GlmParts(is_silent, …)`（`1132`），渲染走 `_render_part(…, is_silent)`
   （`412-448`）。
8. **agent id 透传**：`_assistant_id`（`877-881`），删除会话必须带创建时的
   assistant_id（`1391-1408` 注释 `GLM-P2-11`）。

### 2.3 与别家重复的逻辑（file:line）

| 方法 | GLM |
|---|---|
| `_throttle_wait` | `943-979`（与 Kimi/Qwen 逐字相同） |
| `_conv_key` | `707-714`（比 Kimi/Qwen **多一个 `salt=`**，来自 `_tool_salt` `716-725`） |
| `_cached_conv` | `701-702` |
| `_store_conv` | `704-705`（3 参，无 extra） |
| `_valid_token` | 无此名；等价物 `_access` `836-875`（POST 刷新 + 绝对过期 + 轮换回写） |
| `cleanup_stale_sessions` | `983-1008`（`collect_stale` → `_delete_conversation`） |
| `_forced_retry` | `1525-1588`（**多两处**：`allow_text` 参数、成功后补存交付侧 key `1575-1587`） |
| `chat_completion` | `1659-1799` |
| `stream_chat_completion` | `1801-2101` |

### 2.4 测试覆盖条目

引用 chatglm 的测试文件 21 个。本轮逐条读过并实跑的：
- `tests/test_glm_antiban.py`：`:16/32/38/45/57` 设备指纹稳定性与隔离；
  `:74` `_conv_key` 多轮稳定/跨 key 隔离/防串台；`:110` 轮次上限与 TTL；
  `:125` `_body` 携带 conversation_id；`:144` 跨实例落盘；`:156` 坏 JSON 容忍；
  `:164` `cleanup_stale_sessions` 删过期（打桩 `_delete_conversation` `179-180`）。
- `tests/test_glm_increment.py:102/129/161`：命中发增量、工具链带 tool_result、未命中发全量。
- `tests/test_glm_native_tools.py:38-83`（原生调用收集/去重/白名单）、`:147-177`（非流式优先原生）。
- `tests/test_glm_continuation.py:111-163`（断流续写 5 例）、`test_glm_seam.py:128-243`（接缝剪除 7 例）、
  `test_glm_agent_failure_guards.py:197-308`（空轮/前言/坏标记自愈）、
  `test_glm_token_lifetime.py:36-139`（device_id 解析、轮换回写、到期告警）、
  `test_glm_vision.py:131-224`（图片 part）、`test_glm_post_answer_fixes.py`、
  `test_glm_parts.py`、`test_glm_dedup.py`、`test_glm_marker_degraded.py`、
  `test_glm_platform_tool_misroute.py`。
- 跨家：`tests/test_multiplatform_session_purge.py:74-101`（GLM 列表/清理/保留标题/dry-run）。

### 2.5 移植风险

1. **`_tool_salt` 是 `_conv_key` 的一部分**（`707-714` + `716-725`）。抽 `conv_key`
   时若只保留 `conv_fingerprint(messages, model, key_id)`，GLM 会复用过时工具表的
   旧会话——`716-723` 的注释就是这个事故（模型去调平台原生 `edit_image`）。
2. **`_forced_retry` 有缓存副作用**：重试轮的会话比客户端历史多一轮「催促」
   user，必须用「交付侧 key」补存（`1573-1587`）。共享版只返回
   `(text, reasoning, calls)` 就会下一轮 miss、新建会话丢上下文。
3. **流式输出契约是「前缀差 + 扣留器」**：`DeltaToolBuffer` 喂增量、
   `ReasoningStream` 穿插（`1902-1966`）。基类若按「全量文本前缀差」写，
   GLM 会咬字/重复（注释 `1902-1905` 记录过该 bug）。

---

## 3. Kimi（`adapters/kimi/`）

规模：`client.py` 1620 行、`config.py` 152。

### 3.1 上游协议

**登录与会话**：网页抓取的 accessToken 只有 15 分钟，refreshToken 90 天
（`client.py:588-590`）。续期 `GET {base}/api/auth/token/refresh`，refresh 作
Bearer（`config.py:56-59`、`client.py:603-616`），**返回同时给新 access 和新
refresh，两者都要记住**（`629-641`）。本地 300s 内不重复续期（`441`、`594-599`）。

**对话端点**：`POST /apiv2/kimi.gateway.chat.v1.ChatService/Chat`
（`config.py:52-54`），一元 RPC：`ListChats` / `DeleteChat`
（`config.py:61-62`，调用 `523-556`）。

**SSE 帧形状**：**不是 SSE，是 Connect 流**。请求体 = 5 字节帧头
`>BI(0, len)` + JSON（`_frame` `326-327`）；响应逐帧 `1 字节 flags + 4 字节
大端长度 + payload`，`flag & 0x01` 表示 gzip（`_iter_connect_frames`
`340-356`）；`flag == 0x02` 是结束帧，帧体可能是 `{"error":{code,message}}`
（`_connect_error` `359-369`、判定 `928-943`）。事件体是
`chat.id` / `message.id` / `block.{text,think}.content` + `op=set|append` +
`mask`（`_ReplyState.apply` `384-423`），`done` 字段存在即结束。

**鉴权头**：`Bearer <accessToken>` + `Cookie` + `X-Device-Model` +
`Content-Type/Accept: application/connect+json` + `Connect-Protocol-Version: 1` +
`Accept-Encoding: identity`（`91-122`）。

**风控**：401 → `force=True` 续期后重试一次（`910-917`）；`invalid_argument`
→ 降级下一个模型候选（`933-941`）；模型与 scenario 必须配对
（`53-57` 注释：配错就 `invalid_argument`，曾被误判「账号无权限」）；
`_throttle_wait`、`daily_request_limit=600`（`config.py:44`）。**无 PoW**。

### 3.2 该家独有逻辑

1. **Connect 二进制帧协议**（`326-356`）——七家唯一。
2. **模型候选降级 + scenario 映射**：`_MODEL_CANDIDATES`（`60-78`）、
   `_internal_models`（`283`）、`_resolved_models` 记忆成功映射（`455`、`862-870`）。
3. **system/工具协议必须随首条 user 消息投递**：`options.systemPrompt` 实测不生效
   （`680-694`，包成 `<system_instructions>` / `<tool_protocol>`）。
4. **消息级锚点 `parentId`**：会话不仅复用 `chatId`，还复用
   `last_message_id` 作 parent（`883`、`716-717`、`995-996`）。
5. **DSML 工具协议**（`158-166`、`226-257`），思考里草稿调用默认不提取，
   仅正文为空时才扫（`1282-1289`）。
6. **正常结束的两种形态**：`done` 事件 **或** `0x02` 结束帧（`921-923`）——
   只看 `done` 会把正常回答误判断流去续写。

### 3.3 与别家重复的逻辑（file:line）

| 方法 | Kimi |
|---|---|
| `_throttle_wait` | `727-757`（与 GLM/Qwen 逐字相同） |
| `_conv_key` | `472-480`（与 Qwen **逐字相同**，无 salt） |
| `_cached_conv` | `461-465`；另有 `_cached_last_msg` `464-465` 取 extra |
| `_store_conv` | `467-470`（4 参，第 3 参 `last_msg` → extra） |
| `_valid_token` | `585-649`（refreshToken 换 accessToken，双 token 轮换） |
| `cleanup_stale_sessions` | `835-859`（`collect_stale` → `DeleteChat` RPC） |
| `_forced_retry` | `1181-1220`（与 Qwen 函数体 0.963） |
| `chat_completion` | `1222-1342` |
| `stream_chat_completion` | `1344-1620`（与 Qwen 0.904） |

### 3.4 测试覆盖条目

引用 kimi 的测试文件 11 个，本轮实跑并读过的：
- `tests/test_kimi_qwen.py:33/41` 头稳定性、`:62` `_conv_key` 稳定与隔离、
  `:87` 缓存落盘+TTL、`:139-154` 模型/scenario 映射、`:176` `risk_stats` 形状。
- `tests/test_kimi_qwen_parity.py:135-283`：usage 计思考、思考里藏调用提取、
  空响应重试换新会话、`SeamTrimmer` 语义。
- `tests/test_kimi_qwen_continuation.py:179-450`：断流续写、`0x02` 无 `done` 算正常结束、
  无 assistant_id 不续写、续写被拒降级 `length`、parent 锚点回退。
- `tests/test_kimi_tools.py:45-143`：注入/解析/剥标记/DSML/增量渲染 tool_result。
- `tests/test_kimi_qwen_e2e.py:179-356`：`test_kimi_end_to_end`、`test_kimi_model_fallback`
  （`:212` k3-agent 不可用降到 k2d6-chat）、`test_kimi_stream_chunks`、egress 直连。
- 跨家：`tests/test_multiplatform_session_purge.py:130-149`（Kimi 列表/清理/保留/dry-run）。

### 3.5 移植风险

1. **Connect 帧读取器不能套 SSE 抽象**。`0x02` 结束帧 + gzip 位 + 5 字节头
   （`340-356`）与「按行读 data:」完全不同；基类若统一走 SSE 行读取，Kimi 直接读不到内容。
2. **`_cached_last_msg` 丢不得**。共享 `cached_conv()` 若只返回 `session_id`，
   `parentId`（`883`、`995-996`）消失 → 「继续」挂在旧上下文上成孤儿分支
   （注释 `993-996` 已记录该事故）。
3. **结束判定必须是「done 或 0x02」**（`921-923`）。合并成「只看 done」会让
   正常回答触发续写，用户看到答案重复两遍。
4. **`internal_map` 是活映射，按「别名」实现会丢映射**。Kimi 在构造候选模型前先取
   `models_config.internal_id(model)`（`kimi/client.py:293-300`：`mapped = models_config.internal_id(...)`，
   命中则作为唯一首选项，并按是否属于 `_INTERNAL_AGENT_IDS` 推 scenario）；自定义站点由
   `openai_compat/config.py:42-47` 的 `upstream_model()` 同样走 `internal_id`。Rust 端口若只实现
   `aliases`（`models_config.py:308-324`，请求链路无调用点，仅 `tests/test_models_config.py:56-59`
   断言；面板只编辑配置），对外名→上游 ID 的映射会丢失。

---

## 4. 通义千问 Qwen（`adapters/qwen/`）

规模：`client.py` 1583 行、`config.py` 138，另有包外 `webai2api/qwen_relay.py`。

### 4.1 上游协议

**登录与会话**：access_token 是 JWT，15 分钟；续期
`GET {base}/api/v2/auths/refresh`，**靠 Cookie 鉴权**（`config.py:58-61`、
`client.py:488-495`），响应是 `{"success":true,"data":{"access_token":…}}`
信封（`509-515`）。本地 300s 去抖（`342`、`478-484`）。

**对话端点**：`POST {base}/api/v2/chat/completions?chat_id=<id>`
（`config.py:54-56`、`client.py:1070-1073`）、`DELETE {base}/api/v2/chats/{id}`
（`config.py:63-64`）。另有**本机中继** `POST http://127.0.0.1:<port>/chat`
（`786-797`），由 `qwen_relay.RelayManager` 起子进程。

**SSE 帧形状**：OpenAI chunk 形态，`data: {json}`，`choices[0].delta.content` /
`delta.reasoning_content` / `delta.reasoning`，`[DONE]` 结束
（`_parse_event` `679-692`、`_iter_events` `694-715`）；`content` 可能是
**多段 list**（`_content_to_text` `649-676`，实网曾把 `str(list)` 当正文透传，审计 Q-6）。

**鉴权头**：`Bearer <access_token>` + `Cookie` + `X-Request-Id`（`56-74`）；
中继请求额外带 `X-Relay-Token`（`795`，`_relay_token` `638`，HMAC）。

**风控**：**阿里 baxia 拦纯 HTTP**，所以在已登录网页里发 fetch——每个千问账号挂
一个隐藏 WebView2 窗口，把 SSE 转回本机 HTTP（`qwen_relay.py:1-9`）。
另有多候选流过滤 `UpstreamResponseFilter`（`273-333`，按 `response_id` 只留主线）。
内存守护在包外（`tests/test_qwen_memguard.py`）。**无 PoW**。

### 4.2 该家独有逻辑

1. **WebView2 中继 + HMAC 令牌 + 子进程生命周期**（`717-725`、`638-645`、`qwen_relay.py`）。
2. **中继删除**：`_relay_delete`（`619-637`）优先绕风控，失败回直连。
3. **多候选流过滤**（`273-333`）——七家唯一。
4. **工具格式 `<tool_call>` + `<tool_response>` + `<<<TOOL_CALL>>>` 兜底标记**
   （`94-108`），对齐 Qwen 训练时的 Hermes 模板。
5. **中继路径独占断流续写**：`_stream_events` 一进来就分流（`1052-1054`），
   **直连路径没有续写**。
6. **`incremental_output: True`**（`539`）——上游侧增量开关。
7. **没有面板会话管理**：`list_upstream_sessions` / `purge_upstream_sessions`
   在 Qwen 里**零定义**（`grep "def list_upstream_sessions" webai2api/adapters/qwen` 无输出），
   `admin_api.py:825/881` 靠 `hasattr` 才调。

### 4.3 与别家重复的逻辑（file:line）

| 方法 | Qwen |
|---|---|
| `_throttle_wait` | `551-581`（逐字相同） |
| `_conv_key` | `362-368`（与 Kimi 逐字相同） |
| `_cached_conv` | `370-371`；另有 `_cached_response_id` `373-374` |
| `_store_conv` | `402-405`（4 参，第 3 参 `response_id` → extra） |
| `_valid_token` | `470-525`（cookie 换 token，只换 access） |
| `cleanup_stale_sessions` | `585-617`（`collect_stale` → 中继删 / HTTP DELETE） |
| `_forced_retry` | `1137-1177`（与 Kimi 0.963） |
| `chat_completion` | `1179-1304` |
| `stream_chat_completion` | `1306-1583`（与 Kimi 0.904） |

### 4.4 测试覆盖条目

引用 qwen 的测试文件 12 个，本轮实跑并读过的：
- `tests/test_qwen_tools.py:51-113`：清单渲染、system 注入/合并、`tool_choice=none`、
  tag/marker 解析、白名单拒未知工具。
- `tests/test_qwen_response_filter.py:25-80`：交错候选只留主、index=0 锁定、
  老协议按 response_id、无 id 全放行、error 帧不受影响。
- `tests/test_kimi_qwen_continuation.py:259-391`：中继续写、正常结束不续写、
  无锚点不续写。
- `tests/test_kimi_qwen_parity.py:142-240`：usage 计思考、思考藏调用、空响应换会话。
- `tests/test_kimi_qwen_e2e.py:230-277`：`test_qwen_end_to_end`、`test_qwen_relay_client`
  （中继复用 chat_id/response_id）。
- `tests/test_pool_two_tier.py:102`：`test_qwen_open_stream_closes_conn_on_request_error`。
- 只按文件名归属：`test_qwen_memguard.py`、`test_qwen_response_filter.py` 之外未逐条读。

### 4.5 移植风险

1. **中继与直连能力不对等**。`_stream_events`（`1051-1054`）在中继里做续写+接缝剪除，
   直连只做一遍流。把两者合并成一条 `run_once()`，续写会静默消失（`test_qwen_relay_*`
   直接挂）。
2. **中继是本机子进程 + 端口 + 令牌**（`717-725`）。底座若假设「上游 = 一个 https 地址」，
   Qwen 的 127.0.0.1 调用与 `self._relay_port = 0` 失效重置（`783`、`806`、`809`）无处放。
3. **`UpstreamResponseFilter` 不能省**（`1094-1097`）。多个候选流交织时不做过滤，
   客户端会看到两段答案交错。

---

## 5. CanTrustAI（`adapters/cantrust/`）

规模：`client.py` 427 行、`config.py` 63、`pool.py` 23。

### 5.1 上游协议

**登录与会话**：**无状态**。API Key 存在账号 `auth_token` 列
（`config.py:50-58`），每请求 `Authorization: Bearer <api_key>`（`190-193`）。
没有登录、没有刷新、没有会话 id（`risk_stats` 里 `sessions_*`/`cache_*` 恒 0，
`168-181`，docstring 直说「无状态网关没有会话/缓存指标」）。

**对话端点**：`POST {base_url}/chat/completions`（`config.py:45-47`），
默认 `https://api.cantrustai.xyz/v1`（`14`）。模型名 `ct-*` → 上游 id 的映射表
（`17-24`、`40-43`）。

**SSE 帧形状**：标准 OpenAI chunk（`data: {json}` + `[DONE]`），但客户端
**不做逐字透传**：`collect()` 把整段读完（`363-384`），最后一次性下发
（`336-341` docstring + `424-427`）。

**鉴权头**：只有 `Content-Type` + `Authorization`（`190-193`）。**没有 UA、
没有 Cookie、没有设备指纹**。

**风控与 PoW**：没有。硬约束来自上游：拒绝空 content、拒绝 `role=tool`、
不真出 `tool_calls`（`1-13`），单请求最多 100 条消息（`27-29`）。

### 5.2 该家独有逻辑

1. **消息压平成纯文本**：`_flatten_messages`（`61-122`）——assistant 的
   `tool_calls` 渲染成文本行、`role=tool` 并进 user 轮、空 content 兜底清理（`114-121`）。
2. **100 条硬上限折叠**：`_cap_messages`（`125-148`），system 全留 + 首轮锚点 +
   最近轮次 + 一条「较早 N 条已省略」说明。**nudge 追加之后才折叠**（`235-236`）。
3. **强制调用 nudge**：`_wants_nudge`（`250-257`）+ 重试（`276-288`），
   失败抛 502（`285-288`）。
4. **上游无 usage 时的字符估算**：`_usage`（`151-155`），`//3` 口径。

### 5.3 与别家重复的逻辑（file:line）

| 方法 | CanTrust |
|---|---|
| `_throttle_wait` | 无（grep 零命中） |
| `_conv_key` | 无 |
| `_cached_conv` | 无 |
| `_store_conv` | 无 |
| `_valid_token` | 无（静态 key） |
| `cleanup_stale_sessions` | 无（无会话可清） |
| `_forced_retry` | 无此名；等价逻辑内联 `276-300` + `401-408` |
| `chat_completion` | `260-333` |
| `stream_chat_completion` | `336-427` |

### 5.4 测试覆盖条目

`tests/test_cantrust_message_cap.py`（唯一直接引用者），本轮实跑：
`:42` 短历史不动、`:47` 长历史被折叠、`:57` 多 system 全保留、
`:64` `test_upstream_payload_never_exceeds_limit`（发上游前一定 ≤100）。
**此外没有覆盖**：`_flatten_messages` 的 tool_calls 渲染、nudge 重试、
`_usage` 估算、`_post` 的错误分类（401/429/content）都没有对应用例——这是七家里唯一
一个大方法零单测覆盖的。

### 5.5 移植风险

1. **折叠必须发生在 nudge 之后**（`233-236`）。若把 nudge 挪到共享「重试」helper
   里、在 body 造好后再追消息，100 条上限会破，上游直接 400 `Too many messages`。
2. **压平不可省**。把 messages 原样透传（像 openai_compat 的 auto 路径）会立刻踩
   空 content / `role=tool`（`1-13`）。
3. **`config.proxy` / `config.egress` 是死字段**：`config.py:37-38` 声明了，但
   `client.py` 全文无 `egress`/`proxy`/`egress_opener`（grep 零命中），`_post`
   走裸 `urllib.request.urlopen`（`184-200`）。底座统一走 `netutil.open_conn`
   或 `egress_opener` 时，这家的出口行为会**变化**（现在其实不支持账号级代理）。

---

## 6. 通用 OpenAI 兼容站（`adapters/openai_compat/`）

规模：`client.py` 492、`config.py` 53、`pool.py` 39。

### 6.1 上游协议

**登录与会话**：一个账号 = `base_url` + API Key（`config.py:1-6`），
无登录态。Key 在 `auth_token`（`pool.py:24-25`），`Bearer` 鉴权（`72`）。
模型清单可自报 `GET {base}/models`（`39-41`、`102-117`）。

**对话端点**：`POST {root}/chat/completions`（`35-37`），`_root()` 容忍用户
直接粘了 `/chat/completions` 结尾（`26-33`）。

**SSE 帧形状**：标准 OpenAI（`435-463`），`[DONE]` 结束；
原生流式 `tool_calls` 与文本解析两路都在（`451-463`、`465-478`）。

**鉴权头**：`Authorization: Bearer` + `Content-Type` + `Accept`
（`72-77`）。无 UA/Cookie/设备指纹。

**风控与 PoW**：无。代理/出口也不走账号配置（`OpenAICompatConfig` 根本没有
proxy/egress 字段，`config.py:12-24`）。

### 6.2 该家独有逻辑

1. **工具协议三态 `tool_proto`**：`auto / pseudo / native`（`60-64`），
   pseudo 时 `tools`/`tool_choice` 绝不上游（`125-133`）。
2. **伪桥接塑形** `_shape_messages`（`210-275`）：每轮注清单、`tool_calls`
   按 profile 格式回写成正文、`role=tool` 并进 user、末轮兜底 `Continue.`。
3. **按格式渲染历史调用** `_assistant_calls_text`（`180-208`）：`dsml` 走
   `tool_bridge.render_dsml_assistant_tool_calls`，`tag/marker/json` 在此补齐——
   注释 `184-187` 记录「不渲染会让模型原地重发同一个调用」。
4. **模型发现**：`list_models`（`102-117`），404 时给人话（`90-93`）。
5. **上游 usage 优先**：`_usage`（`277-284`），有 `total_tokens` 就用上游的。

### 6.3 与别家重复的逻辑（file:line）

| 方法 | OpenAICompat |
|---|---|
| `_throttle_wait` | 无 |
| `_conv_key` | 无 |
| `_cached_conv` | 无 |
| `_store_conv` | 无 |
| `_valid_token` | 无 |
| `cleanup_stale_sessions` | 无 |
| `_forced_retry` | 无此名；等价逻辑 `308-320`（auto）、`357-378`（pseudo） |
| `chat_completion` | `287-341`；pseudo 分支 `_chat_pseudo` `343-399` |
| `stream_chat_completion` | `402-492` |

### 6.4 测试覆盖条目

`tests/test_openai_compat.py`（15 例）+ `tests/test_compat_pseudo_1129.py`（19 例），
本轮全部实跑：
- `test_openai_compat.py:45` URL 归一、`:55/63/70` 模型发现三种形态与失败吞掉、
  `:79` 原生透传、`:101` 未知工具丢弃、`:119` 正文标记解析、`:135` 纯文本、
  `:147` 流式先文本后标记调用、`:262` 原生参数残缺自愈、`:171-246` 站点建号/校验。
- `test_compat_pseudo_1129.py:110` pseudo 剥 tools 并解析 marker、`:142` 未知工具丢弃、
  `:162` 历史塑形往返、`:207` result_budget 截断、`:243` 流式工具调用。

### 6.5 移植风险

1. **pseudo 必须「每轮重注」**（`157-177` 注释 + `210-275`）。共享 profile 的
   `inject_scope` 若是 `first_turn`，chat-only 站第二轮起就没有工具清单。
2. **`_assistant_calls_text` 是往返闭环的一半**（`184-208`）。抽 `chat_completion`
   时只搬载荷不搬历史渲染，模型会原地重发同一调用。
3. **`tool_proto` 是账号级运行时配置**（`pool.py:20-28`，面板改协议 → 重建池）。
   底座若把协议固化成类常量，面板切换要重启。

---

## 7. 录制式站点（`adapters/recorded/`）

规模：`client.py` 304、`config.py` 31、`pool.py` 77；另有 `webai2api/recorded/infer.py` 250。

### 7.1 上游协议

**登录与会话**：**没有登录**。凭证以「槽位」声明：`request.cred_slots`
= `{头名: "bearer:<列>" | "cookie" | "raw:<列>"}`（`client.py:70-82`、
`176-192`），空值整头丢弃（`184-187`）。`login()` 只校验 profile、返回空更新（`125-128`）。

**对话端点**：完全由 `profile.request` 驱动——`url` / `method` /
`body_template`（`151-154`、`199-201`），模板里 `{{prompt}}` 是唯一槽位
（`166-174`）。历史**全量压平**成 `user: …\nassistant: …\n\nuser: 当前`（`145-160`）。

**SSE 帧形状**：三种解析器 `sse / ndjson / json`（`31`、`224-285`），
按 `parser.text_path` 点路径取文本，`event_filter` / `done_marker` 可选
（`99-108`、`229-230`）；SSE 跳过 `:` 注释与 `[DONE]`（`259-273`）。
**先攒全量再逐段 yield**（`156-163`，docstring `6-9` 说明理由）。

**鉴权头**：静态头（录制时抓到的非敏感头）+ 槽位头（`176-192`），
缺 `Content-Type`/`User-Agent` 才补（`188-191`），UA 用录制站见过的 Chrome（`33-38`）。

**风控与 PoW**：无。刻意**不重试**（`194-198`：盲重试会在站点侧留重复消息）。

### 7.2 该家独有逻辑

1. **HAR → RecordingProfile 的推导与校验**：`validate_profile`（`54-67`）、
   `webai2api/recorded/infer.py`（候选请求、解析器猜测、脱敏）。
2. **槽位化凭证**（`70-82`）——密钥不进 profile。
3. **`{{prompt}}` 的 JSON 转义填充**（`166-174`，`json.dumps(...)[1:-1]`）。
4. **三解析器 + 点路径 + 事件过滤**（`85-108`、`224-285`）。
5. **本地会话记录**：`_sessions`（`122`）+ `ensure_session`（`130-143`），
   上限 64（`41`），只为「同一指纹的重试轮能看到上一轮」。
6. **池级豁免**：`periodic_health_enabled = False`（`pool.py:54-62`）——
   周期健康检查会烧额度并在账号里留「健康检查」发言。
7. **包装层是通用伪桥接**：`RecordedPseudoClient(GenericPseudoClient)`
   （`288-304`），`chat_completion` / `stream_chat_completion` **不在本文件**，
   继承自 `webai2api/transport.py:158 / 186`。

### 7.3 与别家重复的逻辑（file:line）

| 方法 | Recorded |
|---|---|
| `_throttle_wait` | 无 |
| `_conv_key` | 无（`transport.py:129-133` 用 `conv_fingerprint`，`key_id` 位传的是 `payload["user"]`） |
| `_cached_conv` | 无；`ensure_session` `130` |
| `_store_conv` | 无；`send` 里直接写本地 history `146-160` |
| `_valid_token` | 无（`login` 返回 `{}`，`125-128`） |
| `cleanup_stale_sessions` | 无（`_sessions` 只按上限淘汰，`140-142`） |
| `_forced_retry` | 无；只有 `transport.py:163-168` 的 retry_hint 自愈 |
| `chat_completion` | 继承 `webai2api/transport.py:158-184` |
| `stream_chat_completion` | 继承 `webai2api/transport.py:186-238` |

### 7.4 测试覆盖条目

- `tests/test_recorded_client.py`（20 例，本轮实跑）：`:125` Transport 契约形状、
  `:138` 坏 profile 报人话、`:151/173` `{{prompt}}` 转义与中文不转义、
  `:187/202` 槽位头与空槽丢弃、`:215/236/254/267` 三种解析器与坏 JSON 上报、
  `:282` 全量压平重放、`:306` 伪桥接工具往返、`:325` 每轮重注工具、
  `:361` egress_opener 与请求构造、`:404-460` 池装配与缺配置报错。
- `tests/test_recorded_admin.py:114-337`（HAR 检查/脱敏/建号/重名拒绝/toolproto 拒绝）。
- `tests/test_recorded_infer.py:108-240`（候选请求、解析器猜测、模板构造、脱敏）。
- `tests/test_recorded_store.py:23-45`（profile 列 dict/字符串兼容）。
  （后三个文件未逐条实跑，按名称归属。）

### 7.5 移植风险

1. **模板占位必须是 JSON 转义后再替换**（`166-174`）。共享「请求构造」若用
   `str.replace`，带引号/换行的提示词直接打坏请求体。
2. **不能继承「3 次网络重试」**（`194-198`）。基类若统一重试，回放会在站点侧
   留重复发言（openai_compat 的 `_open` 就是 3 次，`80-99`，两家刻意不同）。
3. **`conv_slot` 恒为 null**（docstring `6`）：底座若强制「命中缓存必须发
   session id」，录制站没有这个东西可发。

---

## 8. 横向：重复度全景与已有共享件

### 8.0 九方法 × 七家 对照总表（file:line）

> `无` = 该家没有这个方法（不是「没找到」；grep 全文件零命中）。
> 括号里的 `→` 是等价物，用于说明「同一件事换了个名字/换了套机制」。

| 方法 | deepseek | chatglm | kimi | qwen | cantrust | openai_compat | recorded |
|---|---|---|---|---|---|---|---|
| `_throttle_wait` | → `_anti_rate_limit_wait` `deepseek_client.py:2503` | `client.py:943` | `client.py:727` | `client.py:551` | 无 | 无 | 无 |
| `_conv_key` | → `_resolve_conversation` `deepseek_client.py:867`（调 `session_cache.py:71`） | `client.py:707` | `client.py:472` | `client.py:362` | 无 | 无 | 无（`transport.py:129-133`） |
| `_cached_conv` | → `SessionCache.get` `session_cache.py:214`（调用点 `deepseek_client.py:888`） | `client.py:701` | `client.py:461` | `client.py:370` | 无 | 无 | 无（`ensure_session` `client.py:130`） |
| `_store_conv` | → `_store_after_response` `deepseek_client.py:1008`（`put` `session_cache.py:227`） | `client.py:704` | `client.py:467` | `client.py:402` | 无 | 无 | 无（`send` 写 history `client.py:146-160`） |
| `_valid_token` | 无（静态 token：`deepseek_auth.py:64`） | → `_access` `client.py:836` | `client.py:585` | `client.py:470` | 无（静态 key） | 无（静态 key） | 无（`login` 返回 `{}` `client.py:125-128`） |
| `cleanup_stale_sessions` | `deepseek_client.py:1124` | `client.py:983` | `client.py:835` | `client.py:585` | 无 | 无 | 无 |
| `_forced_retry` | → 内联 `deepseek_client.py:1177-1214`；流式 `_stream_forced:1670` | `client.py:1525` | `client.py:1181` | `client.py:1137` | → 内联 `client.py:276-300` | → 内联 `client.py:308-320` | → `transport.py:163-168` |
| `chat_completion` | `deepseek_client.py:1171` | `client.py:1659` | `client.py:1222` | `client.py:1179` | `client.py:260` | `client.py:287` | 继承 `transport.py:158` |
| `stream_chat_completion` | `deepseek_client.py:1717` | `client.py:1801` | `client.py:1344` | `client.py:1306` | `client.py:336` | `client.py:402` | 继承 `transport.py:186` |

计数（方法本身 / 等价物分开算，避免把「换了机制」也算成同一份）：

| 方法 | 同名方法份数 | 等价物 | 合计覆盖 |
|---|---|---|---|
| `_throttle_wait` | 3（GLM/Kimi/Qwen） | 1（DS `_anti_rate_limit_wait`） | 4/7 |
| `_conv_key` | 3 | 2（DS `_resolve_conversation`、recorded `transport.py:129`） | 5/7 |
| `_cached_conv` | 3 | 1（DS `SessionCache.get`） | 4/7 |
| `_store_conv` | 3 | 1（DS `_store_after_response`） | 4/7 |
| `_valid_token` | 2（Kimi/Qwen） | 1（GLM `_access`） | 3/7 |
| `cleanup_stale_sessions` | 4 | 0 | 4/7 |
| `_forced_retry` | 3 | 3 内联（cantrust/compat/DS）+ 1 继承（recorded） | 7/7 |
| `chat_completion` | 6 定义 + 1 继承 | 0 | 7/7 |
| `stream_chat_completion` | 6 定义 + 1 继承 | 0 | 7/7 |

### 8.1 已抽出来的（说明这件事已经做过一半）

| 共享件 | 覆盖 | 证据 |
|---|---|---|
| `adapters/conv_cache.py` | chatglm/kimi/qwen 的 `_cached_conv`/`_store_conv` 本体 | `conv_cache.py:1-18` 开头就写「此前三份逐字复制约 120 行 ×3」 |
| `adapters/netutil.py` | 三家 `_split`/`_conn` | `netutil.py:1-7`「此前各复制约 40 行 ×3」 |
| `adapters/tool_bridge.py`（1641 行） | 指纹、增量文本、扣留器、nudge、keepalive | `conv_fingerprint` `120-155`、`SeamTrimmer`、`DeltaToolBuffer` |
| `adapters/base.py` | 账号池/轮询/冷却/日配额/风险持久化 | `AccountClient` `38-163`、`GenericClientPool` `194-350` |
| `webai2api/transport.py` | 无状态站的伪桥接壳 | `GenericPseudoClient` `95-238` |
| `reasoning_bridge.py` | 思考/正文双通道收尾 | GLM `1769`、Kimi `1313`、Qwen `1278` |

### 8.2 还没抽的（本清单要解决的）

1. **`_throttle_wait`**：GLM/Kimi/Qwen 三份逐字相同，DeepSeek 第 4 份同算法 ——
   四份里唯一「完全相同」的节奏控制，抽起来零语义风险。
2. **`_conv_key` / `_cached_conv` / `_store_conv`**：薄包装（2~4 行）但仍散在三家；
   `_cached_conv` 已逐字相同，抽成基类方法是纯删除。
3. **`_valid_token`**：Kimi/Qwen 两份结构同、内容不同；GLM 的 `_access` 是第三种
   写法；DeepSeek 是第四种（无刷新）。
4. **`cleanup_stale_sessions`**：四份，两套数据源。
5. **`_forced_retry`**：Kimi≡Qwen（0.963），GLM 多两个特性，DeepSeek 完全另一套。
6. **`chat_completion` / `stream_chat_completion`**：7 份/7 份，是最大的一块，
   但相似度最低（跨家 <0.5，只有 Kimi~Qwen 0.904）。
7. **`risk_stats`**：6 份同形 dict（12 个键），三家网页版连 `cache_stale`/`daily_*`
   都一致（`chatglm:748-766` / `kimi:482-500` / `qwen:376-394`）。

### 8.3 一个必须点出的隐患：两套「会话指纹」并存

- 适配器侧：`tool_bridge.conv_fingerprint`（`tool_bridge.py:120-155`），
  sha1(`system[:200] + user[:500] + asst[:200] + model + key_id + salt`)；
- 网关侧：`gateway._conv_key`（`gateway.py:361-...`），**跳过所有 system 与 tool 消息**，
  只取首条 user + 首条 assistant（含参数摘要），用于**账号粘性**。

两者都自称「会话指纹」，规则却相反（一个含 system、一个刻意排除 system，理由写在
`gateway.py:364-365`）。抽共享底座时若「统一成一个函数」，要么会话缓存串台、
要么粘性失效（`test_gateway_conv_key.py:10-40` 钉的是网关那套，
`test_glm_antiban.py:74-107` 钉的是适配器那套，改动任一侧都会打破另一侧）。

---

## 9. 共享底座应抽成一份的 10 个方法

> 题目点名的 9 个方法 + 第 10 个补 `risk_stats`（六份同形实现，且是面板契约）。

| # | 方法 | 现有实现（file:line） | 签名差异 | 合并难点 |
|---|---|---|---|---|
| 1 | `throttle_wait` | glm:943 / kimi:727 / qwen:551（三份**逐字相同**）；deepseek:`_anti_rate_limit_wait` 2503 | GLM/Kimi/Qwen：`(self) -> float`；DS：`(self, context="") -> float`，并把 min-interval 拆成 `_min_interval_slot` 2474 / `_min_interval_wait` 2492 | 需要 5 个配置字段（`anti_rate_limit_enabled` / `anti_rate_limit_min_delay` / `anti_rate_limit_max_delay` / `long_pause_chance` / `min_request_interval`）+ `_last_call_at/_last_call_lock` 的归属；DS 读 `anti_rate_limit_enabled` 用 `getattr(..., False)` 兜底（2512），三家是直读。建议 `throttle_wait(self, context="") -> float` + 可选 `min_interval_wait()` 钩子 |
| 2 | `conv_key` | glm:707 / kimi:472 / qwen:362（kimi≡qwen） | GLM 多 `salt=`（来自 `_tool_salt` 716） | 盐必须可插拔（`salt_hook()`），否则 GLM 复用旧工具表会话（事故记录 716-723） |
| 3 | `cached_conv` | glm:701 / kimi:461 / qwen:370（三份**逐字相同**） | 无差异，都是 `(key) -> str` | 无。但 Kimi `_cached_last_msg` 464、Qwen `_cached_response_id` 373 需要配套 `cached_extra(key) -> str` |
| 4 | `store_conv` | glm:704 / kimi:467 / qwen:402 | 第 2/3 参名不同：`conv_id` / `chat_id` / `chat_id`；第 3 参语义：无 / `last_msg` / `response_id` | 统一成 `store_conv(key, session_id, extra="", used_tokens=0)`（正是 `conv_cache.py:188-190` 的签名），GLM 传 `""` |
| 5 | `valid_token` | kimi:585 / qwen:470；glm:`_access` 836；ds: 无 | `(self, force=False) -> str` 三处一致；**刷新传输不同**：Kimi Bearer refreshToken、Qwen Cookie、GLM POST+refresh Bearer | 模板方法 `ensure_token(force)` + 钩子 `_refresh_request()` / `_apply_refresh(data)`。GLM 用**绝对过期** `_token_expire`（859），Kimi/Qwen 用**检查时间戳** `_token_checked_at`（597/482）——两套失效语义要都留。GLM 还要轮换回调 `on_refresh_token`（866-870） |
| 6 | `cleanup_stale_sessions` | glm:983 / kimi:835 / qwen:585 / ds:1124 | 全部 `(self) -> None` | **数据源不同**：前三家 `collect_stale()`（`conv_cache.py:240-262`），DS 用 `_proxy_sessions - active_session_ids` + 120s 宽限（1125-1133）。建议基类只定义 `iter_stale()` + `delete_upstream(id)` 两个钩子。注意 `app.py:64` 的注释还写着「目前是 DeepSeek」，已过时 |
| 7 | `forced_retry` | glm:1525 / kimi:1181 / qwen:1137（kimi≡qwen 0.963） | GLM 多 `*, allow_text=False`（1527）与「补存交付侧 key」副作用（1575-1587）；nudge 渲染参数不同（GLM `dsml=True` 1551 / Qwen `tag=`+`marker=` 1160-1162） | 钩子：`nudge_text(hint)` 与 `on_retry_ok(payload, calls, session_id)`。GLM 的 `allow_text` 语义（「清单外工具自愈时拿到正常正文也算成功」1533-1534）要保留参数 |
| 8 | `chat_completion` | 7 份：transport:158 / cantrust:260 / glm:1659 / ds:1171 / kimi:1222 / compat:287 / qwen:1179 | 全是 `(self, payload) -> dict`（DS 是 `dict[str,object]`） | **可共享的只有骨架**：id/object/created/model/choices/usage 信封 + 「2 次空响应重试 + forced + 参数残缺自愈」序列。DS 的 `_chat_completion_loop`（1253）含 context/rate/file/empty/think-only 五级重试与队列租约，无法套用。建议基类 `chat_completion` 调 `run_once(payload) -> TurnResult`，各家只实现 `run_once` |
| 9 | `stream_chat_completion` | 7 份：transport:186 / cantrust:336 / glm:1801 / ds:1717 / kimi:1344 / compat:402 / qwen:1306 | 全是生成器，`(self, payload)` | Kimi~Qwen 0.904（role chunk → forced 不直播 → 前缀差 → tool_calls → usage → `[DONE]`）；GLM 需注入 `DeltaToolBuffer`+`ReasoningStream`；DS 内部还有 `generate()` 与续写/镜像/接缝；cantrust 是「攒完一次性下发」（336-341）。共享 `chunk()` 工厂 + `[DONE]` + 结尾 usage 可先做，循环体很难 |
| 10 | `risk_stats` | glm:748 / kimi:482 / qwen:376 / ds:2442 / cantrust:168 / compat:50 | 三家网页版 12 键全同；cantrust/compat 把缓存类指标填 0；DS 键名映射 `session_created→sessions_created`（2456-2457） | 键集合是面板契约（`admin_api.py:735-737` 直接取 `risk_stats()`）。合并要点是**统一内部计数器命名**（`created/deleted/hit/miss/stale/upstream/rate_limit`），否则要写一层映射 |

---

## 10. 抽取顺序（按风险从低到高）

1. `cached_conv` + `store_conv` + `conv_key`（三份里两份已逐字相同，纯删除，`test_glm_antiban.py:110-122`、`test_kimi_qwen.py:62-101` 可直接回归）。
2. `throttle_wait`（三份逐字相同；注意 `_last_call_at` 锁随方法一起搬，否则并发节奏变）。
3. `risk_stats`（六份同形，先统一计数器名）。
4. `valid_token`（模板方法 + 三个钩子；Kimi 双 token 轮换、GLM 绝对过期各自保留）。
5. `cleanup_stale_sessions`（两套数据源，先定 `iter_stale()` 契约）。
6. `forced_retry`（Kimi/Qwen 先合，GLM 用钩子挂 `allow_text` 与缓存副作用）。
7. `stream_chat_completion` / `chat_completion`（最后做，且只共享信封 + 骨架；
   建议保留 `run_once` 抽象，不要试图把 DS 的重试阶梯塞进来）。

---

## 11. 未做 / 未能验证

- **未发任何线上请求**（按约束）：七家的真实 SSE 帧形状全部来自源码注释与抓帧记录，
  本轮没有重新抓包验证。
- **PoW 未实跑求解**：`deepseek_pow` 在本 venv 可 import（已验），但本轮没有执行
  `PoWSolver.solve()`（需要 challenge 与 wasm 时间）。
- **测试未跑全量**：跑了 33 个文件 / 317 例（全通过），未跑其余 72 个测试文件；
  `tests/` 共 105 个 `.py`。
- **部分测试文件只按名字归属**（已在各节标注「未逐条阅读」）：deepseek 的多半数、
  `test_qwen_memguard.py`、`test_recorded_admin/infer/store.py`。
- **未做的静态检查**：没有跑 mypy/ruff，没有测 `deepseek_client.py` 的
  `_chat_completion_loop`（1253-1638）内部状态机分支覆盖。