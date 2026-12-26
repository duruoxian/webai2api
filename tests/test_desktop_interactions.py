"""Desktop entry, tray and panel tests. No actual browser, registry or service."""
from __future__ import annotations

import http.client
import json
import logging
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import run
from webai2api import autostart, system_api, tray

LOG = logging.getLogger(__name__)


def test_update_dispatch_does_not_initialize_service(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["webai2api.exe", "--update-desktop"])
    updater = Mock(return_value=9)
    monkeypatch.setitem(sys.modules, "scripts.desktop_update", SimpleNamespace(main=updater))
    monkeypatch.setattr(run, "_open_log", Mock(side_effect=AssertionError))
    with pytest.raises(SystemExit) as result:
        run.main()
    assert result.value.code == 9
    updater.assert_called_once_with()


@pytest.mark.parametrize("arg", ["--headless", "--login", "--relay-qwen", "--relay-yuanbao",
                                 "--background", "--update-desktop", ""])
def test_interactive_failure_feedback_only(monkeypatch, arg):
    notify = Mock()
    monkeypatch.setattr(sys, "argv", ["app", arg])
    monkeypatch.setattr(run, "main", Mock(side_effect=SystemExit(2)))
    monkeypatch.setattr(tray, "desktop_warning", notify)
    with pytest.raises(SystemExit) as result:
        run._entrypoint()
    assert result.value.code == 2
    assert notify.call_count == int(not arg)


@pytest.mark.parametrize("raw", ["-1", "0", "65536", "not-a-port"])
def test_default_env_port_must_be_valid(monkeypatch, raw):
    monkeypatch.setenv("WEBAI2API_PORT", raw)
    assert run._default_port() == 8800


def test_port_search_does_not_overflow(monkeypatch):
    sock = MagicMock()
    sock.__enter__.return_value = sock
    sock.bind.side_effect = [OSError("occupied"), None]
    sock.getsockname.return_value = ("127.0.0.1", 54891)
    monkeypatch.setattr(run.socket, "socket", Mock(return_value=sock))
    assert run._find_free_port(65535) == 54891
    assert [call.args[0][1] for call in sock.bind.call_args_list] == [65535, 0]


def test_double_click_waits_for_starting_instance(monkeypatch, tmp_path):
    opened = Mock(return_value=True)
    monkeypatch.setattr(tray.webbrowser, "open", opened)
    conn = MagicMock()
    conn.getresponse.return_value.status = 200
    conn.getresponse.return_value.read.side_effect = [
        b'{"ready":true}',  # stale port belonging to an unrelated app
        json.dumps(dict(ready=True, instance_id="ours", protocol_version=1,
                        accounts_available=0)).encode(),
    ]
    connect = Mock(return_value=conn)
    monkeypatch.setattr(http.client, "HTTPConnection", connect)
    values = iter(["54201", "54202"])
    file = tmp_path / "current_port.txt"
    monkeypatch.setattr(run.time, "sleep", lambda _: file.write_text(next(values)))
    assert run._open_existing_panel(tmp_path, LOG)
    assert [call.args[1] for call in connect.call_args_list] == [54201, 54202]
    opened.assert_called_once_with("http://127.0.0.1:54202/admin")


@pytest.mark.parametrize("error", [None, OSError("unavailable")])
def test_browser_failure_shows_actual_endpoint(monkeypatch, error):
    notify = Mock()
    monkeypatch.setattr(tray, "desktop_warning", notify)
    monkeypatch.setattr(tray.webbrowser, "open", Mock(return_value=False, side_effect=error))
    tray.open_panel("http://127.0.0.1:8813/admin", LOG)
    assert "http://127.0.0.1:8813/admin" in notify.call_args.args[0]


