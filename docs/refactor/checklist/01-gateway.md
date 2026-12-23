# 01 · 网关/协议面行为清单（webai2api）

> **快照说明（2026-12-19）**：本文记录的是移除前的系统状态（五家），下一版起改为四家，差异见 `08-release-note.md`。

> 读者：三个月后的 Rust 实现者。本清单只写**可断言的行为**，不写设计意图。
> 范围：`webai2api/gateway.py` 全部 1268 行；`tests/` 下 gateway、anthropic、compat、
> conv_key、sticky、auth、admin_opencode 相关用例；为判定路由行为另读了
> `webai2api/providers.py`、`webai2api/store.py`、`webai2api/app.py`、`webai2api/admin_api.py`。
>
> 方法：先逐行读 `gateway.py`，再用 `grep` 反查每个分支在 `tests/` 是否有断言，
> 最后用 `.venv-p0` 的 pytest 实跑被引用的测试文件。未启动 8800/8801 监听，
> 未向任何线上账号发请求。
>
> 复现：
> ```bash
> cd .
> .venv-p0/Scripts/python.exe -m pytest tests/test_gateway_auth_failover.py \
>   tests/test_gateway_conv_key.py tests/test_gateway_sticky_failover_e2e.py \
>   tests/test_gateway_sticky_next_round.py tests/test_sse_split.py -q
> ```
>
> 覆盖标记：来源列以 `无覆盖 ·` 开头的行，表示读源码确认存在该行为、但 `tests/` 中
> 找不到断言它的用例；这些行同时也会出现在第 7 节。

---

## 0. 自检：条目总数与覆盖比

| 项目 | 数字 | 依据 |
|---|---|---|
| 条目总数 | **93** | 本文件四节表行数 GW-001…GW-093，编号连续无缺号 |
| 有测试覆盖 | **56** | 来源列不含 `无覆盖` 的行 |
| 无测试覆盖 | **37** | 第 7 节逐条列出，与来源列 `无覆盖` 行一一对应 |
| 覆盖率 | **60.2%** | 56 / 93 |
| 第 1 节 鉴权与 Key | 21 条（有 9 / 无 12） | GW-001…GW-021 |
| 第 2 节 模型解析与路由 | 22 条（有 14 / 无 8） | GW-022…GW-043 |
| 第 3 节 会话指纹与粘性 | 16 条（有 11 / 无 5） | GW-044…GW-059 |
| 第 4 节 SSE 与错误重试 | 34 条（有 22 / 无 12） | GW-060…GW-093 |

实跑结果（第 5 节有完整命令与输出）：实跑的 20 个测试文件（其中
`test_nightfix_1101.py` 只跑网关子集）共 `17 + 61 + 71 + 4 + 14 = 167` 条用例
全部通过；**未运行全量 pytest**。

---

## 1. 鉴权与 Key

