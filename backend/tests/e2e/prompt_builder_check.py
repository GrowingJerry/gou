# -*- coding: utf-8 -*-
"""提示词构建 + 围栏剥离 E2E（本地 Ollama，2.4.1）。

覆盖：真实元素库采样 → build_prompt → 真实模型生成 → 报告围栏 → clean_output
      → 断言无围栏/含 run 函数 → compile 语法检查
前提：Ollama 服务可达（无则 SKIP）；至少一个用户 + 项目
用法：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/prompt_builder_check.py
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
from apps.ui_auto.models import Element  # noqa: E402
from apps.core.ai_service.models import AIGenerationTask, AIProviderConfig  # noqa: E402
from apps.core.ai_service.output_cleaner import clean_output  # noqa: E402
from apps.core.ai_service.prompt_builder import build_prompt  # noqa: E402
from apps.core.ai_service.providers.ollama import OllamaProvider  # noqa: E402


def main():
    print('=== 提示词构建 + 围栏剥离 E2E（2.4.1） ===')

    available, reason = OllamaProvider.is_available()
    if not available:
        print(f'⏭️  SKIP：{reason}')
        return 0

    user = User.objects.first()
    project = Project.objects.first()
    if not user or not project:
        print('❌ 缺少测试数据')
        return 1

    # 准备元素库
    el1 = Element.objects.create(
        project=project, name='e2e_input', page='login',
        method='css selector', value='#e2e_input',
        tag_html='<input id="e2e_input" name="name"/>',
    )
    el2 = Element.objects.create(
        project=project, name='e2e_submit', page='login',
        method='css selector', value='#e2e_submit',
        tag_html='<button id="e2e_submit">提交</button>',
    )

    # 造任务
    task = AIGenerationTask.objects.create(
        project=project, user=user, provider='ollama',
        model_name=AIProviderConfig.get_solo().model,
        input_payload={
            'steps': [
                {'seq': 1, 'action': 'open', 'value': 'https://example.com/login'},
                {'seq': 2, 'action': 'input', 'value': '#e2e_input',
                 'input_value': '测试项目', 'element_id': el1.id},
                {'seq': 3, 'action': 'click', 'value': '#e2e_submit',
                 'element_id': el2.id},
                {'seq': 4, 'action': 'assert_text', 'value': '#msg',
                 'input_value': '创建成功'},
            ]
        },
    )

    rc = 0
    try:
        # 1. 构建提示词
        prompt = build_prompt(task)
        print(f'✅ 提示词已构建，长度 {len(prompt)}')
        assert 'e2e_input' in prompt, '元素库未采样'
        assert 'tool_get_object' in prompt, '契约缺失'
        print('✅ 提示词含元素库 + 契约')

        # 2. 调用 Provider
        conf = AIProviderConfig.get_solo()
        provider = OllamaProvider(model=conf.model)
        raw = provider.generate(prompt, context={})
        print(f'✅ 模型输出 {len(raw)} 字符')
        print('--- 原始输出前 200 字 ---')
        print(raw[:200])
        print('--- 原始输出结束 ---')
        has_fence = '```' in raw
        print(f'   含围栏: {has_fence}')

        # 3. 清洗
        cleaned = clean_output(raw)
        print(f'✅ 清洗后 {len(cleaned)} 字符')
        print('--- 清洗后前 200 字 ---')
        print(cleaned[:200])
        print('--- 清洗后结束 ---')
        assert '```' not in cleaned, '围栏未剥离'
        assert 'def run' in cleaned, '缺少 run 函数'
        print('✅ 围栏已剥离，含 run 函数')

        # 4. 简单语法检查
        try:
            compile(cleaned, '<string>', 'exec')
            print('✅ 语法编译通过')
        except SyntaxError as e:
            print(f'⚠️  语法错误: {e}')

        print('\n🎉 提示词构建 + 围栏剥离 E2E 通过')
    except AssertionError as e:
        print(f'❌ 断言失败: {e}')
        rc = 1
    finally:
        task.delete()
        el1.delete()
        el2.delete()

    return rc


if __name__ == '__main__':
    sys.exit(main())
