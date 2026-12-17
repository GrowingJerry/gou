"""自愈 E2E（真实后端 + 本地改版页面）：定位失败 → 自愈 → 回写 → 审计。

前置：dev 库已建 自愈E2E项目 + 元素（旧定位 //button[@id="login"]）+ Token。
本地页面 login_v2.html 中按钮 id 已改为 login-btn（原定位失效）。
"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

logging.basicConfig(level=logging.INFO, format='%(levelname)s %(name)s: %(message)s')

from playwright.sync_api import sync_playwright  # noqa: E402
from public.tools import PlatformClient, execute_case_with_healing  # noqa: E402

SERVER = 'http://127.0.0.1:8000'
TOKEN = sys.argv[1]
ELEMENT_ID = int(sys.argv[2])
PAGE_URL = (Path(__file__).parent / 'pages' / 'login_v2.html').as_uri()


def main():
    client = PlatformClient(SERVER, TOKEN)
    elem = client.get_element(ELEMENT_ID)
    print(f"从平台拉取元素: method={elem['method']} value={elem['value']}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_default_timeout(2000)  # 缺失元素快速失败，不空等 30s
        page.goto(PAGE_URL)

        result = execute_case_with_healing(
            page, case_id=0, platform_client=client, element_id=ELEMENT_ID,
            original_method=elem['method'], original_value=elem['value'],
        )
        browser.close()

    print('执行结果:', result)
    if result.get('success') and result.get('healed'):
        print(f"[PASS] 自愈成功并回写: {result['new_method']} = {result['new_value']}")
    else:
        print(f"[FAIL] 失败: {result}")
        sys.exit(1)


if __name__ == '__main__':
    main()
