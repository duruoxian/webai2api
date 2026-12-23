# 元宝 Phase 0：离线脚手架，真实取证 blocked

**真实 R1–R4 Phase 0 取证仍未完成（需用户账号及逐路线证据）。** 本文记录的是早期离线脚手架阶段，不是当前源码清单：后续已把 Yuanbao web client、provider/model 注册和登录入口接入（见 `webai2api/adapters/yuanbao/web_client.py`、`plugin/src/providers.mjs:79-96,124`、`plugin/index.mjs:451-455`）。交接文档另记有最小真实请求结果；它不等于 R1–R4 的路线证据，不能据此宣称 Phase 0 完成或所有路线失败。插件登记/离线测试通过也不等于 GitHub release 或 build8 clean-install 已验证。

依据：设计书 `docs/refactor/webai2api-refactor-design-v1.1.md:781-1047`（§7）、`:1200`（P5）、`:1231-1233`（A14/A16）、`:1253`（Y-01…Y-10）。本目录只新增这份指定的说明，不生成伪造报告、build 指纹或真实 fixture。

## P0 初始脚手架范围（历史记录；不是当前源码清单）

以下各项描述 P0 文档建立时的离线脚手架约束。后续实现已超出该范围，尤其不能再据此说 Yuanbao 没有平台注册、模型或登录入口。

- P0 当时的 `webai2api/adapters/yuanbao/` 只接受显式注入 host 的 Event 适配器和显式客户端集合；当时没有平台注册、模型发现、自动建号、上游 URL、凭据导出、网络发送或状态文件读写。`YuanbaoConfig.enabled` 默认 `False`，唯一模型默认名为未验证占位 `yb-placeholder`。这些是历史阶段事实，不代表当前 adapter / plugin 状态。
- `YuanbaoClient.send(session, req, cancel=None)` 接收 `model`、纯文本 `prompt`、网关提供的 `_wapi_request_id`；会话 `conv_key` 由调用方提供，若请求另带 `_wapi_conv_key` 必须一致，不二次计算指纹。每账号共享非阻塞锁（跨同进程客户端实例），第二路抛文本以 `session_busy` 开头的 `SessionBusyError`，携带 409、`Retry-After: 1` 和安全冲突体，不排队、不重试、不换号。正常、异常、取消和生成器 `close()` 路径释放 reader 与锁；消费者弃流必须 `close()`。
- 模型唯一解析入口为运行时的 `models_config.internal_spec(model)`，使用设计 §7.7 的 `InternalSpec(id, chat_model_id, model_literal, support_functions: tuple)`。`id` 可以为空，但两个网页字段必须是非空字符串，函数集合必须为 tuple；解析器缺失、异常或形状不全一律 `ModelUnmapped`，不会用 `internal_id()` 回退/透传对外名，不内置任何猜测的站点模型 ID。
- P0 adapter 当时的候选事件映射为 `think/content → reasoning`、`text/msg → text`；兼容宿主五类中的 `reasoning/content`、`delta/content`；`meta` 和未知类型丢弃。`done`、`stopReason` 的出现和 reader 关闭收敛为单个 `transport.Event(type="finish")`；`stopReason` 不解释为控制指令或 finish 原因。该段描述的是 P0 Event 脚手架，不代表当前 Web 客户端的 EOF 行为：当前客户端只处理由 SSE 空行分隔符结束的完整事件；未终止的 `done` 帧在 EOF 时丢弃并抛 502 `upstream_incomplete`。回归覆盖有效 JSON 末行无换行、`done` 行缺空行分隔符，以及 `HTTPError.read()` 失败时关闭响应；均为本地 fake relay/mock，不代表真实上游观察。
- `AbortResult` 为冻结数据类，状态封闭为 `stopped / already_done / unknown_request / unsupported / timeout / error`。`abort(..., timeout_s=2.0)` 向注入 host 传剩余时限，host bridge 必须自行保证该时限；本轮没有真实 RPC 超时保证。成功停止确认按 request ID 幂等，终态墓碑 30 秒；未知请求不发停止。停止指令获接受不等于上游确停，`upstream_stopped` 不填 `True`，无实测时保持 `None`。
- `YuanbaoPool` 不冒充 `GenericClientPool` 的可服务池：现有通用池仍依赖 cookie/token 就绪判断和 OpenAI SSE 方法，不能拿 Event-only / profile-only 账号直接接网关。它只复用显式启用、显式 host_factory 创建的客户端，提供 `all_busy` 和关闭操作；P5-c/P3 后续接线前不可注册。
- `webai2api/yuanbao_relay.py` 只有入口委托：延迟导入 `.browser_session.BrowserSessionHost`，以 `kind="yuanbao"` 调 `run(acc_id)` / `stop_all()`。缺包抛 `RuntimeError("browser_session host not installed")` 并由入口向上传播；不复制宿主、不自行实现 HTTP、窗口或状态文件。
- 上述 Python host 方法是**待 P4.5 实际宿主对齐的调用面**。adapter 的注入 bridge 是 `send(body) -> 归一字典或 SSE 块迭代器`、可选 `abort(request_id, *, timeout_s) -> 停止结果`；不是声称真实 BrowserSessionHost 已实现这个 RPC 客户端。测试全部使用假 host。

