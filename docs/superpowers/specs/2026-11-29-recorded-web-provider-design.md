# 录制式网页版站点接入（Recorded Web Provider）— 设计文档

> 历史文档：其中一个上游平台已于 2026-12-19 从下一版移除，相关条目已清理。

日期：2026-11-29 ｜ 状态：待用户审阅 ｜ 作者：ZCode（全权委托批次）
前置侦察：本文所有"现状"均经代码核实（路径:行号见文中）。

## 0. 目标与非目标

**目标**：用户把一个**纯网页版 AI 站点**（无 API）接入 webai2api——自己录一遍对话（或导入 HAR），向导里确认关键点，站点即成为供应商列表里的正式成员，agent 可用（含伪工具桥接）。

**非目标（v1 明确不做）**：
- 全自动协议推断（人工在向导确认 2 个关键点换可靠性）
- WAF 严防站点的回放（qwen 前例：纯 HTTP 必被拦；预留 schema 位，v2 走浏览器中继降级）
- 多对话/多场景录制（v1 一个录制配置 = 一个对话模板）
- 非 HTTP(S) 协议、WebSocket 双向协议

**成功标准**：用户对一个无 API 的网页站完成「导入 HAR → 确认聊天请求与回复文本 → 命名」三步后，该站出现在供应商列表，`/v1/chat/completions` 用 `站点名/模型` 可对话且工具调用可用。

## 1. 现状地基（侦察结论）

- **Transport 契约**（transport.py:70-85）：三方法 `login/ensure_session/send` + dict 事件（text/reasoning/native_tool_calls/finish）；`GenericPseudoClient`（:95-238）把 Transport 包成池客户端并自动挂模型自报。
- **伪桥接管线现成**：ToolProfile `inject_scope="request"`（tools/profile.py:52-54）+ `pipe.feed` 扣留（唯一用例 openai_compat/client.py:463）。
- **注册表缺口**：`_ensure_pool`（providers.py:252-268）对非内置平台一律走 openai_compat（强依赖 base_url，缺即 raise）——**这是唯一必须动核心的位置**。
- **账号存储**：accounts 表有现成 `profile` JSON 列（store.py:18-37）；`add_account` 只收 7 个固定键，profile 需二段写或扩 1 键。
- **捕获资产为零**；playwright 1.64.0 在 venv 但不在 pyproject、spec 显式 excludes（spec:88）、CI `pip install -e .` 不会带上。
- **面板**：录制式 provider 只要在 `_provider_cards`（即有账号行）就自动出卡（custom 标志自动）；`customToolSettings` 对 custom 显示（需对录制式特殊处理）。
- **风控先例**：qwen_relay 隐藏 WebView2 页内 fetch 中继（qwen_relay.py:1-9）——WAF 站已知解法，v2 预留。

## 2. 方案选型（已定，备选存档）

| 决策点 | 选定 | 备选与理由 |
|---|---|---|
| 捕获方式 | **双前端**：① HAR 导入（v1 主路径，零新依赖）② Playwright 有头录制（v1.5，打包验证通过后上） | MITM 代理：要装 CA 证书触发 UAC，违反手机远程纪律，否 |
| 推断方式 | **人工确认向导**：机器列候选，人点 2 下（选聊天请求、选回复文本路径） | 全自动推断：跨站点可靠性不可控，否 |
| 回放形态 | **纯 HTTP 重放**（录制到的 headers/cookie/体模板） | 浏览器内执行中继：WAF 站才需要，v2；schema 预留 `transport_mode` |
| 工具调用 | **统一工具层 pseudo**（inject_scope="request"） | 与 openai_compat 完全同机制，零新代码 |
| 注册方式 | **`_ensure_pool` 按账号 profile 分派**（profile 含 `recording` 键 → recorded 池） | 镜像 openai_compat 三件套注册 import：改动面更大，否 |

## 3. 架构

```
┌─ 面板向导 ─────────────┐     ┌─ 推断服务（纯函数）──────────────┐
│ ① 导入 HAR / 开始录制  │ --> │ candidate_requests(): 按"含提示词 │
│ ② 选聊天请求           │     │    文本的 POST + 流式响应"打分     │
│ ③ 选回复文本路径       │     │ text_candidates(): 候选文本提取路径│
│ ④ 命名 → 创建供应商    │     │ session_link(): 两轮 diff 找会话字段│
└────────────────────────┘     └──────────────┬───────────────────┘
                                              v
                              RecordingProfile JSON（schema 见 §4）
                                              │ 存 store.accounts.profile 列
                                              v
        ┌─ providers.py._ensure_pool 分派：profile 含 recording → build_recorded_pool
        v
 RecordedTransport（实现 Transport 三方法）
   ├─ headers：credential 槽位引用账号列（auth_token→Authorization、cookie→Cookie）
   ├─ body：体模板 + {{prompt}}/{{history_json}} 槽位
   └─ send(): HTTP(SSE/NDJSON/JSON) → 按 profile.parser 提取 → yield dict 事件
        │
        v
 GenericPseudoClient（ToolProfile inject_scope="request"，伪桥接白送）
```

## 4. RecordingProfile schema（存 accounts.profile 列，**不含任何密钥明文**）

