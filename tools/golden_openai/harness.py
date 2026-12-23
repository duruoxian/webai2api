"""离线 golden 录包/回放的公共装置。

设计要点（与 docs/refactor/03-golden-openai.md 对应）：

* 真路由：用 ``webai2api.app.build_app`` 建应用，``fastapi.testclient.TestClient``
  走 ``POST /v1/chat/completions``，不绕过鉴权/选号/重试/记账。
* 假上游：只替换 ``ProviderRegistry.pick`` / ``pick_by_id`` 与账号的
  ``client``（与 tests/test_gateway_*.py 的做法一致），上游字节由脚本给出。
* 可回放：录制结果里不含随机串（API Key、账号 id、时间戳），
  request 头里的 Key 用 ``{{API_KEY}}`` 占位。
"""

from __future__ import annotations

import builtins
import hashlib
import json
import logging
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from webai2api.app import build_app  # noqa: E402
from webai2api.gateway import _STICKY, _STICKY_LOCK, _conv_key  # noqa: E402
from webai2api.providers import ProviderRegistry  # noqa: E402
from webai2api.store import Store  # noqa: E402

API_KEY_PLACEHOLDER = "{{API_KEY}}"
SSE_HEADER_PREFIX = "text/event-stream"
JSON_HEADER_PREFIX = "application/json"


# ── 通用小工具 ──────────────────────────────────────────────
def jd(obj: Any) -> str:
    """紧凑 JSON（与 Starlette JSONResponse 的 separators 一致）。"""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def scrub_payload(payload: dict) -> dict:
    """去掉网关内部字段（下划线前缀），其余原样保留。"""
    return {k: v for k, v in payload.items() if not str(k).startswith("_")}


def clear_sticky() -> None:
    with _STICKY_LOCK:
        _STICKY.clear()


# ── 上游 SSE 帧 ──────────────────────────────────────────────
def sse(obj: dict) -> str:
    return "data: " + jd(obj) + "\n\n"


DONE = "data: [DONE]\n\n"


def role_frame() -> str:
    return sse({
        "choices": [{
            "index": 0,
            "delta": {"role": "assistant", "content": ""},
            "finish_reason": None,
            "logprobs": None,
        }],
    })


def content_frame(text: str) -> str:
    return sse({
        "choices": [{
            "index": 0,
            "delta": {"content": text},
            "finish_reason": None,
            "logprobs": None,
        }],
    })


def reasoning_frame(text: str) -> str:
    return sse({
        "choices": [{
            "index": 0,
            "delta": {"reasoning_content": text},
            "finish_reason": None,
            "logprobs": None,
        }],
    })


def tool_call_frame(tool_calls: list[dict]) -> str:
    return sse({
        "choices": [{
            "index": 0,
            "delta": {"tool_calls": tool_calls},
            "finish_reason": None,
            "logprobs": None,
        }],
    })


def finish_frame(reason: str = "stop", usage: dict | None = None) -> str:
    obj: dict = {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}
    if usage is not None:
        obj["usage"] = usage
    return sse(obj)


def split_sse_events(text: str) -> list[str]:
    """把 SSE 正文拆成事件块（保留 ``\\n\\n`` 分隔符）。"""
    parts = []
    buf = ""
    for line in text.splitlines(keepends=True):
        buf += line
        if buf.endswith("\n\n") or buf.endswith("\r\n\r\n"):
            parts.append(buf)
            buf = ""
    if buf:
        parts.append(buf)
    return parts


# ── 假上游账号 / 客户端 ─────────────────────────────────────
def _make_error(spec: dict) -> Exception:
    cls = getattr(builtins, spec.get("type") or "RuntimeError", RuntimeError)
    if not isinstance(cls, type) or not issubclass(cls, BaseException):
        cls = RuntimeError
    return cls(spec.get("message") or "")