| ID | 行为（一句话） | 可观测断言 | 来源 | Rust 测试名建议 |
|---|---|---|---|---|
| GW-001 | `Authorization: Bearer <key>` 可作为 `/v1/chat/completions` 的客户端凭证 | 带该头请求返回 200，`choices[0].message.content` 等于上游文本 | `tests/test_gateway_auth_failover.py::test_nonstream_auth_failover_to_healthy_account`；`webai2api/gateway.py:62-65` | `chat_accepts_bearer_key` |
| GW-002 | `/v1/messages` 接受 `x-api-key` 作为凭证 | `x-api-key: <有效key>` 返回 200，`body.type == "message"` | `tests/test_anthropic_api.py::test_e2e_messages_nonstream`；`webai2api/gateway.py:66-69` | `messages_accepts_x_api_key` |
| GW-003 | 无 Bearer 时，`x-api-key` 与 `api-key` 是 `/v1/chat/completions` 的回退凭证 | 仅带 `api-key: <有效key>` 的请求返回 200 而非 401 | 无覆盖 · `webai2api/gateway.py:66-69` | `chat_accepts_api_key_header_fallback` |
| GW-004 | `_clean_key` 最多迭代 3 轮剥引号与重复 `Bearer `，并 trim 首尾空白 | `Bearer "sk-x"`、`Bearer Bearer sk-x` 与 `sk-x` 命中同一 Key 并返回 200 | 无覆盖 · `webai2api/gateway.py:50-59` | `clean_key_strips_quotes_and_repeated_bearer` |
| GW-005 | 缺失或未知 Key 的 `/v1/models` 返回 401 | 状态 401，`error.type == "authentication_error"` | `tests/test_gwfix3_1102.py::test_models_carry_capabilities`；`webai2api/gateway.py:457-468` | `models_rejects_invalid_key_with_401` |
| GW-006 | 缺失或未知 Key 的 `/v1/chat/completions` 返回 401 | 状态 401，`error.type == "authentication_error"`，且不调用任何账号 | 无覆盖 · `webai2api/gateway.py:487-500` | `chat_rejects_invalid_key_with_401` |
| GW-007 | Key 记录存在但 `enabled == 0` → 403 | 状态 403，`error.type == "permission_error"`，message 为「该 API Key 已被禁用」 | 无覆盖 · `webai2api/gateway.py:501-502` | `chat_rejects_disabled_key_with_403` |
| GW-008 | Key 的 `models` 白名单不含请求模型 → 403 | 状态 403，message 含模型名与「无权使用」 | 无覆盖 · `webai2api/gateway.py:528-530` | `chat_rejects_model_outside_key_scope` |
| GW-009 | `x-account-id` 不在 Key 的 `accounts` 白名单 → 403 | 状态 403，message 为「该 API Key 无权使用指定账号」 | 无覆盖 · `webai2api/gateway.py:533-535` | `chat_rejects_account_outside_key_scope` |
| GW-010 | Key 的 `accounts` 为空集合时表示「不限账号」：任意 `x-account-id` 都不触发 403 | `accounts=[]` 的 Key 带 `x-account-id: <任意存在的账号>` 仍返回 200 | 无覆盖 · `webai2api/gateway.py:97-103,533-535` | `empty_account_scope_allows_any_account_id` |
| GW-011 | `Content-Length` 超 32 MiB → 413，且判定发生在读 body 之前 | 状态 413，`error.type == "request_too_large"`；body 未被完整读入 | `tests/test_gwfix3_1102.py::test_body_size_limit_413`；`webai2api/gateway.py:504-512` | `chat_rejects_oversized_body_with_413` |
| GW-012 | 请求体不是合法 JSON → 400 | 状态 400，message 为「请求体不是合法 JSON」 | 无覆盖 · `webai2api/gateway.py:513-516` | `chat_rejects_invalid_json_with_400` |
| GW-013 | 请求体 JSON 非对象 → 400 | 状态 400，message 为「请求体格式错误」 | 无覆盖 · `webai2api/gateway.py:517-518` | `chat_rejects_non_object_body_with_400` |
| GW-014 | 请求体缺 `messages`（或为空）→ 400 | 状态 400，message 为「缺少 messages 字段」 | 无覆盖 · `webai2api/gateway.py:519-520` | `chat_rejects_missing_messages_with_400` |
| GW-015 | 网关把 Key 行 id 写入 payload 的 `_wapi_key_id`，仅供进程内适配器读取 | 适配器收到的 payload 含该字段；转发上游的请求体不含下划线字段 | 无覆盖 · `webai2api/gateway.py:525-526` | `chat_injects_internal_key_id_in_process_only` |
| GW-016 | `_mask_key` 对长度 ≤12 的值只输出长度，长值保留前 8 后 4 | `_mask_key("short") == "(len=5)"`；`_mask_key("sk-abcdefghij123456")` 含 `...3456 (len=19)` | `tests/test_gwfix_1102.py::test_mask_key_never_leaks_short_values`；`webai2api/gateway.py:73-79` | `mask_key_never_leaks_short_values` |
| GW-017 | `store.touch_key` 失败不阻断对话 | 强制 `touch_key` 抛 `RuntimeError("database is locked")`，请求仍 200 且正文正确 | `tests/test_gwfix_1102.py::test_touch_key_failure_does_not_break_chat`；`webai2api/gateway.py:611-616` | `touch_key_failure_does_not_fail_chat` |
| GW-018 | 成功路径 `store.log_usage` 失败不得把 200 变 500 | 强制 `log_usage` 抛异常，响应仍为 200 | `tests/test_gwfix_1102.py::test_log_usage_failure_keeps_200`；`webai2api/gateway.py:703-716` | `log_usage_failure_keeps_success_response` |
| GW-019 | 全失败路径也写 `usage_log`：`status="error:<异常类名>"`，`error_code` 由 `_err_code` 提取 | `usage_log` 新增一行，`status` 以 `error:` 开头，`error_code` 为 4xx/5xx/`timeout`/`auth`/异常类名 | 无覆盖 · `webai2api/gateway.py:673-687` | `failed_chat_writes_error_usage_row` |
| GW-020 | opencode connect 对未知 Key 返回业务失败而非 HTTP 错误 | HTTP 200，`{"ok": false, "error": "Key 不存在"}` | `tests/test_admin_opencode_api.py::test_connect_unknown_key`；`webai2api/admin_api.py:1187-1190` | `opencode_connect_unknown_key_returns_error` |
| GW-021 | opencode connect 对禁用 Key 返回业务失败 | HTTP 200，`{"ok": false, "error": "Key 已禁用"}` | `tests/test_admin_opencode_api.py::test_connect_disabled_key`；`webai2api/admin_api.py:1191-1192` | `opencode_connect_disabled_key_returns_error` |

---

## 2. 模型解析与路由

