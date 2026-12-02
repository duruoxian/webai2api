# magpie-webai2api

把 webai2api 反代的网页版模型接入 Magpie 的供应商插件。**没有独立面板、没有托盘、没有自建 UI**：
登录、账号、模型、用量全部使用 Magpie 原生界面。

## 它做什么

- 在 Magpie 里提供 5 个供应商：`webai-deepseek` / `webai-glm` / `webai-kimi` / `webai-qwen` / `webai-cantrust`。
- 插件启动时自动拉起 webai2api sidecar（`--headless`，只监听 `127.0.0.1:18321`）。
- 登录后 Magpie 自动拿到该平台的模型列表，不需要手填。
- 请求经 Magpie 网关 → 插件 → sidecar → 上游网页版，流式与工具调用保持原样。
- 用量显示在 Magpie 的用量页与账号卡片；没有真实额度的平台只显示今日请求数，不伪造百分比。

## 安装

开发期（本地目录）：

```bash
magpie plugin add ./plugin
```

然后在 Magpie 的「插件」页确认插件已加载。sidecar 会随插件宿主启动；首次启动会生成内部 token，
保存在 Magpie 配置目录的 `webai2api/internal-token`，数据目录为 `webai2api/data/`。

如果 `webai2api` 不在 PATH（源码开发常见），用环境变量指定：

- `WEBAI2API_PYTHON=/path/to/.venv/Scripts/python.exe` → 插件执行 `python -m webai2api --headless …`
- `WEBAI2API_BIN=/path/to/webai2api.exe` → 直接执行该 exe

## 登录

- **DeepSeek / 智谱 / Kimi / 千问**：在供应商行点登录，会弹出网页登录窗口；完成登录后回到 Magpie，
  账号会自动出现并列出模型。
- **CanTrustAI**：在供应商行填 API Key。插件会自动在 sidecar 建对应账号；同一个 Key 不会重复建号。

## 模型名

Agent 里用 `<provider>/<model>`：

- `webai-deepseek/deepseek-chat`
- `webai-glm/GLM-5.3-Flash`
- `webai-kimi/kimi-k3`
- `webai-qwen/qwen3.7-plus`
- `webai-cantrust/ct-deepseek-v4.1-flash`

侧车返回的新模型会自动合并进列表；静态兜底列表保证 sidecar 不可用时供应商仍可见。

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
