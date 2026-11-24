# 模型清单配置模板

把下面的内容保存为 `data/models.json`（数据目录下），即可自定义模型清单，
**改完即时生效，不用改代码、不用重新打包、不用重启**。

面板里也可以直接编辑：设置 → 模型页（「保存」写回本文件，「刷新模型」自动补齐）。

```json
{
  "version": 1,
  "models": {
    "deepseek": ["deepseek-chat", "deepseek-reasoner"],
    "chatglm": ["GLM-5.3", "GLM-5.3-Flash"],
    "kimi": ["kimi-k3", "kimi-k2.8", "kimi-k2.6"],
    "qwen": ["qwen3.7-plus", "qwen3.8-max", "qwen3.8-omni-flash"]
  },
  "internal_map": {},
  "aliases": {},
  "fallbacks": {
    "deepseek": "deepseek-chat",
    "chatglm": "GLM-5.3",
    "kimi": "kimi-k3",
    "qwen": "qwen3.7-plus"
  }
}
```

## 字段说明

- **models**：对外模型清单。上游出了新模型，直接把名字加进对应平台数组即可。
  客户端请求这个模型时不会被判"不存在"，会透传给上游。
- **internal_map**：对外模型名 → 上游内部模型 ID。一般只有 Kimi 需要
  （例：`"kimi-k4": "k4-agent"`）；DeepSeek / GLM / Qwen 原样透传，留空即可。
- **aliases**：别名 → 对外模型名（例：`"latest": "kimi-k3"`）。
- **fallbacks**：某平台的兜底/最新模型；未知模型按前缀路由到该平台时会参考它。
- **prefixes**（可选）：模型名前缀 → 平台的路由表，新增平台时可加。

## 容错

- 文件不存在或写坏 → 自动回退到代码内默认清单，服务不会崩。
- 未知模型不会直接报错：按前缀路由到对应平台并透传，让刚出的新模型先能用。

## 自动发现

「刷新模型」从本机用量记录、账号配置、adapter 已知候选里聚合模型并合并进配置
（不覆盖已有项）。这是最安全的方式——网页版上游接口不公开且常改版，直接抓
上游既脆弱又容易触发风控。将来要接真正的上游接口，只需在 `model_discovery.py`
里注册一个新的 discoverer。
