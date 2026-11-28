# 工具适配层与站点接入规范

- 日期：2026-11-28
- 状态：待评审
- 目标版本：0.2.0

## 1. 背景

当前接入 5 个上游（deepseek / chatglm / kimi / qwen / cantrust），工具调用能力分别落在：

| 位置 | 行数 | 工具实现方式 |
|---|---|---|
| `adapters/deepseek/services/tool_calling.py` | 1530 | 原生 DSML 内核 |
| `adapters/chatglm/client.py` | 1711 | 伪桥接 + 上游服务端原生 tool_calls part |
| `adapters/kimi/client.py` | 1607 | 伪桥接（DSML 优先） |
| `adapters/qwen/client.py` | 1551 | 伪桥接（Hermes `<tool_call>` 标签） |
| `adapters/cantrust/client.py` | 379 | 伪桥接（`<<<TOOL_CALL>>>` 标记） |
| `adapters/tool_bridge.py` | 1221 | 共享原语（解析/清洗/扣留/渲染） |

`tool_bridge` 已是格式无关的共享库，但**注入提示、格式选择、流式接线、多轮增量**四件事仍在各客户端手写。后果：接入一个新站点等于复制约 700 行接线代码，且同一处 bug 要修五遍。

## 2. 目标

1. **新站点接入成本**：实现一个 Transport（3 个必需方法）+ 一份 ToolProfile，工具调用零实现。
2. **工具层统一**：5 个现有适配器全部收编到同一套 ToolPipeline，行为不回归。
3. **站点模型识别**：新站点能通过 Transport 声明或探测自己的模型清单，自动进入 `models.json` 与 `/v1/models`。

## 3. 非目标

- 零代码接入（面板填域名自动适配协议）：不做。每站的上游协议、风控、登录态必须人工实现。
- 通用 middleware 链：不做。固定四步足够，不要抽象层数。
- 并行工具调用默认开启：默认 `max_calls=1`，由 profile 按站点放开。

## 4. 总体架构：三条接缝

```
客户端 (OpenAI / Anthropic)
        │
        ▼
┌───────────────────────────────────────────────┐
│ 框架层（已有）：账号池 / Key / 用量 / 健康 / 换号 │
└───────────────────────────────────────────────┘
        │  chat_completion(payload) / stream_chat_completion(payload)
        ▼
┌───────────────────────────────────────────────┐
│ ToolPipeline（新增）：注入 → 扣留 → 解析 → 回填  │  ← 接缝二
└───────────────────────────────────────────────┘
        │  归一化文本 / 工具结果
        ▼
┌───────────────────────────────────────────────┐
│ Transport（每站点一份）：登录 / 会话 / 发消息     │  ← 接缝一
└───────────────────────────────────────────────┘
        │  Event 流
        ▼
     上游网页
```

- **接缝一 Transport**：唯一需要为新站点写代码的地方。
- **接缝二 ToolProfile / ToolPipeline**：声明式配置 + 唯一编排实现。
- **接缝三 模型识别**：Transport 可选提供 `list_models()`，框架负责合并、缓存、暴露。

## 5. Transport 契约

### 5.1 必需方法

```python
class Transport(Protocol):
    provider: str                      # 如 "kimi"，同时作为账号表 provider 字段
    native_tools: bool = False         # 上游是否原生返回 tool_calls
    supports_image: bool = False

    def login(self, account: dict) -> dict:
        """校验/刷新凭证。返回更新后的凭证 dict（cookie / token / 过期时间）。
        扫码、webview、cookie 注入等形态由实现自己决定。"""

    def ensure_session(self, conv_key: str) -> Session:
        """按会话指纹取或建上游会话。conv_key 用 tool_bridge.conv_fingerprint 生成。"""

    def send(self, session: Session, text: str) -> Iterator[Event]:
        """向会话发一轮文本，产出归一化事件流。"""
```

### 5.2 可选方法

```python
    def list_models(self, account: dict | None = None) -> list[str] | None:
        """该站点当前可用的模型名。返回 None 表示不探测。"""

    def upload_image(self, session: Session, image: bytes, mime: str) -> str: ...

    def close(self) -> None: ...
```

### 5.3 Event 协议

所有站点的事件归一为四种：

```python
{"type": "text",      "delta": str}            # 正文增量
{"type": "reasoning", "delta": str}            # 思维链增量，不进正文
{"type": "native_tool_calls", "calls": list}   # 仅 native_tools=True 的站点
{"type": "finish",    "reason": str}           # stop | length | error
```

未识别的 type 由框架忽略并记 debug 日志，不抛错（上游改版时降级而非崩溃）。

### 5.4 新站点最小实现

```python
class MySiteTransport:
    provider = "mysite"
    native_tools = False

    def login(self, account): ...
    def ensure_session(self, conv_key): ...
    def send(self, session, text): ...
    def list_models(self, account=None): return ["mysite-1", "mysite-2"]
```

配合 `ToolProfile` 一条，即获得完整工具调用能力。**不需要写**：工具清单渲染、格式解析、流式扣留、结果回填、name/arg 归一、nudge 重试、多轮增量。