| ID | 行为（一句话） | 可观测断言 | 来源 | Rust 测试名建议 |
|---|---|---|---|---|
| GW-022 | 请求缺 `model` 时回退到 `DEFAULT_MODEL`，不报 400 | 无 `model` 字段的请求按默认模型路由并返回 200 | 无覆盖 · `webai2api/gateway.py:523` | `chat_defaults_model_when_absent` |
| GW-023 | `reasoning.effort` 收敛为 `reasoning_effort`，显式 `reasoning_effort` 优先且不被覆盖 | `{"reasoning":{"effort":"high"}}` → `reasoning_effort=="high"`；已有 `reasoning_effort=="low"` 时保持 `low` | `tests/test_reasoning_variants.py::test_maps_ai_sdk_reasoning_effort`、`tests/test_reasoning_variants.py::test_explicit_reasoning_effort_wins`；`webai2api/gateway.py:113-125` | `normalize_reasoning_effort_precedence` |
| GW-024 | 模型名经 `infer_provider` 解析到平台（外置 models.json 优先，失败回退前缀表） | `deepseek-chat` 选中 deepseek 池账号；未知前缀落到默认平台 | `tests/test_provider_toggle_1129.py::test_registry_pick_and_catalog_respect_disable`；`webai2api/providers.py:172-181` | `infer_provider_resolves_platform` |
| GW-025 | 长度 ≥24 且全为小写字母数字的模型名按智谱智能体 ID 路由到 chatglm 池 | 24 个 `a` 作为 model 可选中 chatglm 账号；平台停用后同请求不可选 | `tests/test_provider_toggle_1129.py::test_registry_pick_and_catalog_respect_disable`；`webai2api/providers.py:389-393` | `agent_id_model_routes_to_chatglm_pool` |
| GW-026 | 请求模型所属平台被停用 → 503，提示含平台显示名与「在面板重新开启」 | 状态 503，`error.type == "unavailable"`，message 含 `DeepSeek` 与「停用」 | `tests/test_provider_toggle_1129.py::test_gateway_disabled_platform_returns_503`；`webai2api/gateway.py:561-572` | `disabled_provider_returns_503_with_display_name` |
| GW-027 | 平台停用后 `/v1/models` 不再列出该平台任何模型 | 列表不含 `deepseek-chat` 与 `deepseek-reasoner` | `tests/test_provider_toggle_1129.py::test_gateway_disabled_platform_returns_503`；`webai2api/gateway.py:469-477` | `models_hides_disabled_provider` |
| GW-028 | 目标平台无号可选且存在冷却 → 429，提示自动恢复时间 | 状态 429，`error.type == "rate_limit_error"`，message 含「约 N 分钟/秒后」 | 无覆盖 · `webai2api/gateway.py:573-586` | `all_accounts_cooling_returns_429_with_wait_hint` |
| GW-029 | 目标平台有账号但全部过期/停用 → 401，提示重新登录 | 状态 401，`error.type == "authentication_error"`，message 含「重新登录」 | 无覆盖 · `webai2api/gateway.py:587-603` | `expired_accounts_return_401_relogin_hint` |
| GW-030 | 没有任何可用账号 → 503；Key 绑定了账号池时文案不同 | 状态 503，`error.type == "unavailable"`；绑 Key 时 message 为「该 Key 绑定的账号暂无可用」 | 无覆盖 · `webai2api/gateway.py:604-609` | `no_available_account_returns_503` |
| GW-031 | 选号过程抛异常 → 500 `internal_error`，不伪装成上游错误 | 状态 500，`error.type == "internal_error"`，message 为「内部错误：账号池异常」 | 无覆盖 · `webai2api/gateway.py:558-560` | `pick_failure_returns_500_internal_error` |
| GW-032 | 模型目录只展示「真能服务」的平台：账号 `enabled=0` 或 `health=expired` 的平台整体隐藏，恢复后重新出现 | `expired` 后 `deepseek-v4.1-flash` 不在目录、`GLM-5.3` 仍在；改回 `ok` 后重新出现 | `tests/test_model_catalog_healthy_1203.py::test_expired_account_hides_platform_models`、`tests/test_model_catalog_healthy_1203.py::test_disabled_account_hides_platform_models`、`tests/test_model_catalog_healthy_1203.py::test_recovered_account_returns_to_catalog`；`webai2api/providers.py:334-351` | `model_catalog_hides_unusable_providers` |
| GW-033 | `/v1/models` 每个条目带 `capabilities`（input/output/reasoning）与 `limit` | 每个模型 `capabilities.output == ["text"]`，`limit` 是对象；deepseek/GLM 的 input 含 image，kimi/qwen 不含 | `tests/test_gwfix3_1102.py::test_models_carry_capabilities`；`webai2api/providers.py:369-385` | `models_entries_carry_capabilities_and_limits` |
| GW-034 | 所有平台都被停用时目录返回空数组，而不是回落到静态 `MODELS` | 停用全部平台后 `/v1/models` 的 `data == []` | 无覆盖 · `webai2api/providers.py:365-367` | `catalog_empty_when_all_providers_disabled` |
| GW-035 | 非流式成功路径原样返回上游响应对象 | HTTP 200，`choices[0].message.content` 与上游一致，body 不被重写 | `tests/test_gateway_auth_failover.py::test_nonstream_auth_failover_to_healthy_account`；`webai2api/gateway.py:626-717` | `nonstream_response_passthrough` |
| GW-036 | 上游缺 usage 时按本地估算补 prompt/completion/total 并记账 | `completion_tokens` 缺失时取 `completion_tokens_details.reasoning_tokens`；无输出时取 `max_tokens/2`；多段 content 按文本估算 | `tests/test_usage_estimate.py::test_reasoning_tokens_fallback_when_completion_missing`、`tests/test_usage_estimate.py::test_explicit_completion_wins`、`tests/test_usage_estimate.py::test_estimate_completion_counts_reasoning_text`、`tests/test_usage_estimate.py::test_estimate_completion_without_output_falls_back_to_half_max_tokens`、`tests/test_gateway_conv_key.py::test_estimate_prompt_handles_segmented_content`；`webai2api/gateway.py:158-216,688-694` | `usage_fallback_estimation` |
| GW-037 | 非流式 200 但正文、思考、tool_calls 全空 → 记账 `error_code="empty_response"` | `usage_log.error_code == "empty_response"`，响应仍为 200 | 无覆盖 · `webai2api/gateway.py:697-712` | `nonstream_empty_answer_logged_as_empty_response` |
| GW-038 | 单次请求最多尝试 5 次（`MAX_ACCOUNT_TRIES`，含换号与同号原地重试） | 同号网络错误连续 5 次后返回 503（探针 H4 实测 `[503, 5]`）；换号最多 4 次，第 5 次失败即停；`usage_log` 只有一行失败记录 | 无覆盖 · `webai2api/gateway.py:449,630-672,1067-1121` | `account_failover_stops_after_five_total_attempts` |
| GW-039 | opencode connect 写入 `webai2api` provider 块：baseURL 以 `/v1` 结尾、apiKey 为 Key 明文、models 为指定模型或 Key 的模型清单 | 配置文件存在；`providers.webai2api.package == "@opencode/ai/providers/openai-compatible"`，`settings.baseURL` 以 `/v1` 结尾，`settings.apiKey` 等于 Key | `tests/test_admin_opencode_api.py::test_connect_writes_config`；`webai2api/admin_api.py:1193-1214` | `opencode_connect_writes_provider_block` |
| GW-040 | opencode disconnect 同时清除 `providers.webai2api` 与 V1 残留 `provider.webai2api`，文件缺失时幂等成功 | `providers` 与 `provider` 下均无 `webai2api`；无配置时 `ok=true` 且 `not_present=true` | `tests/test_admin_opencode_api.py::test_disconnect_removes_block`、`tests/test_admin_opencode_api.py::test_disconnect_idempotent_when_absent`；`webai2api/admin_api.py:1216-1232` | `opencode_disconnect_removes_both_shapes` |
| GW-041 | opencode status 固定返回 `{ok, installed, config_path, has_provider}` 四键 | 键集合精确相等；`installed` 等于配置文件是否存在，`has_provider` 反映块是否存在 | `tests/test_admin_opencode_api.py::test_status_schema_no_config`、`tests/test_admin_opencode_api.py::test_status_after_connect`；`webai2api/admin_api.py:1234-1245` | `opencode_status_schema` |
| GW-042 | `/admin/*` 仅允许本机：客户端 IP 非回环、Host 非本机、或带 `cf-connecting-ip`/`cf-ray`/`x-forwarded-for` 任一 → 403 | 非回环 client 的登录请求 403，`error.code == "permission_error"`；Host 为攻击域名时即使 client 是 127.0.0.1 也 403 | `tests/test_admin_opencode_api.py::test_panel_middleware_rejects_non_loopback_client`、`tests/test_gwfix_1102.py::test_admin_panel_requires_local_host_header`；`webai2api/app.py:168-197` | `admin_guard_requires_loopback_and_local_host` |
| GW-043 | 自定义站点的 tool 协议可切 `auto`/`pseudo`/`native`，切换后网关转发给上游的 payload 形状随之变化 | `auto` 时上游收到 `tools`；`pseudo` 时无 `tools` 且 messages 含 `Available tools`；切回 `auto` 恢复 | `tests/test_compat_pseudo_1129.py::test_toolproto_endpoint_switches_protocol`；`webai2api/admin_api.py:431`、`webai2api/providers.py:132-169` | `tool_proto_switch_changes_upstream_payload` |