class UpstreamCallLog:
    """按发生顺序记录每一次「网关 → 账号客户端」调用。"""

    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, account: str, call: int, payload: dict) -> None:
        self.items.append({
            "account": account,
            "call": call,
            "payload": scrub_payload(payload),
        })


class FakeClient:
    """按录制脚本回放上游行为的账号客户端。

    一条 entry = 一次上游会话：
      kind: json | sse | error
      call: 该账号第几次被网关调用（0 基）
      attempt: 同一 call 内的第几次上游尝试（适配器内部重试时 >0）
      yield: 该次会话的帧是否交给网关（False = 适配器吞掉/弃会话）
    """

    def __init__(self, name: str, entries: list[dict], call_log: UpstreamCallLog):
        self.name = name
        self.entries = entries
        self.call_log = call_log
        self.calls = 0

    def _group(self, payload: dict) -> list[dict]:
        call = self.calls
        self.calls += 1
        self.call_log.add(self.name, call, payload)
        group = [e for e in self.entries if int(e.get("call", 0)) == call]
        if not group:
            raise RuntimeError(
                f"脚本未提供上游调用：account={self.name} call={call}"
            )
        return group

    def chat_completion(self, payload: dict) -> dict:
        group = self._group(payload)
        for e in group:
            if e["kind"] == "error":
                raise _make_error(e.get("error") or {})
            if e["kind"] != "json":
                raise RuntimeError(f"非流式调用拿到 {e['kind']} 脚本")
            return json.loads(e["frames"][0])
        raise RuntimeError("空脚本")

    def stream_chat_completion(self, payload: dict):
        group = self._group(payload)
        for e in group:
            if e["kind"] == "error":
                raise _make_error(e.get("error") or {})
            if e["kind"] != "sse":
                raise RuntimeError(f"流式调用拿到 {e['kind']} 脚本")
            if e.get("yield", True):
                for frame in e["frames"]:
                    yield frame

    # 网关只依赖这几个账号方法
    def mark_ok(self) -> None:
        pass

    def mark_bad(self, seconds: int = 0, exc: Exception | None = None) -> None:
        pass

    def cooldown_left(self) -> int:
        return 0

    def cleanup_stale_sessions(self) -> None:
        pass


class FakeAccount:
    def __init__(self, name: str, client: FakeClient):
        self.account = {
            "id": f"acc-{name}",
            "name": name,
            "provider": "deepseek",
            "enabled": 1,
        }
        self.client = client
        self.calls = 0

    def mark_ok(self) -> None:
        pass

    def mark_bad(self, seconds: int = 0, exc: Exception | None = None) -> None:
        pass

    def cooldown_left(self) -> int:
        return 0


class PickScript:
    """把选号固定成脚本，并记录每次 pick 的真实参数。

    record 模式：plan 是账号名字列表 / None。
    replay 模式：plan 是录制下来的 pick 记录（含 args 与 return），
    逐项比对参数，任何漂移都让回放失败。
    """

    def __init__(self, mode: str = "record") -> None:
        self.mode = mode
        self.accounts: dict[str, FakeAccount] = {}
        self.plan: list[Any] = []
        self.pos = 0
        self.calls: list[dict] = []
        self.by_id_calls: list[dict] = []
        self.drift: list[str] = []

    def reset(self, accounts: dict[str, FakeAccount], plan: list[Any]) -> None:
        self.accounts = accounts
        self.plan = list(plan)
        self.pos = 0
        self.calls = []
        self.by_id_calls = []
        self.drift = []

    @staticmethod
    def _args(model, exclude, allowed, prefer) -> dict:
        return {
            "model": model,
            "exclude": sorted(exclude or []),
            "allowed": sorted(allowed) if allowed else None,
            "prefer": prefer or "",
        }

    def pick(self, model, exclude=None, allowed=None, prefer=None):
        args = self._args(model, exclude, allowed, prefer)
        if self.pos >= len(self.plan):
            self.drift.append(f"pick 多调用了一次：{args!r}")
            ret = None
        else:
            item = self.plan[self.pos]
            if self.mode == "replay":
                expected = {
                    "model": item.get("model"),
                    "exclude": item.get("exclude") or [],
                    "allowed": item.get("allowed"),
                    "prefer": item.get("prefer") or "",
                }
                if args != expected:
                    self.drift.append(
                        f"pick 参数漂移：实际 {args!r} != 录制 {expected!r}"
                    )
                ret = item["return"]
            else:
                ret = item
        self.pos += 1
        record = dict(args)
        record["return"] = ret
        self.calls.append(record)
        return self.accounts.get(ret) if ret else None

    def pick_by_id(self, account_id):
        self.by_id_calls.append({"account_id": account_id})
        self.drift.append(f"golden 用例不应走 pick_by_id（x-account-id）：{account_id!r}")
        return None


