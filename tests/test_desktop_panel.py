"""Local desktop connection previews must never require a model probe or a plaintext key."""
from pathlib import Path
from types import SimpleNamespace

from webai2api import admin_api, models_config


def test_local_catalog_respects_model_scope(monkeypatch):
    monkeypatch.setattr(models_config, "load", lambda: {
        "models": {"one": {"provider": "kimi"}, "two": {"provider": "qwen"}},
        "aliases": {"first": "one"},
    })
    rows = [{"key": "example-placeholder", "models": scope}
            for scope in ([], ["FIRST"], ["two"], ["unlisted"], [" "])]
    store = SimpleNamespace(list_keys=lambda: rows)
    keys = admin_api._panel_keys(store, [{"id": "one"}, {"id": "two"}])
    assert "visible_models" not in keys[0]
    assert [k["visible_models"] for k in keys[1:]] == [["one"], ["two"], [], []]
    assert all(k["key_masked"] and k["key"] != rows[0]["key"] for k in keys)


def test_preview_uses_placeholders_and_only_click_handlers_reveal():
    html = (Path(__file__).parents[1] / "webai2api/web/index.html").read_text("utf-8")
    preview = html.split("function rebuildSnippet(){", 1)[1].split("function buildClaudeSnippet", 1)[0]
    assert "<API_KEY>" in preview and "revealKeyById" not in preview
    assert "KEY_PLAIN" not in html and "__wbKey" not in html
    assert html.count("revealKeyById(") == 3  # declaration, view, copy
    assert "await revealKeyById(id)" in html.split("async function openKeyView(id)", 1)[1].split("function openKeyEdit", 1)[0]
    assert "await revealKeyById(k.id)" in html.split("window.copyConnection=", 1)[1].split("function rebuildSnippet", 1)[0]
    assert "window.addEventListener('pagehide',clearPrivateDialogs)" in html
    assert "current!==viewRequest" in html and "current?.id!==k.id" in html
    assert "include_network=false" in html
