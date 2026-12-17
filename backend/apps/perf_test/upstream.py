"""Side-effect-free eligibility checks, shared by run readers and the execution gate."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Sum

from apps.api_test.models import ApiRun, ContractRun
from apps.api_test.perf_inputs import digest
from apps.api_test.runner import check_target, unmanaged_urls
from apps.test_mgmt import delivery
from apps.test_mgmt.factory import CALL_LIMIT
from apps.test_mgmt.factory_models import FactoryRun
from apps.test_mgmt.gitlab_delivery import DeliveryError

from .models import PerfRun


class LinkError(DeliveryError):
    def __init__(self, message, status=409, data=None):
        super().__init__(message, status)
        self.data = data


def require(condition, message='上游未显式通过、缺少可核实的执行快照或预算不足'):
    if not condition:
        raise LinkError(message)


def source_run(project, kind, pk):
    if kind == 'manual':
        return ApiRun.objects.select_related('environment', 'collection__project').get(collection__project=project, pk=pk)
    return ContractRun.objects.select_related('revision', 'report', 'scenario__project').get(scenario__project=project, pk=pk)


def approved_read(project_id, base, read):
    url = read['url']
    uri = urlsplit(url)
    path = uri.path
    if (not uri.hostname or uri.username is not None or uri.password is not None or read['method'] != 'GET'
            or not url.startswith(base.rstrip('/') + '/') or not url.isascii()
            or not re.fullmatch(r'[a-zA-Z0-9_.~/-]*', path) or '//' in path or {'.', '..'}.intersection(path.split('/'))
            or any(c.isspace() or ord(c) < 32 or c in '\\?#' for c in url)):
        return False
    try:
        # A contract grant for /orders/{id} is not permission to load-test all concrete order URLs.
        check_target(project_id, url, 'GET')
        if read['grant_url'] != url:
            check_target(project_id, read['grant_url'], 'GET')
    except (TypeError, ValueError, AttributeError):
        return False
    return True


@dataclass
class Plan:
    project: object
    reads: list
    provenance: dict
    available: int
    submission: object = None


def _plan(run, endpoint):
    snap = run.perf_snapshot
    require(run.status == 'passed' and isinstance(snap, dict) and snap.get('format') == 1)
    require(snap['digest'] == digest({k: v for k, v in snap.items() if k not in ('digest', 'format')}))
    costs, source, sample = snap['costs'], snap['source'], snap['sample']
    require(set(costs) == {'prepare', 'api', 'health'} and all(type(v) is int and v >= 0 for v in costs.values()))
    spent = sum(costs.values())
    require(0 < costs['api'] <= spent < CALL_LIMIT and bool(sample['row_ids']))
    base = snap['base_url']
    submission = None
    if isinstance(run, ApiRun):
        kind, project, env = 'manual', run.collection.project, run.environment
        require(run.passed == run.total == costs['api'] and not run.failed and not costs['prepare'] and not costs['health'])
        checks = run.summary['checks']
        require(len(checks) == run.total and all(c.get('passed') is True and c.get('outcome') == 'passed' for c in checks))
        require(env and env.project_id == project.pk and env.pk == snap['environment_id'] and env.enabled
                and env.base_url == base and source['collection_id'] == run.collection_id, '原接口测试环境已变化')
    else:
        kind, project, report = 'contract', run.scenario.project, run.report
        require(report and report.project_id == project.pk and report.status == 'passed' and report.source == 'api'
                and report.total == report.passed == costs['api'] and not report.failed and costs['health'] == 1)
        steps = report.summary['steps']
        require(len(steps) == costs['api'] and all(s.get('outcome') == 'passed' for s in steps))
        rev = run.revision
        require(rev.pk == source['contract_revision_id'] and rev.project_id == project.pk and rev.digest == source['contract_digest']
                and rev.version == source['contract_version'] and rev.submission_id == run.submission_id == source['submission_id']
                and snap['environment_id'] == run.environment_id and rev.commit_sha == source['actual_sha'] == source['requested_sha'])
        submission = delivery.ready_submission(project, run.submission_id, environment=run.environment_id)
        env = submission.environment
        config = delivery.approved_environment(submission)
        require(env.project_id == project.pk and submission.actual_sha == source['actual_sha'] and env.access_url == base
                and submission.access_url == base and env.changing_submission_id in (None, submission.pk)
                and config.get('production') is not True and env.target.lower() not in {'production', 'prod'},
                '送测环境未获准、正在切换或已换版')
        if recipe := source.get('recipe'):
            require(FactoryRun.objects.filter(project=project, pk=recipe['run_id'], recipe_id=recipe['id'],
                                              submission_id=submission.pk, status='ready').exists(), '原配方对象已不可用')
        source = {**source, 'scenario_version': run.scenario_version, 'contract_scenario_id': run.scenario_id}
    require(snap['project_id'] == project.pk)
    reads = [r for r in snap['reads'] if (endpoint is None or endpoint == r['url']) and approved_read(project.pk, base, r)]
    if kind == 'manual':
        safe = unmanaged_urls({r['url'] for r in reads})
        reads = [r for r in reads if r['url'] in safe]
    require(reads, '没有匹配原环境、实际通过且当前获准的 GET 目标')
    require(all(type(r['row']) is int and 1 <= r['row'] <= len(sample['row_ids']) for r in reads))
    available = CALL_LIMIT - spent
    require(available > int(submission is not None))  # the new lease also probes readiness once
    provenance = {**source, 'upstream_kind': kind, 'upstream_id': run.pk, 'environment_id': snap['environment_id'],
                  'sample': sample, 'budget': {'limit': CALL_LIMIT, 'upstream_calls': spent, **costs}, 'lease': None}
    return Plan(project, reads, provenance, available, submission)


def plan_for(run, endpoint=None):
    try:
        return _plan(run, endpoint)
    except LinkError:
        raise
    except (ValueError, TypeError, AttributeError, KeyError, ObjectDoesNotExist, OverflowError, RecursionError):
        raise LinkError('上游证据不完整或当前环境未获准，不能联动') from None


def remaining(plan, ledger):
    require(not ledger.exclude(status='passed').exists(), '同一上游已有失败、处理中或待核对的联动，不再发包')
    previous = ledger.aggregate(total=Sum('reserved_calls'))['total'] or 0
    available = plan.available - previous
    require(available > int(plan.submission is not None), '整链请求预算已用尽')
    return previous, available


def perf_eligible(run):
    try:
        plan = plan_for(run)
        remaining(plan, PerfRun.objects.filter(scenario__project=plan.project, upstream_kind=plan.provenance['upstream_kind'],
                                               upstream_id=run.pk))
        return True
    except LinkError:
        return False
