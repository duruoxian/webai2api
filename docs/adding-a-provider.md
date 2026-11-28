# 接入一个新网站

三步走完，工具调用与模型暴露自动继承，不需要写「工具调用」相关的任何代码。

## 1. 写 Transport（唯一要写代码的地方）

```python
from webai2api.transport import Event, GenericPseudoClient, Transport

class MySiteTransport:
    provider = "mysite"          # 账号表里的 provider 值
    native_tools = False         # 站点是否自己返回 tool_calls
    supports_image = False

    def login(self, account: dict) -> dict:
        """校验/刷新凭证，返回更新后的 account。
        扫码、webview、cookie 注入都行，只看结果。"""
        return account

    def ensure_session(self, conv_key: str):
        """按会话指纹取或建上游会话（有状态网页会话用得上，
        无状态 API 直接 return None 也可以）。"""
        return {"conv": conv_key}

    def send(self, session, text: str):
        """把文本发给上游，边收边 yield 归一事件。"""
        reply = "...上游返回的文本..."
        yield Event("text", delta=reply)
        yield Event("finish", reason="stop")

    def list_models(self) -> list[str]:
        """可选：站点当前可用的模型名。
        返回 None 表示不探测，框架会用本机用量/账号声明兜底。"""
        return ["mysite-1", "mysite-2"]
```

### 事件协议（只有四种）

| type | 字段 | 说明 |
|---|---|---|
| `text` | `delta` | 正文增量。流式扣留由框架做，直接给原文即可 |
| `reasoning` | `delta` | 思维链增量，不进正文 |
| `native_tool_calls` | `calls` | 仅 `native_tools=True` 的站点使用 |
| `finish` | `reason` | `stop` / `length` / `error` |

未知类型会被忽略（上游改版降级运行），不需要处理。

## 2. 挂上客户端与账号池

```python
# providers.py 里注册
self.mysite = build_mysite_pool(store, logger)        # 复用 GenericClientPool
# client_factory 里：
GenericPseudoClient(MySiteTransport(), logger)
```

`GenericPseudoClient` 构造时会自动调 `model_discovery.register_transport()`：
站点自报的模型进入 `/v1/models`，并自动补齐 `prefixes` / `fallbacks`
（这两项漏了会导致模型名路由回退到 deepseek，表现为「请求打到别的平台」）。

## 3. 声明工具 profile（可选）

不写也能跑——未注册的 provider 会拿到安全默认值（伪桥接 + 行内标记 + 一次一调用）。
要调行为就加一条：

```json
// data/tool_profiles.json
{
  "version": 1,
  "profiles": {
    "mysite": {
      "format": "marker",
      "marker": "<<<TOOL_CALL>>>",
      "result": "tag",
      "max_calls": 1
    }
  }
}
```

改完不用重启（内容签名热加载）。字段非法时整条丢弃并记 error，沿用内置值。

### 常改字段

| 字段 | 取值 | 用途 |
|---|---|---|
| `mode` | `pseudo` / `native` | 站点是否自己给 tool_calls |
| `format` | `marker` / `tag` / `dsml` / `json` | 注入时要求模型用哪种格式 |
| `accept` | 上面四种的数组 | 解析时接受哪些格式（可多于 `format`） |
| `result` | `tag` / `dsml` / `plain` | 工具结果回填形状 |
| `inject_scope` | `session` / `request` | 有状态会话 → session；无状态 API → request |
| `stream_mode` | `delta` / `snapshot` | 上游给增量还是全文快照 |
| `max_calls` | ≥1 | 一轮最多几个调用（默认 1，网页模型并行不可靠） |
| `tool_line_style` | `compact` / `verbose` / `json` | 工具清单的写法 |

## 自查清单

- [ ] `login` 失败要抛带 `status_code` 的异常，让账号池能进冷却
- [ ] `send` 的 `delta` 是**原文增量**，不要自己剥工具标记（框架统一扣留）
- [ ] 会话指纹用 `tool_bridge.conv_fingerprint(...)`，不要自己拼
- [ ] `list_models` 里自己吞掉网络异常（框架也会兜，但站点最清楚怎么降级）
- [ ] 有断流续写 / 服务端原生 tool_calls / 特殊鉴权刷新时，**不要**用
      `GenericPseudoClient`，参照 `adapters/kimi`、`adapters/chatglm` 自己写

## 验证

```bash
python -m pytest tests/test_transport_contract.py tests/test_tool_layer_matrix.py -q
```

契约测试里的 `FakeTransport` 就是最小可用示例，可以照抄。
