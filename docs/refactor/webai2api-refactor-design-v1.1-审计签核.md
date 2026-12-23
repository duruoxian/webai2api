# 《webai2api 重构设计书 v1.1》最终核销签核

**签核日期**：2026-12-20
**签核人**：主会话（未参与补丁撰写，独立核对）
**审计对象**：`<design-output>/webai2api-refactor-design-v1.1.md`（230,226 字节，1483 行）
**基线**：评审报告 `dwfrun-e678e992`（六路评审 + 8 项独立抽查）
**方式**：主会话直接读文件与仓库核对，未使用工作流子智能体（规避 magpie 子凭证过期与限流）

---

## 一、核销结论

**59/59 项全部关闭。** §12 补丁核销表机器核对无遗漏，正文抽查有完整可执行方案，三项决策已记录，待实测清单完整。

| 核对项 | 结果 | 证据 |
|---|---|---|
| §12 核销表项号完整性 | 59/59，缺失 0 | 脚本正则核对：唯一编号 59 个，c8-36 / m-12 / l-11，与脚本声明的 59 项完全一致 |
| 高严重度 24 条覆盖 | 全部覆盖 | 24 条 high 在第八章修改清单中均有对应项，无遗漏 |
| 中严重度 29 条覆盖 | 全部覆盖 | 17 条经第八章引用 + 12 条直接列项（m-07/08/14/16/17/20/22/23/24/25/26/28） |
| 低严重度 11 条覆盖 | 全部覆盖 | l-01…l-11 全部列入 |
| 被推翻项 R-1…R-6 | 已记录且不照改 | §12.2 逐条列原指控、复核结论、本版处理 |
| §0 三项决策 | 完整 | D1 复活桌面线（含 Linux/macOS，用户已确认）、D2 不允许方案 C 顶替元宝网页渠道（用户已确认）、D3 单活跃会话（保守默认，待需求方确认） |
| 待实测清单 | 完整 | §11.4 V1–V16，每条有测法、判据、失败降级 |

---

## 二、高风险域抽查（前序运行中修订未跑完的四个域）

这四个域在之前的工作流里因 `submit_result` 失败走过降级，本次重点核对正文是否真的写入。

### c8-03 SPI v2 的 Event→SSE 兼容层 — 关闭
正文 `:344`、`:585`、`:605`、`:607`、`:609` 有完整方案：
- `webai2api/adapters/wire.py::SseWriter` 为唯一写者，适配器只产 Event、网关只透传，消解「各分支写终止帧」与「禁止各分支拼帧」的矛盾
- `WireProfile{name, separators, ensure_ascii, chunk_extra, choice_extra, usage_choices, usage_with_finish, emit_done}` 逐 provider 定字节
- 逐家切换顺序 chatglm → kimi → qwen → deepseek，旧 `chunk()`/`_sse()` 闭包在切换成功的同一 PR 内删除，`stream_chat_completion` 保留到 0.3.0
- P3 新增 `wire.py` + `wire_mode` 开关（settings KV，缺省全 sse），池构造点（`adapters/base.py:255`、`adapters/deepseek/pool.py:201`）包装 client
- 线协议夹具层 `fixtures/wire/<provider>/<case>.ndjson`，逐帧对拍，冻结 `time.time`/`uuid.uuid4`
- 四家客户端行数依据：`deepseek_client.py` 3474 / `chatglm/client.py` 2101 / `kimi/client.py` 1620 / `qwen/client.py` 1583

### c8-35 适配器路径与 5 处行号修正 — 关闭
正文 `:164`、`:182`、`:217`、`:218`、`:224`、`:738`、`:975`、`:1409` 有修正：
- `chatglm/client.py:1769-1774`（`allow_promote=False`，原误写 713-725）
- `kimi/client.py:317-318`（兜底，原误写 309-312）
- `store.py:126-131`（迁移循环）与 `:455-474`（写入侧）分列，原混作 455-475
- `build-release.yml:6`（glob，`:5` 是 `tags:`）
- `tray.py:86-97`（`:86 def run_tray`、`:92-94 os.name != "nt"` 早退，原误写 85-95）
- `providers.mjs:102-132`（单一 provider 合并）
- 附录 A 断言 E-25/E-26/E-32 行号同步

