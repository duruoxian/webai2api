# P0 快照层：已知缺陷 xfail 清单（P3 后升级记录）

本目录最初只**记录现状**：每条缺陷用 `pytest.mark.xfail(strict=True)` 冻结。
缺陷被修好后按「目标阶段」把快照升级为**正常契约断言**（见 `test_known_defects.py`
与 `tests/test_p3_governance.py`），并在此表保留升级状态——不静默删除。

基线（2026-12-20，`.venv-p0`，HEAD `9251ec2`）：`pytest -q` = **1008 passed**。
本清单仍保留 5 条缺陷记录；**#1/#2/#3/#4/#5 均已修复并升级为契约断言，
当前活跃 xfail 为 0 条**。阶段退出时按活跃标记计数。

| # | 缺陷 | 快照用例 | 目标阶段 | 升级为契约断言的条件 |
|---|---|---|---|---|
| 1 | `GenericPseudoClient` 全分支不发 `[DONE]`（`transport.py:204-238`） | `test_01_pseudo_client_has_no_done` | P3 | **已修复（P3）→ 已升级为契约断言**：`GenericPseudoClient.stream_chat_completion` 收尾读取 `wire.PSEUDO_PROFILE.emit_done`（默认 `False` → 适配器三分支不自发 DONE；改 `True` → 适配器补一条，网关不再追加），正常 EOF 由网关按 A10-prime 补**恰好 1 条** `data: [DONE]`、无重复（文本与 tool_calls 两分支；`tests/snapshot/test_known_defects.py::test_01_pseudo_client_has_no_done` + `tests/test_p3_governance.py`） |
| 2 | Kimi/Qwen 工具轮把思考顶成正文（调用方未传 `allow_promote=False`，`adapters/qwen/client.py:1278-1280`、`adapters/kimi/client.py:1313-1318`） | `test_02_tool_turn_promotes_reasoning`（已改名 `test_02_tool_turn_does_not_promote_reasoning`） | P3 | **已修复（P3）→ 已升级为契约断言**：Kimi/Qwen 非流式传 `allow_promote=not tools`、流式传 `promote_empty=not tools`（对齐 chatglm:1773），断言工具轮思考留在 `reasoning_content` 不进正文、无工具纯聊天仍兜底（`tests/snapshot/test_known_defects.py` + `tests/test_p3_governance.py`） |
| 3 | 刷新模型会删改已有前缀（`models_config.py`） | `test_03_register_provider_preserves_user_prefixes` | P2 | 已修复（P2）→ 已升级为契约断言；断言用户前缀只增不删 |
| 4 | Kimi/Qwen token 续期只写内存（`kimi/client.py:633-637`、`qwen/client.py:511-515`） | `test_04_token_refresh_memory_only`（已改名 `test_04_token_refresh_persists_to_store`） | P3 | **已修复（P3）→ 已升级为契约断言**：续期后写回 store（显式注入 `store=`/`on_token_refresh=` 或 `model_discovery` 绑定 Store），重建配置模拟重启仍拿新 token、不回退旧 token（`tests/snapshot/test_known_defects.py` + `tests/test_p3_governance.py`） |
| 5 | DeepSeek 池只比 `updated_at`、`refresh` 不 dispose（`adapters/deepseek/pool.py:188-207`、`:212-216`） | `test_05_deepseek_pool_stale_and_leak` | P3 | **已修复（P3）→ 已升级为契约断言**：`_sync` 三元比较 `updated_at` + `health` + `auth_token`（任一变化重建并 dispose 旧 client）；`refresh()` 先 `dispose_client` 再 clear；封禁长冷却与限流计数保留（`test_05_deepseek_pool_stale_and_leak` + `tests/test_p3_governance.py`） |

## 说明

- 用例 1 原为行为级快照；升级后验证两层：①适配器自身读取 `wire.PSEUDO_PROFILE.emit_done`
  （`transport._pseudo_emit_done`，默认 `False` → 不自行发 `[DONE]`；改为 `True` 时
  适配器补一条，测试同时断言经网关仍恰好 1 条，避免空转）；②经网关正常 EOF 后末尾
  恰好 1 条 `data: [DONE]`、无重复（A10-prime）。
- 用例 2/4/5 原为源码级快照；升级后全部改为**行为级契约断言**（不再 grep 源码），
  并补充了 `tests/test_p3_governance.py` 覆盖边界分支。
- 用例 3 是契约断言：用临时 `models.json` 直接调 `register_provider`，断言显式用户前缀均保留。
- 任何一条从 xfail 变成 xpass，都必须在本文件表格里更新状态并同步变更日志，不许静默处理。
