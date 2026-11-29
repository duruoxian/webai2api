"""Task 4（录制式接入）：注册表分派 + 周期健康检查豁免。

覆盖计划 Task 4 Step 1 的三组钉子：
- (a) 账号 profile 带 recording 的 provider → registry（构造与 ensure_pool
  两条路径）分派进 RecordedPool，且 pool_for_model 按 ``provider-模型`` /
  ``provider/模型`` 路由到它；
- (b) 无 recording 的自定义站仍走 openai_compat 通用池（行为逐点不变）；
- (c) check_all 对 periodic_health_enabled=False 的池跳过（守卫按池属性
  判定；未注入池查找时退回按账号 profile.recording 判定）——周期检查
  绝不烧录制站额度（计划 Review Focus #5）。

另钉「分派不能缓存死」：录制配置是创建端点后来才写进账号列的，
ensure_pool 每次都按现账号判断（含普通池已缓存后的换建）。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from webai2api.adapters.base import GenericClientPool
from webai2api.adapters.openai_compat.client import OpenAICompatClient
from webai2api.adapters.recorded.pool import RecordedPool
from webai2api.health import HealthMonitor
from webai2api.providers import ProviderRegistry
from webai2api.store import Store

LG = logging.getLogger("webai2api.test.recorded.registry")


@pytest.fixture(autouse=True)
def _isolated_models_config(monkeypatch, tmp_path):
    """models.json 指向测试私有路径：路由前缀不受开发机 data/models.json 影响。"""
    from webai2api import models_config as mc

    monkeypatch.setattr(mc, "config_path", lambda: tmp_path / "models.json")
    yield


def _recording() -> dict:
    """规格 §4 的 RecordingProfile 最小样例（内联，同 test_recorded_client）。"""
    return {
        "version": 1,
        "transport_mode": "http",
        "request": {
            "method": "POST",
            "url": "https://site.example/api/chat",
            "headers": {"x-static": "s1"},
            "cred_slots": {
                "Authorization": "bearer:auth_token",
                "Cookie": "cookie",
            },
            "body_template": '{"message":"{{prompt}}","stream":true}',
            "history_slot": None,
            "conv_slot": None,
        },
        "parser": {
            "type": "sse",
            "text_path": "choices.0.delta.content",
            "event_filter": None,
            "done_marker": None,
        },
        "model": {"default": "web"},
        "capture_meta": {"recorded_at": 0, "source": "har",
                         "site_url": "https://site.example"},
    }


# ── (a) 录制式 provider → RecordedPool 分派 + 模型路由 ────────

def test_recorded_provider_builds_recorded_pool_and_routes(tmp_path):
    store = Store(tmp_path / "data" / "webai2api.db")
    store.add_account(
        "recsite", "录制号",
        {"auth_token": "tok-abc", "cookie": "k=v",
         "profile": {"recording": _recording()}},
    )
    # 注册表构造即分派（ProviderRegistry.__init__ 对库里已有 provider 建池）
    registry = ProviderRegistry(store, LG)
    assert "recsite" in registry.available_providers()
    registry.ensure_pool("recsite")  # 幂等：已建池直接复用
    pool = registry._pools["recsite"]
    assert isinstance(pool, RecordedPool)
    assert type(pool) is not GenericClientPool, "录制式绝不能落进 openai_compat 通用池"

    from webai2api import models_config

    models_config.register_provider("recsite", ["web"])
    # 计划钉死的路由形态：provider-模型（前缀 prov 匹配）
    assert registry.pool_for_model("recsite-web") is pool
    # 面板/规格口径的「站点名/模型」同样按前缀路由到录制式池
    assert registry.pool_for_model("recsite/web") is pool
    # 池里确实装着回放客户端
    pool.refresh()
    items = pool.available()
    assert len(items) == 1
    assert items[0].client.transport.provider == "recsite"


def test_ensure_pool_picks_up_recording_profile_written_later(tmp_path):
    """录制配置在注册表建成之后才写进账号列（创建端点的真实时序）。"""
    store = Store(tmp_path / "data" / "webai2api.db")
    registry = ProviderRegistry(store, LG)
    assert "recsite" not in registry.available_providers()
    store.add_account(
        "recsite", "录制号",
        {"auth_token": "tok", "profile": {"recording": _recording()}},
    )
    registry.ensure_pool("recsite")
    assert isinstance(registry._pools["recsite"], RecordedPool)


def test_ensure_pool_swaps_cached_compat_pool_after_recording_added(tmp_path):
    """普通池已缓存后才出现录制配置 → ensure_pool 按现账号换建录制池。"""
    store = Store(tmp_path / "data" / "webai2api.db")
    store.add_account(
        "mixedsite", "普通号",
        {"auth_token": "k", "base_url": "https://api.example.com/v1"},
    )
    registry = ProviderRegistry(store, LG)
    assert type(registry._pools["mixedsite"]) is GenericClientPool
    store.add_account(
        "mixedsite", "录制号",
        {"auth_token": "t", "profile": {"recording": _recording()}},
    )
    registry.ensure_pool("mixedsite")
    assert isinstance(registry._pools["mixedsite"], RecordedPool)


# ── (b) 无 recording 的自定义站仍走 openai_compat ─────────────

def test_plain_custom_site_still_openai_compat(tmp_path):
    from webai2api import models_config

    store = Store(tmp_path / "data" / "webai2api.db")
    store.add_account(
        "mysite", "自建站",
        {"auth_token": "k", "base_url": "https://api.example.com/v1"},
    )
    registry = ProviderRegistry(store, LG)
    registry.ensure_pool("mysite")
    pool = registry._pools["mysite"]
    assert type(pool) is GenericClientPool, "无录制配置的自定义站必须仍是 openai_compat 通用池"
    assert not isinstance(pool, RecordedPool)

    models_config.register_provider("mysite", ["mysite-1"])
    assert registry.pool_for_model("mysite-1") is pool
    pool.refresh()
    items = pool.available()
    assert len(items) == 1
    assert isinstance(items[0].client, OpenAICompatClient)
    assert items[0].client.config.base_url == "https://api.example.com/v1"


# ── (c) check_all 跳过 periodic_health_enabled=False 的池 ─────

def _checked_hook(monkeypatch):
    """桩掉真正的检查请求；返回记录调用账号的列表。"""
    from webai2api import health as health_mod

    checked: list[dict] = []

    def fake_check(account: dict):
        checked.append(account)
        return "ok", {}, "", ""

    monkeypatch.setattr(health_mod, "check_account", fake_check)
    return checked


def test_check_all_skips_pool_with_periodic_health_disabled(tmp_path, monkeypatch):
    store = Store(tmp_path / "data" / "webai2api.db")
    acc = store.add_account("recsite", "录制号", {"auth_token": "tok"})
    store.update_account(
        acc["id"], profile=json.dumps({"recording": _recording()})
    )
    checked = _checked_hook(monkeypatch)

    class _StubPool:
        """最小桩：只带守卫属性（与 RecordedPool 的类属性同款）。"""

        periodic_health_enabled = False

    mon = HealthMonitor(store, LG, pool_of=lambda p: _StubPool())
    assert mon.check_all() == []
    assert checked == [], "守卫命中的账号绝不能真的发起检查请求"

    # 对照：池声明允许周期检查（守卫属性缺失 = 默认允许）→ 照常检查
    mon_ok = HealthMonitor(store, LG, pool_of=lambda p: object())
    res = mon_ok.check_all()
    assert [r["id"] for r in res] == [acc["id"]]
    assert [r["status"] for r in res] == ["ok"]
    assert len(checked) == 1


def test_check_all_falls_back_to_profile_recording_without_pool_lookup(tmp_path, monkeypatch):
    """app.py 现签名构造（不传池查找）→ 退回按账号 profile.recording 判定。"""
    store = Store(tmp_path / "data" / "webai2api.db")
    acc = store.add_account("recsite", "录制号", {"auth_token": "tok"})
    store.update_account(
        acc["id"], profile=json.dumps({"recording": _recording()})
    )
    checked = _checked_hook(monkeypatch)

    mon = HealthMonitor(store, LG)
    assert mon.check_all() == []
    assert checked == []

    plain = store.add_account("plainprov", "普通号", {"auth_token": "t2"})
    res = mon.check_all()
    assert [r["id"] for r in res] == [plain["id"]]
    assert len(checked) == 1, "录制式账号持续跳过，普通账号照常检查"
