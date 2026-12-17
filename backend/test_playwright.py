"""P0 验收脚本：headless Chromium 打开 example.com 并截图。"""
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto("https://example.com")
    print("页面标题：", page.title())
    page.screenshot(path="backend/screenshot.png")
    browser.close()
print("截图已保存：backend/screenshot.png")