---

## 3. 会话指纹与粘性

| ID | 行为（一句话） | 可观测断言 | 来源 | Rust 测试名建议 |
|---|---|---|---|---|
| GW-044 | 会话指纹 = SHA-256(`[key_id, model, 首条 user 文本, 首条 assistant 文本]`) 前 32 个 hex 字符 | 同 Key 同模型同首条 user 得到同一字符串；Key 或模型变化则不同 | `tests/test_gateway_conv_key.py::test_conv_key_differs_on_tool_call_round`；`webai2api/gateway.py:361-421` | `conv_key_deterministic_composition` |
| GW-045 | 指纹跳过所有 `system` 与 `tool` 消息 | 在两轮请求里插入不同的 system 噪声，`ignore_assistant` 变体键仍等于首轮键 | `tests/test_gateway_sticky_next_round.py::test_ignore_assistant_variant_matches_round1_key`；`webai2api/gateway.py:379-381` | `conv_key_skips_system_and_tool_messages` |
| GW-046 | 首条 assistant 若带 `tool_calls`，指纹计入工具名与参数摘要，防止工具轮与首轮同键 | 首轮 vs 工具轮的精确键不同 | `tests/test_gateway_conv_key.py::test_conv_key_differs_on_tool_call_round`；`webai2api/gateway.py:382-409` | `conv_key_differs_on_tool_call_round` |
| GW-047 | 工具参数先 `json.loads` 再规范化序列化（键序、空白免疫），取 SHA-1 前 12 位；解析失败退回原文字符串 | 参数内容不同 → 键不同；同一参数不同空白/键序 → 键相同 | `tests/test_nightfix_1101.py::test_conv_key_tool_signature_includes_arguments`；`webai2api/gateway.py:389-401` | `conv_key_tool_args_normalized_digest` |
| GW-048 | 同一工具轮内，`tool` 消息内容变化不改变指纹 | 两条只有 tool 结果文本不同的请求，精确键相等 | `tests/test_gateway_conv_key.py::test_conv_key_stable_within_same_round`；`webai2api/gateway.py:379-381` | `conv_key_stable_within_tool_round` |
| GW-049 | `ignore_assistant=True` 的变体键等于「首轮无 assistant」的自然键 | 第 1 轮自然键 == 第 2 轮变体键 | `tests/test_gateway_sticky_next_round.py::test_ignore_assistant_variant_matches_round1_key`；`webai2api/gateway.py:361-371` | `conv_key_variant_matches_round_one` |
| GW-050 | 工具轮回传时，变体键也忽略 `tool_calls`，故可命中首轮粘性；精确键仍区分工具轮 | 变体键 == 首轮键，且精确键 != 首轮键 | `tests/test_gateway_sticky_next_round.py::test_tool_call_round_variant_matches_round1_key`；`webai2api/gateway.py:385-409` | `conv_key_variant_ignores_tool_calls` |
| GW-051 | 精确键未命中时回退查 `ignore_assistant` 变体键，跨过第 1→2 轮过渡 | 第 1 轮存 A 号；第 2 轮精确 miss、变体命中 A 号；重设后第 3 轮精确命中 | `tests/test_gateway_sticky_next_round.py::test_sticky_fallback_bridges_round_transition`；`webai2api/gateway.py:537-549` | `sticky_fallback_bridges_round_transition` |
| GW-052 | 不同首条 user 的会话变体键互不命中 | 会话 A 的粘性不会让会话 B 的变体查询返回 A 号 | `tests/test_gateway_sticky_next_round.py::test_fallback_does_not_cross_keys`；`webai2api/gateway.py:418-421` | `sticky_variant_does_not_cross_sessions` |
| GW-053 | 非流式成功后把当前账号写入该指纹的粘性表 | 第 2 轮同会话请求由同一账号服务 | `tests/test_gateway_sticky_failover_e2e.py::test_failover_round2_sticks_to_survivor`；`webai2api/gateway.py:632-636` | `sticky_written_on_success` |
| GW-054 | 换号救回请求后粘性指向幸存账号，下一轮不再尝试死号 | 第 1 轮死号调用 1 次→活号；第 2 轮死号调用仍为 1，活号累计 2 | `tests/test_gateway_sticky_failover_e2e.py::test_failover_round2_sticks_to_survivor`；`webai2api/gateway.py:1074-1076` | `sticky_sticks_to_survivor_after_failover` |
| GW-055 | 粘性条目 TTL 为 6 小时，读取时过期即删除 | 写入后把时间戳推回 6 小时前，`_sticky_get` 返回空且条目消失 | 无覆盖 · `webai2api/gateway.py:335,424-436` | `sticky_entries_expire_after_six_hours` |
| GW-056 | 粘性表上限 2000 条，超出按 LRU 淘汰最旧条目 | 写入 2001 条后长度仍为 2000，最早写入的键查不到 | 无覆盖 · `webai2api/gateway.py:334,439-446` | `sticky_table_lru_cap_2000` |
| GW-057 | 指纹截断：首条 user 取前 2000 字符，首条 assistant 取前 500 字符 | 两条请求仅在 2000 字符之后不同 → 同键；assistant 500 字符之后不同 → 同键 | 无覆盖 · `webai2api/gateway.py:412-415` | `conv_key_truncates_user_and_assistant` |
| GW-058 | 指定 `x-account-id` 时不读取也不写入粘性 | 连续两轮显式点名不同账号，第二轮按点名账号执行，粘性不影响结果 | 无覆盖 · `webai2api/gateway.py:538-539,550-553` | `sticky_bypassed_when_account_id_explicit` |
| GW-059 | 粘性只作为 `pick` 的 `prefer`，不排除其他账号；被粘账号不可用时仍可换号 | 被粘账号被排除/冷却时请求仍成功，落到其他账号 | 无覆盖 · `webai2api/gateway.py:554-556`、`webai2api/providers.py:400-410` | `sticky_is_preference_not_hard_binding` |

