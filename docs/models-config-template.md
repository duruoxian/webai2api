# 模型清单配置模板

模型清单位于数据目录下的 `data/models.json`，**改完即时生效，不用改代码、不用重新打包、不用重启**。
现有文件请先备份再增量编辑，不要用这个最小示例覆盖已有的完整目录。

面板里也可以直接编辑：设置 → 模型页（「保存」写回本文件，「刷新模型」执行自动发现）。
下面保留兼容的 v1 模板；当前保存格式为 v2，使用 `schema_version`、`platforms` 和按模型 ID 索引的
`models` 记录。v2 的 `models` 是完整用户目录，省略或删除模型不会自动补回默认项，空目录也有效。

```json
{
  "version": 1,
  "models": {
    "deepseek": ["deepseek-chat", "deepseek-reasoner"],
    "chatglm": ["GLM-5.4", "GLM-5.3-Flash"],
    "kimi": ["kimi-k3", "kimi-k2.8", "kimi-k2.6"],
    "qwen": ["qwen3.7-plus", "qwen3.8-max", "qwen3.8-omni-flash"]
  },
  "internal_map": {},
  "aliases": {},
  "fallbacks": {
    "deepseek": "deepseek-chat",
    "chatglm": "GLM-5.4",
    "kimi": "kimi-k3",
    "qwen": "qwen3.7-plus"
  }
}
```

智谱目录默认 `GLM-5.4`，另保留 `GLM-5.3-Flash`。两者的网页版本选择参数已根据
2026-12-23 用户授权的官网两条新对话（快速档）核实，均回复 `OK`；证据范围仅为
官网快速档与版本参数映射，不代表本地网关或其余功能已通过验收。

## 字段说明

- **models**：对外模型清单。添加名字只完成目录注册，不代表 adapter 已实现该版本的上游选择参数，
  也不代表模型已通过真实生成验收。v2 记录的显式 `provider` 优先于名称前缀推断。
- **internal_map**：兼容的对外模型名 → 上游内部模型 ID 映射（例：`"kimi-k4": "k4-agent"`）。
  v2 对应模型记录的 `internal` 字段；具体字段是否生效由各 adapter 决定，不能把开放平台 API ID
  当成聊天网页内部 ID，也不能仅填入 GLM 名称就认为网页已切换版本。
- **aliases**：别名 → 对外模型名（例：`"latest": "kimi-k3"`），显式注册记录优先于兼容别名。
- **fallbacks**：兼容的平台默认模型；v2 对应 `platforms.<平台>.default_model`。
  这与出错后自动换模型的 `fallback_chains` / `fallback_policy` 不同，智谱故障自动降级保持关闭。
- **prefixes**（可选）：模型名前缀 → 平台的路由表，新增平台时可加。

## 智谱网页选模

网页将显示名和版本 selector 分开：`meta_data.selected_model` 独立于 `assistant_id`。
v2 的 `models.<模型 ID>.internal.selected_model` 现预置以下官网实证值：

| 模型 ID | `internal.selected_model` |
| --- | --- |
| `GLM-5.4` | `glm-5.4` |
| `GLM-5.3-Flash` | `glm-5.3-flash` |

来源为 2026-12-23 用户授权、已登录官网的两条新对话，均使用快速档并回复 `OK`。
两次请求均观察到 `assistant_id: "65940acff94777010aa6b796"`、
路径 `/chatglm/agent-api/chat/stream`、`chat_mode: "main_chat"` 与 `reasoning_effort: "low"`。
这些是官网观察值，不表示本地 adapter 的路径或模式已与官网一致。
同轮另通过日常 Magpie 后端为两型号各发送一条全新短文本请求，均 HTTP 200、回复 `OK` 并正常结束；
实际安装 EXE 的请求构造也已离线核对，会将上述 selector 写入 `meta_data.selected_model`。
深度、极致、工具调用、图像等功能未据此验证，不会因此设置通用 `verified` 或通过质量验收。

加载仅为已存在、显式 `provider: "chatglm"` 且仍属内置 ownership 的这两个记录，
在 selector 缺失、为 `null` 或空字符串时补入可信默认；不会补回已删除模型或空 v2 目录，
不会接管同名自定义 provider / ownership，也不会改写显式非空 selector。
adapter 按模型原样透传非空字符串；对象、数组、数字、布尔值或纯空白值仍报配置错误，
不会静默改用别的版本。其余未配置或为空的模型不新增请求字段，
不从模型名、`internal.id` 或 `chat_model_id` 猜 selector，因此不保证其实际版本与请求名一致。
旧内置型号迁移时不会把它的 selector、验证或质量验收证据当成新型号的证据。
离线回归只验证默认、受限迁移与配置到请求的映射，不替代真实功能验收。

公开字段证据：[官网选模组件](https://chatglm.cn/assets/ChatSender-FJDzJsiu.js)、
[官网聊天请求组件](https://chatglm.cn/assets/ChatList-B-7-PF3O.js)。这些资源可能随网页更新而变更。

## 容错

- 文件不存在或写坏 → 自动回退到代码内默认清单，服务不会崩。
- 未知模型可能按前缀路由到对应平台，但能路由不等于上游支持；是否可请求以及实际选择哪个版本，
  取决于 adapter 和网页参数，不能以响应回显的 `model` 名称作为验证证据。

## 自动发现

「刷新模型」从本机用量记录、账号配置、adapter 已知候选里聚合模型并合并进配置
（不覆盖已有项）。这是最安全的方式——网页版上游接口不公开且常改版，直接抓
上游既脆弱又容易触发风控。将来要接真正的上游接口，只需在 `model_discovery.py`
里注册一个新的 discoverer。
