"""OllamaProvider 单测（mock requests）。"""
import json
import os
from unittest.mock import MagicMock, patch

import requests
from django.test import TestCase

from apps.core.ai_service.providers.base import (
    AIProviderNotAvailable, AIProviderResponseError, AIProviderTimeout,
)
from apps.core.ai_service.providers.ollama import OllamaProvider

TEST_ENV = {'OLLAMA_HOST': 'http://127.0.0.1:11434', 'AI_OLLAMA_TIMEOUT': '60'}


class OllamaProviderTest(TestCase):
    def setUp(self):
        # patch.dict 必须覆盖 setUp（类级 patch 只包测试方法）
        self._env_patcher = patch.dict(os.environ, TEST_ENV)
        self._env_patcher.start()
        self.addCleanup(self._env_patcher.stop)
        self.provider = OllamaProvider(model='qwen2.5-coder:14b')

    def test_init_default_base_url(self):
        """默认 base_url 从 OLLAMA_HOST 读取"""
        p = OllamaProvider(model='qwen2.5-coder:14b')
        self.assertEqual(p.base_url, 'http://127.0.0.1:11434')

    def test_init_explicit_base_url_overrides_env(self):
        """显式 base_url 优先于环境变量"""
        p = OllamaProvider(model='x', base_url='http://custom:11434')
        self.assertEqual(p.base_url, 'http://custom:11434')

    def test_init_timeout_from_env(self):
        """timeout 从 AI_OLLAMA_TIMEOUT 读取"""
        self.assertEqual(self.provider.timeout, 60)

    @patch('apps.core.ai_service.providers.ollama.requests.post')
    def test_generate_success(self, mock_post):
        """正常生成"""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            'message': {'role': 'assistant', 'content': 'def run(page): return True'}
        }
        mock_post.return_value = mock_resp

        result = self.provider.generate('测试提示词', context={})
        self.assertEqual(result, 'def run(page): return True')
        payload = mock_post.call_args.kwargs['json']
        self.assertEqual(payload['model'], 'qwen2.5-coder:14b')
        self.assertEqual(payload['stream'], False)
        self.assertEqual(len(payload['messages']), 1)
        self.assertEqual(payload['messages'][0]['role'], 'user')

    @patch('apps.core.ai_service.providers.ollama.requests.post')
    def test_generate_timeout(self, mock_post):
        """超时抛 AIProviderTimeout"""
        mock_post.side_effect = requests.exceptions.Timeout()
        with self.assertRaises(AIProviderTimeout):
            self.provider.generate('x', context={})

    @patch('apps.core.ai_service.providers.ollama.requests.post')
    def test_generate_connection_error(self, mock_post):
        """连接失败抛 AIProviderNotAvailable"""
        mock_post.side_effect = requests.exceptions.ConnectionError('refused')
        with self.assertRaises(AIProviderNotAvailable):
            self.provider.generate('x', context={})

    @patch('apps.core.ai_service.providers.ollama.requests.post')
    def test_generate_model_not_found(self, mock_post):
        """404 模型不存在抛 AIProviderResponseError"""
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_resp.text = 'model not found'
        mock_post.return_value = mock_resp
        with self.assertRaises(AIProviderResponseError) as ctx:
            self.provider.generate('x', context={})
        self.assertIn('模型不存在', str(ctx.exception))

    @patch('apps.core.ai_service.providers.ollama.requests.post')
    def test_generate_server_error(self, mock_post):
        """500 抛 AIProviderNotAvailable"""
        mock_resp = MagicMock()
        mock_resp.status_code = 500
        mock_post.return_value = mock_resp
        with self.assertRaises(AIProviderNotAvailable):
            self.provider.generate('x', context={})

    @patch('apps.core.ai_service.providers.ollama.requests.post')
    def test_generate_empty_content(self, mock_post):
        """返回内容为空抛 AIProviderResponseError"""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {'message': {'content': ''}}
        mock_post.return_value = mock_resp
        with self.assertRaises(AIProviderResponseError):
            self.provider.generate('x', context={})

    @patch('apps.core.ai_service.providers.ollama.requests.post')
    def test_generate_non_json_response(self, mock_post):
        """非 JSON 响应抛 AIProviderResponseError"""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.side_effect = json.JSONDecodeError('not json', 'invalid', 0)
        mock_resp.text = 'invalid'
        mock_post.return_value = mock_resp
        with self.assertRaises(AIProviderResponseError):
            self.provider.generate('x', context={})

    def test_generate_no_model(self):
        """未配置 model 抛 AIProviderNotAvailable"""
        with patch.dict(os.environ, {'AI_OLLAMA_MODEL': ''}):
            provider = OllamaProvider(model='')
            with self.assertRaises(AIProviderNotAvailable):
                provider.generate('x', context={})

    @patch('apps.core.ai_service.providers.ollama.requests.get')
    def test_is_available_ok(self, mock_get):
        """服务可达返回 (True, '')"""
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_get.return_value = mock_resp
        available, reason = OllamaProvider.is_available()
        self.assertTrue(available)
        self.assertEqual(reason, '')

    @patch('apps.core.ai_service.providers.ollama.requests.get')
    def test_is_available_connection_error(self, mock_get):
        """服务不可达返回 (False, reason)"""
        mock_get.side_effect = requests.exceptions.ConnectionError()
        available, reason = OllamaProvider.is_available()
        self.assertFalse(available)
        self.assertIn('不可达', reason)

    @patch('apps.core.ai_service.providers.ollama.requests.get')
    def test_is_available_timeout(self, mock_get):
        """探测超时返回 (False, reason)"""
        mock_get.side_effect = requests.exceptions.Timeout()
        available, reason = OllamaProvider.is_available()
        self.assertFalse(available)
        self.assertIn('超时', reason)


    @patch('apps.core.ai_service.providers.ollama.requests.get')
    def test_is_available_uses_config_base_url_first(self, mock_get):
        """配置行 base_url 优先于 env（取值源统一，C7 不一致修复）"""
        from apps.core.ai_service.models import AIProviderConfig
        conf = AIProviderConfig.get_solo()
        old = conf.base_url
        try:
            conf.base_url = 'http://127.0.0.1:9'
            conf.save()
            mock_get.side_effect = requests.exceptions.ConnectionError()
            available, reason = OllamaProvider.is_available()
            self.assertFalse(available)
            self.assertIn('127.0.0.1:9', reason)
        finally:
            conf.base_url = old
            conf.save()
