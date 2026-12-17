from django.dispatch import Signal

# 项目删除前触发（子系统在此注册清理钩子：监控任务、残留进程等）
pre_delete_project = Signal()
# 项目删除后触发（供后续扩展：通知、审计等）
post_delete_project = Signal()

import logging  # noqa: E402

from django.db.models.signals import post_save  # noqa: E402
from django.dispatch import receiver  # noqa: E402

from apps.core.models import Project  # noqa: E402
from apps.core.token_service import generate_token  # noqa: E402

from django.contrib.auth.signals import user_logged_in
from django.utils import timezone

logger = logging.getLogger(__name__)


@receiver(user_logged_in)
def stamp_login(sender, request, user, **kwargs):
    if request is not None:
        profile = getattr(user, 'platform_account', None)
        request.session['platform_session_version'] = getattr(profile, 'session_version', 0)
        request.session['platform_login_time'] = int(timezone.now().timestamp())


@receiver(post_save, sender=Project)
def auto_create_ui_token(sender, instance, created, **kwargs):
    """项目创建后自动签发 UI 子系统 Token。"""
    if created:
        try:
            generate_token(instance.id, subsystem='ui', created_by=instance.owner)
        except Exception as e:
            logger.error(f"自动签发 Token 失败 (project={instance.id}): {e}")
