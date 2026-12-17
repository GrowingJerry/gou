"""录制创建编排 operation 服务（#128 D1 批二）。

边界（设计 record-create-operation-2026-10-28 §四）：operation 管「创建编排生命
周期」，attempt 管「前置执行生命周期」——operation 收口只看会话终态，attempt 内部
迁移（含 cleaned/lost）不改 operation（D-6）。全部状态迁移
``filter(status=当前).update(...)`` 条件写（prep_attempt 同款纪律）。

认领三信号（§4.5）一律 Redis 承载（waitress/asgi/scheduler 多进程共享，不落进程
内缓存）：①created_by 的 WS 订阅在线（consumers 生命周期写标记）；②详情端点同用户
轮询心跳；③operation 最近 CAS 迁移时间戳。三者滑动窗口 60s。Redis 不可用时扫描
整体跳过（安全侧：宁可用 3h sweeper 慢兜底也不把「无信号」误判成可清理）。

L4/A4（started→closed）同样由扫描周期重判（会话终态/已删除/放弃），不侵入
stop/generate/prep_failed/看门狗——四条派发路径与会话级端点语义保持逐字节不变。
"""

import json
import logging
import uuid
from hashlib import sha256

from django.conf import settings
from django.db import IntegrityError
from django.utils import timezone

from apps.ui_auto.models import RecordSessionOperation

logger = logging.getLogger(__name__)

# 认领信号滑动窗口（秒）：三信号键的统一 TTL
CLAIM_WINDOW_SECONDS = 60
# 本地路径默认截止（秒）：settings 可配（RECORD_OPERATION_TIMEOUT）
DEFAULT_OPERATION_TIMEOUT_SECONDS = 600
# 补偿核对失败的有界退避：attempts 达到上限后保持 compensating 不置终态（不伪称
# cleaned），交由后续扫描/人工介入；每轮 attempts+1，重试所需会话年龄按 2^n 指数放宽
MAX_COMPENSATE_ATTEMPTS = 3
# 终态 operation 滚动清理保留期（天）
OPERATION_RETENTION_DAYS = 7

SESSION_TERMINAL_STATUSES = ('stopped', 'generated')

WS_CLAIM_PREFIX = 'operation:wsclaim:'
POLL_CLAIM_PREFIX = 'operation:claim:'
CAS_TOUCH_PREFIX = 'operation:cas:'


def operation_timeout_seconds() -> int:
    return int(getattr(settings, 'RECORD_OPERATION_TIMEOUT',
                       DEFAULT_OPERATION_TIMEOUT_SECONDS))


# ---------------- 认领三信号（读写） ----------------

def _redis():
    from apps.ui_auto.services.redis_runtime import get_client, is_available
    if not is_available():
        return None
    return get_client()


def _same_user(client, key, user_id) -> bool:
    try:
        return bool(user_id) and str(client.get(key) or '') == str(user_id)
    except Exception:
        return False


def mark_ws_claim(session_id, user_id):
    """信号①：created_by 的 WS 订阅 connect（disconnect 由消费者删标记）。"""
    client = _redis()
    if client is None:
        return
    try:
        client.set(f'{WS_CLAIM_PREFIX}{session_id}', str(user_id),
                   ex=CLAIM_WINDOW_SECONDS)
    except Exception as e:
        logger.debug(f'operation WS 认领标记写入失败（忽略）: {e}')


def clear_ws_claim(session_id, user_id):
    client = _redis()
    if client is None:
        return
    try:
        key = f'{WS_CLAIM_PREFIX}{session_id}'
        if str(client.get(key) or '') == str(user_id):
            client.delete(key)
    except Exception as e:
        logger.debug(f'operation WS 认领标记清除失败（忽略）: {e}')


