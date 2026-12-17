"""core 领域服务：项目级联删除等跨子系统编排（红线 R2：删除入口只在 core）。"""
import logging
import shutil
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.db import transaction

from apps.core.models import Project
from apps.core.signals import post_delete_project, pre_delete_project

logger = logging.getLogger(__name__)


@transaction.atomic
def delete_project(project_id, archive=True):
    """级联删除项目：signal 通知子系统清理 → 目录归档删除 → DB 级联删除。

    任一步失败整个事务回滚（DB 删除不发生），目录保留待人工处理。
    返回 True=删除成功，False=项目不存在（幂等）。
    """
    try:
        project = Project.objects.select_for_update().get(id=project_id)
    except Project.DoesNotExist:
        logger.warning(f"项目 {project_id} 不存在，跳过删除")
        return False

    # 1. 通知各子系统执行清理钩子（监控任务、残留进程等）
    pre_delete_project.send(sender=Project, instance=project)

    # 2. 文件系统：客户端目录先归档再删除
    client_dir = Path(settings.CLIENT_ROOT) / f'client_{project_id}'
    if client_dir.exists():
        if archive:
            archive_root = Path(settings.ARCHIVE_ROOT)
            archive_root.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            archive_path = archive_root / f'client_{project_id}_{stamp}'
            shutil.make_archive(str(archive_path), 'zip', client_dir)
            logger.info(f"已归档: {archive_path}.zip")
        shutil.rmtree(client_dir)
        logger.info(f"已删除目录: {client_dir}")

    # 3. 数据库删除（FK CASCADE 自动清理 配置/用例/元素/报告/Token）
    project.delete()

    # 4. 后置信号（审计/通知等扩展点）
    post_delete_project.send(sender=Project, instance=project)

    logger.info(f"项目 {project_id} 删除成功")
    return True
