# -*- coding: utf-8 -*-
"""AST 校验 + 重试 E2E（真实 Ollama，2.4.2）。

覆盖：同步调 run_generation_task（生成 → 清洗 → AST 校验 → 必要时重试）
      → 校验最终状态 + attempts + 生成脚本 compile
前提：Ollama 服务可达（无则 SKIP）；至少一个用户 + 项目
用法：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/validator_retry_check.py
"""
import os

os.environ.setdefault('DJANGO_ALLOW_ASYNC_UNSAFE', 'true')

import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django

django.setup()

from django.contrib.auth.models import User  # noqa: E402

from apps.core.models import Project  # noqa: E402
from apps.core.ai_service.models import AIGenerationTask, AIProviderConfig  # noqa: E402
from apps.core.ai_service.providers.ollama import OllamaProvider  # noqa: E402
from apps.core.ai_service.tasks import run_generation_task  # noqa: E402


def main():
    print('=== AST 校验 + 重试 E2E（2.4.2） ===')

    available, reason = OllamaProvider.is_available()
    if not available:
        print(f'⏭️  SKIP：{reason}')
        return 0

    user = User.objects.first()
    project = Project.objects.first()
    if not user or not project:
        print('❌ 缺少测试数据')
        return 1

    conf = AIProviderConfig.get_solo()
    task = AIGenerationTask.objects.create(
        project=project, user=user, provider='ollama',
        model_name=conf.model,
        input_payload={
            'steps': [
                {'seq': 1, 'action': 'open', 'value': 'https://example.com'},
                {'seq': 2, 'action': 'assert_text', 'value': 'body',
                 'input_value': 'Example'},
            ]
        },
    )

    rc = 0
    try:
        print(f'✅ 任务 #{task.id} 已创建，开始执行（真实 LLM 可能耗时 10-60s）')
        result = run_generation_task(task.id)
        print(f'执行结果: {result}')

        task.refresh_from_db()
        if task.status == 'success':
            print(f'✅ 成功，尝试次数={result.get("attempts")}')
            print('--- 生成脚本 ---')
            print(task.output_script[:500])
            print('--- 脚本结束 ---')

            try:
                compile(task.output_script, '<string>', 'exec')
                print('✅ 生成脚本语法编译通过')
            except SyntaxError as e:
                print(f'❌ 生成脚本语法错误: {e}')
                rc = 1

            if '```' in task.output_script:
                print('❌ 入库脚本仍含围栏')
                rc = 1

            if rc == 0:
                print('\n🎉 AST 校验 + 重试 E2E 通过')
        else:
            print(f'⚠️  最终状态: {task.status}, error={task.error}')
            rc = 1
    finally:
        task.delete()

    return rc


if __name__ == '__main__':
    sys.exit(main())