def mark_poll_claim(session_id, user_id):
    """信号②：详情端点同用户轮询心跳（60s 滑窗）。"""
    client = _redis()
    if client is None:
        return
    try:
        client.set(f'{POLL_CLAIM_PREFIX}{session_id}', str(user_id),
                   ex=CLAIM_WINDOW_SECONDS)
    except Exception as e:
        logger.debug(f'operation 轮询心跳写入失败（忽略）: {e}')


def touch_cas(operation_id):
    """信号③：任何条件写迁移视为瞬态活跃（60s 滑窗，防误判）。"""
    client = _redis()
    if client is None:
        return
    try:
        client.set(f'{CAS_TOUCH_PREFIX}{operation_id}',
                   str(timezone.now().timestamp()), ex=CLAIM_WINDOW_SECONDS)
    except Exception as e:
        logger.debug(f'operation CAS 触点写入失败（忽略）: {e}')


def has_active_claim(operation) -> bool:
    """认领 = 三信号之或（§4.5）。信号①②须为 created_by 本人；信号③不限。"""
    client = _redis()
    if client is None:
        # 扫描入口已整体跳过；此处为循环中途 Redis 掉线的窄窗口——按「有认领」
        # 保守跳过（安全侧，与 except 分支一致），后果上限是晚一轮再判
        return True
    try:
        if operation.session_id:
            if _same_user(client, f'{WS_CLAIM_PREFIX}{operation.session_id}',
                          operation.created_by_id):
                return True
            if _same_user(client, f'{POLL_CLAIM_PREFIX}{operation.session_id}',
                          operation.created_by_id):
                return True
        return client.exists(f'{CAS_TOUCH_PREFIX}{operation.operation_id}') == 1
    except Exception as e:
        logger.warning(f'operation 认领判定异常（按无认领处理前先保守跳过）: {e}')
        return True  # Redis 抖动时不清理（安全侧），下轮重判


# ---------------- 指纹与登记（幂等 / 异指纹 409） ----------------

FINGERPRINT_KEYS = (
    'name', 'host', 'mode', 'screenshot_all', 'retry_count',
    'ignore_https_errors', 'viewport', 'auth_profile', 'agent', 'pre_cases',
    'case_id',
)


def compute_fingerprint(payload: dict) -> str:
    """创建参数规范化 JSON 的 sha256；operation_id 本身不参与（红线）。"""
    normalized = {
        key: payload.get(key)
        for key in FINGERPRINT_KEYS if key in payload
    }
    blob = json.dumps(normalized, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), default=str)
    return sha256(blob.encode('utf-8')).hexdigest()


def register_operation(*, project, user, executor, agent, operation_id,
                       payload):
    """operation get_or_create + 指纹/归属核对（§五.2）。

    返回 ``(operation, conflict)``：conflict 为 None 表示可继续创建；'fingerprint'
    /'ownership' 由视图层映射 409（指纹 409 响应携带 data.reason='fingerprint'，
    前端仅对该标识换新 id 重交）。并发首建撞唯一索引的输家重查返回现状——同 id
    同参为幂等、异参为指纹冲突，单赢家语义与 TC-O5 一致。
    """
    fingerprint = compute_fingerprint(payload)
    try:
        operation = RecordSessionOperation.objects.filter(
            operation_id=operation_id).first()
        if operation is None:
            try:
                operation = RecordSessionOperation.objects.create(
                    operation_id=operation_id, project=project, created_by=user,
                    executor=executor, agent=agent,
                    request_fingerprint=fingerprint, status='pending')
            except IntegrityError:
                # 并发首建竞态：唯一索引判定单赢家，输家重查走幂等/指纹核对
                operation = RecordSessionOperation.objects.filter(
                    operation_id=operation_id).first()
    except Exception as e:
        logger.warning(f'operation 登记失败: {e}')
        return None, 'register'
    if operation is None:
        return None, 'register'
    if operation.request_fingerprint != fingerprint:
        return operation, 'fingerprint'
    if operation.project_id != project.id or operation.created_by_id != user.id:
        # 同 operation_id 跨项目/跨用户 = 冲突（标签页 ID 不能代替授权）
        return operation, 'ownership'
    touch_cas(operation.operation_id)
    return operation, None


