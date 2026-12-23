"""面板截图自查：逐 tab + 暗色主题 + 窄窗口。输出到 tools/shots/。"""
import os
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8800"
OUT = os.path.join(os.path.dirname(__file__), "shots")
os.makedirs(OUT, exist_ok=True)

TABS = ["overview", "accounts", "keys", "usage", "connect", "settings"]

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    pg = b.new_context(viewport={"width": 1600, "height": 1000}).new_page()
    pg.goto(BASE + "/admin", wait_until="domcontentloaded")
    pg.wait_for_timeout(500)
    pg.click("#disclaimerAgree")
    pg.wait_for_timeout(300)
    pg.fill("#loginPw", "admin")
    pg.click("#loginBtn")
    pg.wait_for_function(
        "document.querySelector('#navKey b') && Number(document.querySelector('#navKey b').textContent) > 0",
        timeout=15000,
    )
    pg.wait_for_timeout(800)
    pg.screenshot(path=os.path.join(OUT, "00-login-dark-none.png"))

    for t in TABS:
        pg.click(f"button[data-tab='{t}']")
        pg.wait_for_timeout(900)
        pg.screenshot(path=os.path.join(OUT, f"01-{t}.png"))

    # 暗色主题
    pg.evaluate("applyTheme('mono-dark')")
    pg.wait_for_timeout(600)
    for t in ("overview", "accounts", "usage"):
        pg.click(f"button[data-tab='{t}']")
        pg.wait_for_timeout(700)
        pg.screenshot(path=os.path.join(OUT, f"02-dark-{t}.png"))
    pg.evaluate("applyTheme('mono-light')")
    pg.wait_for_timeout(400)

    # 液态深色
    pg.evaluate("applyTheme('dark')")
    pg.wait_for_timeout(600)
    pg.click("button[data-tab='overview']")
    pg.wait_for_timeout(700)
    pg.screenshot(path=os.path.join(OUT, "03-liquid-dark-overview.png"))
    pg.evaluate("applyTheme('mono-light')")
    pg.wait_for_timeout(300)

    # 窄窗口
    pg.set_viewport_size({"width": 620, "height": 900})
    pg.wait_for_timeout(600)
    pg.screenshot(path=os.path.join(OUT, "04-narrow-overview.png"))
    pg.click("button[data-tab='usage']")
    pg.wait_for_timeout(700)
    pg.screenshot(path=os.path.join(OUT, "04-narrow-usage.png"))

    # 弹窗（编辑账号 + 确认框）
    pg.set_viewport_size({"width": 1600, "height": 1000})
    pg.click("button[data-tab='accounts']")
    pg.wait_for_timeout(500)
    pg.click("text=添加账号")
    pg.wait_for_timeout(500)
    pg.screenshot(path=os.path.join(OUT, "05-acc-modal.png"))
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(300)

    b.close()
print("shots done:", OUT)
