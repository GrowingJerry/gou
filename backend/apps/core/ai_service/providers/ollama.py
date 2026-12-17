"""Ollama Provider 实现：通过 Ollama HTTP API 调用本地模型（如 qwen2.5-coder:14b）。

API 文档：https://github.com/ollama/ollama/blob/main/docs/api.md
端点：
- POST {base_url}/api/chat 对话补全（非流式，stream=False）
- GET  {base_url}/api/tags 列出本地模型（is_available 探测）

环境变量：
- OLLAMA_HOST        服务地址，默认 http://127.0.0.1:11434
- AI_OLLAMA_TIMEOUT  调用超时秒数，默认 300（LLM 推理慢）
- AI_OLLAMA_MODEL    模型名兜底（AIProviderConfig.model 为空时读取）
"""
import json
import logging
import os

import requests

from .base import (
    AIProviderNotAvailable, AIProviderResponseError, AIProviderTimeout, register,
)

logger = logging.getLogger(__name__)

DEFAULT_HOST = 'http://127.0.0.1:11434'
DEFAULT_TIMEOUT = 300


class OllamaProvider:
    name = 'ollama'

    def __init__(self, model: str = '', base_url: str = '', **extra):
        # 模型优先级：显式参数 > 环境变量兜底
        self.model = model or extra.get('model') or os.environ.get('AI_OLLAMA_MODEL', '')
        # base_url 优先级：显式参数 > 环境变量 > 默认
        self.base_url = (base_url or os.environ.get('OLLAMA_HOST', DEFAULT_HOST)).rstrip('/')
        self.timeout = int(os.environ.get('AI_OLLAMA_TIMEOUT', DEFAULT_TIMEOUT))
        self.extra = extra

    def generate(self, prompt: str, *, context: dict) -> str:
        """调用 Ollama /api/chat 生成内容（context 暂不使用，留作扩展）。

        异常映射：连接失败→AIProviderNotAvailable；超时→AIProviderTimeout；
        404/4xx/空内容/非 JSON→AIProviderResponseError；5xx→AIProviderNotAvailable。
        """
        if not self.model:
            raise AIProviderNotAvailable('Ollama 模型名未配置（AIProviderConfig.model 为空）')

        url = f'{self.base_url}/api/chat'
        payload = {
            'model': self.model,
            'messages': [{'role': 'user', 'content': prompt}],
            'stream': False,
            'options': {
                'temperature': self.extra.get('temperature', 0.2),
                'num_predict': self.extra.get('max_tokens', 4096),
            },
        }

        try:
            resp = requests.post(url, json=payload, timeout=self.timeout)
        except requests.exceptions.Timeout:
            raise AIProviderTimeout(f'Ollama 调用超时（{self.timeout}s）')
        except requests.exceptions.ConnectionError as e:
            raise AIProviderNotAvailable(f'Ollama 服务不可达: {self.base_url} ({e})')
        except requests.exceptions.RequestException as e:
            raise AIProviderResponseError(f'Ollama 请求异常: {e}')

        if resp.status_code == 404:
            raise AIProviderResponseError(
                f'Ollama 模型不存在: {self.model}（请先 ollama pull {self.model}）')
        if resp.status_code >= 500:
            raise AIProviderNotAvailable(f'Ollama 服务异常 HTTP {resp.status_code}')
        if resp.status_code >= 400:
            raise AIProviderResponseError(f'Ollama 返回错误 HTTP {resp.status_code}: {resp.text[:200]}')

        try:
            data = resp.json()
        except (ValueError, json.JSONDecodeError) as e:  # ValueError 覆盖 requests/simplejson 变体
            raise AIProviderResponseError(f'Ollama 响应非 JSON: {e}')

        content = data.get('message', {}).get('content', '')
        if not content:
            raise AIProviderResponseError('Ollama 返回内容为空')

        logger.info(f'Ollama 生成成功: model={self.model}, '
                    f'prompt_len={len(prompt)}, output_len={len(content)}')
        return content

    @staticmethod
    def is_available() -> tuple[bool, str]:
        """探测 Ollama 服务可达性（GET /api/tags，3 秒超时）。

        取值与生成对齐：配置行 base_url 优先，env OLLAMA_HOST 兜底
        （此前只认 env，配置行改了探测不跟随——C7 实证不一致）。
        """
        from apps.core.ai_service.models import AIProviderConfig
        conf = AIProviderConfig.get_solo()
        host = (conf.base_url or os.environ.get('OLLAMA_HOST', DEFAULT_HOST)).rstrip('/')
        try:
            resp = requests.get(f'{host}/api/tags', timeout=3)
            if resp.status_code != 200:
                return False, f'Ollama 服务返回 HTTP {resp.status_code}'
            return True, ''
        except requests.exceptions.ConnectionError:
            return False, f'Ollama 服务不可达: {host}'
        except requests.exceptions.Timeout:
            return False, f'Ollama 服务探测超时: {host}'
        except Exception as e:
            return False, f'Ollama 探测异常: {e}'


register('ollama', OllamaProvider)
