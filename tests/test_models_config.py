"""模型配置外置 / 热加载 / 兜底透传 / 自动发现 的单元测试。"""
from __future__ import annotations

import json

from webai2api import models_config as mc


def test_default_config_shape():
    c = mc._normalize({})
    assert set(c["models"]) >= {"deepseek", "chatglm", "kimi", "qwen"}
    assert "kimi-k3" in c["models"]["kimi"]
    assert isinstance(c["aliases"], dict)
    assert isinstance(c["internal_map"], dict)


def test_normalize_ignores_junk(monkeypatch, tmp_path):
    monkeypatch.setattr(mc, "config_path", lambda: tmp_path / "models.json")
    (tmp_path / "models.json").write_text(
        json.dumps({"models": {"kimi": ["kimi-new", 123, "  "]},
                    "aliases": {"latest": "kimi-new"}}),
        encoding="utf-8",
    )
    c = mc.load(force=True)
    assert c["models"]["kimi"] == ["kimi-new"]
    assert c["aliases"]["latest"] == "kimi-new"
    # 未提供的平台继续用代码兜底
    assert "deepseek-v4.1-flash" in c["models"]["deepseek"]


def test_hot_reload_on_mtime(monkeypatch, tmp_path):
    path = tmp_path / "models.json"
    monkeypatch.setattr(mc, "config_path", lambda: path)
    path.write_text(json.dumps({"models": {"kimi": ["a"]}}), encoding="utf-8")
    assert mc.provider_models("kimi") == ["a"]
    path.write_text(json.dumps({"models": {"kimi": ["b"]}}), encoding="utf-8")
    assert mc.provider_models("kimi") == ["b"]


def test_provider_for_prefixed_and_unknown():
    assert mc.provider_for("kimi-anything") == "kimi"
    assert mc.provider_for("GLM-9") == "chatglm"
    assert mc.provider_for("qwen9-max") == "qwen"
    assert mc.provider_for("totally-unknown") == "deepseek"


def test_internal_id_and_alias(monkeypatch, tmp_path):
    path = tmp_path / "models.json"
    monkeypatch.setattr(mc, "config_path", lambda: path)
    mc.save({
        "models": {"kimi": ["kimi-k4"]},
        "internal_map": {"kimi-k4": "k4-agent"},
        "aliases": {"latest": "kimi-k4"},
    })
    assert mc.internal_id("kimi-k4") == "k4-agent"
    assert mc.canonical_name("latest") == "kimi-k4"
    assert mc.resolve_model("latest") == "kimi-k4"
    # 未知模型原样透传（前缀路由交给调用方）
    assert mc.resolve_model("kimi-k5") == "kimi-k5"


def test_discover_all_merges_and_degrades(monkeypatch, tmp_path):
    path = tmp_path / "models.json"
    monkeypatch.setattr(mc, "config_path", lambda: path)
    mc.save({"models": {"kimi": ["kimi-k3"]}})
    mc.register_discoverer("kimi", lambda: ["kimi-k3", "kimi-k9"])
    mc.register_discoverer("chatglm", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    result = mc.discover_all()
    assert result["ok"] is False
    assert "kimi-k9" in result["added"]["kimi"]
    assert "chatglm" in result["errors"]
    assert "kimi-k9" in mc.provider_models("kimi")


def test_corrupt_config_falls_back(monkeypatch, tmp_path):
    path = tmp_path / "models.json"
    monkeypatch.setattr(mc, "config_path", lambda: path)
    path.write_text("{not valid json", encoding="utf-8")
    c = mc.load(force=True)
    assert "kimi-k3" in c["models"]["kimi"]