## 6. 模型识别

### 6.1 探测优先级

`Transport.list_models()` 由实现决定数据来源，推荐顺序：

1. 登录态可用时请求站点自身的模型接口（最准，但站点改版会失效）
2. 站点代码内的候选常量表（如 kimi 的 `_MODEL_CANDIDATES`）
3. 返回 `None`，交由框架用本机数据兜底（用量记录 + 账号声明）

### 6.2 框架职责

- `model_discovery.register_all()` 改为遍历已注册 Transport，统一生成发现器，删除 4 个手写 `discover_*` 函数。
- 发现结果合并进 `models.json` 的 `models[provider]`，**不覆盖用户手改的项与顺序**（现有 `discover_all` 行为保持）。
- 探测失败一律吞掉并保留现有配置，记 warning（现有行为保持）。
- `/v1/models` 与 `/admin` 模型下拉自动包含新站点的模型，无需额外登记。

### 6.3 新站点注册时必须自动登记的两项

现有代码里两个隐式依赖，新 provider 漏登记会静默出错：

1. `models_config.prefixes`：不登记则 `provider_for()` 兜底返回 `deepseek`。注册 Transport 时自动追加 `[provider, provider]` 前缀对。
2. `models_config.fallbacks`：不登记则 `default_model()` 取清单第一项，若清单为空返回空串。注册时自动写 `fallbacks[provider] = list_models()[0]`。

### 6.4 前缀匹配修正

`provider_for()` 现按 `prefixes` 顺序首个命中。改为**按前缀长度降序**匹配，避免新增的短前缀抢走已有长前缀（如将来出现 `q` 与 `qwen-max` 冲突）。

## 7. ToolProfile

### 7.1 Schema

```python
@dataclass(frozen=True)
class ToolProfile:
    provider: str
    mode: Literal["pseudo", "native"]          # 桥接 / 上游原生
    format: Literal["dsml", "tag", "marker", "json"]   # 注入时要求模型用哪种
    marker: str = "<<<TOOL_CALL>>>"            # format=marker 时使用
    tag: str = "tool_call"                     # format=tag 时使用
    accept: tuple[str, ...] = ("dsml", "tag", "marker", "json")  # 解析接受的全部格式
    result: Literal["tag", "dsml", "plain"] = "tag"    # 工具结果回填形状
    stream_mode: Literal["delta", "snapshot"] = "delta"  # 上游流是增量还是全文快照
    max_calls: int = 1                         # 一轮最多几个调用
    one_call_per_turn: bool = True             # 注入时是否约束一次一调用
    nudge: Literal["strict", "none"] = "strict"  # tool_choice=required 时的重试
    tool_choice_support: Literal["full", "none_only", "ignore"] = "full"
    reasoning_guard: bool = True               # 只认完整标记，思考通道不提取
```

**`format` 与 `accept` 分离**是核心设计：注入只给一种格式（模型照抄更稳），解析接受全部格式（模型写歪也不丢调用）。现有 `parse_tool_calls` 已经是四级兜底，`accept` 只是把它显式化、可配置。

### 7.2 内置 5 份

| provider | mode | format | result | max_calls | 备注 |
|---|---|---|---|---|---|
| deepseek | native | dsml | dsml | 1 | 包现有 1530 行内核，内部不动 |
| chatglm | pseudo | marker | tag | 1 | 优先采用服务端原生 tool_calls part |
| kimi | pseudo | dsml | dsml | 1 | DSML 优先，marker 兜底 |
| qwen | pseudo | tag | tag | 1 | Hermes `<tool_call>` |
| cantrust | pseudo | marker | tag | 1 | 纯标记桥接 |

### 7.3 数据覆盖

- 文件：`data/tool_profiles.json`，结构 `{"version": 1, "profiles": {"<provider>": {...}}}`
- 内置常量兜底；文件不存在/损坏/字段非法 → 回退内置，永不炸。
- 热加载：与 `models_config` 相同的「内容签名」策略（Windows mtime 精度不足）。
- 启动时校验：未知 `mode`/`format`、`max_calls < 1`、`accept` 为空 → 该条拒绝并记 error，面板「工具」页显示校验错误。

## 8. ToolPipeline

### 8.1 接口

```python
@dataclass
class Prepared:
    system_section: str   # 首轮并入 system 的工具清单与格式约束
    turn_text: str        # 本轮实际发给上游的增量文本

class ToolPipeline:
    def __init__(self, profile: ToolProfile, tools: list, tool_choice, messages: list): ...

    def prepare(self) -> Prepared:
        """返回本轮要发给上游的内容。
        首轮判定用 tool_bridge.is_first_turn(messages)（与现有语义一致）：
        first_turn=True  → system_section 非空（工具清单 + 调用格式约束）
        first_turn=False → turn_text 为工具结果回填的增量"""

    def feed(self, piece: str) -> str:
        """流式喂入，口径按 profile.stream_mode（delta=增量 / snapshot=全文快照），
        返回可安全下发的正文"""

    def finish(self, text: str, native_calls: list | None = None) -> list[dict]:
        """解析成标准 OpenAI tool_calls；native 站点直接用 native_calls"""

    def render_results(self, messages: list) -> str:
        """下一轮的增量文本（role=tool 消息 → 上游见过的形状）"""
```

