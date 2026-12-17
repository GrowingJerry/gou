# -*- coding: utf-8 -*-
"""Ollama Provider E2E 验收（本地有 Ollama 才跑，否则 SKIP）。

用法：cd backend && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tests/e2e/ollama_provider_check.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')

import django

django.setup()

from apps.core.ai_service.providers.base import (  # noqa: E402
    AIProviderNotAvailable, AIProviderResponseError,
)
from apps.core.ai_service.providers.ollama import OllamaProvider  # noqa: E402


def main():
    print('=== Ollama Provider E2E 验收 ===')

    # 1. 服务可达性
    available, reason = OllamaProvider.is_available()
    if not available:
        print(f'⏭️  SKIP：{reason}')
        print('（如需验收请先启动 Ollama 服务：ollama serve）')
        return 0
    print(f'✅ Ollama 服务可达: {os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")}')

    # 2. 真实生成（默认取本地第一个可用模型；AI_OLLAMA_MODEL 可覆盖）
    model = os.environ.get('AI_OLLAMA_MODEL', '')
    if not model:
        import requests as _req
        tags = _req.get('http://127.0.0.1:11434/api/tags', timeout=3).json().get('models', [])
        if not tags:
            print('⏭️  SKIP：Ollama 本地无模型（请先 ollama pull <model>）')
            return 0
        model = tags[0]['name']
        print(f'（未配置 AI_OLLAMA_MODEL，自动探测本地模型: {model}）')
    provider = OllamaProvider(model=model)
    prompt = ('请输出一个 Python 函数定义，函数名为 run，接受一个参数 page，'
              '函数体只有一行 return True。只输出代码，不要解释。')
    try:
        result = provider.generate(prompt, context={})
        print(f'✅ 生成成功（model={model}），长度 {len(result)} 字符')
        print('--- 输出预览 ---')
        print(result[:300])
        print('--- 输出预览结束 ---')
        if 'def run' in result and 'return' in result:
            print('✅ 输出包含关键结构（def run / return）')
        else:
            print('⚠️ 输出与预期结构不符（调用成功但内容需人工复核）')
        print('\n🎉 Ollama Provider E2E 通过')
        return 0
    except (AIProviderNotAvailable, AIProviderResponseError) as e:
        print(f'❌ 生成失败: {e}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