---

## 4. SSE 与错误重试

| ID | 行为（一句话） | 可观测断言 | 来源 | Rust 测试名建议 |
|---|---|---|---|---|
| GW-060 | 流式只有收到含 `content`/`reasoning_content`/`tool_calls`/`finish_reason` 的块才算上游成功；空 role 块继续等待 | 首块为 `delta.role=="assistant", content==""`、次块有正文时，`/v1/messages` 返回 200 而非 502 | `tests/test_anthropic_api.py::test_e2e_messages_stream_event_skeleton`；`webai2api/gateway.py:1160-1194,1217-1251` | `stream_waits_for_first_payload_chunk` |
| GW-061 | 一个 chunk 内挤多条 `data:` 事件时全部拆出，逐条解析 | `_split_sse_events` 对含 3 条事件的 chunk 返回长度 3；其中含 tool_calls 时 `_chunk_has_payload` 为 True | `tests/test_sse_split.py::test_split_multi_event_chunk`；`webai2api/gateway.py:1123-1142` | `split_multi_event_chunk` |
| GW-062 | 多行 `data:` 按 SSE 规范拼回同一条事件；空行被丢弃 | 连续两行 `data:` 得两条事件，无空字符串 | `tests/test_sse_split.py::test_split_multiline_data`；`webai2api/gateway.py:1133-1141` | `split_multiline_data_events` |
| GW-063 | SSE 注释心跳行（`: keepalive`）不算「有内容」 | `_chunk_has_payload(": keepalive\n\n")` 与 `_event_has_payload` 均为 False | `tests/test_gwfix3_1102.py::test_gateway_tolerates_keepalive_lines`；`webai2api/gateway.py:1166-1176` | `keepalive_is_not_payload` |
| GW-064 | 取首块阶段遇到带内 `{"error": ...}` 块直接抛错，进入换号链而非当作成功 | 死号首块即 error 块 → 活号完成整条流，响应体不含 `Authorization Failed`，死号只被调用 1 次 | `tests/test_gateway_sticky_failover_e2e.py::test_inband_error_stream_fails_over`；`webai2api/gateway.py:1197-1214,1241-1243` | `inband_error_triggers_failover_before_prefix` |
| GW-065 | 换号重试前显式 `close()` 被放弃的上游生成器 | 生成器 `finally` 在 `_stream_with_retry` 返回前执行（closed == [True]） | `tests/test_gwfix_1102.py::test_stream_retry_closes_abandoned_generator`；`webai2api/gateway.py:1078-1087` | `stream_retry_closes_abandoned_generator` |
| GW-066 | 流式全部账号失败 → 502 + 真实原因，绝不是 500 | 状态 502，`error.type == "upstream_error"`，账号只被调用 1 次（单号） | `tests/test_nightfix_1101.py::test_stream_all_accounts_fail_returns_502_not_500`；`webai2api/gateway.py:737-761` | `stream_all_fail_returns_502` |
| GW-067 | 代码级异常（TypeError/KeyError 等）→ 不换号、不冷却任何账号、500 透出真实异常 | 第一号被调用 1 次、备用号 0 次；两号 `mark_bad` 均 0 次；message 含「网关内部错误」 | `tests/test_nightfix_1101.py::test_internal_error_breaks_fast_without_freezing_accounts`；`webai2api/gateway.py:219-239,301-314,646-654` | `internal_error_fails_fast_without_cooldown` |
| GW-068 | auth 类失败不短路：排除死号换下一个账号，本次请求救回 | 死号 1 次、活号 1 次，响应 200 且正文来自活号；流式与非流式都如此 | `tests/test_gateway_auth_failover.py::test_nonstream_auth_failover_to_healthy_account`、`tests/test_gateway_auth_failover.py::test_stream_auth_failover_to_healthy_account`；`webai2api/gateway.py:649-657,1096-1102` | `auth_failure_fails_over_to_next_account` |
| GW-069 | 非流式池里只有死号时快速失败，不原地空转 | 状态 502，死号仅被调用 1 次 | `tests/test_gateway_auth_failover.py::test_single_dead_account_still_fails_fast`；`webai2api/gateway.py:659-666,673-687` | `single_dead_account_fails_fast` |
| GW-070 | 内容审核类失败不换号，直接按上游错误返回 | 首个账号返回 content 类错误后，第二账号调用次数为 0，响应非 200 | 无覆盖 · `webai2api/gateway.py:646-654`（`kind == "content"` 分支） | `content_moderation_error_does_not_failover` |
| GW-071 | 非流式换号链在「没有下一个账号」时只对 `network`/`server` 原地退避重试（`2^attempt` 封顶 8s），其余分类立即失败 | `rate`/`auth`/`banned`/`unknown` 无备用号时总调用次数为 1；`network` 时按 1s、2s、4s… 重试 | 无覆盖 · `webai2api/gateway.py:659-666` | `nonstream_retry_only_network_and_server` |
| GW-072 | 流式换号链在无备用号时对 `network`/`server`/`unknown` 原地退避重试，其余分类立即失败 | `unknown` 分类会重试；`auth`/`rate` 不会原地重试 | 无覆盖 · `webai2api/gateway.py:1103-1109` | `stream_retry_unknown_is_retryable` |
| GW-073 | 前缀已下发后上游再出错误块 → 下发 `data: {"error":...}` 与 `data: [DONE]`，记账 `status=error:upstream_stream`、`error_code` 为错误消息前 120 字 | 客户端收到 error 帧后收到 `[DONE]`；`usage_log.error_code` 等于该消息前缀 | 无覆盖 · `webai2api/gateway.py:805-813,834-841,885-886` | `midstream_error_frame_then_done` |
| GW-074 | 客户端断开（`CancelledError` 或 `GeneratorExit`）→ 置 `cancelled` 通知生产线程停止拉流，记账 `status=cancelled`，因任务已取消改用后台线程落库 | 断开后上游生成器被 `close()`；`usage_log` 出现 `status=cancelled`、`error_code=cancelled` 的一行 | 无覆盖 · `webai2api/gateway.py:865-873,893-895,907-911` | `client_disconnect_marks_cancelled_and_logs` |
| GW-075 | 取消/断流时 completion 估算把 `reasoning_content` 计入 | 纯思考文本估算出的 completion 等于 `_estimate_tokens(文本)` 且大于 0 | `tests/test_usage_estimate.py::test_estimate_completion_counts_reasoning_text`；`webai2api/gateway.py:179-190,850-863` | `cancelled_estimate_counts_reasoning` |
| GW-076 | `first_token_ms`（ttft）从选号完成起算，`latency_ms` 从请求入口起算 | `usage_log.first_token_ms` 只在流式成功行出现，且小于等于 `latency_ms` | 无覆盖 · `webai2api/gateway.py:723-736,897-905` | `stream_usage_records_ttft_separately` |
| GW-077 | 流式 `finish_reason=="stop"` 且正文/思考零字节 → `error_code="empty_response"`；`finish_reason=="tool_calls"` 不算空 | 空正文 stop 流记账 `empty_response`；tool_calls 结束的流 `error_code` 为空 | 无覆盖 · `webai2api/gateway.py:882-892` | `stream_empty_answer_logged_as_empty_response` |
| GW-078 | 上游 SSE 行按原顺序逐条转发，客户端收到全部内容片段 | 客户端响应文本同时包含上游各片段（如 `B` 与 `答`） | `tests/test_gateway_auth_failover.py::test_stream_auth_failover_to_healthy_account`；`webai2api/gateway.py:814-864,918` | `stream_forwards_upstream_frames_in_order` |
| GW-079 | 上游异常按关键词翻译成中文可读的 401/403/429/504/503/402/400/502 | `timeout` → 504；余额/额度 → 402；connection/ssl → 503；审核 → 400；其余 → 502 | 无覆盖 · `webai2api/gateway.py:128-155` | `friendly_error_mapping` |
| GW-080 | `/v1/messages` 缺 Key 或 Key 无效 → 401 Anthropic 错误体 | 状态 401，`type=="error"`，`error.type=="authentication_error"` | `tests/test_anthropic_api.py::test_e2e_messages_bad_key_anthropic_error`；`webai2api/gateway.py:940-944` | `messages_missing_key_returns_anthropic_401` |
| GW-081 | `/v1/messages` 非流式把 OpenAI 响应翻译为 Anthropic message | `type=="message"`、`role=="assistant"`、`content==[{"type":"text","text":"你好呀"}]`、`stop_reason=="end_turn"` | `tests/test_anthropic_api.py::test_e2e_messages_nonstream`；`webai2api/gateway.py:1021-1023` | `messages_nonstream_translation` |
| GW-082 | `/v1/messages` 流式事件骨架为 `message_start` → `content_block_delta` → `message_delta` → `message_stop` | 事件类型序列首为 `message_start`，末两个为 `message_delta`、`message_stop` | `tests/test_anthropic_api.py::test_e2e_messages_stream_event_skeleton`；`webai2api/gateway.py:1026-1052` | `messages_stream_event_skeleton` |
| GW-083 | 上游 tool_calls 增量 → Anthropic `tool_use` 块 + `input_json_delta`，`stop_reason=="tool_use"`；回填 `tool_result` 的下一轮可继续 | `content_block_start.content_block.type=="tool_use"`、name 正确；拼接的 `partial_json` 等于完整参数；下一轮非流式返回 `type=="message"` | `tests/test_anthropic_api.py::test_e2e_messages_stream_tool_use_roundtrip`；`webai2api/gateway.py:1026-1040` | `messages_tool_use_roundtrip` |
| GW-084 | 客户端自带 system 时不得再插占位 system（Kimi/Qwen 只取第一条 system） | 捕获的 payload 中 `role=="system"` 的消息恰好 1 条，内容等于客户端原文 | `tests/test_anthropic_api.py::test_e2e_client_system_not_shadowed_by_placeholder`；`webai2api/gateway.py:977-992` | `messages_client_system_not_shadowed` |
| GW-085 | 客户端无 system 时补占位 system 作为工具注入落点 | 捕获的 payload 第 0 条为 `role=="system"`，内容含 `webai2api` | `tests/test_anthropic_api.py::test_e2e_no_system_gets_placeholder`；`webai2api/gateway.py:985-992` | `messages_placeholder_system_when_absent` |
| GW-086 | `/v1/messages` 把上游 429/403 映射为 Anthropic `rate_limit_error`/`permission_error`，`upstream_error` 映射为 `api_error` | 429 → `error.type=="rate_limit_error"`；403 → `permission_error`；502 → `api_error` | 无覆盖 · `webai2api/gateway.py:999-1019` | `messages_error_status_mapping` |
| GW-087 | `/v1/messages` 的 413 体积检查在 Key 存在性检查之后、读 body 之前执行 | 带任意非空 Key 的超大 body → 413 且不解析 JSON；完全缺 Key 时仍先返回 401 | 无覆盖 · `webai2api/gateway.py:946-958` | `messages_rejects_oversized_body_before_parse` |
| GW-088 | `/v1/messages` 请求体非对象或缺 `messages` → 400 Anthropic 错误 | 状态 400，`error.type=="invalid_request_error"` | 无覆盖 · `webai2api/gateway.py:960-971` | `messages_rejects_missing_messages` |
| GW-089 | 翻译器收到上游 `{"error":...}` 对象 → 输出 `event: error`，随后 `finish()` 不再补事件 | 事件流含 `event: error` 且 message 原文出现；`tr.finish() == []` | `tests/test_anthropic_api.py::test_stream_error_event`；`webai2api/anthropic_adapter.py:415-480` | `anthropic_translator_emits_error_event` |
| GW-090 | 零内容流结束时仍补 `content_block_start`/`content_block_stop` 与 `message_stop`，且顺序正确 | 输出含 `content_block_start` 与 `message_stop`，前者下标小于后者 | `tests/test_gwfix_1102.py::test_anthropic_empty_stream_emits_text_block`；`webai2api/anthropic_adapter.py:481-529` | `anthropic_empty_stream_emits_text_block` |
| GW-091 | 客户端断开外层 Anthropic 流时显式 `aclose()` 内层 OpenAI 流 | 断开后内层生成器关闭，用量记账不被 GC 延迟 | 无覆盖 · `webai2api/gateway.py:1041-1050` | `anthropic_stream_closes_inner_on_disconnect` |
| GW-092 | Anthropic 错误类型白名单：未知/内部类型收敛为 `api_error` | `normalize_error_type("internal_error")=="api_error"`、`""=="api_error"`；六种合法类型原样返回 | `tests/test_gwfix_1102.py::test_anthropic_error_type_whitelist`；`webai2api/anthropic_adapter.py:274-283` | `normalize_error_type_whitelist` |
| GW-093 | 上游并行 `tool_calls`（多个 index）翻译为多个 Anthropic `tool_use` 块，参数增量按块分流 | 两个并行调用产生两个 `content_block_start`，各自 `partial_json` 完整 | `tests/test_anthropic_nightfix_1101.py::test_parallel_tool_use_two_blocks`；`webai2api/anthropic_adapter.py:355-407` | `anthropic_parallel_tool_use_blocks` |

