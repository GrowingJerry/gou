"""公共配置：所有环境共享。敏感项一律从环境变量读取。"""

import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

# settings/base.py → config/settings → config → backend/
BASE_DIR = Path(__file__).resolve().parents[2]

# 加载本地 .env（仅开发便利；生产环境由部署环境注入，.env 不存在时静默跳过）
load_dotenv(BASE_DIR / '.env')


def require_env(key):
    value = os.environ.get(key)
    if not value:
        raise ImproperlyConfigured(f'环境变量 {key} 未设置，请检查 backend/.env 或部署环境')
    return value


# SECURITY: 密钥只从环境变量读取，缺失即报 KeyError 启动失败
SECRET_KEY = os.environ['DJANGO_SECRET_KEY']

ALLOWED_HOSTS = []
PM_ENGINE_TIMEOUT_SECONDS = max(1, int(os.environ.get('PM_ENGINE_TIMEOUT_SECONDS', 8)))

INSTALLED_APPS = [
    # US-AGENT-03：WS 由独立 daphne 进程承载；不把 daphne 放进 INSTALLED_APPS，
    # 避免接管 runserver 后切换 Windows 事件循环，破坏本地 Playwright 录制链路。
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'django_q',
    'channels',  # US-AGENT-03：WS 通道（ASGI）
    'apps.core',
    'apps.core.ai_service',
    'apps.ui_auto',
    'apps.api_test',
    'apps.perf_test',
    'apps.test_mgmt',
]

MIDDLEWARE = [
    'apps.core.audit_middleware.PlatformAuditMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',  # 生产静态托管（/static/ 下 admin/collectstatic 资产）
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',  # 强制启用 CSRF（安全基线）
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'apps.core.accounts.restrict_demo_session',
    'apps.core.accounts.restrict_inactive_session',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'
# US-AGENT-03：WebSocket 通道入口（ProtocolTypeRouter：http→WSGI 原应用、websocket→URLRouter）
ASGI_APPLICATION = 'config.asgi.application'

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# 沿用旧平台本地化习惯
LANGUAGE_CODE = 'zh-hans'
TIME_ZONE = 'Asia/Shanghai'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'  # collectstatic 目标（admin 等；Docker 构建期收集）

# 前端 SPA 产物目录（vite build 输出；存在即可被 config.spa 视图托管，不参与 STATIC_URL）
FRONTEND_DIST = BASE_DIR.parent / 'frontend' / 'dist'

# 邮件（Django 6.1 MAILERS 设置）；凭证从环境变量读
MAILERS = {
    'default': {
        'BACKEND': os.environ.get('EMAIL_BACKEND', 'django.core.mail.backends.console.EmailBackend'),
        'HOST': os.environ.get('SMTP_HOST', ''),
        'PORT': int(os.environ.get('SMTP_PORT', '587')),
        'USERNAME': os.environ.get('SMTP_USER', ''),
        'PASSWORD': os.environ.get('SMTP_AUTH_CODE', ''),
    },
}


# ---- DRF 全局配置：默认全部接口需登录，未登录返回 401 ----
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 10,
}

# 公开接口白名单（无需登录；1.5 认证 API 实现时使用）
PUBLIC_API_PATHS = [
    '/api/v1/auth/login/',
    '/api/v1/auth/csrf/',
    '/api/v1/portal/nodes/',
]


# 客户端目录与归档目录：相对路径解析到仓库根（BASE_DIR.parent），与启动 CWD 无关
CLIENT_ROOT = BASE_DIR.parent / 'clients'
ARCHIVE_ROOT = BASE_DIR.parent / 'archive'
AGENT_PACKAGE_ROOT = Path(os.environ.get('AGENT_PACKAGE_ROOT', BASE_DIR.parent / 'agent_packages'))

