# -*- coding: utf-8 -*-
"""AI 录制端到端 E2E 验收（模块二 2.4.3）。

全链路：登录 → 造录制会话 → 提交 AI 生成任务 → 轮询 → AST 校验 → 回填用例 → 执行

前置：
  1. 后端服务：python manage.py runserver
  2. qcluster：python manage.py qcluster（另开终端）
  3. 本地 Ollama 运行中（无则 SKIP）
  4. testuser/Test@123456 + 至少一个项目

用法：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/ai_record_check.py
"""
import os

os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')

import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django

django.setup()

import requests  # noqa: E402
from django.conf import settings  # noqa: E402
from django.contrib.auth.models import User  # noqa: E402

from apps.core.models import Project  # noqa: E402
from apps.ui_auto.models import (  # noqa: E402
    Element, RecordSession, RecordStep, TestCase, TestReport,
)
from apps.core.ai_service.models import AIGenerationTask, AIProviderConfig  # noqa: E402
from apps.core.ai_service.providers.ollama import OllamaProvider  # noqa: E402

BACKEND_BASE = 'http://127.0.0.1:8000'
USERNAME = 'testuser'
PASSWORD = os.environ.get('E2E_PASSWORD', 'Test@123456')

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
    """requests + CSRF 会话封装。"""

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
        if method in ('POST', 'PUT', 'PATCH', 'DELETE') and self.csrf:
            headers['X-CSRFToken'] = self.csrf
        headers.setdefault('Content-Type', 'application/json')
        return self.s.request(method, f'{self.base}{path}', headers=headers, **kwargs)


