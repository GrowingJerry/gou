"""Durably reserve a bounded read budget before contacting even the lease health endpoint."""

import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import timedelta
from hashlib import sha256
from time import sleep
from uuid import UUID

from django.db import OperationalError, connection, transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.api_test.contract_runner import ContractTarget
from apps.core.models import Project
from apps.test_mgmt import delivery
from apps.test_mgmt.delivery_models import DeliveryUse
from apps.test_mgmt.models import ActionReceipt
from apps.test_mgmt.project_policy import project_policy
from apps.core.permissions import can_operate_project
from apps.test_mgmt.resources import LIMITS

from .models import PerfRun, PerfScenario
from .runner import measure_reads
from .upstream import LinkError, plan_for, remaining, require, source_run

logger = logging.getLogger(__name__)


def sqlite_contention(exc):
    code = getattr(exc.__cause__, 'sqlite_errorcode', 0)
    return connection.vendor == 'sqlite' and (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def check_capacity(scenario):
    require(scenario.engine == 'http' and scenario.status == 'ready' and all(
        LIMITS[k][0] <= getattr(scenario, k) <= LIMITS[k][1] for k in ('users', 'ramp_up_seconds', 'duration_seconds'))
        and scenario.ramp_up_seconds <= scenario.duration_seconds, '性能场景超出当前受限执行容量')


def selection(data):
    upstream = data['upstream']
    if (set(data) != {'id', 'upstream'} or type(data['id']) is not int or not 0 < data['id'] < 2**63
            or not isinstance(upstream, dict) or set(upstream) != {'kind', 'id'}
            or upstream['kind'] not in ('manual', 'contract') or type(upstream['id']) is not int
            or not 0 < upstream['id'] < 2**63):
        raise LinkError('联动仅接受性能场景编号、上游类型和正整数运行编号', 400)
    return upstream['kind'], upstream['id']


def replay(run):
    if run.status in ('passed', 'failed') and run.report_id:
        return {'run_id': run.pk, 'report_id': run.report_id, 'status': run.status}
    pending = run.status == 'running' and run.created_at > timezone.now() - timedelta(minutes=3)
    raise LinkError('原联动仍在处理或结果待核对，请查看运行记录，不要重试',
                    data={'run_id': run.pk, 'state': 'processing' if pending else 'unconfirmed'})


def _runs(project, kind, pk):
    return PerfRun.objects.filter(scenario__project=project, upstream_kind=kind, upstream_id=pk)


def _claim(project, user, scenario_id, kind, pk, key, fingerprint):
    with transaction.atomic():
        # Serialize reservations for all scenarios sharing an upstream. On SQLite take the write
        # lock on a perf table, not core_project (other requests must still be able to authenticate).
        if connection.vendor == 'sqlite':
            PerfScenario.objects.filter(project=project, pk=scenario_id).update(name=F('name'))
        project = Project.objects.select_for_update().get(pk=project.pk)
        controlled, archived = project_policy(project)
        if controlled or not can_operate_project(user, project):
            raise LinkError('此项目不允许执行联动', 403)
        require(not archived, '项目已归档')
        scenario = PerfScenario.objects.get(project=project, pk=scenario_id)
        ledger = _runs(project, kind, pk)
        receipts = ActionReceipt.objects.filter(project=project)
        prior = ledger.filter(scenario=scenario).first()
        if key is not None:
            receipt, created = receipts.get_or_create(project=project, owner=user, key=key, defaults={'fingerprint': fingerprint})
            if receipt.fingerprint != fingerprint:
                raise LinkError('提交标识已用于其他操作')
            if created:
                receipts = receipts.exclude(pk=receipt.pk)
        if prior:
            return None, replay(prior)
        # Old versions silently ran independent perf even with upstream in the body. Such a receipt
        # (including one with a lost response) cannot prove a linked result or safely authorize a new send.
        if receipts.filter(fingerprint=fingerprint).filter(Q(http_status=None) | Q(http_status__lt=300)).exists():
            raise LinkError('原回执没有可核对的联动运行，不能重试', data={'state': 'unconfirmed'})
        source = source_run(project, kind, pk)
        check_capacity(scenario)
        plan = plan_for(source, scenario.endpoint)
        require(not PerfRun.objects.filter(scenario__project=project, scenario__endpoint=scenario.endpoint,
                                           upstream_kind__isnull=False, status='running').exists(), '目标已有性能联动在执行')
        previous, available = remaining(plan, ledger)
        lease_cost = int(plan.submission is not None)
        limit = min(available - lease_cost, scenario.users * 25)
        require(limit > 0, '整链请求预算已用尽')
        plan.provenance['budget'].update(previous_perf_calls=previous, sample_limit=limit, lease_calls=lease_cost)
        if plan.submission is not None:
            plan.provenance['lease'] = {'state': 'requested'}
        run = PerfRun.objects.create(scenario=scenario, status='running', created_by=user, upstream_kind=kind,
                                     upstream_id=pk, reserved_calls=limit + lease_cost, provenance=plan.provenance)
        return run, plan


@contextmanager
def _headers(project, user, run, plan):
    if plan.submission is None:
        yield {}
        return
    try:
        sub, lease = delivery.claim_use(project, plan.submission.pk, user, f'性能联动 #{run.pk}')
    except delivery.DeliveryError:
        run.provenance['lease'] = {'state': 'not_acquired'}
        PerfRun.objects.filter(pk=run.pk).update(provenance=run.provenance)
        raise
    evidence = run.provenance['lease'] = {'id': lease.pk, 'state': 'active'}
    try:
        PerfRun.objects.filter(pk=run.pk).update(provenance=run.provenance)
        require(sub.actual_sha == run.provenance['actual_sha'] and sub.environment_id == run.provenance['environment_id'],
                '租约版本与上游不符')
        require(delivery.active_uses(sub.environment).filter(pk=lease.pk, submission=sub, user=user, manual=False).exists(),
                '送测环境租约已失效')
        yield ContractTarget(project.pk, sub.access_url, delivery.environment_headers(sub)).headers
    finally:
        DeliveryUse.objects.filter(pk=lease.pk, ended_at=None).update(ended_at=timezone.now())
        evidence['state'] = 'released'
        PerfRun.objects.filter(pk=run.pk).update(provenance=run.provenance)


def run_linked(project, user, data, publish_report, *, key=None):
    kind, pk = selection(data)
    if key is not None:
        try:
            key = UUID(key)
        except ValueError:
            raise LinkError('提交标识无效', 400) from None
    fingerprint = sha256(json.dumps(['perf', data], sort_keys=True).encode()).hexdigest()
    # Shared-cache SQLite can report LOCKED immediately instead of honoring busy_timeout. Only
    # retry a rolled-back, local reservation; this loop contains no lease or external I/O.
    for retry in range(5):
        try:
            run, plan = _claim(project, user, data['id'], kind, pk, key, fingerprint)
            break
        except OperationalError as exc:
            if not sqlite_contention(exc):
                raise
            if retry == 4:
                raise LinkError('正在认领联动，请核对执行记录', data={'state': 'processing'}) from None
            sleep(0.01 * (retry + 1))
    if run is None:
        return plan
    try:
        with _headers(project, user, run, plan) as headers:
            scenario = PerfScenario.objects.get(project=project, pk=run.scenario_id)
            check_capacity(scenario)
            require(all(getattr(scenario, k) == getattr(run.scenario, k) for k in
                        ('endpoint', 'users', 'duration_seconds', 'ramp_up_seconds')), '性能场景已变化')
            current = plan_for(source_run(project, kind, pk), scenario.endpoint)
            result = measure_reads(scenario, current.reads, run.provenance['budget']['sample_limit'],
                                   headers=headers, row_ids=run.provenance['sample']['row_ids'])
        m = result['metrics']
        with transaction.atomic():
            report = publish_report(user, project, 'perf', run.scenario.name, run.pk, m['total'], m['passed'],
                                    m['duration_ms'], {**result, 'provenance': run.provenance})
            PerfRun.objects.filter(pk=run.pk).update(**result, report=report, provenance=run.provenance,
                                                     reserved_calls=m['total'] + run.provenance['budget']['lease_calls'],
                                                     updated_at=timezone.now())
            outcome = {'run_id': run.pk, 'report_id': report.pk, 'status': result['status']}
            if key is not None:
                ActionReceipt.objects.filter(project=project, owner=user, key=key).update(
                    http_status=200, response={'code': 0, 'message': 'ok', 'data': outcome})
        return outcome
    except Exception as exc:
        # The remote side or report commit may already have succeeded. Never release the budget or redispatch.
        logger.warning('性能联动结果待核对 run_id=%s error_type=%s', run.pk, type(exc).__name__)
        expected = isinstance(exc, (ValueError, OSError)) or (isinstance(exc, OperationalError) and sqlite_contention(exc))
        try:
            marked = PerfRun.objects.filter(pk=run.pk, status='running').update(status='unconfirmed', updated_at=timezone.now())
            if expected and not marked:  # The first commit might already contain the terminal result.
                return replay(PerfRun.objects.get(pk=run.pk))
        except OperationalError as recovery_error:
            if not sqlite_contention(recovery_error):
                raise
            # Even when bookkeeping is still locked, the pre-I/O reservation is durable.
        if not expected:
            raise
        raise LinkError('联动回执待核对，请查看运行记录，不要重试', data={'run_id': run.pk, 'state': 'unconfirmed'}) from exc
