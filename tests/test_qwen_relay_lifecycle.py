"""Qwen lifecycle regressions against synthetic JS streams and a loopback relay."""
from __future__ import annotations

import http.client
import io
import json
import logging
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from webai2api import qwen_relay
from webai2api.adapters.qwen.client import QwenWebClient
from webai2api.adapters.qwen.config import QwenConfig

TOKEN = "offline-relay-test"


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv("WAPI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WAPI_SECRET_BACKEND", "file")
    original = socket.socket.connect

    def loopback_only(sock, address):
        if not isinstance(address, tuple) or address[0] not in ("127.0.0.1", "::1"):
            raise AssertionError("Qwen regression attempted non-loopback access")
        return original(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr(urllib.request, "_opener", urllib.request.build_opener(urllib.request.ProxyHandler({})))


def payload(request_id="external-1"):
    return {"model": "qwen-offline", "messages": [{"role": "user", "content": "hello"}],
            "_wapi_request_id": request_id}


def client(port=1):
    c = QwenWebClient(QwenConfig(
        default_model="qwen-offline", account_id="offline-account", session_store_path="",
        session_cache_enabled=False, anti_rate_limit_enabled=False,
        min_request_interval=0, long_pause_chance=0,
    ), logging.getLogger("test.qwen.offline"))
    c._relay_port = port
    c._relay_token = lambda: TOKEN
    return c


def sse(events):
    return io.BytesIO("".join("data: " + json.dumps(e) + "\n\n" for e in events).encode())


@pytest.mark.parametrize("stream", [False, True])
def test_partial_done_marker_preserves_continuation(monkeypatch, stream):
    c = client()
    replies = [
        sse([{"type": "delta", "content": "head,"},
             {"type": "done", "chat_id": "chat", "response_id": "r1", "finish_seen": False, "finish": "length"}]),
        sse([{"type": "delta", "content": "tail"},
             {"type": "done", "chat_id": "chat", "response_id": "r2", "finish_seen": True, "finish": "stop"}]),
    ]
    requests = []

    def open_response(req, **kwargs):
        requests.append(json.loads(req.data))
        return replies[len(requests) - 1]

    monkeypatch.setattr(urllib.request, "urlopen", open_response)
    if stream:
        frames = list(c.stream_chat_completion(payload()))
        chunks = [json.loads(f[6:]) for f in frames if f.startswith("data: {")]
        assert "".join(o["choices"][0]["delta"].get("content", "") for o in chunks) == "head,tail"
        assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    else:
        choice = c.chat_completion(payload())["choices"][0]
        assert choice["message"]["content"] == "head,tail"
        assert choice["finish_reason"] == "stop"
    assert len(requests) == 2
    assert requests[1]["parent_id"] == "r1"
    assert requests[0]["req_id"] != requests[1]["req_id"]
    assert all(response.closed for response in replies)


@pytest.mark.parametrize("stream", [False, True])
def test_explicit_length_is_not_stop_or_a_continuation(monkeypatch, stream):
    c = client()
    requests = []

    def open_response(req, **kwargs):
        requests.append(req)
        return sse([{"type": "delta", "content": "partial"},
                    {"type": "done", "finish_seen": True, "finish": "length"}])

    monkeypatch.setattr(urllib.request, "urlopen", open_response)
    if stream:
        frames = list(c.stream_chat_completion(payload()))
        final = json.loads([f for f in frames if f.startswith("data: {")][-1][6:])
    else:
        final = c.chat_completion(payload())
    assert final["choices"][0]["finish_reason"] == "length"
    assert len(requests) == 1


_JS_HARNESS = r"""
const source = __SOURCE__;
const mode = __MODE__;
global.window = global;
global.localStorage = {length:0,getItem:()=>JSON.stringify({state:{token:'offline.test.token'}})};
global.atob = () => JSON.stringify({exp:4102444800});
global.crypto = {randomUUID:()=> 'offline-uuid'};
const pushed = [], signals = [], readers = [];
let entered;
const started = new Promise(r=>{entered=r;});
global.pywebview = {api:{relay_push:async(id,kind,data)=>{pushed.push({id,kind,...JSON.parse(data)});return true;}}};
function waitAbort(signal){
  return new Promise((resolve,reject)=>{
    if(!signal){reject(new Error('missing AbortSignal'));return;}
    function fail(){const e = new Error('aborted');e.name='AbortError';reject(e);}
    if(signal.aborted) fail(); else signal.addEventListener('abort',fail,{once:true});
  });
}
global.fetch = async(url,opts)=>{
  signals.push(opts.signal);
  if(mode==='abort_create') {entered();return waitAbort(opts.signal);}
  let n=0;
  const reader={cancelled:false,released:false,
    read:async()=>{
      if(mode==='abort_stream'){entered();return waitAbort(opts.signal);}
      if(n++) {
        if(mode==='reasoning') throw new Error('read after explicit reasoning finish');
        return {done:true};
      }
      const delta = mode==='reasoning' ? {reasoning_content:'thought'} : {content:'partial'};
      const choice={delta};
      if(mode==='normal' || mode==='reasoning') choice.finish_reason='stop';
      if(mode==='length') choice.finish_reason='length';
      return {done:false,value:Buffer.from('data: '+JSON.stringify({response_id:'r1',choices:[choice]})+'\n\n')};
    },cancel:async()=>{reader.cancelled=true;},releaseLock:()=>{reader.released=true;}};
  readers.push(reader);
  return {headers:{get:()=> 'text/event-stream'},body:{getReader:()=>reader}};
};
eval(source);
(async()=>{
  const req={chat_id:mode==='abort_create'?'':'chat',prompt:'offline',model:'offline'};
  const run = window.__qwenRelayStart('one',req);
  let stopped=null;
  if(mode.startsWith('abort_')){
    await started;
    if(typeof window.__qwenRelayStop!=='function') throw new Error('no per-request stop entrypoint');
    if(window.__qwenRelayStop('other')!==false) throw new Error('unknown request was stopped');
    stopped=window.__qwenRelayStop('one');
  }
  await run;
  console.log(JSON.stringify({pushed,stopped,signals:signals.map(s=>!!s),
    aborted:signals.map(s=>!!s&&s.aborted),readers:readers.map(r=>({cancelled:r.cancelled,released:r.released}))}));
})().catch(e=>{console.error(e.stack);process.exitCode=1;});
"""


@pytest.mark.parametrize("mode", ["partial", "normal", "length", "reasoning", "abort_create", "abort_stream"])
def test_current_js_terminal_and_abort_contract(mode):
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    script = _JS_HARNESS.replace("__SOURCE__", json.dumps(qwen_relay._RELAY_JS)).replace("__MODE__", json.dumps(mode))
    run = subprocess.run([node, "-"], input=script, text=True, encoding="utf-8", capture_output=True, timeout=8)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    terminal = result["pushed"][-1]
    assert terminal["kind"] == "done"
    assert all(result["signals"])
    if mode.startswith("abort_"):
        assert result["stopped"] is True
        assert all(result["aborted"])
        assert terminal["finish"] == "cancelled" and terminal["finish_seen"] is False
    else:
        assert terminal["finish_seen"] is (mode != "partial")
        assert terminal["finish"] == ("length" if mode in ("partial", "length") else "stop")
    assert all(r["cancelled"] and r["released"] for r in result["readers"])


class FakeWindow:
    def __init__(self, runtime):
        self.runtime = runtime
        self.requests = []
        self.stopped = []
        self.changed = threading.Condition()

    def evaluate_js(self, expr):
        if expr.startswith("typeof"):
            return True
        for name in ("__qwenRelayStart", "__qwenRelayStop"):
            marker = "window." + name + "("
            if marker not in expr:
                continue
            args = expr.split(marker, 1)[1]
            request_id, consumed = json.JSONDecoder().raw_decode(args)
            if name == "__qwenRelayStart":
                body, _ = json.JSONDecoder().raw_decode(args[consumed + 1:])
                with self.changed:
                    self.requests.append((request_id, body))
                    self.changed.notify_all()
                self.runtime.push(request_id, "meta", json.dumps({"chat_id": "chat", "response_id": request_id}))
                self.runtime.push(request_id, "delta", json.dumps({"content": "partial"}))
                return True
            with self.changed:
                self.stopped.append(request_id)
                self.changed.notify_all()
            return True
        raise AssertionError(expr)

    def wait_requests(self, count):
        with self.changed:
            assert self.changed.wait_for(lambda: len(self.requests) >= count, 3)


@pytest.fixture
def relay():
    runtime = qwen_relay._Runtime("offline-account")
    window = FakeWindow(runtime)
    runtime.window = window
    runtime.ready = runtime.logged_in = True
    handler = type("OfflineHandler", (qwen_relay._Handler,), {"runtime": runtime})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.relay_token = TOKEN
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, runtime, window
    finally:
        runtime.stop.set()
        server.shutdown()
        server.server_close()
        thread.join(3)


def wait_clean(runtime):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if not runtime.has_active():
            return
        threading.Event().wait(0.02)
    raise AssertionError("relay left active queues")


def test_adapter_close_stops_only_its_request_and_cleans_queue(relay):
    server, runtime, window = relay
    c = client(server.server_port)
    stream = c.stream_chat_completion(payload())
    next(stream)  # role
    assert '"partial"' in next(stream)
    window.wait_requests(1)
    internal = window.requests[0][0]
    assert internal != "external-1"
    assert c.abort("not-this-request")["status"] == "unknown_request"
    stream.close()
    wait_clean(runtime)
    assert window.stopped == [internal]
    assert c.abort("external-1")["status"] == "already_done"


@pytest.mark.parametrize("cleanup_overlap", [False, True])
def test_abort_external_id_wakes_reader_without_success_or_cross_cancel(relay, monkeypatch, cleanup_overlap):
    server, runtime, window = relay
    c = client(server.server_port)
    if cleanup_overlap:
        original_stop = c._stop_relay_request

        def slow_explicit_stop(target, *, timeout_s=2.0):
            if threading.current_thread() is threading.main_thread():
                # Put a buffered frame behind cancellation, allowing reader cleanup
                # to race the explicit /stop rather than only testing an idle reader.
                runtime.push(target[1], "delta", json.dumps({"content": "pending"}))
                threading.Event().wait(0.05)
            return original_stop(target, timeout_s=timeout_s)

        monkeypatch.setattr(c, "_stop_relay_request", slow_explicit_stop)
    frames = {"one": [], "two": []}
    errors = []

    def consume(external):
        try:
            frames[external].extend(c.stream_chat_completion(payload(external)))
        except Exception as exc:
            errors.append(exc)

    workers = [threading.Thread(target=consume, args=(rid,), daemon=True) for rid in frames]
    for worker in workers:
        worker.start()
    window.wait_requests(2)
    assert c.abort("one", timeout_s=1)["status"] == "stopped"
    workers[0].join(3)
    assert not workers[0].is_alive()
    assert workers[1].is_alive()
    assert len(window.stopped) == 1
    assert "data: [DONE]\n\n" not in frames["one"]
    assert c.abort("two", timeout_s=1)["status"] == "stopped"
    workers[1].join(3)
    assert not workers[1].is_alive() and not errors
    assert "data: [DONE]\n\n" not in frames["two"]
    assert len(set(window.stopped)) == 2
    wait_clean(runtime)


def test_raw_relay_disconnect_stops_request_even_while_idle(relay):
    server, runtime, window = relay
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    conn.request("POST", "/chat", json.dumps({"req_id": "internal-offline", "prompt": "offline"}),
                 {"X-Relay-Token": TOKEN, "Content-Type": "application/json"})
    sock = conn.sock
    response = conn.getresponse()
    assert response.status == 200
    assert response.readline().startswith(b"data:")
    sock.shutdown(socket.SHUT_RDWR)
    response.close()
    conn.close()
    wait_clean(runtime)
    assert window.stopped == ["internal-offline"]


def test_abort_before_open_never_starts_a_relay_request(monkeypatch):
    c = client()
    monkeypatch.setattr(c, "_ensure_relay", lambda: pytest.fail("cancelled request started relay host"))
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: pytest.fail("cancelled request opened relay"))
    stream = c.stream_chat_completion(payload())
    next(stream)
    assert c.abort("external-1")["status"] == "stopped"
    assert list(stream) == []
    assert not c._requests


