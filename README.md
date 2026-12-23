# <img src="plugin/assets/logo.png" width="34" valign="middle" alt=""> webai2api

> English documentation: [README_EN.md](README_EN.md)

把 DeepSeek、智谱清言、Kimi、通义千问四家 AI 的**网页版**反向代理成统一的
OpenAI 兼容 API。提供**两种用法**，按需要选一个：

- **独立桌面版 v0.2.0**（本地待发布构建）：双击 exe，打开管理面板，不依赖 Magpie。
- **旧版 Magpie 插件兼容源码**（插件仍为 0.2.11 / core 0.2.0 / protocol 1，未发布 sidecar）：账号、模型、用量、登录全在 Magpie 原生界面里，没有独立面板。

桌面 v0.2.0 保留原有厂商和模型目录，恢复历史蓝色 Logo，并整合启动退出、管理与账号安全、网关校验和可信整包修复。本次仅发布桌面 ZIP，不发布本树旧插件 tgz 或 sidecar；插件包版本不随桌面版冒进。正式发布前，Releases 中的历史 ZIP 不能替代本次本地校验产物。

## 两种用法，按需要选

### 方式 A · 独立桌面版（v0.2.0，待发布）

适合：想双击即用、要一个独立窗口和管理面板，不装 Magpie。

