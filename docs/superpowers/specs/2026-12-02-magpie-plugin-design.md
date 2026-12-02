# webai2api × Magpie 插件化重构方向（设计草案）

> 状态：**草案，待评审**（本分支只提交方向与设计，不动产品代码）
> 日期：2026-12-02
> 分支：`feat/magpie-plugin`
> 基线：`main @ 93b035a`（GitHub Latest 仍为 v0.1.53，未发版）
> 相关外部文档：
> - Magpie 插件开发（中文）：https://usemagpie.ai/docs/zh/plugins.html
> - Magpie 插件（英文）：https://usemagpie.ai/docs/plugins
> - Magpie 仓库：https://github.com/yetone/magpie

---

## 0. 一句话方向

把 webai2api 从一个「独立软件 + 独立面板 + 独立托盘」改造成 **Magpie 的供应商插件**：
Magpie 负责界面、账号、路由、用量与生命周期；webai2api 的内核（五家网页版适配器 +
统一工具层 + 会话池）以 **本地 sidecar** 的形式被插件托管，不再单独启动、不再保留面板。
插件本身**不含任何自建 UI/页面**，一切管理动作都在 Magpie 原生界面完成。

---

## 1. 需求（用户口述转译）

用户原话要点：

> 「我在 magpie 里面填上我的 webai2api 提供商，他能自己识别我的 webai2api 里面反代的模型，
> 然后用量之类的在 magpie 里面看，我用 webai 里面的模型的时候，我不用在电脑上自己打开这个
> 反代软件，只需要打开 magpie 即可，能在 magpie 里面看到我的网页版供应商比如 deepseek 这样的
> 网页版对话 AI 和 antrustAI 这种有自己的 api key 但是使用起来我要自己配置调用工具的。
> 我觉得这个东西你可以把它变成一个插件。我甚至可以在 magpie 里面添加各种网页版软件。」

转译为可验收的 6 条：

| # | 需求 | 验收方式 |
|---|---|---|
| R1 | Magpie 自动识别 webai2api 反代出的模型，不用手填模型列表 | 供应商下模型列表自动出现；新增/下线模型无需改 Magpie 配置 |
| R2 | 用量在 Magpie 里看 | Magpie 用量页有调用数/token/费用；账号卡片有套餐/额度窗口 |
| R3 | 只开 Magpie，不单独启动反代 | 插件宿主启动即拉起 sidecar；无托盘、无开机自启、无独立面板 |
| R4 | 网页版供应商成为一等公民 | DeepSeek / GLM / Kimi / Qwen / CanTrustAI 以供应商条目出现，有登录、账号、模型、健康状态 |
| R5 | webai2api 变成插件 | 以 Magpie 插件形式安装/更新；原管理面板不保留 |
| R6 | 能在 Magpie 里添加各种网页版站点 | 自定义站点（OpenAI 兼容 / HAR 录制）通过插件配置或登录流程接入 |

已拍板：
- 原 webai2api 管理面板 **不保留**（headless 化）。
- 形态是 **Magpie 插件**，不是继续做独立客户端。
- **不新增任何自建 UI**：插件不写自己的页面/面板，登录、账号、模型、用量全部用 Magpie 原生界面。
- 插件层保持精简：只做适配（声明供应商/登录编排/请求转发/用量上报/进程拉起），不引入前端依赖。

---

## 2. 现状盘点

### 2.1 代码规模

`webai2api/` 约 **27,500 行 Python**，主要模块：

| 模块 | 行数 | 职责 |
|---|---:|---|
| `adapters/deepseek/services/deepseek_client.py` | 3,416 | DeepSeek 网页版协议（含 native 工具调用） |
| `admin_api.py` | 1,778 | 管理面板 API（登录、账号、Key、用量、设置） |
| `adapters/chatglm/client.py` | 1,725 | 智谱清言网页版 |
| `adapters/kimi/client.py` | 1,620 | Kimi 网页版（Connect 协议） |
| `adapters/qwen/client.py` | 1,583 | 通义千问网页版（WebView2 中继） |
| `adapters/deepseek/services/tool_calling.py` | 1,542 | DSML 工具调用内核 |
| `adapters/tool_bridge.py` | 1,312 | 工具桥接（历史/结果渲染） |
| `gateway.py` | 1,226 | OpenAI / Anthropic 兼容网关 |
| `qwen_relay.py` | 1,172 | 千问 WAF 浏览器中继 |
| `store.py` | 800 | SQLite 存储（账号/会话/统计/Key） |
| `tools/pipeline.py` 等 | — | 统一工具层（注入/解析/预算/自愈） |

