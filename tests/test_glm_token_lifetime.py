"""GLM 登录寿命：refresh_token 轮换回写 + 设备指纹对齐。

2026-12-04 实网复盘发现两个会让账号「提前过期」的点：

1. 智谱的 refresh 响应可能下发新的 refresh_token（2026-12-04 本账号实测
   未轮换），客户端只更新内存、不落库；一旦上游轮换，sidecar 重启就退回
   旧 token，旧 token 若已作废 → 「登录过期」。
2. 登录 token（JWT）里带 device_id，但登录助手对智谱只写 ua/platform、
   profile.device_id 为空；客户端按账号 id 派生了另一个 id，每次请求都像
   「同 token 换了设备」——既是强风控信号，也会加速 token 失效。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging

from webai2api.adapters.chatglm.client import ChatGlmWebClient
from webai2api.adapters.chatglm.config import (
    GlmConfig,
    _device_id_from_token,
    _stable_device_id,
    build_config,
)


def _jwt(payload: dict) -> str:
    def enc(obj: dict) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{enc({'alg': 'HS256', 'typ': 'JWT'})}.{enc(payload)}.sig"


def test_device_id_from_token() -> None:
    tok = _jwt({"type": "refresh", "device_id": "16b75e64ebc94ac4bee2b7c2a861d06b"})
    assert _device_id_from_token({"auth_token": tok}) == (
        "16b75e64ebc94ac4bee2b7c2a861d06b"
    )


def test_device_id_from_token_ignores_bad_shapes() -> None:
    assert _device_id_from_token({"auth_token": "not-a-jwt"}) == ""
    assert _device_id_from_token({"auth_token": "a.b"}) == ""
    assert _device_id_from_token({"auth_token": ""}) == ""


def test_stable_device_id_prefers_profile_then_token() -> None:
    tok = _jwt({"device_id": "tok-dev"})
    assert _stable_device_id(
        {"id": "acc-1", "profile": json.dumps({"device_id": "prof-dev"}),
         "auth_token": tok}
    ) == "prof-dev"
    assert _stable_device_id({"id": "acc-1", "profile": "{}", "auth_token": tok}) == (
        "tok-dev"
    )


def test_stable_device_id_falls_back_to_hash() -> None:
    did = _stable_device_id({"id": "acc-1", "profile": "{}"})
    assert did == hashlib.sha256(b"glm-device:acc-1").hexdigest()[:32]


def _client(cfg: GlmConfig) -> ChatGlmWebClient:
    return ChatGlmWebClient(cfg, logging.getLogger("test.glm.token"))


def test_access_persists_rotated_refresh_token() -> None:
    saved: list[str] = []
    cfg = GlmConfig(refresh_token="old", on_refresh_token=saved.append)
    c = _client(cfg)
    c._post_json = lambda *a, **k: {
        "code": 0,
        "result": {"access_token": "acc", "refresh_token": "new"},
    }
    assert c._access() == "acc"
    assert cfg.refresh_token == "new"
    assert saved == ["new"]


def test_access_keeps_token_when_not_rotated() -> None:
    saved: list[str] = []
    cfg = GlmConfig(refresh_token="same", on_refresh_token=saved.append)
    c = _client(cfg)
    c._post_json = lambda *a, **k: {
        "code": 0,
        "result": {"access_token": "acc", "refresh_token": "same"},
    }
    assert c._access() == "acc"
    assert saved == []


def test_build_config_wires_account_and_persist_hook() -> None:
    class _Store:
        def __init__(self) -> None:
            self.updated: list[tuple] = []

        def get_setting(self, key: str, default: str) -> str:
            return default

        def update_account(self, account_id: str, **fields) -> None:
            self.updated.append((account_id, fields))

    store = _Store()
    acc = {"id": "acc-9", "auth_token": "old", "profile": "{}"}
    cfg = build_config(store, acc)
    assert cfg.account_id == "acc-9"
    assert cfg.on_refresh_token is not None
    cfg.on_refresh_token("rotated")
    assert store.updated == [("acc-9", {"auth_token": "rotated"})]


# ── 到期提醒（exp 固定 6 个月，刷新不会延长）────────────────


def test_warns_when_refresh_token_near_expiry(caplog) -> None:
    import time

    tok = _jwt({"type": "refresh", "exp": int(time.time()) + 3 * 86400})
    with caplog.at_level(logging.WARNING, logger="test.glm.expiry"):
        ChatGlmWebClient(
            GlmConfig(refresh_token=tok), logging.getLogger("test.glm.expiry")
        )
    assert any("过期" in r.getMessage() for r in caplog.records)


def test_no_warning_when_far_from_expiry(caplog) -> None:
    import time

    tok = _jwt({"type": "refresh", "exp": int(time.time()) + 90 * 86400})
    with caplog.at_level(logging.WARNING, logger="test.glm.expiry"):
        ChatGlmWebClient(
            GlmConfig(refresh_token=tok), logging.getLogger("test.glm.expiry")
        )
    assert not any("过期" in r.getMessage() for r in caplog.records)


def test_refresh_exp_days_parses_jwt() -> None:
    import time

    exp = int(time.time()) + 10 * 86400
    c = _client(GlmConfig(refresh_token=_jwt({"exp": exp})))
    assert c._refresh_exp_days() is not None
    assert abs(c._refresh_exp_days() - 10) < 0.1
    assert _client(GlmConfig(refresh_token="not-a-jwt"))._refresh_exp_days() is None

