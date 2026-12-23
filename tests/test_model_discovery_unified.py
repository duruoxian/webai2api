"""站点模型识别：注册即生效，漏登记的两个坑自动补齐。"""
from __future__ import annotations

from webai2api import model_discovery, models_config


def _patch(tmp_path, monkeypatch):
    monkeypatch.setattr(
        models_config, "config_path", lambda: tmp_path / "models.json"
    )


def test_register_provider_adds_prefix_and_fallback(tmp_path, monkeypatch):
    _patch(tmp_path, monkeypatch)
    models_config.register_provider("mysite", ["mysite-1", "mysite-2"])

    cfg = models_config.load(force=True)
    pairs = [p for p in cfg["prefixes"] if p[1] == "mysite"]
    assert len(pairs) == 1 and pairs[0][0].startswith("mysite")
    assert cfg["fallbacks"]["mysite"] == "mysite-1"
    assert cfg["models"]["mysite-1"]["provider"] == "mysite"
    assert cfg["models"]["mysite-2"]["provider"] == "mysite"
    assert models_config.provider_for("mysite-2") == "mysite"


def test_longest_prefix_wins(tmp_path, monkeypatch):
    _patch(tmp_path, monkeypatch)
    models_config.register_provider("q", ["q-1"])
    models_config.register_provider("qwen", ["qwen-1"])

    assert models_config.provider_for("qwen-1") == "qwen"
    assert models_config.provider_for("q-1") == "q"


def test_register_provider_is_idempotent(tmp_path, monkeypatch):
    _patch(tmp_path, monkeypatch)
    models_config.register_provider("mysite", ["mysite-1"])
    models_config.register_provider("mysite", ["mysite-1", "mysite-2"])

    cfg = models_config.load(force=True)
    pairs = [p for p in cfg["prefixes"] if p[1] == "mysite"]
    assert len(pairs) == 1
    assert cfg["models"]["mysite-1"]["provider"] == "mysite"
    assert cfg["models"]["mysite-2"]["provider"] == "mysite"


def test_register_transport_wires_discovery(tmp_path, monkeypatch):
    _patch(tmp_path, monkeypatch)

    calls = {"n": 0}

    def probe():
        calls["n"] += 1
        return ["site-a", "site-b"]

    model_discovery.register_transport("site", probe)
    found = model_discovery.discover("site")

    assert calls["n"] == 1
    assert "site-a" in found and "site-b" in found
    assert models_config.provider_for("site-b") == "site"
    assert models_config.default_model("site") == "site-a"


def test_probe_failure_falls_back_to_local_sources(tmp_path, monkeypatch):
    _patch(tmp_path, monkeypatch)

    def broken_probe():
        raise RuntimeError("站点接口改版了")

    model_discovery.register_transport("flaky", broken_probe)
    # 探测炸掉不该抛，只是没有自报模型
    assert model_discovery.discover("flaky") == []
