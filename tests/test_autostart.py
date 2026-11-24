"""开机自启模块测试（mock 注册表，跨平台可跑）。"""
from __future__ import annotations

import sys
import types

import pytest

from webai2api import autostart


class FakeKey:
    def __init__(self):
        self.values: dict[str, str] = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def winreg_stub(monkeypatch):
    key = FakeKey()
    fake = types.SimpleNamespace(
        HKEY_CURRENT_USER=1,
        KEY_SET_VALUE=2,
        REG_SZ=1,
        OpenKey=lambda *a, **k: key,
        CreateKeyEx=lambda *a, **k: key,
        SetValueEx=lambda k, n, r, t, v: k.values.__setitem__(n, v),
        QueryValueEx=lambda k, n: (k.values[n], 1) if n in k.values else (_ for _ in ()).throw(OSError("missing")),
        DeleteValue=lambda k, n: k.values.pop(n) if n in k.values else (_ for _ in ()).throw(FileNotFoundError()),
    )
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(autostart, "_supported", lambda: True)
    monkeypatch.setattr(autostart, "_legacy_lnk", lambda: __import__("pathlib").Path("/nonexistent.lnk"))
    return key


def test_enable_and_is_enabled(winreg_stub, monkeypatch):
    monkeypatch.setattr(autostart, "_exe_command", lambda: '"C:/x.exe" --background')
    assert autostart.is_enabled() is False
    res = autostart.enable()
    assert res["ok"] is True
    assert autostart.is_enabled() is True
    assert winreg_stub.values[autostart.VALUE_NAME].endswith("--background")


def test_disable(winreg_stub, monkeypatch):
    monkeypatch.setattr(autostart, "_exe_command", lambda: '"C:/x.exe" --background')
    autostart.enable()
    assert autostart.is_enabled() is True
    res = autostart.disable()
    assert res["ok"] is True
    assert autostart.is_enabled() is False


def test_toggle(winreg_stub, monkeypatch):
    monkeypatch.setattr(autostart, "_exe_command", lambda: '"C:/x.exe" --background')
    autostart.toggle()
    assert autostart.is_enabled() is True
    autostart.toggle()
    assert autostart.is_enabled() is False


def test_unsupported_platform(monkeypatch):
    monkeypatch.setattr(autostart, "_supported", lambda: False)
    assert autostart.is_enabled() is False
    assert autostart.enable()["ok"] is False
    assert autostart.disable()["ok"] is False