测试基线：**865 passed**（已知 flaky：`test_gwfix_1102` 两个 relay 用例）。
这些适配器是长期逆向与实测的成果，**不是可以随手重写的代码**。

### 2.2 现有对外接口（插件可直接复用）

| 接口 | 用途 |
|---|---|
| `GET /health` | 健康检查 |
| `GET /v1/models` | 模型列表 |
| `POST /v1/chat/completions` | OpenAI 兼容对话（含流式/工具调用） |
| `POST /v1/messages` | Anthropic Messages 兼容 |
| `GET /admin/api/state` | 账号/供应商/用量/设置聚合 |
| `POST /admin/api/login` / `accounts` / `accounts/{id}/login` | 登录与账号管理 |
| `POST /admin/api/providers/custom` | 自定义 OpenAI 兼容站点接入 |
| `POST /admin/api/recorded/inspect` / `create` | HAR 录制式站点接入 |
| `POST /admin/api/settings`、`GET /admin/api/risk`、`GET /admin/api/usage/export` | 设置、风险、用量 |
| `GET /admin/api/keys/*` | 网关 Key 与用量 |

### 2.3 与目标的差距

- 独立进程 + 托盘 + 开机自启 + 自带面板 → 用户要「只开 Magpie」。
- 模型列表要手工在 Magpie 里维护 → 用户要自动发现。
- 用量在自家面板 → 用户要在 Magpie 里看。
- 账号登录要开自家面板 → 用户希望在 Magpie 供应商行里登录。
- 没有 Magpie 插件形态 → 用户要插件化、可扩展自定义站点。

---

## 3. Magpie 插件机制（事实摘要）

来源：官方插件文档（2026-12 抓取）。只列与本项目相关的部分。

### 3.1 形态与运行

- 插件 = **npm 包 / git 仓库 / 本地文件夹**；入口解析与 OpenCode v1 一致。
- 所有插件跑在**同一个 Bun 宿主进程**里，magpie 通过 stdin/stdout 每行一条 JSON 通信。
- 插件函数：`async (input, options) => hooks`
  - `input`：`{ client, project, directory, worktree, serverUrl, $, magpie }`
  - `$` 是 Bun 的 shell，**可以启动子进程**（这是 sidecar 方案的关键）。
  - `options`：`plugins.json` 里该项的 `options`，可由用户/插件页面修改。
- 钩子集合：`{ config?, auth?, provider?, "chat.headers"? }`；导出多个函数即可一个插件提供多个供应商。
- 安装：`magpie plugin add ./folder`（就地加载）、npm 包或 `github:owner/repo`。
- 配置目录保存：`plugins.json`、`plugins/`、`plugin-auth.json`（登录信息，权限 600）、
  `plugin-providers.json`（上次列出的供应商与模型缓存）。

### 3.2 供应商与模型

`config` 钩子声明供应商：

```js
config: async (cfg) => {
  cfg.provider ??= {}
  cfg.provider["webai-deepseek"] ??= {
    name: "DeepSeek 网页版",
    npm: "@ai-sdk/openai-compatible", // chat completions
    api: "http://127.0.0.1:18321/v1", // 实际由 loader.baseURL 覆盖
    models: {
      "deepseek-chat": {
        name: "DeepSeek Chat",
        limit: { context: 1000000, output: 384000 },
        tool_call: true,
        reasoning: false,
      },
    },
  }
}
```

`provider.models(provider, { auth })` 每个账号调用一次，可按账号返回不同模型；
失败时返回原列表或抛错，magpie 保留旧列表。

模型支持 magpie 扩展字段：`free`、`rate`、`rateWas`、`tag`（如「1M 上下文」「能看图」）。

### 3.3 登录

`auth` 钩子：`{ provider, methods, loader, usage?, refresh?, refreshLead?, checkin?, action?, icon?, maxConcurrency? }`

两种登录方式：

