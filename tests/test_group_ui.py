"""Two independent browser contexts share a basket and only the host checks out."""
import os
from playwright.sync_api import sync_playwright
url=os.getenv("BASE_URL","http://127.0.0.1:8765")
with sync_playwright() as p:
    opts={"executable_path":os.environ["CHROMIUM_PATH"]} if os.getenv("CHROMIUM_PATH") else {}
    browser=p.chromium.launch(**opts)
    host=browser.new_context(viewport={"width":1440,"height":900}).new_page()
    guest=browser.new_context(viewport={"width":390,"height":844}).new_page()
    errors=[]
    for page in (host,guest):
        page.on("pageerror",lambda error:errors.append(str(error)))
        page.set_default_timeout(8000)
    host.goto(url)
    host.wait_for_selector('#settings:has-text("Bengaluru")')
    host.click("#groupOpen")
    host.wait_for_selector('#groupVenue option[value="R001"]',state="attached")
    host.select_option("#groupVenue","R001")
    host.click("#groupCreate")
    host.wait_for_selector('#groupName:has-text("Chaat Hub 1")')
    link=host.input_value("#groupInvite")
    guest.goto(link)
    guest.wait_for_selector("#groupJoin")
    guest.click("#groupJoin")
    guest.wait_for_selector('#groupStatus:has-text("guest")')
    assert guest.locator("#groupImport").is_hidden()
    row=guest.locator("#groupMenu .group-entry").filter(has_text="Mysore Masala Dosa").first
    row.get_by_role("button",name="Add",exact=True).click()
    guest.wait_for_selector('#groupItems:has-text("Mysore Masala Dosa")')
    host.click("#groupRefresh")
    host.wait_for_selector('#groupItems:has-text("Guest 1")')
    assert "343" in host.inner_text("#groupTotal")
    host.click("#groupImport")
    host.wait_for_selector('button:has-text("Confirm order")')
    host.click('button:has-text("Confirm order")')
    host.wait_for_selector('#status:has-text("PLACED")')
    guest.wait_for_selector('#groupStatus:has-text("PLACED")')
    assert not errors,errors
    print("Two-browser invitation and host checkout passed")
    browser.close()
