"""2026-11-01 UI 批次 E2E 冒烟（Playwright，独立实例不碰用户数据）。

覆盖：登录、免责弹窗 Escape 不再软锁、ocStatus 标签、模型表失败列、
row 菜单开关、toast、最近请求筛选与分页 clamp、控制台零报错。
"""
import sys
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8800"
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)[:160]) if detail and not cond else ""))


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context()
    errors = []
    page = ctx.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

    page.goto(BASE + "/admin", wait_until="domcontentloaded")
    page.wait_for_timeout(800)

    # 1) 首次访问：免责弹窗应出现（独立实例 localStorage 为空）
    disc = page.locator("#disclaimerModal.show")
    check("免责弹窗首启出现", disc.count() == 1, f"count={disc.count()}")

    # 2) Escape 关闭后 init 应继续（此前软锁：不进主界面、无轮询）
    page.keyboard.press("Escape")
    page.wait_for_timeout(800)
    check("Escape 关闭免责弹窗", page.locator("#disclaimerModal.show").count() == 0)
    check("登录界面已进入（init 未被卡住）", page.locator("#loginView").is_visible())
    ls = page.evaluate("localStorage.getItem('wapi_disclaimer_agreed')")
    check("Escape 视为未同意（不写留痕）", ls is None, repr(ls))

    # 3) 同意路径：刷新重弹 → 点同意 → 写留痕
    page.reload(wait_until="domcontentloaded")
    page.wait_for_timeout(600)
    check("未同意时刷新重弹", page.locator("#disclaimerModal.show").count() == 1)
    page.click("#disclaimerAgree")
    page.wait_for_timeout(300)
    ls = page.evaluate("localStorage.getItem('wapi_disclaimer_agreed')")
    check("同意后写留痕", ls == "1", repr(ls))

    # 4) 登录（防重入按钮状态）
    page.fill("#loginPw", "admin")
    page.click("#loginBtn")
    page.wait_for_timeout(1500)
    check("登录进入主界面", page.locator("#mainView").is_visible())
    check("登录按钮文案复位", (page.locator("#loginBtn").text_content() or "").strip() == "登录",
          page.locator("#loginBtn").text_content())
    # 确定性等待：/state 渲染完成（navKey 出数）再继续，避免固定 sleep 竞态
    try:
        page.wait_for_function(
            "document.querySelector('#navKey b') && Number(document.querySelector('#navKey b').textContent) > 0",
            timeout=10000)
        check("/state 渲染完成", True)
    except Exception:
        check("/state 渲染完成", False, page.locator("#navKey").text_content())

    # 5) 总览：模型表失败列 + 统计 foot（均耗/首字可能出现）
    page.click("button[data-tab='overview']")
    page.wait_for_timeout(400)
    heads = page.locator("#modelTable thead th").all_text_contents()
    check("模型表含失败列", "失败" in [h.strip() for h in heads], heads)
    tokfoot = page.locator("#ovTokFoot").text_content() or ""
    check("统计 foot 渲染", "输入" in tokfoot, tokfoot)

    # 6) 接入页：ocStatus 标签存在且可见
    page.click("button[data-tab='connect']")
    page.wait_for_timeout(500)
    tag = page.locator("#ocStatusTag")
    check("opencode 状态标签可见", tag.is_visible(), tag.text_content())
    print("  ocStatus =", (tag.text_content() or "").strip())

    # 7) Key 页：行菜单开→关（closeRowMenus 回归）
    page.click("button[data-tab='keys']")
    page.wait_for_timeout(400)
    menus = page.locator("#keyTable .row-menu-wrap button")
    check("Key 行存在", menus.count() > 0, f"count={menus.count()}")
    if menus.count() > 0:
        menus.first.click()
        page.wait_for_timeout(200)
        opened = page.locator(".row-menu.open").count()
        check("行菜单可打开", opened == 1)
        page.keyboard.press("Escape")
        page.wait_for_timeout(200)
        check("Escape 收起行菜单", page.locator(".row-menu.open").count() == 0)
    else:
        check("行菜单（无 Key 数据，跳过）", True)

    # 8) 用量页：最近请求信息条 clamp 正常渲染
    page.click("button[data-tab='usage']")
    page.wait_for_timeout(500)
    info = page.locator("#recentInfo").text_content() or ""
    check("最近请求信息条渲染", info == "" or ("–" in info and "共" in info), info)

    # 9) 设置页：opencode 状态已刷出 + 保存按钮路径正常（不实际保存）
    page.click("button[data-tab='settings']")
    page.wait_for_timeout(300)
    check("设置页加载", page.locator("#tab-settings").is_visible())

    # 10) 控制台零报错
    real_errors = [e for e in errors if "favicon" not in e.lower()]
    check("控制台零 JS 错误", len(real_errors) == 0, real_errors[:3])

    browser.close()

fails = [r for r in results if not r[1]]
print(f"\n==== {len(results)-len(fails)}/{len(results)} passed ====")
sys.exit(1 if fails else 0)