def test_abort_during_throttle_never_launches_relay(monkeypatch):
    from webai2api.adapters import tool_bridge

    c = client()
    monkeypatch.setattr(c, "_throttle_wait", lambda: 60)
    monkeypatch.setattr(c, "_ensure_relay", lambda: pytest.fail("cancelled throttle started relay host"))
    monkeypatch.setattr(tool_bridge, "keepalive_sleep", lambda seconds: iter([": keepalive\n\n"] * 2))
    stream = c.stream_chat_completion(payload())
    next(stream)
    assert next(stream) == ": keepalive\n\n"
    assert c.abort("external-1")["status"] == "stopped"
    assert list(stream) == []


def test_direct_fallback_does_not_claim_relay_abort_support():
    c = client()
    c.config.account_id = ""
    stream = c.stream_chat_completion(payload())
    next(stream)
    try:
        assert c.abort("external-1")["status"] == "unsupported"
    finally:
        stream.close()


def test_failed_chat_open_still_stops_owned_relay_request(monkeypatch):
    c = client()
    requests = []

    def open_response(req, **kwargs):
        requests.append((req.full_url, json.loads(req.data)))
        if req.full_url.endswith("/chat"):
            raise TimeoutError("offline header timeout after relay registration")
        return io.BytesIO(b'{"status":"stopped"}')

    monkeypatch.setattr(urllib.request, "urlopen", open_response)
    list(c.stream_chat_completion(payload()))
    assert [url.rsplit("/", 1)[-1] for url, _ in requests] == ["chat", "stop"]
    assert requests[0][1]["req_id"] == requests[1][1]["req_id"]
    assert not c._requests


