"""RecordedTransport：按 RecordingProfile 纯 HTTP 重放网页版对话。

回放形态（v1，批次1）：
- 请求 = 静态头（录制到的非敏感头）+ 凭证槽位头 + 体模板；历史**全量压平**
  为 ``user: …\\nassistant: …\\n\\nuser: 当前`` 填进 ``{{prompt}}`` 槽位
  （conv_slot v1 恒为 null：对有状态站也正确，只是多花 token——计划全局约束）；
- 响应**攒全量再解析**（不做真流式透传，首字延迟 TTFT 代价接受）：录制站的
  流式格式千奇百怪，边收边猜会引入半包/粘连 bug，v1 按读完后的事件序列
  逐段 yield，代码路径与单 JSON 完全一致；
- 三解析器（sse / ndjson / json）按 ``parser.text_path`` 提文本，产出
  ``{"type": "text", "delta": …}`` 事件流，流尽一个
  ``{"type": "finish", "reason": "stop"}``；
- 不做网络错误重试：重放的是对话发言，盲重试会在站点侧留下重复消息
  （与 openai_compat 的 3 次重试刻意不同）。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from logging import Logger
from typing import Iterator
from urllib.parse import urlsplit

from ...egress import egress_opener
from ...tools.pipeline import ToolPipeline
from ...tools.registry import get_profile
from ...transport import GenericPseudoClient
from .config import RecordedConfig

_PARSERS = ("sse", "ndjson", "json")

# 录制站见过浏览器 UA；回放带 python-urllib 的默认 UA 一眼即被识别，
# 与录制时的请求形态对齐是重放成立的前提之一
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# 会话指纹缓存上限：防长 agent 会话逐轮膨胀（指纹随历史增长，几乎不复用）
_MAX_SESSIONS = 64


class RecordedError(Exception):
    """录制站回放失败。kind 语义与 OpenAICompatError 一致，供网关归因
    （录制站改版自然落 upstream 分支，不误报凭证过期）。"""

    def __init__(self, message: str, status_code: int = 502, kind: str = "upstream") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.kind = kind


def validate_profile(profile: dict) -> None:
    """校验 RecordingProfile 必备键；缺了给人话，而不是让首个请求 500。"""
    if not isinstance(profile, dict):
        raise ValueError("录制配置必须是对象（recording dict）")
    req = profile.get("request")
    if not isinstance(req, dict) or not str(req.get("url") or "").strip():
        raise ValueError("录制配置缺少 request.url（聊天接口地址）")
    if not isinstance(req.get("body_template"), str) or not req["body_template"].strip():
        raise ValueError("录制配置缺少 request.body_template（请求体模板）")
    parser = profile.get("parser")
    if not isinstance(parser, dict) or str(parser.get("type") or "") not in _PARSERS:
        raise ValueError("录制配置 parser.type 必须是 sse / ndjson / json 之一")
    if not str(parser.get("text_path") or "").strip():
        raise ValueError("录制配置缺少 parser.text_path（回复文本点路径）")


def _cred_value(spec: str, account: dict) -> str:
    """凭证槽位 → 真实头值。支持 bearer:<列> / cookie / raw:<列>；
    未知槽位语法与空列值都解析为空（调用方据此丢掉该头，不发半吊子凭证）。"""
    spec = str(spec or "").strip()
    if spec == "cookie":
        return str(account.get("cookie") or "")
    if spec.startswith("bearer:"):
        token = str(account.get(spec[len("bearer:"):]) or "")
        # 列值为空就不带前缀（"Bearer " 半吊子头比缺头更糟）
        return f"Bearer {token}" if token.strip() else ""
    if spec.startswith("raw:"):
        return str(account.get(spec[len("raw:"):]) or "")
    return ""


def _text_at(obj, path: str) -> str:
    """点路径取文本（如 choices.0.delta.content）；走不到 / 非字符串 → 空串。"""
    cur = obj
    for part in str(path or "").split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, (list, tuple)) and part.lstrip("-").isdigit():
            idx = int(part)
            cur = cur[idx] if -len(cur) <= idx < len(cur) else None
        else:
            return ""
    return cur if isinstance(cur, str) else ""


def _event_matches(obj, sse_event: str, wanted: str) -> bool:
    """event_filter 命中判断：SSE ``event:`` 行或事件体里的 event/type 字段。"""
    if sse_event and sse_event == wanted:
        return True
    if isinstance(obj, dict):
        for key in ("event", "type"):
            v = obj.get(key)
            if isinstance(v, str) and v == wanted:
                return True
    return False


class RecordedTransport:
    """Transport 三方法的最小录制回放实现（native_tools=False：伪桥接全包）。"""

    native_tools = False
    supports_image = False

    def __init__(self, config: RecordedConfig, logger: Logger | None = None) -> None:
        self.config = config
        self.logger = logger
        self.provider = str(config.provider or "")
        validate_profile(config.profile)
        self._sessions: dict[str, dict] = {}

    # ── Transport 契约 ────────────────────────────────
    def login(self, account: dict) -> dict:
        """校验 profile 结构可用。录制凭证没有刷新机制，返回空更新。"""
        validate_profile(self.config.profile)
        return {}

    def ensure_session(self, conv_key: str):
        """按会话指纹取或建本地轮次记录。

        回放没有上游会话概念（历史全量压平进 {{prompt}}），但同一指纹的
        后续 send（如参数残缺自愈的重试轮）要能看到上一轮，否则站点收到的
        是没有上下文的孤儿提问。"""
        session = self._sessions.get(conv_key)
        if session is None:
            session = {"history": []}
            self._sessions[conv_key] = session
            if len(self._sessions) > _MAX_SESSIONS:
                for k in list(self._sessions)[: len(self._sessions) - _MAX_SESSIONS]:
                    self._sessions.pop(k, None)
        return session

    def send(self, session, text: str) -> Iterator[dict]:
        history = session.setdefault("history", [])
        past = [ln for ln in history if isinstance(ln, str)]
        history.append(f"user: {text}")
        prompt = ("\n".join(past) + "\n\n" + f"user: {text}") if past else f"user: {text}"

        req = self.config.profile.get("request") or {}
        body_text = self._fill_template(prompt)
        resp = self._open(
            str(req.get("url") or ""), body_text, self._compose_headers()
        )
        resp_text = resp.read().decode("utf-8", "ignore")
        pieces = self._extract_pieces(resp_text)
        full = "".join(pieces)
        # 助手轮在产出事件前入史：消费方即使中途断开，历史也保持完整轮次
        history.append(f"assistant: {full}")
        for piece in pieces:
            yield {"type": "text", "delta": piece}
        yield {"type": "finish", "reason": "stop"}

    # ── 请求组装 ──────────────────────────────────────
    def _fill_template(self, text: str) -> str:
        """{{prompt}} 槽位填充（硬规则）：JSON 转义后再替换。

        ``json.dumps(text, ensure_ascii=False)[1:-1]`` 产出合法 JSON 字符串
        字面量的**内容**（引号/换行已转义、中文保持原样），替进模板后整体
        仍是合法 JSON——提示词带引号/换行时裸 replace 会直接把体打坏。
        """
        template = str(self.config.profile.get("request", {}).get("body_template") or "")
        return template.replace("{{prompt}}", json.dumps(text, ensure_ascii=False)[1:-1])

    def _compose_headers(self) -> dict:
        """静态头 + 凭证槽位头。槽位解析为空值时整头丢弃。"""
        req = self.config.profile.get("request") or {}
        headers = {
            str(k): str(v)
            for k, v in (req.get("headers") or {}).items()
            if str(k).strip()
        }
        for name, spec in (req.get("cred_slots") or {}).items():
            value = _cred_value(spec, self.config.account)
            if value.strip():
                headers[str(name)] = value
        if not any(k.lower() == "content-type" for k in headers):
            headers["Content-Type"] = "application/json"
        if not any(k.lower() == "user-agent" for k in headers):
            headers["User-Agent"] = DEFAULT_UA
        return headers

    def _open(self, url: str, body_text: str, headers: dict):
        """按账号 egress 发起回放请求（health._open_account 同款取法）。

        不重试：重放的是对话发言，盲重试会在站点侧留下重复消息。
        """
        method = str(self.config.profile.get("request", {}).get("method") or "POST").upper()
        data = None if method in ("GET", "HEAD") else body_text.encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        host = urlsplit(url).hostname or ""
        opener = egress_opener(
            str(self.config.account.get("egress") or "system"),
            str(self.config.account.get("proxy") or ""),
            host,
        )
        try:
            return opener.open(req, timeout=self.config.timeout)
        except urllib.error.HTTPError as e:
            try:
                raw = e.read().decode("utf-8", "ignore")
            except Exception:  # noqa: BLE001
                raw = ""
            if e.code in (401, 403):
                raise RecordedError(f"鉴权失败: {raw[:200]}", e.code, "auth") from e
            if e.code == 429:
                raise RecordedError(f"限流: {raw[:200]}", e.code, "rate_limit") from e
            raise RecordedError(f"HTTP {e.code}: {raw[:200]}", e.code) from e
        except Exception as exc:  # noqa: BLE001
            raise RecordedError(f"请求失败: {exc}", 502) from exc

    # ── 响应解析 ──────────────────────────────────────
    def _extract_pieces(self, resp_text: str) -> list[str]:
        """按 parser 类型提取全部文本段（攒全量后一次解析）。"""
        parser = self.config.profile.get("parser") or {}
        ptype = str(parser.get("type") or "sse")
        text_path = str(parser.get("text_path") or "")
        event_filter = str(parser.get("event_filter") or "").strip() or None
        done_marker = str(parser.get("done_marker") or "").strip() or None
        if ptype == "json":
            try:
                obj = json.loads(resp_text)
            except Exception as exc:  # noqa: BLE001
                # 单 JSON 体坏了就是整包坏：明确上报而不是静默空回
                raise RecordedError(
                    f"响应不是合法 JSON: {resp_text[:200]}", 502
                ) from exc
            piece = _text_at(obj, text_path)
            return [piece] if piece else []
        return self._parse_lines(
            resp_text.splitlines(), text_path, event_filter, done_marker,
            sse=(ptype == "sse"),
        )

    @staticmethod
    def _parse_lines(
        lines: list[str],
        text_path: str,
        event_filter: str | None,
        done_marker: str | None,
        *,
        sse: bool,
    ) -> list[str]:
        pieces: list[str] = []
        event_name = ""  # 最近一次 event: 行（SSE 语义：作用于其后的 data 行）
        for raw in lines:
            line = raw.strip()
            if sse:
                if not line or line.startswith(":"):
                    continue  # keepalive 等注释行
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                s = line[5:].strip()
            else:
                if not line:
                    continue
                s = line
            if s == "[DONE]" or (done_marker and s == done_marker):
                break
            try:
                obj = json.loads(s)
            except Exception:  # noqa: BLE001
                continue  # 心跳/杂行：跳过不炸
            if not isinstance(obj, (dict, list)):
                continue
            if event_filter and not _event_matches(obj, event_name, event_filter):
                continue
            piece = _text_at(obj, text_path)
            if piece:
                pieces.append(piece)
        return pieces


class RecordedPseudoClient(GenericPseudoClient):
    """录制回放的伪桥接客户端：工具 profile 钉死 inject_scope=request。

    回放无上游会话，工具清单必须随每一轮请求重放（registry 的
    tool_profiles.json 覆盖其余字段，只有注入范围在此强制）。
    """

    def _pipeline(self, payload: dict) -> ToolPipeline:
        from dataclasses import replace

        profile = replace(get_profile(self.provider), inject_scope="request")
        return ToolPipeline(
            profile,
            tools=payload.get("tools") or [],
            tool_choice=payload.get("tool_choice"),
            messages=payload.get("messages") or [],
        )
