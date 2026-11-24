"""主题系统变量一致性测试（静态检查，不打上游）。

白/黑两主题规格（2026-11-24）：只校验 :root（白）与 html[data-theme=dark]（黑）
变量块的对称性与全库 var() 引用防呆。原强调色推导函数已随旧主题系统下线。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "webai2api" / "web"
CSS = (WEB / "app.css").read_text(encoding="utf-8")
HTML = (WEB / "index.html").read_text(encoding="utf-8")

THEMES = {"light": ":root", "dark": "html[data-theme=dark]"}


def test_all_var_references_are_defined():
    """全库 var(--x) 引用防呆网：引用的每个变量名必须在某处有定义
    或带 fallback。var() 落空正是「点了没反应/闪白」一族 bug 的根源。"""
    html_defs = set(re.findall(r"(--[a-z0-9-]+)\s*:", HTML))
    js_defs = set(re.findall(r"setProperty\(\s*'(--[a-z0-9-]+)'", HTML))
    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", CSS)) | html_defs | js_defs
    refs = re.findall(r"var\(\s*(--[a-z0-9-]+)\s*(,[^)]*)?\)", CSS + HTML)
    for name, fallback in refs:
        assert name in defined or (fallback or "").strip(), (
            f"var({name}) 无定义且无 fallback（CSS/HTML/JS 全库未找到 --{name[2:]}: 定义）"
        )


def test_theme_blocks_define_all_core_overrides():
    """白/黑两个变量块都要覆盖核心主题变量。

    深色块变量比 :root 少是正常的（--green/--radius/--accent-grad 等由 CSS
    级联从 :root 继承）；这里只校验必须各自覆盖的核心项，防止深色闪白。
    """
    bodies = {
        "light": re.search(r":root\{(.*?)\}", CSS, re.S).group(1),
        "dark": re.search(r"html\[data-theme=dark\]\{(.*?)\}", CSS, re.S).group(1),
    }
    core = ("--bg", "--text", "--text2", "--text3", "--hairline",
            "--surface-top", "--input-bg", "--shadow")
    for theme, body in bodies.items():
        varset = set(re.findall(r"(--[a-z0-9-]+)\s*:", body))
        for v in core:
            assert v in varset, f"{theme} 未覆盖核心变量 {v}"


def test_core_vars_nonempty_in_both_themes():
    core = ("--bg", "--text", "--accent", "--surface-top", "--input-bg")
    bodies = {
        "light": re.search(r":root\{(.*?)\}", CSS, re.S).group(1),
        "dark": re.search(r"html\[data-theme=dark\]\{(.*?)\}", CSS, re.S).group(1),
    }
    for theme, body in bodies.items():
        for v in core:
            mm = re.search(rf"{re.escape(v)}\s*:\s*([^;]+);", body)
            assert mm and mm.group(1).strip(), f"{theme} 的 {v} 取值为空"