def test_fast_page_abort_completion_does_not_leave_stopping_marker():
    runtime = qwen_relay._Runtime("offline-account")
    runtime.queues["fast-stop"] = qwen_relay.queue.Queue(maxsize=2)
    runtime.chat_requests.add("fast-stop")

    class FastAbortWindow:
        def evaluate_js(self, expression):
            # Simulate the page cancellation callback finishing the HTTP handler
            # before evaluate_js returns its acknowledgement to stop_request.
            with runtime.lock:
                runtime.queues.pop("fast-stop")
                runtime.chat_requests.discard("fast-stop")
                runtime.completed_requests["fast-stop"] = time.monotonic() + 30
            return True

    runtime.window = FastAbortWindow()
    assert runtime.stop_request("fast-stop")["status"] == "stopped"
    assert not runtime.has_active()
    assert not runtime.stopping_requests


def test_header_write_failure_stops_and_cleans_request():
    runtime = qwen_relay._Runtime("offline-account")
    window = FakeWindow(runtime)
    runtime.window = window
    runtime.ready = True
    handler = qwen_relay._Handler.__new__(qwen_relay._Handler)
    handler.runtime = runtime
    handler.path = "/chat"
    handler._authorized = lambda: True
    handler._read_body = lambda: {"req_id": "header-failure", "prompt": "offline"}
    handler.send_response = lambda *args: None
    handler.send_header = lambda *args: None

    def disconnected():
        raise BrokenPipeError("consumer disconnected before SSE headers")

    handler.end_headers = disconnected
    handler.do_POST()
    assert not runtime.has_active()
    assert window.stopped == ["header-failure"]


def test_account_client_delegates_to_exact_relay_request(relay):
    from webai2api.adapters.base import AccountClient

    server, runtime, window = relay
    c = client(server.server_port)
    account = AccountClient({"id": "offline-account"}, c, c.config)
    stream = c.stream_chat_completion(payload())
    next(stream)
    next(stream)
    result = account.abort("external-1", timeout_s=1)
    assert result.status == "stopped" and result.request_id == "external-1"
    assert result.mechanism == "page_abort"
    assert list(stream) == []
    wait_clean(runtime)
    assert window.stopped == [window.requests[0][0]]


def test_stop_timeout_does_not_block_or_target_another_request(relay):
    server, runtime, window = relay
    c = client(server.server_port)
    stream = c.stream_chat_completion(payload())
    next(stream)
    next(stream)
    window.wait_requests(1)
    runtime.js_lock.acquire()
    try:
        started = time.monotonic()
        result = c.abort("external-1", timeout_s=0.1)
        assert time.monotonic() - started < 0.6
        assert result["status"] == "timeout"
    finally:
        runtime.js_lock.release()
        stream.close()
    wait_clean(runtime)
