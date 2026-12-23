"""profile_lock 并发/占用测试（P4.5，设计书 §7.5）。

真文件、真线程；不启动任何浏览器。
"""
from __future__ import annotations

import json
import os
import threading
import time

import pytest

from webai2api import profile_lock


@pytest.fixture(autouse=True)
def _data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path))
    return tmp_path


def write_raw(acc_id: str, record) -> None:
    path = profile_lock.lock_path(acc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(record, str):
        path.write_text(record, encoding="utf-8")
    else:
        path.write_text(json.dumps(record), encoding="utf-8")


def test_acquire_release_and_probe(tmp_path):
    assert profile_lock.probe("acc-1")["busy"] is False
    lock = profile_lock.ProfileLock("acc-1", "login")
    assert lock.acquire() is True
    assert lock.held is True
    holder = profile_lock.probe("acc-1")
    assert holder["busy"] is True
    assert holder["holder"]["role"] == "login"
    assert holder["holder"]["pid"] == os.getpid()
    assert lock.release() is True
    assert profile_lock.probe("acc-1")["busy"] is False
    assert profile_lock.probe("acc-1")["state"] == "free"


def test_second_acquire_is_busy_and_release_frees_it():
    first = profile_lock.ProfileLock("acc-2", "relay")
    assert first.acquire() is True
    second = profile_lock.ProfileLock("acc-2", "login")
    assert second.acquire() is False
    assert profile_lock.acquire("acc-2", "login") is None
    assert first.release() is True
    assert second.acquire() is True
    second.release()


def test_roles_are_mutually_exclusive_in_both_directions():
    for held_role, wanted in (("login", "relay"), ("relay", "login")):
        acc = f"acc-{held_role}"
        held = profile_lock.ProfileLock(acc, held_role)
        assert held.acquire() is True
        assert profile_lock.ProfileLock(acc, wanted).acquire() is False
        held.release()


def test_stale_record_with_dead_pid_is_taken_over():
    write_raw("acc-3", {"role": "login", "pid": 999_999, "ts": time.time() - 600})
    assert profile_lock.probe("acc-3")["state"] == "stale"
    lock = profile_lock.ProfileLock("acc-3", "relay")
    assert lock.acquire() is True
    assert profile_lock.read_record(lock.path)["pid"] == os.getpid()
    lock.release()


def test_live_pid_is_never_preempted_even_when_timestamp_is_old():
    write_raw("acc-4", {"role": "relay", "pid": os.getpid(), "ts": time.time() - 600})
    assert profile_lock.probe("acc-4")["state"] == "held"
    assert profile_lock.ProfileLock("acc-4", "login").acquire() is False


def test_half_written_json_counts_as_busy():
    write_raw("acc-5", '{"role": "login", "pid": ')
    assert profile_lock.probe("acc-5")["busy"] is True
    assert profile_lock.ProfileLock("acc-5", "relay").acquire() is False


def test_long_dead_corrupt_file_allows_takeover():
    write_raw("acc-6", "{not json")
    path = profile_lock.lock_path("acc-6")
    old = time.time() - 1000  # > 2 × 180s
    os.utime(path, (old, old))
    assert profile_lock.probe("acc-6")["state"] == "stale"
    lock = profile_lock.ProfileLock("acc-6", "relay")
    assert lock.acquire() is True
    lock.release()


def test_release_never_deletes_someone_elses_record():
    write_raw("acc-7", {"role": "login", "pid": 999_998, "ts": time.time()})
    lock = profile_lock.ProfileLock("acc-7", "login")
    # 手工把自己标记为持有者（模拟接管后原持有者才回来）
    lock._held = True
    assert lock.release() is False
    assert profile_lock.lock_path("acc-7").exists()


def test_heartbeat_refreshes_timestamp():
    lock = profile_lock.ProfileLock("acc-8", "login", heartbeat_s=0.05)
    assert lock.acquire() is True
    first = profile_lock.read_record(lock.path)["ts"]
    time.sleep(0.3)
    second = profile_lock.read_record(lock.path)["ts"]
    assert second > first
    lock.release()


def test_concurrent_acquire_has_exactly_one_winner():
    barrier = threading.Barrier(8)
    results: list[bool] = []
    guard = threading.Lock()
    locks: list[profile_lock.ProfileLock] = []

    def worker():
        lock = profile_lock.ProfileLock("acc-9", "relay")
        barrier.wait(5.0)
        got = lock.acquire()
        with guard:
            results.append(got)
            if got:
                locks.append(lock)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert results.count(True) == 1
    assert len(locks) == 1
    assert locks[0].release() is True
    again = profile_lock.ProfileLock("acc-9", "relay")
    assert again.acquire() is True
    again.release()


def test_acquire_with_timeout_waits_for_release():
    held = profile_lock.ProfileLock("acc-10", "login")
    assert held.acquire() is True

    def release_later():
        time.sleep(0.3)
        held.release()

    threading.Thread(target=release_later, daemon=True).start()
    waiter = profile_lock.ProfileLock("acc-10", "relay")
    assert waiter.acquire(timeout=5.0) is True
    waiter.release()


def test_unknown_role_is_rejected():
    with pytest.raises(ValueError):
        profile_lock.ProfileLock("acc-11", "browser")


def test_clear_removes_lock_for_deleted_account():
    lock = profile_lock.ProfileLock("acc-12", "login")
    assert lock.acquire() is True
    profile_lock.clear("acc-12")
    assert not profile_lock.lock_path("acc-12").exists()