P0 文档建立时未实现/未改动的项目包括：网关 HTTP 409 分类/不冷却/不换号、跨进程权威单活跃槽、120s conv_hold、conv_bindings 硬绑定、schema 2 磁盘索引、真实 state-only 登录和 profile 独占、真实鉴权/健康端点、Windows 浏览器驱动、注册表/UI/插件。后续已经有 Yuanbao driver、插件注册及 Web 客户端接入；本段只保留其余设计项的历史记录，不代表这些接入仍缺失。完整 §7.9 的其余部分仍需按代码和证据逐项核对，不声称已全部交付。

## 证据缺口（全部未验证）

| 编号 | 需要的真实证据 | 本轮状态 / 对应检查 |
|---|---|---|
| V2 | 自有账号下 R1–R4 的机制可用性与站点可用性、逐路线判定及 build 指纹 | **blocked**；P0-3/P0-4，无真实路线结果 |
| V3 | SSE 字段、终止标记、会话 URL、`chatModelId`、固定 `model` 字面量、限额 | **blocked**；P0-4/P0-6，当前插件已静态登记 `yb-hunyuan`、`yb-deepseek-v3`，但完整路线/模型事实未由本表所需的真实证据闭环，不能把登记值等同于站点验证 |
| V5 | WebView2 profile 重启后登录态保留，冷启动三次探针为真及 Cookie 文件 mtime | **blocked**；P0-1/P0-1b，未读取 Cookie 内容 |
| V6 | 隐藏窗口是否触发 challenge，以及正常频率下的稳定性 | **blocked**；真实账号观测，不能由假 SSE 推断 |

出处：设计书 `docs/refactor/webai2api-refactor-design-v1.1.md:1356-1360`。A14（真实渠道证据链）、A16（真实无 token 401）、Y-05（真机端到端）、Y-10（真实 `/health` 鉴权及白名单）本轮都不能过门；薄壳 fail-closed 测试不等于这些端点通过。其它 Y 项也未宣称通过。

## 六步 CLI（只输出计划）

```bash
.venv-p0/Scripts/python.exe -m scripts.yuanbao_spike.harness --help
.venv-p0/Scripts/python.exe -m scripts.yuanbao_spike.harness --step p0-1 --provider yuanbao --account YOUR_ACCOUNT_ID --show --out docs/refactor/yuanbao-spike/YOUR_RUN_ID
.venv-p0/Scripts/python.exe -m scripts.yuanbao_spike.harness --step p0-4 --provider yuanbao --account YOUR_ACCOUNT_ID --route R1 --show --out docs/refactor/yuanbao-spike/YOUR_RUN_ID
```