---

## 5. 运行记录（真实命令与输出，截断至 20 行内）

**命令 1**：核心网关用例
```bash
.venv-p0/Scripts/python.exe -m pytest tests/test_gateway_auth_failover.py \
  tests/test_gateway_conv_key.py tests/test_gateway_sticky_failover_e2e.py \
  tests/test_gateway_sticky_next_round.py tests/test_sse_split.py -q
```
```
.................                                                        [100%]
=============================== warnings summary ===============================
.venv-p0\Lib\site-packages\fastapi\testclient.py:1
  .\.venv-p0\Lib\site-packages\fastapi\testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient as TestClient  # noqa

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
17 passed, 1 warning in 0.79s
```

**命令 2**：网关修复批次 + 平台开关/目录/headless
```bash
.venv-p0/Scripts/python.exe -m pytest tests/test_gwfix_1102.py tests/test_gwfix2_1102.py \
  tests/test_gwfix3_1102.py tests/test_provider_toggle_1129.py \
  tests/test_model_catalog_healthy_1203.py tests/test_headless_mode.py -q
```
```
.............................................................            [100%]
=============================== warnings summary ===============================
.venv-p0\Lib\site-packages\fastapi\testclient.py:1
  .\.venv-p0\Lib\site-packages\fastapi\testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient as TestClient  # noqa

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
61 passed, 1 warning in 17.90s
```