def main():
    print('=' * 60)
    print('AI 录制端到端 E2E 验收（2.4.3）')
    print('=' * 60)

    # ========== 前置检查 ==========
    available, reason = OllamaProvider.is_available()
    if not available:
        print(f'⏭️  SKIP 全部：{reason}')
        print('（请先启动 Ollama：ollama serve）')
        return 0
    print('✅ Ollama 服务可达')

    user = User.objects.filter(username=USERNAME).first()
    if not user:
        print(f'❌ 缺少账号 {USERNAME}')
        return 1
    project = Project.objects.first()
    if not project:
        print('❌ 缺少项目')
        return 1
    print(f'✅ 测试数据就绪（项目: {project.name}）')

    # ========== 造数 ==========
    el_input = Element.objects.create(
        project=project, name='e2e_ai_input', page='login',
        method='css selector', value='#e2e_ai_input',
        tag_html='<input id="e2e_ai_input" name="title"/>',
    )
    el_submit = Element.objects.create(
        project=project, name='e2e_ai_submit', page='login',
        method='css selector', value='#e2e_ai_submit',
        tag_html='<button id="e2e_ai_submit">提交</button>',
    )
    target_case = TestCase.objects.create(
        project=project, name='E2E AI 生成用例', created_by=user,
    )
    session = RecordSession.objects.create(
        project=project, name='E2E AI 录制会话',
        host='https://example.com', status='stopped', created_by=user,
    )
    steps_data = [
        {'seq': 1, 'action': 'open', 'value': 'https://example.com'},
        {'seq': 2, 'action': 'input', 'method': 'css selector',
         'value': '#e2e_ai_input', 'input_value': 'E2E 测试项目',
         'element': el_input, 'tag_html': '<input id="e2e_ai_input"/>'},
        {'seq': 3, 'action': 'click', 'method': 'css selector',
         'value': '#e2e_ai_submit', 'element': el_submit,
         'tag_html': '<button id="e2e_ai_submit">提交</button>'},
        {'seq': 4, 'action': 'wait', 'value': '1'},
        {'seq': 5, 'action': 'assert_text', 'method': 'css selector',
         'value': 'body', 'input_value': 'Example'},
    ]
    for sd in steps_data:
        RecordStep.objects.create(session=session, **sd)
    print(f'✅ 造数完成：会话 {session.id}，步骤 {len(steps_data)} 个')

    api = ApiSession(BACKEND_BASE)
    if not api.login(USERNAME, PASSWORD):
        print('❌ 登录失败')
        return 1
    print('✅ 登录成功')

    task_id = None
    run_id = None
    final_status = None
    data = {}

    try:
        # ========== 步骤 1：查询 Provider 配置 ==========
        r = api.req('GET', '/api/v1/core/ai/providers/')
        check('步骤 1：Provider 列表可访问', r.status_code == 200)
        providers = r.json()['data']['providers']
        current = r.json()['data']['current']
        check('步骤 1：ollama 可用', any(
            p['name'] == 'ollama' and p['available'] for p in providers))
        check('步骤 1：当前配置为 ollama', current['current_provider'] == 'ollama')
        check('步骤 1：模型名已配置', bool(current['model']))
        print(f'   当前 Provider: {current["current_provider"]}')
        print(f'   当前模型: {current["model"]}')

        # ========== 步骤 2：提交 AI 生成任务 ==========
        steps_json = list(
            session.steps.order_by('seq').values(
                'seq', 'action', 'method', 'value', 'input_value', 'element_id'))
        payload = {'steps': steps_json}
        r = api.req('POST', '/api/v1/core/ai/tasks/', json={
            'project_id': project.id,
            'input_payload': payload,
        })
        check('步骤 2：提交任务返回 202', r.status_code == 202,
              f'got {r.status_code} {r.text[:200]}')
        if r.status_code == 202:
            task_id = r.json()['data']['task_id']
            check('步骤 2：返回 task_id', task_id is not None)
            print(f'   任务 ID: {task_id}')

        # ========== 步骤 3：轮询任务状态 ==========
        if task_id:
            max_wait = 120  # 真实 LLM 可能较慢
            for i in range(max_wait):
                time.sleep(1)
                r = api.req('GET', f'/api/v1/core/ai/tasks/{task_id}/')
                data = r.json()['data']
                final_status = data['status']
                if i % 5 == 0:
                    print(f'   轮询 {i + 1}s: {final_status}')
                if final_status in ('success', 'failed', 'timeout'):
                    break

            check('步骤 3：任务到达终态',
                  final_status in ('success', 'failed', 'timeout'),
                  f'final={final_status}')
            check('步骤 3：任务成功', final_status == 'success',
                  f'final={final_status}, error={data.get("error", "")[:100]}')

        # ========== 步骤 4：验证生成的脚本 ==========
        if final_status == 'success':
            script = data['output_script']
            check('步骤 4：脚本非空', bool(script.strip()))
            check('步骤 4：含 run 函数', 'def run' in script)
            check('步骤 4：无代码围栏', '```' not in script)
            check('步骤 4：无禁止 import',
                  not any(x in script for x in ['import os', 'selenium', 'subprocess']))
            check('步骤 4：含元素库调用', 'tool_get_object' in script)
            try:
                compile(script, '<string>', 'exec')
                check('步骤 4：脚本语法编译通过', True)
            except SyntaxError as e:
                check('步骤 4：脚本语法编译通过', False, str(e))
            print('   --- 生成脚本前 300 字 ---')
            print('   ' + script[:300].replace('\n', '\n   '))
            print('   --- 生成脚本结束 ---')

        # ========== 步骤 5：回填到用例（模拟 2.5 前端流程） ==========
        if task_id and final_status == 'success':
            client_root = Path(getattr(settings, 'CLIENT_ROOT', 'clients'))
            case_dir = client_root / f'client_{project.id}' / 'cases'
            case_dir.mkdir(parents=True, exist_ok=True)
            script_name = f'ai_generated_{task_id}_{target_case.id}.py'
            script_path = case_dir / script_name
            script_path.write_text(data['output_script'], encoding='utf-8')
            target_case.script_name = script_name
            target_case.save(update_fields=['script_name'])
            check('步骤 5：脚本落盘', script_path.exists())
            check('步骤 5：用例 script_name 更新', target_case.script_name == script_name)

        # ========== 步骤 6：验证执行（可选，不强制通过） ==========
        # 生成的脚本可能因 LLM 输出与真实页面不符而断言失败，
        # 此步骤只验证执行链路可达，不强制要求 success
        if final_status == 'success':
            r = api.req('POST', f'/api/v1/ui/cases/{target_case.id}/run/',
                        json={'host': 'https://example.com'})
            check('步骤 6：执行接口可调用', r.status_code == 202,
                  f'got {r.status_code}')
            if r.status_code == 202:
                run_id = r.json()['data']['run_id']
                print(f'   运行 ID: {run_id}（执行结果不作为验收条件）')
                time.sleep(5)
                r = api.req('GET', f'/api/v1/ui/runs/{run_id}/')
                if r.status_code == 200:
                    run_status = r.json()['data']['status']
                    print(f'   运行状态: {run_status}（不强制要求 success）')

    finally:
        # ========== 清理 ==========
        try:
            if task_id:
                AIGenerationTask.objects.filter(id=task_id).delete()
            if run_id:
                TestReport.objects.filter(id=run_id).delete()
            RecordStep.objects.filter(session=session).delete()
            session.delete()
            el_input.delete()
            el_submit.delete()
            # 清理落盘脚本
            case_dir = (Path(getattr(settings, 'CLIENT_ROOT', 'clients'))
                        / f'client_{project.id}' / 'cases')
            for f in case_dir.glob('ai_generated_*.py'):
                try:
                    f.unlink()
                except Exception:
                    pass
            target_case.delete()
            print('\n🧹 清理完成')
        except Exception as e:
            print(f'清理异常（不影响验收）: {e}')

    # ========== 汇总 ==========
    print('\n' + '=' * 60)
    print('AI 录制端到端 E2E 验收报告')
    print('=' * 60)
    print(f'通过：{len(PASS)} 项')
    print(f'失败：{len(FAIL)} 项')
    print(f'跳过：{len(SKIP)} 项')
    if FAIL:
        print('\n失败明细：')
        for f in FAIL:
            print(f'  ❌ {f}')
    print('=' * 60)
    if not FAIL:
        print('🎉 AI 录制端到端验收通过')
        return 0
    print(f'⚠️  有 {len(FAIL)} 项失败')
    return 1


if __name__ == '__main__':
    sys.exit(main())