`YOUR_ACCOUNT_ID` 必须是用户本人已登录的账号行 ID，不能填 cookie/token。`YOUR_RUN_ID` 为后续真实采集时选择的运行标识，不代表本轮存在对应数据。

当前命令**无论是否带 `--show` 都不开窗口**，不读取账号或 profile，不导入 pywebview，不连接本机或上游 HTTP，也不创建 `--out` 目录或任何文件。默认打印六步；指定 `--step` 打印单组。P0-1b、P0-2a/b、P0-3a/b/c 是组内的计划检查名称，不是假装已经实现的可执行子步骤。

退出码：`--help` 为 **0**，非法参数为 **2**，打印计划为 **3（证据不足，仍 blocked）**。本脚手架没有“真实检查通过”的退出路径。

| 组 | 将执行的检查（当前只打印） | 计划产物 |
|---|---|---|
| p0-1 | 可见窗口手工登录；未登录负向基线；登录后三次真；新进程冷启动三次真与 Cookie mtime | `p0-1-login.md`、`p0-1b-coldstart.md` |
| p0-2 | input/send/assistant 各 ≥3 候选；驱动成功；生成中 stop 探针与 `observed_after_ms>0` | `p0-2-selectors.json` |
| p0-3 | R1 定位；R2 先 S1 后 S0，机制/站点分列；document-start 同时验证 tap 与 loading；六类传输探测 | `p0-3-inject.jsonl`、`p0-3-r1.json` |
| p0-4 | 每路线独立流；首正文/内容/终止判据；结束后 3000ms 静默；正文丢弃 0 | `p0-4-Rn.raw.jsonl`、`p0-4-Rn.normalized.json` |
| p0-5 | 停止前→动作→停止后；`before.frames>0`、无新帧、DOM 不增、延迟 ≤2000ms | `p0-5-Rn.stop.json` |
| p0-6 | 脱敏、页面 build 分层、检查器、两次回放 sha256 一致 | `p0-6-manifest.md`、`report.json`、脱敏 fixture 目录 |

`--out` 是**报告**目录：原始捕获计划落 `data/yuanbao_spike_raw/<out目录名>/`，脱敏 fixture 计划落 `fixtures/yuanbao/BUILD_ID_PENDING/`（真实 build 待采集再替换），不是将原始账号数据写进文档目录。当前 `fixtures/yuanbao/` 只有 `.gitkeep`，没有真实或伪造的抓包文件。真实采集后的原始目录需 Windows 当前用户独占 ACL，报告/fixture 必须经过脱敏才可入库。

## R1–R4 判定表（没有任何路线实测结论）

| 路线 | 采集/驱动点 | 通过所需证据 | 失败、降级与依赖 | 当前状态 |
|---|---|---|---|---|
| R1 | 站点自身发送函数：global-store / react-fiber / event-dispatch | 助手 DOM 节点/文本确实增长；`r1_strategy`；P0-4 流与终止证据 | 各定位法 30 分钟时间盒；不以 R2 的 tap 判 R1 生死 | 未执行 |
| R2 | 包装站点 fetch/XHR 等自身请求 | S1 或 S0 真捕获 POST，content-type 含 `text/event-stream` 且帧递增；S0 还需 loading 证据 | S1 先行；S0 A/B 不可得不单独判死 R2；排查 Worker/WS/SW 后再判；依赖可行的驱动 | 未执行 |
| R3 | 页面内自建 fetch | 用户授权会话下可行的请求形状及真实流；自持取消证据 | 不复刻签名/设备指纹；challenge 交用户处理；R2 不可用不自动判死 R3 | 未执行 |
| R4 | UI + DOM MutationObserver | 每锚点 ≥3 候选、drive_ok；文本/思考增量；停止按钮消失 / streaming=false / 3000ms 静默 | P0-2 的驱动/锚点失败会杀 R4；无 usage/message_id 或原生终止标记保证 | 未执行 |

