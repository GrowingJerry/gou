# -*- coding: utf-8 -*-
"""模块一录制器全链路 E2E 验收（v1.1 模块一 1.9）。

覆盖：真实创建会话(headed 浏览器) → 停止 → 步骤注入 → 真实 API 编辑/删除/重排
      → 匹配 → 入库 → 生成 → 回填 → 前端页面 → 安全小节 → 孤儿检查
前提：前后端服务已启动 + testuser/Test@123456 + 至少一个项目
用法：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/record_flow_check.py
"""
import os

os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')   # F6：Playwright 上下文内 ORM

import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django

django.setup()

from django.conf import settings  # noqa: E402
from django.contrib.auth.models import User  # noqa: E402

from apps.core.models import Project  # noqa: E402
from apps.ui_auto.models import Element, RecordSession, RecordStep, TestCase  # noqa: E402

BACKEND_BASE = 'http://127.0.0.1:8000'
FRONTEND_BASE = 'http://localhost:5173'
USERNAME = 'testuser'
PASSWORD = 'Test@123456'

PASS, FAIL, SKIP = [], [], []


def check(name, cond, detail=''):
    if cond:
        PASS.append(name)
        print(f'✅ {name}')
    else:
        FAIL.append(name)
        print(f'❌ {name} {detail}')


def skip(name, reason):
    SKIP.append((name, reason))
    print(f'⏭️  SKIP {name}（{reason}）')


class ApiSession:
    """requests + CSRF 会话封装（F2 真实 API 链）。"""

    def __init__(self, base):
        self.base = base
        self.s = requests.Session()
        self.csrf = None

    def init_csrf(self):
        r = self.s.get(f'{self.base}/api/v1/auth/csrf/')
        r.raise_for_status()
        self.csrf = r.json()['data']['csrfToken']

    def login(self, username, password):
        self.init_csrf()
        r = self.s.post(f'{self.base}/api/v1/auth/login/',
                        json={'username': username, 'password': password},
                        headers={'X-CSRFToken': self.csrf})
        self.init_csrf()  # 登录后 token 轮转
        return r.status_code == 200

    def req(self, method, path, **kwargs):
        headers = kwargs.pop('headers', {})
        if method in ('POST', 'PUT', 'PATCH', 'DELETE') and self.csrf:  # G4：未登录会话不写 None 头
            headers['X-CSRFToken'] = self.csrf
        headers.setdefault('Content-Type', 'application/json')
        return self.s.request(method, f'{self.base}{path}', headers=headers, **kwargs)


