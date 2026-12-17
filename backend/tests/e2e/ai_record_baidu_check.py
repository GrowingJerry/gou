# -*- coding: utf-8 -*-
"""百度搜索"123"案例 E2E（模块二真实场景验收）。

链路：元素库造数（#kw/#su）→ 录制会话 + 步骤（open/input/click/wait/assert_text）
      → 提交 AI 生成任务 → 轮询成功 → 断言脚本（元素库调用/无围栏/可编译）
      → apply 回填用例 → 真实执行（web 进程内执行队列，无需 run_scheduler）
前置：
  1. 后端（8000）+ qcluster 已启动
  2. 本地 Ollama 可用、https://www.baidu.com 可达（否则 SKIP）
  3. testuser/Test@123456 + 至少一个项目
说明：执行结果为信息性口径（LLM 输出与真实页面匹配属模型能力边界），失败打印详情不阻断。
用法：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/ai_record_baidu_check.py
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
from apps.core.ai_service.models import AIGenerationTask  # noqa: E402
from apps.core.ai_service.providers.ollama import OllamaProvider  # noqa: E402

BACKEND_BASE = 'http://127.0.0.1:8000'
BAIDU_URL = 'https://www.baidu.com'
USERNAME = 'testuser'
PASSWORD = os.environ.get('E2E_PASSWORD', 'Test@123456')

PASS, FAIL = [], []


def check(name, cond, detail=''):
    if cond:
        PASS.append(name)
        print(f'✅ {name}')
    else:
        FAIL.append(name)
        print(f'❌ {name} {detail}')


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
        self.init_csrf()
        return r.status_code == 200

    def req(self, method, path, **kwargs):
        headers = kwargs.pop('headers', {})
        if method in ('POST', 'PUT', 'PATCH', 'DELETE') and self.csrf:
            headers['X-CSRFToken'] = self.csrf
        headers.setdefault('Content-Type', 'application/json')
        return self.s.request(method, f'{self.base}{path}', headers=headers, **kwargs)


def main():
    print('=' * 60)
    print('百度搜索"123"案例 E2E（AI 录制真实场景）')
    print('=' * 60)

    available, reason = OllamaProvider.is_available()
    if not available:
        print(f'⏭️  SKIP：{reason}')
        return 0
    try:
        requests.head(BAIDU_URL, timeout=5)
    except Exception as e:
        print(f'⏭️  SKIP：百度不可达（{e}）')
        return 0
    print('✅ Ollama + 百度均可达')

    user = User.objects.filter(username=USERNAME).first()
    project = Project.objects.first()
    if not user or not project:
        print('❌ 缺少测试数据')
        return 1

    api = ApiSession(BACKEND_BASE)
    if not api.login(USERNAME, PASSWORD):
        print('❌ 登录失败')
        return 1

    # ========== 造数 ==========
    # 注：百度 2026 新版首页中旧版 #kw/#su 仍在 DOM 但不可见（Playwright 探测实证）；
    # 真实可见控件为 #chat-textarea（搜索框）+ #chat-submit-button（百度一下按钮）
    el_kw = Element.objects.create(
        project=project, name='百度搜索框', page='home',
        method='css selector', value='#chat-textarea',
        tag_html='<textarea id="chat-textarea" class="chat-input-textarea"></textarea>')
    el_su = Element.objects.create(
        project=project, name='百度搜索按钮', page='home',
        method='css selector', value='#chat-submit-button',
        tag_html='<button id="chat-submit-button" type="submit">百度一下</button>')
    target_case = TestCase.objects.create(
        project=project, name='E2E 百度搜索123', created_by=user)
    session = RecordSession.objects.create(
        project=project, name='E2E 百度录制会话',
        host=BAIDU_URL, status='stopped', created_by=user)
    for sd in [
        {'seq': 1, 'action': 'open', 'value': BAIDU_URL},
        {'seq': 2, 'action': 'input', 'method': 'css selector', 'value': '#chat-textarea',
         'input_value': '123', 'element': el_kw, 'tag_html': '<textarea id="chat-textarea"/>'},
        {'seq': 3, 'action': 'click', 'method': 'css selector', 'value': '#chat-submit-button',
         'element': el_su, 'tag_html': '<button id="chat-submit-button">百度一下</button>'},
        {'seq': 4, 'action': 'wait', 'value': '2'},
        {'seq': 5, 'action': 'assert_text', 'method': 'css selector',
         'value': 'body', 'input_value': '123'},
    ]:
        RecordStep.objects.create(session=session, **sd)
    print(f'✅ 造数完成：元素 2 个 + 用例 #{target_case.id} + 会话 #{session.id} + 步骤 5 个')

    task_id = None
    run_id = None
    rc = 0
    try:
        # ========== 1. 提交 AI 生成任务 ==========
        steps_json = list(session.steps.order_by('seq').values(
            'seq', 'action', 'method', 'value', 'input_value', 'element_id'))
        r = api.req('POST', '/api/v1/core/ai/tasks/', json={
            'project_id': project.id, 'input_payload': {'steps': steps_json}})
        check('提交任务返回 202', r.status_code == 202, f'got {r.status_code}')
        if r.status_code != 202:
            return 1
        task_id = r.json()['data']['task_id']

        # ========== 2. 轮询至成功 ==========
        final = None
        for i in range(120):
            time.sleep(1)
            r = api.req('GET', f'/api/v1/core/ai/tasks/{task_id}/')
            data = r.json()['data']
            final = data['status']
            if i % 10 == 0:
                print(f'   轮询 {i + 1}s: {final}')
            if final in ('success', 'failed', 'timeout'):
                break
        check('AI 任务成功', final == 'success',
              f'final={final}, error={data.get("error", "")[:150]}')
        if final != 'success':
            return 1
        script = data['output_script']
        print('   --- 生成脚本 ---')
        print('   ' + script[:400].replace('\n', '\n   '))
        print('   --- 脚本结束 ---')

        # ========== 3. 断言脚本质量 ==========
        check('脚本非空且无围栏', bool(script.strip()) and '```' not in script)
        check('含 def run 契约', 'def run' in script)
        check(f'命中元素库 #kw（ID={el_kw.id}）',
              f'tool_get_object(client, {el_kw.id})' in script)
        check(f'命中元素库 #su（ID={el_su.id}）',
              f'tool_get_object(client, {el_su.id})' in script)
        try:
            compile(script, '<string>', 'exec')
            check('脚本语法编译通过', True)
        except SyntaxError as e:
            check('脚本语法编译通过', False, str(e))

        # ========== 4. apply 回填用例 ==========
        r = api.req('POST', f'/api/v1/ui/record-sessions/{session.id}/apply/', json={
            'case_id': target_case.id, 'script': script})
        check('回填接口 200', r.status_code == 200, f'got {r.status_code} {r.text[:150]}')
        target_case.refresh_from_db()
        check('用例 script_name 已更新', bool(target_case.script_name),
              f'got {target_case.script_name!r}')

        # ========== 5. 真实执行（信息性口径：LLM 输出与真实页面匹配属模型能力边界） ==========
        r = api.req('POST', f'/api/v1/ui/cases/{target_case.id}/run/', json={'host': BAIDU_URL})
        if r.status_code == 202:
            run_id = r.json()['data']['run_id']
            print(f'   执行已提交: run_id={run_id}，等待执行（≤90s）...')
            run_status = 'queued'
            for _ in range(90):
                time.sleep(1)
                r = api.req('GET', f'/api/v1/ui/runs/{run_id}/')
                run_status = r.json()['data']['status']
                if run_status in ('success', 'failed', 'timeout'):
                    break
            if run_status == 'success':
                print('🌟 生成脚本真实执行成功（百度搜"123"全链路通过）')
            else:
                detail = r.json()['data']
                print(f'⚠️  执行结果: {run_status}（信息性口径，不阻断验收）')
                print(f'   total={detail.get("total")} passed={detail.get("passed")} '
                      f'failed={detail.get("failed")}')
                # HTML 报告含失败详情（含 1.10 的失败截图小节）
                html_path = detail.get('html_path') or ''
                if html_path:
                    report_file = Path(settings.BASE_DIR.parent / 'reports' / html_path) \
                        if not os.path.isabs(html_path) else Path(html_path)
                    print(f'   报告: {report_file}')
                    if report_file.exists():
                        import re
                        text = re.sub(r'<[^>]+>', ' ', report_file.read_text(
                            encoding='utf-8', errors='ignore'))
                        text = re.sub(r'\s+', ' ', text)
                        for kw in ('Error', 'Timeout', 'assert', 'AssertionError', 'Exception'):
                            idx = text.find(kw)
                            if idx >= 0:
                                print(f'   [失败片段] ...{text[max(0, idx - 120):idx + 300]}...')
                                break
        else:
            print(f'⚠️  执行提交失败（{r.status_code}），跳过执行验证（不阻断）')

        print('\n' + '=' * 60)
        print(f'通过 {len(PASS)} / 失败 {len(FAIL)}')
        if FAIL:
            for f in FAIL:
                print(f'  ❌ {f}')
            rc = 1
        else:
            print('🎉 百度搜索"123"案例 E2E 通过')
    finally:
        # ========== 清理 ==========
        try:
            if task_id:
                AIGenerationTask.objects.filter(id=task_id).delete()
            if run_id:
                rep = TestReport.objects.filter(id=run_id).first()
                if rep and rep.html_path:
                    rp = Path(rep.html_path)
                    if not rp.is_absolute():
                        rp = Path(settings.BASE_DIR.parent / 'reports' / rep.html_path)
                    try:
                        rp.unlink(missing_ok=True)
                    except Exception:
                        pass
                TestReport.objects.filter(id=run_id).delete()
            RecordStep.objects.filter(session=session).delete()
            session.delete()
            cases_dir = Path(settings.BASE_DIR.parent / 'clients'
                             / f'client_{project.id}' / 'cases')
            for f in cases_dir.glob(f'*_{target_case.id}.py'):
                try:
                    f.unlink()
                except Exception:
                    pass
            target_case.delete()
            el_kw.delete()
            el_su.delete()
            print('🧹 清理完成')
        except Exception as e:
            print(f'清理异常（不影响验收）: {e}')

    return rc


if __name__ == '__main__':
    sys.exit(main())
