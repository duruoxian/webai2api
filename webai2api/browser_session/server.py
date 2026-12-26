"""中继 HTTP 契约（设计书 §7.4 / §7.12 / §7.13）。

端点与状态码：

| 端点 | 成功 | 忙/冲突 | 其他 |
|---|---|---|---|
| POST /chat | 200 SSE（恰好五类事件） | 409 session_busy + Retry-After: 1 | 400 / 413 / 503 |
| POST /stop | 200 {"ok":true} 幂等 | — | 404 unknown_req_id / 401 |
| POST /delete | 200 {"ok","status"} | 409 有在途 | 501 delete_unsupported / 401 |
| GET /health | 200（公开 ok/active；detail=1 走白名单） | — | 401 |
| GET /models | 200（站点模型/模式白名单；支持的 driver） | — | 401 / 501 / 502 / 503 |
| POST /shutdown | 200 后退出 | — | 401 |

鉴权：**所有端点**都要 `X-Relay-Token`，缺失/不符一律 401（hmac.compare_digest，
不回显期望值、不写日志）。token 为空时永远 401（fail-closed）。

响应面收敛：不含 account_id / 页面 URL / 端口 / pid；仅已鉴权 SSE meta
可携带页面新建的 chat_id，以完成会话回收，不在 health 暴露对话 id。
`Server` 头固定 `wapi-relay`，每个响应加 `Cache-Control: no-store` 与
`X-Content-Type-Options: nosniff`。

为什么不复用 `http.server` 的线程版服务端类：设计书 Y-05 断言全仓该
符号计数为 1（只剩 `qwen_relay`）。这里用 `ThreadingMixIn + TCPServer`，
能力相同，不新增第二份同名服务端。
"""
from __future__ import annotations

import hmac
import json
import queue
import socketserver
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler

from .drivers.base import EVENT_KINDS, DriverError, NotSupported
from .runtime import SessionRuntime

STREAM_TIMEOUT_S = 600.0
CHAT_TOMBSTONE_S = 60.0
STOP_TOMBSTONE_S = 30.0
MAX_REPLAY = 32
MAX_REPLAY_EVENTS = 256
MAX_BODY = 2_000_000
STOP_STATUSES = ("stopped", "already_done", "unsupported", "timeout", "error")


class RelayServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True

    relay_token: str = ""
    runtime: SessionRuntime | None = None
    driver = None
    single_active: bool = True
    conv_hold_s: float = 0.0


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "wapi-relay"
    sys_version = ""

    def version_string(self) -> str:  # 固定 Server 头
        return "wapi-relay"

    def log_message(self, *args) -> None:  # 不记请求行（可能含路径/对话 id）
        pass

    # ── 基础 ────────────────────────────────────────────
    def _authorized(self) -> bool:
        want = str(getattr(self.server, "relay_token", "") or "")
        if not want:
            return False
        got = str(self.headers.get("x-relay-token") or "")
        try:
            return hmac.compare_digest(got.encode("utf-8"), want.encode("utf-8"))
        except Exception:  # noqa: BLE001
            return False

    def _common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")

    def _send_json(self, obj: dict, status: int = 200,
                   headers: dict | None = None) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._common_headers()
            self.send_header("Connection", "close")
            for key, value in (headers or {}).items():
                self.send_header(str(key), str(value))
            self.end_headers()
            self.close_connection = True
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def send_error(self, code, message=None, explain=None):
        """stdlib 解析/未实现方法错误同样走 JSON + 固定头（§7.13）。"""
        try:
            short = self.responses.get(code, ("error", ""))[0]
        except Exception:  # noqa: BLE001
            short = "error"
        # Windows may reset the connection before the JSON error reaches the
        # caller if an unsupported method left unread bytes. Bound the wait.
        if code == 501 and getattr(self, "headers", None):
            previous = self.connection.gettimeout()
            try:
                self.connection.settimeout(0.5)
                self._drain_body()
            finally:
                self.connection.settimeout(previous)
        reason = str(message or short or "error")
        raw = json.dumps({"error": reason}, ensure_ascii=False).encode("utf-8")
        try:
            self.log_error("code %d, message %s", code, reason)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.send_response(code, reason)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._common_headers()
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            if getattr(self, "command", None) != "HEAD":
                self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _drain_body(self) -> None:
        """401/413 前把请求体读掉：直接关连接会让客户端看到 RST 而不是响应。"""
        try:
            length = max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            return
        if length <= 0:
            return
        try:
            self.rfile.read(min(length, MAX_BODY))
        except Exception:  # noqa: BLE001
            pass

    def _read_body(self):
        try:
            length = max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            self._send_json({"error": "bad content-length"}, 400)
            return None
        if length > MAX_BODY:
            self._send_json({"error": "payload too large"}, 413)
            return None
        try:
            raw = self.rfile.read(length) or b"{}"
            body = json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": f"bad json: {exc}"}, 400)
            return None
        if not isinstance(body, dict):
            self._send_json({"error": "bad json: object required"}, 400)
            return None
        return body

    # ── GET ─────────────────────────────────────────────
    def do_GET(self) -> None:
        if not self._authorized():
            self._send_json({"error": "unauthorized"}, 401)
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/models":
            read_models = getattr(self.server.driver, "model_catalog", None)
            if not callable(read_models):
                self._send_json({"error": "model_catalog_unsupported"}, 501)
                return
            try:
                body = read_models(self.server.runtime)
            except DriverError as exc:
                self._send_json({"error": "model_catalog_unavailable", "code": exc.code}, exc.status)
                return
            except Exception:  # noqa: BLE001
                self._send_json({"error": "model_catalog_unavailable"}, 502)
                return
            self._send_json(body)
            return
        if parsed.path != "/health":
            self._send_json({"error": "not found"}, 404)
            return
        query = urllib.parse.parse_qs(parsed.query)
        detail = str((query.get("detail") or ["0"])[0]).strip().lower()
        runtime: SessionRuntime = self.server.runtime
        if detail in ("1", "true", "yes"):
            try:
                body = self.server.driver.whitelisted(
                    self.server.driver.health_detail(runtime)
                )
            except Exception:  # noqa: BLE001
                self._send_json({"error": "health_unavailable"}, 503)
                return
            self._send_json(body)
            return
        self._send_json(runtime.public_health())

    # ── POST ────────────────────────────────────────────
    def do_POST(self) -> None:
        if not self._authorized():
            self._drain_body()
            self._send_json({"error": "unauthorized"}, 401)
            return
        path = urllib.parse.urlsplit(self.path).path
        if path == "/chat":
            self._chat()
        elif path == "/stop":
            self._stop()
        elif path == "/delete":
            self._delete()
        elif path == "/shutdown":
            self._drain_body()  # 不读请求体就关连接会让客户端看到 RST 而非响应
            self._send_json({"ok": True})
            self.server.runtime.stop.set()
        else:
            self._drain_body()
            self._send_json({"error": "not found"}, 404)

    # ── /chat ───────────────────────────────────────────
    def _chat(self) -> None:
        runtime: SessionRuntime = self.server.runtime
        driver = self.server.driver
        req = self._read_body()
        if req is None:
            return
        req_id = str(req.get("req_id") or "").strip() or uuid.uuid4().hex
        conv_key = str(req.get("conv_key") or "").strip()
        if self.server.single_active and not conv_key:
            self._send_json({"error": "conv_key required"}, 400)
            return

        if runtime.chat_tombstones.has(req_id) and req_id in runtime.replay:
            self._replay(req_id)
            return

        ok, reason, retry_ms = runtime.slot.try_begin_chat(
            req_id, conv_key, self.server.conv_hold_s or None
        )
        if not ok:
            same = runtime.slot.conv_matches(conv_key)
            self._send_json(
                {
                    "error": "session_busy",
                    "code": "session_busy",
                    "reason": reason or "busy",
                    "same_conv": bool(same),
                    "retry_after_ms": int(retry_ms or 1000),
                },
                409,
                headers={"Retry-After": "1"},
            )
            return

        runtime.mark_busy()
        q = runtime.register_queue(req_id)
        try:
            try:
                driver.start_chat(runtime, req_id, req)
            except DriverError as exc:
                self._send_json({"error": str(exc), "code": exc.code}, exc.status)
                return
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": str(exc)}, 503)
                return
            self._stream(runtime, req_id, q)
        finally:
            runtime.drop_queue(req_id)
            runtime.slot.end(req_id)
            runtime.mark_idle()

    def _stream(self, runtime: SessionRuntime, req_id: str, q: queue.Queue) -> None:
        self._start_sse()
        history: list[dict] = []
        meta = {"type": "meta", "req_id": req_id}
        try:
            self._write_event(meta)
            history.append(meta)
        except (BrokenPipeError, ConnectionResetError, OSError):
            runtime.stop_tombstones.add(req_id, STOP_TOMBSTONE_S)
            return
        terminal = False
        deadline = time.time() + STREAM_TIMEOUT_S
        try:
            while time.time() < deadline:
                try:
                    kind, data = q.get(timeout=1.0)
                except queue.Empty:
                    if runtime.stop.is_set():
                        break
                    continue
                if kind not in EVENT_KINDS:
                    continue  # 第六类事件静默丢弃
                try:
                    payload = json.loads(data) if data else {}
                except Exception:  # noqa: BLE001
                    payload = {"raw": data}
                event = {"type": kind}
                if kind == "meta":
                    chat_id = payload.get("chat_id") if isinstance(payload, dict) else None
                    if not isinstance(chat_id, str) or not chat_id or len(chat_id) > 256:
                        continue
                    event.update({"req_id": req_id, "chat_id": chat_id})
                elif isinstance(payload, dict):
                    event.update({k: v for k, v in payload.items() if k != "type"})
                self._write_event(event)
                history.append(event)
                if kind in ("done", "error"):
                    terminal = True
                    break
            if not terminal:
                message = (
                    "中继已停止，流被截断"
                    if runtime.stop.is_set()
                    else f"中继超时({int(STREAM_TIMEOUT_S)}s)，上游未给完成信号"
                )
                stop_event = {"type": "error", "message": message}
                self._write_event(stop_event)
                history.append(stop_event)
                terminal = True
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            runtime.stop_tombstones.add(req_id, STOP_TOMBSTONE_S)
            if terminal:
                runtime.chat_tombstones.add(req_id, CHAT_TOMBSTONE_S)
                # 幂等重放：完整事件若不多就整段存，否则 meta + 最近事件（含终帧）
                runtime.replay[req_id] = (
                    history if len(history) <= MAX_REPLAY_EVENTS
                    else [history[0]] + history[-MAX_REPLAY_EVENTS + 1:]
                )
                self._trim_replay(runtime)

    def _trim_replay(self, runtime: SessionRuntime) -> None:
        while len(runtime.replay) > MAX_REPLAY:
            oldest = next(iter(runtime.replay))
            runtime.replay.pop(oldest, None)

    def _replay(self, req_id: str) -> None:
        runtime: SessionRuntime = self.server.runtime
        self._start_sse()
        for event in runtime.replay.get(req_id, []):
            try:
                self._write_event(event)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

    def _start_sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _write_event(self, event: dict) -> None:
        self.wfile.write(
            ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")
        )
        self.wfile.flush()

    # ── /stop ───────────────────────────────────────────
    def _stop(self) -> None:
        runtime: SessionRuntime = self.server.runtime
        req = self._read_body()
        if req is None:
            return
        req_id = str(req.get("req_id") or "").strip()
        if not req_id:
            self._send_json({"error": "req_id required"}, 400)
            return
        if runtime.stop_tombstones.has(req_id):
            self._send_json({"ok": True, "status": "already_done"})
            return
        if req_id not in runtime.slot.active_req_ids():
            self._send_json({"error": "unknown_req_id"}, 404)
            return
        try:
            result = self.server.driver.stop_chat(runtime, req_id) or {}
        except Exception:  # noqa: BLE001
            result = {"ok": False, "status": "error"}
        status = str(result.get("status") or ("stopped" if result.get("ok") else "error"))
        if status not in STOP_STATUSES:
            status = "stopped" if result.get("ok") else "error"
        if status == "error":
            # 停止动作本身失败：不能伪装成 200（网关会据此记 stop_failed）
            self._send_json({"error": "stop_failed", "status": "error"}, 502)
            return
        runtime.stop_tombstones.add(req_id, STOP_TOMBSTONE_S)
        self._send_json({"ok": status in ("stopped", "already_done"), "status": status})

    # ── /delete ─────────────────────────────────────────
    def _delete(self) -> None:
        runtime: SessionRuntime = self.server.runtime
        req = self._read_body()
        if req is None:
            return
        chat_id = str(req.get("chat_id") or "").strip()
        if not chat_id:
            self._send_json({"error": "chat_id required"}, 400)
            return
        if not runtime.slot.try_begin_maint("delete"):
            self._send_json({"error": "session_busy"}, 409,
                            headers={"Retry-After": "1"})
            return
        try:
            result = self.server.driver.delete_chat(runtime, chat_id) or {}
        except NotSupported:
            self._send_json({"error": "delete_unsupported"}, 501)
            return
        except DriverError as exc:
            self._send_json({"error": str(exc), "code": exc.code}, exc.status)
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": str(exc)}, 503)
            return
        finally:
            runtime.slot.end_maint("delete")
        status = int(result.get("status") or (200 if result.get("ok") else 502))
        if status == 501:
            # driver 以结果字典表达「不支持」时同样映射 HTTP 501，
            # 不能把 {ok:false,status:501} 序列化成 HTTP 200。
            self._send_json({"error": "delete_unsupported"}, 501)
            return
        self._send_json({"ok": bool(result.get("ok")), "status": status})


def build_server(runtime: SessionRuntime, driver, *, host: str = "127.0.0.1",
                 port: int = 0) -> RelayServer:
    """只绑 127.0.0.1、端口 0 = 随机（端口与 token 写 relay_state）。"""
    server = RelayServer((host, int(port)), _Handler)
    server.relay_token = str(runtime.token or "")
    server.runtime = runtime
    server.driver = driver
    server.single_active = bool(runtime.slot.single_active)
    server.conv_hold_s = float(runtime.slot.conv_hold_s)
    return server


__all__ = [
    "CHAT_TOMBSTONE_S",
    "MAX_REPLAY",
    "RelayServer",
    "STOP_STATUSES",
    "STOP_TOMBSTONE_S",
    "STREAM_TIMEOUT_S",
    "build_server",
]
