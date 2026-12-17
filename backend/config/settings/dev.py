"""开发环境：SQLite + DEBUG。"""

from .base import *  # noqa: F401,F403

DEBUG = True

ALLOWED_HOSTS = ['localhost', '127.0.0.1']

# Vite dev 代理下浏览器 Origin 为 localhost:5173，Django CSRF Origin 校验需信任该源
# 局域网 IP 访问（vite --host）：自动探测本机局域网 IP 并信任其 5173 源（仅 DEBUG 开发环境）；
# 也可用环境变量追加其他源：CSRF_TRUSTED_ORIGINS_EXTRA=http://192.168.x.x:5173（逗号分隔）
def _detect_lan_origin():
    """UDP 探测本机局域网 IP（不产生真实流量），失败返回 None。"""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(('8.8.8.8', 80))
            return f'http://{s.getsockname()[0]}:5173'
    except OSError:
        return None


CSRF_TRUSTED_ORIGINS = ['http://localhost:5173', 'http://127.0.0.1:5173']
_lan_origin = _detect_lan_origin()
if _lan_origin and _lan_origin not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS.append(_lan_origin)
CSRF_TRUSTED_ORIGINS += [
    o.strip() for o in os.environ.get('CSRF_TRUSTED_ORIGINS_EXTRA', '').split(',') if o.strip()
]

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
        'OPTIONS': {'timeout': 20},  # busy_timeout 20s，缓解并发写锁
    }
}


# SQLite 开启 WAL 模式（每次新建连接时生效），避免监控任务与 Web 请求并发写报 database is locked
from django.db.backends.signals import connection_created  # noqa: E402


def activate_wal(sender, connection, **kwargs):
    if connection.vendor == 'sqlite':
        with connection.cursor() as cursor:
            cursor.execute('PRAGMA journal_mode=WAL;')


connection_created.connect(activate_wal)
