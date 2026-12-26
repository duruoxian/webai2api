"""离线账号池冷却回归。只用内存记录、模拟时钟和空客户端。"""
from concurrent.futures import ThreadPoolExecutor
import logging
import threading
import time
from types import SimpleNamespace

import pytest

from webai2api.adapters import base
from webai2api.adapters.deepseek import pool as specialized


@pytest.fixture(params=["generic", "specialized"])
def env(request, monkeypatch):
    clock = SimpleNamespace(now=1000.0)
    fake_time = SimpleNamespace(time=lambda: clock.now, strftime=time.strftime)
    records = {"a": {"id": "a", "enabled": 1, "updated_at": 1}}
    store = SimpleNamespace(
        list_accounts=lambda _: [dict(row) for row in records.values()],
        get_stat=lambda *args: 0,
        bump_stat=lambda *args: None,
    )
    for module in (base, specialized):
        monkeypatch.setattr(module, "time", fake_time)
        monkeypatch.setattr(module, "account_ready", lambda row: True)
    logger = logging.getLogger(__name__)

    def config(_, row):
        return SimpleNamespace()

    def client(config, logger):
        return SimpleNamespace(request_queue=SimpleNamespace(pending=lambda: 0))

    if request.param == "generic":
        pool = base.GenericClientPool(store, "kimi", logger, config, client)
    else:
        monkeypatch.setattr(specialized, "build_config", config)
        monkeypatch.setattr(specialized, "DeepSeekWebClient", client)
        pool = specialized.ClientPool(store, logger)
    return pool, records, clock


@pytest.mark.parametrize(("left", "expected"), [
    (46, 46), (45, 45), (30, 30), (1.01, 2), (1, 1), (0.001, 1),
])
def test_no_early_pick_even_if_preferred_or_only_account(env, left, expected):
    pool, _, clock = env
    account = pool.pick()
    account.mark_bad(60, RuntimeError("HTTP 429"))
    clock.now = account.cooldown_until - left
    assert not account.healthy()
    assert pool.cooldowns() == {"a": expected}
    assert pool.pick() is None
    assert pool.pick(allowed={"a"}, prefer="a") is None
    clock.now = account.cooldown_until
    assert account.healthy()
    assert pool.cooldowns() == {}
    assert pool.pick() is account
    account.mark_ok()
    assert account.rate_hits == 0
    assert account.last_failure_reason == ""


def test_scoped_pick_and_busy_diagnosis_exclude_cooling(env):
    pool, rows, _ = env
    rows["b"] = dict(rows["a"], id="b")
    a, b = pool.available()
    a.mark_bad(30)
    assert pool.pick(prefer="a") is b
    assert pool.pick(exclude={"b"}) is None
    assert pool.pick(allowed={"a"}) is None
    if isinstance(pool, base.GenericClientPool):
        lease = b.try_lease()
        assert pool.pick(single_active=True) is None
        assert pool.all_busy()
        assert not pool.all_busy({"a"})
        lease.release()


def test_cooldown_survives_rename_refresh_disable_and_late_completion(env):
    pool, rows, _ = env
    old = pool.pick()
    old.mark_bad(exc=RuntimeError("HTTP 429"))
    rows["a"]["updated_at"] += 1
    pool.invalidate_accounts()
    renamed = pool.pick_by_id("a")
    assert renamed is not old and pool.pick() is None
    pool.refresh()
    assert pool.pick() is None
    rows["a"]["enabled"] = 0
    pool.invalidate_accounts()
    assert pool.cooldowns() == {} and pool.pick() is None
    rows["a"]["enabled"] = 1
    pool.invalidate_accounts()
    current = pool.pick_by_id("a")
    assert current is not renamed
    assert current.cooldown_left() == 60
    old.mark_bad(exc=RuntimeError("HTTP 429"))
    renamed.mark_ok()
    assert renamed.daily_used() == 1
    assert pool.cooldowns() == {"a": 120}
    assert current.rate_hits == 2
    assert current.last_failure_reason == "rate_limited"
    assert pool.pick() is None


def test_concurrent_late_results_do_not_shorten_longer_cooldown(env):
    pool, _, _ = env
    old = pool.pick()
    pool.refresh()
    current = pool.pick()
    gate = threading.Barrier(4)

    def finish(fn, *args):
        gate.wait(timeout=5)
        fn(*args)

    with ThreadPoolExecutor(max_workers=4) as workers:
        tasks = [
            workers.submit(finish, old.mark_bad, 600, RuntimeError("HTTP 401")),
            workers.submit(finish, current.mark_bad, 30, RuntimeError("timeout")),
            workers.submit(finish, old.mark_ok),
            workers.submit(finish, current.mark_ok),
        ]
        for task in tasks:
            task.result(timeout=10)
    assert current.cooldown_left() == 600
    assert current.last_failure_reason == "upstream_auth"
    assert pool.pick() is None


def test_restriction_is_not_shortened_by_later_rate_failure(env):
    pool, _, _ = env
    account = pool.pick()
    account.mark_bad(exc=RuntimeError("account suspended"))
    expected = (base.COOLDOWN_SECONDS if isinstance(pool, base.GenericClientPool)
                else specialized.BAN_COOLDOWN_SECONDS)
    account.mark_bad(exc=RuntimeError("429"))
    account.mark_ok()
    assert account.cooldown_left() == expected
    assert account.last_failure_reason == "account_banned"
    assert pool.pick() is None
