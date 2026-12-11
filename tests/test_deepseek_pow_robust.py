"""PoW challenge 响应异常时的健壮性回归测试。

事故（2026-10-27）：上游 token 失效时返回 ``{"code": 40003, "data": null}``，
``_get_pow_challenge`` 直接 ``payload["data"].get(...)`` 抛 AttributeError，
被网关包成 502「上游服务异常」，掩盖了真正原因（授权失效）。
现在必须抛带 code/msg 的 UpstreamAPIError。
"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from webai2api.adapters.deepseek.services.deepseek_client import UpstreamAPIError


def _client(payload):
    """构造一个只用于调用 _get_pow_challenge 的离线客户端。"""
    from webai2api.adapters.deepseek.services import deepseek_client as dc

    obj = object.__new__(dc.DeepSeekWebClient)
    obj.config = SimpleNamespace(
        pow_challenge_url="https://chat.deepseek.com/api/v0/chat/create_pow_challenge",
    )
    obj.auth = SimpleNamespace(
        get_auth_headers=lambda: {},
        absorb_response_cookies=lambda r: None,
        _read_json_response=lambda r: payload,
    )
    obj._urlopen = lambda *a, **k: nullcontext(SimpleNamespace(status=200, headers={}))
    return obj


@pytest.mark.parametrize(
    "payload,expect_hint",
    [
        (
            {
                "code": 40003,
                "data": None,
                "msg": "Authorization Failed (invalid token)",
            },
            "40003",
        ),
        ({"code": 401, "data": None, "msg": "unauthorized"}, "data 为空"),
        ({"code": 0, "data": {}, "msg": ""}, "格式异常"),
        ({"code": 0, "data": {"biz_data": None}, "msg": ""}, "格式异常"),
    ],
)
def test_pow_challenge_bad_shape_raises_upstream_error(payload, expect_hint):
    client = _client(payload)
    with pytest.raises(UpstreamAPIError) as ei:
        client._get_pow_challenge()
    assert expect_hint in str(ei.value)


def test_pow_challenge_auth_failure_maps_to_403():
    """code=40003 属于授权失效，应映射 403 而不是 500，便于上层分类换号。"""
    client = _client({"code": 40003, "data": None, "msg": "Authorization Failed"})
    with pytest.raises(UpstreamAPIError) as ei:
        client._get_pow_challenge()
    assert ei.value.status_code == 403
