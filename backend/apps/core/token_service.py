"""ApiToken 签发/吊销/校验服务（红线 R1：Token 逻辑只在 core）。"""
import hashlib
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone

from apps.core.models import ApiToken, Project

logger = logging.getLogger(__name__)

SUBSYSTEM_CHOICES = ['ui', 'api', 'perf']

LONG_TOKEN_DAYS = 90          # 长期 Token（客户端下载/项目初始化）有效期
RUN_TOKEN_BUFFER_MINUTES = 30  # #53：执行临时 Token 有效期 = 任务超时 + 本缓冲


def generate_token(project_id: int, subsystem: str = 'ui', created_by: User = None,
                   deactivate_existing: bool = True, run_id: int = None) -> str:
    """签发新 Token：生成 32 字节随机明文，SHA-256 哈希入库，明文仅本次返回。

    deactivate_existing=False 用于平台拉起客户端的临时令牌：不影响已下发的长期 Token，
    且有效期缩为任务超时+缓冲（#53，默认 30+30=60 分钟）；run_id 绑定该次运行，
    run 进终态时由 ExecutionService.transition_status 即时吊销。
    """
    if subsystem not in SUBSYSTEM_CHOICES:
        raise ValueError(f"subsystem 必须是 {SUBSYSTEM_CHOICES} 之一")

    project = Project.objects.get(id=project_id)
    raw_token = secrets.token_urlsafe(32)  # 约 43 字符
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    if deactivate_existing:
        expired_at = timezone.now() + timedelta(days=LONG_TOKEN_DAYS)
    else:
        timeout_minutes = getattr(settings, 'EXECUTION_TIMEOUT_MINUTES', 30)
        expired_at = timezone.now() + timedelta(minutes=timeout_minutes + RUN_TOKEN_BUFFER_MINUTES)

    with transaction.atomic():
        if deactivate_existing:
            # 同项目同子系统的旧 Token 先置失效（滚动签发）
            revoke_tokens_by_project(project_id, subsystem=subsystem)
        ApiToken.objects.create(
            token_hash=token_hash,
            project=project,
            subsystem=subsystem,
            is_active=True,
            expired_at=expired_at,
            run_id=run_id,
            created_by=created_by,
        )

    logger.info(f"Token 已签发: project_id={project_id}, subsystem={subsystem}, "
                f"run_id={run_id}, expires_at={expired_at}")
    return raw_token


def revoke_token_by_hash(token_hash: str) -> bool:
    """按哈希值吊销 Token。"""
    now = timezone.now()
    count = ApiToken.objects.filter(token_hash=token_hash, is_active=True).update(
        is_active=False, revoked_at=now, updated_at=now)
    logger.info('按哈希吊销 Token: count=%s', count)
    return bool(count)


def revoke_tokens_by_project(project_id: int, subsystem: str = None) -> int:
    """吊销指定项目的所有 Token（可按子系统过滤），返回吊销数量。"""
    qs = ApiToken.objects.filter(project_id=project_id, is_active=True)
    if subsystem:
        qs = qs.filter(subsystem=subsystem)
    now = timezone.now()
    count = qs.update(is_active=False, revoked_at=now, updated_at=now)
    logger.info(f"已吊销 {count} 个 Token (project={project_id}, subsystem={subsystem})")
    return count


def revoke_tokens_by_run(run_id: int) -> int:
    """吊销绑定指定 run 的执行临时 Token（#53：run 进终态即调），返回吊销数量。"""
    now = timezone.now()
    count = ApiToken.objects.filter(run_id=run_id, is_active=True).update(
        is_active=False, revoked_at=now, updated_at=now)
    if count:
        logger.info(f"已吊销 {count} 个 run 绑定 Token (run_id={run_id})")
    return count


def verify_token(raw_token: str):
    """验证明文 Token 并记录成功验证时间；无效返回 None，不更新使用时间。"""
    if not raw_token:
        return None
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    with transaction.atomic():
        try:
            token = ApiToken.objects.select_for_update().get(
                token_hash=token_hash, is_active=True)
        except ApiToken.DoesNotExist:
            return None
        now = timezone.now()
        if token.expired_at <= now:
            return None
        if not ApiToken.objects.filter(
            pk=token.pk, is_active=True, expired_at__gt=now,
        ).update(last_used_at=now):
            return None
        token.last_used_at = now
        return token