1. 正式发布后，在 [Releases](https://github.com/duruoxian/webai2api/releases) 选择桌面 **v0.2.0**，下载 `webai2api-desktop-0.2.0-win64.zip`（兼容名 `webai2api-win64.zip`，两者字节相同），并核对随版 `SHA256SUMS.txt`。发布前仅使用已核验的本地产物。
2. 解压，双击 `webai2api.exe`（无需安装 Python）。
3. 首次运行如弹出 SmartScreen：点「更多信息」→「仍要运行」。如提示「已从 Internet 下载」，右键 exe → 属性 → 勾选「解除锁定」。
4. 自动弹出窗口面板 `http://127.0.0.1:8800/`。面板限本机访问（含 Host/Origin 保护），不需要历史默认密码；旧登录兼容端点仍保留，请勿公开面板。首页点平台卡片登录；给 ZCode / opencode 的地址和 Key 在「接入我的工具」；用量、代理、模型清单在右上角「高级管理」。
5. 关闭窗口或托盘菜单「退出」即停止服务；数据在 exe 同级的 `data/` 目录。

> **v0.1.53** 是历史桌面发布，不会被覆盖。v0.2.0 ZIP 使用 `webai2api/` 顶层目录并包含完整运行时、使用说明与逐文件 `bundle.json`；不得与历史归档或其他版本的清单混用。

### 方式 B · 旧版 Magpie 插件兼容源码（插件 0.2.11 / core 0.2.0，未发布）

适合：已经用 Magpie 管模型 / 多个 agent，不需要独立面板。

1. 安装 [Magpie](https://usemagpie.ai)。
2. 安装插件（二选一）：
   - 命令行：`magpie plugin add https://github.com/duruoxian/webai2api`
   - 界面：Magpie →「插件」→「发现」→ 底部「已有想装的？」→ 填 `github:duruoxian/webai2api` → 安装
3. 本次不发布旧插件或 sidecar，manifest 保持 `unpublished`、资产列表为空，禁止自动下载。仅作本地兼容开发时，设置 `WEBAI2API_BIN` 指向已核验的新构建 exe；不要套用历史归档的 pin。
4. 在 Magpie「供应商」里打开 `webai2api` →「登录」→ 选平台（DeepSeek / 智谱清言 / Kimi / 通义千问）。登录用内嵌 WebView2 窗口，不碰你日常浏览器；CanTrustAI 选「API Key」粘贴 key。
5. 在「Agent」页给 ZCode / Claude Code / opencode 选 `webai2api/<模型>`，例如 `webai2api/deepseek-v4.1-flash`。

没有独立面板、托盘或单独的反代进程；账号、模型、用量都在 Magpie 原生界面里。
供应商、登录方式和模型清单详见 [plugin/README.md](plugin/README.md)。

## 界面预览（桌面版面板）

**总览**——账号健康、模型用量、请求统计一屏尽览：

![登录页](docs/screenshots/login.png)

![总览](docs/screenshots/overview.png)

| 账号管理 | API Key |
|---|---|
| ![账号管理](docs/screenshots/accounts.png) | ![API Key](docs/screenshots/keys.png) |

| 用量统计 | 接入 |
|---|---|
| ![用量统计](docs/screenshots/usage.png) | ![接入](docs/screenshots/connect.png) |

## 功能

- **多平台**：DeepSeek 网页版、智谱清言（chatglm.cn）、Kimi（kimi.com）、通义千问（chat.qwen.ai）、CanTrustAI（API 网关），共十六个模型
- **多账号**：每个账号一套独立登录凭证，轮询调度，互不冲突，也不影响你自己浏览器的登录
- **多 API Key**：给不同客户端/用途发不同的 Key，可随时启用、停用、删除
- **工具调用**：全平台支持——opencode、Claude Code、ZCode 等编码代理接进来能读写文件、跑命令（CanTrustAI 经伪工具调用桥接实现）
- **图片输入**：DeepSeek 与 GLM 支持在消息里附带图片（自动上传到对应平台）
- **用量统计**：按模型、账号、Key 统计输入/输出 token
- **中文面板**：桌面版在 `/admin` 可视化管理账号、Key、用量；插件版直接用 Magpie 的供应商 / Agent 页面
- **Anthropic 兼容**：`POST /v1/messages`（含工具调用与流式），Claude Code / ZCode 原生接入
- **完全开源免费**：MIT 协议，自由使用、修改；不售卖、不出租、不需要授权码

> 使用声明：本项目倡导仅供个人学习与本地自用，请勿公开分发或对外提供服务，
> 超出自用范围的一切后果由使用者自负。完整说明见 [DISCLAIMER.md](DISCLAIMER.md)。

## 桌面版：详细步骤与源码运行

> 对应上面的「方式 A」。只想用 Magpie 插件的话，可以跳过这一节。

1. 按上面的方式 A 获取并校验桌面 v0.2.0 的
   `webai2api-desktop-0.2.0-win64.zip`，解压后进入 `webai2api/` 双击 `webai2api.exe`（无需安装 Python）。
2. 首次运行如弹出 SmartScreen 提示「Windows 已保护你的电脑」：这是系统对
   未签名程序的默认提醒，不是病毒。点「更多信息」→「仍要运行」即可。
   解压后如提示「已从 Internet 下载」，可右键 exe → 属性 → 勾选「解除锁定」。
3. 服务启动后自动打开首页（`http://127.0.0.1:8800/`）。面板限本机访问（含 Host/Origin 保护），不需要历史默认密码；旧登录兼容端点仍保留：
   首页能看到每个平台「可用 / 需登录」，点卡片即可扫码接入；给 ZCode /
   opencode 等客户端用的地址和 Key 在「接入我的工具」里一键复制。
   完整运维功能（用量、代理、模型清单）在右上角「高级管理」。
   关闭托盘菜单即退出服务。

不想用 exe 也可以源码运行（Python 3.12+，Windows/Linux/macOS）：

```bash
git clone <本仓库>
cd webai2api
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -e .
python -m webai2api            # 默认 http://127.0.0.1:8800
```

## CanTrustAI（API 网关，无需网页登录）

CanTrustAI（`api.cantrustai.xyz`）是 OpenAI 兼容网关，有 6 个免费文本模型。
它的 API 原生不支持工具调用（拒绝空 content 和 `role=tool`），webai2api 通过
伪工具调用桥接（`tool_bridge`）让它也能跑 ZCode / Claude Code 的工具链。

**接入步骤：**

1. 在 cantrustai.xyz 注册并绑定 Gmail 领取免费额度，到 `/dashboard/keys` 创建 API Key。
2. 面板「账号管理」→ 添加账号 → 平台选 `cantrust`，auth_token 填那把 `ctai_` 开头的 Key。
3. 客户端用下列模型名（统一 `ct-` 前缀）：

| 网关模型名 | 上游模型 |
|---|---|
| `ct-deepseek-v4.1-flash` | deepseek/deepseek-v4.1-flash |
| `ct-glm-5.3-flash` | z-ai/glm-5.3-flash |
| `ct-claude-haiku-5.5` | anthropic/claude-haiku-5.5 |
| `ct-gpt-6-luna` | openai/gpt-6-luna |
| `ct-mimo-v2.6-flash` | xiaomi/mimo-v2.6-flash |
| `ct-hy3` | tencent/hy3 |

> 限制：伪工具调用一轮只解析一个工具调用；命中率依赖模型对提示词的遵循度，
> `tool_choice=required` 时会自动追加 nudge 重试一次。这是第三方网关，请勿发送敏感内容。

## 添加账号

> 桌面版在面板「账号管理」里操作；Magpie 插件版在供应商 `webai2api` 的「登录」菜单里选平台，流程一致。

在面板「账号管理」点「添加账号」，两种方式：

**方式一（推荐）：内置浏览器登录**

1. 新建账号时只填「名称」保存，凭证四项留空；
2. 点该账号的「浏览器登录」——会弹出一个软件内嵌的浏览器窗口（WebView2，
   不是你日常的浏览器）；
3. 在窗口里正常登录对应平台（验证码/密码/扫码均可）；
4. 登录成功后凭证自动抓取并保存，无需手动复制。

每个账号使用独立的浏览器数据目录（`data/browser_profiles/<账号id>`），
不同账号互不干扰，也不影响你平时浏览器的登录状态。

**方式二：手动粘贴凭证**

在对应平台页面按 F12 打开 Console，粘贴执行（以 DeepSeek 为例）：

```javascript
copy(JSON.stringify({
  t: localStorage.getItem('userToken'),
  d: localStorage.getItem('deepseek-device-id:chat'),
  s: localStorage.getItem('settingsJwt'),
  c: document.cookie
}));
```

（Chrome/Edge 会弹「允许粘贴」，输入"允许粘贴"回车放行。）对应填入面板：

| 面板字段 | 取值 |
|---|---|
| auth_token | `t` 的 `value` 字段（去掉 `Bearer ` 前缀） |
| device_id | `d` |
| settings_token | `s` 的 `value.jwt` 字段 |
| cookie | `c` |

## 接入客户端

> 桌面版用面板生成的 Key 和 `http://127.0.0.1:8800/v1`；Magpie 插件版直接在 Agent 页选 `webai2api/<模型>`，不用自己填地址。

可用模型：`deepseek-chat` / `deepseek-reasoner` / `GLM-5.3` / `GLM-5.3-Flash` /
`kimi-k3` / `kimi-k2.8` / `kimi-k2.6` / `qwen3.7-plus` / `qwen3.8-max` /
`qwen3.8-omni-flash`。

> `qwen3.8-max` 目前为实验性：网页反代下稳定性差（偶发语序混乱，属模型自身
> 问题，适配层无法修复）。对输出质量有要求时建议用 `qwen3.7-plus`。

**OpenAI 兼容客户端**（opencode、Cherry Studio 等）填：

- Base URL：`http://127.0.0.1:8800/v1`
- API Key：面板「API Key」页生成的 `sk-...`

`127.0.0.1` 指「运行本软件的那台电脑」：你在自己电脑上跑就填这个；
别人在他自己的电脑上跑本软件，也填这个，各用各的。

**Anthropic 原生客户端**（Claude Code / ZCode）直接接 `/v1/messages`：

- `ANTHROPIC_BASE_URL`：`http://127.0.0.1:8800`
- `ANTHROPIC_AUTH_TOKEN`（或 `ANTHROPIC_API_KEY`）：你生成的 `sk-...`
- 例：`claude -p "你好" --model webai2api/GLM-5.3-Flash`

**opencode 接入示例**

方式 A（推荐）：面板「API Key」页点「接入」，一键写入 opencode 配置
（含备份与一键移除）。也可以在 opencode 的 设置 → 提供商 → 自定义提供商
里手填：提供商 ID `webai2api`、基础 URL `http://127.0.0.1:8800/v1`、
API 密钥填面板生成的 Key、模型 id 一字不差（如 `deepseek-chat`）。

方式 B：直接改 `~/.config/opencode/opencode.jsonc`（opencode ≥2.x 的 V2 格式）：

```jsonc
"webai2api": {
  "package": "@opencode/ai/providers/openai-compatible",
  "name": "webai2api",
  "settings": {
    "baseURL": "http://127.0.0.1:8800/v1",
    "apiKey": "sk-你的key",
    "maxRetries": 0
  },
  "compatibility": { "streamUsage": true },
  "models": {
    "deepseek-chat": { "name": "DeepSeek Chat (网页版)",
      "capabilities": { "input": ["image", "text"], "output": ["text"],
        "reasoning": { "supported": false } },
      "limit": { "context": 1000000, "output": 384000 } },
    "deepseek-reasoner": { "name": "DeepSeek Reasoner (网页版)",
      "capabilities": { "input": ["image", "text"], "output": ["text"],
        "reasoning": { "supported": true } },
      "limit": { "context": 1000000, "output": 384000 } }
  }
}
```

## 打包成 exe（自建）

```bash
build-exe.cmd
```

产物：`dist/webai2api/webai2api.exe`（约 60 MB）。双击即用：自动启动服务并
弹出原生桌面窗口（pywebview + 系统 WebView2）打开面板，关窗即退出；数据存在
exe 同级的 `data/` 目录。

反代本身是纯 HTTP 请求，运行时不需要浏览器进程；只有「登录拿凭证」那一下
需要浏览器，用的是系统已装的 WebView2 内嵌窗口，不打包 Chromium，也不调用
你日常浏览器的 profile。

## 维护者指南

桌面版本同步 `pyproject.toml`、`webai2api/__init__.py`、面板两处缓存参数与活跃文档；现有 strict gate 还要求 manifest 的 core 一致，但两个 npm 包仍为 0.2.11，manifest 保持未发布且无资产。

```powershell
# 1. 版本/标签合同；错误版本标签必须失败
python -B scripts/check_versions.py --strict --tag v0.2.0
# 2. 在全新 WAPI_DATA_DIR、WAPI_SECRET_BACKEND=file、禁非 loopback 连接审计保护下离线回归
python -B -m pytest -p no:cacheprovider tests -q --ignore=tests/test_deepseek_pow_robust.py -k "not pow"
node --test "plugin/test/*.test.mjs"
node plugin/scripts/check-plugin.mjs
# 3. 用 python -B -m PyInstaller webai2api.spec 构建到全新目录；禁止覆盖日常实例
# 4. 复制 scripts/usage.txt，按 scripts/gen_bundle.py 固定完整运行时，校验目录与 ZIP
# 5. 生成两个同字节桌面 ZIP 和真实 SHA256SUMS.txt，人工审查后再单独确认发布
```

本次验收不运行 PoW，不连接真实账号、不启动浏览器、不访问日常端口。CI 仅检查合同、构建并上传审查 artifact，权限为 `contents: read`，不创建或覆盖 GitHub Release；正式发布只能使用本地最终校验的字节。

## 目录结构

```
webai2api/
├── webai2api/
│   ├── app.py            # FastAPI 应用组装
│   ├── __main__.py       # 启动入口
│   ├── gateway.py        # OpenAI 兼容网关（鉴权 + 路由 + 用量）
│   ├── admin_api.py      # 面板后端 API
│   ├── anthropic_adapter.py  # Anthropic Messages 协议适配（/v1/messages）
│   ├── login.py          # 内置浏览器登录管理（启动子进程 + 读状态）
│   ├── login_webview.py  # 内嵌 WebView2 登录并抓取凭证
│   ├── store.py          # SQLite 存储（账号/Key/用量）
│   ├── web/index.html    # 中文面板（单文件）
│   └── adapters/
│       ├── base.py          # 账号客户端 / 池 / 两级选号
│       ├── tool_bridge.py   # 工具调用桥接（注入/增量/解析/接缝剪除/降级形态清洗）
│       ├── reasoning_bridge.py  # 思考块兜底桥（空正文转正、<think> 兼容模式）
│       ├── deepseek/     # DeepSeek 适配内核（基于 deepseek2api，MIT；DSML 工具协议）
│       ├── chatglm/      # 智谱清言（delta+finish 校准累积器、服务端原生 tool_calls）
│       ├── kimi/         # Kimi（Connect 协议、DSML XML+CDATA）
│       └── qwen/         # 通义千问（每账号隐藏浏览器中继、多路候选过滤）
├── data/                 # 数据库 / 浏览器 profile（运行时生成，已 gitignore）
├── webai2api.spec        # PyInstaller 打包配置
```

## 版本历史

完整发布说明见 [GitHub Releases](https://github.com/duruoxian/webai2api/releases)。

**v0.2.0（2026-12-23，待发布）**：保留桌面完整功能与蓝色 Logo，整合启动退出、账号/管理安全、流终止和网关校验修复；桌面完整运行时逐文件 pin、ZIP 校验与真实校验和交付，CI 不再自动发布。旧插件包 0.2.11 保持原范围，本次不发 tgz/sidecar。

**v0.1.52（2026-11-01）**：夜间批次1-6 全部修复——五区深读审计 54 项、
面板 UI 16 修复 + 3 增强、工具名模糊匹配全平台接入、Anthropic 层并行
tool_use 与纯图片消息、deepseek 连接租约/会话指纹碰撞守卫、_LogSink
重入死锁等。

**v0.1.51（2026-10-31）**：GLM 续写接缝剪除随版（SeamTrimmer 移植 GLM
续写轮），上游掐流后答案完整、接缝无复读。

**v0.1.50（2026-10-29）**：四平台适配拉平（工具调用必填校验/空响应重试/
思考双通道/required 强校验/续写接缝剪除）、多账号 auth 自动换号 + 两级选号、
用量口径四家统一、面板四层测试网、lite 客户版与授权体系物理删除（单版本化）。

> 历史存档：v0.1.36 之前本项目曾有专业版/客户版（Lite）双版本与授权码体系，
> v0.1.36 起合并为单一开源版本，相关实现已于 2026-10-29 从代码中物理删除。

## 可靠性设计

网关在「网页反代」这个天然不可靠的上游之上做的容错设计：

- **多账号自动换号**：请求失败按类型分诊——auth（凭证失效）自动排除换下一个
  账号、rate（限流）冷却、banned（封禁）长冷却、content（审核）直接返回；
  代码级异常（internal）不冷却账号不空转，直接把真实错误透给客户端。
- **两级选号**：健康号优先轮询，`health=error/expired` 的坏号只作全冷却时
  的兜底；重新登录或健康检查通过即恢复。
- **会话粘性**：同一段对话（Key+模型+首条 user/assistant 指纹）尽量固定
  同一上游账号，避免会话缓存跨号失效重发全量历史。
- **空响应兜底**：上游正常结束但零输出 → 弃会话全量重试一次；断流续写轮
  的接缝剪除保证剪掉的字节与客户端已有内容逐字相同，数学上不丢新内容。
- **断开止损**：客户端断开（取消/关闭）立即停止拉取上游流，不再白耗额度；
  用量按已见输出估算落库。
- **记账与请求解耦**：touch_key / 用量落库等簿记操作失败只记日志，绝不把
  已成功的对话变成 5xx。

## 开发记录

踩坑与实现细节的完整记录（博客）：

- [把网页版做成 API](https://duruoxian-blog.pages.dev/posts/webai2api)
- [让网页模型真的会调工具](https://duruoxian-blog.pages.dev/posts/webai2api-v3)

## 致谢与许可

DeepSeek 适配内核基于开源项目
[deepseek2api](https://github.com/safe049/deepseek2api) /
[deepseek2api-fixed](https://github.com/duruoxian/deepseek2api-fixed)
（MIT License），在其基础之上做了多账号、用量统计与网关层面的集成改造。

本项目的网关、面板、多账号等外层代码同为 MIT，详见 `LICENSE`。

发布产物的代码签名由 [SignPath Foundation](https://signpath.org) 免费提供：
*Free code signing provided by SignPath.io, certificate by SignPath Foundation.*
代码签名政策见 [CODE_SIGNING.md](CODE_SIGNING.md)。
