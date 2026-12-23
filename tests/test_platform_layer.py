"""P6 平台层骨架测试（设计书 §6.1 / §6.2 / §9.1 P6）。

覆盖：
- ``WAPI_PLATFORM_BACKEND`` 三后端切换下，8 个平台模块都不抛异常、明确降级；
- browser：WebKitGTK 单一路线（qt 抛 ``UnsupportedBackendError``，auto→gtk）、
  ``probe()`` 不抛（gi 缺失 → engine_missing；gi 在但缺 typelib → engine_missing；
  完整依赖 → available）、macOS cocoa 单账号/整库隔离声明；
- proxy：macOS/Linux ``proxy_support()=={system}``、custom 抛 ``EgressUnsupported``、
  ``child_egress_env()=={}``；macOS TUN 对端判定不得用 ``is_private``；
- procs：POSIX ``start_new_session`` 与 ``os.killpg`` 调用路径；Windows taskkill 路径；
- capabilities：``PLATFORM_CAPABILITIES`` 每格带 status target/current；
  ``export_platform_capabilities.py --check`` 稳定 JSON + exit 0；
- tray/autostart/notify/logging 降级与 Windows 委托。
"""
from __future__ import annotations

import importlib
import json
import logging
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webai2api.platform import (  # noqa: E402
    autostart,
    browser,
    capabilities as caps,
    logging as platform_logging,
    notify,
    procs,
    proxy,
    tray,
)


def _set_backend(monkeypatch, value: str) -> None:
    monkeypatch.setenv("WAPI_PLATFORM_BACKEND", value)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("WAPI_PLATFORM_BACKEND", raising=False)
    monkeypatch.delenv("WAPI_BROWSER_BACKEND", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)


# ── 后端选择变量 ────────────────────────────────────────────────

def test_platform_backend_accepts_only_domain(monkeypatch):
    for val in ("win32", "darwin", "linux"):
        monkeypatch.setenv("WAPI_PLATFORM_BACKEND", val)
        assert caps.platform_backend() == val
    for bad in ("qt", "windows", "linux2", "bogus"):
        monkeypatch.setenv("WAPI_PLATFORM_BACKEND", bad)
        with pytest.raises(ValueError):
            caps.platform_backend()


def test_normalize_platform_maps_sys_platform_names():
    assert caps.normalize_platform("win32") == "windows"
    assert caps.normalize_platform("darwin") == "macos"
    assert caps.normalize_platform("linux") == "linux"
    with pytest.raises(ValueError):
        caps.normalize_platform("plan9")


# ── 非对应平台降级不抛 ──────────────────────────────────────────

@pytest.mark.parametrize("backend", ["darwin", "linux"])
def test_tray_degrades_without_backend(monkeypatch, backend, caplog):
    _set_backend(monkeypatch, backend)
    monkeypatch.setattr(tray, "_backend_importable", lambda b: "")
    assert tray.is_available() is False
    info = tray.capabilities()
    assert info["available"] is False
    assert info["implemented"] is False
    logger = logging.getLogger("test.platform.tray")
    assert tray.run_tray("http://127.0.0.1:8800/admin", "http://127.0.0.1:8800/v1", logger) is False
    tray.start_tray("http://127.0.0.1:8800/admin", logger)  # 不抛


def test_tray_windows_delegates_to_existing_module(monkeypatch):
    from webai2api import tray as win_tray

    _set_backend(monkeypatch, "win32")
    calls = []
    monkeypatch.setattr(win_tray, "run_tray", lambda a, b, l: calls.append(("run", a)) or True)
    monkeypatch.setattr(win_tray, "start_tray", lambda a, l: calls.append(("start", a)))
    logger = logging.getLogger("test.platform.tray.win")
    assert tray.run_tray("http://x/admin", "http://x/v1", logger) is True
    tray.start_tray("http://x/admin", logger)
    assert calls == [("run", "http://x/admin"), ("start", "http://x/admin")]


