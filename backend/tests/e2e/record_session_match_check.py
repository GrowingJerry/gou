# -*- coding: utf-8 -*-
"""录制会话页拖拽与匹配 E2E 验收（v1.1 模块一 1.7.3）。

前置：后端 runserver(127.0.0.1:8000) + 前端 vite(localhost:5173) 已启动，
测试用户 testuser/Test@123456 存在且至少一个项目存在。

运行：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/record_session_match_check.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')
os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')  # Playwright 上下文内 ORM 清理（1.2.1-B6）

import django

django.setup()

from django.contrib.auth.models import User  # noqa: E402

from apps.core.models import Project  # noqa: E402
from apps.ui_auto.models import Element, RecordSession, RecordStep  # noqa: E402

FRONTEND_BASE = 'http://localhost:5173'


def check(name, ok):
    print(f"{'✅' if ok else '❌'} {name}")
    return ok


def main():
    user = User.objects.get(username='testuser')
    project = Project.objects.first()

    # 元素库：可精确匹配的元素
    el = Element.objects.create(
        project=project, name='e2e_login_btn', page='login',
        method='css selector', value='#e2e_login',
        tag_html='<button id="e2e_login" class="btn">Login</button>', created_by=user)
    # 会话：3 步（open / 已关联 click / 未匹配 click）
    session = RecordSession.objects.create(
        project=project, name='E2E 匹配会话', host='https://example.com',
        status='stopped', created_by=user)
    s1 = RecordStep.objects.create(session=session, seq=1, action='open', value='https://example.com')
    s2 = RecordStep.objects.create(session=session, seq=2, action='click',
                                   method='css selector', value='#e2e_login',
                                   element=el, tag_html='<button id="e2e_login">Login</button>')
    s3 = RecordStep.objects.create(session=session, seq=3, action='click',
                                   method='css selector', value='#unknown_btn',
                                   tag_html='<table><tr><td>无关</td></tr></table>')
    session_id, el_id = session.id, el.id
    results = []

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(viewport={'width': 1440, 'height': 900}).new_page()
        try:
            page.goto(f'{FRONTEND_BASE}/login', wait_until='networkidle')
            page.fill('input[type="text"], input[placeholder*="账号"], input[placeholder*="用户"]', 'testuser')
            page.fill('input[type="password"]', 'Test@123456')
            page.click('button:has-text("登录"), button:has-text("登 录")')
            page.wait_for_url('**/portal', timeout=15000)

            page.goto(f'{FRONTEND_BASE}/ui-auto/projects/{project.id}/record-sessions/{session_id}',
                      wait_until='networkidle')
            page.wait_for_selector('text=会话名称', timeout=10000)

            results.append(check('拖拽手柄显示（≥3）', page.locator('.drag-handle').count() >= 3))
            results.append(check('批量匹配按钮存在',
                                 page.locator('button:has-text("批量匹配元素")').count() == 1))

            # 真实拖拽：把第 3 行拖到第 1 行位置 → 顺序持久化
            page.wait_for_timeout(500)
            bound = page.evaluate("document.querySelector('.list-card .el-table__body tbody')?.__sortableBound")
            print(f'[E2E] Sortable 绑定状态: {bound}')
            handles = page.locator('.drag-handle')
            src = handles.nth(2).bounding_box()
            dst = handles.nth(0).bounding_box()
            sx, sy = src['x'] + src['width'] / 2, src['y'] + src['height'] / 2
            dx, dy = dst['x'] + dst['width'] / 2, dst['y'] + dst['height'] / 2
            page.mouse.move(sx, sy)
            page.mouse.down()
            page.mouse.move(sx + 6, sy + 6, steps=3)  # 先小步移动触发 dragstart 阈值
            page.mouse.move(dx, dy, steps=15)
            page.wait_for_timeout(300)
            page.mouse.up()
            page.wait_for_timeout(2000)
            seqs = list(RecordStep.objects.filter(session_id=session_id).order_by('seq')
                        .values_list('action', 'seq'))
            reordered = seqs[0][0] == 'click'  # 原第 3 步（click #unknown_btn）应移到最前
            results.append(check(f'拖拽改序已持久化（DB 顺序={seqs}）', reordered))

            # 批量匹配
            page.locator('button:has-text("批量匹配元素")').click()
            page.wait_for_timeout(2500)
            body = page.locator('body').inner_text()
            results.append(check('批量匹配执行（toast 统计 + 匹配列刷新）', '匹配完成' in body or '精确' in body))
            shot = os.path.join(os.path.dirname(__file__), 'record_match.png')
            page.screenshot(path=shot)
            print(f'📸 截图: {shot}')

            # 未匹配行的「入库」按钮与对话框
            results.append(check('未匹配步骤显示「入库」按钮',
                                 page.locator('button:has-text("入库")').count() >= 1))
            page.locator('button:has-text("入库")').first.click()
            page.wait_for_selector('.el-overlay-dialog[aria-label="步骤入库为新元素"]', timeout=5000)
            results.append(check('入库对话框可打开', True))
        except Exception as e:
            results.append(check(f'异常: {e}', False))
        finally:
            browser.close()
            RecordSession.objects.filter(id=session_id).delete()
            Element.objects.filter(id=el_id).delete()

    if all(results):
        print('\n🎉 E2E 验收全部通过')
        return 0
    print('\n❌ 存在失败项')
    return 1


if __name__ == '__main__':
    sys.exit(main())
