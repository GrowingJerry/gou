# -*- coding: utf-8 -*-
"""失败截图嵌入报告 E2E 验收（v1.1 模块一 1.10.2）。

覆盖：两种真实失败类型（AssertionError / TimeoutError）→ execute_platform_case 真实执行
      → 截图落盘（非空 png）→ 报告含「📸 失败截图」+ base64 + 错误标签 → 清理策略
用法：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/screenshot_in_report_check.py
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'client_runtime'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django

django.setup()

from django.conf import settings  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=''):
    if cond:
        PASS.append(name)
        print(f'✅ {name}')
    else:
        FAIL.append(name)
        print(f'❌ {name} {detail}')


CASES = [
    ('901', 'assert_fail_case.py',
     'def run(page):\n    page.goto("%s")\n    assert "不存在的文本XYZ" in page.content()\n    return True\n',
     'AssertionError'),
    ('902', 'timeout_fail_case.py',
     'def run(page):\n    page.goto("%s")\n    page.locator("#not-exists").click(timeout=1500)\n    return True\n',
     'TimeoutError'),
]


def main():
    from public.tools import execute_platform_case

    base = Path(settings.BASE_DIR)
    fixture_uri = (base / 'tests' / 'e2e' / 'fixtures' / 'record_demo.html').as_uri()
    reports_dir = base / 'client_runtime' / 'reports'
    tmp_scripts = []

    try:
        for case_id, script_name, script_tpl, err_label in CASES:
            print(f'\n--- 失败类型验证: {err_label}（case_{case_id}）---')
            script_path = reports_dir.parent / 'cases' / f'e2e_{script_name}'
            script_path.write_text(script_tpl % fixture_uri, encoding='utf-8')
            tmp_scripts.append(script_path)

            cfg = {'script': str(script_path), 'case_id': int(case_id),
                   'run_id': None, 'host': fixture_uri, 'retry': 1}
            summary = execute_platform_case(cfg, client=None)
            check(f'{err_label}: 执行结果 failed=1', summary.get('failed') == 1, f'got {summary}')

            # 截图落盘（screenshots/ 根目录，run_id=None）
            shots = sorted((reports_dir / 'screenshots').glob(f'case_{case_id}_*.png'))
            check(f'{err_label}: 截图文件已生成', len(shots) >= 1, f'found {len(shots)}')
            if shots:
                check(f'{err_label}: 截图文件非空', shots[-1].stat().st_size > 0)

            # 报告：截图区域 + base64 + 错误标签
            reports = sorted(reports_dir.glob(f'report_case_{case_id}_*.html'))
            check(f'{err_label}: 报告文件已生成', len(reports) >= 1)
            if reports:
                content = reports[-1].read_text(encoding='utf-8')
                check(f'{err_label}: 报告含「📸 失败截图」', '📸 失败截图' in content)
                check(f'{err_label}: 报告含 base64 内嵌', 'data:image/png;base64,' in content)
                check(f'{err_label}: 报告含错误标签「{err_label}」', err_label in content)
                # 截图证据留档（第一种类型）
                if err_label == 'AssertionError':
                    keep = Path(settings.BASE_DIR) / 'screenshots' / 'report_failure_embedded.png'
                    keep.parent.mkdir(exist_ok=True)
                    from playwright.sync_api import sync_playwright
                    with sync_playwright() as p:
                        browser = p.chromium.launch(headless=True)
                        pg = browser.new_context().new_page()
                        pg.goto(reports[-1].as_uri(), wait_until='networkidle')
                        pg.screenshot(path=str(keep), full_page=True)
                        browser.close()
                    print(f'📸 报告渲染留证: {keep}')
    finally:
        # 清理自身产物（按前缀精确清理，不动其他文件）
        for s in tmp_scripts:
            s.unlink(missing_ok=True)
        for case_id, *_ in CASES:
            for f in reports_dir.glob(f'report_case_{case_id}_*.html'):
                f.unlink(missing_ok=True)
            for f in (reports_dir / 'screenshots').glob(f'case_{case_id}_*.png'):
                f.unlink(missing_ok=True)

    print('\n' + '=' * 60)
    print('失败截图嵌入报告 E2E 验收报告')
    print('=' * 60)
    print(f'通过：{len(PASS)} 项')
    print(f'失败：{len(FAIL)} 项')
    for f in FAIL:
        print(f'  ❌ {f}')
    print('=' * 60)
    if not FAIL:
        print('🎉 失败截图嵌入报告验收通过')
        return 0
    print(f'⚠️ 有 {len(FAIL)} 项失败')
    return 1


if __name__ == '__main__':
    sys.exit(main())