```jsonc
{
  "recording": {
    "version": 1,
    "transport_mode": "http",            // v2 预留 "browser-relay"
    "request": {
      "method": "POST",
      "url": "https://site.example/api/chat",
      "headers": { "x-static-header": "…" },   // 仅非敏感静态头；敏感头是槽位引用
      "cred_slots": { "Authorization": "bearer:auth_token", "Cookie": "cookie" },
      "body_template": "{\"message\":\"{{prompt}}\", …}",   // 原始体，提示词处挖槽
      "history_slot": "history_json",      // 可选：多轮历史 JSON 槽位名
      "conv_slot": null                    // 可选：会话 id 槽位（session_link 找到才有）
    },
    "parser": {
      "type": "sse",                       // sse | ndjson | json
      "text_path": "choices.0.delta.content",  // 向导确认的点路径（逐事件取文本）
      "event_filter": null,                // 可选：仅取 name 匹配的 SSE 事件
      "done_marker": null                  // 可选：结束标记（如 [DONE]）
    },
    "model": { "default": "web" },
    "capture_meta": { "recorded_at": 0, "source": "har", "site_url": "…" }
  }
}
```

## 5. 推断服务（webai2api/recorded/infer.py，纯函数，独立可测）

- `candidate_requests(har, prompt_sample)`：过滤 POST，请求体文本含 prompt_sample、响应 200 且 body 存在；按（体长、是否流式 content-type、URL 含 chat/send/completion 线索）打分排序。
- `text_candidates(response_body, parser_hint)`：对 SSE/NDJSON 逐事件收集所有字符串叶子的点路径，按出现率排序；单 JSON 全树候选。
- `session_link(pair_of_requests)`：两轮体 JSON diff，找到"值变了的非消息字段"→ conv_slot 候选；找不到 → 无状态（全量历史重发）。
- `redact()`：候选展示前掩码所有疑似密钥头/字段（authorization/cookie/token/key）。

## 6. 回放客户端（adapters/recorded/ 三件套，镜像 openai_compat 模式）

- `config.py`：`RecordedConfig(provider, profile)`。
- `client.py`：`RecordedTransport` 实现 Transport 三方法——`send()` 用 urllib（走 egress_opener，1.8 教训）按模板发请求；SSE/NDJSON/JSON 三解析器；`login()` 校验 profile 可用性（一次 HEAD/空请求）；无 `list_models`（模型清单走 models_config 手填/向导里填）。
- `pool.py`：`build_pool(store, logger, prov)` 读账号 profile → config；复用 `GenericClientPool`。
- **工具**：`GenericPseudoClient` 包装，profile 用 `replace(get_profile(prov), inject_scope="request")`（除非 tool_profiles.json 覆盖）。
- **health**：手动「检查凭证」= 发最小提示词请求按有无文本判 ok/expired；**周期 check_all 跳过录制式池**（防烧额度）。
- **usage**：本地估算（同 openai_compat `_usage` 口径）。

## 7. 接线改动清单（核心代码仅两处）

1. **providers.py `_ensure_pool`**：账号 profile 含 `recording` 键 → `build_recorded_pool`；否则走原 openai_compat 路径（现行为逐点不变）。
2. **store.py `add_account`**：credentials 增收可选 `profile` 键（透传进 profile 列）；其余零改动。
3. admin_api 新端点：`POST /admin/api/recorded/inspect`（传 HAR JSON + prompt 样例 → 返回脱敏候选）与 `POST /admin/api/recorded/create`（确认后的 profile + 命名 → add_account + register_provider + ensure_pool）；`/state.providers` 卡片对录制式加 `"recorded": true`（面板隐藏 toolproto 选择器——录制式恒为 pseudo）。
4. 面板：账号 tab「＋ 添加账号」旁新增「录制接入」入口 → 向导弹窗（上传 HAR → 候选表 → 确认两步 → 命名创建）；供应商卡片录制式带 🎥 徽标。
5. 批次2 才动：pyproject 加 playwright、spec 去 exclude + collect_all("playwright")、CI 不需 browser 下载（channel="msedge" 用系统 Edge）、录制按钮调 Playwright 有头窗口 + CDP Network 捕获转成与 HAR 同构的中间格式。

## 8. 测试策略

- `tests/test_recorded_infer.py`：infer 纯函数（HAR 样例夹具含 SSE/NDJSON/JSON 三形态、脱敏、session_link）
- `tests/test_recorded_client.py`：镜像 test_openai_compat 的 FakeResp/monkeypatch 手法——模板槽位、三解析器、事件流、伪桥接（复用 FakeTransport 桩式）、池分派（profile 有/无 recording）
- `tests/test_recorded_admin.py`：TestClient 端到端——inspect 候选脱敏断言、create 后 /state.providers 出卡、`站点名/模型` 路由可达
- 面板契约测试按新 DOM 适配（向导弹窗）

## 9. 风险与边界

- **站点改版静默失效**：回放失败归为上游错误码（不误报账号过期，`_classify_error` 白名单加 recorded 前缀识别）；向导里保留"重新录制"入口
- **密钥安全**：profile JSON 永不存密钥明文（槽位引用账号列）；inspect 响应全脱敏；data/ 本就 gitignore
- **流式差异**：极私有的流式格式 v1 三解析器盖不住 → 向导里明示"未找到可用文本路径，该站暂不支持"
- **CI/打包**：批次1 零新依赖不动打包链；批次2 playwright 进包是唯一打包风险点，独立验证
