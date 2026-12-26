"""限流冷却：首次 60s、翻倍封顶 5 分钟；隔 10 分钟没再撞要重新计数。"""
from __future__ import annotations

import time
from types import SimpleNamespace

from webai2api.adapters.base import (
    AccountClient,
    RATE_COOLDOWN_CAP,
    RATE_COOLDOWN_FIRST,
    RATE_DECAY_SECONDS,
)


def _client() -> AccountClient:
    return AccountClient(
        {"id": "acc-x", "enabled": 1},
        client=None,
        config=SimpleNamespace(daily_request_limit=0),
        store=None,
    )


def test_first_rate_hit_cools_about_a_minute() -> None:
    ac = _client()
    ac.mark_bad(exc=RuntimeError("HTTP 429: rate limit"))
    left = ac.cooldown_left()
    assert 0 < left <= RATE_COOLDOWN_FIRST


def test_consecutive_rate_hits_double_then_cap() -> None:
    ac = _client()
    exc = RuntimeError("HTTP 429: rate limit")
    ac.mark_bad(exc=exc)
    first = ac.cooldown_left()
    ac.mark_bad(exc=exc)
    assert ac.cooldown_left() > first
    for _ in range(12):
        ac.mark_bad(exc=exc)
    assert ac.cooldown_left() <= RATE_COOLDOWN_CAP


def test_quiet_period_resets_the_counter(monkeypatch) -> None:
    ac = _client()
    exc = RuntimeError("HTTP 429: rate limit")
    for _ in range(5):
        ac.mark_bad(exc=exc)
    assert ac.cooldown_left() <= RATE_COOLDOWN_CAP
    # 模拟 10 分钟以上没再撞限流：下次从 60s 重新开始，而不是继续翻倍
    # 推进整只时钟，连同先前的冷却截止时间一起经过；不能只改上次命中时间。
    later = time.time() + RATE_DECAY_SECONDS + 1
    monkeypatch.setattr(time, "time", lambda: later)
    ac.mark_bad(exc=exc)
    assert ac.cooldown_left() == RATE_COOLDOWN_FIRST
    assert ac.rate_hits == 1


def test_non_rate_failures_keep_their_own_cooldown() -> None:
    ac = _client()
    ac.mark_bad(seconds=7, exc=RuntimeError("upstream 500"))
    assert 0 < ac.cooldown_left() <= 7
    assert ac.rate_hits == 0
