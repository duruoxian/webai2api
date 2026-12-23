"""P4.5 独立审计项回归测试（浏览器宿主 / 登录 / 中继安全）。

全部离线：本地 127.0.0.1 假 HTTP server + 假 driver + tmp 数据目录；
不启动真实 WebView2、不发任何上游请求。真实元宝 Phase 0 仍为 blocked，
这里的通过只证明本地契约，不代表元宝渠道可用。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from webai2api import credential_mode, login_webview, profile_lock
from webai2api.browser_session import state as relay_state
from webai2api.browser_session import server as relay_server
from webai2api.browser_session import spike
from webai2api.browser_session.drivers.base import (
    Driver,
    DriverUnavailable,
    NotSupported,
)
from webai2api.browser_session.drivers.yuanbao import (
    YUANBAO_DETAIL_KEYS,
    YuanbaoDriver,
)
from webai2api.browser_session.manager import BrowserSessionHost
from webai2api.browser_session.runtime import ProcessState, SessionRuntime
from webai2api.store import Store

TOKEN = "p45-relay-token-" + "t" * 32
WRONG_TOKEN = "p45-wrong-token-" + "w" * 32
FORBIDDEN = ("account_id", "url", "port", "pid", "conv_key", "chat_id", "token")


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("WAPI_PLATFORM_BACKEND", "win32")
    return tmp_path


def _call(port: int, method: str, path: str, body=None, token: str | None = TOKEN):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method
    )
    if token is not None:
        request.add_header("X-Relay-Token", token)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode("utf-8")


def _events_of(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        if line.startswith("data:"):
            out.append(json.loads(line[5:].strip()))
    return out


def _find_forbidden(value, path: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in FORBIDDEN:
                found.append(f"{path}.{key}")
            found.extend(_find_forbidden(item, f"{path}.{key}"))
    elif isinstance(value, list):
        for i, item in enumerate(value):
            found.extend(_find_forbidden(item, f"{path}[{i}]"))
    return found


class FakeYuanbaoDriver(Driver):
    """假元宝 driver：不碰 WebView/状态文件，只实现契约动作。"""

    kind = "yuanbao"
    provider = "yuanbao"
    detail_keys = YUANBAO_DETAIL_KEYS
    stop_capable = True

    def __init__(self, gate: threading.Event | None = None):
        self.gate = gate
        self.stopped: list[str] = []

    def prepare(self, runtime, *, store=None, account=None):
        runtime.logged_in = True
        runtime.selectors_ok = True

    def start_chat(self, runtime, req_id, req):
        if self.gate is not None:
            threading.Thread(
                target=self._feed, args=(runtime, req_id), daemon=True
            ).start()
            return
        self._feed(runtime, req_id)

    def _feed(self, runtime, req_id):
        if self.gate is not None:
            self.gate.wait(5.0)
        runtime.push(req_id, "delta", json.dumps({"delta": "hi"}))
        runtime.push(req_id, "done", json.dumps({"ok": True}))

    def stop_chat(self, runtime, req_id):
        self.stopped.append(req_id)
        return {"ok": True, "status": "stopped"}

    def delete_chat(self, runtime, chat_id):
        return {"ok": True, "status": 200}

    def health_detail(self, runtime):
        return runtime.detail()


# ── 1) spike harness 六步（--execute 本地假 relay）────────────────


class _SpikeRelay(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    token = TOKEN
    logged_in = True
    chats: list[dict] = []
    stops: list[dict] = []

    def log_message(self, *a):
        pass

    def _json(self, obj, status=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(raw)

    def _auth(self) -> bool:
        return self.headers.get("X-Relay-Token") == self.token

    def do_GET(self):
        if not self._auth():
            return self._json({"error": "unauthorized"}, 401)
        if self.path.startswith("/health"):
            if "detail=1" in self.path:
                return self._json({
                    "ok": True, "logged_in": bool(self.logged_in), "active": False,
                    "compat": "stub", "page_build": "build-spike",
                })
            return self._json({"ok": True, "active": False})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._auth():
            return self._json({"error": "unauthorized"}, 401)
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/chat":
            type(self).chats.append(body)
            req_id = str(body.get("req_id") or "")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            for ev in (
                {"type": "meta", "req_id": req_id,
                 "account_id": "acc-secret", "url": "https://x.test/?token=leak",
                 "access_token": "upstream-secret"},
                {"type": "delta", "delta": "one line"},
                {"type": "done", "ok": True},
            ):
                self.wfile.write(
                    ("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode("utf-8")
                )
                self.wfile.flush()
            return
        if self.path == "/stop":
            type(self).stops.append(body)
            req_id = str(body.get("req_id") or "")
            if not req_id:
                return self._json({"error": "req_id required"}, 400)
            return self._json({"ok": True, "status": "stopped"})
        return self._json({"error": "not found"}, 404)


@pytest.fixture
def spike_relay(monkeypatch):
    _SpikeRelay.chats = []
    _SpikeRelay.stops = []
    _SpikeRelay.token = TOKEN
    _SpikeRelay.logged_in = True
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _SpikeRelay)
    srv.daemon_threads = True
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv.server_port
    finally:
        srv.shutdown()
        srv.server_close()


def test_spike_execute_parses_sse_reuses_req_id_and_writes_redacted_artifacts(
    spike_relay, tmp_path
):
    relay_state.write_state("acc-sp", relay_state.base_state(
        acc_id="acc-sp", provider="yuanbao", kind="yuanbao",
        pid=os.getpid(), port=spike_relay, token=TOKEN, login_ok=True,
    ))
    out_root = tmp_path / "spikes"
    rc = spike.main([
        "--provider", "yuanbao", "--account", "acc-sp", "--route", "R1",
        "--execute", "--out", str(out_root),
    ])
    assert rc == 0
    out_dirs = [p for p in out_root.iterdir() if p.is_dir()]
    assert len(out_dirs) == 1
    out = out_dirs[0]
    for name in ("report.json", "sp-3.sse.jsonl", "sp-5.stop.json", "sp-6.fixture.json"):
        assert (out / name).is_file(), f"缺证据文件 {name}"

    sse_events = [
        json.loads(line)
        for line in (out / "sp-3.sse.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [e["type"] for e in sse_events] == ["meta", "delta", "done"]
    assert sse_events[0]["req_id"] == "[REDACTED]", "对话 id 不得原样写盘"
    assert sse_events[0]["access_token"] == "[REDACTED]"
    assert "account_id" not in sse_events[0] and "url" not in sse_events[0]

    # 线侧证据：SP-3 生成非空 req_id，SP-5 用同一个 req_id 调 /stop
    assert _SpikeRelay.chats and _SpikeRelay.stops
    wire_req_id = _SpikeRelay.chats[-1]["req_id"]
    assert wire_req_id, "SP-3 必须生成非空 req_id"
    assert _SpikeRelay.stops[-1]["req_id"] == wire_req_id, "SP-5 必须复用 SP-3 的 req_id"
    req_ref = hashlib.sha256(wire_req_id.encode("utf-8")).hexdigest()[:12]

    stop_record = json.loads((out / "sp-5.stop.json").read_text(encoding="utf-8"))
    assert stop_record["req_ref"] == req_ref
    assert stop_record["stop"] == {"ok": True, "status": "stopped"}

    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["phase0_executed"] is False
    assert report["redacted"] is True
    assert report["req_ref"] == req_ref
    step_names = [s["step"] for s in report["steps"]]
    assert step_names == ["sp-1", "sp-2", "sp-3", "sp-4", "sp-5", "sp-6"]
    sp6 = report["steps"][-1]
    assert sp6["fixture_redacted"] is True
    assert sp6["report_written"] is True
    assert set(sp6["artifacts"]) == {
        "sp-3.sse.jsonl", "sp-5.stop.json", "sp-6.fixture.json",
    }
    assert report["steps"][2]["req_ref"] == req_ref
    assert report["steps"][4]["req_ref"] == req_ref

    fixture = json.loads((out / "sp-6.fixture.json").read_text(encoding="utf-8"))
    assert fixture["route"] == "R1"
    assert fixture["req_ref"] == req_ref
    assert _find_forbidden(fixture) == [], _find_forbidden(fixture)

    # token 与上游敏感值绝不写盘（任何证据文件都不含字面值）
    for path in out.iterdir():
        text = path.read_text(encoding="utf-8")
        assert TOKEN not in text, path.name
        assert "upstream-secret" not in text, path.name
        assert "acc-secret" not in text, path.name
        assert "token=leak" not in text, path.name
        assert wire_req_id not in text, path.name


def test_spike_redaction_handles_position_based_headers_cookie_url_body():
    probe = spike._redact({
        "request_url": "https://x.test/?token=leak",
        "headers": {
            "Authorization": "Bearer upstream-secret",
            "Cookie": "sid=abc; token=xyz",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        "body": {"auth": "raw-secret", "phone": "13800138000",
                 "note": "Bearer other-secret"},
    }, "relay-token")
    flat = json.dumps(probe, ensure_ascii=False)
    for leaked in ("leak", "upstream-secret", "sid=abc", "raw-secret",
                   "13800138000", "other-secret"):
        assert leaked not in flat, (leaked, probe)
    assert probe["request_url"] == "https://x.test/?token=REDACTED"
    assert probe["headers"]["Content-Type"] == "application/json"
    assert probe["headers"]["Accept"] == "text/event-stream"
    assert probe["headers"]["Authorization"] == "[REDACTED]"
    assert probe["headers"]["Cookie"] == "2 条"
    assert probe["body"]["auth"] == "[REDACTED]"
    assert probe["body"]["phone"] == "[REDACTED]"
    # _scrub_token（sp-3/sp-5 落盘入口）同样做位置脱敏
    assert spike._scrub_token({"access_token": "upstream-secret"}, "relay-token") == {
        "access_token": "[REDACTED]"
    }


def test_spike_redaction_keeps_provider_and_scrubs_camelcase_fragment_and_headers():
    probe = spike._redact({
        "provider": "yuanbao",
        "valid": True,
        "accountId": "acc-1",
        "requestUrl": "https://x.test/chat#access_token=leak",
        "requestHeaders": {
            "Accept": "text/event-stream; token=relay-token",
            "cookie": "sid=abc",
            "Authorization": "Bearer secret",
        },
        "fragment": "#access_token=fragleak",
    }, "relay-token")
    flat = json.dumps(probe, ensure_ascii=False)
    assert probe["provider"] == "yuanbao"
    assert probe["valid"] is True
    assert probe["accountId"] == "[REDACTED]"
    assert probe["requestUrl"] == "https://x.test/chat#REDACTED"
    assert probe["requestHeaders"]["Accept"] == "text/event-stream; token=[REDACTED]"
    assert probe["requestHeaders"]["cookie"] == "1 条"
    assert probe["requestHeaders"]["Authorization"] == "[REDACTED]"
    assert probe["fragment"] == "#REDACTED"
    for leaked in ("leak", "secret", "sid=abc", "relay-token", "acc-1", "fragleak"):
        assert leaked not in flat, (leaked, probe)


def test_spike_execute_blocks_when_relay_reports_logged_out(
    spike_relay, tmp_path, capsys
):
    _SpikeRelay.logged_in = False
    relay_state.write_state("acc-sp2", relay_state.base_state(
        acc_id="acc-sp2", provider="yuanbao", kind="yuanbao",
        pid=os.getpid(), port=spike_relay, token=TOKEN, login_ok=False,
    ))
    out_root = tmp_path / "spikes2"
    rc = spike.main([
        "--provider", "yuanbao", "--account", "acc-sp2", "--route", "R1",
        "--execute", "--out", str(out_root),
    ])
    assert rc == 3
    assert "login_required" in capsys.readouterr().out
    assert not out_root.exists()


# ── 2) login_webview：先锁后破坏、异常释放、identity conflict 清 ok ──


def _login_store(tmp_path) -> tuple[Store, str]:
    data_dir = tmp_path / "data"
    store = Store(data_dir / "webai2api.db")
    acc = store.add_account("yuanbao", "YB", {})
    return store, str(acc["id"])


def _fake_webview(create_window):
    module = types.ModuleType("webview")
    module.create_window = create_window
    module.start = lambda *a, **k: None
    return module


def test_login_webview_busy_profile_lock_blocks_before_destructive_ops(
    tmp_path, monkeypatch
):
    store, acc_id = _login_store(tmp_path)
    profile = tmp_path / "data" / "browser_profiles" / acc_id
    profile.mkdir(parents=True)
    sentinel = profile / "old-session.txt"
    sentinel.write_text("old", encoding="utf-8")

    lock_file = profile_lock.lock_path(acc_id)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.write_text(json.dumps(
        {"role": "relay", "pid": os.getpid(), "ts": time.time()}
    ), encoding="utf-8")

    kills: list[Path] = []
    monkeypatch.setattr(
        login_webview, "_kill_webview_processes_for", lambda p: kills.append(p)
    )
    monkeypatch.setitem(sys.modules, "webview", _fake_webview(
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应创建窗口"))
    ))

    with pytest.raises(SystemExit) as caught:
        login_webview.run_webview_login(acc_id)
    assert caught.value.code == 3
    # 拿不到锁：不得杀进程 / 删目录 / 写 opening
    assert sentinel.exists(), "锁忙时不得先做破坏性 profile 清理"
    assert kills == []
    assert login_webview.read_state(acc_id)["status"] == "error"
    lock_file.unlink()


def test_login_webview_create_window_exception_releases_profile_lock(
    tmp_path, monkeypatch
):
    store, acc_id = _login_store(tmp_path)
    monkeypatch.setattr(login_webview, "_kill_webview_processes_for", lambda p: None)
    observed: dict = {}

    def create_window(*args, **kwargs):
        observed["busy"] = profile_lock.probe(acc_id)["busy"]
        observed["holder"] = profile_lock.read_record(profile_lock.lock_path(acc_id))
        raise RuntimeError("webview create failed")

    monkeypatch.setitem(sys.modules, "webview", _fake_webview(create_window))

    with pytest.raises(RuntimeError, match="webview create failed"):
        login_webview.run_webview_login(acc_id)

    assert observed["busy"] is True, "创建窗口时必须已持有 profile 锁"
    assert observed["holder"]["role"] == "login"
    # create_window 抛异常后 finally 必须释放锁
    assert profile_lock.probe(acc_id)["state"] == "free"
    assert not profile_lock.lock_path(acc_id).exists()
    assert login_webview.read_state(acc_id)["status"] == "error"


def test_identity_conflict_clears_old_login_ok_so_account_not_ready(tmp_path):
    store = Store(tmp_path / "data" / "webai2api.db")
    first = store.add_account("yuanbao", "A", {})
    credential_mode.record_login(
        store, first["id"], ok=True, source="text", raw="nick-shared"
    )
    second = store.add_account("yuanbao", "B", {})
    credential_mode.record_login(
        store, second["id"], ok=True, source="text", raw="nick-other"
    )
    for acc_id in (first["id"], second["id"]):
        credential_mode.profile_dir(acc_id).mkdir(parents=True, exist_ok=True)
    assert credential_mode.account_ready(store.get_account(second["id"])) is True

    result = login_webview.handle_state_only_probe(
        store, second["id"], store.get_account(second["id"]),
        {"input": True, "user": True, "login_cta": False,
         "identity_raw": "nick-shared", "src": "text", "guest": False},
    )
    assert result["status"] == "conflict"
    assert result["other"] == first["id"]
    row = store.get_account(second["id"])
    assert credential_mode.load_profile(row)["login"]["ok"] is False
    assert credential_mode.account_ready(row) is False


# ── 3) manager.ensure 不重复启动 + 默认命令路径 ────────────────────


class _ToggleHealth(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    token = TOKEN
    ok = False
    hits = 0

    def log_message(self, *a):
        pass

    def do_GET(self):
        type(self).hits += 1
        if self.headers.get("X-Relay-Token") != self.token:
            raw = b'{"error": "unauthorized"}'
            self.send_response(401)
        else:
            raw = json.dumps({"ok": bool(type(self).ok), "active": False}).encode()
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(raw)


@pytest.fixture
def toggle_health():
    _ToggleHealth.ok = False
    _ToggleHealth.hits = 0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _ToggleHealth)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_port
    finally:
        srv.shutdown()
        srv.server_close()


def test_ensure_waits_for_existing_live_pid_instead_of_spawning_second_host(
    toggle_health, monkeypatch
):
    relay_state.write_state("acc-live", relay_state.base_state(
        acc_id="acc-live", provider="yuanbao", kind="yuanbao",
        pid=os.getpid(), port=toggle_health, token=TOKEN,
    ))
    popen_calls: list = []
    monkeypatch.setattr(
        "webai2api.browser_session.manager.subprocess.Popen",
        lambda *a, **k: popen_calls.append((a, k)),
    )

    def flip_later():
        time.sleep(0.4)
        _ToggleHealth.ok = True

    threading.Thread(target=flip_later, daemon=True).start()
    host = BrowserSessionHost(kind="yuanbao", driver=FakeYuanbaoDriver())
    port = host.ensure("acc-live", timeout=5.0)
    assert port == toggle_health
    assert popen_calls == [], "有活 pid 时不得 Popen 第二个宿主"


def test_ensure_live_pid_never_healthy_times_out_without_spawning(
    toggle_health, monkeypatch
):
    relay_state.write_state("acc-stuck", relay_state.base_state(
        acc_id="acc-stuck", provider="yuanbao", kind="yuanbao",
        pid=os.getpid(), port=toggle_health, token=TOKEN,
    ))
    popen_calls: list = []
    monkeypatch.setattr(
        "webai2api.browser_session.manager.subprocess.Popen",
        lambda *a, **k: popen_calls.append((a, k)),
    )
    host = BrowserSessionHost(kind="yuanbao", driver=FakeYuanbaoDriver())
    with pytest.raises(RuntimeError, match="超时"):
        host.ensure("acc-stuck", timeout=0.5)
    assert popen_calls == []


def test_manager_default_command_matches_run_py_relay_yuanbao_branch(monkeypatch):
    import run as run_mod
    from webai2api import yuanbao_relay
    from webai2api.paths import resource_path

    host = BrowserSessionHost(kind="yuanbao", driver=FakeYuanbaoDriver())
    cmd = host._helper_cmd("acc-1")
    assert cmd == [
        sys.executable, str(resource_path("run.py")), "--relay-yuanbao", "acc-1",
    ]
    assert host._helper_cmd("acc-1", quiet=True)[-1] == "--quiet"

    calls: list[str] = []
    monkeypatch.setattr(
        yuanbao_relay, "run_yuanbao_relay", lambda acc_id: calls.append(acc_id)
    )
    assert run_mod._run_helper_mode(cmd[1:]) is True
    assert calls == ["acc-1"]
    # 无辅助模式参数时不误触发
    assert run_mod._run_helper_mode(["run.py", "--background"]) is False
    assert run_mod._run_helper_mode(["run.py"]) is False


def test_run_py_helper_mode_still_dispatches_qwen_and_login(monkeypatch):
    import run as run_mod
    from webai2api import login_webview as lw
    from webai2api import qwen_relay

    qwen_calls: list = []
    login_calls: list = []
    monkeypatch.setattr(
        qwen_relay, "run_qwen_relay",
        lambda acc_id, quiet=False: qwen_calls.append((acc_id, quiet)),
    )
    monkeypatch.setattr(
        lw, "run_webview_login", lambda acc_id: login_calls.append(acc_id)
    )
    assert run_mod._run_helper_mode(["x", "--relay-qwen", "q1", "--quiet"]) is True
    assert run_mod._run_helper_mode(["x", "--login", "l1"]) is True
    assert qwen_calls == [("q1", True)]
    assert login_calls == ["l1"]


# ── 4) yuanbao driver：delete 501 + 未实现 driver 不报 ready ────────


def _ready_runtime(acc_id="acc-yb", kind="yuanbao"):
    runtime = SessionRuntime(acc_id, kind=kind, token=TOKEN,
                             single_active=True, egress_mode="system")
    runtime.to(ProcessState.SPAWNING)
    runtime.mark_ready()
    runtime.logged_in = True
    return runtime


def test_yuanbao_driver_delete_raises_not_supported():
    driver = YuanbaoDriver()
    with pytest.raises(NotSupported):
        driver.delete_chat(_ready_runtime(), "chat-1")


def test_yuanbao_stub_delete_maps_to_http_501_not_200():
    runtime = _ready_runtime()
    server = relay_server.build_server(runtime, YuanbaoDriver())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, _, text = _call(
            server.server_address[1], "POST", "/delete", {"chat_id": "c-1"}
        )
        assert status == 501
        assert json.loads(text) == {"error": "delete_unsupported"}
    finally:
        server.shutdown()
        server.server_close()


def test_delete_result_dict_501_is_serialized_as_http_501():
    runtime = _ready_runtime()
    driver = FakeYuanbaoDriver()

    def legacy_delete(rt, chat_id):
        return {"ok": False, "status": 501, "detail": "stub"}

    driver.delete_chat = legacy_delete
    server = relay_server.build_server(runtime, driver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, _, text = _call(
            server.server_address[1], "POST", "/delete", {"chat_id": "c-1"}
        )
        assert status == 501
        assert json.loads(text) == {"error": "delete_unsupported"}
    finally:
        server.shutdown()
        server.server_close()


class _StubDriver(Driver):
    """明确声明未实现（compat=stub）的 driver 占位。"""

    kind = "yuanbao"
    provider = "yuanbao"
    detail_keys = YUANBAO_DETAIL_KEYS

    def prepare(self, runtime, *, store=None, account=None):
        raise DriverUnavailable("driver stub", code="driver_stub")

    def start_chat(self, runtime, req_id, req):
        raise DriverUnavailable("driver stub", code="driver_stub")

    def health_detail(self, runtime):
        detail = runtime.detail()
        detail["compat"] = "stub"
        detail["ok"] = False
        return detail


def test_unimplemented_driver_host_status_is_not_ready():
    acc_id = "acc-yb-stub"
    host = BrowserSessionHost(
        kind="yuanbao", driver=_StubDriver(),
        account={"id": acc_id, "provider": "yuanbao", "profile": "{}"},
    )
    errors: list[str] = []

    def target():
        try:
            host.run(acc_id)
        except BaseException as exc:  # noqa: BLE001
            errors.append(repr(exc))

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    current: dict = {}
    for _ in range(80):
        time.sleep(0.05)
        current = relay_state.read_state(acc_id)
        if current:
            break
    try:
        assert current and current["port"]
        # 状态文件先于 HTTP server/ready 写出：轮询到终态，避免启动时序竞态。
        status = ProcessState.SPAWNING.value
        for _ in range(150):
            status = host.status(acc_id)
            if status == ProcessState.STALE.value:
                break
            time.sleep(0.02)
        assert status != ProcessState.READY.value, status
        assert status == ProcessState.STALE.value, status
        token = current["token"]
        assert _call(current["port"], "POST", "/shutdown", {}, token=token)[0] == 200
        thread.join(10)
        assert errors == []
        assert not thread.is_alive()
    finally:
        if thread.is_alive():
            _call(current["port"], "POST", "/shutdown", {}, token=current["token"])


# ── 5) qwen_relay：空 token 拒绝、/health 鉴权、3 键白名单 ─────────


@pytest.fixture
def qwen_server():
    from webai2api.qwen_relay import _Handler, _Runtime

    rt = _Runtime("secret-acc-id")
    rt.url = "https://chat.qwen.ai/?token=leak"
    rt.ready = True
    rt.logged_in = True
    orig_runtime = getattr(_Handler, "runtime", None)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    _Handler.runtime = rt
    server.relay_token = TOKEN
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server, rt
    finally:
        server.shutdown()
        server.server_close()
        _Handler.runtime = orig_runtime


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/health", None),
    ("POST", "/shutdown", {}),
    ("POST", "/chat", {"prompt": "x"}),
    ("POST", "/stop", {"req_id": "r"}),
    ("POST", "/delete", {"chat_id": "c"}),
])
def test_qwen_empty_token_rejects_everything_401(qwen_server, method, path, body):
    server, rt = qwen_server
    server.relay_token = ""  # 空 token 必须 fail-closed，绝不放行
    status, _, text = _call(server.server_port, method, path, body, token="")
    assert status == 401
    assert json.loads(text) == {"error": "unauthorized"}
    assert not rt.stop.is_set()


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/health", None),
    ("POST", "/shutdown", {}),
    ("POST", "/chat", {"prompt": "x"}),
    ("POST", "/stop", {"req_id": "r"}),
    ("POST", "/delete", {"chat_id": "c"}),
])
def test_qwen_missing_or_wrong_token_is_401(qwen_server, method, path, body):
    server, rt = qwen_server
    for token in (None, WRONG_TOKEN):
        status, _, text = _call(server.server_port, method, path, body, token=token)
        assert status == 401
        assert json.loads(text) == {"error": "unauthorized"}
    assert not rt.stop.is_set()


def test_qwen_health_requires_token_and_returns_only_three_keys(qwen_server):
    server, rt = qwen_server
    status, _, text = _call(server.server_port, "GET", "/health", token=None)
    assert status == 401
    status, _, text = _call(
        server.server_port, "GET", "/health", token=WRONG_TOKEN
    )
    assert status == 401
    status, _, text = _call(server.server_port, "GET", "/health", token=TOKEN)
    assert status == 200
    body = json.loads(text)
    assert set(body) == {"ok", "logged_in", "active"}
    assert body == {"ok": True, "logged_in": True, "active": False}
    for forbidden in ("account_id", "url", "port", "pid"):
        assert forbidden not in body
    assert "secret-acc-id" not in text and "leak" not in text


def test_qwen_health_payload_whitelist_and_should_recycle_strict():
    from webai2api import qwen_relay as R

    class _Rt:
        ready = True
        logged_in = True
        acc_id = "acc-x"
        url = "https://chat.qwen.ai/?q=1"

        def has_active(self):
            return False

    payload = R._health_payload(_Rt())
    assert payload == {"ok": True, "logged_in": True, "active": False}
    assert set(payload) == {"ok", "logged_in", "active"}
    # 缺 active 键（旧/坏健康）不得判定为可回收
    assert R._should_recycle(1200, 900, {"ok": True}) is False
    assert R._should_recycle(1200, 900, {"ok": True, "active": False}) is True


def test_qwen_relay_manager_health_sends_token(qwen_server):
    from webai2api.qwen_relay import RelayManager

    server, _rt = qwen_server
    assert RelayManager._health(server.server_port, TOKEN).get("ok") is True
    assert RelayManager._health(server.server_port, WRONG_TOKEN) == {}
    assert RelayManager._health(server.server_port, "") == {}


def test_qwen_valid_token_health_and_shutdown(qwen_server):
    server, rt = qwen_server
    status, headers, text = _call(server.server_port, "POST", "/shutdown", {})
    assert status == 200 and json.loads(text) == {"ok": True}
    assert rt.stop.wait(1.0)


def test_qwen_relay_response_headers_converged(qwen_server):
    """§7.13：所有响应 Server 固定 wapi-relay + no-store + nosniff。"""
    server, rt = qwen_server

    def check_headers(headers):
        assert headers.get("Server") == "wapi-relay"
        assert headers.get("Cache-Control") == "no-store"
        assert headers.get("X-Content-Type-Options") == "nosniff"

    status, headers, _ = _call(server.server_port, "GET", "/health", token=TOKEN)
    assert status == 200
    check_headers(headers)
    status, headers, _ = _call(server.server_port, "GET", "/health", token=None)
    assert status == 401
    check_headers(headers)

    class _FakeWindow:
        def evaluate_js(self, expr):
            if "typeof window.__qwenRelayStart" in expr:
                return True
            match = re.search(r'__qwenRelayStart\("([^"]+)"', expr)
            if match:
                rt.push(match.group(1), "done", json.dumps({"ok": True}))
            return None

    rt.window = _FakeWindow()
    rt.ready = True
    status, headers, text = _call(
        server.server_port, "POST", "/chat", {"prompt": "hi"}, token=TOKEN
    )
    assert status == 200
    assert headers.get("Content-Type", "").startswith("text/event-stream")
    check_headers(headers)
    assert _events_of(text)[-1]["type"] == "done"

    # stdlib send_error（未实现方法/解析错误）也必须带同一组固定头与 JSON 体
    status, headers, text = _call(
        server.server_port, "PUT", "/health", {}, token=TOKEN
    )
    assert status == 501
    check_headers(headers)
    assert headers.get("Content-Type", "").startswith("application/json")
    payload = json.loads(text)
    assert payload["error"].startswith("Unsupported method")


# ── 6) relay_control 去重 import + .takeover 陈旧门可清理 ──────────


def test_relay_control_has_no_duplicate_import():
    from webai2api import relay_control

    text = Path(relay_control.__file__).read_text(encoding="utf-8")
    assert text.count("from .profile_lock import pid_alive") == 1


def _write_stale_profile_lock(acc_id: str) -> Path:
    path = profile_lock.lock_path(acc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(
        {"role": "login", "pid": 999_999, "ts": time.time() - 600}
    ), encoding="utf-8")
    return path


def test_profile_lock_stale_takeover_gate_is_cleaned_and_acquired():
    path = _write_stale_profile_lock("acc-gate-old")
    gate = Path(str(path) + ".takeover")
    gate.write_text("crashed", encoding="utf-8")
    old = time.time() - 1000  # > 180s
    os.utime(gate, (old, old))

    lock = profile_lock.ProfileLock("acc-gate-old", "relay")
    assert lock.acquire() is True
    assert not gate.exists(), "陈旧 .takeover 门应被清理"
    assert profile_lock.read_record(path)["pid"] == os.getpid()
    lock.release()


def test_profile_lock_fresh_takeover_gate_still_blocks():
    path = _write_stale_profile_lock("acc-gate-new")
    gate = Path(str(path) + ".takeover")
    gate.write_text("busy", encoding="utf-8")  # mtime=now，另一个进程正在接管

    lock = profile_lock.ProfileLock("acc-gate-new", "relay")
    assert lock.acquire() is False
    assert gate.exists()
    assert profile_lock.read_record(path)["pid"] == 999_999


def _write_stale_state_lock(acc_id: str) -> Path:
    path = relay_state.lock_path(acc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": 999_999, "ts": 1.0}), encoding="utf-8")
    return path


def test_state_process_lock_stale_takeover_gate_is_cleaned_and_acquired():
    path = _write_stale_state_lock("acc-sgate-old")
    gate = path.with_name(path.name + ".takeover")
    gate.write_text("crashed", encoding="utf-8")
    old = time.time() - 1000
    os.utime(gate, (old, old))

    lock = relay_state.RelayProcessLock("acc-sgate-old")
    assert lock.acquire() is True
    assert not gate.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["pid"] == os.getpid()
    assert lock.release() is True


def test_state_process_lock_fresh_takeover_gate_still_blocks():
    path = _write_stale_state_lock("acc-sgate-new")
    gate = path.with_name(path.name + ".takeover")
    gate.write_text("busy", encoding="utf-8")

    lock = relay_state.RelayProcessLock("acc-sgate-new")
    assert lock.acquire() is False
    assert gate.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["pid"] == 999_999


# ── 7) A16：BrowserSessionHost(kind="yuanbao", 假 driver) 全端点鉴权 ─


def test_a16_yuanbao_host_all_endpoints_require_token_and_honor_contract():
    acc_id = "acc-a16"
    driver = FakeYuanbaoDriver()
    host = BrowserSessionHost(
        kind="yuanbao", driver=driver,
        account={"id": acc_id, "provider": "yuanbao", "profile": "{}"},
    )
    errors: list[str] = []

    def target():
        try:
            host.run(acc_id)
        except BaseException as exc:  # noqa: BLE001
            errors.append(repr(exc))

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    current: dict = {}
    for _ in range(100):
        time.sleep(0.05)
        current = relay_state.read_state(acc_id)
        if current.get("port"):
            break
    assert current and current["port"], "宿主未写出状态文件"
    port = current["port"]
    token = current["token"]

    def _wait_serving() -> None:
        for _ in range(100):
            try:
                status, _, _ = _call(port, "GET", "/health", token=token)
                if status == 200:
                    return
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.02)
        raise AssertionError("宿主 HTTP 未在超时内开始服务")

    try:
        _wait_serving()
        # 无/错 token：所有端点统一 401 {"error":"unauthorized"}
        endpoints = [
            ("GET", "/health", None),
            ("GET", "/health?detail=1", None),
            ("POST", "/chat", {"conv_key": "c1", "req_id": "r-a16"}),
            ("POST", "/stop", {"req_id": "r-a16"}),
            ("POST", "/delete", {"chat_id": "chat-1"}),
            ("POST", "/shutdown", {}),
        ]
        for method, path, body in endpoints:
            for bad in (None, WRONG_TOKEN):
                status, _, text = _call(port, method, path, body, token=bad)
                assert status == 401, (method, path, bad, status)
                assert json.loads(text) == {"error": "unauthorized"}
        assert thread.is_alive(), "未鉴权的 /shutdown 不得停掉宿主"
        assert not relay_state.read_state(acc_id).get("error")

        # 正确 token：/health 公开层与 detail 白名单
        status, _, text = _call(port, "GET", "/health", token=token)
        assert status == 200
        assert json.loads(text) == {"ok": True, "active": False}
        status, _, text = _call(port, "GET", "/health?detail=1", token=token)
        assert status == 200
        detail = json.loads(text)
        assert set(detail) == set(YUANBAO_DETAIL_KEYS)
        assert _find_forbidden(detail) == []

        # /chat：200 SSE 五类之内，meta 回显 req_id
        status, headers, text = _call(
            port, "POST", "/chat", {"conv_key": "c1", "req_id": "r-a16"}, token=token
        )
        assert status == 200
        assert headers["Content-Type"].startswith("text/event-stream")
        events = _events_of(text)
        assert events[0] == {"type": "meta", "req_id": "r-a16"}
        assert [e["type"] for e in events][-1] == "done"

        # /stop：已完成请求幂等 already_done；未知 req_id 404
        status, _, text = _call(
            port, "POST", "/stop", {"req_id": "r-a16"}, token=token
        )
        assert status == 200 and json.loads(text)["ok"] is True
        status, _, text = _call(
            port, "POST", "/stop", {"req_id": "no-such"}, token=token
        )
        assert status == 404 and json.loads(text)["error"] == "unknown_req_id"

        # /delete：空闲时 200 {"ok":true,"status":200}
        status, _, text = _call(
            port, "POST", "/delete", {"chat_id": "chat-1"}, token=token
        )
        assert status == 200 and json.loads(text) == {"ok": True, "status": 200}

        # /shutdown：200 后进程收尾并清状态
        status, _, text = _call(port, "POST", "/shutdown", {}, token=token)
        assert status == 200 and json.loads(text) == {"ok": True}
        thread.join(10)
        assert not thread.is_alive()
        assert errors == []
        assert relay_state.read_state(acc_id) == {}
        assert not relay_state.lock_path(acc_id).exists()
    finally:
        if thread.is_alive():
            _call(port, "POST", "/shutdown", {}, token=token)
            thread.join(5)