# ---------------- 状态迁移（条件写，L1-L8 / A1-A5） ----------------

def _cas_update(operation_id, from_status, to_status, **extra):
    updated = RecordSessionOperation.objects.filter(
        operation_id=operation_id, status=from_status).update(
        status=to_status, updated_at=timezone.now(), **extra)
    if updated:
        touch_cas(operation_id)
    return bool(updated)


def mark_dispatched(operation) -> bool:
    return _cas_update(operation.operation_id, 'pending', 'dispatched')


def mark_failed(operation, cleanup_result=None) -> bool:
    updated = RecordSessionOperation.objects.filter(
        operation_id=operation.operation_id,
        status__in=('pending', 'dispatched')).update(
        status='failed', updated_at=timezone.now(),
        cleanup_result=cleanup_result)
    if updated:
        touch_cas(operation.operation_id)
    return bool(updated)


def mark_started(operation) -> bool:
    # 幂等：agent reused 受理时可能已是 started（0 行=非 pending/dispatched，忽略）
    updated = RecordSessionOperation.objects.filter(
        operation_id=operation.operation_id,
        status__in=('pending', 'dispatched')).update(
        status='started', updated_at=timezone.now())
    if updated:
        touch_cas(operation.operation_id)
    return bool(updated)


def mark_closed(operation, result=None) -> bool:
    cleanup = {'normal_finish': True, 'finished_at': timezone.now().isoformat()}
    if result:
        cleanup.update(result)
    return _cas_update(operation.operation_id, 'started', 'closed',
                       cleanup_result=cleanup)


def start_compensation(operation) -> bool:
    """L5/L8：started/pending/dispatched/failed 挂进行中会话 → compensating。"""
    updated = RecordSessionOperation.objects.filter(
        operation_id=operation.operation_id,
        status__in=('started', 'pending', 'dispatched', 'failed')).update(
        status='compensating', updated_at=timezone.now())
    if updated:
        touch_cas(operation.operation_id)
    return bool(updated)


def _compensate_result(operation, stop_ok, resource_cleaned, last_error=''):
    attempts = ((operation.cleanup_result or {}).get('attempts') or 0)
    return {
        'stop_ok': bool(stop_ok),
        'resource_cleaned': bool(resource_cleaned),
        'attempts': attempts + 1,
        'last_error': last_error or '',
        'finished_at': timezone.now().isoformat(),
    }


def mark_abandoned(operation, *, stop_ok, resource_cleaned, last_error='') -> bool:
    result = _compensate_result(operation, stop_ok, resource_cleaned, last_error)
    updated = RecordSessionOperation.objects.filter(
        operation_id=operation.operation_id, status='compensating').update(
        status='abandoned', cleanup_result=result, updated_at=timezone.now())
    if updated:
        touch_cas(operation.operation_id)
    return bool(updated)


def record_compensate_retry(operation, *, stop_ok, last_error='') -> bool:
    """L7：核对未过 → 留在 compensating，attempts/last_error 留痕，不置终态。"""
    result = _compensate_result(operation, stop_ok, False, last_error)
    return _cas_update(operation.operation_id, 'compensating', 'compensating',
                       cleanup_result=result)


# ---------------- 截止扫描（任务书 1.7；L5→L6/L7、L8、A4/L4、7 天清理） ----------------

