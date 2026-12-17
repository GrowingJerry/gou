"""元素逻辑退役合并：预览、幂等 operation、租约恢复与历史 ID 解析。"""
import hashlib
import json
import logging
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.db.models.functions import Now
from django.utils import timezone

from apps.core.permissions import user_can_access_project
from apps.ui_auto.models import (
    Element, ElementChangeLog, ElementMergeOperation, RecordStep,
)
from apps.ui_auto.services.batch_pick_service import active_batch_pick_blockers
from apps.ui_auto.services.element_repair import build_impact
from apps.ui_auto.services.repick_service import RepickStateUnavailable

logger = logging.getLogger(__name__)

MAX_CHAIN_HOPS = 20
SCAN_BATCH_SIZE = 50


class MergeError(Exception):
    def __init__(self, message, *, http_status=409, reason='merge_blocked',
                 block_type='', details=None, error_code=''):
        super().__init__(message)
        self.http_status = http_status
        self.reason = reason
        self.block_type = block_type
        self.details = details or {}
        self.error_code = error_code


class OperationNotFound(MergeError):
    def __init__(self):
        super().__init__('合并 operation 不存在或无权访问', http_status=404)


class OperationFingerprintConflict(MergeError):
    def __init__(self):
        super().__init__('operation ID 已用于其他合并参数',
                         reason='operation_fingerprint_conflict')


class MergeChainError(MergeError):
    pass


def operation_payload(operation):
    data = {
        'operation_id': str(operation.id),
        'status': operation.status,
        'result': operation.result or {},
    }
    if operation.block_type:
        data['block_type'] = operation.block_type
    if operation.error_code:
        data['error_code'] = operation.error_code
    return data


