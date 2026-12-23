"""spike harness 六步（设计书 §7.5，P4.5 交付、P5 复用）。

```
python -m webai2api.browser_session.spike --provider yuanbao --account <acc> \
       --route R1 --show --out data/spikes/yuanbao/<ts>
```

六步：SP-1 登录探针（含未登录负向基线）→ SP-2 注入候选路线 → SP-3 固定
prompt `spike:reply-with-one-line` 收 SSE → SP-4 记录 `/stop` 前状态 →
SP-5 调 `/stop` 记录前后 → SP-6 落脱敏 fixture 与 report.json。

退出码：0 通过 / 2 失败 / **3 证据不足**（默认，未加 `--execute`）。

约束：只读账号与 profile，不写账号行、不把 token 写盘；不发任何上游请求
——执行模式只连 `127.0.0.1` 上已运行的中继。没有中继时**不猜**，直接 3。
真实元宝 Phase 0 仍为 blocked：这里的 `--execute` 只验证本地中继契约，
不连接真实站点、不代表元宝渠道可用。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import state as relay_state

PROMPT = "spike:reply-with-one-line"
ROUTES = ("R1", "R2", "R3", "R4")
STEPS = (
    ("sp-1", "login probe (with logged-out negative baseline)"),
    ("sp-2", "inject candidate route"),
    ("sp-3", f"fixed prompt {PROMPT} → collect SSE"),
    ("sp-4", "record pre-/stop state"),
    ("sp-5", "call /stop and record before/after"),
    ("sp-6", "write redacted fixture + report.json"),
)

# 脱敏（设计书 §7.5 证据落盘，按位置不按猜的字段名）：
# - 请求/响应头只留 content-type/accept/x-requested-with 的值，其余值 REDACTED；
# - Cookie 值全删只留「N 条」；
# - URL query 值全删留键（fragment 同样抹掉，单 fragment/相对 URL 同样处理）；
# - Body 里键名按分隔符/驼峰切分后命中敏感词（id/token/key/secret/phone/email/
#   uin/ticket/sid/auth/password/credential 等）的值 REDACTED；不做裸子串匹配，
#   避免把 provider 这类正常字段误删；低熵 PII 直接删除不哈希；
# - 任何字符串里的当前 relay token / Bearer 凭证字面值一并抹掉。
_SENSITIVE_TOKENS = frozenset({
    "id", "token", "key", "secret", "phone", "email", "uin", "ticket",
    "sid", "auth", "passwd", "password", "credential", "credentials",
    "identity", "authorization",
})
_SENSITIVE_ID_EXEMPT = frozenset({"valid", "grid", "avoid", "void", "android"})
_HEADER_TOKENS = frozenset({"header", "headers"})
_URL_TOKENS = frozenset({"url", "uri", "href", "endpoint", "referer", "origin"})
_DROP_KEYS = frozenset({"account_id", "url", "port", "pid"})
_SAFE_HEADER_NAMES = frozenset({"content-type", "accept", "x-requested-with"})
_BEARER_RE = re.compile(r"(Bearer\s+)([A-Za-z0-9._~+/=-]+)", re.I)
_REDACTED = "[REDACTED]"


def _key_tokens(name: str) -> list[str]:
    """把键名切成小写词元：``requestUrl`` → [request, url]（驼峰/分隔符都是边界）。"""
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(name))
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    return [part for part in re.split(r"[^A-Za-z0-9]+", text.lower()) if part]


def _key_is_sensitive(name: str) -> bool:
    """键名是否敏感：token 精确命中，或连写 *id（openid/deviceid）命中。

    裸子串匹配会把 ``provider`` 误当含 ``id`` 全值删掉，这里按词元判断。
    """
    for token in _key_tokens(name):
        if token in _SENSITIVE_TOKENS:
            return True
        if (len(token) > 2 and token.endswith("id")
                and token not in _SENSITIVE_ID_EXEMPT):
            return True
    return False


def _post(port: int, token: str, path: str, body: dict, timeout: float = 10.0) -> dict:
    """普通 JSON POST（/stop 等）；SSE 端点用 `_stream_chat`。"""
    raw = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{int(port)}{path}", data=raw, method="POST",
        headers={"X-Relay-Token": token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def _stream_chat(port: int, token: str, body: dict,
                 timeout: float = 30.0) -> list[dict]:
    """POST /chat 并按 SSE `data:` 行解析事件（不把整段响应当 JSON）。"""
    raw = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{int(port)}/chat", data=raw, method="POST",
        headers={"X-Relay-Token": token, "Content-Type": "application/json",
                 "Accept": "text/event-stream"},
    )
    events: list[dict] = []
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        while True:
            line = resp.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if not text.startswith("data:"):
                continue
            payload = text[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except Exception:  # noqa: BLE001
                obj = {"raw": payload}
            if isinstance(obj, dict):
                events.append(obj)
            else:
                events.append({"data": obj})
    return events


def _health(port: int, token: str, *, detail: bool = False) -> dict:
    url = f"http://127.0.0.1:{int(port)}/health" + ("?detail=1" if detail else "")
    req = urllib.request.Request(url, headers={"X-Relay-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001
        return {}


def _redact_cookie(value) -> str:
    """Cookie 值全删，只留「N 条」。"""
    if isinstance(value, str):
        count = len([part for part in value.split(";") if part.strip()])
    elif isinstance(value, (list, tuple, dict)):
        count = len(value)
    else:
        count = 0
    return f"{count} 条"


def _redact_url(value, token: str = ""):
    """URL query 值全删留键；fragment 抹掉；兼容相对 URL / 仅有 fragment。"""
    if not isinstance(value, str) or not value:
        return value
    if token and token in value:
        value = value.replace(token, _REDACTED)
    try:
        parts = urllib.parse.urlsplit(value)
    except Exception:  # noqa: BLE001
        parts = None
    if parts is not None and (parts.scheme or parts.netloc):
        pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        query = urllib.parse.urlencode([(key, "REDACTED") for key, _ in pairs])
        fragment = "REDACTED" if parts.fragment else ""
        return urllib.parse.urlunsplit(
            (parts.scheme, parts.netloc, parts.path, query, fragment)
        )
    base, hash_sep, _fragment = value.partition("#")
    path, query_sep, rest = base.partition("?")
    if query_sep:
        keys = [item.split("=", 1)[0] for item in rest.split("&") if item]
        path += "?" + "&".join(f"{key}=REDACTED" for key in keys)
    if hash_sep:
        path += "#REDACTED"
    return path


def _redact_string(value: str, token: str = "") -> str:
    text = value
    if token and token in text:
        text = text.replace(token, _REDACTED)
    text = _BEARER_RE.sub(rf"\1{_REDACTED}", text)
    stripped = text.strip()
    if stripped.startswith(("http://", "https://", "//", "#")):
        return _redact_url(text)
    if stripped.startswith(("/", "./", "../", "?")) and ("?" in stripped or "#" in stripped):
        return _redact_url(text)
    return text


def _redact_headers(value, token: str = ""):
    """按位置脱敏头：只留 content-type/accept/x-requested-with 的值。"""
    if isinstance(value, dict):
        out: dict = {}
        for key, item in value.items():
            name = str(key)
            lower = name.lower()
            if lower in _SAFE_HEADER_NAMES:
                out[name] = _redact_string(str(item), token)
            elif "cookie" in lower:
                out[name] = _redact_cookie(item)
            else:
                out[name] = _REDACTED
        return out
    if isinstance(value, list):
        out_list = []
        for item in value:
            if isinstance(item, str) and ":" in item:
                name, _, val = item.partition(":")
                lower = name.strip().lower()
                if lower in _SAFE_HEADER_NAMES:
                    out_list.append(
                        f"{name}: {_redact_string(val.strip(), token)}"
                    )
                elif "cookie" in lower:
                    out_list.append(f"{name}: {_redact_cookie(val)}")
                else:
                    out_list.append(f"{name}: {_REDACTED}")
            else:
                out_list.append(_redact(item, token))
        return out_list
    if isinstance(value, str):
        return "\n".join(
            _redact_headers([line], token)[0] if ":" in line
            else _redact_string(line, token)
            for line in value.splitlines()
        )
    return _REDACTED


def _redact(value, token: str = ""):
    """递归脱敏：位置规则（头/Cookie/URL/敏感键）+ token 字面值替换。"""
    if isinstance(value, dict):
        out: dict = {}
        for key, item in value.items():
            name = str(key)
            lower = name.lower()
            tokens = set(_key_tokens(name))
            if lower in _DROP_KEYS:
                continue
            if tokens & _HEADER_TOKENS:
                out[name] = _redact_headers(item, token)
                continue
            if "cookie" in tokens or "cookie" in lower:
                out[name] = _redact_cookie(item)
                continue
            if tokens & _URL_TOKENS:
                if isinstance(item, str):
                    out[name] = _redact_url(_redact_string(item, token), token)
                else:
                    out[name] = _redact(item, token)
                continue
            if _key_is_sensitive(name):
                out[name] = _REDACTED
                continue
            out[name] = _redact(item, token)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact(item, token) for item in value]
    if isinstance(value, str):
        return _redact_string(value, token)
    return value


def _scrub_token(value, token: str):
    """sp-3/sp-5 落盘用：与 `_redact` 同一套位置脱敏 + token 字面值替换。"""
    return _redact(value, token)


def _print_plan(out: Path, route: str, show: bool) -> None:
    print(f"spike harness (phase0_executed=false) route={route}")
    for step, title in STEPS:
        print(f"[{step}] WOULD check: {title}")
    print("WOULD produce: report.json, sp-3.sse.jsonl, sp-5.stop.json, sp-6.fixture.json")
    print(f"show_requested={str(bool(show)).lower()} (no window opened)")
    print(f"out={out} (nothing written)")
    print("status=blocked evidence=missing reason=no relay session executed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="webai2api.browser_session.spike",
        description="Yuanbao relay spike harness (six steps, plan-first)",
    )
    parser.add_argument("--provider", default="yuanbao")
    parser.add_argument("--account", default="")
    parser.add_argument("--route", default="R1", choices=ROUTES)
    parser.add_argument("--step", default="")
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--out", default="")
    parser.add_argument("--execute", action="store_true",
                        help="talk to the already-running local relay (no upstream calls)")
    args = parser.parse_args(argv)

    if args.provider != "yuanbao":
        parser.error("only --provider yuanbao is in scope for P4.5")
    if args.step and args.step not in {name for name, _ in STEPS}:
        parser.error(f"unknown --step {args.step!r}")
    out = Path(args.out or ".") / f"{args.provider}-{int(time.time())}"

    if not args.execute:
        _print_plan(out, args.route, args.show)
        return 3

    if not args.account:
        print("status=failed reason=--account required with --execute")
        return 2
    current = relay_state.read_state(args.account)
    if not current:
        print("status=failed reason=relay_absent")
        return 2
    token = str(current.get("token") or "")
    port = int(current.get("port") or 0)
    if not token or not port:
        print("status=failed reason=relay_incomplete")
        return 2

    steps: list[dict] = []
    public = _health(port, token)
    detail = _health(port, token, detail=True)
    steps.append({"step": "sp-1", "health": public, "detail_ok": bool(detail),
                  "logged_in": bool(detail.get("logged_in"))})
    if not detail.get("logged_in"):
        print("status=blocked evidence=login_required")
        return 3
    steps.append({"step": "sp-2", "route": args.route})

    # SP-3：固定 prompt 收 SSE；req_id 只生成一次，SP-5 复用同一个。
    # 落盘只留 req_ref（sha256 前 12 位）做关联，原始 req_id 属于对话 id 不写盘。
    req_id = f"spike-{int(time.time())}-{args.route}"
    req_ref = hashlib.sha256(req_id.encode("utf-8")).hexdigest()[:12]
    chat_body = {
        "req_id": req_id, "conv_key": f"spike-{args.route}",
        "prompt": PROMPT, "route": args.route,
    }
    try:
        events = _stream_chat(port, token, chat_body)
    except Exception as exc:  # noqa: BLE001
        print(f"status=failed reason=chat_failed detail={type(exc).__name__}")
        return 2
    if not events:
        print("status=failed reason=empty_sse")
        return 2
    steps.append({
        "step": "sp-3", "req_ref": req_ref, "event_count": len(events),
        "event_types": [str(e.get("type") or "") for e in events],
        "events_redacted": True,
    })

    # SP-4：调 /stop 之前的状态。
    active_before = bool(_health(port, token).get("active"))
    steps.append({"step": "sp-4", "active_before": active_before})

    # SP-5：用 SP-3 的 req_id 调 /stop，记录前后。
    try:
        stop = _post(port, token, "/stop", {"req_id": req_id})
    except Exception as exc:  # noqa: BLE001
        print(f"status=failed reason=stop_failed detail={type(exc).__name__}")
        return 2
    active_after = bool(_health(port, token).get("active"))
    steps.append({"step": "sp-5", "req_ref": req_ref, "stop": stop,
                  "active_before": active_before, "active_after": active_after})

    # SP-6：落盘证据（位置脱敏 + token 绝不写盘）+ 脱敏 fixture + report.json。
    out.mkdir(parents=True, exist_ok=True)
    artifacts = ["sp-3.sse.jsonl", "sp-5.stop.json", "sp-6.fixture.json"]
    sse_events = [_redact(ev, token) for ev in events]
    (out / "sp-3.sse.jsonl").write_text(
        "\n".join(json.dumps(ev, ensure_ascii=False) for ev in sse_events) + "\n",
        encoding="utf-8",
    )
    stop_record = _redact({
        "req_ref": req_ref,
        "before": {"active": active_before},
        "stop": stop,
        "after": {"active": active_after},
    }, token)
    (out / "sp-5.stop.json").write_text(
        json.dumps(stop_record, ensure_ascii=False, indent=2), encoding="utf-8")

    fixture = _redact({
        "provider": args.provider,
        "route": args.route,
        "prompt": PROMPT,
        "req_ref": req_ref,
        "request": {"prompt": PROMPT, "route": args.route},
        "events": events,
        "stop": stop,
        "health": {"public": public, "detail_ok": bool(detail),
                   "logged_in": bool(detail.get("logged_in"))},
        "page_build": detail.get("page_build", ""),
    }, token)
    (out / "sp-6.fixture.json").write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")

    steps.append({
        "step": "sp-6",
        "req_ref": req_ref,
        "artifacts": list(artifacts),
        "fixture_redacted": True,
        "report_written": True,
    })

    report = _redact({
        "provider": args.provider,
        "route": args.route,
        "phase0_executed": False,
        "local_relay_only": True,
        "req_ref": req_ref,
        "steps": steps,
        "page_build": detail.get("page_build", ""),
        "host_version": relay_state.HOST_VERSION,
        "redacted": True,
        "artifacts": list(artifacts),
    }, token)
    (out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"status=ok out={out}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