**命令 3**：Anthropic / admin opencode / compat
```bash
.venv-p0/Scripts/python.exe -m pytest tests/test_anthropic_api.py \
  tests/test_anthropic_nightfix_1101.py tests/test_admin_opencode_api.py \
  tests/test_compat_pseudo_1129.py tests/test_openai_compat.py -q
```
```
.......................................................................  [100%]
=============================== warnings summary ===============================
.venv-p0\Lib\site-packages\fastapi\testclient.py:1
  .\.venv-p0\Lib\site-packages\fastapi\testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient as TestClient  # noqa

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
71 passed, 1 warning in 8.53s
```

**命令 4**：`test_nightfix_1101.py` 中的网关子集
```bash
.venv-p0/Scripts/python.exe -m pytest tests/test_nightfix_1101.py -q \
  -k "classify or all_accounts_fail or internal_error_breaks or conv_key_tool_signature"
```
```
....                                                                     [100%]
=============================== warnings summary ===============================
.venv-p0\Lib\site-packages\fastapi\testclient.py:1
  .\.venv-p0\Lib\site-packages\fastapi\testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient as TestClient  # noqa

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
4 passed, 19 deselected, 1 warning in 0.50s
```

**命令 5**：`test_usage_estimate.py` / `test_reasoning_variants.py` / `test_rate_cooldown_decay.py`
```bash
.venv-p0/Scripts/python.exe -m pytest tests/test_usage_estimate.py \
  tests/test_reasoning_variants.py tests/test_rate_cooldown_decay.py -q
```
```
..............                                                           [100%]
14 passed in 0.34s
```

**未运行**：全量 `pytest tests/`（仓库约 100 个测试文件、部分会监听本地端口）。
本清单只对第 1–4 节引用的文件做了实跑；未引用的用例（deepseek/glm/kimi/qwen 适配器、
面板 UI、录制回放等）不在本清单范围，其通过与否未验证。

---

## 6. 移植时必须保住的 5 条硬语义（不在上表重复，但容易被“简化”掉）

1. **auth 失败不能 break**：多账号池里各号凭证独立，撞死号要排除换下一个；
   连续两次 auth 失败才自动停用（`webai2api/gateway.py:649-657`、
   `webai2api/providers.py:422-434`）。测试：`tests/test_gateway_auth_failover.py:147-186`。
2. **code-level 异常不能冷却账号**：`NameError`/`TypeError`/`KeyError` 等换号照样复现，
   冷却只会把池子冻住（`webai2api/gateway.py:219-239,301-314`）。测试：
   `tests/test_nightfix_1101.py:535-552`。
3. **粘性键必须带 assistant 变体回退**：首轮到第二轮键必变，不回退就会每轮换号、
   适配器会话缓存全 miss（`webai2api/gateway.py:537-549`）。测试：
   `tests/test_gateway_sticky_next_round.py:81-107`。
4. **流式首块必须“有内容”才算成功**：空 role 块、`: keepalive` 都不算；带内 error 块
   要抛出去走换号（`webai2api/gateway.py:1160-1194,1217-1251`）。测试：
   `tests/test_gateway_sticky_failover_e2e.py:163-184`。