| 方式 | 形态 | 适用 |
|---|---|---|
| `{ type: "api" }` | 输入 API Key，可带 `prompts` 先问参数 | CanTrustAI、自定义 OpenAI 兼容站点 |
| `{ type: "oauth" }` | `authorize()` 返回 `{url, instructions, method, callback}`；magpie 打开 URL/展示说明，`callback` 轮询完成 | 网页版扫码/浏览器登录、设备码 |

`authorize(inputs, { signal })` 里可以启动子进程、发网络请求；`callback` 可以轮询本地 sidecar 的登录状态。
登录成功保存为 `{type:"oauth", access, refresh, expires, accountId, ...}`，或 `{type:"api", key, ...}`。
重新登录同 `accountId` 会替换旧账号；一个供应商可登录多个账号（`id#xxxxxx`）。

### 3.4 请求转发

`loader(getAuth, provider)` 每账号运行一次，返回 `{ baseURL, apiKey, headers, fetch }`。
`fetch(input, init)` 拿到的是**已经转换成模型 API 格式**的请求，返回 `Response` 即可，
流式逐块透传。非 2xx 原样交给网关：429/5xx 触发换账号/换模型，401 标记登录失效，
403/404 表示「这个账号不能用这个模型」。

### 3.5 用量、签到、卡片操作

- `auth.usage(getAuth, provider)` 返回 `{ plan, user, until, renew, balance, error, windows[], resets, actions[] }`，
  magpie 显示在账号卡片、`magpie quota`、`GET /v1/magpie/quotas`。
- `windows[]` 支持 `used`（百分比）、`amount/limit/unit`、`resetsAt/span`、`display`、`aside`（不影响路由）、
  `family/pool`（共用额度分组）等。**没有真实用量时不要传 `used=0`**。
- `auth.checkin` 每日签到；`auth.action` 卡片按钮（最多 4 个）。
- 网关自身还会统计调用数/token/费用，这是 Magpie 用量页的天然数据源。

### 3.6 页面与面板（有边界）

- 插件可以在 Magpie 窗口里加自己的页面（`magpie.page`），也可以往供应商编辑页/用量页塞面板（`magpie.panels`）。
- **页面运行在沙箱里：`connect-src 'none'`，不能 fetch/WebSocket/表单**；只能：
  - `magpie.read("usage:summary", {period})`：调用数、错误数、token、费用、Top 模型；
  - `magpie.read("providers:list")`：供应商 id/名字；
  - `magpie.options.get/set`：读写自己的插件选项；
  - `magpie.onAction`：菜单项回调。
- 所以**页面只能做展示与选项编辑，不能直接调 sidecar**。账号登录/管理仍走 Magpie 原生登录流程。

### 3.7 生命周期与兼容性

- 添加/移除/更新/开关插件都会重启插件宿主；终端里每条 `magpie` 命令启动自己的宿主。
- 插件包 `package.json` 可写 `magpie.maxConcurrency`（1–1000），用户设置优先。
- 钩子版本差异：示例在 v0.1.676 跑通；`cardActions` 从 v0.1.5169 起才显示。
  **目标 Magpie 版本需要在 M0 里实测确认**（用户当前版本待读）。

---

## 4. 三条技术路线

### 路线 A：全量 TypeScript/Bun 重写（不推荐）

把 27.5k 行 Python 适配器、工具层、会话池全部移植成 TS，插件直接实现所有上游协议。

- 优点：单进程、单语言、分发最干净，无 sidecar。
- 缺点：工作量以月计；DeepSeek DSML、Kimi Connect、千问 WebView2 中继、工具自愈等细节
  全部要重验；865 个测试基线作废；逆向协议随时变化，回归风险极高。
- 结论：**不作为第一版**。可作为长期终态，逐模块迁移。

### 路线 B：薄插件壳 + Python 内核 sidecar（推荐）

插件只做「Magpie 适配层」：声明供应商/模型、登录编排、请求转发、用量上报、生命周期管理；
真正的网页协议、工具层、账号池仍在 Python 内核里，以 loopback HTTP 被插件调用。

- 优点：
  - 复用全部已验证的适配器与测试，**行为不变**；
  - 工期可控（插件层约 1–2k 行 TS/JS + Python 少量 headless 接口）；
  - 满足全部 6 条需求；
  - 后续可以按模块把热点迁到 TS（路线 C），不影响插件接口。
