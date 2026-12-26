"""Service lifecycle regressions using only fake HTTP, processes and clocks."""
from __future__ import annotations

import asyncio
import http.client
import importlib.util
import io
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from webai2api import app as app_mod
from webai2api import qwen_relay

LOGGER = logging.getLogger("test.service.lifecycle")


@pytest.fixture
def run_module():
    path = Path(__file__).resolve().parents[1] / "run.py"
    spec = importlib.util.spec_from_file_location("offline_service_run", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.mark.parametrize("reply,expected", [
    ({"ready": True, "instance_id": "ours"}, True),
    ({"ready": True, "instance_id": "other-process"}, False),
    ({"ready": False, "instance_id": "ours"}, False),
    ({"status": "ok"}, False),
])
def test_readiness_requires_own_http_instance(run_module, monkeypatch, reply, expected):
    clock = Clock()
    monkeypatch.setattr(run_module.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(run_module.time, "sleep", clock.sleep)
    monkeypatch.setattr(run_module.time, "time", clock.monotonic)
    calls = []

    class Connection:
        def __init__(self, host, port, timeout):
            calls.append((host, port))

        def request(self, method, path, **kwargs):
            assert (method, path) == ("GET", "/health")

        def getresponse(self):
            return SimpleNamespace(status=200, read=lambda *a: json.dumps(reply).encode())

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    # A successful TCP connect must not be enough to pass readiness.
    monkeypatch.setattr(run_module.socket, "socket", lambda *a, **kw: SimpleNamespace(
        __enter__=lambda self: self, __exit__=lambda *a: None))
    holder = {"port": 8800, "instance_id": "ours", "failed": ""}
    assert run_module._wait_port(holder, timeout=0.5) is expected
    assert calls


def test_readiness_follows_port_retry_and_stops_on_failure(run_module, monkeypatch):
    holder = {"port": 8800, "instance_id": "ours", "failed": ""}
    clock = Clock()
    seen = []
    monkeypatch.setattr(run_module.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(run_module.time, "time", clock.monotonic)

    def sleep(seconds):
        clock.sleep(seconds)
        holder["port"] = 8801

    monkeypatch.setattr(run_module.time, "sleep", sleep)

    class Connection:
        def __init__(self, host, port, timeout):
            self.port = port
            seen.append(port)

        def request(self, *a, **kw):
            if self.port == 8800:
                raise OSError("not listening yet")

        def getresponse(self):
            return SimpleNamespace(status=200, read=lambda *a: b'{"ready":true,"instance_id":"ours"}')

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    assert run_module._wait_port(holder, timeout=1)
    assert seen == [8800, 8801]
    holder["failed"] = "startup failed"
    seen.clear()
    assert run_module._wait_port(holder, timeout=1) is False
    assert seen == []


class FakeThread:
    def __init__(self, target=None, *, name="", daemon=True, **kwargs):
        self.target = target
        self.name = name
        self.daemon = daemon
        self.alive = False

    def start(self):
        self.alive = True

    def join(self, timeout=None):
        self.alive = False

    def is_alive(self):
        return self.alive


class Store:
    db_path = Path("offline.db")

    def __init__(self):
        self.events = []

    def ensure_internal_key(self, *args):
        pass

    def get_setting(self, key, default=""):
        return default

    def set_setting(self, *args):
        pass

    def prune_usage(self, *args):
        self.events.append("prune")
        return 0

    def checkpoint(self):
        self.events.append("checkpoint")

    def close(self):
        self.events.append("close")


@pytest.fixture
def app_dependencies(monkeypatch):
    from webai2api import model_discovery

    monkeypatch.setattr(model_discovery, "bind_store", lambda *a: None)
    monkeypatch.setattr(model_discovery, "register_all", lambda: None)
    monkeypatch.setattr(app_mod, "LoginManager", lambda *a: SimpleNamespace())
    monkeypatch.setattr(app_mod, "create_gateway_router", lambda *a: APIRouter())
    monkeypatch.setattr(app_mod, "create_admin_router", lambda *a: APIRouter())
    monkeypatch.setattr("webai2api.system_api.create_system_router", lambda *a: APIRouter())
    registry = SimpleNamespace(available=lambda: [], all_accounts=lambda: [])
    monkeypatch.setattr(app_mod, "ProviderRegistry", lambda *a: registry)
    return registry


def test_default_app_defers_background_work_and_closes_original_store(monkeypatch, app_dependencies):
    from webai2api import bootstrap

    store = Store()
    tasks = []
    monkeypatch.setattr(bootstrap, "ensure_ready", lambda **kw: kw.get("store") or store)

    def cleaner(*args, **kwargs):
        assert kwargs["stop_event"] is app.state.stop_event
        task = FakeThread()
        task.start()
        tasks.append(task)
        return task

    monkeypatch.setattr(app_mod, "start_usage_cleaner", cleaner)
    monkeypatch.setattr(app_mod, "start_session_cleaner", cleaner)
    monkeypatch.setattr(qwen_relay, "start_memory_guard", cleaner)
    stop_relays = Mock(return_value={})
    monkeypatch.setattr(qwen_relay, "stop_all_relays", stop_relays)
    monkeypatch.setattr(app_mod, "HealthMonitor", lambda *a: SimpleNamespace(
        start=lambda: None, stop=lambda: store.events.append("monitor_stop"), _thread=None))
    app = app_mod.create_default_app(store=store)
    assert tasks == []
    with TestClient(app, base_url="http://127.0.0.1:8800", client=("127.0.0.1", 1234)) as client:
        response = client.get("/health")
        assert response.json()["instance_id"] == app.state.instance_id
        assert response.json()["ready"] is True
        assert len(tasks) == 3
    assert app.state.stop_event.is_set()
    assert app.state.ready is False
    assert all(not task.is_alive() for task in tasks)
    assert store.events[-2:] == ["checkpoint", "close"]
    assert store.events.index("monitor_stop") < store.events.index("checkpoint")
    stop_relays.assert_called_once()
    app_mod.shutdown_app(app)
    assert store.events.count("close") == 1


def test_cleaners_obey_pre_set_stop_without_store_access(monkeypatch, app_dependencies):
    made = []

    def thread(*a, **kw):
        task = FakeThread(*a, **kw)
        made.append(task)
        return task

    monkeypatch.setattr(app_mod.threading, "Thread", thread)
    stopped = threading.Event()
    stopped.set()
    store = SimpleNamespace(get_setting=Mock(side_effect=AssertionError("read after stop")))
    app_mod.start_usage_cleaner(store, LOGGER, stop_event=stopped)
    app_mod.start_session_cleaner(app_dependencies, LOGGER, stop_event=stopped)
    for task in made:
        task.target()
    store.get_setting.assert_not_called()


def test_graceful_exit_signals_server_and_joins_without_new_store(run_module, monkeypatch):
    server = SimpleNamespace(should_exit=False)
    worker = FakeThread()
    worker.start()
    app = SimpleNamespace(state=SimpleNamespace(stop_event=threading.Event()))
    cleanup = Mock()
    monkeypatch.setattr(app_mod, "shutdown_app", cleanup, raising=False)
    monkeypatch.setattr(run_module.os, "_exit", Mock(side_effect=AssertionError("hard exit")))
    assert run_module._graceful_exit(server, worker, app) is True
    assert server.should_exit is True
    assert app.state.stop_event.is_set()
    assert not worker.is_alive()
    cleanup.assert_called_once_with(app)


@pytest.mark.parametrize("headless", [False, True])
def test_readiness_failure_never_publishes_port_or_opens_panel(run_module, monkeypatch, tmp_path, headless):
    from webai2api import bootstrap
    import webbrowser

    store = Store()
    fake_app = SimpleNamespace(state=SimpleNamespace(instance_id="ours", stop_event=threading.Event()))
    handler = logging.NullHandler()
    handler.baseFilename = str(tmp_path / "unused.log")
    monkeypatch.setattr(run_module, "_open_log", lambda *a: handler)
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    monkeypatch.setattr(run_module, "_find_free_port", lambda *a: 8800)
    monkeypatch.setattr(run_module, "_wait_port", lambda *a, **kw: False)
    monkeypatch.setattr(run_module.threading, "Thread", FakeThread)
    monkeypatch.setattr(bootstrap, "ensure_ready", lambda **kw: store)
    release = Mock()
    monkeypatch.setattr(bootstrap, "shutdown_ready", release, raising=False)
    monkeypatch.setattr(app_mod, "create_default_app", lambda **kw: fake_app)
    monkeypatch.setattr(app_mod, "shutdown_app", Mock(), raising=False)
    monkeypatch.setattr(run_module.os, "_exit", Mock(side_effect=AssertionError("hard exit")))
    opened = Mock()
    monkeypatch.setattr(webbrowser, "open", opened)
    monkeypatch.setattr("webai2api.tray.run_tray", lambda *a: True)
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_INTERNAL_TOKEN", "offline-internal")
    monkeypatch.setattr(sys, "argv", ["run.py", *(["--headless"] if headless else [])])
    with pytest.raises(SystemExit) as error:
        run_module.main()
    assert error.value.code == 1
    assert not (tmp_path / "data" / "current_port.txt").exists()
    opened.assert_not_called()
    release.assert_called()


@pytest.mark.parametrize("headless", [False, True])
@pytest.mark.parametrize("http_ready", [False, True])
@pytest.mark.parametrize("failed", ["", "synthetic server failure"])
def test_authenticated_shutdown_during_readiness_is_not_startup_failure(
        run_module, monkeypatch, tmp_path, headless, http_ready, failed):
    from webai2api import bootstrap
    import webbrowser

    app = SimpleNamespace(state=SimpleNamespace(
        instance_id="ours", stop_event=threading.Event()))
    handler = logging.NullHandler()
    handler.baseFilename = str(tmp_path / "unused.log")
    monkeypatch.setattr(run_module, "_open_log", lambda *a: handler)
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    monkeypatch.setattr(run_module.threading, "Thread", FakeThread)
    monkeypatch.setattr(bootstrap, "ensure_ready", lambda **kw: Store())
    released = Mock()
    monkeypatch.setattr(bootstrap, "shutdown_ready", released)
    monkeypatch.setattr(app_mod, "create_default_app", lambda **kw: app)
    closed = Mock()
    monkeypatch.setattr(app_mod, "shutdown_app", closed)
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_INTERNAL_TOKEN", "offline-internal")
    monkeypatch.setattr(sys, "argv", ["run.py", "--port", "8811", *(["--headless"] if headless else [])])
    opened = Mock()
    monkeypatch.setattr(webbrowser, "open", opened)
    tray = Mock(side_effect=AssertionError("cancelled startup must not open tray"))
    monkeypatch.setattr(run_module, "_desktop_tray", tray)

    def readiness(holder):
        server = SimpleNamespace(should_exit=False)
        holder["server"] = server
        # The HTTP auth/instance checks invoke this callback before this caller's
        # private HTTP readiness probe can finish observing the running server.
        app.state.shutdown_callback()
        assert holder["stop"].is_set() and server.should_exit
        holder["failed"] = failed
        holder["stopped"].set()
        return http_ready

    monkeypatch.setattr(run_module, "_wait_port", readiness)
    if failed:
        with pytest.raises(SystemExit) as error:
            run_module.main()
        assert error.value.code == 1, "an actual server failure must not be hidden by stop"
    else:
        assert run_module.main() is None
    assert not (tmp_path / "data" / "current_port.txt").exists()
    opened.assert_not_called()
    tray.assert_not_called()
    closed.assert_called_once_with(app)
    released.assert_called_once()


def test_bootstrap_shutdown_clears_cached_store_and_releases_lock(monkeypatch):
    from webai2api import bootstrap

    store = Store()
    monkeypatch.setattr(bootstrap, "_ready_store", store)
    release = Mock()
    if hasattr(bootstrap, "single_instance"):
        monkeypatch.setattr(bootstrap.single_instance, "release_all", release)
    else:
        monkeypatch.setattr(bootstrap, "_release_lock", release)
    bootstrap.shutdown_ready(store=store, logger=LOGGER)
    assert store.events == ["checkpoint", "close"]
    assert bootstrap._ready_store is None
    release.assert_called_once()


@pytest.fixture
def relay_control(monkeypatch, tmp_path):
    from webai2api import relay_control as control

    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(control, "_OWNED_CHILDREN", {})
    # Any unmocked process action is a test failure, never a real termination.
    monkeypatch.setattr(os, "kill", Mock(side_effect=AssertionError("unexpected OS signal")))
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=AssertionError("unexpected process command")))
    return control


def test_external_live_pid_is_not_killed_or_forgotten(relay_control, monkeypatch):
    state = {"pid": 987654, "port": 12345, "token": "offline-token", "provider": "qwen"}
    monkeypatch.setattr(relay_control.relay_state, "read_state", lambda *a: dict(state))
    cleared = Mock()
    monkeypatch.setattr(relay_control.relay_state, "clear_state", cleared)
    monkeypatch.setattr(relay_control, "pid_alive", lambda *a: True)
    monkeypatch.setattr(relay_control, "_wait_exit", lambda *a: True)
    shutdown = Mock()
    monkeypatch.setattr(relay_control, "_shutdown", shutdown)
    assert relay_control.stop_relay("qwen", "offline-acc", timeout=0) is False
    shutdown.assert_called_once_with(12345, "offline-token")
    cleared.assert_not_called()


def test_only_confirmed_unchanged_state_is_cleared(relay_control, monkeypatch):
    old = {"pid": 987654, "port": 12345, "token": "old", "provider": "qwen"}
    new = dict(old, pid=987655, token="replacement")
    monkeypatch.setattr(relay_control.relay_state, "read_state", lambda *a: dict(old))
    monkeypatch.setattr(relay_control, "_shutdown", Mock())
    monkeypatch.setattr(relay_control, "pid_alive", lambda *a: False)
    monkeypatch.setattr(relay_control, "_wait_exit", lambda *a: False)
    cleared = Mock()
    monkeypatch.setattr(relay_control.relay_state, "clear_state", cleared)
    assert relay_control.stop_relay("qwen", "offline-acc", timeout=0)
    cleared.assert_called_once_with("offline-acc")
    cleared.reset_mock()
    reads = iter([dict(old), dict(new)])
    monkeypatch.setattr(relay_control.relay_state, "read_state", lambda *a: next(reads, dict(new)))
    assert relay_control.stop_relay("qwen", "offline-acc", timeout=0) is False
    cleared.assert_not_called()


@pytest.mark.parametrize("owner", ["manager", "relay"])
def test_owned_child_wait_reaps_without_pid_probe(monkeypatch, owner):
    from webai2api.browser_session import manager
    from webai2api import relay_control as control

    module = manager if owner == "manager" else control
    clock = Clock()
    monkeypatch.setattr(module, "time", SimpleNamespace(
        time=clock.monotonic, monotonic=clock.monotonic, sleep=clock.sleep))
    probe = Mock(return_value=True)  # A POSIX zombie still has a live PID.
    monkeypatch.setattr(module, "pid_alive", probe)
    child = SimpleNamespace(pid=987654, poll=Mock(side_effect=[None, 0]))
    if owner == "manager":
        host = manager.BrowserSessionHost(kind="yuanbao", store=object(), driver=object())
        host._proc = child
        alive = host._wait_exit(child.pid, 1.0)
    else:
        alive = control._wait_exit(child.pid, 1.0, child)
    assert alive is False
    probe.assert_not_called()
    assert clock.now < 1.0


@pytest.mark.parametrize("owned_pid", [None, 987655])
def test_host_unowned_live_pid_is_not_killed_or_forgotten(monkeypatch, owned_pid):
    from webai2api.browser_session import manager

    host = manager.BrowserSessionHost(kind="yuanbao", store=object(), driver=object())
    child = SimpleNamespace(pid=owned_pid, poll=Mock())
    host._proc = child if owned_pid is not None else None
    monkeypatch.setattr(manager.state, "read_state", lambda *a: {"pid": 987654})
    monkeypatch.setattr(manager, "pid_alive", lambda *a: True)
    kill = Mock()
    cleared = Mock()
    monkeypatch.setattr(manager.procs, "kill_tree", kill)
    monkeypatch.setattr(manager.state, "clear_state", cleared)
    monkeypatch.setattr(host, "_wait_exit", lambda *a: True)
    assert host.stop("offline-acc", timeout=0) is False
    kill.assert_not_called()
    cleared.assert_not_called()
    child.poll.assert_not_called()


def test_force_fallback_requires_owned_process_handle_and_wait(relay_control, monkeypatch):
    state = {"pid": 987654, "port": 12345, "token": "offline-token", "provider": "qwen"}
    monkeypatch.setattr(relay_control.relay_state, "read_state", lambda *a: dict(state))
    monkeypatch.setattr(relay_control, "_shutdown", Mock())
    monkeypatch.setattr(relay_control, "pid_alive", lambda *a: True)
    monkeypatch.setattr(relay_control, "_wait_exit", lambda *a: True)
    cleared = Mock()
    monkeypatch.setattr(relay_control.relay_state, "clear_state", cleared)
    process = SimpleNamespace(pid=987654, poll=Mock(return_value=None), terminate=Mock(),
                              wait=Mock(return_value=0), kill=Mock())
    relay_control.register_child("offline-acc", process)
    assert relay_control.stop_relay("qwen", "offline-acc", timeout=0)
    process.terminate.assert_called_once()
    process.wait.assert_called()
    cleared.assert_called_once_with("offline-acc")
    process.wait.side_effect = subprocess.TimeoutExpired("offline-child", 1)
    cleared.reset_mock()
    relay_control.register_child("offline-acc", process)
    assert relay_control.stop_relay("qwen", "offline-acc", timeout=0) is False
    cleared.assert_not_called()


def test_legacy_stop_delegates_to_confirmation_gate(monkeypatch):
    from webai2api import relay_control

    gate = Mock(return_value=False)
    monkeypatch.setattr(relay_control, "stop_relay", gate)
    assert qwen_relay.stop_relay("offline-acc", timeout=0.25) is False
    gate.assert_called_once_with("qwen", "offline-acc", timeout=0.25, wait_exit=True)


def test_memory_guard_uses_cancellable_wait_and_resets_singleton(monkeypatch):
    made = []

    def thread(*a, **kw):
        task = FakeThread(*a, **kw)
        made.append(task)
        return task

    monkeypatch.setattr(qwen_relay.threading, "Thread", thread)
    monkeypatch.setattr(qwen_relay, "_GUARD_STARTED", threading.Event())
    monkeypatch.setattr(qwen_relay, "_GUARD_THREAD", None, raising=False)
    stop = threading.Event()
    stop.set()
    store = SimpleNamespace(get_setting=Mock(side_effect=AssertionError("read after stop")))
    task = qwen_relay.start_memory_guard(store, stop_event=stop)
    assert task is made[0]
    task.target()
    assert not qwen_relay._GUARD_STARTED.is_set()
    store.get_setting.assert_not_called()


@pytest.mark.parametrize("client,token,identity,status", [
    ("127.0.0.1", "wrong", "ours", 401),
    ("127.0.0.1", "offline-internal", "old-instance", 409),
    ("198.51.100.1", "offline-internal", "ours", 403),
    ("127.0.0.1", "offline-internal", "ours", 200),
])
def test_shutdown_control_requires_loopback_token_and_instance(
        app_dependencies, monkeypatch, client, token, identity, status):
    monkeypatch.setattr("webai2api.internal_api.create_internal_router", lambda *a: APIRouter())
    app = app_mod.build_app(Store(), app_dependencies, LOGGER, internal_token="offline-internal")
    app.state.instance_id = "ours"
    callback = Mock()
    app.state.shutdown_callback = callback
    with TestClient(app, base_url="http://127.0.0.1:8800", client=(client, 1234)) as http:
        response = http.post("/internal/shutdown", headers={
            "Authorization": f"Bearer {token}", "X-WebAI2API-Instance": identity,
        })
        assert response.status_code == status
        assert callback.call_count == (1 if status == 200 else 0)


@pytest.mark.parametrize("fixed,all_fail,expected_servers", [(0, False, 1), (8800, False, 0), (0, True, 0)])
def test_server_binds_before_lifespan_and_retries_only_dynamic_port(
        run_module, monkeypatch, fixed, all_fail, expected_servers):
    import uvicorn

    bound = []
    servers = []

    class Listener:
        def bind(self, address):
            bound.append(address[1])
            if all_fail or len(bound) == 1:
                raise OSError("synthetic port race")

        def listen(self, *a):
            pass

        def setblocking(self, *a):
            pass

        def close(self):
            pass

    class Server:
        def __init__(self, config):
            self.started = False
            self.should_exit = False
            servers.append(self)

        async def serve(self, sockets):
            assert sockets and len(bound) == 2
            self.started = True

    class Loop:
        def run_until_complete(self, coroutine):
            try:
                coroutine.send(None)
            except StopIteration:
                return
            raise AssertionError("fake event loop unexpectedly blocked")

        async def shutdown_asyncgens(self):
            pass

        async def shutdown_default_executor(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(run_module.socket, "socket", lambda *a: Listener())
    monkeypatch.setattr(run_module, "_find_free_port", lambda preferred: preferred)
    monkeypatch.setattr(asyncio, "new_event_loop", Loop)
    monkeypatch.setattr(asyncio, "set_event_loop", lambda *a: None)
    monkeypatch.setattr(uvicorn, "Config", lambda *a, **kw: None)
    monkeypatch.setattr(uvicorn, "Server", Server)
    holder = {"port": 8800, "failed": "", "stop": threading.Event(), "stopped": threading.Event()}
    run_module._run_server(object(), holder, fixed, LOGGER)
    assert len(servers) == expected_servers
    assert holder["stopped"].is_set()
    assert holder["stop"].is_set()
    if expected_servers:
        assert holder["port"] == 8801 and not holder["failed"]
    else:
        assert holder["failed"]
        assert len(bound) == (1 if fixed else 4)


@pytest.mark.parametrize("background", [False, True])
def test_success_publishes_retry_port_then_removes_only_own_publication(
        run_module, monkeypatch, tmp_path, background):
    from webai2api import bootstrap
    import webbrowser

    store = Store()
    app = SimpleNamespace(state=SimpleNamespace(
        store=store, instance_id="ours", stop_event=threading.Event()))
    handler = logging.NullHandler()
    handler.baseFilename = str(tmp_path / "unused.log")
    monkeypatch.setattr(run_module, "_open_log", lambda *a: handler)
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    monkeypatch.setattr(run_module, "_find_free_port", lambda *a: 8800)
    monkeypatch.setattr(run_module.threading, "Thread", FakeThread)
    monkeypatch.setattr(bootstrap, "ensure_ready", lambda **kw: store)
    monkeypatch.setattr(bootstrap, "shutdown_ready", Mock())
    monkeypatch.setattr(app_mod, "create_default_app", lambda **kw: app)
    closed = Mock()
    monkeypatch.setattr(app_mod, "shutdown_app", closed)
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_INTERNAL_TOKEN", "offline-internal")
    monkeypatch.setattr(sys, "argv", ["run.py", *(["--background"] if background else [])])
    port_file = tmp_path / "data" / "current_port.txt"
    published = []

    def ready(holder):
        assert not port_file.exists()
        holder["port"] = 8807
        return True

    def tray(*args):
        published.extend(port_file.read_text(encoding="utf-8").splitlines())
        assert callable(app.state.shutdown_callback)
        return True

    monkeypatch.setattr(run_module, "_wait_port", ready)
    monkeypatch.setattr(run_module, "_desktop_tray", tray)
    opened = Mock()
    monkeypatch.setattr(webbrowser, "open", opened)
    run_module.main()
    assert published == ["8807", "http://127.0.0.1:8807/v1"]
    assert not port_file.exists()
    assert opened.call_count == (0 if background else 1)
    if not background:
        opened.assert_called_once_with("http://127.0.0.1:8807/admin")
    closed.assert_called_once_with(app)


def test_desktop_tray_external_stop_closes_existing_icon(run_module, monkeypatch):
    import webai2api.tray as tray

    monkeypatch.setattr(run_module, "os", SimpleNamespace(name="nt"))
    stop = threading.Event()
    stop.set()
    icon = SimpleNamespace(stop=Mock(), run=Mock())
    monkeypatch.setattr(tray, "_build_icon", lambda *a: icon)

    class ImmediateThread(FakeThread):
        def start(self):
            self.target()

    monkeypatch.setattr(run_module.threading, "Thread", ImmediateThread)
    app = SimpleNamespace(state=SimpleNamespace(store=Store()))
    assert run_module._desktop_tray(app, "admin", "v1", {"stop": stop}, LOGGER)
    icon.run.assert_called_once()
    assert icon.stop.call_count >= 1


def test_bootstrap_startup_failure_releases_lock(monkeypatch, tmp_path):
    from webai2api import bootstrap
    from webai2api import store as store_mod

    monkeypatch.setattr(bootstrap, "_ready_store", None)
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(qwen_relay, "stop_all_relays", lambda: {})
    release = Mock()
    if hasattr(bootstrap, "single_instance"):
        monkeypatch.setattr(bootstrap.single_instance, "acquire_early", lambda: SimpleNamespace(acquired=True))
        monkeypatch.setattr(bootstrap.single_instance, "release_all", release)
    else:
        monkeypatch.setattr(bootstrap, "_acquire_lock", lambda *a: None)
        monkeypatch.setattr(bootstrap, "_release_lock", release)
    monkeypatch.setattr(store_mod, "Store", Mock(side_effect=RuntimeError("synthetic migration failure")))
    with pytest.raises(RuntimeError, match="synthetic migration failure"):
        bootstrap.ensure_ready()
    assert bootstrap._ready_store is None
    release.assert_called_once()


@pytest.mark.parametrize("state", [
    {"pid": 0, "port": 12345, "token": "offline"},
    {"pid": -1, "port": 12345},
    {"pid": 123456, "port": 99999},
])
def test_qwen_ensure_does_not_discard_unverifiable_state(monkeypatch, state):
    from webai2api import relay_control

    monkeypatch.setattr(qwen_relay, "read_state", lambda *a: dict(state))
    monkeypatch.setattr(relay_control, "owned_child", lambda *a: None)
    monkeypatch.setattr(qwen_relay.RelayManager, "_alive", lambda *a: False)
    cleared = Mock()
    spawned = Mock(side_effect=RuntimeError("unexpected spawn"))
    monkeypatch.setattr(qwen_relay, "clear_state", cleared)
    monkeypatch.setattr(qwen_relay.subprocess, "Popen", spawned)
    with pytest.raises(RuntimeError):
        qwen_relay.RelayManager("offline-acc").ensure(timeout=0)
    cleared.assert_not_called()
    spawned.assert_not_called()


@pytest.mark.parametrize("failure", ["", "webview", "state"])
def test_relay_helper_cleans_http_and_original_store_without_erasing_live_state(monkeypatch, tmp_path, failure):
    store = Store()
    store.get_account = lambda *a: {"provider": "qwen"}
    monkeypatch.setattr(qwen_relay, "Store", lambda *a: store)
    monkeypatch.setattr(qwen_relay, "user_data_dir", lambda: tmp_path)
    runtime = qwen_relay._Runtime("offline-acc")
    runtime.stop.set()
    monkeypatch.setattr(qwen_relay, "_Runtime", lambda *a: runtime)
    window = SimpleNamespace(expose=lambda *a: None, destroy=Mock())
    server = SimpleNamespace(server_port=12345, serve_forever=lambda: None,
                             shutdown=Mock(), server_close=Mock())
    monkeypatch.setattr(qwen_relay, "ThreadingHTTPServer", lambda *a: server)
    monkeypatch.setattr(qwen_relay.threading, "Thread", FakeThread)

    def start(callback, **kwargs):
        if failure == "webview":
            raise RuntimeError("synthetic webview failure")
        callback()

    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=lambda *a, **kw: window, start=start))
    written = Mock(side_effect=OSError("synthetic state failure") if failure == "state" else None)
    monkeypatch.setattr(qwen_relay, "write_state", written)
    cleared = Mock()
    monkeypatch.setattr(qwen_relay, "clear_state", cleared)
    if failure:
        with pytest.raises((RuntimeError, OSError)):
            qwen_relay._run_webview("offline-acc")
    else:
        qwen_relay._run_webview("offline-acc")
    assert store.events == ["checkpoint", "close"]
    server.shutdown.assert_called_once()
    server.server_close.assert_called_once()
    cleared.assert_not_called()


