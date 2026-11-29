"""Task 1（录制式网页版接入）：store.add_account 收纳可选 profile 键。

RecordingProfile JSON 存 accounts.profile 列（schema 见
docs/superpowers/specs/2026-11-29-recorded-web-provider-design.md §4）：
- credentials["profile"] 为 dict → json.dumps 整体写入 profile 列；
- 不带 profile 键 → 行为与现状完全一致（profile 列为 '{}'）；
- profile 传字符串 → 原样存（向后兼容）。
"""

from __future__ import annotations

import json
from pathlib import Path

from webai2api.store import Store


def _store(tmp_path: Path) -> Store:
    """tmp_path 隔离的 store（仿 test_provider_toggle_1129 夹具）。"""
    return Store(tmp_path / "data" / "webai2api.db")


def test_add_account_profile_dict_roundtrip(tmp_path):
    """credentials["profile"] 为 dict 时写入 profile 列并可反序列化回来。"""
    store = _store(tmp_path)
    acc = store.add_account(
        "recsite", "录制号",
        {"auth_token": "x", "profile": {"recording": {"version": 1}}},
    )
    assert acc is not None
    assert json.loads(acc["profile"]) == {"recording": {"version": 1}}
    got = store.get_account(acc["id"])
    assert got is not None
    assert json.loads(got["profile"]) == {"recording": {"version": 1}}


def test_add_account_without_profile_keeps_default(tmp_path):
    """不带 profile 键：现状不变，profile 列为 '{}'。"""
    store = _store(tmp_path)
    acc = store.add_account("recsite", "普通号", {"auth_token": "x"})
    assert acc is not None
    assert acc["profile"] == "{}"


def test_add_account_profile_string_passthrough(tmp_path):
    """profile 传字符串时按原样存（向后兼容）。"""
    store = _store(tmp_path)
    acc = store.add_account(
        "recsite", "字符串号",
        {"auth_token": "x", "profile": '{"recording":{"version":1}}'},
    )
    assert acc is not None
    assert acc["profile"] == '{"recording":{"version":1}}'
