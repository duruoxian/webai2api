"""ToolProfile：内置 5 份、覆盖校验、注册表热加载。"""
from __future__ import annotations

from webai2api.tools import registry


def test_builtin_profiles_cover_five_providers():
    from webai2api.tools.profile import BUILTIN_PROFILES

    assert set(BUILTIN_PROFILES) == {"deepseek", "chatglm", "kimi", "qwen", "cantrust"}
    assert BUILTIN_PROFILES["deepseek"].mode == "native"
    assert BUILTIN_PROFILES["qwen"].format == "tag"
    assert BUILTIN_PROFILES["cantrust"].format == "marker"
    assert all(p.max_calls >= 1 for p in BUILTIN_PROFILES.values())


def test_validate_profile_rejects_bad_mode():
    from webai2api.tools.profile import validate_profile

    assert validate_profile("x", {"mode": "magic"}) is None
    assert validate_profile("x", {"format": "xml"}) is None
    assert validate_profile("x", {"max_calls": 0}) is None
    assert validate_profile("x", {"accept": []}) is None


def test_validate_profile_accepts_partial_override():
    from webai2api.tools.profile import validate_profile

    p = validate_profile("cantrust", {"format": "tag", "max_calls": 2})
    assert p is not None and p.format == "tag" and p.max_calls == 2
    assert p.provider == "cantrust"


def test_missing_file_falls_back_to_builtin(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "profiles_path", lambda: tmp_path / "nope.json")
    assert registry.get_profile("qwen").format == "tag"


def test_override_applies_and_hot_reloads(tmp_path, monkeypatch):
    p = tmp_path / "tool_profiles.json"
    monkeypatch.setattr(registry, "profiles_path", lambda: p)
    registry.reload_profiles()

    p.write_text('{"version":1,"profiles":{"qwen":{"max_calls":2}}}', encoding="utf-8")
    assert registry.get_profile("qwen").max_calls == 2

    p.write_text('{"version":1,"profiles":{"qwen":{"max_calls":3}}}', encoding="utf-8")
    assert registry.get_profile("qwen").max_calls == 3


def test_unknown_provider_gets_safe_default(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "profiles_path", lambda: tmp_path / "nope.json")

    p = registry.get_profile("brand-new-site")
    assert p.mode == "pseudo" and p.format == "marker" and p.max_calls == 1


def test_broken_json_does_not_raise(tmp_path, monkeypatch):
    p = tmp_path / "tool_profiles.json"
    p.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(registry, "profiles_path", lambda: p)

    assert registry.get_profile("kimi").format == "dsml"


def test_invalid_entry_is_dropped_not_applied(tmp_path, monkeypatch):
    p = tmp_path / "tool_profiles.json"
    p.write_text(
        '{"version":1,"profiles":{"kimi":{"format":"xml"}}}', encoding="utf-8"
    )
    monkeypatch.setattr(registry, "profiles_path", lambda: p)

    # 整条丢弃并沿用内置，而不是把 format 换成非法值
    assert registry.get_profile("kimi").format == "dsml"
