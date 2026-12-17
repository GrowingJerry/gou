from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = 'apps.core'

    def ready(self):
        import apps.core.signals  # noqa: F401 注册删除/签发信号