# ---- Agent 文件通道（#96 PR-1）----
# 素材区单文件上限 / 项目配额；一次性下载 URL TTL；产物保留期；文件动作下发超时
# 仅启用已有校验器的格式；可按需增开 tsv，未知类型一律拒绝。
AGENT_FILE_EXTENSIONS = {s.strip().lower().lstrip('.') for s in os.environ.get(
    'AGENT_FILE_EXTENSIONS', 'csv,txt,pdf,docx,xlsx').split(',')}
AGENT_FILE_MAX_SIZE_MB = int(os.environ.get('AGENT_FILE_MAX_SIZE_MB', 50))
PROJECT_FILES_QUOTA_GB = int(os.environ.get('PROJECT_FILES_QUOTA_GB', 1))
AGENT_FILE_URL_TTL = int(os.environ.get('AGENT_FILE_URL_TTL', 300))
AGENT_ARTIFACT_RETENTION_DAYS = int(os.environ.get('AGENT_ARTIFACT_RETENTION_DAYS', 7))
AGENT_FILE_ACTION_TIMEOUT = int(os.environ.get('AGENT_FILE_ACTION_TIMEOUT', 300))

# ---- 录制创建 operation（#128 D1 批二）----
# 本地路径截止扫描超时（秒）：本地 worker 同步启动浏览器实测上界约 30-60s，10min
# 含正常录制的起步期（设计 §4.5；tech-plan 实测启动耗时后回填本注释——唯一遗留项）
RECORD_OPERATION_TIMEOUT = int(os.environ.get('RECORD_OPERATION_TIMEOUT', 600))
# 终态 operation 滚动清理保留期（天）：仅 closed/abandoned/failed 参与清理
RECORD_OPERATION_RETENTION_DAYS = int(
    os.environ.get('RECORD_OPERATION_RETENTION_DAYS', 7))

# #128 D2：合并 operation 租约与过期接管扫描周期（秒）
ELEMENT_MERGE_LEASE_SECONDS = int(os.environ.get('ELEMENT_MERGE_LEASE_SECONDS', 60))
ELEMENT_MERGE_SCAN_INTERVAL = int(os.environ.get('ELEMENT_MERGE_SCAN_INTERVAL', 30))

# US-ELEM-02：疑似重复元素扫描阈值（element_similarity 按 tag/文本/id/class 加权）
ELEMENT_DUPLICATE_THRESHOLD = float(
    os.environ.get('ELEMENT_DUPLICATE_THRESHOLD', '0.85'))

# ---- 大报表指标（US-METRICS-01）----
# 积累期阈值（has_data：样本数/跨度天数）、榜单上限（写死避免响应大小漂移）、日键滚动保留
MIN_METRICS_SAMPLES = int(os.environ.get('MIN_METRICS_SAMPLES', 10))
MIN_METRICS_DAYS = int(os.environ.get('MIN_METRICS_DAYS', 3))
METRICS_HEALTH_TOP_N = int(os.environ.get('METRICS_HEALTH_TOP_N', 10))
METRICS_STABILITY_TOP_N = int(os.environ.get('METRICS_STABILITY_TOP_N', 3))
METRICS_DAILY_KEY_RETENTION_DAYS = int(
    os.environ.get('METRICS_DAILY_KEY_RETENTION_DAYS', 91))


# ---- 执行引擎 ----
MAX_GLOBAL_RUNS = int(os.environ.get('MAX_GLOBAL_RUNS', os.cpu_count() or 4))  # 全局并发预算
EXECUTION_TIMEOUT_MINUTES = int(os.environ.get('EXECUTION_TIMEOUT_MINUTES', 30))  # 单任务超时
PLATFORM_BASE_URL = os.environ.get('PLATFORM_BASE_URL', 'http://127.0.0.1:8000')  # 客户端回连地址
REDIS_URL = os.environ.get('REDIS_URL', 'redis://127.0.0.1:6379/0')  # US-AGENT-01：执行队列/会话映射协调层（不可用时回退进程内实现）

