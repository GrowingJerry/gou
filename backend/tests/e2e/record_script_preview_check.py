# -*- coding: utf-8 -*-
"""脚本生成与回填 E2E 验收（v1.1 模块一 1.8）。

前置：后端 runserver(127.0.0.1:8000) + 前端 vite(localhost:5173) 已启动，
测试用户 testuser/Test@123456 存在且至少一个项目存在。

运行：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/record_script_preview_check.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')
os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')  # Playwright 上下文内 ORM 清理

import django

django.setup()

from django.contrib.auth.models import User  # noqa: E402

from apps.core.models import Project  # noqa: E402
from apps.ui_auto.models import Element, RecordSession, RecordStep, TestCase  # noqa: E402

FRONTEND_BASE = 'http://localhost:5173'


def check(name, ok):
    print(f"{'✅' if ok else '❌'} {name}")
    return ok


def main():
    user = User.objects.get(username='testuser')
    project = Project.objects.first()

    # 元素库 + 会话（含名称类 input 步骤验唯一化）+ 目标用例
    el = Element.objects.create(
        project=project, name='e2e_submit_btn', page='form',
        method='css selector', value='#e2e_submit',
        tag_html='<button id="e2e_submit">提交</button>', created_by=user)
    session = RecordSession.objects.create(
        project=project, name='E2E 脚本预览会话', host='https://example.com',
        status='stopped', created_by=user)
    RecordStep.objects.create(session=session, seq=1, action='open', value='https://example.com')
    RecordStep.objects.create(session=session, seq=2, action='click',
                              method='css selector', value='#e2e_submit',
                              element=el, tag_html='<button id="e2e_submit">提交</button>')
    RecordStep.objects.create(session=session, seq=3, action='input',
                              method='css selector', value='#project_name',
                              input_value='测试项目',
                              tag_html='<input id="project_name" name="name"/>')
    target_case = TestCase.objects.create(project=project, name='E2E 目标用例', created_by=user)
    ids = (session.id, el.id, target_case.id)
    results = []

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(viewport={'width': 1600, 'height': 1000}).new_page()
        try:
            page.goto(f'{FRONTEND_BASE}/login', wait_until='networkidle')
            page.fill('input[type="text"], input[placeholder*="账号"], input[placeholder*="用户"]', 'testuser')
            page.fill('input[type="password"]', 'Test@123456')
            page.click('button:has-text("登录"), button:has-text("登 录")')
            page.wait_for_url('**/portal', timeout=15000)

            page.goto(f'{FRONTEND_BASE}/ui-auto/projects/{project.id}/record-sessions/{session.id}',
                      wait_until='networkidle')
            page.wait_for_selector('text=会话名称', timeout=10000)

            # 生成脚本 → 对话框
            page.locator('button:has-text("生成脚本")').click()
            page.wait_for_selector('.el-overlay-dialog[aria-label="生成脚本预览"]', timeout=8000)
            results.append(check('脚本预览对话框已打开', True))

            page.wait_for_timeout(2000)  # 等 generate 完成
            script_text = page.locator('.script-editor textarea').input_value()
            results.append(check('脚本符合契约（def run(page, client=None）',
                                 'def run(page, client=None' in script_text))
            results.append(check('元素库调用生成（tool_get_object）', 'tool_get_object' in script_text))
            results.append(check('数据唯一化生效（__unique_suffix）', '__unique_suffix' in script_text))
            shot = os.path.join(os.path.dirname(__file__), 'record_script_preview.png')
            page.screenshot(path=shot)
            print(f'📸 截图: {shot}')

            # 选择目标用例（filterable 输入 + 点击下拉项）
            page.locator('.el-dialog .el-select__wrapper').click()
            page.wait_for_timeout(600)
            page.locator('.el-select-dropdown__item', has_text='E2E 目标用例').first.click()
            page.wait_for_timeout(500)
            results.append(check('目标用例已选择',
                                 'E2E 目标用例' in page.locator('.el-dialog').inner_text()))

            # 确认回填
            page.locator('.el-dialog__footer button:has-text("确认回填")').click()
            page.wait_for_timeout(2000)
            target_case.refresh_from_db()
            results.append(check(f'用例 script_name = {target_case.script_name}',
                                 target_case.script_name.startswith('recorded_')))
            session.refresh_from_db()
            results.append(check(f'会话状态 = {session.status}', session.status == 'generated'))
        except Exception as e:
            results.append(check(f'异常: {e}', False))
        finally:
            browser.close()
            RecordSession.objects.filter(id=ids[0]).delete()
            Element.objects.filter(id=ids[1]).delete()
            TestCase.objects.filter(id=ids[2]).delete()

    if all(results):
        print('\n🎉 E2E 验收全部通过')
        return 0
    print('\n❌ 存在失败项')
    return 1


if __name__ == '__main__':
    sys.exit(main())