# ── 会话：一套真 Store + registry + TestClient ──────────────
class Session:
    def __init__(self, name: str, account_names: list[str], mode: str = "record"):
        self.name = name
        self.mode = mode
        self.account_names = list(account_names)
        self._td = tempfile.TemporaryDirectory(prefix="golden-openai-")
        self.tmp = Path(self._td.name)
        self.store = Store(self.tmp / "data" / "webai2api.db")
        self.logger = logging.getLogger(f"golden.openai.{name}")
        self.logger.setLevel(logging.CRITICAL)
        self.registry = ProviderRegistry(self.store, self.logger)
        self.app = build_app(self.store, self.registry, self.logger)
        for n in self.account_names:
            self.store.add_account("deepseek", n, {"auth_token": f"tok-{n}"})
        self.registry.refresh()
        self.picker = PickScript(mode=mode)
        self.registry.pick = self.picker.pick  # type: ignore[assignment]
        self.registry.pick_by_id = self.picker.pick_by_id  # type: ignore[assignment]
        self.client = TestClient(
            self.app, base_url="http://127.0.0.1:8800",
            client=("127.0.0.1", 50000),
        )
        r = self.client.post("/admin/api/login", json={"password": "admin"})
        assert r.status_code == 200, r.text
        token = r.json()["token"]
        r = self.client.post(
            "/admin/api/keys", json={"name": "golden"},
            headers={"X-Admin-Token": token},
        )
        assert r.json().get("ok") is True, r.text
        self.key = r.json()["key"]["key"]
        row = self.store.find_key(self.key)
        assert row is not None
        self.key_id = row["id"]
        clear_sticky()

    def close(self) -> None:
        try:
            self.client.close()
        finally:
            self.store.close()
            self._td.cleanup()

    # ── 一行 case 的准备 ──
    def prepare_line(self, entries: list[dict], plan: list[Any],
                     sticky_seed: dict | None) -> tuple[dict[str, FakeAccount], UpstreamCallLog]:
        call_log = UpstreamCallLog()
        accounts: dict[str, FakeAccount] = {}
        for name in self.account_names:
            own = [e for e in entries if e.get("account") == name]
            accounts[name] = FakeAccount(name, FakeClient(name, own, call_log))
        for e in entries:
            if e.get("account") not in accounts:
                raise KeyError(f"脚本里的账号 {e.get('account')} 未在 session accounts 中声明")
        self.picker.reset(accounts, plan)
        if sticky_seed:
            payload = sticky_seed["payload"]
            mode = sticky_seed.get("mode") or "exact"
            ck = _conv_key(payload, self.key_id, ignore_assistant=(mode == "ignore_assistant"))
            _sticky_set_safe(ck, sticky_seed["account"])
        return accounts, call_log

    def send(self, request_spec: dict) -> dict:
        headers = {
            k: (v.replace(API_KEY_PLACEHOLDER, self.key) if API_KEY_PLACEHOLDER in v else v)
            for k, v in (request_spec.get("headers") or {}).items()
        }
        body = request_spec["json"]
        with self.client.stream(
            "POST", "/v1/chat/completions", headers=headers, json=body,
        ) as resp:
            raw_chunks = list(resp.iter_bytes())
            status = resp.status_code
            ctype = resp.headers.get("content-type", "")
        raw = b"".join(raw_chunks)
        out: dict = {
            "status": status,
            "content_type": ctype,
            "body_bytes": len(raw),
            "body_sha256": sha256_hex(raw),
            "raw": raw,
        }
        if ctype.startswith(SSE_HEADER_PREFIX):
            text = raw.decode("utf-8")
            out["sse_chunks"] = [c.decode("utf-8") for c in raw_chunks]
            out["sse_events"] = split_sse_events(text)
            out["json"] = None
        else:
            out["sse_chunks"] = []
            out["sse_events"] = []
            out["json"] = json.loads(raw.decode("utf-8")) if raw else None
        return out


