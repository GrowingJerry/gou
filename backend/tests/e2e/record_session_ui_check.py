# -*- coding: utf-8 -*-
"""录制会话页 E2E 验收脚本（v1.1 模块一 1.7.2）。

前置：后端 runserver(127.0.0.1:8000) + 前端 vite(localhost:5173) 已启动，
测试用户 testuser/Test@123456 存在且至少一个项目存在。

运行：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/record_session_ui_check.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')
# Playwright loop 存活期间的 ORM 清理（finally 里 delete），greenlet 冲突显式放行（同 1.2.1-B6）
os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')

import django

django.setup()

from django.contrib.auth.models import User  # noqa: E402

from apps.core.models import Project  # noqa: E402
from apps.ui_auto.models import RecordSession, RecordStep  # noqa: E402

FRONTEND_BASE = 'http://localhost:5173'


def check(name, ok):
    print(f"{'✅' if ok else '❌'} {name}")
    return ok


def main():
    user = User.objects.get(username='testuser')
    project = Project.objects.first()

    # 造数：stopped 会话（不拉起浏览器）+ 2 个步骤
    session = RecordSession.objects.create(
        project=project, name='E2E 会话', host='https://example.com',
        status='stopped', created_by=user)
    RecordStep.objects.create(session=session, seq=1, action='open', value='https://example.com')
    RecordStep.objects.create(session=session, seq=2, action='click',
                              method='css selector', value='#submit',
                              tag_html='<button id="submit">提交</button>')
    session_id = session.id
    results = []

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(viewport={'width': 1440, 'height': 900}).new_page()
        try:
            # 登录（选择器与 1.7.1 E2E 实证一致）
            page.goto(f'{FRONTEND_BASE}/login', wait_until='networkidle')
            page.fill('input[type="text"], input[placeholder*="账号"], input[placeholder*="用户"]', 'testuser')
            page.fill('input[type="password"]', 'Test@123456')
            page.click('button:has-text("登录"), button:has-text("登 录")')
            page.wait_for_url('**/portal', timeout=15000)

            # 直达录制会话页
            page.goto(f'{FRONTEND_BASE}/ui-auto/projects/{project.id}/record-sessions/{session_id}',
                      wait_until='networkidle')
            page.wait_for_selector('text=会话名称', timeout=10000)
            body = page.locator('body').inner_text()

            results.append(check('会话信息显示（名称/环境/已停止）',
                                 'E2E 会话' in body and 'https://example.com' in body and '已停止' in body))
            results.append(check('步骤列表显示（打开URL/点击/#submit）',
                                 '打开URL' in body and '点击' in body and '#submit' in body))
            results.append(check('已停止会话不显示「停止录制」按钮',
                                 page.locator('button:has-text("停止录制")').count() == 0))

            page.locator('button:has-text("编辑")').first.click()
            page.wait_for_selector('.el-overlay-dialog[aria-label="编辑步骤"]', timeout=5000)
            results.append(check('编辑对话框可打开', True))

            shot = os.path.join(os.path.dirname(__file__), 'record_session_view.png')
            page.screenshot(path=shot)
            print(f'📸 截图: {shot}')
        except Exception as e:
            results.append(check(f'异常: {e}', False))
        finally:
            browser.close()
            RecordSession.objects.filter(id=session_id).delete()

    if all(results):
        print('\n🎉 E2E 验收全部通过')
        return 0
    print('\n❌ 存在失败项')
    return 1


if __name__ == '__main__':
    sys.exit(main())
