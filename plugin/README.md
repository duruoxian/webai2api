# magpie-webai2api

把 webai2api 反代的网页版模型接入 Magpie 的供应商插件。**没有独立面板、没有托盘、没有自建 UI**：
登录、账号、模型、用量全部使用 Magpie 原生界面。

## 明天怎么用（两步）

1. `magpie plugin add ./plugin`（本地目录；插件自带 `bin/webai2api.exe`）；
2. 在 Magpie 供应商页登录网页账号即可，sidecar 会自动拉起，不用单独启动反代。

## 它做什么

- 在 Magpie 里提供 5 个供应商：`webai-deepseek` / `webai-glm` / `webai-kimi` / `webai-qwen` / `webai-cantrust`。
- 插件启动时自动拉起 webai2api sidecar（`--headless`，只监听 `127.0.0.1:18321`）。
- 登录后 Magpie 自动拿到该平台的模型列表，不需要手填。
- 请求经 Magpie 网关 → 插件 → sidecar → 上游网页版，流式与工具调用保持原样。
- 用量显示在 Magpie 的用量页与账号卡片；没有真实额度的平台只显示今日请求数，不伪造百分比。

## 安装

本地目录（推荐，插件自带 sidecar）：

```bash
magpie plugin add ./plugin
```

插件目录里带 `bin/webai2api.exe`（onedir 产物），`ensureSidecar` 会优先用它，
不需要你另外安装 Python 或启动反代。首次启动会生成内部 token，
保存在 Magpie 配置目录的 `webai2api/internal-token`，数据目录为 `webai2api/data/`。

如果 `bin/` 里没有可执行文件（比如从源码仓库安装），才需要环境变量指定：

- `WEBAI2API_PYTHON=/path/to/.venv/Scripts/python.exe` → 插件执行 `python -m webai2api --headless …`
- `WEBAI2API_BIN=/path/to/webai2api.exe` → 直接执行该 exe

## 登录

- **DeepSeek / 智谱 / Kimi / 千问**：在供应商行点登录，会弹出网页登录窗口；完成登录后回到 Magpie，
  账号会自动出现并列出模型。
- **CanTrustAI**：在供应商行填 API Key。插件会自动在 sidecar 建对应账号；同一个 Key 不会重复建号。

## 模型名

Agent 里用 `<provider>/<model>`：

- `webai-deepseek/deepseek-v4.1-flash`（默认开深度思考 + 联网；请求 `extra_body` 可显式关闭）
- `webai-glm/GLM-5.3-Flash`
- `webai-kimi/kimi-k3`
- `webai-qwen/qwen3.7-plus`
- `webai-cantrust/ct-deepseek-v4.1-flash`

侧车返回的新模型会自动合并进列表；静态兜底列表保证 sidecar 不可用时供应商仍可见。

## 模型档位（快速 / 深度）

- **GLM / 通义千问**：模型带 `variants: low / medium / high`，在 Magpie 的模型选择器里就是
  快速 / 深度（千问为快速 / 自动 / 思考）。选择后由 sidecar 映射成上游的
  `reasoning_effort`，不需要额外配置。
- **不同上游模型**（如 GLM-5.3 与 GLM-5.3-Flash、Qwen 3.7 与 3.8）：在 Magpie 里是**独立模型条目**，
  直接选具体模型即可。新模型可通过 `data/models.json` 外置清单加入（热加载，不用重打包）。
- **档位是配置驱动的，不绑定某个平台**：`data/models.json` 的 `meta` 里给任意模型声明
  `{"variants": ["low", "medium", "high"], "tag": "..."}`，插件就会把它映射成 Magpie 的推理档位。
  新增平台/模型只改配置，不改插件代码；前提是该平台的 sidecar 适配器支持 `reasoning_effort`。

## 限流与模型降级

- **DeepSeek / GLM：不自动降级。** 被限流时 sidecar 冷却账号、尝试同平台其它账号；都不可用就返回 429。
- **Kimi / Qwen：自动降级。** 上游 429/5xx 时插件按平台内链换模型重试：
  - `kimi-k3 → kimi-k2.8 → kimi-k2.6`
  - `qwen3.8-max → qwen3.7-plus`
  - `qwen3.8-omni-flash → qwen3.7-plus`
- **怎么知道降级了**：成功降级的响应带 `x-webai2api-fallback: 原模型->实际模型` 头，
  插件日志也会写一条；sidecar 的用量按实际模型记账，Magpie 用量页能看到后备模型的调用上升。
- 跨平台/跨供应商的降级仍可用 Magpie 路由组（例如 `webai-qwen/qwen3.8-max` 后备到别的供应商）。

## 两个账号与防封

两种模式：

- **默认 `pin`（1:1）**：每个 Magpie 账号固定对应一个 sidecar 账号。适合明确分工、可控。
- **`poolMode: true`（推荐给双号）**：请求不固定账号，由 sidecar 账号池统一调度——
  同一会话粘在同一账号（`conv_key` 粘性）、429 冷却、按账号日限额，避免会话跨号跳来跳去。
  用法：插件选项里设 `{ "poolMode": true }`；两个号都登录一次，Magpie 里保留一个启用账号即可。

防封的硬约束（已在代码里）：
- 插件包 `magpie.maxConcurrency = 2`，避免单账号并发过高；Magpie 供应商页还可再调低。
- sidecar 每账号有日请求上限（`*_daily_limit`）与限流冷却（60s→15min 指数退避）。
- 连续 429 会进入更长冷却；不要用多个 agent 同时打同一个号。
- 保持登录态稳定：不要频繁重登、清 cookie 或切换出口 IP。

## 常见问题

- **端口 18321 被占用**：sidecar 启动失败，供应商会退回静态模型列表。关掉占用进程，或在插件选项里
  改 `port`。
- **登录超时**：默认 180 秒；关掉登录窗口会返回失败并清理占位账号。重新点登录即可。
- **想重置内部 token**：停用插件，删除 Magpie 配置目录下的 `webai2api/internal-token`，再启用插件。
- **日志**：sidecar 自己的日志在 `webai2api/data/`；插件日志在 Magpie 的 `plugin:` 日志里。

## 安全

- sidecar 只绑定 `127.0.0.1`，内部请求用随机 Bearer token。
- 账号凭证只存在 sidecar 的 SQLite 里，插件只保存 sidecar 账号 id。
- 插件不读取、不转发用户的 Magpie API Key 到上游。
