"""Protocol-specific terminal observation, without rewriting upstream bytes.

OpenAI guards only append at a normal EOF or a pre-terminal exception.  The
Anthropic observer NEVER produces frames: its translator owns termination.
Counters are process-local diagnostics, deliberately not usage_log columns.
"""
from __future__ import annotations

import json
import logging
import threading
from codecs import getincrementaldecoder

logger = logging.getLogger(__name__)
_COUNTER_LOCK = threading.Lock()
_COUNTERS: dict[str, int] = {
    name: 0 for name in (
        "terminal.synthesized", "terminal.done_repeated",
        "terminal.post_done_events", "terminal.error_terminated",
        "keepalive_only", "anthropic.after_stop", "anthropic.stream_aborted",
    )
}
DONE = "data: [DONE]\n\n"


def count_terminal(name: str, *, provider: str = "", model: str = "") -> None:
    with _COUNTER_LOCK:
        _COUNTERS[name] = _COUNTERS.get(name, 0) + 1
    # Never log a frame, exception text, credentials or message contents here.
    logger.warning("terminal.%s provider=%s model=%s", name.removeprefix("terminal."), provider, model)


def terminal_counters() -> dict[str, int]:
    with _COUNTER_LOCK:
        return dict(_COUNTERS)


def split_sse_events(line: str) -> list[str]:
    """Legacy gateway splitter: same callable, semantics and import surface.

    It is a chunk inspector, NOT a byte-rewriting SSE encoder.  In particular
    separate data lines retain their old interpretation for adapter compatibility.
    """
    if not isinstance(line, str):
        line = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)
    out: list[str] = []
    for raw in line.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        raw = raw.strip()
        if not raw:
            continue
        if raw.startswith("data:"):
            out.append(raw)
        elif out:
            out[-1] = out[-1] + "\n" + raw
    return out


class OpenAITerminalGuard:
    def __init__(self, *, provider: str = "", model: str = "") -> None:
        self.provider, self.model = provider, model
        self.done_seen = 0
        self.done_repeated = 0
        self.post_done_events = 0
        self.synthesized = 0
        self.terminated = False
        self.error_terminated = False
        self._pending = ""
        self._decoder = getincrementaldecoder("utf-8")("replace")

    def _count(self, name: str) -> None:
        count_terminal("terminal." + name, provider=self.provider, model=self.model)

    def _observe_line(self, line: str) -> None:
        if not line.startswith("data:"):
            return
        body = line[5:].strip()
        if body == "[DONE]":
            self.done_seen += 1
            if self.done_seen > 1:
                self.done_repeated += 1
                self._count("done_repeated")
            self.terminated = True
        elif body:
            if self.done_seen:
                self.post_done_events += 1
                self._count("post_done_events")
            try:
                obj = json.loads(body)
            except (ValueError, TypeError):
                return
            if isinstance(obj, dict) and obj.get("error"):
                self.mark_in_band_error()

    def observe(self, chunk: str | bytes, *, final: bool = False) -> None:
        """Observe forwarded chunks (also handles a DONE split across chunks)."""
        if isinstance(chunk, bytes):
            chunk = self._decoder.decode(chunk)
        self._pending += str(chunk).replace("\r\n", "\n").replace("\r", "\n")
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            self._observe_line(line.strip())
        if final and self._pending:
            self._observe_line(self._pending.strip())
            self._pending = ""

    def mark_in_band_error(self) -> None:
        if not self.error_terminated:
            self.error_terminated = True
            self.terminated = True
            self._count("error_terminated")

    def _done(self) -> list[str]:
        if self.synthesized or self.done_seen:
            return []
        self.synthesized = 1
        self.terminated = True
        self._count("synthesized")
        return [DONE]

    def at_eof(self) -> list[str]:
        self.observe("", final=True)
        if self.terminated:
            return []
        return self._done()

    def at_error(self, message: str, *, reason: str = "", request_id: str = "") -> list[str]:
        self.observe("", final=True)
        if self.terminated:
            return []
        # SseWriter remains the JSON/error framer.  Gateway-generated terminal
        # tails do not feed a fake semantic finish (which would add a chunk).
        from .adapters.wire import CHATGLM_PROFILE, SseWriter
        from .transport import Event

        meta = {"message": message, "type": "upstream_error"}
        if reason:
            meta["reason"] = reason
        if request_id:
            meta["request_id"] = request_id
        frames = SseWriter(CHATGLM_PROFILE).feed(Event("error", meta=meta))
        return frames + self._done()


class AnthropicTerminalObserver:
    """Observe terminal and late Anthropic events; never synthesize output."""
    def __init__(self, *, provider: str = "", model: str = "") -> None:
        self.provider, self.model = provider, model
        self.terminated = False
        self.error_terminated = False
        self.after_finish_frames = 0

    def after_stop(self) -> None:
        self.after_finish_frames += 1
        count_terminal("anthropic.after_stop", provider=self.provider, model=self.model)

    def observe(self, frame: str | dict) -> None:
        if isinstance(frame, dict):
            kind = frame.get("type")
        else:
            kind = next((line[6:].strip() for line in frame.splitlines()
                         if line.startswith("event:")), "")
        if self.terminated:
            self.after_stop()
        if kind in ("message_stop", "error"):
            self.terminated = True
            self.error_terminated = kind == "error"

    def stream_aborted(self) -> None:
        count_terminal("anthropic.stream_aborted", provider=self.provider, model=self.model)
