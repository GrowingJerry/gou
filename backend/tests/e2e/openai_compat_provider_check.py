# -*- coding: utf-8 -*-
"""OpenAI 兼容 Provider E2E 验收（有真实 Key 才跑，否则 SKIP）。

用法：在 .env 配置 AI_ONLINE_API_KEY（+ 可选 AI_ONLINE_BASE_URL / AI_ONLINE_MODEL）后：
    cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/openai_compat_provider_check.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django

django.setup()

from apps.core.ai_service.providers.base import (  # noqa: E402
    AIProviderNotAvailable, AIProviderResponseError, AIProviderTimeout,
)
from apps.core.ai_service.providers.openai_compat import OpenAICompatProvider  # noqa: E402


def main():
    print('=== OpenAI 兼容 Provider E2E 验收 ===')

    available, reason = OpenAICompatProvider.is_available()
    if not available:
        print(f'⏭️  SKIP：{reason}')
        print('（如需验收请在 .env 配置 AI_ONLINE_API_KEY）')
        return 0
    print('✅ 配置就绪（Key 已配置）')

    model = os.environ.get('AI_ONLINE_MODEL', 'deepseek-chat')
    provider = OpenAICompatProvider(model=model)
    print(f'   使用模型: {model}')
    print(f'   使用 base_url: {provider.base_url}')

    prompt = ('请输出一个 Python 函数定义，函数名为 run，接受一个参数 page，'
              '函数体只有一行 return True。只输出代码，不要解释。')
    try:
        result = provider.generate(prompt, context={})
        print(f'✅ 生成成功，长度 {len(result)} 字符')
        print('--- 输出预览 ---')
        print(result[:200])
        print('--- 输出预览结束 ---')
        if '```' in result:
            print('⚠️  输出带代码围栏，2.4 需处理（围栏剥离属 2.4 职责）')
        else:
            print('✅ 输出无围栏')
        print('\n🎉 OpenAI 兼容 Provider E2E 通过')
        return 0
    except (AIProviderNotAvailable, AIProviderTimeout, AIProviderResponseError) as e:
        print(f'❌ 生成失败: {type(e).__name__}: {e}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