@pytest.mark.parametrize("backend", ["darwin", "linux"])
def test_autostart_degrades_on_non_windows(monkeypatch, backend):
    _set_backend(monkeypatch, backend)
    assert autostart.is_available() is False
    assert autostart.is_enabled() is False
    for res in (autostart.enable(), autostart.disable(), autostart.toggle()):
        assert res["ok"] is False
        assert res["supported"] is False
        assert res["reason"] == "not_implemented"
    info = autostart.capabilities()
    assert info["available"] is False and info["implemented"] is False


def test_autostart_content_builders():
    plist = autostart.launch_agent_plist("/Applications/webai2api.app/Contents/MacOS/webai2api")
    assert "com.webai2api.app" in plist
    assert "<key>RunAtLoad</key><true/>" in plist
    assert "--background" in plist
    assert plist.strip().endswith("</plist>")
    entry = autostart.xdg_desktop_entry('"/opt/webai2api/webai2api" --background')
    assert entry.startswith("[Desktop Entry]")
    assert "Exec=\"/opt/webai2api/webai2api\" --background" in entry
    assert autostart.launch_agent_path("/home/u").as_posix().endswith(
        "Library/LaunchAgents/com.webai2api.app.plist")
    assert autostart.xdg_autostart_path("/home/u/.config").as_posix().endswith(
        "autostart/webai2api.desktop")


@pytest.mark.parametrize("backend", ["darwin", "linux"])
def test_notify_falls_back_to_log_only(monkeypatch, backend):
    _set_backend(monkeypatch, backend)
    monkeypatch.setattr(notify.shutil, "which", lambda name: None)
    res = notify.notify("标题", "正文")
    assert res == {"delivered": True, "backend": "log_only"}
    info = notify.capabilities()
    assert info["best_effort"] is True
    assert info["available"] is False


def test_notify_windows_failure_falls_back(monkeypatch):
    _set_backend(monkeypatch, "win32")
    monkeypatch.setattr(notify, "_win_toast", lambda t, b: None)
    res = notify.notify("t", "b")
    assert res["backend"] == "log_only" and res["delivered"] is True


@pytest.mark.parametrize("backend", ["win32", "darwin", "linux"])
def test_proxy_args_and_support_matrix(monkeypatch, backend):
    _set_backend(monkeypatch, backend)
    assert proxy.is_available() is True
    assert proxy.child_egress_env("custom", "http://127.0.0.1:7890") == {}
    support = proxy.proxy_support()
    assert isinstance(support, set) and support
    if backend == "win32":
        assert support == {"direct", "system", "custom"}
        assert "--proxy-server" in proxy.proxy_args("direct")
        assert '--proxy-server="http://127.0.0.1:7890"' in proxy.proxy_args(
            "custom", "http://127.0.0.1:7890")
        assert proxy.proxy_args("system") == ""
    else:
        assert support == {"system"}
        assert proxy.proxy_args("system") == ""
        for mode in ("direct", "custom"):
            with pytest.raises(proxy.EgressUnsupported) as ei:
                proxy.proxy_args(mode, "http://127.0.0.1:7890")
            assert ei.value.code == "egress_unsupported_on_platform"


def test_proxy_capabilities_declare_linux_single_source(monkeypatch):
    _set_backend(monkeypatch, "linux")
    info = proxy.capabilities()
    assert info["browser_egress_modes"] == ["system"]
    assert info["child_egress_env"] == []
    _set_backend(monkeypatch, "darwin")
    assert proxy.capabilities()["browser_egress_modes"] == ["system"]


# ── TUN 检测纯逻辑 ──────────────────────────────────────────────

def test_darwin_tun_peer_must_not_use_is_private():
    # §6.1.4：198.18.0.1 是 Clash/Mihomo TUN 默认对端；is_private 为 True 不能用
    assert proxy._darwin_peer_is_reserved("198.18.0.1") is False
    assert proxy._darwin_peer_is_reserved("127.0.0.1") is True
    assert proxy._darwin_peer_is_reserved("link#4") is True
    assert proxy._darwin_peer_is_reserved("169.254.1.1") is True
    assert proxy._darwin_peer_is_reserved("not-an-ip") is True


