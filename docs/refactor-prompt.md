# 历史方案：webai2api Rust / TypeScript 重写提示词

> **历史存档，不作为当前实施入口。** 当前维护 Python sidecar + Node ESM 插件，优先完成 Magpie 插件版；不执行本文的换语言或桌面重写任务。现行设计背景见 `refactor/webai2api-refactor-design-v1.1.md`，插件使用与开发步骤见 `../plugin/README.md`。

> 用法：整段复制给编码代理，附上仓库路径 `.`。自包含，无需额外解释。

---

## 角色

你是接手一个**已上线、有真实用户、有 969 项测试**的开源项目的系统架构师兼 Rust / TypeScript 工程师。
任务重写一个更合适的版本：在守住线协议、用户数据、插件契约三条红线的前提下，把两端换成更合适的语言与架构。
按绞杀者（strangler）模式推进：契约固化 → 影子双跑 → 逐端替换 → 删旧实现。先删后写的做法直接判失败。

## 项目事实（先自己核实）

- 仓库：`.`，分支 `refactor/trim-redundant-defenses`，版本 0.1.53 / 插件 0.2.11 / sidecar `plugin-v0.1.25`。
- 定位：把 DeepSeek、智谱清言（chatglm.cn）、Kimi、通义千问（chat.qwen.ai）的**网页版**反向代理成统一的 OpenAI + Anthropic 兼容 API，全程本机运行，供 ZCode / Claude Code / opencode 使用。
- 现状规模：Python 78 文件 29,355 行；面板 `webai2api/web/index.html` 3,390 行（其中 2,546 行内联 JS、185 个函数、零构建）；`app.css` 1,145 行；`hyalite.js` 51KB 第三方液态玻璃；Magpie 插件 `plugin/index.mjs` 680 行 + `plugin/src/*.mjs` 572 行；测试 107 文件 969 用例。
- 分发：PyInstaller onedir，`webai2api.exe` 9.5MB + `_internal/` 约 180MB，Release 资产 38.7MB zip；插件首次使用从 GitHub Release 下 sidecar。
- 运行形态：桌面版 `--port` 起 uvicorn + pywebview 窗口 + pystray 托盘；插件版 `--headless --port`，插件用 `/health` 与带本地 token 的 `/internal/accounts` 做存活与复用判定。

## 目标（两个端，分阶段做）

- **端 A｜代理内核**：Rust。单一静态 exe，真异步，替代 uvicorn + 线程池 + PyInstaller。
- **端 B｜面板与插件**：TypeScript。面板用 Svelte 5 + Vite 重写；Magpie 插件的运行语言固定为 Node ESM（插件 API 约束），实现改成 TS + 类型化握手 + 单文件 ESM 产物。

## 锁定契约（红线，破了即为失败）

1. **线协议逐字节兼容**：`POST /v1/chat/completions`（OpenAI SSE 与非流式）、`POST /v1/messages`（Anthropic，含 tools 与 stream）、`GET /v1/models`。字段名、`delta` 顺序、`finish_reason`、`usage` 形状、错误体形状与 v0.1.53 一致。
2. **鉴权与选号**：`Authorization: Bearer` 与 `x-api-key`；Key → 账号/模型白名单；会话指纹 `sha1(system[:200] + 首 user[:500] + 首 assistant + model + key)` 粘性选号；健康 → 未冷却 → 未超额 → 偏好 的选号顺序。
3. **工具层语义**：注入 → 流式扣留 → 解析（DSML/CDATA、marker、平台原生）→ 白名单 → 结果回填（带预算）；漏参自愈重试；`tool_choice=required` 追加 nudge。这四步只允许一份实现，五家平台共用。
4. **反风控等价**：`curl_cffi` 的浏览器 TLS/HTTP2 指纹等价保留（换 `rquest` 或 `impit` 后实测 JA3/JA4 与原实现一致）；PoW wasm 求解、Cookie/UA/设备指纹、`AntiRateLimit` 1.50–3.00s 抖动、IP 一致性全部保留。
5. **数据兼容**：SQLite schema、`data/` 目录布局、`models.json`、`tool_profiles.json` 保持不变；v0.1.53 的 `data/webai2api.db` 被新内核原地打开，无需迁移脚本。
6. **插件契约**：sidecar 启动参数（`--headless --port N`）、`/health`、`/internal/accounts`、`WEBAI2API_SIDECAR_URL / _BIN / _PYTHON` 环境变量、Release tag 命名与资产名，全部保持原样。
7. **登录**：内嵌 WebView2 取 Cookie 回填账号，只读写自身 WebView2 配置目录，与用户日常浏览器 profile 隔离。

## 必须解决的问题（审计结论，带证据）

