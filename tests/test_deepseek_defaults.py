from __future__ import annotations

from webai2api.adapters.deepseek.services.translator import (
    _apply_extra_body,
    _resolve_model_and_type,
)


class _Cfg:
    default_model = "deepseek-v4.1-flash"
    search_enabled = True


def test_v41_flash_defaults_to_thinking():
    _, model_type, thinking = _resolve_model_and_type(
        {"model": "deepseek-v4.1-flash"}, _Cfg()
    )
    assert model_type == "default"
    assert thinking is True


def test_reasoning_effort_disables_thinking():
    search, thinking = _apply_extra_body(
        {"model": "deepseek-v4.1-flash", "reasoning_effort": "low"}, True, _Cfg()
    )
    assert thinking is False
    assert search is True


def test_search_defaults_on_and_can_be_disabled():
    search, thinking = _apply_extra_body({"model": "deepseek-v4.1-flash"}, True, _Cfg())
    assert search is True
    assert thinking is True

    search, thinking = _apply_extra_body(
        {"extra_body": {"search_enabled": False, "thinking_enabled": False}},
        True,
        _Cfg(),
    )
    assert search is False
    assert thinking is False