def _sticky_set_safe(ck: str, account_id: str) -> None:
    from webai2api.gateway import _sticky_set

    _sticky_set(ck, account_id)


# ── 录制一条 case ───────────────────────────────────────────
def record_line(session: Session, spec: dict, turn: int = 1) -> dict:
    entries = [dict(e) for e in spec.get("upstream", [])]
    for i, e in enumerate(entries):
        e.setdefault("call", 0)
        e.setdefault("attempt", 0)
        e.setdefault("yield", True)
        e.setdefault("frames", [])
        e.setdefault("error", None)
        e["_seq"] = i
    accounts, call_log = session.prepare_line(entries, spec.get("picks", []),
                                              spec.get("sticky_seed"))
    result = session.send(spec["request"])
    assert result["status"] == spec["expect_status"], (
        f"{spec['case']}: 状态码 {result['status']} != 期望 {spec['expect_status']}；"
        f"body={result['raw'][:400]!r}"
    )
    assert session.picker.pos == len(spec.get("picks", [])), (
        f"{spec['case']}: pick 调用 {session.picker.pos} 次，"
        f"脚本给了 {len(spec.get('picks', []))} 个返回值"
    )
    if spec.get("expect_prefer") is not None:
        assert session.picker.calls, f"{spec['case']}: 没有 pick 调用"
        actual = session.picker.calls[0]["prefer"]
        assert actual == spec["expect_prefer"], (
            f"{spec['case']}: prefer {actual!r} != 期望 {spec['expect_prefer']!r}"
        )
    if spec.get("expect_contains"):
        body_text = result["raw"].decode("utf-8", "replace")
        for needle in spec["expect_contains"]:
            assert needle in body_text, f"{spec['case']}: 响应缺少 {needle!r}"

    # 把「网关实际传给上游的 payload」写回每个 entry（同一 call 的 entry 共享）
    by_call: dict[tuple[str, int], dict] = {}
    for item in call_log.items:
        by_call[(item["account"], item["call"])] = item["payload"]
    for e in entries:
        e["payload"] = by_call.get((e["account"], int(e["call"])))

    headers = dict(spec["request"].get("headers") or {})
    for k, v in list(headers.items()):
        if session.key in str(v):
            headers[k] = str(v).replace(session.key, API_KEY_PLACEHOLDER)

    upstream = []
    for e in entries:
        item = {
            "account": e["account"],
            "call": int(e["call"]),
            "attempt": int(e["attempt"]),
            "kind": e["kind"],
            "yield": bool(e["yield"]),
        }
        if e["kind"] == "error":
            item["error"] = e["error"]
            item["frames"] = []
        else:
            item["frames"] = list(e["frames"])
        item["payload"] = e["payload"]
        upstream.append(item)

    expect = {
        "status": result["status"],
        "content_type_prefix": (
            SSE_HEADER_PREFIX
            if result["content_type"].startswith(SSE_HEADER_PREFIX)
            else JSON_HEADER_PREFIX
        ),
        "body_bytes": result["body_bytes"],
        "body_sha256": result["body_sha256"],
        "sse_events": result["sse_events"],
        "upstream_calls": [
            {"account": i["account"], "call": i["call"]} for i in call_log.items
        ],
        "pick_calls": len(session.picker.calls),
    }

    record = {
        "case": spec["case"],
        "request": {
            "method": "POST",
            "path": "/v1/chat/completions",
            "headers": headers,
            "json": json.loads(jd(spec["request"]["json"])),
        },
        "upstream_frames": upstream,
        "our_sse_chunks": result["sse_chunks"],
        "our_json": result["json"],
        "expect": expect,
        "session": session.name,
        "turn": turn,
        "accounts": session.account_names,
        "picks": session.picker.calls,
        "sticky_seed": (
            {
                "mode": spec["sticky_seed"].get("mode") or "exact",
                "account": spec["sticky_seed"]["account"],
                "payload": json.loads(jd(spec["sticky_seed"]["payload"])),
            }
            if spec.get("sticky_seed") else None
        ),
    }
    return record