统一判定计划：机制未安装成功不能写“站点不支持”；优先级 `R1 > R2 > R3 > R4`。P0-1 登录层失败停止全部；P0-4 失败只判当前路线；P0-5 无确认标 `stop_unsupported`，不得伪造上游已停；P0-6 脱敏/回放失败阻断交付。硬上限 2 人日，1.5 人日仍无路线通过则出“未判定/证据不足”。CLI 当前只打印，不自动判定路线通过或失败。

**设计内部矛盾（已升级登记，未改设计书）**：设计书 `docs/refactor/webai2api-refactor-design-v1.1.md:955` 写“P0-2 死（input/send/assistant 或 drive_ok=false）→ 杀 R4 与按钮停止及 R2”，但同文件 `:959` 写“P0-2 死 + R4 过 → R4 落地”。两处相反。按工作流升级回复，后续检查计划以 `:955` 的明确依赖为准：R4/按钮停止需要 `drive_ok=true` 且 input/send/assistant/stop 探针成功；P0-2 死不能据 `:959` 宣告 R4 落地。**真实 Phase 0 未执行，无法以实测裁决这条矛盾**；须待 P5-a 真机证据后走变更日志修正设计书，不在本任务静默定案。

**R1–R4 尚无完整实测结论时，渠道证据状态保持 `blocked`；若未来逐路线确认全部失败，也只记未判定/失败证据，不转方案 C、不生成 TokenHub 配置。** 当前源码已登记 `yb-hunyuan` / `yb-deepseek-v3`，这不等于任何路线通过，也不能再写成“尚未登记模型”。本轮证据不足不属于“全失败”。依据设计书 `:812`、`:955` 和本任务硬边界。

## 恢复步骤（需要用户账号与可见窗口）

1. 在后续获授权的采集窗口准备 Windows + WebView2 + 用户自有账号，由用户在**可见窗口手工登录一次**，验证码/设备验证也由用户完成。先补负向基线再验证登录态；不将 cookie/token 填入 CLI、日志或报告。
2. 登录完成后运行上面的 harness，先看 `p0-1`，再按 `p0-2 → p0-3 → p0-4 --route R1…R4 → p0-5 → p0-6` 生成**计划**。当前返回 3 是预期，并不会采集；仅有账号也不能让脚手架自动变成真执行器。
3. 由 P4.5 提供真实 BrowserSessionHost / Windows driver / state-only 登录，并对齐薄壳的 `run/stop_all` 与 adapter bridge 的 `send/abort` 调用面。会话中后段已读到并行 P2 的 `models_config.InternalSpec` / `internal_spec`（`webai2api/models_config.py:165-171`、`:818-842`）：必需字段同名，另有 `scenario`，本适配器不消费该附加字段；离线测试可使用这个真实解析函数搭配内存 registry，仍不读写正式目录。本轮不越权补写 P2/P4.5 模块，也不以假 host 宣称宿主集成完成。
4. 在允许真实操作的后续任务中接好执行器后，按计划补 P0-1b 冷启动复验、选择器/机制探测、各路线流和停止前后记录；同时补尚未实现的脱敏检查器/双回放。原始数据只留私有 raw 目录，报告使用相对时间、白名单头、删 query/Cookie 值与低熵 PII；只有脱敏 fixture 可进入仓库。
5. V2/V3/V5/V6 的证据齐备后再决定可服务路线与模型映射；P5-c 才接网关、注册表、health、面板和插件，再测 A14/A16/Y-05/Y-10。真实执行器、鉴权与 fixture 缺任何一项都保持 blocked；全部路线失败也绝不转 C。

## 指定离线检查命令

```bash
.venv-p0/Scripts/python.exe -m pytest tests/test_yuanbao_adapter.py tests/test_yuanbao_relay_contract.py -q
.venv-p0/Scripts/python.exe -m scripts.yuanbao_spike.harness --help
```

这些检查只覆盖假 host/假 SSE、模型 fail-closed、单进程单在途、停止结果接口、relay 缺宿主拒绝启动及 CLI 可运行。它们不会证明真实网络鉴权、站点协议、跨进程 profile 安全或元宝渠道可用。
