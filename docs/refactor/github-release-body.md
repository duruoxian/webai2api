## 破坏性变更：移除 CanTrustAI

这一版把「第五家」整条链路拆掉。**没有 CanTrustAI 账号的用户无感；有 `ct-*` 模型名或用 `ctai_` Key 接入的用户需要迁移。**

| 项 | 变更前 | 变更后 |
|---|---|---|
| 供应商 | 5 家（含 `cantrust`） | **4 家**：DeepSeek / 智谱清言 / Kimi / 通义千问 |
| 默认模型 | 15（1+2+3+3+6） | **9**（1+2+3+3） |
| `ct-*` 六个模型 | `ct-deepseek-v4.1-flash`、`ct-glm-5.3-flash`、`ct-claude-haiku-5.5`、`ct-gpt-6-luna`、`ct-mimo-v2.6-flash`、`ct-hy3` | 从模型表、`/v1/models`、插件模型清单中消失 |
| `ct-` 前缀 | `MODEL_PREFIXES` 首位 | 前缀表无 `ct-`，不再路由 |
| 插件登录方式 | 4 个网页登录 + API Key | 只剩 4 个网页登录 |
| 面板平台下拉 | 含「CanTrustAI（API Key）」 | 只剩四家 + 自定义站点 |

### 升级指引

1. **只用网页版四家**：直接升级，无需操作。
2. **有 CanTrustAI 账号**：账号行会留在老库里但不再被使用（`provider=cantrust` 的孤儿行，无害；备份后可手动删）。API Key 列表里如有为该网关建的 Key，可一并删除。
3. **客户端里写了 `ct-*` 模型名**（ZCode / Claude Code / opencode 的 Agent 配置）：改成对应四家的模型名，例如 `deepseek-v4.1-flash`、`GLM-5.3`、`kimi-k3`、`qwen3.8-max`。

其余四家的线协议、SSE 事件序列、工具调用语义、Anthropic 兼容层**完全不变**。

### 其他

- 代码版本号：`0.1.53` → **`0.1.54`**（`webai2api/__init__.py`）
- 插件版本：`0.2.11` → **`0.3.0`**（破坏性变更，升 minor）
- sidecar 版本：`0.1.25` → **`0.1.26`**（本 Release 的资产）
- 面板与打包产物同步：`webai2api/web/index.html` 与 `plugin/bin` 已无 `cantrust` 字样
- 文档：README / README_EN / 插件 README / 历史设计稿中的相关条目已清理

### 资产

- `webai2api-sidecar-win64.zip` —— 插件首次使用自动下载的 sidecar（解压后 `webai2api.exe`，无需安装 Python）
- SHA-256：`bf63755af355f530534beab87f9e54dc4b5ac5764dbb0ef5394df3053bcd268f`（37 MB）

> 桌面版（独立 exe）仍停在 v0.1.53，不再更新；新功能只进 Magpie 插件版。