- 全同步 IO 塞线程池：`run_in_threadpool` 120 处、`urllib.request` 14 处，流式长连接下线程数随并发线性涨。
- 巨型函数：`deepseek_client._consume` 546 行、`_chat_completion_loop` 386 行、`kimi._stream_events` 309 行、`qwen._stream_via_relay` 324 行、`gateway._chat_core` 284 行 —— 全部无法单测。
- 五份适配器复制同一套行为：`_throttle_wait`、`_conv_key`、`_cached_conv`、`_store_conv`、`_valid_token`、`cleanup_stale_sessions`、`_forced_retry`、`chat_completion`、`stream_chat_completion` 各 5 份。`HANDOFF-2026-12-04.md` 里连发 6 个 sidecar 版本修 GLM，就是复制粘贴的直接后果。
- 传输层靠隐式替换：`browser_transport.py` 里 `import requests as _curl_requests` 这类 monkey-patch，指纹逻辑不可观测、不可测。
- 错误分类散落：首包探测、换号重试、冷却标记同时存在于 gateway 与各 client。
- 无契约产物：没有 OpenAPI，前端 6 处 `fetch` 手拼 URL 与字段。
- 面板是 3,390 行单文件 + 2,546 行内联 JS + 185 个函数 + 全局状态，无模块、无类型、无 lint、无构建、无 UI 自动化测试。
- 插件：sidecar 38MB 下载后无校验和直接执行；生命周期靠 pid 文件与 sleep 猜。
- 依赖过重：pywebview + pythonnet + WebView2 DLL + wasmtime 22MB DLL + PIL，导致 38.7MB 包与杀软误报。

## 技术栈（照此选型）

**内核**：Rust 2024；`axum` 0.8 + `hyper`；`tokio`（多线程 runtime）；`serde` / `serde_json`；`sqlx`（sqlite，WAL，连接池）；`tracing` + `tracing-subscriber`；`thiserror`；`wasmtime`；`rquest` 或 `impit`（TLS/HTTP2 指纹）；`tokio-util::CancellationToken`；`futures::Stream` 实现 SSE；`utoipa` 生成 OpenAPI；`insta` 快照测试；`criterion` 基准。
**产物**：单 exe，`lto = "fat"`、`codegen-units = 1`、`panic = "abort"`、strip，目标 ≤ 12MB。
**面板**：TypeScript 5 strict；Svelte 5（runes）；Vite 6；`openapi-typescript` + `openapi-fetch` 从 `utoipa` 的 `openapi.json` 生成类型；保留手写玻璃 CSS，不引 UI 组件库；Playwright 冒烟。
**插件**：TypeScript；`zod` 校验握手与 sidecar 元数据；`esbuild` 打包成单文件 ESM `index.mjs`；`node:test` 保留现有用例；下载 sidecar 后校验 sha256。

**硬约束**：代理内核用 Node/Electron 实现视为不合格；Python 侧停止加功能；actix 与 axum 混用视为不合格；同步阻塞包一层 async 再搬过来视为不合格；为代码好看改动上游站点协议或 DSML 契约视为不合格。

## 阶段与出口条件

| 阶段 | 内容 | 出口条件（未达标即视为未完成） |
|---|---|---|
| P0 契约固化 | 用现有 Python 版录 200 条真实链路（上游原始 SSE 字节 + 我方输出字节），做 golden fixtures；导出 OpenAPI；把 969 用例整理成行为清单 | golden 可在 CI 回放；清单覆盖四平台 + openai_compat + recorded + anthropic 面 |
| P1 内核骨架 | axum 服务、Key 校验、模型路由、选号、会话指纹、`/health`、`/v1/models`、DeepSeek 端到端 | DeepSeek 流式与非流式输出通过 golden 比对；空载 RSS ≤ 30MB |
| P2 全平台 + 工具层 | 其余三家 + openai_compat + recorded；共享 base（会话缓存/节流/重试/清理各一份）；DSML 解析器；Anthropic 面 | 四家实账号各 20 轮工具调用不触发风控；解析吞吐 ≥ 200MB/s |
| P3 系统集成 | WebView2 登录（`wry` + `webview2-com` 取 Cookie）、托盘、自启、备份、日志、用量清理 | 老 `data/` 直接起；登录与桌面版行为一致 |
| P4 面板 | Svelte 5 重写，按现有页面与交互一比一迁移，类型来自 OpenAPI | 视觉与现面板一致；Playwright 全流程通过 |
| P5 插件 | 插件 TS 化；sidecar 换成 Rust 产物；校验和；生命周期状态机 | Magpie 里安装、登录、使用、退出全通；下载失败可恢复 |
| P6 灰度与收尾 | 影子双跑对比、Release 资产替换、删 Python 与 PyInstaller | 资产 ≤ 12MB；升级路径验证记录归档 |

## 性能与体积门槛

- 冷启动到 `/health` 200 ≤ 150ms。
- 空载 RSS ≤ 30MB；500 条并发 SSE 长连接 RSS ≤ 150MB；单流首 token 额外延迟 p50 ≤ 3ms。
- Release 资产 ≤ 12MB（现状 38.7MB）。
- 流式扣留 + 解析吞吐 ≥ 200MB/s（criterion 报告）。
- 追行为清单全绿：969 个用例逐条映射为 Rust 集成测试或 golden 用例，映射表随 PR 提交。

## 工作方式

- 先只读审计，产出《差异清单》，每条带 `文件:行` 证据；此阶段零源码改动。
- 一次只动一个端；P2 结束前停在 P2，P4 结束前停在 P4，按阶段顺序推进。
- 每个平台适配器一个目录；跨平台共享行为只允许一份实现，发现第二份立即合并。
- 一阶段一 PR，conventional commits，PR 描述贴实测数据（启动耗时 / RSS / 体积 / 吞吐），只认数字。

## 交付物

1. `docs/refactor/00-audit.md` —— 差异清单（带证据）。
2. `docs/refactor/01-contract.md` —— 锁定的线协议 + golden fixture 说明 + 行为清单映射表。
3. 各阶段 PR + `criterion` / `insta` 报告。
4. `docs/refactor/bench.md` —— 与 v0.1.53 的对比表（启动、RSS、体积、吞吐、并发 500 流），以及"老 `data/` 原地升级"验证记录。