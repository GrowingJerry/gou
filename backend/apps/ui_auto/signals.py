import logging

from django.conf import settings
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from apps.core.models import Project
from apps.core.signals import pre_delete_project
from apps.ui_auto.models import ProjectConfig

logger = logging.getLogger(__name__)


@receiver(post_save, sender=Project)
def create_ui_project_config(sender, instance, created, **kwargs):
    """项目创建时自动带出 UI 子系统配置（OneToOne）与 clients/client_<id>/ 目录。"""
    if created:
        ProjectConfig.objects.get_or_create(project=instance)
        from pathlib import Path
        from django.conf import settings
        # 预建客户端工作目录（脚本上传/执行输出落此；删除项目时级联清理）
        (Path(settings.CLIENT_ROOT) / f'client_{instance.id}' / 'cases').mkdir(
            parents=True, exist_ok=True)


@receiver(pre_delete_project, sender=Project)
def cleanup_ui_auto_resources(sender, instance, **kwargs):
    """项目删除前，清理 UI 自动化子系统的监控任务和残留进程。"""
    project_id = instance.id
    logger.info(f"清理 UI 自动化资源: project_id={project_id}")

    # 1. 移除 APScheduler 监控任务（调度器 P4 才实现，此处导入保护占位）
    try:
        from apps.ui_auto.scheduler import remove_job
        remove_job(project_id)
    except ImportError:
        pass

    # 2. 终止残留的 Playwright 客户端进程（psutil，跨平台；按 --case-id 反查归属，全量清理）
    try:
        from apps.ui_auto.services.process_manager import cleanup_stale_client_processes
        result = cleanup_stale_client_processes(project_id, orphans_only=False)
        if result['killed']:
            logger.info(f"项目删除清理客户端进程: {result['pids']}")
    except ImportError:
        logger.warning("psutil 未安装，跳过进程清理")

    # 3. 停止录制中的会话（回收录制浏览器，v1.1 1.4 审查 R2）
    # 录制浏览器带 --uitest-record-session 标签，不在 process_manager 的 --case-id 口径内
    # preparing 一并回收：否则项目删除后前置链仍可能在执行并写回已删除会话
    from apps.ui_auto.models import RecordSession
    from apps.ui_auto.recorder_views import recorder_service
    for session in RecordSession.objects.filter(
            project_id=project_id, status__in=('recording', 'preparing')):
        recorder_service.stop_session(session.id)
        logger.info(f"项目删除回收录制会话: session_id={session.id}, status={session.status}")


@receiver(post_delete, sender=Project)
def cleanup_project_metrics_cache(sender, instance, **kwargs):
    """项目删除后清理指标缓存键（US-METRICS-01）：best-effort，失败不阻塞删除。

    测试进程跳过（无 fakeredis 保护的项目删除用例不应触碰真实 Redis）；信号本身由
    ``test_metrics01`` 用 ``override_settings(TESTING=False)`` + fakeredis 覆盖。
    """
    if getattr(settings, 'TESTING', False):
        return
    from apps.ui_auto.services import metrics_service
    metrics_service.purge_project(instance.id)