def test_darwin_tun_detection_from_netstat_output(monkeypatch):
    fake = (
        "Routing tables\n"
        "Destination        Gateway            Flags        Netif Expire\n"
        "default            198.18.0.1         UGScg          utun4\n"
        "default            192.168.1.1        UGSc            en0\n"
    )

    def fake_run(cmd, **kw):
        return types.SimpleNamespace(stdout=fake, returncode=0)

    _set_backend(monkeypatch, "darwin")
    monkeypatch.setattr(proxy.subprocess, "run", fake_run)
    info = proxy.detect_tun()
    assert info["detected"] is True
    assert info["interface"] == "utun4"
    assert info["keyword"] == "utun"
    assert proxy.detect_tun_interface() == "utun"


def test_tun_detection_probe_failed_is_explicit(monkeypatch):
    _set_backend(monkeypatch, "darwin")
    monkeypatch.setattr(proxy, "_darwin_default_routes", lambda: None)
    info = proxy.detect_tun()
    assert info["detected"] is False
    assert info["method"] == "probe_failed"
    assert proxy.detect_tun_interface() == ""


# ── browser ─────────────────────────────────────────────────────

def test_select_backend_per_platform():
    assert browser.select_backend("auto", platform="win32") == "webview2"
    assert browser.select_backend("auto", platform="darwin") == "cocoa"
    assert browser.select_backend("auto", platform="linux") == "gtk"
    assert browser.select_backend("gtk", platform="linux") == "gtk"


def test_select_backend_rejects_qt_and_out_of_domain(monkeypatch):
    with pytest.raises(browser.UnsupportedBackendError) as ei:
        browser.select_backend("qt", platform="linux")
    assert ei.value.code == "unsupported_browser_backend"
    monkeypatch.setenv("WAPI_BROWSER_BACKEND", "qt")
    with pytest.raises(browser.UnsupportedBackendError):
        browser.select_backend(platform="linux")
    for bad in ("webkit", "qt5", "foo"):
        monkeypatch.setenv("WAPI_BROWSER_BACKEND", bad)
        with pytest.raises(ValueError):
            browser.select_backend(platform="linux")
    monkeypatch.delenv("WAPI_BROWSER_BACKEND", raising=False)
    with pytest.raises(ValueError):
        browser.select_backend("bogus", platform="linux")


def test_probe_linux_missing_gi_is_engine_missing(monkeypatch):
    _set_backend(monkeypatch, "linux")
    monkeypatch.setitem(sys.modules, "gi", None)  # import gi -> ImportError
    info = browser.probe()
    assert info["available"] is False
    assert info["engine"] == "gtk"
    assert info["reason"] == "engine_missing"
    assert info["proxy_support"] == ["system"]
    assert browser.is_available() is False


def test_probe_linux_gi_without_webkit_typelib(monkeypatch):
    """两层 require_version(4.1/4.0) 都失败 → engine_missing，不抛到请求路径。"""
    _set_backend(monkeypatch, "linux")
    calls = []

    def require_version(ns, ver):
        calls.append((ns, ver))
        raise ValueError(f"Namespace {ns} not available for version {ver}")

    fake_gi = types.ModuleType("gi")
    fake_gi.require_version = require_version
    monkeypatch.setitem(sys.modules, "gi", fake_gi)
    info = browser.probe()
    assert info["available"] is False
    assert info["reason"] == "engine_missing"
    assert calls == [("WebKit2", "4.1"), ("WebKit2", "4.0")]


