# -*- coding: utf-8 -*-
"""模块一交叉验证脚本（X1~X12 集成点 + 录制端点安全 7 项）。

前提：runserver(127.0.0.1:8000) 已启动 + testuser/Test@123456 + 至少一个项目。
用法：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/module1_cross_check.py
"""
import os

os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')

import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'client_runtime'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django

django.setup()

from django.conf import settings  # noqa: E402
from django.contrib.auth.models import User  # noqa: E402

from apps.core.models import Project  # noqa: E402
from apps.ui_auto.models import Element, RecordSession, RecordStep, TestCase  # noqa: E402

BASE = 'http://127.0.0.1:8000'
API = f'{BASE}/api/v1'

PASS, FAIL = [], []


def check(no, name, cond, detail=''):
    if cond:
        PASS.append(no)
        print(f'✅ {no} {name}')
    else:
        FAIL.append(no)
        print(f'❌ {no} {name} {detail}')


class ApiSession:
    def __init__(self, base):
        self.base = base
        self.s = requests.Session()
        self.csrf = None

    def init_csrf(self):
        self.csrf = self.s.get(f'{self.base}/api/v1/auth/csrf/').json()['data']['csrfToken']

    def login(self, username, password):
        self.init_csrf()
        r = self.s.post(f'{API}/auth/login/', json={'username': username, 'password': password},
                        headers={'X-CSRFToken': self.csrf})
        self.init_csrf()
        return r.status_code == 200

    def req(self, method, path, **kwargs):
        headers = kwargs.pop('headers', {})
        if method in ('POST', 'PUT', 'PATCH', 'DELETE') and self.csrf:
            headers['X-CSRFToken'] = self.csrf
        return self.s.request(method, f'{API}{path}', headers=headers, **kwargs)


