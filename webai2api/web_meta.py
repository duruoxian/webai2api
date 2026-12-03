"""网页版客户端的协议元数据（跟着上游前端版本走）。

DeepSeek 网页前端的 ``appVersion`` 会随发布更新，服务端按它区分客户端
行为/风控。2026-12-03 从 chat.deepseek.com 的 main.js 读到 ``2.10.0``
（旧值 2.5.0 已落后多个版本）。升级前端后这里同步改一处即可。
"""
from __future__ import annotations

DEEPSEEK_CLIENT_VERSION = "2.10.0"