def _fingerprint(user, project, source, target, source_version, target_version):
    canonical = json.dumps({
        'created_by': user.id,
        'project': project.id,
        'source': source.id,
        'target': target.id,
        'source_version': source_version,
        'target_version': target_version,
    }, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _lease_seconds():
    return int(getattr(settings, 'ELEMENT_MERGE_LEASE_SECONDS', 60))


def _activity_blockers(source, target):
    from apps.ui_auto.repick_views import repick_service

    element_ids = {source.id, target.id}
    blockers = active_batch_pick_blockers(source.project_id, element_ids)
    try:
        blockers.extend(repick_service.active_element_blockers(source.project_id, element_ids))
    except RepickStateUnavailable as exc:
        raise MergeError(str(exc), block_type='repick_state_unavailable') from exc
    return blockers


def merge_preview(source, target):
    impact = build_impact(source, strict_scripts=True)
    blockers = _activity_blockers(source, target)
    script_refs = impact.get('script_refs') or []
    if impact.get('script_scan_unavailable'):
        block_type = 'script_scan_unavailable'
    elif script_refs:
        block_type = 'script_refs'
    elif blockers:
        block_type = 'active_tasks'
    else:
        block_type = ''
    return {
        'source': {
            'id': source.id, 'name': source.name, 'method': source.method, 'value': source.value,
        },
        'target': {
            'id': target.id, 'name': target.name, 'method': target.method, 'value': target.value,
        },
        'source_version': source.locators_version,
        'target_version': target.locators_version,
        'impact': impact,
        'unbound_steps': max(RecordStep.objects.filter(
            element=source, session__project_id=source.project_id).count()
            - sum(len(case['steps']) for case in impact['cases']), 0),
        'active_tasks': blockers,
        'blocked': bool(block_type),
        'block_type': block_type,
        'block_reason': (
            '脚本引用扫描失败，无法确认合并影响面' if block_type == 'script_scan_unavailable'
            else f'用例 {"、".join(script_refs)} 的落盘脚本仍引用源元素 ID' if block_type == 'script_refs'
            else '源或目标元素存在未收口拾取任务' if block_type == 'active_tasks'
            else ''
        ),
    }


def _validate_active_pair(source, target, source_version=None, target_version=None):
    if source.id == target.id:
        raise MergeError('源元素与目标元素不能相同', http_status=400, block_type='invalid_pair')
    if source.project_id != target.project_id:
        raise OperationNotFound()
    if source.merged_into_id is not None:
        raise MergeError('源元素已退役', block_type='element_retired')
    if target.merged_into_id is not None:
        raise MergeError('目标元素已退役', block_type='element_retired')
    if source_version is not None and source.locators_version != source_version:
        raise MergeError('源元素版本已变化', block_type='version_conflict', details={
            'source_version': source.locators_version, 'target_version': target.locators_version,
        })
    if target_version is not None and target.locators_version != target_version:
        raise MergeError('目标元素版本已变化', block_type='version_conflict', details={
            'source_version': source.locators_version, 'target_version': target.locators_version,
        })


def _merge_business(source, target, user, operation=None):
    with transaction.atomic():
        if operation is not None:
            locked_operation = ElementMergeOperation.objects.select_for_update().get(pk=operation.pk)
            if locked_operation.status != 'pending' \
                    or locked_operation.lease_token != operation.lease_token:
                raise MergeError('合并 operation 租约已失效', error_code='stale_lease')
        elements = list(Element.objects.select_for_update()
                        .filter(id__in=sorted([source.id, target.id])).order_by('id'))
        if len(elements) != 2:
            raise OperationNotFound()
        by_id = {element.id: element for element in elements}
        source, target = by_id[source.id], by_id[target.id]
        _validate_active_pair(
            source, target,
            operation.source_version if operation else None,
            operation.target_version if operation else None,
        )
        impact = build_impact(source, strict_scripts=True)
        if impact.get('script_scan_unavailable'):
            raise MergeError('脚本引用扫描失败，无法确认合并影响面',
                             block_type='script_scan_unavailable')
        if impact.get('script_refs'):
            raise MergeError('落盘脚本仍引用源元素 ID', block_type='script_refs',
                             details={'script_refs': impact['script_refs']})
        blockers = _activity_blockers(source, target)
        if blockers:
            raise MergeError('源或目标元素存在未收口拾取任务',
                             block_type='active_tasks', details={'active_tasks': blockers})

        rebound_steps = (RecordStep.objects
                         .filter(element=source, session__project_id=source.project_id)
                         .update(element=target))
        log = ElementChangeLog.objects.create(
            element=target,
            element_name=target.name,
            project_id=target.project_id,
            action='merge',
            operator=user,
            old_method=source.method,
            old_value=source.value,
            new_method=target.method,
            new_value=target.value,
            confidence=1.0,
            source='manual',
            created_by=user,
            detail={
                'source_element_id': source.id,
                'source_element_name': source.name,
                'rebound_steps': rebound_steps,
                'bound_cases': impact['total_cases'],
                'operation_id': str(operation.id) if operation else None,
            },
        )
        source.merged_into = target
        source.retired_at = timezone.now()
        source.retired_by = user
        source.save(update_fields=['merged_into', 'retired_at', 'retired_by', 'updated_at'])
        result = {
            'rebound_steps': rebound_steps,
            'target_id': target.id,
            'source_id': source.id,
            'log_id': log.id,
            'merged_into': target.id,
        }
        if operation is not None:
            updated = (ElementMergeOperation.objects
                       .filter(pk=operation.pk, status='pending', lease_token=operation.lease_token)
                       .update(status='succeeded', result=result, finished_at=Now(),
                               updated_at=Now()))
            if updated != 1:
                raise MergeError('合并 operation 租约已失效', error_code='stale_lease')
            operation.result = result
            operation.status = 'succeeded'
            operation.finished_at = timezone.now()
    return result


def _acquire(operation, fingerprint):
    with transaction.atomic():
        current = ElementMergeOperation.objects.select_for_update().get(pk=operation.pk)
        if current.request_fingerprint != fingerprint:
            raise OperationFingerprintConflict()
        if current.status in ('succeeded', 'blocked'):
            return current, 'replay'
        if current.status == 'pending' and ElementMergeOperation.objects.filter(
                pk=current.pk, lease_expires_at__gt=Now()).exists():
            return current, 'pending'
        updated = (ElementMergeOperation.objects
                   .filter(pk=current.pk, lease_token=current.lease_token)
                   .filter(Q(status='failed') | Q(status='pending', lease_expires_at__lte=Now()))
                   .update(status='pending', lease_token=F('lease_token') + 1,
                           lease_expires_at=Now() + timedelta(seconds=_lease_seconds()),
                           attempt_count=F('attempt_count') + 1,
                           started_at=Now(), finished_at=None,
                           block_type='', error_code='', error_message=''))
        if updated != 1:
            return current, 'pending'
        current.refresh_from_db()
        return current, 'execute'


def _persist_outcome(operation, *, status, block_type='', error_code='', message='', result=None):
    with transaction.atomic():
        updated = (ElementMergeOperation.objects
                   .filter(pk=operation.pk, status='pending', lease_token=operation.lease_token)
                   .update(status=status, block_type=block_type, error_code=error_code,
                           error_message=message[:500], result=result if result is not None else {},
                           finished_at=Now()))
        if updated:
            operation.refresh_from_db()
        return updated


def _execute(operation):
    try:
        if operation.created_by is None or not user_can_access_project(
                operation.created_by, operation.project):
            raise MergeError('原创建者已无项目权限', http_status=403,
                             error_code='permission_revoked')
        source = Element.objects.get(id=operation.source_element_id)
        target = Element.objects.get(id=operation.target_element_id)
        result = _merge_business(source, target, operation.created_by, operation)
        return 200, operation_payload(operation)
    except Element.DoesNotExist:
        _persist_outcome(
            operation, status='failed', error_code='element_missing', message='源或目标元素不存在')
        return 404, operation_payload(operation)
    except MergeError as exc:
        if exc.http_status == 403:
            _persist_outcome(operation, status='failed', error_code=exc.error_code,
                             message=str(exc))
            return 403, operation_payload(operation)
        result = dict(exc.details)
        _persist_outcome(operation, status='blocked', block_type=exc.block_type,
                         error_code=exc.error_code, message=str(exc), result=result)
        return exc.http_status, operation_payload(operation)
    except Exception:  # noqa: BLE001 未知异常只留可重试失败，不暴露内部细节
        logger.exception(f'元素合并执行失败: operation={operation.id}')
        _persist_outcome(operation, status='failed', error_code='merge_failed',
                         message='合并执行失败，请重试')
        return 500, operation_payload(operation)


def confirm_merge(user, source, target, source_version, target_version, operation_id):
    fingerprint = _fingerprint(user, source.project, source, target,
                               source_version, target_version)
    created = False
    with transaction.atomic():
        try:
            operation = ElementMergeOperation.objects.select_for_update().get(pk=operation_id)
        except ElementMergeOperation.DoesNotExist:
            operation = None
        if operation is not None and (
                operation.created_by_id != user.id or operation.project_id != source.project_id):
            raise OperationNotFound()
        if operation is not None and operation.request_fingerprint != fingerprint:
            raise OperationFingerprintConflict()
        if operation is None:
            try:
                with transaction.atomic():
                    operation = ElementMergeOperation.objects.create(
                        id=operation_id,
                        created_by=user,
                        project=source.project,
                        source_element_id=source.id,
                        target_element_id=target.id,
                        source_version=source_version,
                        target_version=target_version,
                        request_fingerprint=fingerprint,
                        lease_expires_at=Now() + timedelta(seconds=_lease_seconds()),
                        lease_token=1,
                        attempt_count=1,
                        started_at=Now(),
                    )
                created = True
            except IntegrityError:
                operation = ElementMergeOperation.objects.get(pk=operation_id)
                if operation.created_by_id != user.id \
                        or operation.project_id != source.project_id:
                    raise OperationNotFound() from None
                if operation.request_fingerprint != fingerprint:
                    raise OperationFingerprintConflict() from None
    if created:
        return _execute(operation)
    operation, action = _acquire(operation, fingerprint)
    if action == 'replay':
        return (200 if operation.status == 'succeeded' else 409), operation_payload(operation)
    if action == 'pending':
        return 202, operation_payload(operation)
    return _execute(operation)


def get_operation(user, operation_id):
    operation = (ElementMergeOperation.objects
                 .filter(pk=operation_id, created_by=user)
                 .select_related('project', 'created_by')
                 .first())
    if operation is None or not user_can_access_project(user, operation.project):
        raise OperationNotFound()
    return 200, operation_payload(operation)


def scan_expired_operations():
    operation_ids = list(ElementMergeOperation.objects
                         .filter(status='pending', lease_expires_at__lte=Now())
                         .order_by('lease_expires_at', 'id')
                         .values_list('id', flat=True)[:SCAN_BATCH_SIZE])
    outcomes = []
    for operation_id in operation_ids:
        try:
            operation = ElementMergeOperation.objects.get(pk=operation_id)
            operation, action = _acquire(operation, operation.request_fingerprint)
            if action == 'execute':
                outcomes.append(_execute(operation))
        except Exception:  # noqa: BLE001 单条失败不中断整轮
            logger.exception(f'过期合并 operation 接管失败: operation={operation_id}')
    return outcomes


def resolve_element(element_id, project_id):
    current = Element.objects.filter(id=element_id, project_id=project_id).first()
    if current is None:
        return None
    visited = set()
    for _ in range(MAX_CHAIN_HOPS):
        if current.id in visited:
            raise MergeChainError('元素合并链存在环')
        visited.add(current.id)
        if current.merged_into_id is None:
            return current
        next_element = current.merged_into
        if next_element is None or next_element.project_id != project_id:
            raise MergeChainError('元素合并链断裂或跨项目')
        current = next_element
    raise MergeChainError('元素合并链超过跳数上限')