- 缺点：
  - 多一个本地进程；需要处理启动、端口、健康、孤儿进程；
  - 分发包体积（Python 内核）比纯 JS 大。

### 路线 C：混合渐进（B 起步）

先按 B 交付；随后按优先级把「模型发现、用量、简单 OpenAI 兼容站点」迁到插件内直连，
网页版重协议继续留在 Python。插件接口不变，迁移对用户透明。

**推荐：B 起步，保留 C 的演进空间。**

| 维度 | A 全量重写 | B 薄壳 + Python | C 混合 |
|---|---|---|---|
| 首版工期 | 数周–数月 | 约 1–2 周（含联调） | 同 B，后续增量 |
| 回归风险 | 高 | 低（复用 865 测试） | 低 |
| 分发复杂度 | 低 | 中（sidecar） | 中 |
| 满足 R1–R6 | 是 | 是 | 是 |
| 长期维护 | 单栈 | 双栈 | 双栈收敛 |

---

## 5. 推荐架构（路线 B）

### 5.1 组件图

```
┌──────────────────────────── Magpie 桌面端 ────────────────────────────┐
│  Agent (ZCode/Claude/Codex/…)                                         │
│        │  <provider>/<model>                                          │
│        ▼                                                              │
│  Magpie 网关 127.0.0.1:3425（协议转换/多账号/故障切换/用量统计）        │
│        │  hooks: config / auth / provider.models / auth.usage …        │
│        ▼                                                              │
│  webai2api Magpie 插件（Bun 宿主内，JS/TS）                            │
│   ├─ 供应商声明：webai-deepseek / webai-glm / webai-kimi / …           │
│   ├─ 登录编排：api-key 或 oauth → 调 sidecar 登录助手 → 轮询状态       │
│   ├─ 请求转发：loader.fetch → http://127.0.0.1:<port>/v1/…             │
│   ├─ 用量上报：auth.usage → sidecar /internal/usage                    │
│   └─ 生命周期：ensureSidecar() 启动/复用/健康检查                       │
│        │  loopback + 内部 Bearer                                      │
│        ▼                                                              │
│  webai2api 内核 sidecar（Python，headless）                            │
│   ├─ 五家网页版适配器（deepseek/chatglm/kimi/qwen/cantrust）           │
│   ├─ 自定义 OpenAI 兼容站点 + HAR 录制站点                             │
│   ├─ 统一工具层 tools/pipeline.py                                      │
│   ├─ 账号池 / 会话池 / SQLite store                                    │
│   └─ 新增 /internal/* 内部接口（登录、用量、绑定账号）                  │
│        │                                                              │
│        ▼                                                              │
│  上游网页版（chat.deepseek.com / chatglm.cn / kimi.com / qwen.ai …）   │
└───────────────────────────────────────────────────────────────────────┘
```

### 5.2 供应商划分

**每个平台一个 Magpie 供应商**，而不是所有模型塞进一个供应商：

| Magpie provider id | 显示名 | 登录方式 | 模型来源 |
|---|---|---|---|
| `webai-deepseek` | DeepSeek 网页版 | oauth（浏览器/WebView 登录） | `deepseek-chat` / `deepseek-reasoner` |
| `webai-glm` | 智谱清言 | oauth | `GLM-5.3` / `GLM-5.3-Flash` |
| `webai-kimi` | Kimi | oauth（Connect 协议） | `kimi-k3` / `kimi-k2.8` / `kimi-k2.6` |
| `webai-qwen` | 通义千问 | oauth（WebView2 中继） | `qwen3.7-plus` / `qwen3.8-max` / `qwen3.8-omni-flash` |
| `webai-cantrust` | CanTrustAI | api-key 或 oauth（按 sidecar 现状） | `ct-*` 六个模型 |
| `webai-<site>` | 自定义站点 | api-key（OpenAI 兼容）/ HAR 向导 | 站点模型列表 |

理由：
- Magpie 的账号、配额、故障切换是**按供应商**组织的；不同平台登录态互不相干，拆开最自然。
- 避免与 Magpie 内置预设 id（`deepseek`、`openai` 等）冲突；官方文档说明冲突会变成 `<id>-plugin`。
- 一个插件导出多个函数即可提供多个供应商，安装仍是一个包。

Agent 侧模型名示例：`webai-deepseek/deepseek-chat`、`webai-cantrust/ct-glm-5.3-flash`。