# ── 回放一条 case ───────────────────────────────────────────
def replay_line(session: Session, rec: dict) -> list[str]:
    """回放一行；返回失败信息列表（空 = 通过）。"""
    errors: list[str] = []
    entries = [dict(e) for e in rec.get("upstream_frames") or []]
    for e in entries:
        e.setdefault("yield", True)
    plan = rec.get("picks") or []
    try:
        _accounts, call_log = session.prepare_line(
            entries, plan, rec.get("sticky_seed"),
        )
    except Exception as exc:  # noqa: BLE001
        return [f"准备阶段失败: {type(exc).__name__}: {exc}"]
    result = session.send(rec["request"])
    errors.extend(session.picker.drift)
    if session.picker.by_id_calls:
        errors.append(f"出现了 pick_by_id 调用：{session.picker.by_id_calls!r}")

    exp = rec["expect"]
    if result["status"] != exp["status"]:
        errors.append(f"status {result['status']} != {exp['status']}")
    if not result["content_type"].startswith(exp["content_type_prefix"]):
        errors.append(
            f"content-type {result['content_type']!r} 不以 {exp['content_type_prefix']!r} 开头"
        )
    if result["body_bytes"] != exp["body_bytes"]:
        errors.append(f"body 字节数 {result['body_bytes']} != {exp['body_bytes']}")
    if result["body_sha256"] != exp["body_sha256"]:
        errors.append(
            f"body sha256 {result['body_sha256']} != {exp['body_sha256']}"
        )
    if result["sse_chunks"] != rec["our_sse_chunks"]:
        errors.append(
            f"SSE 传输分块不一致：实际 {len(result['sse_chunks'])} 块 / "
            f"录制 {len(rec['our_sse_chunks'])} 块"
        )
    if result["sse_events"] != exp["sse_events"]:
        errors.append("SSE 事件块不一致")
    if result["json"] != rec["our_json"]:
        errors.append(f"our_json 不一致：{result['json']!r} != {rec['our_json']!r}")
    if session.picker.calls != rec["picks"]:
        errors.append(
            f"pick 调用序列不一致：{session.picker.calls!r} != {rec['picks']!r}"
        )

    expected_calls = [{"account": i["account"], "call": i["call"]} for i in call_log.items]
    if expected_calls != exp["upstream_calls"]:
        errors.append(
            f"上游调用序列不一致：{expected_calls!r} != {exp['upstream_calls']!r}"
        )
    for item in call_log.items:
        matches = [
            e for e in entries
            if e["account"] == item["account"] and int(e["call"]) == item["call"]
        ]
        for e in matches:
            if e.get("payload") != item["payload"]:
                errors.append(
                    f"上游 payload 漂移（{item['account']} call {item['call']}）："
                    f"{jd(item['payload'])} != {jd(e.get('payload'))}"
                )
                break
    return errors