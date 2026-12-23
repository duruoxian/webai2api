"""面板主题系统一致性测试（静态检查，不打上游）。

规格（2026-11-24 用户拍板）：只保留白 / 黑两套主题。
液态浅深、极简白黑、自定义底色、强调色、背景纹理（圆点/线条/方格等）
全部下线——这些"乱七八糟"的选项删干净，不准回归。

约束链：THEMES 注册表（light/dark） ↔ app.css（:root 白 + dark 黑变量块）
↔ 启动白名单 ↔ 深色组件选择器组，四处必须对齐。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "webai2api" / "web"
PANEL = "index.html"
CORE_VARS = ("--bg", "--text", "--accent", "--surface-top", "--input-bg", "--shadow")

EXPECTED = {"light", "dark"}
RETIRED_THEMES = {
    "mono-light", "mono-dark", "custom", "paper", "sakura", "neon", "terminal",
}
RETIRED_PATTERNS = ("dots", "grid", "lines", "cross", "waves", "weave", "veil")


def _panel() -> str:
    return (ROOT / PANEL).read_text(encoding="utf-8")


def _css() -> str:
    return (ROOT / "app.css").read_text(encoding="utf-8")


def _themes_table(html: str) -> list[dict]:
    m = re.search(r"const THEMES=\[(.*?)\];", html, re.S)
    assert m, "THEMES 注册表缺失"
    ids = re.findall(r"\{id:'([a-z-]+)'", m.group(1))
    darks = re.findall(r"\{id:'([a-z-]+)'[^}]*dark:(true|false)", m.group(1))
    return [{"id": i, "dark": dict(darks)[i] == "true"} for i in ids]


def test_theme_registry_is_white_black_only():
    table = _themes_table(_panel())
    assert {t["id"] for t in table} == EXPECTED, "主题注册表应只有 light/dark"
    for retired in RETIRED_THEMES:
        assert retired not in {t["id"] for t in table}, f"已退役主题 {retired} 不应回归"


def test_theme_dark_flags():
    for t in _themes_table(_panel()):
        assert t["dark"] == (t["id"] == "dark"), t


def test_css_has_exactly_white_and_black():
    css = _css()
    # 白色由 :root 承担
    root = re.search(r":root\{(.*?)\}", css, re.S)
    assert root, ":root 白色主题变量块缺失"
    for v in CORE_VARS:
        assert v in root.group(1), f":root 缺核心变量 {v}"
    # 黑色由 html[data-theme=dark] 承担
    dark = re.search(r"html\[data-theme=dark\]\{(.*?)\}", css, re.S)
    assert dark, "app.css 缺 dark 变量块"
    for v in CORE_VARS:
        assert v in dark.group(1), f"dark 缺核心变量 {v}"
    # 退役主题的 CSS 变量块不得残留
    for retired in RETIRED_THEMES:
        assert f"html[data-theme={retired}]" not in css, f"残留退役主题 CSS: {retired}"


def test_boot_whitelist_and_picker_ui():
    html = _panel()
    m = re.search(r"if\(\['light','dark'\].indexOf\(saved\)<0\)", html)
    assert m, "启动白名单应只认 light/dark"
    assert 'id="themeChips"' in html, "缺主题选择器容器"
    assert "renderThemeChips" in html, "缺选择器渲染函数"
    assert "isDarkTheme(currentTheme())" in html, "玻璃特效未用主题判定"


def test_default_theme_is_white():
    html = _panel()
    # 首绘兜底：localStorage 无值/非法 → light
    assert "var t='light';" in html
    assert "if(saved==='dark') t='dark';" in html
    # 运行时兜底
    assert "return THEMES.some(x=>x.id===t)?t:'light';" in html
    assert "if(!THEMES.some(x=>x.id===t)) t='light';" in html


def test_no_legacy_theme_controls_in_html():
    html = _panel()
    for marker in (
        "customBgRow", "applyCustomBg", "renderBgPick", "renderPatternChips",
        "patternChips", "toggleMiniPicker", "openNativePicker",
        "applyPattern", "bgHex", "miniPicker",
    ):
        assert marker not in html, f"残留旧主题控件/函数: {marker}"


def test_no_legacy_pattern_or_accent_css():
    css = _css()
    for pat in RETIRED_PATTERNS:
        assert f"data-pattern={pat}" not in css, f"残留纹理 CSS: {pat}"
    for attr in ("data-bgmode", "data-accent", "--pat-ink", "font-family:\"Noto Serif SC\""):
        assert attr not in css, f"残留旧主题 CSS: {attr}"


def test_panel_opens_in_browser_no_webview_window(monkeypatch, tmp_path):
    """运行真实桌面入口；仅替换 HTTP/Store/图标，不创建真实 UI 或进程。"""
    import builtins
    import importlib.util
    import logging
    import os
    import sys
    import threading
    import webbrowser
    from types import SimpleNamespace
    from unittest.mock import Mock

    from webai2api import app as app_mod, bootstrap, paths, tray

    spec = importlib.util.spec_from_file_location("offline_panel_run", ROOT.parent.parent / "run.py")
    run = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run)
    main_thread = threading.main_thread()
    assert threading.current_thread() is main_thread
    # 仅替换 run 的线程工厂，不改全局 threading，也不启动 HTTP/托盘线程。
    run_threads = SimpleNamespace(
        Event=threading.Event, Lock=threading.Lock,
        current_thread=threading.current_thread, main_thread=threading.main_thread,
        Thread=lambda *a, **kw: SimpleNamespace(
            start=lambda: None, join=lambda: None, is_alive=lambda: False),
    )
    monkeypatch.setattr(run, "threading", run_threads)
    monkeypatch.setattr(run, "os", SimpleNamespace(
        name="nt", path=os.path, environ=os.environ, chmod=lambda *a: None))
    handler = logging.NullHandler()
    handler.baseFilename = str(tmp_path / "unused.log")
    monkeypatch.setattr(run, "_open_log", lambda *a: handler)
    root_logger = logging.getLogger()
    monkeypatch.setattr(root_logger, "handlers", [])
    monkeypatch.setattr(root_logger, "level", root_logger.level)
    monkeypatch.setattr(run, "_wait_port", lambda *a: True)
    store = SimpleNamespace(get_setting=lambda key, default="": default)
    app = SimpleNamespace(state=SimpleNamespace(
        store=store, instance_id="offline-panel", stop_event=threading.Event()))
    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(bootstrap, "ensure_ready", lambda **kw: store)
    monkeypatch.setattr(bootstrap, "shutdown_ready", Mock())
    monkeypatch.setattr(app_mod, "create_default_app", lambda **kw: app)
    closed = Mock()
    monkeypatch.setattr(app_mod, "shutdown_app", closed)
    opened = Mock()
    monkeypatch.setattr(webbrowser, "open", opened)
    run_on = []

    def icon_run():
        run_on.append(threading.current_thread())
        assert threading.current_thread() is main_thread, "icon.run 必须在主线程调用"
        opened.assert_called_once_with("http://127.0.0.1:8811/admin")

    icon = SimpleNamespace(run=icon_run, stop=Mock())
    build_icon = Mock(return_value=icon)
    monkeypatch.setattr(tray, "_build_icon", build_icon)
    original_import = builtins.__import__

    def no_webview(name, *args, **kwargs):
        assert name.split(".")[0] not in ("webview", "pywebview"), "桌面面板不得加载 pywebview"
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_webview)
    monkeypatch.setenv("WAPI_INTERNAL_TOKEN", "offline-panel-token")
    monkeypatch.setattr(sys, "argv", ["run.py", "--port", "8811"])
    run.main()
    assert run_on == [main_thread], "真实桌面入口必须调用现有图标的阻塞主循环"
    build_icon.assert_called_once_with(
        "http://127.0.0.1:8811/admin", "http://127.0.0.1:8811/v1", logging.getLogger("webai2api"))
    assert icon.stop.called
    closed.assert_called_once_with(app)


def test_panel_critical_markers():
    pro = _panel()
    for marker in (
        "cleanupBrowserResidue",
        "/browser/cleanup",
        "wapi_theme",
        "browserLogin",
        "openAccModal",
        "renderKeys",
        "THEMES",
    ):
        assert marker in pro, f"开发端面板缺关键标记: {marker}"


def test_primary_button_follows_theme_accent():
    css = _css()
    assert "background:var(--accent-grad)" in css, ".btn 必须使用 --accent-grad"
    root = re.search(r":root\{(.*?)\}", css, re.S)
    assert root and "--accent-grad:" in root.group(1), ":root 缺 --accent-grad"


def test_dark_inputs_have_visible_border():
    css = _css()
    assert "html[data-theme=dark] input" in css
    assert "border-color:rgba(255,255,255,.17)" in css