### 5.3 账号模型（关键映射）

- **一个 Magpie 账号 ↔ 一个 sidecar 账号**。
- 登录成功时，sidecar 返回自己的账号 id；插件保存到 Magpie 的 `plugin-auth.json`：
  `{ type: "oauth", access: "<sidecar-account-id>", accountId: "<显示名>", expires: 0 }`
  或 `{ type: "api", key: "<site-key>", metadata: { account: "<sidecar-account-id>" } }`。
- `loader` 的 `fetch` 带内部头 `X-WebAI2-Account: <sidecar-account-id>`；
  sidecar 网关用现有的 `pick_by_id` 逃生门固定到该账号（已有实现）。
- 这样 Magpie 的多账号、轮换、健康标记语义与 sidecar 账号池一一对应，不引入第二套账号体系。

### 5.4 模型发现（R1）

- 插件 `provider.models(provider, {auth})` 调 sidecar `GET /v1/models?platform=<id>&account=<id>`；
- sidecar 返回该平台当前可用模型（来自 `data/models.json` + 账号实测）；
- 映射为 OpenCode Model：`{id, name, limit, tool_call, reasoning, modalities, cost?}`；
- sidecar 不可达时返回 `config` 里的静态兜底列表，Magpie 保留旧列表，不白屏。

### 5.5 用量（R2）

两层数据：

1. **Magpie 网关自带统计**：调用数、错误数、token、费用——插件一接入就有，无需额外工作。
2. **账号级套餐/额度**（`auth.usage`）：
   - sidecar 新接口 `GET /internal/usage?account=<id>` 返回：
     - 今日请求数（`display: "123 次"`，`aside: true`，不影响路由）；
     - 有真实额度的平台（如 CanTrustAI）返回 `used/limit/resetsAt`；
     - 网页版无公开额度时**不伪造 `used`**，只给 `display`；
   - 支持 `auth.action`：`relogin`（重新登录）、`checkin`（签到）、`open-panel`（可选，打开站点官网）。

### 5.6 登录（R4）

- **API Key 类**（CanTrustAI / 自定义站点）：`{ type: "api", label, placeholder, prompts }`。
  - 自定义站点可先问 `baseURL`、`model`、`tool_proto`，`authorize()` 调 sidecar
    `POST /admin/api/providers/custom` 建站点并返回账号 id。
- **网页版类**：`{ type: "oauth", label: "登录 DeepSeek 网页版", authorize }`：
  1. `authorize()` 调 sidecar `POST /internal/login/start {platform}`；
  2. sidecar 启动现有登录助手（`login_webview.py` / Playwright；有头窗口），返回 `loginSessionId`；
  3. 插件返回 `{ url: "http://127.0.0.1:<port>/internal/login/<sid>", instructions: "请在弹出的窗口完成登录", method: "auto", callback }`；
  4. `callback()` 轮询 `GET /internal/login/status/<sid>`，成功后返回
     `{ type: "success", access: <accountId>, accountId: <昵称>, expires: 0 }`。
- 登录过期：请求返回 401 → Magpie 标记账号；`auth.refresh` 可选地调 sidecar 检查会话，
  失败抛 `{ signIn: "expired" }`，引导用户点卡片上的「重新登录」。
- 已知体验缺口：网页登录会弹一个独立浏览器/WebView 窗口，**不是完全嵌在 Magpie 里**。
  这是插件 API 的边界，M0 要验证是否有更优解。

### 5.7 生命周期（R3）

- 插件加载时 `ensureSidecar(input)`：
  1. 读插件选项 `port`（默认 `18321`）与数据目录（`input.directory + "/webai2api"`）；
  2. `GET /health` 探测；已在跑且版本匹配 → 复用；
  3. 不在跑 → 用 `input.$` / `Bun.spawn` 启动 `webai2api --headless --port <port> --data-dir <dir>`；
  4. 轮询 `/health` 最多 15s；失败则记录日志并在 `provider.models` 返回兜底列表；
- 不做「退出时杀进程」的强依赖（宿主重启机制不保证钩子）；sidecar 自身加空闲退出/单实例锁，
  端口被占时先探测是否为本项目实例，避免重复启动。