5. **记账失败不能改响应**：`touch_key`/`log_usage` 抛异常时，已成功的对话仍是 200
   （`webai2api/gateway.py:611-616,703-716`）。测试：`tests/test_gwfix_1102.py:187-219`。

---

## 7. 无测试覆盖的行为（读源码找出，逐条给 文件:行）

> 以下 37 条即第 1–4 节来源列标 `无覆盖` 的行；每条都能在源码定位到分支，
> 但 `grep -rn` 在 `tests/` 中找不到任何断言该分支结果的用例。Rust 移植时
> 这些行为只能靠本清单的断言描述重建，不能靠“照测试抄”。

| ID | 行为 | 源码位置 |
|---|---|---|
| GW-003 | 无 Bearer 时 `x-api-key`/`api-key` 回退鉴权（`/v1/chat/completions`） | `webai2api/gateway.py:66-69` |
| GW-004 | `_clean_key` 剥引号/重复 Bearer/空白（最多 3 轮） | `webai2api/gateway.py:50-59` |
| GW-006 | `/v1/chat/completions` 缺失/无效 Key → 401 | `webai2api/gateway.py:487-500` |
| GW-007 | Key `enabled=0` → 403 permission_error | `webai2api/gateway.py:501-502` |
| GW-008 | Key `models` 白名单外的模型 → 403 | `webai2api/gateway.py:528-530` |
| GW-009 | `x-account-id` 不在 Key `accounts` 白名单 → 403 | `webai2api/gateway.py:533-535` |
| GW-010 | `accounts` 空集合 = 不限账号（任意 `x-account-id` 不 403） | `webai2api/gateway.py:97-103,533-535` |
| GW-012 | 非法 JSON → 400「请求体不是合法 JSON」 | `webai2api/gateway.py:513-516` |
| GW-013 | JSON 非对象 → 400「请求体格式错误」 | `webai2api/gateway.py:517-518` |
| GW-014 | 缺 `messages` → 400 | `webai2api/gateway.py:519-520` |
| GW-015 | payload 注入 `_wapi_key_id` 且不转发上游 | `webai2api/gateway.py:525-526` |
| GW-019 | 全失败路径写 `usage_log`（`error:<类名>`、`_err_code`） | `webai2api/gateway.py:673-687` |
| GW-022 | 缺 `model` 回退 `DEFAULT_MODEL` | `webai2api/gateway.py:523` |
| GW-028 | 全账号冷却 → 429 带等待时间提示 | `webai2api/gateway.py:573-586` |
| GW-029 | 账号全过期/停用 → 401 重新登录提示 | `webai2api/gateway.py:587-603` |
| GW-030 | 无可用账号 → 503（两种文案） | `webai2api/gateway.py:604-609` |
| GW-031 | 选号异常 → 500 internal_error | `webai2api/gateway.py:558-560` |
| GW-034 | 全平台停用时目录返回空而非静态 `MODELS` | `webai2api/providers.py:365-367` |
| GW-037 | 非流式空回答记账 `empty_response` | `webai2api/gateway.py:697-712` |
| GW-038 | `MAX_ACCOUNT_TRIES = 5` 的总尝试上限（同号网络错误连续 5 次 → 503，探针 H4 `[503, 5]`） | `webai2api/gateway.py:449,630-672,1067-1121` |
| GW-055 | 粘性 TTL 6 小时、读取即删过期项 | `webai2api/gateway.py:335,424-436` |
| GW-056 | 粘性表 LRU 上限 2000 | `webai2api/gateway.py:334,439-446` |
| GW-057 | 指纹截断 user 2000 / assistant 500 字符 | `webai2api/gateway.py:412-415` |
| GW-058 | `x-account-id` 指定时绕过粘性读写 | `webai2api/gateway.py:538-539,550-553` |
| GW-059 | 粘性仅作 `prefer`，不当硬绑定 | `webai2api/gateway.py:554-556`、`webai2api/providers.py:400-410` |
| GW-070 | content 类失败直接 break，不换号 | `webai2api/gateway.py:646-654` |
| GW-071 | 非流式仅 `network`/`server` 原地退避重试 | `webai2api/gateway.py:659-666` |
| GW-072 | 流式 `unknown` 也可原地重试 | `webai2api/gateway.py:1103-1109` |
| GW-073 | 前缀后错误块 → error 帧 + `[DONE]` + `upstream_stream` | `webai2api/gateway.py:805-813,834-841,885-886` |
| GW-074 | 客户端断开 → `cancelled` + 后台线程落库 | `webai2api/gateway.py:865-873,893-895,907-911` |
| GW-076 | `first_token_ms` 与 `latency_ms` 分开计时 | `webai2api/gateway.py:723-736,897-905` |
| GW-077 | 流式空回答（`stop` 且零字节）记 `empty_response` | `webai2api/gateway.py:882-892` |
| GW-079 | 上游异常 → 401/403/429/504/503/402/400/502 中文映射 | `webai2api/gateway.py:128-155` |
| GW-086 | `/v1/messages` 429/403/upstream → Anthropic 错误类型 | `webai2api/gateway.py:999-1019` |
| GW-087 | `/v1/messages` 413 先于读 body | `webai2api/gateway.py:946-958` |
| GW-088 | `/v1/messages` 缺 `messages` → 400 | `webai2api/gateway.py:960-971` |
| GW-091 | Anthropic 流断开时 `aclose()` 内层流 | `webai2api/gateway.py:1041-1050` |

补充（不计入上表 37 条）：`_fresh_router()` 每次 `build_app` 新建 router
（`webai2api/gateway.py:43-47`）是为了避免模块级单例闭包捕获旧 registry
（测试/热重载下的 pick 泄漏）。该行为无直接测试断言；`tests/test_admin_opencode_api.py:57-59`
只对 admin router 的同类问题写了注释，网关侧没有对应回归。Rust 侧若每个
`AppState` 自带 router 表，这条自然消失，但**同进程多实例共享 router** 的旧坑必须避免。

---