### c8-09 state-only 登录接入选号链路 — 关闭
正文 `:631`、`:651`、`:849`、`:889`、`:895`、`:971`、`:1021` 有完整方案：
- `credential_mode.py` 新增，profile 模式以 `browser_profiles/<acc_id>` 目录存在 + `profile.login.ok` 作凭证判据
- `claim()`（`login.py:198-212`）、`is_pending()`（`:214-233`）、`pending()`（`:235-258`）、`account_ready()`（`adapters/base.py:25-30`）四处认领链路改造，6 处调用点自动继承
- 身份摘要只存加盐 HMAC 前 32 位（`identity_hmac_key`，首选 `platform/secrets`，过渡 `data/identity.key` 0600），原始昵称/邮箱/手机号不落库
- `store.merge_account_profile()` 事务内读-改-写，禁止用 `set_account_health(profile=...)` 整列覆盖（`store.py:343-351`）
- 非 Windows 上元宝账号不注册为可服务，请求落 `503 unavailable`（`gateway.py:600-609`），不新增错误码

### m-17 qwen3.8-max 质量降级 — 关闭
正文 `:525`、`:542`、`:555`、`:558`、`:573`、`:581`、`:1101`、`:1129`、`:1135`、`:1138`、`:1143`、`:1176` 有完整方案：
- `data/models.json` v2 新增 `quality`/`fallback_chains`/`fallback_policy`，`qwen3.8-max: degraded` + `reason=candidate_interleave_residual` + `review_by=2026-12-31`
- 规则 7–9：`degraded` 只影响缺省选择与链目标，**绝不静默替换用户点名请求**
- 明确写出证据冲突：`providers.py:37` 的「稳定性差」只是散文注释，且与根因修复同属提交 `9d0c8f7`（`UpstreamResponseFilter`，直连 `client.py:273-331`、中继 `qwen_relay.py:286-334`、用例 `tests/test_qwen_response_filter.py`），残余质量未复测
- 三处硬编码默认值（`admin_api.py:1333`、`adapters/qwen/config.py:23`/`:114`）与 registry `default_model("qwen")=qwen3.7-plus` 矛盾，P2 改从 registry 解析
- `scripts/quality_report.py` 只读 usage_log，判定阈值标【假设】，30 天基线校准后写死

---

## 三、追加核对

- **§0 决策记录**（`:35-43`）：D1/D2 标记为「用户已确认」，D3 标记为「需求方未确认，采用保守默认」，推翻影响逐条列到阶段与验收编号。
- **用户要求覆盖**：桌面端 Linux/macOS（`:10`、`:41`、`:114`、`:126`、`:252`）与元宝网页反代（`:10`、`:42`、`:112`、`:113`）均按用户明确要求写成覆盖旧拍板，未被「方案 C 官方 API」或「桌面线停更」旧结论带偏。
- **新增文件标注**：`wire.py`、`relay_host.py`、`profile_lock.py`、`platform_caps.py`、`credential_mode.py`、`quality_report.py` 六个路径在仓库中不存在，文档中均作为设计新增项出现，未伪装成现状。
- **工作声明**（`:1459`）：明确只做设计，未改代码、未装依赖、未构建、未测试、未发上游请求；本轮只读命令为 `cp`/`ls`/`wc -l`/`grep`/`sed`。

---

## 四、未覆盖（不得当成已通过）

- 未运行全量 pytest（104 个 `tests/test_*.py`）、`node --test`、golden 回放、PyInstaller，未启动任何服务。
- 元宝 SSE 字段、终止标记、会话 URL、`chatModelId`、限额未真机抓包；用户协议条款正文未取得（SPA）。
- macOS WKWebView / Linux WebKitGTK / pystray 后端 / CI runner 可用性未真机验证。
- 人日 37–59 是估算，无历史数据校准。
- D3（元宝 v1 单活跃会话）需需求方在 P3 开工前书面确认。

---

## 五、签核结论

**《webai2api 重构设计书 v1.1》可以作为最终完整版交付。** 59 项评审问题全部有对应方案并可定位到具体小节，四个高风险域经主会话独立核对确认正文完整，三项决策与待实测清单齐全。设计书本身不涉及代码实现，运行态验证按 §11.4 的 V1–V16 在进入实现阶段时逐项补齐。
