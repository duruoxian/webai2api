"""录制式供应商推断服务（纯函数，无 IO，独立可测）。

把用户导入的 HAR 变成向导可确认的候选：找聊天请求（candidate_requests）、
列回复文本路径（text_candidates）、挖 {{prompt}} 槽位（build_body_template）、
展示前脱敏（redact）。供管理端点（inspect/create，计划 Task 5）使用；
回放本体在 adapters/recorded/（计划 Task 3）。

v1 口径（计划 Task 2 Step 3）：
- 候选只过滤不打分：POST + 请求体含提示词 + 响应 200 + 有响应体，
  命中即按请求体长度降序；
- 文本路径 = 逐事件字符串叶子的点路径（dict 用键、数组索引用数字），
  按命中次数降序；
- 本模块返回原始值，脱敏只做展示层：调用方在把候选回给面板前须 redact。
"""
from __future__ import annotations

import json
import re

# 敏感头名片段（子串匹配、不区分大小写）。
_SENSITIVE_FRAGMENTS = ("authorization", "cookie", "token", "key")
# 任意字符串值里 32+ 位连续疑似 token（`_`/`-`/`.` 覆盖 hex/base64/JWT 片段）。
_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-.]{32,}")
# SSE 结束哨兵。
_DONE_MARKER = "[DONE]"


def _mask(value: str) -> str:
    """掩码一个敏感值：保留首尾 4 位、中间固定 6 个星号；≤8 位整体打码。"""
    if len(value) <= 8:
        return "*" * len(value)
    return value[:4] + "******" + value[-4:]


def _mask_tokens(text: str) -> str:
    return _TOKEN_RE.sub(lambda match: _mask(match.group(0)), text)


def _is_sensitive_name(name: str) -> bool:
    low = name.lower()
    return any(fragment in low for fragment in _SENSITIVE_FRAGMENTS)


def _redact_node(node):
    """递归脱敏 JSON 节点：敏感键整值掩码，其余字符串按疑似 token 掩码。"""
    if isinstance(node, dict):
        out = {}
        for key, val in node.items():
            if isinstance(val, str) and _is_sensitive_name(str(key)):
                out[key] = _mask(val)
            else:
                out[key] = _redact_node(val)
        return out
    if isinstance(node, list):
        return [_redact_node(item) for item in node]
    if isinstance(node, str):
        return _mask_tokens(node)
    return node


def redact(value: str) -> str:
    """脱敏任意字符串（展示用）。

    - 值是 JSON 对象/数组：键名含 authorization/cookie/token/key
      （不区分大小写）→ 整值掩码；其余字符串值里 32+ 位连续疑似
      token → 掩码（保留首尾 4 位）；
    - 其余文本（SSE 体、纯文本等）：仅按疑似 token 掩码。
    """
    if not isinstance(value, str) or not value:
        return value
    try:
        doc = json.loads(value)
    except ValueError:
        doc = None
    if isinstance(doc, (dict, list)):
        return json.dumps(_redact_node(doc), ensure_ascii=False)
    return _mask_tokens(value)


def _headers_to_dict(headers) -> dict:
    """HAR 的 headers 是 [{name,value}] 数组 → dict（已是 dict 则容忍）。"""
    out: dict = {}
    if isinstance(headers, dict):
        return dict(headers)
    if isinstance(headers, list):
        for item in headers:
            if isinstance(item, dict) and item.get("name"):
                out[str(item["name"])] = item.get("value", "")
    return out


def detect_parser(resp_mime: str, resp_text: str) -> str:
    """识别响应形态 → "sse" | "ndjson" | "json"。

    - content-type 含 event-stream → sse；
    - content-type 含 ndjson，或 mime 缺失时逐行都可 json 解析 → ndjson
      （单行可解析 JSON 也归 ndjson：回放逐行解析与整体解析等价）；
    - 其余（整体可解析的 JSON 与认不出的私有格式）一律 json 兜底。
    """
    mime = (resp_mime or "").lower()
    if "event-stream" in mime:
        return "sse"
    if "ndjson" in mime:
        return "ndjson"
    lines = [line for line in (resp_text or "").splitlines() if line.strip()]
    if lines:
        try:
            for line in lines:
                json.loads(line)
            return "ndjson"
        except ValueError:
            pass
    return "json"