def test_probe_linux_full_webkitgtk_route(monkeypatch):
    _set_backend(monkeypatch, "linux")
    calls = []

    def require_version(ns, ver):
        calls.append((ns, ver))

    fake_gi = types.ModuleType("gi")
    fake_gi.require_version = require_version
    repo = types.ModuleType("gi.repository")
    monkeypatch.setitem(sys.modules, "gi", fake_gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repo)
    monkeypatch.setitem(sys.modules, "gi.repository.WebKit2", types.ModuleType("WebKit2"))
    monkeypatch.setitem(sys.modules, "gi.repository.Gtk", types.ModuleType("Gtk"))
    info = browser.probe()
    assert calls == [("WebKit2", "4.1")]
    assert info["available"] is True
    assert info["engine"] == "gtk"
    assert info["profile_isolation"] == "per_account"
    assert info["reason"] == "no_display"  # 无 DISPLAY/WAYLAND_DISPLAY
    # G-L1 通过前 qwen 中继不声明支持
    assert info["qwen_relay"]["supported"] is False
    assert info["qwen_relay"]["reason"] == "gate_gl1_pending"
    monkeypatch.setenv("DISPLAY", ":99")
    info2 = browser.probe()
    assert info2["available"] is True and info2["reason"] == ""
    assert info2["proxy_support"] == ["system"]


def test_probe_macos_cocoa_single_account_declaration(monkeypatch):
    _set_backend(monkeypatch, "darwin")
    info = browser.probe()
    assert info["engine"] == "cocoa"
    assert info["single_account"] is True
    assert info["qwen_relay"]["supported"] is False
    assert info["qwen_relay"]["reason"] == "no_persistent_profile"
    assert info["proxy_support"] == ["system"]
    if info["available"]:
        assert info["profile_isolation"] == "whole_store"
        assert info["reason"] == "no_persistent_profile"
    else:
        assert info["reason"].startswith("engine_missing")
    # cocoa 无每账号 cookie 文件（整库隔离）
    assert browser.profile_cookie_files("acc-1") == []
    assert browser.read_cookies("acc-1")["reason"] == "no_persistent_profile"


def test_browser_open_login_and_kill_degrade_off_windows(monkeypatch, tmp_path):
    _set_backend(monkeypatch, "darwin")
    res = browser.open_login("acc-1")
    assert res["ok"] is False
    kill = browser.kill_profile_processes("acc-1")
    assert kill["ok"] is False and kill["reason"] == "not_implemented"


def test_probe_never_raises_when_backend_invalid(monkeypatch):
    monkeypatch.setenv("WAPI_PLATFORM_BACKEND", "qt")
    info = browser.probe()  # 自身不抛
    assert info["available"] is False
    assert info["reason"] == "unsupported_platform"


# ── procs ───────────────────────────────────────────────────────

def test_procs_spawn_kwargs_per_backend(monkeypatch):
    _set_backend(monkeypatch, "linux")
    assert procs.spawn_kwargs() == {"start_new_session": True}
    _set_backend(monkeypatch, "darwin")
    assert procs.spawn_kwargs() == {"start_new_session": True}
    _set_backend(monkeypatch, "win32")
    kw = procs.spawn_kwargs()
    assert "start_new_session" not in kw
    assert kw["creationflags"] == 0x08000000


@pytest.mark.parametrize("backend", ["win32", "darwin", "linux"])
def test_procs_terminate_invalid_pid_is_noop(monkeypatch, backend):
    _set_backend(monkeypatch, backend)
    assert procs.terminate_tree(0)["ok"] is False
    assert procs.kill_tree(-5)["method"] == "noop"
    assert procs.descendants(0) == []
    assert procs.is_alive(0) is False


def test_procs_posix_uses_os_killpg(monkeypatch):
    _set_backend(monkeypatch, "linux")
    sent = []
    monkeypatch.setattr(procs.os, "getpgid", lambda pid: 4242 if pid == 12345 else 1, raising=False)
    monkeypatch.setattr(procs.os, "killpg", lambda pgid, sig: sent.append((pgid, sig)), raising=False)
    monkeypatch.setattr(procs, "is_alive", lambda pid: False)
    res = procs.terminate_tree(12345, timeout=0.05)
    assert res == {"ok": True, "pid": 12345, "method": "killpg"}
    assert len(sent) == 1 and sent[0][0] == 4242


