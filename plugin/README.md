# webai2api for Magpie

将 webai2api 的网页版模型接入 Magpie 的供应商插件。插件不提供独立管理界面，
账号、模型、用量与登录均复用 Magpie 原生能力。

## 概述

- 五个供应商：DeepSeek、智谱清言、Kimi、通义千问、CanTrustAI。
- 模型自动发现：登录后由 sidecar 返回模型清单，无需手工维护。
- 自动拉起 sidecar：安装插件即可使用，无需单独启动反代进程。
- 多账号与故障切换：支持 Magpie 账号固定与 sidecar 账号池两种模式。
- 无独立面板、无托盘、无自建页面；仅监听回环地址。

## 工作原理

```text
Magpie Agent
    │  <provider>/<model>
    ▼
Magpie 网关（127.0.0.1:3425）
    │  config / auth / provider.models / auth.usage
    ▼
webai2api Magpie 插件（Bun 宿主）
    │  本地 HTTP（内部 Bearer）
    ▼
webai2api sidecar（--headless，127.0.0.1:18321）
    │
    ▼
上游网页版
```

插件负责供应商声明、登录编排、请求转发与用量上报；sidecar 负责网页协议适配、
会话维护与工具调用。

## 安装

```bash
magpie plugin add <插件目录>
```

插件目录可自带 `bin/webai2api.exe`（本地打包产物），安装后由插件自动启动。
首次启动会在 Magpie 配置目录生成内部 token（`webai2api/internal-token`），
数据目录为 `webai2api/data/`。

仓库不包含二进制文件；从源码使用时，按「开发」一节构建 sidecar，或通过环境变量指定：

- `WEBAI2API_PYTHON`：Python 解释器路径，插件执行 `python -m webai2api --headless`；
- `WEBAI2API_BIN`：`webai2api` 可执行文件路径。

## 供应商与模型

| 供应商 ID | 平台 | 模型 |
|---|---|---|
| `webai-deepseek` | DeepSeek 网页版 | `deepseek-v4.1-flash`（默认思考 + 联网） |
| `webai-glm` | 智谱清言 | `GLM-5.3`、`GLM-5.3-Flash` |
| `webai-kimi` | Kimi | `kimi-k3`、`kimi-k2.8`、`kimi-k2.6` |
| `webai-qwen` | 通义千问 | `qwen3.7-plus`、`qwen3.8-max`、`qwen3.8-omni-flash` |
| `webai-cantrust` | CanTrustAI | `ct-deepseek-v4.1-flash` 等六个模型 |

调用格式：`<provider>/<model>`，例如 `webai-deepseek/deepseek-v4.1-flash`。

模型元数据（档位、标签、免费标记）由 `data/models.json` 的 `meta` 声明，
新增模型无需修改插件代码。

## 登录

- **网页版平台**：在 Magpie 供应商行点击登录，由 sidecar 打开登录窗口；
  完成后 Magpie 自动创建账号并刷新模型。
- **CanTrustAI**：在供应商行填写 API Key，插件自动在 sidecar 建立对应账号。

## 运行行为

- **推理档位**：GLM 与千问模型提供 `low / medium / high` 三档，由 sidecar 映射为
  上游的快速 / 深度 / 思考模式。
- **限流降级**：DeepSeek 与 GLM 不自动降级；Kimi 与 Qwen 在 429/5xx 时按平台内
  链路换模型重试，成功后在响应头 `x-webai2api-fallback` 标注实际模型。
- **账号调度**：默认每个 Magpie 账号固定对应一个 sidecar 账号；启用 `poolMode`
  后由 sidecar 账号池统一调度，提供会话粘性、限流冷却与日请求上限。

## 安全

- sidecar 仅绑定 `127.0.0.1`，内部接口使用随机 Bearer token。
- 账号凭证仅保存在 sidecar 的 SQLite 中，插件只保存账号标识。
- 插件不读取或转发 Magpie 的 API Key 至上游。

## 开发

```bash
# 插件单测
cd plugin && node --test

# Python 侧测试
.venv/Scripts/python.exe -m pytest tests/test_headless_mode.py tests/test_internal_api.py

# 构建 sidecar
.venv/Scripts/python.exe -m PyInstaller webai2api.spec --noconfirm
```

## 许可

MIT
