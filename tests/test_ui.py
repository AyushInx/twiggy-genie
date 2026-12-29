"""Optional browser regression. pip install playwright; python -m playwright install chromium.
Run against a local offline server. Configure CHROMIUM_PATH for a custom executable.
"""
import os
from playwright.sync_api import sync_playwright

url=os.getenv("BASE_URL","http://127.0.0.1:8765")
with sync_playwright() as p:
    options={"executable_path":os.environ["CHROMIUM_PATH"]} if os.getenv("CHROMIUM_PATH") else {}
    browser=p.chromium.launch(**options)
    for w,h in [(1440,900),(390,844)]:
        page=browser.new_page(viewport={"width":w,"height":h})
        errors=[]
        page.on("pageerror",lambda e:errors.append(str(e)))
        page.set_default_timeout(7000)
        page.goto(url)
        page.wait_for_selector('#settings:has-text("Bengaluru")')
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.fill("#promptBox","spicy veg under 300 within 30 minutes")
        page.click("#send")
        page.wait_for_selector('button:has-text("Confirm order")')
        assert "272" in page.inner_text("#cart")
        page.click('button:has-text("Make it two")')
        page.wait_for_selector('#chat:has-text("₹544")')
        page.click('button:has-text("Review order")')
        page.click('button:has-text("Confirm order")')
        page.wait_for_selector('#status:has-text("PLACED")')
        page.wait_for_selector('#chat:has-text("Order update: Order placed")')
        page.click('button:has-text("Cancel order")')
        page.wait_for_selector('#status:has-text("cancelled")')
        page.wait_for_selector('#chat:has-text("Order update: Order cancelled")')
        assert page.locator('#chat p:has-text("Order update: Order placed")').count() == 1
        assert page.locator('#chat p:has-text("Order update: Order cancelled")').count() == 1
        page.click("#settings")
        page.wait_for_selector("dialog[open]")
        page.click("#profileClose")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert not errors,errors
        page.close()
        print(f"Browser checks passed: {w} × {h}")
    browser.close()
