"""BrowserSessionHost 契约测试（P4.5）。

全部用**假 driver + 假 subprocess**，不启动 WebView2、不发上游请求：
- 真 HTTP server 绑 127.0.0.1:0，用 urllib 打 401/409/幂等；
- 真状态文件（WAPI_DATA_DIR 指到 tmp）；
- 子进程是 test 里自带的小 relay stub，只实现 /health 与 /shutdown。
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from webai2api.browser_session import state as relay_state
from webai2api.browser_session import server as relay_server
from webai2api.browser_session.drivers import get_driver
from webai2api.browser_session.drivers.base import Driver, DriverUnavailable
from webai2api.browser_session.drivers.qwen import QwenDriver
from webai2api.browser_session.drivers.yuanbao import (
    YUANBAO_DETAIL_KEYS,
    YuanbaoDriver,
)
from webai2api.browser_session.manager import BrowserSessionHost
from webai2api.browser_session.runtime import (
    ChatSlot,
    IllegalTransition,
    ProcessState,
    SessionRuntime,
)

TOKEN = "test-relay-token-" + "x" * 32
FORBIDDEN = ("account_id", "url", "port", "pid", "conv_key", "chat_id")


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WAPI_PLATFORM_BACKEND", "win32")
    return tmp_path


class FakeDriver(Driver):
    """按顺序推五类事件；终止事件可配置。"""

    kind = "fake"
    provider = "yuanbao"
    detail_keys = YUANBAO_DETAIL_KEYS
    stop_capable = True

    def __init__(self, events=None, gate: threading.Event | None = None):
        self.events = events or [("delta", {"delta": "hi"}), ("done", {"ok": True})]
        self.gate = gate
        self.stopped: list[str] = []
        self.prepared = False

    def prepare(self, runtime, *, store=None, account=None):
        self.prepared = True
        runtime.logged_in = True
        runtime.selectors_ok = True

    def start_chat(self, runtime, req_id, req):
        if self.gate is not None:
            threading.Thread(target=self._feed, args=(runtime, req_id), daemon=True).start()
            return
        self._feed(runtime, req_id)

    def _feed(self, runtime, req_id):
        if self.gate is not None:
            self.gate.wait(5.0)
        for kind, payload in self.events:
            runtime.push(req_id, kind, json.dumps(payload))

    def stop_chat(self, runtime, req_id):
        self.stopped.append(req_id)
        return {"ok": True, "status": "stopped"}

    def delete_chat(self, runtime, chat_id):
        return {"ok": True, "status": 200}

    def health_detail(self, runtime):
        return runtime.detail()


def make_runtime(*, single_active: bool = True, token: str = TOKEN,
                 conv_hold_s: float = 0.0) -> SessionRuntime:
    runtime = SessionRuntime("acc-1", kind="fake", token=token,
                             single_active=single_active, conv_hold_s=conv_hold_s,
                             egress_mode="system")
    runtime.to(ProcessState.SPAWNING)
    runtime.mark_ready()
    return runtime


@pytest.fixture
def relay():
    """(port, runtime, driver) 的活 server；退出时关掉。"""
    runtime = make_runtime()
    driver = FakeDriver()
    driver.prepare(runtime)
    server = relay_server.build_server(runtime, driver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], runtime, driver
    finally:
        server.shutdown()
        server.server_close()


def call(port: int, method: str, path: str, body=None, token: str | None = TOKEN):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                     data=data, method=method)
    if token:
        request.add_header("X-Relay-Token", token)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode("utf-8")


def events_of(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        if line.startswith("data:"):
            out.append(json.loads(line[5:].strip()))
    return out


# ── 鉴权：所有端点一视同仁 ──────────────────────────────

@pytest.mark.parametrize("method,path", [
    ("POST", "/chat"), ("POST", "/stop"), ("POST", "/delete"),
    ("POST", "/shutdown"), ("GET", "/health"),
])
def test_all_endpoints_reject_missing_and_wrong_token(relay, method, path):
    port, _, _ = relay
    body = {"conv_key": "c1"} if path == "/chat" else {}
    status, _, text = call(port, method, path, body if method == "POST" else None,
                           token=None)
    assert status == 401
    assert json.loads(text) == {"error": "unauthorized"}
    status, _, _ = call(port, method, path, body if method == "POST" else None,
                        token="wrong-token")
    assert status == 401


def test_health_requires_token_even_for_public_layer(relay):
    port, runtime, _ = relay
    status, _, text = call(port, "GET", "/health", token=None)
    assert status == 401 and text.strip() == '{"error": "unauthorized"}'
    status, _, text = call(port, "GET", "/health")
    assert status == 200
    assert json.loads(text) == {"ok": True, "active": False}


def test_health_detail_is_eleven_key_whitelist_without_identity(relay):
    port, runtime, _ = relay
    runtime.page_build = "build-42"
    status, headers, text = call(port, "GET", "/health?detail=1")
    assert status == 200
    detail = json.loads(text)
    assert set(detail) == set(YUANBAO_DETAIL_KEYS)
    assert len(detail) == 11
    for key in FORBIDDEN:
        assert key not in detail
    assert detail["page_build"] == "build-42"
    assert headers.get("Server") == "wapi-relay"
    assert headers.get("Cache-Control") == "no-store"
    assert headers.get("X-Content-Type-Options") == "nosniff"


@pytest.mark.parametrize("body", [{}, {"sample": "x" * 65536}, None])
def test_unknown_method_uses_json_send_error_with_fixed_headers(relay, body):
    port, _runtime, _driver = relay
    status, headers, text = call(port, "PUT", "/health", body, token=TOKEN)
    assert status == 501
    assert headers.get("Server") == "wapi-relay"
    assert headers.get("Cache-Control") == "no-store"
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert headers.get("Content-Type", "").startswith("application/json")
    assert json.loads(text)["error"].startswith("Unsupported method")


# ── /chat：五类事件 + 单活跃 ────────────────────────────

def test_chat_streams_meta_first_and_never_sixth_event_type(relay):
    port, runtime, driver = relay
    driver.events = [("delta", {"delta": "hi"}), ("reasoning", {"delta": "think"}),
                     ("bogus", {"delta": "drop"}), ("done", {"ok": True})]
    status, headers, text = call(port, "POST", "/chat",
                                 {"conv_key": "c1", "req_id": "r-1"})
    assert status == 200
    assert headers["Content-Type"].startswith("text/event-stream")
    events = events_of(text)
    assert [e["type"] for e in events] == ["meta", "delta", "reasoning", "done"]
    assert events[0]["req_id"] == "r-1"
    assert runtime.slot.any_busy() is False


def test_second_chat_gets_409_session_busy_with_retry_after():
    runtime = make_runtime()
    gate = threading.Event()
    driver = FakeDriver(gate=gate)
    server = relay_server.build_server(runtime, driver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        results = []

        def first():
            results.append(call(port, "POST", "/chat",
                                {"conv_key": "c1", "req_id": "r-1"}))

        worker = threading.Thread(target=first)
        worker.start()
        for _ in range(50):
            if runtime.slot.any_busy():
                break
            time.sleep(0.05)
        status, headers, text = call(port, "POST", "/chat",
                                     {"conv_key": "c1", "req_id": "r-2"})
        assert status == 409
        payload = json.loads(text)
        assert payload["error"] == "session_busy"
        assert payload["code"] == "session_busy"
        assert payload["reason"] == "busy"
        assert payload["same_conv"] is True
        assert isinstance(payload["retry_after_ms"], int)
        assert headers.get("Retry-After") == "1"
        gate.set()
        worker.join(10)
        assert results and results[0][0] == 200
    finally:
        gate.set()
        server.shutdown()
        server.server_close()


def test_chat_requires_conv_key_on_single_active_host(relay):
    port, _, _ = relay
    status, _, text = call(port, "POST", "/chat", {"req_id": "r-1"})
    assert status == 400
    assert json.loads(text)["error"] == "conv_key required"


def test_chat_replay_same_req_id_is_idempotent(relay):
    port, _, _ = relay
    body = {"conv_key": "c1", "req_id": "r-9"}
    first = events_of(call(port, "POST", "/chat", body)[2])
    second = events_of(call(port, "POST", "/chat", body)[2])
    assert second == first
    assert [e["type"] for e in second] == ["meta", "delta", "done"]


def test_conv_hold_blocks_switching_sessions():
    clock = [1000.0]
    slot = ChatSlot(single_active=True, conv_hold_s=120, lock=threading.RLock(),
                    clock=lambda: clock[0])
    assert slot.try_begin_chat("r1", "c1")[0] is True
    slot.end("r1")
    clock[0] += 30
    ok, reason, retry_ms = slot.try_begin_chat("r2", "c2")
    assert (ok, reason) == (False, "conv_hold")
    assert retry_ms == 90_000
    clock[0] += 100  # 窗口过去
    assert slot.try_begin_chat("r3", "c2")[0] is True
    # 同会话不受 hold 限制
    slot.end("r3")
    assert slot.try_begin_chat("r4", "c2")[0] is True


# ── /stop、/delete、/shutdown ───────────────────────────

def test_stop_unknown_is_404_then_idempotent_and_tombstoned(relay):
    port, runtime, driver = relay
    assert call(port, "POST", "/stop", {"req_id": "nope"})[0] == 404

    gate = threading.Event()
    driver.gate = gate
    driver.events = [("done", {"ok": True})]
    worker = threading.Thread(
        target=lambda: call(port, "POST", "/chat", {"conv_key": "c1", "req_id": "r-7"}))
    worker.start()
    for _ in range(50):
        if runtime.slot.any_busy():
            break
        time.sleep(0.05)
    status, _, text = call(port, "POST", "/stop", {"req_id": "r-7"})
    assert status == 200 and json.loads(text)["ok"] is True
    assert driver.stopped == ["r-7"]
    # 重复调用不再触发 driver，仍然 200
    status, _, text = call(port, "POST", "/stop", {"req_id": "r-7"})
    assert status == 200 and driver.stopped == ["r-7"]
    gate.set()
    worker.join(10)

    # 墓碑过期后回到 404（30s 窗口用内部表把到期时间拨到过去）
    runtime.stop_tombstones._items["r-7"] = 0.0
    assert call(port, "POST", "/stop", {"req_id": "r-7"})[0] == 404


def test_stop_driver_failure_is_502_not_a_fake_success(relay):
    port, runtime, driver = relay
    gate = threading.Event()
    driver.gate = gate

    def boom(runtime_, req_id):
        raise RuntimeError("page bridge gone")

    driver.stop_chat = boom
    worker = threading.Thread(
        target=lambda: call(port, "POST", "/chat", {"conv_key": "c1", "req_id": "r-5"}))
    worker.start()
    for _ in range(50):
        if runtime.slot.any_busy():
            break
        time.sleep(0.05)
    status, _, text = call(port, "POST", "/stop", {"req_id": "r-5"})
    assert status == 502
    payload = json.loads(text)
    assert payload == {"error": "stop_failed", "status": "error"}
    assert runtime.stop_tombstones.has("r-5") is False
    gate.set()
    worker.join(10)


def test_stop_requires_req_id(relay):
    port, _, _ = relay
    status, _, text = call(port, "POST", "/stop", {})
    assert status == 400
    assert json.loads(text)["error"] == "req_id required"


def test_delete_conflicts_with_inflight_chat_then_succeeds(relay):
    port, runtime, driver = relay
    gate = threading.Event()
    driver.gate = gate
    worker = threading.Thread(
        target=lambda: call(port, "POST", "/chat", {"conv_key": "c1", "req_id": "r-8"}))
    worker.start()
    for _ in range(50):
        if runtime.slot.any_busy():
            break
        time.sleep(0.05)
    status, _, _ = call(port, "POST", "/delete", {"chat_id": "c-1"})
    assert status == 409
    gate.set()
    worker.join(10)
    status, _, text = call(port, "POST", "/delete", {"chat_id": "c-1"})
    assert status == 200
    assert json.loads(text) == {"ok": True, "status": 200}


def test_delete_unsupported_maps_to_501(relay):
    port, _, driver = relay

    def boom(runtime, chat_id):
        from webai2api.browser_session.drivers.base import NotSupported
        raise NotSupported("delete unsupported", code="delete_unsupported")

    driver.delete_chat = boom
    status, _, text = call(port, "POST", "/delete", {"chat_id": "c-1"})
    assert status == 501
    assert json.loads(text)["error"] == "delete_unsupported"


def test_shutdown_sets_stop_event(relay):
    port, runtime, _ = relay
    status, _, text = call(port, "POST", "/shutdown", {})
    assert status == 200 and json.loads(text) == {"ok": True}
    assert runtime.stop.wait(2.0)


# ── 状态机 / 状态文件 ──────────────────────────────────

def test_process_state_machine_allows_only_documented_edges():
    from webai2api.browser_session.runtime import StateMachine

    machine = StateMachine()
    assert machine.state is ProcessState.ABSENT
    with pytest.raises(IllegalTransition):
        machine.to(ProcessState.READY)
    for target in (ProcessState.SPAWNING, ProcessState.READY, ProcessState.BUSY,
                   ProcessState.READY, ProcessState.STALE, ProcessState.READY,
                   ProcessState.STOPPING, ProcessState.ABSENT):
        machine.to(target)
    assert machine.history == ["absent", "spawning", "ready", "busy", "ready",
                               "stale", "ready", "stopping", "absent"]


def test_state_file_keeps_five_core_keys_and_adds_documented_extras(_isolated_data_dir):
    payload = relay_state.base_state(
        acc_id="acc-1", provider="yuanbao", kind="yuanbao",
        pid=1234, port=4567, token=TOKEN, login_ok=True,
        stop_capable=True, egress_mode="direct",
    )
    written = relay_state.write_state("acc-1", payload)
    assert set(written) == set(relay_state.CORE_KEYS + relay_state.EXTRA_KEYS)
    assert written["pid"] == 1234 and written["port"] == 4567
    assert written["provider"] == "yuanbao" and written["token"] == TOKEN
    assert written["kind"] == "yuanbao"
    assert written["login_ok"] is True and written["stop_capable"] is True
    assert written["egress_mode"] == "direct"
    assert written["host_version"] == relay_state.HOST_VERSION
    again = relay_state.read_state("acc-1")
    assert again == written
    path = relay_state.state_path("acc-1")
    if os.name != "nt":
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == 0o600
    else:
        # Windows：不静默跳过——用 icacls 验证只授当前用户（去继承、无
        # Everyone/Users/SYSTEM/Administrators 等其它主体）。
        principals = acl_principals(path)
        assert principals, "icacls 未返回任何 ACE"
        me = os.environ.get("USERNAME", "").strip().lower()
        assert me
        for principal in principals:
            assert principal.split("\\")[-1].lower() == me, (
                f"状态文件 ACL 授给了非当前用户主体: {principal!r} ({principals})"
            )
    relay_state.clear_state("acc-1")
    assert relay_state.read_state("acc-1") == {}


def acl_principals(path: Path) -> list[str]:
    """icacls 输出里所有 ACE 的主体名（Windows；中文系统按 mbcs 解码）。"""
    completed = subprocess.run(
        ["icacls", str(path)], capture_output=True, timeout=15,
    )
    assert completed.returncode == 0, completed.stderr
    raw = completed.stdout or b""
    try:
        text = raw.decode("mbcs", errors="replace")
    except Exception:  # noqa: BLE001
        text = raw.decode("utf-8", errors="replace")
    principals: list[str] = []
    for line in text.splitlines():
        if str(path.name) not in line:
            continue  # 只解析列出该文件 ACE 的那一行
        for match in re.finditer(r"([^\s:]+):(?:\([^)]*\))+", line):
            principal = match.group(1).strip()
            if principal:
                principals.append(principal)
    return principals


def test_process_lock_has_one_winner_under_concurrent_takeover(_isolated_data_dir):
    lock_path = relay_state.lock_path("acc-3")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(json.dumps({"pid": 999_999, "ts": 1.0}), encoding="utf-8")
    barrier = threading.Barrier(8)
    results: list[bool] = []
    guard = threading.Lock()

    def worker():
        barrier.wait(5.0)
        got = relay_state.RelayProcessLock("acc-3").acquire()
        with guard:
            results.append(got)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert results.count(True) == 1, results
    assert json.loads(lock_path.read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_process_lock_refuses_a_live_holder(_isolated_data_dir):
    lock_path = relay_state.lock_path("acc-4")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(json.dumps({"pid": os.getpid(), "ts": 1.0}), encoding="utf-8")
    lock = relay_state.RelayProcessLock("acc-4")
    assert lock.acquire() is False
    assert json.loads(lock_path.read_text(encoding="utf-8"))["pid"] == os.getpid()
    lock_path.unlink()
    assert relay_state.RelayProcessLock("acc-4").acquire() is True


def test_state_file_rejects_half_written_payload():
    with pytest.raises(ValueError):
        relay_state.write_state("acc-2", {"pid": 1, "port": 2})


# ── 宿主生命周期 ───────────────────────────────────────

def test_host_run_serves_and_clears_state_on_shutdown(_isolated_data_dir):
    account = {"id": "acc-1", "provider": "yuanbao",
               "profile": json.dumps({"login": {"mode": "profile", "ok": False}})}

    class FakeStore:
        def get_account(self, acc_id):
            return dict(account)

    host = BrowserSessionHost(kind="yuanbao", store=FakeStore(), driver=FakeDriver())
    errors: list[str] = []

    def target():
        try:
            host.run("acc-1")
        except BaseException as exc:  # noqa: BLE001
            errors.append(repr(exc))

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    for _ in range(80):
        time.sleep(0.05)
        current = relay_state.read_state("acc-1")
        if current:
            break
    assert current and current["kind"] == "yuanbao"
    assert current["host_version"] == relay_state.HOST_VERSION
    assert BrowserSessionHost.health(current["port"], current["token"])["ok"] is True
    assert host.status("acc-1") == "ready"

    assert call(current["port"], "POST", "/shutdown", token=current["token"])[0] == 200
    thread.join(10)
    assert not thread.is_alive()
    assert errors == []
    assert relay_state.read_state("acc-1") == {}
    lock = relay_state.lock_path("acc-1")
    assert not lock.exists()


def test_host_state_file_converges_to_driver_signals(_isolated_data_dir):
    account = {"id": "acc-1", "provider": "yuanbao", "profile": json.dumps({})}

    class FakeStore:
        def get_account(self, acc_id):
            return dict(account)

    host = BrowserSessionHost(kind="yuanbao", store=FakeStore(), driver=FakeDriver())
    thread = threading.Thread(target=host.run, args=("acc-1",), daemon=True)
    thread.start()
    try:
        current: dict = {}
        for _ in range(80):
            time.sleep(0.05)
            current = relay_state.read_state("acc-1")
            if current.get("login_ok") is True and current.get("stop_capable") is True:
                break
        assert current["login_ok"] is True, "prepare 报告的登录态没写回状态文件"
        assert current["stop_capable"] is True
        assert current["egress_mode"] == "system"
        assert host.status("acc-1") == "ready"
    finally:
        call(relay_state.read_state("acc-1")["port"], "POST", "/shutdown",
             token=relay_state.read_state("acc-1")["token"])
        thread.join(10)
    assert not thread.is_alive()


CHILD_STUB = r"""
import json, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

