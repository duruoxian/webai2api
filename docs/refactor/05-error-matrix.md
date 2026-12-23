# P4 网关错误目标矩阵

实现单源：`webai2api/errors.py::FAILURE_ORDER`。顺序即优先级；表中每行三元组
为 `(http_status, code, reason)`，测试 `tests/test_error_matrix.py` 逐行比对。
`01-contract.md` 保留为现网表征，不改写。

| # | 匹配入口 | http_status | code | reason | failover | cooldown_s | legacy_kind |
|---|---|---|---|---|---|---|---|
| 1 | 代码级异常 | 500 | upstream_error | internal_error | none | 不冷却 | internal |
| 2 | refresh_token / 40102 / token 已过期 / 重新登录 | 401 | upstream_error | upstream_auth | pool | 600 | auth |
| 3 | 401 / unauthorized / authentication / 40003 / invalid token / Authorization Failed / token expired / 登录 / 凭证 | 401 | upstream_error | upstream_auth | pool | 600 | auth |
| 4 | UpstreamChallenge / 验证码 / captcha / 人机 | 403 | upstream_error | challenge_required | pool | 30 | unknown |
| 5 | 403 / forbidden / risk / 风控 / verify | 403 | upstream_error | challenge_required | pool | 30 | unknown |
| 6 | 429 / rate limit / too many / 限流 / 频繁 | 429 | upstream_error | rate_limited | pool | 账号池指数 60→300 | rate |
| 7 | timeout / timed out / 超时 | 504 | upstream_error | upstream_timeout | pool_or_inplace | 30 | network |
| 8 | connection / connect / network / 网络 / unreachable / ssl / 握手 | 503 | upstream_error | upstream_network | pool_or_inplace | 30 | network |
| 9 | 余额 / quota / insufficient / 额度 | 402 | upstream_error | quota_exhausted | pool | 30 | unknown |
| 10 | content / sensitive / 审核 / 违规 | 400 | upstream_error | content_filtered | none | 0，mark_ok | content |
| 11 | 封号 / 封禁 / 被封 / 封停 / 账号已被限制 / banned / suspended | 502 | upstream_error | account_banned | pool | 账号池（DeepSeek 7 天，其余 300） | banned |
| 12 | 5[0-9][0-9] | 502 | upstream_error | upstream_server | pool_or_inplace | 30 | server |
| 13 | 兜底 | 502 | upstream_error | unknown_upstream | pool，流式另可原地重试 | 30 | unknown |

ASCII 数字入口使用非数字边界，避免把 140103 当 401。`challenge` 单词本身不匹配人机；
PoW challenge 失败若含 40003/invalid token 仍为 auth。新 `UpstreamChallenge` 可显式标识交互挑战。
所有公开异常文案使用静态安全模板；原始异常仅供本地诊断，不回客户端。

## 非上游出口

| 出口 | HTTP | code | X-Webai-Reason |
|---|---|---|---|
| Key 缺失/无效 | 401 | authentication_error | api_key_invalid |
| Key 禁用 | 403 | permission_error | key_forbidden |
| 模型越权 | 403 | permission_error | key_model_denied |
| 账号越权 | 403 | permission_error | key_account_denied |
| 请求过大 | 413 | request_too_large | request_too_large |
| 非 JSON/格式错误/缺 messages | 400 | invalid_request_error | invalid_request_error |
| 账号池异常 | 500 | internal_error | pool_error |
| 平台停用 | 503 | unavailable | provider_disabled |
| 全池冷却 | 429 | rate_limit_error | pool_cooling |
| 账号全部过期/停用 | 401 | authentication_error | account_unavailable |
| 暂无账号 | 503 | unavailable | no_account_available |

## 冻结偏差处置

- 取代 `01-contract.md` D5（第 681 行）：HTTP、旧分类兼容壳、冷却、换号策略都取同一张表。
  §5.5.6 明确改变的 `40003`/`Authorization Failed`/`invalid token` 从 502 统一为 401；
  captcha/验证码/人机从 502 改 403；challenge/quota 不再在流式原地重试，其余仍可换池内账号。
- 取代 D1（第 677 行）的载体歧义：**保留 SSE 无 code 的形状**，新增 `error.reason` 和
  `error.request_id`，不以 reason 顶替 REST 的 code；Anthropic SSE 原样带 reason/request_id。
- 两条 upstream_auth 401 保留各自原中文 message；Key 401 的 reason 为 api_key_invalid，
  上游 401 的 reason 为 upstream_auth，provider 全过期则为 account_unavailable。
- 非 200 JSON 不增加键，request-id 通过 `X-Request-Id` 回传，保住 golden 的 body 字节；
  未处理 500 是安全修正例外，返回通用 internal_error 与 request_id，不回异常类名或原文。
- 封禁+401 先命中 auth；403+429 先命中 challenge，但池内部仍保留已存在的限流/封禁保护。

## 终止与预算

OpenAI 只在正常 EOF 缺 DONE 时补一条；未终止异常追加安全 error+DONE；
已 DONE 后异常不追加、不 mark_bad，usage 为 error:post_done；带内 error 后不补；取消不补。
Anthropic error 后不闭合块、不发 message_delta/message_stop，finish 幂等。
终止计数只在内存 `_COUNTERS` 与 warning 日志中，读取入口 `/health.stream_terminal`。

模型跳转与账号重试共享 `AttemptBudget(MAX_ACCOUNT_TRIES=5)`；仅首字节前、同 provider、
非 degraded、Key 白名单内目标可选，点名账号不跳；auth/banned/content/internal/challenge/quota
不触发跳模型。usage 四列记录网关 client 调用数与重试原因（不含首发），requested model 不变。
