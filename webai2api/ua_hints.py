"""Chromium 系 UA 的 User-Agent Client Hints（sec-ch-ua*）构造。

登录窗口是 WebView2（Edge/Chrome），抓到的 UA 也是 Chromium 系；真实浏览器
每次 fetch 都会带 sec-ch-ua / sec-ch-ua-mobile / sec-ch-ua-platform。只有 UA
没有这些头，本身就是「协议像脚本」的指纹矛盾，2026-12-03 排查 DeepSeek
登录后 token 被上游快速吊销时引入（与 TLS 指纹同家族一并修正）。
"""
from __future__ import annotations


def chromium_ua_hints(ua: str) -> tuple[str, str] | None:
    """从 Chromium 系 UA 生成 (sec-ch-ua, sec-ch-ua-platform)。

    Edge/WebView2 的 UA 形如 ``... Chrome/158.0.0.0 ... Edg/158.0.0.0``；
    非 Chromium 系（Firefox 等）返回 None，不伪造这些头。
    """
    text = str(ua or "")
    if not text or ("Chrome/" not in text and "Chromium/" not in text):
        return None
    major = ""
    brand = "Google Chrome"
    for token, name in (
        ("Edg/", "Microsoft Edge"),
        ("Chrome/", "Google Chrome"),
        ("Chromium/", "Chromium"),
    ):
        idx = text.find(token)
        if idx < 0:
            continue
        tail = text[idx + len(token):]
        digits = ""
        for ch in tail:
            if ch.isdigit():
                digits += ch
            else:
                break
        if digits:
            major, brand = digits, name
            break
    if not major:
        return None
    hints = f'"{brand}";v="{major}", "Chromium";v="{major}", "Not=A?Brand";v="99"'
    if "Windows" in text:
        platform = '"Windows"'
    elif "Mac OS X" in text or "Macintosh" in text:
        platform = '"macOS"'
    else:
        platform = '"Linux"'
    return hints, platform


def add_chromium_hints(headers: dict, ua: str) -> dict:
    """就地给 headers 补 sec-ch-ua*（UA 不是 Chromium 系时不动）。"""
    info = chromium_ua_hints(ua)
    if info:
        hints, platform = info
        headers["sec-ch-ua"] = hints
        headers["sec-ch-ua-mobile"] = "?0"
        headers["sec-ch-ua-platform"] = platform
    return headers