state_path, token = sys.argv[1], sys.argv[2]

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def _json(self, obj, status=200):
        raw = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def do_GET(self):
        if self.headers.get("X-Relay-Token") != token:
            return self._json({"error": "unauthorized"}, 401)
        self._json({"ok": True, "active": False})
    def do_POST(self):
        if self.headers.get("X-Relay-Token") != token:
            return self._json({"error": "unauthorized"}, 401)
        self._json({"ok": True})
        os._exit(0)

srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
srv.daemon_threads = True
json.dump({"pid": os.getpid(), "port": srv.server_port, "provider": "yuanbao",
           "started_at": 1.0, "token": token, "kind": "yuanbao",
           "login_ok": True, "page_build": "", "stop_capable": False,
           "egress_mode": "system", "host_version": "stub"},
          open(state_path, "w", encoding="utf-8"))
srv.serve_forever()
"""


def test_ensure_and_stop_wait_for_a_real_child_exit(_isolated_data_dir, monkeypatch):
    monkeypatch.delenv("WAPI_PLATFORM_BACKEND", raising=False)
    state_path = relay_state.state_path("acc-9")
    stub_token = "stub-token-" + "y" * 32

    def cmd_factory(acc_id, quiet):
        # Windows venv launchers have a different PID from the interpreter.
        return [sys._base_executable, "-c", CHILD_STUB, str(state_path), stub_token]

    host = BrowserSessionHost(kind="yuanbao", driver=FakeDriver(),
                              cmd_factory=cmd_factory)
    try:
        port = host.ensure("acc-9", timeout=20.0)
        assert port > 0
        written = relay_state.read_state("acc-9")
        assert written["pid"] != os.getpid()
        assert BrowserSessionHost.health(port, stub_token)["ok"] is True
        assert host.stop("acc-9", timeout=10.0) is True
        assert host._proc.returncode is not None
        assert not relay_state.read_state("acc-9")
        # 再停一次：没有状态文件即视为已停止
        assert host.stop("acc-9", timeout=2.0) is True
    finally:
        if host._proc is not None:
            if host._proc.poll() is None:
                host._proc.kill()
            host._proc.wait(timeout=5)


# ── drivers ────────────────────────────────────────────

def test_qwen_driver_delegates_and_trims_legacy_health():
    driver = QwenDriver()
    assert driver.delegates_to_legacy is True
    assert driver.detail_keys == ("ok", "logged_in", "active")

    class LegacyRuntime:
        ready = True
        logged_in = True
        acc_id = "acc-1"
        url = "https://chat.qwen.ai/?secret=1"

        def has_active(self):
            return False

    detail = driver.health_detail(LegacyRuntime())
    assert detail == {"ok": True, "logged_in": True, "active": False}
    assert "url" not in detail and "acc_id" not in detail


def test_yuanbao_driver_requires_prepared_profile_bridge():
    driver = get_driver("yuanbao")
    assert isinstance(driver, YuanbaoDriver)
    runtime = make_runtime()
    with pytest.raises(DriverUnavailable):
        driver.prepare(runtime)
    with pytest.raises(DriverUnavailable):
        driver.start_chat(runtime, "r-1", {})
    detail = driver.health_detail(runtime)
    assert set(detail) == set(YUANBAO_DETAIL_KEYS)
    assert detail["compat"] != "stub" and detail["ok"] is False


def test_unknown_driver_kind_is_rejected():
    with pytest.raises(KeyError):
        get_driver("hunyuan")


# ── 适配器在途租约（I1 强制点二的最小接口）─────────────

def test_account_lease_is_exclusive_and_releasable():
    from types import SimpleNamespace

    from webai2api.adapters.base import AccountClient, Lease, SessionBusyError

    client = AccountClient({"id": "acc-1", "auth_token": "tok"}, None,
                           SimpleNamespace(daily_request_limit=0))
    assert client.lease_busy() is False
    lease = client.try_lease("c1", owner="req-1")
    assert isinstance(lease, Lease) and lease.conv_key == "c1"
    assert client.lease_busy() is True
    assert client.try_lease("c2", owner="req-2") is None
    assert client.lease() is lease
    lease.release()
    lease.release()  # 幂等
    assert client.lease_busy() is False
    assert client.try_lease("c2", owner="req-2") is not None


def test_same_owner_can_renew_and_ttl_expires():
    from types import SimpleNamespace

    from webai2api.adapters.base import AccountClient

    client = AccountClient({"id": "acc-2", "auth_token": "tok"}, None,
                           SimpleNamespace(daily_request_limit=0))
    first = client.try_lease("c1", owner="req-1", ttl=0.05)
    assert first is not None
    renew = client.try_lease("c1", owner="req-1", ttl=0.05)
    assert renew is not None and renew is not first
    time.sleep(0.2)
    assert client.lease_busy() is False


def test_session_busy_error_text_and_payload():
    from webai2api.adapters.base import SessionBusyError

    error = SessionBusyError(reason="conv_hold", same_conv=True, retry_after_ms=900)
    assert str(error).startswith("session_busy")
    assert error.status_code == 409
    assert error.headers == {"Retry-After": "1"}
    assert error.payload["reason"] == "conv_hold"
    assert error.payload["same_conv"] is True


def test_browser_session_package_owns_no_second_window_or_server():
    root = Path(__file__).resolve().parents[1] / "webai2api" / "browser_session"
    text = "".join(p.read_text(encoding="utf-8") for p in root.rglob("*.py"))
    assert "webview.create_window" not in text
    assert "ThreadingHTTPServer" not in text


def test_qwen_detail_route_returns_only_three_keys(_isolated_data_dir):
    runtime = make_runtime()
    runtime.logged_in = True
    runtime.selectors_ok = True
    server = relay_server.build_server(runtime, QwenDriver())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _, text = call(server.server_address[1], "GET", "/health?detail=1")
        assert status == 200
        assert set(json.loads(text)) == {"ok", "logged_in", "active"}
    finally:
        server.shutdown()
        server.server_close()


# ── relay_control：先确认退出再清状态 ───────────────────

def test_relay_control_never_clears_state_before_exit(_isolated_data_dir):
    from webai2api import relay_control

    relay_state.write_state("acc-own", relay_state.base_state(
        acc_id="acc-own", provider="qwen", kind="qwen",
        pid=os.getpid(), port=0, token=TOKEN,
    ))
    assert relay_control.relay_alive("qwen", "acc-own") is True
    assert relay_control.stop_relay("qwen", "acc-own", timeout=0.2) is False
    assert relay_state.read_state("acc-own"), "进程未退出时不得清状态文件"
    relay_state.clear_state("acc-own")
    assert relay_control.relay_alive("qwen", "acc-own") is False


def test_relay_control_stop_waits_for_real_child(_isolated_data_dir):
    from webai2api import relay_control

    acc = "acc-rl"
    stub_token = "stub-token-" + "z" * 32
    # Run the interpreter directly, not the Windows venv launcher.
    proc = subprocess.Popen(
        [sys._base_executable, "-c", CHILD_STUB,
         str(relay_state.state_path(acc)), stub_token],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        relay_control.register_child(acc, proc)
        for _ in range(100):
            time.sleep(0.05)
            if relay_state.read_state(acc):
                break
        assert relay_control.relay_alive("yuanbao", acc) is True
        assert relay_control.stop_relay("yuanbao", acc, timeout=10.0) is True
        assert proc.returncode is not None
        assert relay_state.read_state(acc) == {}
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)


# ── spike harness：默认只出计划 ────────────────────────

def test_spike_harness_is_plan_only_and_reports_missing_evidence(tmp_path, capsys):
    from webai2api.browser_session import spike

    out = tmp_path / "spike-out"
    assert spike.main(["--provider", "yuanbao", "--account", "acc-1",
                       "--out", str(out)]) == 3
    text = capsys.readouterr().out
    for step, _ in spike.STEPS:
        assert f"[{step}] WOULD check" in text
    assert "show_requested=false" in text
    assert "evidence=missing" in text
    assert not out.exists()
    assert list(tmp_path.iterdir()) == []


def test_spike_harness_fails_closed_without_a_relay(tmp_path):
    from webai2api.browser_session import spike

    assert spike.main(["--provider", "yuanbao", "--account", "no-such-acc",
                       "--execute", "--out", str(tmp_path)]) == 2
    # 只允许空目录（relay_state 由读取状态时创建），不得写出任何证据文件
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []
    with pytest.raises(SystemExit) as caught:
        spike.main(["--provider", "hunyuan"])
    assert caught.value.code == 2
