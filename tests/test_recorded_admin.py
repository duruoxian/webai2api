"""Task 5（录制式接入）：管理端点 inspect/create + /state 卡片 + toolproto 守卫。

覆盖计划 Task 5 Step 1 的钉子（TestClient 本机 Host 手法，仿
test_provider_toggle_1129 / test_recorded_client 的端到端模式）：
- (a) inspect 良 HAR → 候选全脱敏（authorization/cookie/x-api-key 掩码）、
  text_candidates 全量返回、body 里提示词原文保留供向导确认；
- (b) inspect 空候选 / 空提示词 → ok:false 带人话；
- (c) create → 账号行写入 RecordingProfile（密钥只进 cred_slots 槽位，
  profile 永无密钥明文）→ /state 出卡 recorded:true + tool_proto 钉 pseudo
  → provider/模型 经 registry.pool_for_model 路由到 RecordedPool；
- (d) 同名重复 create → 拒绝；同名 provider 已有任何录制账号 → 拒绝；
- (e) create 内置名 → 拒绝；
- 既有 toolproto 端点对录制式供应商拒绝（固定伪桥接），普通自定义站不受影响。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webai2api.adapters.recorded.pool import RecordedPool
from webai2api.app import build_app
from webai2api.providers import ProviderRegistry
from webai2api.store import Store

LG = logging.getLogger("webai2api.test.recorded.admin")

PROMPT = "帮我写一首关于秋天的诗"
AUTH_VALUE = "Bearer " + "A" * 40
API_KEY = "x" * 40
COOKIE = "sid=abcd1234; theme=dark"
SSE_TEXT = (
    ": keepalive\n"
    'data: {"choices":[{"delta":{"content":"秋"}}]}\n'
    "\n"
    'data: {"choices":[{"delta":{"content":"风"}}]}\n'
    "\n"
    "data: [DONE]\n"
)
CHAT_BODY = json.dumps(
    {"message": PROMPT, "session": "s" * 40, "stream": True},
    ensure_ascii=False,
    separators=(",", ":"),
)


def _entry(method, url, req_headers, body, status, mime, resp_text):
    request = {"method": method, "url": url, "headers": req_headers}
    if body is not None:
        request["postData"] = {"text": body}
    return {
        "request": request,
        "response": {
            "status": status,
            "headers": [{"name": "Content-Type", "value": mime}],
            "content": {"mimeType": mime, "text": resp_text},
        },
    }


def _har(*entries):
    return {"log": {"entries": list(entries)}}


GOOD_HAR = _har(
    # 干扰项：GET 无请求体（提示词不在其中）
    _entry("GET", "https://site.example/", [{"name": "Accept", "value": "text/html"}],
           None, 200, "text/html", "<html>你好</html>"),
    _entry(
        "POST", "https://site.example/api/chat",
        [
            {"name": "Content-Type", "value": "application/json"},
            {"name": "Authorization", "value": AUTH_VALUE},
            {"name": "Cookie", "value": COOKIE},
            {"name": "X-Api-Key", "value": API_KEY},
            {"name": "Referer", "value": "https://site.example/"},
        ],
        CHAT_BODY, 200, "text/event-stream", SSE_TEXT,
    ),
)


@pytest.fixture(autouse=True)
def _isolated_models_config(monkeypatch, tmp_path):
    """models.json 指向测试私有路径。"""
    from webai2api import models_config as mc

    monkeypatch.setattr(mc, "config_path", lambda: tmp_path / "models.json")
    yield


def _make(tmp_path: Path):
    """隔离 store + 真实 registry 的完整 app（/admin 需本机 Host）。"""
    store = Store(tmp_path / "data" / "webai2api.db")
    registry = ProviderRegistry(store, LG)
    app = build_app(store, registry, LG)
    client = TestClient(
        app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 50000)
    )
    return store, registry, client


def _cards(client: TestClient) -> dict:
    state = client.get("/admin/api/state").json()
    return {c["id"]: c for c in state["providers"]}


# ── (a) inspect：候选 + 全脱敏 ─────────────────────────────

def test_inspect_returns_redacted_candidates(tmp_path):
    _store, _registry, client = _make(tmp_path)
    r = client.post(
        "/admin/api/recorded/inspect",
        json={"har": GOOD_HAR, "prompt_sample": PROMPT},
    )
    body = r.json()
    assert body["ok"] is True, body
    cands = body["candidates"]
    assert len(cands) == 1, "GET 干扰项不入选"
    cand = cands[0]
    assert cand["index"] == 0
    assert cand["url"] == "https://site.example/api/chat"
    assert cand["method"] == "POST"
    assert cand["parser"] == "sse"

    # headers 全脱敏：authorization / cookie / x-api-key 掩码，静态头保留
    hm = cand["headers_masked"]
    assert AUTH_VALUE not in hm and "A" * 40 not in hm
    assert COOKIE not in hm
    assert API_KEY not in hm
    assert "******" in hm
    assert "Content-Type" in hm and "Referer" in hm

    # body 脱敏：疑似 token 掩码，提示词原文保留（向导要靠它确认）
    bm = cand["body_masked"]
    assert PROMPT in bm
    assert "s" * 40 not in bm and "******" in bm

    # 响应预览（前若干行，脱敏）
    assert "choices" in cand["resp_masked"]
    assert "秋" in cand["resp_masked"]

    # text_candidates 全量返回，首位是 delta 文本路径
    tc = cand["text_candidates"]
    assert tc, "SSE 候选必须能列出文本路径"
    assert tc[0]["path"] == "choices.0.delta.content"
    assert any(t["path"] == "choices.0.delta.content" for t in tc)


def test_inspect_accepts_har_as_json_string(tmp_path):
    _store, _registry, client = _make(tmp_path)
    r = client.post(
        "/admin/api/recorded/inspect",
        json={"har": json.dumps(GOOD_HAR), "prompt_sample": PROMPT},
    )
    assert r.json()["ok"] is True
    assert len(r.json()["candidates"]) == 1


# ── (b) inspect 的两类人话错误 ─────────────────────────────

def test_inspect_no_matching_request_returns_plain_error(tmp_path):
    _store, _registry, client = _make(tmp_path)
    # POST 存在但体里没有这句提示词（录错了对话）
    har = _har(
        _entry("POST", "https://site.example/api/chat",
               [{"name": "Content-Type", "value": "application/json"}],
               json.dumps({"message": "别的问题"}), 200,
               "text/event-stream", SSE_TEXT),
    )
    r = client.post(
        "/admin/api/recorded/inspect", json={"har": har, "prompt_sample": PROMPT}
    )
    assert r.json() == {
        "ok": False,
        "error": "没找到包含该提示词的请求，确认 HAR 来自这次对话",
    }


def test_inspect_empty_prompt_rejected_before_matching(tmp_path):
    """空提示词会匹配所有合格 POST——必须在校验阶段就拦下。"""
    _store, _registry, client = _make(tmp_path)
    for prompt in ("", "   ", None):
        r = client.post(
            "/admin/api/recorded/inspect",
            json={"har": GOOD_HAR, "prompt_sample": prompt},
        )
        assert r.json() == {"ok": False, "error": "请填入你在该站发送的原话"}


def test_inspect_bad_har_rejected(tmp_path):
    _store, _registry, client = _make(tmp_path)
    r = client.post(
        "/admin/api/recorded/inspect",
        json={"har": "{not json", "prompt_sample": PROMPT},
    )
    assert r.json()["ok"] is False
    r2 = client.post(
        "/admin/api/recorded/inspect", json={"prompt_sample": PROMPT}
    )
    assert r2.json()["ok"] is False


# ── (c) create：账号 + profile + 卡片 + 路由 ────────────────

def _create(client: TestClient, prov: str = "mysite", **over) -> dict:
    payload = {
        "har": GOOD_HAR,
        "prompt_sample": PROMPT,
        "index": 0,
        "text_path": "choices.0.delta.content",
        "provider": prov,
    }
    payload.update(over)
    return client.post("/admin/api/recorded/create", json=payload).json()


def test_create_wires_full_chain(tmp_path):
    store, registry, client = _make(tmp_path)
    res = _create(client)
    assert res == {"ok": True, "provider": "mysite", "models": ["web"]}, res

    # 账号行：凭证进列、RecordingProfile 进 profile（密钥只以槽位引用存在）
    rows = store.list_accounts("mysite")
    assert len(rows) == 1
    acc = rows[0]
    assert acc["auth_token"] == AUTH_VALUE[len("Bearer "):]
    assert acc["cookie"] == COOKIE
    rec = json.loads(acc["profile"])["recording"]
    dumped = json.dumps(rec, ensure_ascii=False)
    assert AUTH_VALUE not in dumped and API_KEY not in dumped
    assert COOKIE not in dumped, "密钥明文绝不进 profile"
    req = rec["request"]
    assert req["method"] == "POST"
    assert req["url"] == "https://site.example/api/chat"
    assert req["cred_slots"] == {
        "Authorization": "bearer:auth_token",
        "Cookie": "cookie",
    }
    # 静态头剔除全部敏感头（x-api-key 也不进、也不建槽位）
    assert req["headers"] == {
        "Content-Type": "application/json",
        "Referer": "https://site.example/",
    }
    assert "{{prompt}}" in req["body_template"]
    assert '"stream":true' in req["body_template"]
    assert "conv_slot" not in req, "conv_slot v1 恒 null，不写"
    assert rec["parser"] == {
        "type": "sse",
        "text_path": "choices.0.delta.content",
        "event_filter": None,
        "done_marker": None,
    }
    assert rec["model"] == {"default": "web"}
    assert rec["capture_meta"]["source"] == "har"
    assert rec["capture_meta"]["site_url"] == "https://site.example"
    assert rec["version"] == 1

    # /state 卡片：出卡 + recorded 标志 + 工具协议钉死 pseudo
    cards = _cards(client)
    card = cards["mysite"]
    assert card["recorded"] is True
    assert card["tool_proto"] == "pseudo"
    assert card["custom"] is True
    assert card["models"] == 1

    # 内置卡不带新键（test_provider_toggle_1129 全等断言的前提）
    assert "recorded" not in cards["deepseek"]
    assert "tool_proto" not in cards["deepseek"]

    # 路由：provider/模型 → RecordedPool
    assert registry.available_providers().__contains__("mysite")
    pool = registry.pool_for_model("mysite/web")
    assert isinstance(pool, RecordedPool)
    assert pool is registry._pools["mysite"]


def test_create_with_explicit_models_registers_all(tmp_path):
    store, _registry, client = _make(tmp_path)
    res = _create(client, prov="dualsite", models=["web", "beta"])
    assert res == {"ok": True, "provider": "dualsite", "models": ["web", "beta"]}
    assert _cards(client)["dualsite"]["models"] == 2
    rec = json.loads(store.list_accounts("dualsite")[0]["profile"])["recording"]
    assert rec["model"] == {"default": "web"}, "model.default 取首个模型"


# ── (d) 重复创建 ──────────────────────────────────────────

def test_create_rejects_duplicate_recording_provider(tmp_path):
    _store, _registry, client = _make(tmp_path)
    first = _create(client)
    assert first["ok"] is True
    again = _create(client)
    assert again["ok"] is False
    assert again["error"] == "该供应商已有录制配置，换一个名字或先删除"


# ── (e) 内置名与其它非法输入 ────────────────────────────────

def test_create_rejects_builtin_name(tmp_path):
    _store, _registry, client = _make(tmp_path)
    for prov in ("deepseek", "chatglm", "kimi", "qwen", "cantrust"):
        res = _create(client, prov=prov)
        assert res["ok"] is False
        assert "内置平台" in res["error"]


def test_create_rejects_bad_name_index_and_text_path(tmp_path):
    _store, _registry, client = _make(tmp_path)
    bad_name = _create(client, prov="-Bad Name")
    assert bad_name["ok"] is False

    bad_index = _create(client, index=5)
    assert bad_index["ok"] is False, "候选序号越界必须拒绝"

    bad_path = _create(client, text_path="not.a.path")
    assert bad_path["ok"] is False, "文本路径不在候选清单必须拒绝"


# ── toolproto 端点守卫 ────────────────────────────────────

def test_toolproto_rejects_recorded_provider(tmp_path):
    _store, _registry, client = _make(tmp_path)
    assert _create(client)["ok"] is True
    for proto in ("auto", "pseudo", "native"):
        r = client.post(
            "/admin/api/providers/toolproto",
            json={"provider": "mysite", "proto": proto},
        )
        assert r.json() == {"ok": False, "error": "录制式供应商固定伪桥接"}


def test_toolproto_still_works_for_plain_custom_site(tmp_path):
    store, _registry, client = _make(tmp_path)
    store.add_account(
        "plainsite", "自建站",
        {"auth_token": "k", "base_url": "https://api.example.com/v1"},
    )
    r = client.post(
        "/admin/api/providers/toolproto",
        json={"provider": "plainsite", "proto": "pseudo"},
    )
    assert r.json()["ok"] is True, r.text
    cards = _cards(client)
    assert "recorded" not in cards["plainsite"], "普通自定义站不带录制标志"
    assert cards["plainsite"]["tool_proto"] == "pseudo"