- 日志：sidecar 输出重定向到数据目录 `logs/`，插件用 `client.app.log` 记关键事件。
- **不保留**：托盘、开机自启、Web 面板；`--headless` 下 `/admin` 不注册，静态资源不打包。

### 5.8 自定义站点（R6）

分两档：

1. **OpenAI 兼容站点（有 Key）**：插件登录 `prompts` 收集 `baseURL`、`apiKey`、`model`、`tool_proto`，
   `authorize()` 调 sidecar 现有 `POST /admin/api/providers/custom`；成功后该站点成为一个
   `webai-<slug>` 供应商，模型来自站点 `/models` 或手填。
2. **纯网页版站点（无 API）**：HAR 录制流程需要文件与多步交互，插件 `prompts` 无法完整承载。
   方案：登录 method 里问「HAR 文件路径」→ `authorize()` 调 sidecar
   `POST /admin/api/recorded/inspect` 自动选第一个候选 → 再问「站点 ID/模型名」→ `create`。
   复杂场景仍保留一条 CLI 命令作为逃生门（`magpie plugin options` 或 sidecar CLI），
   不作为主路径。

### 5.9 不新增自建 UI（精简原则）

- **不做插件页面（`magpie.page`），不做供应商面板（`magpie.panels`）。**
- 所有管理动作都落在 Magpie 原生界面：
  - 登录/重登：供应商行的登录按钮（auth methods）；
  - 账号与健康：Magpie 账号卡片；
  - 模型：供应商编辑页自动列出的模型；
  - 用量/额度：Magpie 用量页 + 账号卡片（auth.usage）；
  - 启停/并发/代理：Magpie 供应商设置。
- 理由：插件页面沙箱不能联网、不能触达 sidecar，做出来也只能展示静态信息，
  纯属重复 Magpie 已有能力，违背「不臃肿」。
- 插件代码只保留：`config`、`auth`（methods/loader/usage/refresh/checkin/action）、
  `provider.models`、sidecar 生命周期。没有前端资源、没有路由、没有模板。

### 5.10 打包与分发

- 插件包名（待定）：`magpie-webai2api` 或 `@duruoxian/magpie-webai2api`。
- 开发期：`magpie plugin add ./plugin`（本地文件夹直接加载）。
- 分发期两种：
  - **A**：npm 包内直接带 PyInstaller 单文件内核（体积大，但离线可用）；
  - **B**：首次运行时从 GitHub Releases 下载对应版本内核（带 SHA256 校验），插件包保持轻量。
- 推荐 **B**，与现有 `build-release.cmd`/CI 发布链复用；内网/离线场景退回 A 或本地路径选项。
- 版本策略：插件版本与内核版本绑定（`/health` 返回版本，插件校验不匹配则提示更新）。

---

## 6. 分阶段计划

### M0：可行性 spike（先验证，不写产品代码）

目标：用最小插件证明「Magpie 插件 → Python sidecar → 真实网页版模型」链路成立。

1. 在 `plugin/` 写一个最小插件：一个供应商 `webai-deepseek`，`config` + `auth(api)` + `loader.fetch` 转发到本地 8800；
2. `magpie plugin add ./plugin`，在沙箱 HOME 里 `magpie plugin login` / `provider test`；
3. 验证：模型出现、对话可用、流式可用、用量出现；
4. 验证 oauth 登录编排（启动 sidecar 登录助手 + callback 轮询）；
5. 记录 Magpie 版本、钩子兼容性、插件页面限制。

**产出**：一份 spike 记录 + 是否继续 B 路线的结论。

### M1：内置平台全量 + headless（核心交付）

1. sidecar 增加 `--headless`：禁用托盘/自启/面板，`/admin` 不注册；
2. 新增 `/internal/*`：`login/start|status|cancel`、`usage`、`accounts`、`bind`、`refresh`、`checkin`；
3. 插件实现 5 个内置供应商（deepseek/glm/kimi/qwen/cantrust）+ 多账号映射 + 用量 + 卡片操作；
4. 删除/停用旧面板相关入口；启动脚本改为 Magpie 插件托管；
5. 端到端验收 R1–R5。

### M2：自定义站点 + 页面 + 分发

1. OpenAI 兼容站点登录向导（prompts → `/admin/api/providers/custom`）；
2. HAR 站点接入的插件化路径（路径输入 + inspect/create）；
3. 打包：内核下载/校验；npm 包与本地安装文档；
4. 端到端验收 R6。