### 8.2 状态机

```
idle ──prepare()──▶ preparing ──feed()*──▶ streaming ──finish()──▶ finished
                        │                      │
                        └──tools 为空或 tool_choice=none──▶ bypass（不注入不解析）
```

`bypass` 状态下 `feed` 原样透传，`finish` 返回空列表。

### 8.3 能力清单

全部由层统一提供，各站点不再实现：

1. 注入：工具清单渲染、一次一调用约束、`tool_choice` 三态（none / required / 指定函数）
2. 解析：DSML / tag / marker / 裸 JSON 四级兜底，按 `accept` 裁剪
3. 归一：工具名大小写与 `-`/`_`/`.` 互变；参数名按 schema 纠正（`path` → `filePath`）
4. 白名单：只放行 tools 清单声明过的名字，幻觉调用丢弃
5. 流式：多格式扣留器、半截标记回扣、接缝复读剪除
6. 容错：降级标记形态（吃字符 / 半角换全角 / 漏闭合）残片清洗
7. reasoning 隔离：思考通道只认完整标记，草稿调用不执行
8. 原生优先：`mode=native` 直接采用上游 tool_calls，不经过文本解析
9. 内置工具剥离：平台自带工具的裸调用 JSON 从正文剥除
10. nudge 重试：`tool_choice=required` 但未调用时追加严格指令重试一次

## 9. 迁移计划

每阶段独立可验收，验收标准：全量测试绿 + 该 provider 的 golden 回放一致。

| 阶段 | 内容 | 风险 |
|---|---|---|
| 0 | 新增 `ToolProfile` / `ToolPipeline` / profile 注册表 / 一致性测试，**不改任何客户端** | 低 |
| 1 | cantrust 迁移（379 行，最小） | 低 |
| 2 | qwen 迁移（`<tool_call>` 标签） | 中 |
| 3 | kimi 迁移（DSML + marker 兜底） | 中 |
| 4 | chatglm 迁移（marker + 服务端原生 part 优先） | 中 |
| 5 | deepseek 包 native 模式，随后删除与 `tool_bridge` 重复的 DSML 解析副本 | 高，见 10.1 |
| 6 | 新站点模板 `docs/adding-a-provider.md` + Transport 骨架生成脚本 | 低 |

阶段 5 的前置条件：先写出「新旧双跑对比」测试，同一输入下两条路径输出 diff 为零，才允许切换。

## 10. 风险

### 10.1 deepseek 原生内核（最高）
`tool_calling.py` 的 DSML 实现是 `tool_bridge` 的移植来源，也是最经实战验证的一份。切换策略：先包接缝（不改内部），再逐函数比对，最后删重复。任何一步 diff 不为零即回滚该阶段。

### 10.2 profile 数据写错静默失效
启动校验 + 面板错误提示 + 一致性测试覆盖每条内置 profile。

### 10.3 增量协议差异
各站会话语义不同（谁是 system、何时新建会话、能否复用）。边界：**pipeline 只负责把内容渲染成正确形状，会话生命周期归 Transport**。`conv_fingerprint` / `is_first_turn` 保持现有语义不变。

### 10.4 接入新站点时的模型识别失真
站点接口改版会让 `list_models()` 返回旧数据。策略：探测结果与用量记录合并去重，不删除任何已出现过的模型；面板显示「来源」（探测 / 用量 / 声明）。

## 11. 测试策略

1. **一致性矩阵**（新增）：`tests/test_tool_layer_matrix.py` —— 5 份 profile × 6 种畸形输出（DSML 降级 / 漏闭合 / 裸 JSON / 标记拆包 / 正文含调用 / 空结果），断言解析出的 `tool_calls` 符合预期。
2. **Golden 回放**（新增）：真实抓取的上游流存 `tests/fixtures/tool_streams/*.jsonl`，用 pipeline 重放，断言正文剥离与调用解析逐字一致。
3. **profile 校验**（新增）：非法 mode/format/max_calls/accept 被拒绝并回退内置。
4. **模型发现**（新增）：注册新 provider 后 `prefixes` / `fallbacks` 自动补齐；`provider_for` 长前缀优先。
5. **回归**：现有 73 个测试全部保持绿，不允许修改断言的「适配」。

## 12. 验收标准

1. 新站点只需 Transport（3 必需方法）+ 一条 profile，即可完成工具调用与模型暴露。
2. 5 个现有 provider 全部走 ToolPipeline，`tool_bridge` 中的格式解析不再被客户端直接调用。
3. 四份重复的实现（kimi / chatglm / qwen / cantrust 的注入与接线）删除，客户端只保留传输与站点特例。
4. `data/tool_profiles.json` 改动后热生效，无需重启。
5. 新增站点后 `/v1/models` 自动包含其模型，`/admin` 显示来源。
6. 全量测试绿，golden 回放一致。