def test_relay_helper_releases_same_profile_lock_on_failure(monkeypatch):
    import webai2api.profile_lock as profile_lock

    lock = SimpleNamespace(acquire=Mock(return_value=True), release=Mock())
    factory = Mock(return_value=lock)
    monkeypatch.setattr(profile_lock, "ProfileLock", factory)
    monkeypatch.setattr(qwen_relay, "_run_webview", Mock(side_effect=RuntimeError("synthetic helper failure")))
    with pytest.raises(RuntimeError, match="synthetic helper failure"):
        qwen_relay.run_qwen_relay("offline-acc", quiet=True)
    factory.assert_called_once_with("offline-acc", "relay")
    lock.acquire.assert_called_once_with(reclaim_dead=True)
    lock.release.assert_called_once()


def test_module_entry_uses_same_server_shutdown_and_store(monkeypatch):
    from webai2api import __main__ as entry
    from webai2api import bootstrap
    import uvicorn

    store = Store()
    app = SimpleNamespace(state=SimpleNamespace())
    monkeypatch.setattr(bootstrap, "ensure_ready", lambda: store)
    release = Mock()
    monkeypatch.setattr(bootstrap, "shutdown_ready", release)
    monkeypatch.setattr("webai2api.internal_token.resolve", lambda: "offline-token")
    factory = Mock(return_value=app)
    monkeypatch.setattr(app_mod, "create_default_app", factory)
    closed = Mock()
    monkeypatch.setattr(app_mod, "shutdown_app", closed)

    class Server:
        should_exit = False

        def __init__(self, config):
            pass

        def run(self):
            app.state.shutdown_callback()
            assert self.should_exit

    monkeypatch.setattr(uvicorn, "Config", lambda *a, **kw: None)
    monkeypatch.setattr(uvicorn, "Server", Server)
    monkeypatch.setattr(sys, "argv", ["webai2api", "--headless", "--port", "8801"])
    entry.main()
    factory.assert_called_once_with(headless=True, internal_token="offline-token", store=store)
    closed.assert_called_once_with(app)
    release.assert_called_once()


