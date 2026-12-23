"""Thin-shell and plan-only CLI contracts; no real BrowserSessionHost required."""
from __future__ import annotations

import builtins
import importlib
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from scripts.yuanbao_spike import harness
from webai2api import yuanbao_relay

ROOT = Path(__file__).resolve().parents[1]
HOST_MODULE = "webai2api.browser_session"


@pytest.mark.parametrize("entry, args", [
    ("run_yuanbao_relay", ("offline-account",)), ("stop_all_yuanbao_relays", ()),
])
def test_missing_host_fails_closed_for_both_entry_points(monkeypatch, entry, args):
    monkeypatch.setitem(sys.modules, HOST_MODULE, None)
    with pytest.raises(RuntimeError, match="^browser_session host not installed$"):
        getattr(yuanbao_relay, entry)(*args)


def test_import_is_lazy_and_does_not_require_browser_or_host(monkeypatch):
    real_import = builtins.__import__
    imports = []

    def guarded_import(name, *args, **kwargs):
        imports.append(name)
        if "browser_session" in name or name in {"webview", "pywebview"}:
            raise AssertionError("optional host/browser imported eagerly")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    importlib.reload(yuanbao_relay)
    assert not any("browser_session" in name for name in imports)


def test_shell_delegates_only_to_kind_yuanbao(monkeypatch):
    calls = []
    module = types.ModuleType(HOST_MODULE)

    class FakeHost:
        def __init__(self, *, kind):
            calls.append(("construct", kind))

        def run(self, account_id):
            calls.append(("run", account_id))

        def stop_all(self):
            calls.append(("stop_all",))

    module.BrowserSessionHost = FakeHost
    monkeypatch.setitem(sys.modules, HOST_MODULE, module)
    yuanbao_relay.run_yuanbao_relay("offline-account")
    yuanbao_relay.stop_all_yuanbao_relays()
    assert calls == [
        ("construct", "yuanbao"), ("run", "offline-account"),
        ("construct", "yuanbao"), ("stop_all",),
    ]


def test_host_runtime_failure_is_not_swallowed_or_replaced(monkeypatch):
    module = types.ModuleType(HOST_MODULE)

    class BrokenHost:
        def __init__(self, *, kind):
            raise ValueError("host startup failed")

    module.BrowserSessionHost = BrokenHost
    monkeypatch.setitem(sys.modules, HOST_MODULE, module)
    with pytest.raises(ValueError, match="host startup failed"):
        yuanbao_relay.run_yuanbao_relay("offline-account")


def test_shell_contains_no_independent_runtime_or_state_io():
    source = Path(yuanbao_relay.__file__).read_text(encoding="utf-8")
    for forbidden in (
        "webview.create_window", "ThreadingHTTPServer", "read_state", "write_state",
        "state_path", "read_text(", "write_text(", "open(", "subprocess", "urllib",
    ):
        assert forbidden not in source


def subprocess_env():
    return {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}


def test_missing_host_exits_nonzero_without_starting_a_fallback():
    code = (
        "import sys; sys.modules['webai2api.browser_session'] = None; "
        "from webai2api.yuanbao_relay import run_yuanbao_relay; "
        "run_yuanbao_relay('offline-account')"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True,
        text=True, encoding="utf-8", env=subprocess_env(), timeout=15,
    )
    assert completed.returncode != 0
    assert "RuntimeError: browser_session host not installed" in completed.stderr


def test_harness_help_module_entry_point_is_runnable():
    completed = subprocess.run(
        [sys.executable, "-m", "scripts.yuanbao_spike.harness", "--help"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        env=subprocess_env(), timeout=15,
    )
    assert completed.returncode == 0, completed.stderr
    assert "PLAN-ONLY" in completed.stdout
    for flag in ("--step", "--provider", "--account", "--route", "--show", "--out"):
        assert flag in completed.stdout
    for step in harness.STEPS:
        assert step in completed.stdout


@pytest.mark.parametrize("step", harness.STEPS)
def test_each_harness_step_only_prints_a_plan_and_leaves_output_absent(
    step, tmp_path, monkeypatch, capsys,
):
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "planned-report"
    result = harness.main([
        "--step", step, "--provider", "yuanbao", "--account", "offline-account",
        "--route", "R2", "--show", "--out", str(out),
    ])
    output = capsys.readouterr().out
    assert result == 3  # Missing evidence is not reported as success.
    assert "status=blocked phase0_executed=false" in output
    assert f"[{step}] WOULD check:" in output
    assert "WOULD produce:" in output
    assert "show_requested=true (no window opened)" in output
    assert "V2/V3/V5/V6" in output
    assert not out.exists()
    assert list(tmp_path.iterdir()) == []
    if step in {"p0-4", "p0-5"}:
        assert "p0-4-R1" not in output and "p0-5-R1" not in output
        assert f"{step}-R2" in output


def test_default_plan_contains_six_steps_and_four_separate_route_outputs(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert harness.main([]) == 3
    output = capsys.readouterr().out
    for step in harness.STEPS:
        assert f"[{step}] WOULD check:" in output
    for route in harness.ROUTES:
        assert f"p0-4-{route}.raw.jsonl" in output
        assert f"p0-5-{route}.stop.json" in output
    assert "never switch to plan C" in output
    assert list(tmp_path.iterdir()) == []


def test_harness_import_and_plan_do_not_load_browser_or_network_clients():
    # Separate process: existing pytest plugins cannot hide an eager import.
    code = """
import builtins
import socket
real_import = builtins.__import__
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in {'webview', 'pywebview', 'webai2api'} or name in {'urllib.request', 'http.client'}:
        raise AssertionError('forbidden browser/network dependency: ' + name)
    return real_import(name, *args, **kwargs)
def no_connect(*args, **kwargs):
    raise AssertionError('network attempted')
builtins.__import__ = guarded
socket.socket.connect = no_connect
socket.socket.connect_ex = no_connect
socket.create_connection = no_connect
from scripts.yuanbao_spike.harness import main
raise SystemExit(main(['--step', 'p0-1']))
"""
    completed = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", env=subprocess_env(), timeout=15,
    )
    assert completed.returncode == 3, completed.stderr
    assert "No checks executed or files written" in completed.stdout


def test_harness_rejects_unrelated_providers():
    with pytest.raises(SystemExit) as caught:
        harness.main(["--provider", "hunyuan"])
    assert caught.value.code == 2
