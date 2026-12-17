"""redis_runtime 封装单测（US-AGENT-01）：可用性缓存与异常降级。"""
from unittest.mock import MagicMock, patch

from django.test import TestCase

from apps.ui_auto.services import redis_runtime


class RedisRuntimeTest(TestCase):
    def setUp(self):
        redis_runtime.reset_for_tests()

    def tearDown(self):
        redis_runtime.reset_for_tests()

    def test_available_ping_ok_and_cached(self):
        mock_client = MagicMock()
        with patch.object(redis_runtime, 'get_client', return_value=mock_client):
            self.assertTrue(redis_runtime.is_available())
            self.assertTrue(redis_runtime.is_available())
        mock_client.ping.assert_called_once()  # 第二次命中缓存，未重复 PING

    def test_unavailable_degrades_and_recovers(self):
        mock_client = MagicMock()
        mock_client.ping.side_effect = ConnectionError('down')
        with patch.object(redis_runtime, 'get_client', return_value=mock_client):
            self.assertFalse(redis_runtime.is_available())
        mock_client.ping.side_effect = None
        with patch.object(redis_runtime, 'get_client', return_value=mock_client):
            self.assertTrue(redis_runtime.is_available(refresh=True))

    def test_operation_failure_marks_hot_cache_unavailable(self):
        mock_client = MagicMock()
        with patch.object(redis_runtime, 'get_client', return_value=mock_client):
            self.assertTrue(redis_runtime.is_available())
            redis_runtime.mark_unavailable()
            self.assertFalse(redis_runtime.is_available())
        mock_client.ping.assert_called_once()
