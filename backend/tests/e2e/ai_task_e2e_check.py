# -*- coding: utf-8 -*-
"""AI 异步任务 E2E（真实 qcluster + 真实 Ollama）。

前提：Ollama 服务已启动；qcluster 已在后台运行（manage.py qcluster）。
用法：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/ai_task_e2e_check.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')
os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')

import django

django.setup()

from django.contrib.auth.models import User  # noqa: E402

from apps.core.ai_service.providers.ollama import OllamaProvider  # noqa: E402
from apps.core.ai_service.tasks import submit_generation_task  # noqa: E402
from apps.core.models import Project  # noqa: E402


def main():
    print('=== AI 异步任务 E2E（真实 qcluster + Ollama） ===')

    available, reason = OllamaProvider.is_available()
    if not available:
        print(f'⏭️  SKIP：{reason}')
        return 0

    user = User.objects.first()
    project = Project.objects.first()

    # AIProviderConfig.model 为空时自动探测本地模型（模拟用户在管理端配置模型）
    from apps.core.ai_service.models import AIProviderConfig
    import requests as _req
    conf = AIProviderConfig.get_solo()
    conf_backup = (conf.current_provider, conf.model, conf.base_url)
    if not conf.model:
        tags = _req.get('http://127.0.0.1:11434/api/tags', timeout=3).json().get('models', [])
        if tags:
            conf.model = tags[0]['name']
            conf.save()
            print(f'（AIProviderConfig.model 为空，自动配置本地模型: {conf.model}）')

    task = submit_generation_task(
        project=project, user=user,
        input_payload={'steps': [{'action': 'click', 'value': '#btn'}]},
    )
    print(f'✅ 任务已提交: #{task.id}（初始 status=queued）')

    # 轮询（最多 120 秒；Ollama 生成较慢）
    final = None
    for i in range(120):
        time.sleep(1)
        task.refresh_from_db()
        if task.status != 'queued' or i % 10 == 0:
            print(f'  轮询 {i+1}s: status={task.status}')
        if task.status in ('success', 'failed', 'timeout'):
            final = task.status
            break

    if final == 'success':
        print(f'✅ 任务成功，输出 {len(task.output_script)} 字符')
        print('--- 输出预览 ---')
        print(task.output_script[:300])
        print('--- 输出预览结束 ---')
        print('🎉 AI 异步任务 E2E 通过（queued → running → success）')
        rc = 0
    else:
        print(f'❌ 最终状态: {final or task.status}, error={task.error[:200]}')
        rc = 1

    task.delete()
    # 恢复 AIProviderConfig 原状
    conf.current_provider, conf.model, conf.base_url = conf_backup
    conf.save()
    return rc


if __name__ == '__main__':
    sys.exit(main())