def test_procs_windows_uses_taskkill(monkeypatch):
    _set_backend(monkeypatch, "win32")
    called = []

    class _Res:
        returncode = 0

    def fake_run(args, **kw):
        called.append(args)
        return _Res()

    monkeypatch.setattr(procs.subprocess, "run", fake_run)
    res = procs.terminate_tree(1234, force=True)
    assert res == {"ok": True, "pid": 1234, "method": "taskkill"}
    assert called and called[0][:4] == ["taskkill", "/PID", "1234", "/T"]
    assert "/F" in called[0]


# ── logging ─────────────────────────────────────────────────────

def test_logging_has_no_is_available_and_writes_file(tmp_path):
    # §6.2：logging 用返回值表达可用性，不硬造 is_available()
    assert not hasattr(platform_logging, "is_available")
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    try:
        res = platform_logging.init_logging(directory=tmp_path)
        assert res["ok"] is True
        path = Path(res["path"])
        assert path.exists() and path.name == "webai2api.log"
        logging.getLogger("webai2api.test").info("hello-platform-log")
        for h in root.handlers:
            h.flush()
        assert "hello-platform-log" in path.read_text(encoding="utf-8", errors="replace")
    finally:
        for h in list(root.handlers):
            try:
                h.close()
            except Exception:  # noqa: BLE001
                pass
        root.handlers = saved_handlers
        root.setLevel(saved_level)


def test_logging_sink_writes_into_handler_stream(tmp_path):
    handler = platform_logging.open_log_handler(tmp_path)
    try:
        sink = platform_logging.LogSink(handler)
        sink.write("line-1")
        sink.flush()
        assert sink.isatty() is False
        handler.flush()
        text = Path(handler.baseFilename).read_text(encoding="utf-8")
        assert "line-1" in text
    finally:
        handler.close()


def test_logging_capabilities_declares_mechanism():
    info = platform_logging.capabilities()
    assert "RotatingFileHandler" in info["mechanism"]
    assert info["available"] is True


# ── capabilities 常量表 ─────────────────────────────────────────

def test_platform_capabilities_table_shape():
    table = caps.PLATFORM_CAPABILITIES
    assert table["schema_version"] == caps.SCHEMA_VERSION
    for status in ("target", "current"):
        for plat in ("windows", "macos", "linux"):
            for key in caps.CAPABILITY_KEYS:
                cell = table[status][plat][key]
                assert cell["status"] == status, (status, plat, key)
                assert cell["level"] in ("supported", "degraded", "unsupported")
    # §6.1 目标矩阵关键格
    tgt = table["target"]
    assert tgt["windows"]["tray"]["level"] == "supported"
    assert tgt["macos"]["profile_isolation"]["level"] == "degraded"
    assert tgt["macos"]["qwen_relay"]["reason"] == "no_persistent_profile"
    assert tgt["linux"]["browser_egress"]["modes"] == ["system"]
    assert tgt["macos"]["browser_egress"]["modes"] == ["system"]
    assert sorted(tgt["windows"]["browser_egress"]["modes"]) == ["custom", "direct", "system"]
    assert tgt["linux"]["browser_login"]["note"].startswith("WebKitGTK 唯一路线")
    assert tgt["linux"]["qwen_relay"]["level"] == "unsupported"
    assert caps.capability("macos", "qwen_relay", status="current")["level"] == "unsupported"
    with pytest.raises(KeyError):
        caps.capability("windows", "no_such_cap")
    with pytest.raises(ValueError):
        caps.capability("windows", "tray", status="future")


def test_export_platform_capabilities_check_is_stable_and_exit_zero():
    script = ROOT / "scripts" / "export_platform_capabilities.py"
    runs = [
        subprocess.run([sys.executable, str(script), "--check"],
                       cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                       timeout=60)
        for _ in range(2)
    ]
    for r in runs:
        assert r.returncode == 0, r.stderr
        assert "platform_capabilities check=ok" in r.stderr
    assert runs[0].stdout == runs[1].stdout
    data = json.loads(runs[0].stdout)
    assert data == caps.PLATFORM_CAPABILITIES
    # 与 --write 产物逐字节一致
    assert runs[0].stdout == caps.export_json()
