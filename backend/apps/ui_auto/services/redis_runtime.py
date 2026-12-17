"""Redis 运行时封装（US-AGENT-01）：连接单例、可用性探测、降级口径。

其他模块一律经本模块取客户端，禁止直连 redis-py（便于统一降级与观测）。
可用性结果缓存 60s（避免每个队列操作都 PING 一次）。
"""
import logging
import os
import time

import redis

logger = logging.getLogger(__name__)

_client = None
_available_at = 0.0
_available_value = False
_CACHE_SECONDS = 60


class RedisDown(Exception):
    """Redis 连接/操作不可用（由调用方决定是否回退内存实现）。"""


def get_client():
    """返回共享 redis.Redis 客户端（惰性创建，线程安全由 redis-py 保证）。

    配置源：settings.REDIS_URL（默认 redis://127.0.0.1:6379/0）。
    """
    global _client
    if _client is None:
        from django.conf import settings
        url = getattr(settings, 'REDIS_URL', os.environ.get('REDIS_URL', 'redis://127.0.0.1:6379/0'))
        _client = redis.Redis.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
            retry_on_timeout=False,
        )
    return _client


def is_available(refresh: bool = False) -> bool:
    """连通性探测（结果缓存 60s；refresh=True 强制重探）。"""
    global _available_at, _available_value
    now = time.monotonic()
    if not refresh and _available_at and now - _available_at < _CACHE_SECONDS:
        return _available_value
    try:
        get_client().ping()
        _available_value = True
    except Exception as e:
        if _available_value or _available_at == 0:
            logger.warning('Redis 不可用（降级到进程内实现）: %s', type(e).__name__)
        _available_value = False
    _available_at = now
    return _available_value


def mark_unavailable():
    """实际操作失败后立即使热缓存失效，避免继续误走 Redis 至缓存自然过期。"""
    global _available_at, _available_value
    _available_value = False
    _available_at = time.monotonic()


def reset_for_tests():
    """测试专用：重置单例与可用性缓存。"""
    global _client, _available_at, _available_value
    _client = None
    _available_at = 0.0
    _available_value = False
