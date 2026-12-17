# -*- coding: utf-8 -*-
"""模块二 2.3.2 AI API E2E 验收（真实 HTTP + 真实 Ollama + 真实 qcluster）。

覆盖：登录 → GET /api/v1/core/ai/providers/ → POST /tasks/（202）
      → 轮询 GET /tasks/{id}/ 直至终态 → 校验输出
前提：
  1. 后端服务已启动（python manage.py runserver）
  2. qcluster 已启动（python manage.py qcluster）
  3. Ollama 服务可达（无则 SKIP 不报错）
  4. testuser/Test@123456 + 至少一个项目
用法：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/ai_api_check.py
"""
import os

os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')

import sys
import time

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django

django.setup()

from django.contrib.auth.models import User  # noqa: E402

from apps.core.models import Project  # noqa: E402
from apps.core.ai_service.models import AIGenerationTask  # noqa: E402
from apps.core.ai_service.providers.ollama import OllamaProvider  # noqa: E402

BASE = 'http://127.0.0.1:8000'
USERNAME = 'testuser'
PASSWORD = os.environ.get('E2E_PASSWORD', 'Test@123456')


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
    print('=== AI API E2E 验收（2.3.2） ===')

    available, reason = OllamaProvider.is_available()
    if not available:
        print(f'⏭️  SKIP：{reason}')
        return 0

    user = User.objects.filter(username=USERNAME).first()
    project = Project.objects.first()
    if not user or not project:
        print(f'❌ 缺少数据（{USERNAME} / 项目）')
        return 1

    api = ApiSession(BASE)
    if not api.login(USERNAME, PASSWORD):
        print('❌ 登录失败')
        return 1
    print('✅ 登录成功')

    # 1. Provider 列表
    r = api.req('GET', '/api/v1/core/ai/providers/')
    assert r.status_code == 200, f'providers 失败: {r.status_code}'
    body = r.json()['data']
    names = [p['name'] for p in body['providers']]
    print(f'✅ Provider 列表: {names}')
    print(f'   当前配置: {body["current"]["current_provider"]} / {body["current"]["model"]}')

    # 2. 提交任务
    r = api.req('POST', '/api/v1/core/ai/tasks/', json={
        'project_id': project.id,
        'input_payload': {'steps': [{'action': 'click', 'value': '#btn'}]},
    })
    assert r.status_code == 202, f'提交失败: {r.status_code} {r.text[:200]}'
    task_id = r.json()['data']['task_id']
    print(f'✅ 任务已提交: #{task_id}')

    # 3. 轮询（最多 120 秒）
    final = None
    for i in range(120):
        time.sleep(1)
        r = api.req('GET', f'/api/v1/core/ai/tasks/{task_id}/')
        final = r.json()['data']
        if i % 5 == 0 or final['status'] in ('success', 'failed', 'timeout'):
            print(f'   轮询 {i + 1}s: {final["status"]}')
        if final['status'] in ('success', 'failed', 'timeout'):
            break

    # 4. 结果
    rc = 0
    if final['status'] == 'success':
        print(f'✅ 任务成功，输出 {len(final["output_script"])} 字符')
        print('--- 输出预览 ---')
        print(final['output_script'][:300])
        print('--- 输出预览结束 ---')
        if '```' in final['output_script']:
            print('⚠️  输出带代码围栏，2.4 需处理')
        print('🎉 AI API E2E 通过')
    else:
        print(f'⚠️  最终状态: {final["status"]}, error={final.get("error")}')
        rc = 1

    # 清理
    AIGenerationTask.objects.filter(id=task_id).delete()
    return rc


if __name__ == '__main__':
    sys.exit(main())