def scan_operations(now=None) -> dict:
    """周期任务入口：收口（A4/L4）→ 本地补偿（L5/L8）→ 终态 7 天滚动清理。

    仅 executor=local 进入补偿（Agent 路径无服务端资源可泄漏，D-2）；Redis 不可用
    时整体跳过（认领信号不可读时不做「无认领」判定）。
    """
    from apps.ui_auto.services import recorder_service
    now = now or timezone.now()
    stats = {'closed': 0, 'compensating': 0, 'abandoned': 0, 'retried': 0,
             'failed': 0, 'purged': 0, 'skipped_no_redis': 0}
    if _redis() is None:
        stats['skipped_no_redis'] = 1
        return stats

    started = RecordSessionOperation.objects.filter(
        status__in=('started', 'failed')).select_related('session')
    for operation in started:
        session = operation.session
        if session is None or session.status in SESSION_TERMINAL_STATUSES:
            if mark_closed(operation):
                stats['closed'] += 1
        elif (session.status == 'prep_failed'
                and not has_active_claim(operation)
                and _stale(operation, now)):
            # prep_failed 后用户处置完毕（无认领+超时）：无浏览器资源可清，直接收口；
            # 用户 prep-retry 期间必然有页面信号，不会提前闭合
            if mark_closed(operation, result={'prep_failed_settled': True}):
                stats['closed'] += 1

    timeout = operation_timeout_seconds()
    # 创建后派发前进程崩溃的遗留（§六）：pending/dispatched 且无会话 → 直接 failed
    for operation in RecordSessionOperation.objects.filter(
            executor='local', status__in=('pending', 'dispatched'),
            session__isnull=True):
        if _stale(operation, now, timeout) and not has_active_claim(operation):
            if mark_failed(operation):
                stats['failed'] += 1
    # 本地路径截止补偿（L5/L8）：started（离页/超时）、pending/dispatched/failed
    # （派发失败或崩溃遗留）且挂着进行中会话的 operation
    candidates = RecordSessionOperation.objects.filter(
        executor='local',
        status__in=('started', 'pending', 'dispatched', 'compensating', 'failed'),
    ).exclude(session=None).select_related('session')
    for operation in candidates:
        if not _stale(operation, now, timeout):
            continue
        if has_active_claim(operation):
            continue  # 用户重开页面恢复信号即退出候选（§4.5），下一轮重判
        session = operation.session
        if session.status not in ('recording', 'preparing'):
            continue  # 非进行中会话无需补偿（终态收口归上面 started/failed 循环）
        if operation.status != 'compensating':
            if not start_compensation(operation):
                continue
            operation.refresh_from_db()
            stats['compensating'] += 1
        attempts = ((operation.cleanup_result or {}).get('attempts') or 0)
        if attempts >= MAX_COMPENSATE_ATTEMPTS:
            continue  # 有界退避耗尽：不置终态，等资源消失后由后续轮次核对
        stop_ok = recorder_service.RecordSessionService().stop_session(
            session.id)
        verify = recorder_service.RecordSessionService().verify_session_processes_cleaned(
            session.id)
        if verify.get('ok'):
            if mark_abandoned(operation, stop_ok=stop_ok,
                              resource_cleaned=True):
                stats['abandoned'] += 1
        else:
            record_compensate_retry(operation, stop_ok=stop_ok,
                                    last_error='进程标签或会话映射未清除')
            stats['retried'] += 1

    cutoff = now - timezone.timedelta(days=int(
        getattr(settings, 'RECORD_OPERATION_RETENTION_DAYS',
                OPERATION_RETENTION_DAYS)))
    stats['purged'], _ = RecordSessionOperation.objects.filter(
        status__in=('closed', 'abandoned', 'failed'),
        created_at__lt=cutoff).delete()
    return stats


def _stale(operation, now, timeout=None) -> bool:
    timeout = timeout or operation_timeout_seconds()
    attempts = ((operation.cleanup_result or {}).get('attempts') or 0)
    # 指数退避：attempts 越多，要求距上次迁移越久（2^n 上限 8 倍）
    aged = timeout * min(2 ** min(attempts, 3), 8)
    age = (now - operation.updated_at).total_seconds()
    return age >= aged


def new_operation_id() -> str:
    return str(uuid.uuid4())
