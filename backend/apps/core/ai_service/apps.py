from django.apps import AppConfig


class AIServiceConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.core.ai_service'
    label = 'ai_service'  # 与 core 区分（迁移/管理命令的 app label）
    verbose_name = 'AI 能力网关'
