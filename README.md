# <img src="plugin/assets/logo.png" width="34" valign="middle" alt=""> webai2api

> [English](README_EN.md)

把 AI 网页账号接到 Magpie，或作为独立桌面程序提供 OpenAI / Anthropic 兼容 API。

| 你想怎么用 | 当前已发布版本 | 下载 |
| --- | --- | --- |
| 在 Magpie 里管理账号和模型 | 插件 **0.5.0** / sidecar **0.3.0** | [插件 Release](https://github.com/duruoxian/webai2api/releases/tag/plugin-v0.3.0) · [npm](https://www.npmjs.com/package/magpie-webai2api/v/0.5.0) |
| 不用 Magpie，双击程序使用 | 桌面版 **0.2.0** | [桌面 Release](https://github.com/duruoxian/webai2api/releases/tag/v0.2.0) |

当前提供 **Windows x64** 完整包。两个版本分别维护，不要混用运行目录；macOS / Linux 二进制尚未验收。

## Magpie 插件（推荐）

1. 安装 [Magpie](https://usemagpie.ai)，然后安装插件：
   ```bash
   magpie plugin add https://github.com/duruoxian/webai2api
   ```
   也可以在 Magpie「插件」页添加 `github:duruoxian/webai2api`。
2. 打开「供应商 → webai2api → 登录」，选择平台，在弹出的内嵌窗口完成登录。
3. 在「Agent」页选择 `webai2api/<模型>`，例如 `webai2api/GLM-5.4`，即可对话。

首次使用会自动下载并校验配套 sidecar，不用安装 Python，也不用另开管理面板。

**升级：**先备份 Magpie 配置与插件数据，再更新原插件条目，刷新或重启 Magpie。不要重复添加同一个本地路径；新版发布不代表你本机已更新或已加载。更多说明见 [插件文档](plugin/README.md)。

## 独立桌面版

1. 从 [桌面版 v0.2.0](https://github.com/duruoxian/webai2api/releases/tag/v0.2.0) 下载 `webai2api-desktop-0.2.0-win64.zip`，核对随版 `SHA256SUMS.txt`。
2. 完整解压，双击 `webai2api.exe`，打开本机面板 [http://127.0.0.1:8800/](http://127.0.0.1:8800/)。无需 Python，也没有默认管理密码。
3. 点击平台卡片登录，在「接入我的工具」复制地址和 API Key。要停止服务，请从托盘选择「退出」。

**升级：**退出旧版，备份 exe 同级的 `data/`，将新包解压到新位置后复制原 `data/`。不要只替换 exe 或混用 `_internal/`。兼容文件名 `webai2api-win64.zip` 与版本化 ZIP 内容相同。

当前 Windows 包未签名，可能出现 SmartScreen 提示。先核对下载来源和摘要；如被组织安全策略阻止，请联系管理员，不要绕过策略。见[签名说明](CODE_SIGNING.md)。

### 当前分支的独立桌面版（0.3.0 R6 工作区构建）

- **本地启动**  已安装依赖的 Python 3.12 虚拟环境可双击 `start-webai2api.cmd`（优先使用 `.venv`，其次 `.venv-p0`）。已打包的版本完整解压后双击 `webai2api.exe`，无需 Python 或 Magpie。
- **打开与退出**  面板默认在 `http://127.0.0.1:8800/admin`。关掉浏览器后服务继续运行，再次双击可打开已有面板。可从托盘「退出」或在「设置」中选择「退出程序」。
- **后台任务**  定期检查账号、启动时预热千问和定期清理上游会话默认关闭，可在「设置」中分别开启。手动检查始终可用。预热和清理设置下次启动生效。开启清理后，程序每 20 分钟尝试删除上游已废弃的会话。
- **用 R6 包升级**  核对可信桌面包的 SHA-256，解压到旧安装目录外的新空目录，先不要运行新版。退出旧程序并单独备份旧 `data/`，双击新包中的 `update-desktop.cmd`，选择并确认旧 `webai2api.exe`。完成后从原位置启动。程序备份不含数据，详见[升级与恢复说明](scripts/usage.txt)。请勿用于 Magpie 插件。

## 模型（Magpie 插件）

只注册一个供应商 `webai2api`，按模型自动选择对应平台账号：

| 平台 | 模型 ID |
| --- | --- |
| DeepSeek | `deepseek-v4.1-flash` |
| 智谱清言 | `GLM-5.4`（默认）、`GLM-5.3-Flash` |
| Kimi | `kimi-k3`、`kimi-k2.8`、`kimi-k2.6` |
| 通义千问 | `qwen3.7-plus`、`qwen3.8-max`、`qwen3.8-omni-flash` |
| 腾讯元宝 | `ds`、`hy4-flash`、`hy4` |

- 元宝 `ds` 是 DeepSeek V4.1 Flash，提供快速会话 / 思考；`hy4-flash` 提供快速回答 / 深度思考；`hy4` 固定专家模式。旧 `yb-*` 名称保留兼容，不再展示。
- GLM 两款已核对网页选模参数并完成基础短文本检查；深度 / 极致、工具、图片不因短文本成功而视为全部验证。见[项目说明书](docs/项目说明书.md)。
- 平台额度和可用性以实际账号为准。桌面版保留独立模型目录，以面板显示为准，不照搬此表。

## 桌面版接入客户端

下表使用默认端口。若端口被占用，请复制面板显示的实际地址。R6 默认隐藏密钥，请从 API Key 页复制真实密钥，配置预览中使用的是占位符。

| 客户端 | 地址 | 凭据 |
| --- | --- | --- |
| OpenAI 兼容客户端 | `http://127.0.0.1:8800/v1` | 面板生成的 `sk-...` |
| Claude Code / ZCode（Anthropic） | `ANTHROPIC_BASE_URL=http://127.0.0.1:8800` | `ANTHROPIC_AUTH_TOKEN` 填面板生成的 Key |

`127.0.0.1` 指运行本程序的电脑。面板只供本机使用，不要暴露到公网。Magpie 用户直接在 Agent 页选模型，不用填写这些地址。

## 其他说明

- **账号：**内嵌登录使用独立数据目录，不影响日常浏览器。登录过期时重新登录；不必手动提取凭据。
- **能力：**支持多账号、多 API Key、用量统计，以及 OpenAI / Anthropic 流式与工具调用适配；实际功能受平台、模型和账号限制。
- **分支**  `release/desktop-0.2.0` 对应已发布桌面版，当前分支同时包含独立桌面版和插件源码。两者使用各自的程序和数据目录。
- **开发：**[插件构建与本地调试](plugin/README.md#development) · [项目说明书](docs/项目说明书.md)。
- **发布：**CI 只运行门禁、构建并保留审核产物，不自动创建或覆盖 Release。源码修复、已发布包和本机实际加载版本是三种状态。
- **历史版本：**见 [GitHub Releases](https://github.com/duruoxian/webai2api/releases)。

<details>
<summary>桌面版界面预览</summary>

![总览](docs/screenshots/overview.png)

| 账号管理 | API Key |
| --- | --- |
| ![账号管理](docs/screenshots/accounts.png) | ![API Key](docs/screenshots/keys.png) |

| 用量统计 | 接入 |
| --- | --- |
| ![用量统计](docs/screenshots/usage.png) | ![接入](docs/screenshots/connect.png) |

</details>

## 许可与致谢

仅供个人学习和本地自用，请遵守平台条款，勿对外提供服务。见 [DISCLAIMER.md](DISCLAIMER.md)。

DeepSeek 适配内核基于 [deepseek2api](https://github.com/safe049/deepseek2api) / [deepseek2api-fixed](https://github.com/duruoxian/deepseek2api-fixed)（MIT）。本项目采用 [MIT License](LICENSE)。