# ---- Agent WS 通道（US-AGENT-03）----
# Channel layer 复用 US-AGENT-01 同一 Redis（拍板 #31）；单测进程强制内存 layer
CHANNEL_LAYERS_REDIS = {
    'default': {
        'BACKEND': 'channels_redis.core.RedisChannelLayer',
        'CONFIG': {'hosts': [REDIS_URL]},
    },
}
CHANNEL_LAYERS_IN_MEMORY = {
    'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'},
}
# 测试进程标记：单测不得连接开发/生产 Redis、不得挂一次性后台任务（AGENTS.md §3）
TESTING = 'test' in sys.argv
CHANNEL_LAYERS = CHANNEL_LAYERS_IN_MEMORY if TESTING else CHANNEL_LAYERS_REDIS
# Compose supplies REDIS_URL to every process. Isolate cached source data by key prefix.
if os.environ.get('REDIS_URL') and not TESTING:
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.redis.RedisCache',
                          'LOCATION': REDIS_URL, 'KEY_PREFIX': 'uitest-cache',
                          'OPTIONS': {'socket_connect_timeout': 1, 'socket_timeout': 1}}}
AGENT_HEARTBEAT_INTERVAL = int(os.environ.get('AGENT_HEARTBEAT_INTERVAL', 30))  # 心跳间隔（秒，下发给客户端）
AGENT_OFFLINE_AFTER = int(os.environ.get('AGENT_OFFLINE_AFTER', 90))  # 心跳超时判定（秒，L-2）
AGENT_HEARTBEAT_SCAN_INTERVAL = int(os.environ.get('AGENT_HEARTBEAT_SCAN_INTERVAL', 30))  # 超时扫描周期（秒）
AGENT_SESSION_MAP_TTL = int(os.environ.get('AGENT_SESSION_MAP_TTL', 3 * 60 * 60))  # 会话映射 TTL（秒）
AGENT_READY_TIMEOUT = int(os.environ.get('AGENT_READY_TIMEOUT', 30))  # 派发后等待 session_ready 的超时（秒）

# 请求体上限（BUG-027）：默认 2.5MB 会截断截图密集型 HTML 报告回传——
# --screenshot-mode all 全页截图约 0.5MB/张 × 上限 50 张，base64 内嵌后可达 ~37MB。
# 平台自有流量（Token 客户端通道 + 成员会话），且脚本上传本就允许 10MB，统一放宽到 50MB。
DATA_UPLOAD_MAX_MEMORY_SIZE = int(os.environ.get('DATA_UPLOAD_MAX_MEMORY_SIZE', 50 * 1024 * 1024))


# ---- 日志（执行链路关键事件可见） ----
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {'console': {'class': 'logging.StreamHandler'}},
    'root': {'handlers': ['console'], 'level': 'INFO'},
    'loggers': {
        'django.server': {'level': 'WARNING'},  # 保留请求日志，压制启动噪音
    },
}


# 报告存储根目录：相对路径解析到仓库根（与启动 CWD 无关）
REPORT_ROOT = BASE_DIR.parent / 'reports'


# ============ Django-Q2（AI 生成等长耗时异步任务，DB broker 免 Redis） ============
Q_CLUSTER = {
    'name': 'uitest',
    'workers': 2,               # 单实例 2 worker，避免与 run_scheduler 抢资源
    'timeout': 1800,            # 单任务超时 30min（与执行引擎一致）
    'retry': 1860,              # 超时后重试窗口（略大于 timeout）
    'max_attempts': 1,          # AI 生成失败不回重试（失败原因需人工确认）
    'compress': True,
    'save_limit': 500,          # 保留最近 500 条任务结果
    'queue_limit': 100,         # 队列上限，超出的任务写入失败
    'cpu_affinity': 1,
    'label': 'Django Q',
    'orm': 'default',           # 默认数据库作 broker，无需额外服务
    'catch_up': False,          # 不追赶错过的任务
    'poll': 1.0,                # 轮询间隔（秒）
    'bulk': 10,                 # 批量写入
    'ack_failure': True,        # 失败任务标记为失败而非重试
}