### M3：可选演进（路线 C）

- 把「模型发现、用量、简单 OpenAI 兼容站点」迁到插件内直连，减少 sidecar 依赖；
- 网页版重协议继续留在 Python，直到有明确收益再迁。

---

## 7. 测试与验收

### 7.1 测试分层

| 层 | 内容 |
|---|---|
| Python 单测 | 现有 865 项基线保持；新增 `/internal/*` 接口的单测 |
| 插件单测 | `bun test`，mock sidecar（fetch stub）；覆盖 config/auth/models/usage |
| 沙箱集成 | `HOME=$(mktemp -d)` + `MAGPIE_ADDR=127.0.0.1:3499`，`magpie plugin add/login/provider test/quota` |
| 真机 E2E | Windows + 真实 Magpie + 真实网页版账号；验证流式、工具调用、多账号、限流切换 |

### 7.2 验收清单（对应 R1–R6）

- [ ] R1：新登录一个平台账号，Magpie 供应商下模型自动出现；sidecar 增删模型后 Magpie 列表跟随。
- [ ] R2：用量页有调用/token/费用；账号卡片显示今日请求与可用额度；`magpie quota` 有输出。
- [ ] R3：只启动 Magpie，插件自动拉起 sidecar；不点任何 webai2api 快捷方式即可对话。
- [ ] R4：五个平台各自成为供应商条目，可独立登录/停用/查看健康；401 正确标记需重登。
- [ ] R5：`magpie plugin add` 安装；无独立面板/托盘、无插件自建页面；更新插件即更新整包。
- [ ] R6：添加一个 OpenAI 兼容站点与一个 HAR 站点，均能出现在供应商列表并对话。

---

## 8. 风险与未决问题

| # | 风险/未知 | 影响 | 缓解 |
|---|---|---|---|
| 1 | 无自建 UI，所有状态必须能用 Magpie 原生界面表达 | 个别 sidecar 指标可能无处展示 | 只保留 Magpie 已有语义（账号/模型/用量/健康）；不为此加 UI |
| 2 | 网页登录需要独立浏览器/WebView 窗口 | 体验不如「全内嵌」 | M0 实测；必要时用系统浏览器 + 回跳 |
| 3 | sidecar 生命周期（孤儿进程/端口冲突/重复启动） | 资源泄漏、连错实例 | 单实例锁 + `/health` 版本校验 + 空闲退出 |
| 4 | Magpie 版本/钩子差异 | 部分能力不可用 | 目标版本实测；`cardActions` 等做能力探测 |
| 5 | 分发包体积/下载失败 | 首次体验 | 内核按需下载 + SHA256；本地路径兜底 |
| 6 | 网页版风控/协议变化 | 适配器失效 | 复用现有会话池/重试/风险指标；不承诺绕过风控 |
| 7 | 双栈维护成本 | 长期负担 | 接口层稳定；M3 逐步迁移热点 |
| 8 | 安全：loopback 内部接口 | 本机其他进程可访问 | 随机 Bearer + 仅 127.0.0.1 + 数据目录权限 |
| 9 | 插件与 OpenCode 兼容性 | 同一插件可能被 OpenCode 加载 | 钩子按 OpenCode v1 写；magpie 专属字段做可选 |

### 需要拍板的小问题（有默认建议）

1. **插件包名/供应商 id 前缀**：默认 `magpie-webai2api`，id 用 `webai-*`。
2. **分发方式**：默认「插件轻量 + 首次下载内核」；如果你要完全离线，改内置内核。
3. **登录窗口**：默认复用现有 WebView2/Playwright 登录助手（独立窗口）；M0 再评估内嵌方案。
4. **旧面板去留**：`--headless` 下完全不注册 `/admin`，也不保留任何插件自建面板；调试只走日志与命令行。

---

## 9. 本分支的下一步

1. 你审阅本设计（重点：路线 B 是否认可、供应商拆分、登录体验、分发方式）。
2. 评审通过后，按项目惯例写实施计划 `docs/superpowers/plans/2026-12-02-magpie-plugin.md`。
3. 先做 M0 spike，再进入 M1；每个里程碑单独提交，不提前发版。

> 本分支当前**只有文档**，没有产品代码改动。
