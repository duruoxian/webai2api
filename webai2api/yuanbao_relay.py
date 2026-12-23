"""Yuanbao entry points only; lifecycle and security belong to the shared host."""
from __future__ import annotations


def _host_type():
    # P4.5 owns this optional package. Never fall back to a provider-local host.
    try:
        from .browser_session import BrowserSessionHost
    except ImportError as exc:
        raise RuntimeError("browser_session host not installed") from exc
    return BrowserSessionHost


def run_yuanbao_relay(acc_id: str) -> None:
    """Delegate to the optional host; a missing host is a startup failure."""
    _host_type()(kind="yuanbao").run(acc_id)


def stop_all_yuanbao_relays() -> None:
    """Ask the shared host to stop only its Yuanbao instances."""
    _host_type()(kind="yuanbao").stop_all()
