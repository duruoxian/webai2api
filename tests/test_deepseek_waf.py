"""DeepSeek WAF 挑战识别：202/405 与 x-amzn-waf-action / cf-mitigated 不能
被当成「上游正常结束但输出全空」重试（重试会加重风控）。"""
from __future__ import annotations

from types import SimpleNamespace

from webai2api.adapters.deepseek.services.deepseek_client import DeepSeekWebClient as DeepSeekClient


def _resp(status: int = 200, **headers: str):
    return SimpleNamespace(status=status, headers=headers)


def test_amzn_challenge_detected() -> None:
    r = _resp(200, **{"x-amzn-waf-action": "challenge"})
    assert "WAF challenge" in DeepSeekClient._waf_challenge_reason(r)


def test_amzn_captcha_detected() -> None:
    r = _resp(405, **{"x-amzn-waf-action": "captcha"})
    assert "captcha" in DeepSeekClient._waf_challenge_reason(r)


def test_cloudflare_challenge_detected() -> None:
    r = _resp(403, **{"cf-mitigated": "challenge"})
    assert "Cloudflare" in DeepSeekClient._waf_challenge_reason(r)


def test_bare_202_and_405_count_as_challenge() -> None:
    assert DeepSeekClient._waf_challenge_reason(_resp(202)) != ""
    assert DeepSeekClient._waf_challenge_reason(_resp(405)) != ""


def test_normal_200_is_not_a_challenge() -> None:
    assert DeepSeekClient._waf_challenge_reason(_resp(200)) == ""


def test_challenge_raises_readable_upstream_error() -> None:
    import pytest

    from webai2api.adapters.deepseek.services.deepseek_client import UpstreamAPIError

    client = DeepSeekClient.__new__(DeepSeekClient)  # 不初始化连接
    with pytest.raises(UpstreamAPIError) as ei:
        client._raise_if_waf_challenged(_resp(202, **{"x-amzn-waf-action": "challenge"}))
    assert "风控验证" in str(ei.value)
    assert "网页版正常聊一句" in str(ei.value)