def candidate_requests(har: dict, prompt_sample: str) -> list[dict]:
    """从 HAR 里挑「这次对话的聊天请求」候选；无匹配 → []。

    过滤（v1 不打分）：POST、请求体文本含 prompt_sample、响应 200、
    有响应体；命中按请求体长度降序（长体往往带更多上下文，更可能是
    聊天主请求）。返回项：{url, req_headers, resp_headers, body_text,
    resp_text, parser}，headers 均由 [{name,value}] 数组转 dict，
    值未脱敏（展示前调用方须 redact）。
    """
    log = har.get("log") if isinstance(har, dict) else None
    entries = log.get("entries") if isinstance(log, dict) else None
    if not isinstance(entries, list):
        return []
    prompt = prompt_sample if isinstance(prompt_sample, str) else ""
    out: list[dict] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        request = entry.get("request") or {}
        response = entry.get("response") or {}
        if not isinstance(request, dict) or not isinstance(response, dict):
            continue
        if str(request.get("method", "")).upper() != "POST":
            continue
        post_data = request.get("postData")
        body_text = post_data.get("text") if isinstance(post_data, dict) else None
        if not isinstance(body_text, str) or prompt not in body_text:
            continue
        if str(response.get("status", "")) != "200":
            continue
        content = response.get("content")
        resp_text = content.get("text") if isinstance(content, dict) else None
        if not isinstance(resp_text, str) or not resp_text:
            continue
        mime = content.get("mimeType") or ""
        out.append({
            "url": str(request.get("url", "")),
            "req_headers": _headers_to_dict(request.get("headers")),
            "resp_headers": _headers_to_dict(response.get("headers")),
            "body_text": body_text,
            "resp_text": resp_text,
            "parser": detect_parser(mime, resp_text),
        })
    out.sort(key=lambda item: len(item["body_text"]), reverse=True)
    return out


def _sse_events(text: str) -> list:
    """SSE 文本 → 事件列表：剥 data: 前缀，跳过空行/注释行/[DONE]/非 JSON。"""
    events: list = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(":"):
            continue  # 空行 / 注释行（如 : keepalive）
        if not line.startswith("data:"):
            continue  # event:/id: 等字段 v1 不区分
        payload = line[5:].strip()
        if not payload or payload == _DONE_MARKER:
            continue
        try:
            events.append(json.loads(payload))
        except ValueError:
            continue  # 非 JSON 行跳过
    return events


def _ndjson_events(text: str) -> list:
    events: list = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events


def _string_leaves(node, prefix: str = ""):
    """深度优先收集字符串叶子 → (点路径, 值)；dict 用键、数组索引用数字。"""
    if isinstance(node, dict):
        for key, val in node.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            yield from _string_leaves(val, child)
    elif isinstance(node, list):
        for index, val in enumerate(node):
            child = f"{prefix}.{index}" if prefix else str(index)
            yield from _string_leaves(val, child)
    elif isinstance(node, str) and prefix:
        yield prefix, node


def text_candidates(resp_text: str, parser: str) -> list[dict]:
    """列出候选文本提取路径；每项 {path, hits, sample}，按 hits 降序。

    SSE/NDJSON 逐事件、单 JSON 整树收集所有字符串叶子的点路径
    （如 choices.0.delta.content）；sample 取该路径首个非空字符串；
    解析不出任何事件 → []。
    """
    text = resp_text or ""
    kind = parser or ""
    if kind == "sse":
        events = _sse_events(text)
    elif kind == "ndjson":
        events = _ndjson_events(text)
    else:
        try:
            events = [json.loads(text)]
        except ValueError:
            events = []
    hits: dict[str, int] = {}
    samples: dict[str, str] = {}
    for event in events:
        for path, value in _string_leaves(event):
            hits[path] = hits.get(path, 0) + 1
            if path not in samples or (not samples[path] and value):
                samples[path] = value
    ordered = sorted(hits, key=hits.__getitem__, reverse=True)
    return [
        {"path": path, "hits": hits[path], "sample": samples.get(path, "")}
        for path in ordered
    ]


def build_body_template(body_text: str, prompt_sample: str) -> str:
    """把体文本里 prompt_sample 的第一次出现替换为 {{prompt}} 槽位。

    找不到子串（提示词被站点转写等）→ 原体原样返回，由调用方校验。
    """
    body = body_text if isinstance(body_text, str) else ""
    prompt = prompt_sample if isinstance(prompt_sample, str) else ""
    if not prompt or prompt not in body:
        return body
    return body.replace(prompt, "{{prompt}}", 1)
