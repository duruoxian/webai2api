"""Relay shutdown gate: authenticate HTTP, confirm exit, then clear unchanged state.

State-file PIDs are never authority to terminate a process. Force fallback is
restricted to a Popen handle registered by this process when it spawned a relay.
"""
from __future__ import annotations

import http.client
import json
import os
import threading
import time

from .browser_session import state as relay_state
from .platform_caps import effective_caps
from .profile_lock import pid_alive, valid_account_id

_OWNED_CHILDREN: dict[str, object] = {}
_CHILDREN_LOCK = threading.RLock()


def relay_kind(provider: str) -> str:
    return effective_caps(provider).relay_kind


def register_child(acc_id: str, process) -> None:
    """Register the actual child handle, never reconstruct one from a state PID."""
    if not valid_account_id(acc_id) or int(process.pid) <= 0:
        raise ValueError("invalid relay child")
    with _CHILDREN_LOCK:
        previous = _OWNED_CHILDREN.get(acc_id)
        if previous is not None and previous is not process and previous.poll() is None:
            raise RuntimeError("relay child is still running")
        _OWNED_CHILDREN[acc_id] = process


def owned_child(acc_id: str):
    with _CHILDREN_LOCK:
        child = _OWNED_CHILDREN.get(acc_id)
        return child if child is not None and child.poll() is None else None


def relay_alive(provider: str, acc_id: str) -> bool:
    if not valid_account_id(acc_id):
        return False
    current = relay_state.read_state(acc_id)
    try:
        pid = int(current.get("pid") or 0)
    except (AttributeError, TypeError, ValueError):
        return False
    return bool(pid > 0 and pid_alive(pid))


def _shutdown(port: int, token: str) -> bool:
    if not 0 < port <= 65535 or not token:
        return False
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("POST", "/shutdown", body=b"{}", headers={
            "X-Relay-Token": token, "Content-Type": "application/json",
        })
        response = connection.getresponse()
        raw = response.read(4097)
        return bool(response.status == 200 and len(raw) <= 4096
                    and json.loads(raw).get("ok") is True)
    except Exception:  # noqa: BLE001
        return False
    finally:
        connection.close()


def _wait_exit(pid: int, timeout: float, child=None) -> bool:
    """Reap a matching owned child; otherwise probe the PID (unknown is alive)."""
    if pid <= 0:
        return False
    alive = (lambda: child.poll() is None) if (
        child is not None and child.pid == pid) else (lambda: pid_alive(pid))
    deadline = time.monotonic() + max(0.0, float(timeout))
    while time.monotonic() < deadline:
        if not alive():
            return False
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    return alive()


def _terminate_child(process, timeout: float) -> bool:
    """Use the retained child handle and wait; never taskkill a state-file PID."""
    import subprocess

    try:
        if process.poll() is not None:
            return True
        process.terminate()
        try:
            process.wait(timeout=max(1.0, timeout))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=max(1.0, min(5.0, timeout)))
        return True
    except Exception:  # noqa: BLE001
        return False


def stop_relay(provider: str, acc_id: str, timeout: float = 10.0,
               wait_exit: bool = True) -> bool:
    """Stop a relay; only confirmed exit permits deleting its unchanged state."""
    if not valid_account_id(acc_id):
        return False
    current = relay_state.read_state(acc_id)
    if not isinstance(current, dict):
        return False
    with _CHILDREN_LOCK:
        child = _OWNED_CHILDREN.get(acc_id)
    if not current and child is None:
        return True
    if provider and current.get("provider") not in (None, "", provider):
        return False
    try:
        pid = int(current.get("pid") or (child.pid if child is not None else 0))
        port = int(current.get("port") or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid() or not 0 <= port <= 65535:
        return False
    if child is not None and child.pid != pid:
        child = None  # A replacement state is not the child we started.
    token = str(current.get("token") or "")
    child_exited = child is not None and child.poll() is not None
    requested = False
    if not child_exited and port and token:
        requested = _shutdown(port, token)
    if not wait_exit:
        return child_exited or requested
    alive = False if child_exited else _wait_exit(pid, timeout, child)
    if alive and child is not None:
        alive = not _terminate_child(child, timeout)
    if alive:
        return False  # Keep all state so a later attempt can still identify it.
    if relay_state.read_state(acc_id) != current:
        return False  # Never erase a replacement written while we were waiting.
    if current:
        relay_state.clear_state(acc_id)
    with _CHILDREN_LOCK:
        if _OWNED_CHILDREN.get(acc_id) is child:
            _OWNED_CHILDREN.pop(acc_id, None)
    return True


def stop_all(provider: str = "") -> dict[str, bool]:
    result: dict[str, bool] = {}
    directory = getattr(relay_state, "state_dir", None) or relay_state._state_dir
    try:
        accounts = {path.stem for path in directory().glob("*.json")}
    except Exception:  # noqa: BLE001
        accounts = set()
    with _CHILDREN_LOCK:
        accounts.update(_OWNED_CHILDREN)
    for acc_id in sorted(accounts):
        try:
            current = relay_state.read_state(acc_id)
            name = str(current.get("provider") or "")
            if provider and name and name != provider:
                continue
            result[acc_id] = stop_relay(name or provider, acc_id)
        except Exception:  # noqa: BLE001
            result[acc_id] = False
    return result


__all__ = ["register_child", "relay_alive", "relay_kind", "stop_all", "stop_relay"]
