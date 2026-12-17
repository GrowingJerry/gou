"""OpenAICompatProvider 单测（mock requests，不依赖真实 Key）。"""
import os
from unittest.mock import MagicMock, patch

import requests
from django.test import TestCase

from apps.core.ai_service.providers.base import (
    AIProviderNotAvailable, AIProviderResponseError, AIProviderTimeout,
)
from apps.core.ai_service.providers.openai_compat import (
    DEFAULT_BASE_URL, OpenAICompatProvider,
)

TEST_ENV = {
    'AI_ONLINE_API_KEY': 'sk-test-key',
    'AI_ONLINE_BASE_URL': 'https://api.deepseek.com',
    'AI_ONLINE_TIMEOUT': '60',
}


class OpenAICompatProviderTest(TestCase):
    def setUp(self):
        # patch.dict 必须覆盖 setUp（类级 patch 只包测试方法；2.2.1 同款定稿）
        self._env_patcher = patch.dict(os.environ, TEST_ENV)
        self._env_patcher.start()
        self.addCleanup(self._env_patcher.stop)
        self.provider = OpenAICompatProvider(model='deepseek-chat')

    def test_init_reads_api_key(self):
        """api_key 从环境变量读取"""
        self.assertEqual(self.provider.api_key, 'sk-test-key')

    def test_init_base_url_from_env(self):
        """base_url 从 AI_ONLINE_BASE_URL 读取"""
        self.assertEqual(self.provider.base_url, 'https://api.deepseek.com')

    def test_init_explicit_base_url_overrides_env(self):
        """显式 base_url 优先于环境变量"""
        p = OpenAICompatProvider(model='x', base_url='https://api.moonshot.ai/v1')
        self.assertEqual(p.base_url, 'https://api.moonshot.ai/v1')

    def test_init_default_base_url(self):
        """未配置任何 base_url 时用默认值"""
        with patch.dict(os.environ, {'AI_ONLINE_BASE_URL': ''}):
            p = OpenAICompatProvider(model='x')
            self.assertEqual(p.base_url, DEFAULT_BASE_URL)

    @patch('apps.core.ai_service.providers.openai_compat.requests.post')
    def test_generate_success(self, mock_post):
        """正常生成 + 请求头/payload 校验"""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            'choices': [{'message': {'role': 'assistant', 'content': 'def run(page): return True'}}]
        }
        mock_post.return_value = mock_resp

        result = self.provider.generate('测试提示词', context={})
        self.assertEqual(result, 'def run(page): return True')
        headers = mock_post.call_args.kwargs['headers']
        self.assertEqual(headers['Authorization'], 'Bearer sk-test-key')
        payload = mock_post.call_args.kwargs['json']
        self.assertEqual(payload['model'], 'deepseek-chat')
        self.assertEqual(payload['stream'], False)

    @patch('apps.core.ai_service.providers.openai_compat.requests.post')
    def test_generate_extra_overrides_payload_params(self, mock_post):
        """extra 透传：temperature/max_tokens 覆盖默认值（kimi-for-coding 仅允许 temperature=1）"""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}]
        }
        mock_post.return_value = mock_resp

        p = OpenAICompatProvider(model='kimi-for-coding', temperature=1, max_tokens=16384)
        p.generate('x', context={})
        payload = mock_post.call_args.kwargs['json']
        self.assertEqual(payload['temperature'], 1)
        self.assertEqual(payload['max_tokens'], 16384)

    def test_generate_no_api_key(self):
        """未配置 Key 抛 AIProviderNotAvailable"""
        with patch.dict(os.environ, {'AI_ONLINE_API_KEY': ''}):
            p = OpenAICompatProvider(model='x')
            with self.assertRaises(AIProviderNotAvailable) as ctx:
                p.generate('x', context={})
        self.assertIn('AI_ONLINE_API_KEY', str(ctx.exception))

    def test_generate_no_model(self):
        """未配置 model 抛 AIProviderNotAvailable"""
        p = OpenAICompatProvider(model='')
        with self.assertRaises(AIProviderNotAvailable):
            p.generate('x', context={})

    @patch('apps.core.ai_service.providers.openai_compat.requests.post')
    def test_generate_401_invalid_key(self, mock_post):
        """401 密钥无效 → NotAvailable"""
        mock_post.return_value = MagicMock(status_code=401)
        with self.assertRaises(AIProviderNotAvailable) as ctx:
            self.provider.generate('x', context={})
        self.assertIn('密钥无效', str(ctx.exception))

    @patch('apps.core.ai_service.providers.openai_compat.requests.post')
    def test_generate_402_insufficient_balance(self, mock_post):
        """402 余额不足 → NotAvailable"""
        mock_post.return_value = MagicMock(status_code=402)
        with self.assertRaises(AIProviderNotAvailable) as ctx:
            self.provider.generate('x', context={})
        self.assertIn('余额不足', str(ctx.exception))

    @patch('apps.core.ai_service.providers.openai_compat.requests.post')
    def test_generate_429_rate_limit(self, mock_post):
        """429 限流 → ResponseError"""
        mock_post.return_value = MagicMock(status_code=429)
        with self.assertRaises(AIProviderResponseError) as ctx:
            self.provider.generate('x', context={})
        self.assertIn('限流', str(ctx.exception))

    @patch('apps.core.ai_service.providers.openai_compat.requests.post')
    def test_generate_500_server_error(self, mock_post):
        """500 服务端异常 → NotAvailable"""
        mock_post.return_value = MagicMock(status_code=500)
        with self.assertRaises(AIProviderNotAvailable):
            self.provider.generate('x', context={})

    @patch('apps.core.ai_service.providers.openai_compat.requests.post')
    def test_generate_timeout(self, mock_post):
        """超时 → AIProviderTimeout"""
        mock_post.side_effect = requests.exceptions.Timeout()
        with self.assertRaises(AIProviderTimeout):
            self.provider.generate('x', context={})

    @patch('apps.core.ai_service.providers.openai_compat.requests.post')
    def test_generate_connection_error(self, mock_post):
        """连接失败 → NotAvailable"""
        mock_post.side_effect = requests.exceptions.ConnectionError('refused')
        with self.assertRaises(AIProviderNotAvailable):
            self.provider.generate('x', context={})

    @patch('apps.core.ai_service.providers.openai_compat.requests.post')
    def test_generate_malformed_response(self, mock_post):
        """响应结构异常（缺 choices）→ ResponseError"""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {'error': 'something wrong'}
        mock_post.return_value = mock_resp
        with self.assertRaises(AIProviderResponseError):
            self.provider.generate('x', context={})

    @patch('apps.core.ai_service.providers.openai_compat.requests.post')
    def test_generate_empty_content(self, mock_post):
        """返回内容为空 → ResponseError"""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {'choices': [{'message': {'content': ''}}]}
        mock_post.return_value = mock_resp
        with self.assertRaises(AIProviderResponseError):
            self.provider.generate('x', context={})

    def test_is_available_with_key(self):
        """配置了 Key 时可用（不真连）"""
        available, reason = OpenAICompatProvider.is_available()
        self.assertTrue(available)
        self.assertEqual(reason, '')

    def test_is_available_no_key(self):
        """无 Key 时不可用"""
        with patch.dict(os.environ, {'AI_ONLINE_API_KEY': ''}):
            available, reason = OpenAICompatProvider.is_available()
        self.assertFalse(available)
        self.assertIn('AI_ONLINE_API_KEY', reason)

    @patch('apps.core.ai_service.providers.openai_compat.requests.post')
    def test_does_not_strip_code_fence(self, mock_post):
        """Provider 层不剥离代码围栏（属 2.4 职责）"""
        fenced = '```python\ndef run(page):\n    return True\n```'
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {'choices': [{'message': {'content': fenced}}]}
        mock_post.return_value = mock_resp
        result = self.provider.generate('x', context={})
        self.assertEqual(result, fenced)  # 原样返回，不剥离
