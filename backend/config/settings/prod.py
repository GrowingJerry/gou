"""生产环境：PostgreSQL（DATABASE_URL）+ 强制关 DEBUG。"""

from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F401,F403
from .base import require_env

DEBUG = False
SESSION_COOKIE_SECURE = os.environ.get('SESSION_COOKIE_SECURE', 'true').lower() == 'true'
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
SESSION_COOKIE_AGE = 8 * 3600
SESSION_SAVE_EVERY_REQUEST = True
SESSION_ABSOLUTE_AGE = 7 * 86400

# 显式白名单，逗号分隔，缺失即启动失败
ALLOWED_HOSTS = [h.strip() for h in require_env('ALLOWED_HOSTS').split(',') if h.strip()]

# CSRF 可信源（跨机浏览器访问/反向代理场景必须；逗号分隔，可为空列表）
CSRF_TRUSTED_ORIGINS = [
    o.strip() for o in os.environ.get('CSRF_TRUSTED_ORIGINS', '').split(',') if o.strip()
]


def _parse_database_url(url):
    """最小解析：postgres://user:pass@host:port/dbname（不引入 dj-database-url 依赖）。"""
    parts = urlparse(url)
    if parts.scheme not in ('postgres', 'postgresql'):
        raise ImproperlyConfigured(f'DATABASE_URL 仅支持 postgres://，当前为 {parts.scheme or "空"}://')
    return {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': parts.path.lstrip('/'),
        'USER': parts.username or '',
        'PASSWORD': parts.password or '',
        'HOST': parts.hostname or '',
        'PORT': str(parts.port or 5432),
    }


DATABASES = {'default': _parse_database_url(require_env('DATABASE_URL'))}