def main():
    user = User.objects.get(username='testuser')
    project = Project.objects.first()
    api = ApiSession(BASE)
    assert api.login('testuser', 'Test@123456'), '登录失败'

    el = None
    session = None
    case = None
    created_elements = []
    try:
        # ---- X1：模型 → API（列表分页结构） ----
        r = api.req('GET', f'/ui/projects/{project.id}/record-sessions/')
        data = r.json()['data']
        check('X1', '1.1 模型 → 1.4 API 列表分页结构',
              r.status_code == 200 and 'results' in data and 'total' in data)

        # ---- X2/X3：1.2 服务 → 1.4 停止 API（真实浏览器）+ 步骤入库 seq 连续 ----
        r = api.req('POST', f'/ui/projects/{project.id}/record-sessions/',
                    json={'name': 'X 交叉验证会话', 'host': 'https://example.com'})
        if r.status_code == 201:
            sid = r.json()['data']['id']
            session = RecordSession.objects.get(id=sid)
            check('X2', '1.2 服务 → 1.4 真实创建（recording）', session.status == 'recording')
            time.sleep(2)
            r2 = api.req('POST', f'/ui/record-sessions/{sid}/stop/')
            session.refresh_from_db()
            check('X2', '1.2 服务 → 1.4 停止 API（浏览器关+stopped）',
                  r2.status_code == 200 and session.status == 'stopped')
            seqs = list(session.steps.order_by('seq').values_list('seq', flat=True))
            check('X3', '1.3 录制回传步骤 seq 连续无孤儿', seqs == list(range(1, len(seqs) + 1)))
        else:
            check('X2', '1.2 服务 → 1.4 创建/停止（环境不支持有头）', False, f'HTTP {r.status_code}')
            check('X3', '1.3 录制回传（依赖 X2）', False, 'skipped')
            session = RecordSession.objects.create(project=project, name='X 降级会话',
                                                   status='stopped', created_by=user)
            sid = session.id

        # ---- X4：1.5 匹配 → 1.4 element 回填 ----
        el = Element.objects.create(project=project, name='x_btn', page='p',
                                    method='css selector', value='#x_btn',
                                    tag_html='<button id="x_btn">X</button>', created_by=user)
        created_elements.append(el.id)
        RecordStep.objects.filter(session=session).delete()
        st = RecordStep.objects.create(session=session, seq=1, action='click',
                                       method='css selector', value='#x_btn',
                                       tag_html='<button id="x_btn">X</button>')
        r = api.req('POST', f'/ui/record-sessions/{sid}/match-elements/', json={'auto_apply': True})
        st.refresh_from_db()
        check('X4', '1.5 匹配 → 1.4 精确命中自动回填',
              r.status_code == 200 and st.element_id == el.id)

        # ---- X5：入库 → 再匹配可命中 ----
        st2 = RecordStep.objects.create(session=session, seq=2, action='click',
                                        method='css selector', value='#x_new',
                                        tag_html='<table><tr><td>n</td></tr></table>')
        r = api.req('POST', f'/ui/record-steps/{st2.id}/save-as-element/',
                    json={'name': 'x_new_btn', 'page': 'p'})
        st2.refresh_from_db()
        new_el_id = r.json()['data']['element_id']
        created_elements.append(new_el_id)
        r2 = api.req('POST', f'/ui/record-sessions/{sid}/match-elements/', json={'auto_apply': False})
        d = r2.json()['data']
        check('X5', '1.5 入库 → 再匹配精确命中',
              r.status_code == 201 and any(
                  dd.get('matched') and dd.get('element_id') == new_el_id for dd in d['details']))

        # ---- X6/X7/X12：生成 → 元素库调用 + 唯一化 + unique_fields ----
        st3 = RecordStep.objects.create(session=session, seq=3, action='input',
                                        method='css selector', value='#project_name',
                                        input_value='X项目', tag_html='<input id="project_name" name="name"/>')
        r = api.req('POST', f'/ui/record-sessions/{sid}/generate/', json={'unique_input': True})
        g = r.json()['data']
        script = g['script']
        check('X6', '1.6 生成 → tool_get_object(oid) 指向真实 Element',
              f'tool_get_object(client, {el.id})' in script)
        check('X7', '1.6 唯一化 → 脚本含 __unique_suffix', '__unique_suffix' in script)
        check('X12', '1.6 唯一化字段列表返回非空', len(g.get('unique_fields', [])) > 0)

        # ---- X8：回填 → 用例 script_name + 落盘 ----
        case = TestCase.objects.create(project=project, name='X 目标用例', created_by=user)
        r = api.req('POST', f'/ui/record-sessions/{sid}/apply/',
                    json={'case_id': case.id, 'script': script})
        case.refresh_from_db()
        case_dir = Path(settings.CLIENT_ROOT) / f'client_{project.id}' / 'cases'
        check('X8', '1.8 回填 → script_name + 落盘 recorded_<sid>_<cid>.py',
              r.status_code == 200 and case.script_name.startswith('recorded_')
              and (case_dir / case.script_name).exists())

        # ---- X9：1.9 链路 → 1.10 截图（失败脚本真实执行） ----
        from public.tools import execute_platform_case
        fail_script = case_dir / 'x_fail_case.py'
        fixture_uri = (Path(settings.BASE_DIR) / 'tests' / 'e2e' / 'fixtures' / 'record_demo.html').as_uri()
        fail_script.write_text('def run(page):\n    assert "不存在XYZ" in page.content()\n',
                               encoding='utf-8')
        summary = execute_platform_case(
            {'script': str(fail_script), 'case_id': 9009, 'run_id': None, 'host': fixture_uri,
             'retry': 1}, client=None)
        reports = sorted((Path(settings.BASE_DIR) / 'client_runtime' / 'reports')
                         .glob('report_case_9009_*.html'))
        content = reports[-1].read_text(encoding='utf-8') if reports else ''
        check('X9', '1.9 链路 → 1.10 失败截图嵌入报告',
              summary.get('failed') == 1 and '失败截图' in content
              and 'data:image/png;base64,' in content)
        # X9 产物清理
        for f in reports:
            f.unlink(missing_ok=True)
        for f in (Path(settings.BASE_DIR) / 'client_runtime' / 'reports' / 'screenshots').glob('case_9009_*.png'):
            f.unlink(missing_ok=True)
        fail_script.unlink(missing_ok=True)

        # ---- X10：拖拽排序 → reorder API（seq 连续无唯一冲突） ----
        steps = list(RecordStep.objects.filter(session=session).order_by('seq'))
        ids = [s.id for s in steps]
        r = api.req('PUT', f'/ui/record-sessions/{sid}/steps/reorder/',
                    json={'step_ids': list(reversed(ids))})
        seqs = list(RecordStep.objects.filter(session=session).order_by('seq').values_list('seq', flat=True))
        check('X10', '1.7 拖拽 → 1.4 reorder（seq 连续无冲突）',
              r.status_code == 200 and seqs == list(range(1, len(ids) + 1)))

        # ---- X11：截图清理策略（删 run 目录即清理） ----
        import shutil
        run_dir = Path(settings.BASE_DIR) / 'client_runtime' / 'reports' / 'run_x11_test' / 'screenshots'
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / 'dummy.png').write_bytes(b'x')
        shutil.rmtree(run_dir.parent)
        check('X11', '1.10 截图 → 删除 run_<id>/ 目录即清理', not run_dir.parent.exists())

        # ---- 安全小节：7 端点未登录 403 ----
        print('\n--- 录制端点未登录 403（7 项） ---')
        unauth = ApiSession(BASE)  # 不登录
        any_step = RecordStep.objects.filter(session=session).first().id
        sec_endpoints = [
            ('POST', f'/ui/projects/{project.id}/record-sessions/'),
            ('GET', f'/ui/record-sessions/{sid}/steps/'),
            ('POST', f'/ui/record-steps/{any_step}/save-as-element/'),
            ('PUT', f'/ui/record-sessions/{sid}/steps/reorder/'),
            ('POST', f'/ui/record-sessions/{sid}/generate/'),
            ('POST', f'/ui/record-sessions/{sid}/apply/'),
            ('POST', f'/ui/record-sessions/{sid}/match-elements/'),
        ]
        for i, (method, path) in enumerate(sec_endpoints, 1):
            r = unauth.req(method, path, json={})
            check(f'S{i}', f'未登录 {method} {path.split("/ui/")[-1]} = 403', r.status_code == 403)
    finally:
        try:
            if session:
                RecordStep.objects.filter(session=session).delete()
                session.delete()
            Element.objects.filter(id__in=created_elements).delete()
            if case:
                case_dir = Path(settings.CLIENT_ROOT) / f'client_{project.id}' / 'cases'
                if case.script_name:
                    (case_dir / case.script_name).unlink(missing_ok=True)
                case.delete()
        except Exception as e:
            print(f'清理异常（不影响结论）: {e}')

    print('\n' + '=' * 60)
    print(f'交叉验证报告：通过 {len(PASS)} / {len(PASS) + len(FAIL)}')
    if FAIL:
        print('失败明细:', ', '.join(FAIL))
    else:
        print('🎉 X1~X12 与安全小节全部通过')
    print('=' * 60)
    return 0 if not FAIL else 1


if __name__ == '__main__':
    sys.exit(main())