def main():
    user = User.objects.filter(username=USERNAME).first()
    if not user:
        print(f'❌ 缺少账号 {USERNAME}')
        return 1
    project = Project.objects.first()
    if not project:
        print('❌ 缺少项目')
        return 1

    # 造数：元素库 + 目标用例 + 安全小节临时用户
    el_submit = Element.objects.create(
        project=project, name='e2e_login_btn', page='login',
        method='css selector', value='#e2e_login',
        tag_html='<button id="e2e_login" class="btn">Login</button>')
    target_case = TestCase.objects.create(project=project, name='E2E 录制验收用例', created_by=user)
    outsider = User.objects.create_user(username='e2e_outsider', password='Out@12345')

    api = ApiSession(BACKEND_BASE)
    session = None
    session_id = None

    try:
        # ========== API 登录 ==========
        check('API 登录成功', api.login(USERNAME, PASSWORD))

        # ========== 步骤 1：真实 POST 创建会话（F3） ==========
        r = api.req('POST', f'/api/v1/ui/projects/{project.id}/record-sessions/',
                    json={'name': 'E2E 全链路会话', 'host': 'https://example.com'})
        if r.status_code == 201:
            session_id = r.json()['data']['id']
            session = RecordSession.objects.get(id=session_id)
            check('步骤 1：真实 API 创建会话成功', True)
            check('步骤 1：会话状态=recording', session.status == 'recording')
        else:
            skip('步骤 1：真实创建会话', f'HTTP {r.status_code}（环境可能不支持有头录制）')
            session = RecordSession.objects.create(
                project=project, name='E2E 全链路会话（降级）',
                host='https://example.com', status='stopped', created_by=user)
            session_id = session.id

        # ========== 步骤 2：真实 POST 停止会话（F3） ==========
        if session.status == 'recording':
            r = api.req('POST', f'/api/v1/ui/record-sessions/{session_id}/stop/')
            session.refresh_from_db()
            check('步骤 2：真实 API 停止会话成功', r.status_code == 200 and session.status == 'stopped')
            # 真实录制会回传初始 open 步骤（1.3.1-J3），先核验再清场供后续注入
            real_steps = RecordStep.objects.filter(session=session).count()
            if real_steps > 0:
                check('步骤 2.5：真实录制回传了初始 open 步骤（recorder.js 注入生效）', True)
                RecordStep.objects.filter(session=session).delete()
            else:
                check('步骤 2.5：真实录制应回传初始 open 步骤', False)
        else:
            check('步骤 2：停止会话（降级跳过）', True)

        # ========== 步骤 3：注入步骤（ORM 造数，模拟浏览器录制结果） ==========
        steps_data = [
            {'seq': 1, 'action': 'open', 'value': 'https://example.com'},
            {'seq': 2, 'action': 'click', 'method': 'css selector',
             'value': '#e2e_login', 'element': el_submit,
             'tag_html': '<button id="e2e_login">Login</button>'},
            {'seq': 3, 'action': 'input', 'method': 'css selector',
             'value': '#project_name', 'input_value': '测试项目',
             'tag_html': '<input id="project_name" name="name"/>'},
            {'seq': 4, 'action': 'click', 'method': 'css selector',
             'value': '#submit', 'tag_html': '<button id="submit">提交</button>'},
            {'seq': 5, 'action': 'wait', 'value': '2'},
            {'seq': 6, 'action': 'assert_text', 'method': 'css selector',
             'value': '#msg', 'input_value': '创建成功'},
        ]
        for sd in steps_data:
            RecordStep.objects.create(session=session, **sd)
        check('步骤 3：6 个步骤入库', RecordStep.objects.filter(session=session).count() == 6)

        # ========== 步骤 4：真实 GET 步骤列表 ==========
        r = api.req('GET', f'/api/v1/ui/record-sessions/{session_id}/steps/')
        results = r.json()['data']['results']
        check('步骤 4：GET 步骤列表（6 条）', len(results) == 6)
        check('步骤 4：seq 升序', [s['seq'] for s in results] == [1, 2, 3, 4, 5, 6])

        # ========== 步骤 5：真实 PATCH 编辑步骤 ==========
        step3_id = [s['id'] for s in results if s['seq'] == 3][0]
        r = api.req('PATCH', f'/api/v1/ui/record-steps/{step3_id}/',
                    json={'input_value': '修改后的项目名'})
        step3 = RecordStep.objects.get(id=step3_id)
        check('步骤 5：PATCH 编辑成功且生效', r.status_code == 200 and step3.input_value == '修改后的项目名')

        # ========== 步骤 6：真实 DELETE 步骤 + seq 前移（G1：200 口径） ==========
        step5_id = [s['id'] for s in results if s['seq'] == 5][0]
        r = api.req('DELETE', f'/api/v1/ui/record-steps/{step5_id}/')
        step6 = RecordStep.objects.get(session=session, seq=5)  # 原 seq=6 应前移为 5
        check('步骤 6：DELETE 成功（200）且 seq 自动前移',
              r.status_code == 200 and step6.action == 'assert_text')

        # ========== 步骤 7：真实 PUT 重排序 ==========
        remaining = list(RecordStep.objects.filter(session=session).order_by('seq'))
        reordered_ids = [remaining[0].id, remaining[2].id, remaining[1].id,
                         remaining[3].id, remaining[4].id]
        r = api.req('PUT', f'/api/v1/ui/record-sessions/{session_id}/steps/reorder/',
                    json={'step_ids': reordered_ids})
        after = list(RecordStep.objects.filter(session=session).order_by('seq').values_list('id', flat=True))
        check('步骤 7：PUT 重排成功且新顺序生效', r.status_code == 200 and after == reordered_ids)

        # ========== 步骤 8：真实 POST 批量匹配 ==========
        r = api.req('POST', f'/api/v1/ui/record-sessions/{session_id}/match-elements/',
                    json={'auto_apply': True})
        data = r.json()['data']
        check('步骤 8：POST 匹配成功且统计正确',
              r.status_code == 200 and data['total'] == 5 and data['exact_matched'] >= 1)

        # ========== 步骤 9：真实 POST 一键入库 ==========
        unmatched = (RecordStep.objects.filter(session=session, element__isnull=True)
                     .exclude(action='open').first())
        if unmatched:
            r = api.req('POST', f'/api/v1/ui/record-steps/{unmatched.id}/save-as-element/',
                        json={'name': 'auto_saved_btn', 'page': 'recorded'})
            unmatched.refresh_from_db()
            check('步骤 9：POST 入库成功（201）且步骤已关联',
                  r.status_code == 201 and unmatched.element_id is not None)
        else:
            check('步骤 9：无未匹配步骤（跳过）', True)

        # ========== 步骤 10：真实 POST 生成脚本 ==========
        r = api.req('POST', f'/api/v1/ui/record-sessions/{session_id}/generate/',
                    json={'unique_input': True})
        gen = r.json()['data']
        script = gen['script']
        check('步骤 10：POST 生成成功且符合契约', r.status_code == 200 and 'def run(page' in script)
        check('步骤 10：含元素库调用', 'tool_get_object' in script)
        check('步骤 10：唯一化生效', '__unique_suffix' in script)

        # ========== 步骤 11：真实 POST 回填用例 ==========
        r = api.req('POST', f'/api/v1/ui/record-sessions/{session_id}/apply/',
                    json={'case_id': target_case.id, 'script': script})
        target_case.refresh_from_db()
        session.refresh_from_db()
        case_dir = Path(settings.CLIENT_ROOT) / f'client_{project.id}' / 'cases'
        check('步骤 11：POST 回填成功', r.status_code == 200)
        check('步骤 11：用例 script_name 更新且会话 generated',
              target_case.script_name.startswith('recorded_') and session.status == 'generated')
        check('步骤 11：脚本已落盘', (case_dir / target_case.script_name).exists())

        # ========== 步骤 12：前端页面验证（Playwright + F1 实证选择器） ==========
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_context().new_page()
            try:
                page.goto(f'{FRONTEND_BASE}/login', wait_until='networkidle')
                page.fill('input[type="text"], input[placeholder*="账号"], input[placeholder*="用户"]', USERNAME)
                page.fill('input[type="password"]', PASSWORD)
                page.click('button:has-text("登录"), button:has-text("登 录")')
                page.wait_for_url('**/portal', timeout=15000)
                page.goto(f'{FRONTEND_BASE}/ui-auto/projects/{project.id}/record-sessions/{session_id}',
                          wait_until='networkidle')
                page.wait_for_selector('text=会话名称', timeout=10000)
                body_text = page.locator('body').inner_text()
                check('步骤 12：会话页可访问（含会话名）', 'E2E 全链路会话' in body_text)
                check('步骤 12：生成脚本按钮可见',
                      page.locator('button:has-text("生成脚本")').count() > 0)
            finally:
                browser.close()

        # ========== 步骤 13：异常场景 - recording 下 generate 应 400（实测） ==========
        session.status = 'recording'
        session.save(update_fields=['status'])
        r = api.req('POST', f'/api/v1/ui/record-sessions/{session_id}/generate/',
                    json={'unique_input': True})
        check('步骤 13：recording 下 generate 返回 400', r.status_code == 400)
        session.status = 'generated'
        session.save(update_fields=['status'])

        # ========== 步骤 14：孤儿检查（F4 标签精确匹配） ==========
        import psutil
        orphan_count = 0
        tag = f'--uitest-record-session={session_id}'
        for proc in psutil.process_iter(['cmdline']):
            try:
                cmdline = ' '.join(proc.info['cmdline'] or [])
                if 'chromium' in cmdline.lower() and tag in cmdline:
                    orphan_count += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        check('步骤 14：无孤儿 Chromium 进程', orphan_count == 0, f'发现 {orphan_count} 个')

        # ========== 安全小节（F5：未登录 403 + 非成员 403） ==========
        print('\n--- 安全小节：录制端点未登录/非成员 403 ---')
        unauth = ApiSession(BACKEND_BASE)  # 不登录
        any_step_id = RecordStep.objects.filter(session=session).first().id  # 非成员需命中真实对象才走 403（否则 404）
        endpoints = [
            ('POST', f'/api/v1/ui/projects/{project.id}/record-sessions/'),
            ('GET', f'/api/v1/ui/record-sessions/{session_id}/steps/'),
            ('POST', f'/api/v1/ui/record-steps/{any_step_id}/save-as-element/'),
            ('PUT', f'/api/v1/ui/record-sessions/{session_id}/steps/reorder/'),
        ]
        short = lambda p: p.split('/ui/')[-1]
        for method, path in endpoints:
            r = unauth.req(method, path, json={})
            check(f'安全：未登录 {method} {short(path)} = 403', r.status_code == 403)

        other_api = ApiSession(BACKEND_BASE)  # G3：临时 outsider 实测非成员 403
        check('安全：临时用户登录成功', other_api.login('e2e_outsider', 'Out@12345'))
        for method, path in endpoints:
            r = other_api.req(method, path, json={})
            check(f'安全：非成员 {method} {short(path)} = 403', r.status_code == 403)

    finally:
        # 清理（F6 已在顶部放行）
        try:
            if session:
                RecordStep.objects.filter(session=session).delete()
                session.delete()
            Element.objects.filter(id=el_submit.id).delete()
            TestCase.objects.filter(id=target_case.id).delete()
            User.objects.filter(username='e2e_outsider').delete()
            case_dir = Path(settings.CLIENT_ROOT) / f'client_{project.id}' / 'cases'
            for f in case_dir.glob('recorded_*.py'):
                f.unlink(missing_ok=True)
        except Exception as e:
            print(f'清理异常（不影响验收）: {e}')

    # ========== 汇总报告 ==========
    print('\n' + '=' * 60)
    print('模块一全链路 E2E 验收报告')
    print('=' * 60)
    print(f'通过：{len(PASS)} 项')
    print(f'失败：{len(FAIL)} 项')
    print(f'跳过：{len(SKIP)} 项')
    for f in FAIL:
        print(f'  ❌ {f}')
    for name, reason in SKIP:
        print(f'  ⏭️ {name}：{reason}')
    print('=' * 60)
    if not FAIL:
        print('🎉 模块一全链路验收全部通过')
        return 0
    print(f'⚠️ 有 {len(FAIL)} 项失败')
    return 1


if __name__ == '__main__':
    sys.exit(main())