def _tray(monkeypatch, icon, stop):
    monkeypatch.setattr(run, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(tray, "_build_icon", lambda *args: icon)
    app = SimpleNamespace(state=SimpleNamespace(store=SimpleNamespace(
        get_setting=lambda key, default: default)))
    return run._desktop_tray(app, "admin", "api", {"stop": stop}, LOG)


def test_stop_before_win32_tray_ready(monkeypatch):
    stop, early, stopped = threading.Event(), threading.Event(), threading.Event()
    stop.set()
    icon = SimpleNamespace(visible=False)

    def start():
        assert early.wait(2)
        icon.visible = True
        assert stopped.wait(2)

    icon.run = start
    icon.stop = lambda: stopped.set() if icon.visible else early.set()
    assert _tray(monkeypatch, icon, stop)


def test_tray_start_failure_leaves_service_alive(monkeypatch):
    stop = threading.Event()
    icon = SimpleNamespace(run=Mock(side_effect=OSError("tray unavailable")), stop=Mock())
    with pytest.raises(OSError, match="tray unavailable"):
        _tray(monkeypatch, icon, stop)
    assert not stop.is_set()
    icon.stop.assert_called_once()


def test_old_autostart_path_can_be_repaired(monkeypatch):
    key = MagicMock()
    value = ['"C:/removed/app.exe" --background']
    registry = SimpleNamespace(
        REG_SZ=1, HKEY_CURRENT_USER=2, KEY_SET_VALUE=3,
        OpenKey=lambda *args: key, CreateKeyEx=lambda *args: key,
        QueryValueEx=lambda *args: (value[0], 1),
        SetValueEx=lambda *args: value.__setitem__(0, args[-1]),
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(autostart, "_supported", lambda: True)
    monkeypatch.delenv("APPDATA", raising=False)
    cmd = '"C:/new folder/app.exe" --background'
    monkeypatch.setattr(autostart, "_exe_command", lambda: cmd)
    assert autostart._legacy_lnk() is None
    assert not autostart.is_enabled()
    assert autostart.toggle()["ok"]
    assert autostart.is_enabled()
    assert value == [cmd]


def _panel():
    app = FastAPI()
    app.include_router(system_api.create_system_router(Mock(), LOG))
    return app


@pytest.mark.parametrize("mode", ["portable", "isolated", "fallback"])
def test_panel_reads_active_log_without_polluting_sidecar(monkeypatch, tmp_path, mode):
    from webai2api import paths

    cache = tmp_path / "program"
    cache.mkdir()
    (cache / "bundle.json").write_bytes(b"fixture")
    data = tmp_path / "isolated data"
    data.mkdir()
    monkeypatch.setattr(paths, "user_data_dir", lambda: data)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    if mode == "portable":
        monkeypatch.delenv("WAPI_DATA_DIR", raising=False)
        expected = cache / "webai2api.log"
    else:
        monkeypatch.setenv("WAPI_DATA_DIR", str(data))
        expected = data / "logs/webai2api.log"
        if mode == "fallback":
            (data / "logs").touch()  # cannot create directory
            expected = data / "webai2api.log"
    handler = run._open_log(str(cache))
    try:
        handler.handle(logging.LogRecord("test", logging.INFO, "", 0, "offline log", (), None))
        assert expected.read_text(encoding="utf-8").strip() == "offline log"
        if mode != "portable":
            assert list(cache.iterdir()) == [cache / "bundle.json"]
        app = _panel()
        app.state.log_path = handler.baseFilename
        with TestClient(app) as client:
            response = client.get("/admin/api/system/logs")
            assert response.json() == {"ok": True, "lines": ["offline log"]}
    finally:
        handler.close()


def test_panel_without_handler_respects_data_override(monkeypatch, tmp_path):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path))
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs/webai2api.log").write_text("isolated\n", encoding="utf-8")
    with TestClient(_panel()) as client:
        assert client.get("/admin/api/system/logs").json()["lines"] == ["isolated"]


def test_panel_uses_graceful_shutdown_callback(monkeypatch):
    app = _panel()
    monkeypatch.setattr(system_api.os, "_exit", Mock(side_effect=AssertionError))
    with TestClient(app) as client:
        url = "/admin/api/system/shutdown"
        assert client.post(url).json()["ok"] is False
        app.state.shutdown_callback = Mock()
        assert client.post(url).json() == {"ok": True}
        app.state.shutdown_callback.assert_called_once_with()


@pytest.mark.parametrize("write_ok,readback", [(False, False), (True, False), (True, True)])
def test_panel_autostart_verifies_write(monkeypatch, write_ok, readback):
    write = Mock(return_value=write_ok)
    monkeypatch.setattr(system_api, "set_autostart", write)
    monkeypatch.setattr(system_api, "autostart_enabled", lambda: readback)
    with TestClient(_panel()) as client:
        url = "/admin/api/system/autostart"
        assert not client.post(url, json={"enabled": "false"}).json()["ok"]
        write.assert_not_called()
        result = client.post(url, json={"enabled": True}).json()
        assert result["ok"] == (write_ok and readback)
        assert result["autostart"] == readback
