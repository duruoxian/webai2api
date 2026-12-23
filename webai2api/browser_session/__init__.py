"""BrowserSessionHost 包（设计书 §5.1.2，P4.5 交付）。

对外只暴露宿主、状态读写与运行时对象；driver 细节留在 `drivers/`。
`qwen_relay` 的 13 个旧符号仍从旧模块导入（薄壳保留一版），这里不复制。
"""
from __future__ import annotations

from .manager import BrowserSessionHost, HostStartupError
from .runtime import ChatSlot, ProcessState, SessionRuntime, StateMachine
from .state import (
    HOST_VERSION,
    RelayProcessLock,
    base_state,
    clear_state,
    read_state,
    relay_token,
    state_path,
    update_state,
    write_state,
)

__all__ = [
    "BrowserSessionHost",
    "ChatSlot",
    "HOST_VERSION",
    "HostStartupError",
    "ProcessState",
    "RelayProcessLock",
    "SessionRuntime",
    "StateMachine",
    "base_state",
    "clear_state",
    "read_state",
    "relay_token",
    "state_path",
    "update_state",
    "write_state",
]