def test_acquire_or_exit_headless_lock_busy_exits_cleanly(run_module):
    def busy(**_kw):
        raise RuntimeError("另一个 webai2api 实例正在使用同一数据目录")

    with pytest.raises(SystemExit) as exc:
        run_module._acquire_or_exit(busy, True, False, LOGGER)
    assert exc.value.code == 2


def test_acquire_or_exit_desktop_lock_busy_opens_existing_panel(run_module, monkeypatch):
    def busy(**_kw):
        raise RuntimeError("另一个 webai2api 实例正在使用同一数据目录")

    opened = Mock(return_value=True)
    monkeypatch.setattr(run_module, "_open_existing_panel", opened)
    assert run_module._acquire_or_exit(busy, False, False, LOGGER) is None
    opened.assert_called_once()


def test_frozen_headless_and_helper_logs_stay_out_of_verified_sidecar_cache(run_module, monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    monkeypatch.setattr(run_module.sys, "frozen", True, raising=False)
    monkeypatch.setattr(run_module.sys, "executable", str(cache / "webai2api.exe"))
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    data_logs = str(tmp_path / "data" / "logs")
    # Magpie headless 与登录/中继子进程的 exe 在插件严格校验的缓存里：
    # 日志必须落到数据目录，不能写回 exe 同级把缓存校验弄坏。
    assert run_module._default_log_dir(["webai2api.exe", "--headless", "--port", "18321"]) == data_logs
    assert run_module._default_log_dir(["webai2api.exe", "--login", "acc-1"]) == data_logs
    assert run_module._default_log_dir(["webai2api.exe", "--relay-qwen", "acc-1"]) == data_logs
    assert run_module._default_log_dir(["webai2api.exe", "--relay-yuanbao", "acc-1"]) == data_logs
    # 桌面窗口版历史行为不变：日志仍写在 exe 同级。
    assert run_module._default_log_dir(["webai2api.exe"]) == str(cache)

