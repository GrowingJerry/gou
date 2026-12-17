import json
import re
from datetime import timedelta
from hashlib import sha256
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4, uuid5

import requests
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.api_test.runner import check_target
from apps.core.models import Project
from .delivery import active_uses, locked_project
from .factory import require_manage
from .factory_models import FactoryObject, FactoryRecipe, FactoryRun
from .factory_recipes import endpoint
from .factory_samples import JS_INT, MAX_ID, FactoryConflict, number, text
from .gitlab_delivery import DeliveryError, target, target_headers
from .models import TodoItem

CLAIM_TIMEOUT = timedelta(minutes=2)
ID_TEXT = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}\Z')


def approved_endpoint(submission, method, path):
    endpoint(path)
    target_key = submission.environment.target
    config = target(submission.project, target_key)
    if config.get('production') is True or target_key.lower() in {'prod', 'production'}:
        raise DeliveryError('配方只允许在获准的非生产环境运行', 403)
    if config['access_url'] != submission.access_url:
        raise FactoryConflict('送测环境地址已变化，请重新登记')
    url = f"{submission.access_url.rstrip('/')}{path}"
    try:
        check_target(submission.project.pk, url, method)
    except (TypeError, AttributeError):
        raise DeliveryError('QA 接口授权配置有误', 503) from None
    return url, target_headers(config)


def exchange(submission, method, path, data):
    url, headers = approved_endpoint(submission, method, path)
    expected = {'params': data} if method == 'GET' else {'json': data}
    status = None
    try:
        with requests.Session() as session:
            session.trust_env = False
            deadline = monotonic() + 4
            with session.request(method, url, headers=headers, timeout=(1, 2), stream=True,
                                 allow_redirects=False, **expected) as response:
                status = response.status_code
                if status < 200 or status >= 500 or 300 <= status < 400:
                    return status, {}
                raw = bytearray()
                for chunk in response.iter_content(chunk_size=32):
                    raw.extend(chunk)
                    if len(raw) > 16_384 or monotonic() > deadline:
                        return status, {}
                body = json.loads(raw)
                return status, body if isinstance(body, dict) else {}
    except (requests.RequestException, ValueError, RecursionError):
        return status, {}


def _preflight(submission, steps, *, cleanup=False):
    for step in steps:
        if cleanup:
            if step['kind'] != 'create':
                continue
            path, verify = step['cleanup_path'], step['cleanup_verify_path']
        else:
            path, verify = step['path'], step['verify_path']
        approved_endpoint(submission, 'POST', path)
        if verify:
            approved_endpoint(submission, 'GET', verify)


def _submission_target(project, submission):
    if (submission is None or submission.project.pk != project.pk or not submission.actual_sha
            or submission.requested_sha != submission.actual_sha):
        raise FactoryConflict('送测环境未就绪或运行版本与送测版本不一致')
    text(submission.actual_sha, 120, '送测版本无效', secrets=True)
    number(submission.pk, 1, MAX_ID, '送测单编号无效')
    number(submission.environment_id, 1, MAX_ID, '送测环境编号无效')
    access = submission.access_url
    parsed = urlsplit(access) if isinstance(access, str) else None
    if (parsed is None or parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or '?' in access or '#' in access or '\\' in access
            or any(ord(char) <= 32 for char in access)):
        raise ValueError('送测环境地址无效')
    return sha256(access.rstrip('/').encode()).hexdigest()


def _match_run(run, submission, target):
    if (run.submission_id, run.environment_id, run.actual_sha, run.target_fingerprint) != (
        submission.pk, submission.environment_id, submission.actual_sha, target,
    ):
        raise FactoryConflict('只能在配方运行绑定的送测环境与版本上恢复或清理')


def scoped_run(project, run_id):
    run = FactoryRun.objects.filter(project=project, pk=run_id).select_related('recipe').first()
    if run is None:
        raise ValueError('配方运行不存在')
    return run


def _acquire(run, status):
    run.claim = uuid4()
    run.claim_expires_at = timezone.now() + CLAIM_TIMEOUT
    run.status = status
    run.save(update_fields=['claim', 'claim_expires_at', 'status', 'updated_at'])
    return run.claim


def _active(run):
    return run.claim and run.claim_expires_at > timezone.now()


def _locked(run_id, claim):
    run = FactoryRun.objects.select_for_update().get(pk=run_id)
    if run.claim != claim:
        raise FactoryConflict('配方运行已由其他任务接管，请刷新运行记录')
    return run


def _finish(run_id, claim, status, *, hold=False, review=None):
    with transaction.atomic():
        run = _locked(run_id, claim)
        run.status = status
        run.hold = run.hold or hold
        run.claim = run.claim_expires_at = None
        run.save(update_fields=['status', 'hold', 'claim', 'claim_expires_at', 'updated_at'])
        if review is not None:
            user, row_id, index = review
            owner = run.created_by or user
            pending = TodoItem.objects.filter(project_id=run.project_id, owner=owner, status='pending',
                                              payload__factory_run_id=run.pk)
            if not pending.filter(todo_type='api-contract-review').exists():
                payload = {'factory_run_id': run.pk, 'factory_row': row_id, 'factory_step': index,
                           'requires_review': status == 'unconfirmed'}
                open_review = pending.filter(todo_type='factory-review').first()
                if open_review:
                    open_review.payload = payload
                    open_review.save(update_fields=['payload', 'updated_at'])
                else:
                    TodoItem.objects.create(project_id=run.project_id, owner=owner, created_by=user, todo_type='factory-review',
                                            title=f'复核配方准备 #{run.pk}', payload=payload)
    return run


def _business_id(value):
    return (type(value) is int and 0 <= value <= JS_INT) or (isinstance(value, str) and ID_TEXT.fullmatch(value) is not None)


def _ack(status, payload, data):
    if status is None or status in (408, 425, 429) or not (200 <= status < 300 or 400 <= status < 500):
        return None
    if all(payload.get(key) == data[key] for key in ('factory_operation', 'factory_owner')):
        return payload.get('state')
    return None


def _step_payload(step, row, owned, operation):
    body = {}
    for key, binding in step['bindings'].items():
        if 'sample' in binding:
            if binding['sample'] in row['values']:
                body[key] = row['values'][binding['sample']]
        elif 'output' in binding:
            body[key] = owned[binding['output']].business_id
        else:
            body[key] = binding['value']
    owner = operation
    if step['kind'] == 'update':
        obj = owned[step['object_output']]
        body['id'], owner = obj.business_id, obj.owner_token
    return {**body, 'factory_owner': str(owner), 'factory_operation': str(operation)}


def _step_progress(run, row_id, index):
    return run.progress.get(row_id, {}).get(str(index), {})


def _record_step(run_id, claim, row_id, index, state, actual=None, obj=None, operation=None):
    with transaction.atomic():
        run = _locked(run_id, claim)
        entry = run.progress.setdefault(row_id, {}).setdefault(str(index), {})
        entry['state'], entry['http_status'] = state, actual
        if state == 'sending':
            entry['attempts'] = entry.get('attempts', 0) + 1
            entry['operation'] = str(operation)
        if state in ('unconfirmed', 'failed'):
            entry.setdefault('first_failure', {'state': state, 'http_status': actual})
        if obj:
            FactoryObject.objects.create(run=run, row_id=row_id, step_index=index, **obj)
        run.claim_expires_at = timezone.now() + CLAIM_TIMEOUT
        run.save(update_fields=['progress', 'claim_expires_at', 'updated_at'])
    return run


def _attempt_step(run, claim, row, index, step, owned, submission):
    row_id = row['row_id']
    entry = _step_progress(run, row_id, index)
    verifying = entry.get('state') in ('sending', 'unconfirmed')
    operation = entry.get('operation') if verifying else uuid4()
    if not operation:
        return 'unconfirmed'
    data = _step_payload(step, row, owned, operation)
    if verifying:
        path = step['verify_path']
        if not path:
            _record_step(run.pk, claim, row_id, index, 'unconfirmed')
            return 'unconfirmed'
        body = {key: data[key] for key in ('factory_owner', 'factory_operation')}
        status, payload = exchange(submission, 'GET', path, body)
    else:
        _record_step(run.pk, claim, row_id, index, 'sending', operation=operation)
        try:
            status, payload = exchange(submission, 'POST', step['path'], data)
        except ValueError:
            _record_step(run.pk, claim, row_id, index, 'failed')
            raise
    ack = _ack(status, payload, data)
    obj, state = None, 'unconfirmed'
    if ack == 'not_applied':
        state = 'failed'
    elif ack == 'applied' and status == (200 if verifying else step['expected_status']):
        if step['kind'] == 'update':
            state = 'done'
        else:
            business_id = payload.get(step['response_field'])
            if payload.get('created') is True and _business_id(business_id):
                obj = {'output': step['output'], 'business_id': business_id, 'owner_token': operation}
                state = 'done'
    _record_step(run.pk, claim, row_id, index, state, status, obj)
    return state


def prepare_run(project, user, submission, plan, run=None, *, standalone=False):
    target = _submission_target(project, submission)
    selection = plan['selection']
    recipe = FactoryRecipe.objects.get(project=project, pk=selection['recipe_id'])
    if run:
        _match_run(run, submission, target)
    _preflight(submission, recipe.steps)
    if run is None:
        _preflight(submission, recipe.steps, cleanup=True)
    with transaction.atomic():
        Project.objects.filter(pk=project.pk).update(name=F('name'))
        run, created = FactoryRun.objects.select_for_update().get_or_create(
            project=project, run_key=selection['run_key'], defaults={
                'recipe': recipe, 'plan': plan, 'submission_id': submission.pk, 'environment_id': submission.environment_id,
                'environment_name': submission.environment.name, 'actual_sha': submission.actual_sha,
                'target_fingerprint': target, 'created_by': user,
            },
        )
        _match_run(run, submission, target)
        if run.plan['selection'] != selection:
            raise FactoryConflict('此配方运行标识已用于其他数据选择')
        if run.status == 'ready':
            return run
        if run.status.startswith('cleanup') or run.status in ('cleaned', 'cleaning'):
            raise FactoryConflict('配方对象已进入清理流程，请新建配方运行')
        if _active(run):
            run.status = 'busy'
            return run
        if created and FactoryRun.objects.filter(
            project=project, recipe=recipe, environment_id=submission.environment_id,
            status__in=('preparing', 'unconfirmed', 'cleanup_unconfirmed'),
        ).exclude(pk=run.pk).exists():
            raise FactoryConflict('此配方已有待核对的准备运行，请先恢复或核对已有记录')
        claim = _acquire(run, 'preparing')
    review = None
    try:
        for row in run.plan['rows']:
            row_id = row['row_id']
            owned = {obj.output: obj for obj in run.objects_created.filter(row_id=row_id)}
            for index, step in enumerate(recipe.steps):
                if _step_progress(run, row_id, index).get('state') == 'done':
                    continue
                review = (user, row_id, index) if standalone else None
                require_manage(project, user)
                state = _attempt_step(run, claim, row, index, step, owned, submission)
                if state != 'done':
                    return _finish(run.pk, claim, state, hold=True, review=review)
                if step['kind'] == 'create':
                    owned[step['output']] = run.objects_created.get(row_id=row_id, step_index=index)
        return _finish(run.pk, claim, 'ready')
    except FactoryConflict:
        raise
    except ValueError:
        latest = FactoryRun.objects.get(pk=run.pk)
        unknown = any(step['state'] in ('sending', 'unconfirmed') for row in latest.progress.values() for step in row.values())
        _finish(run.pk, claim, 'unconfirmed' if unknown else 'failed', hold=True, review=review)
        raise


def run_inputs(run):
    outputs = {}
    for obj in run.objects_created.all():
        if obj.cleanup_state == 'pending':
            outputs.setdefault(obj.row_id, {})[obj.output] = obj.business_id
    return {
        **run.plan, 'recipe_run_id': run.pk, 'status': run.status,
        'rows': [{**row, 'outputs': outputs.get(row['row_id'], {})} for row in run.plan['rows']],
    }


def set_hold(project, run_id, hold):
    if type(hold) is not bool:
        raise ValueError('请选择保留或解除保留')
    with transaction.atomic():
        run = FactoryRun.objects.filter(project=project, pk=run_id).select_for_update().first()
        if run is None:
            raise ValueError('配方运行不存在')
        if _active(run) or run.status == 'cleaned':
            raise FactoryConflict('当前运行状态不能修改保留设置')
        run.hold = hold
        run.save(update_fields=['hold', 'updated_at'])
    return run


def _record_cleanup(run_id, claim, obj, state):
    with transaction.atomic():
        run = _locked(run_id, claim)
        run.objects_created.filter(pk=obj.pk).update(cleanup_state=state, updated_at=timezone.now())
        run.claim_expires_at = timezone.now() + CLAIM_TIMEOUT
        run.save(update_fields=['claim_expires_at', 'updated_at'])


def _attempt_cleanup(run, claim, obj, step, submission):
    data = {'id': obj.business_id, 'factory_owner': str(obj.owner_token),
            'factory_operation': str(uuid5(obj.owner_token, 'cleanup'))}
    if obj.cleanup_state in ('sending', 'unconfirmed'):
        path = step['cleanup_verify_path']
        if not path:
            return 'unconfirmed'
        status, payload = exchange(submission, 'GET', path, data)
    else:
        _record_cleanup(run.pk, claim, obj, 'sending')
        try:
            status, payload = exchange(submission, 'POST', step['cleanup_path'], data)
        except ValueError:
            _record_cleanup(run.pk, claim, obj, obj.cleanup_state)
            raise
    ack = _ack(status, payload, data)
    if ack == 'not_applied':
        return 'failed'
    if (ack in ('deleted', 'absent') and status == 200 and type(payload.get('id')) is type(obj.business_id)
            and payload['id'] == obj.business_id):
        return 'cleaned'
    return 'unconfirmed'


def cleanup(project, user, submission, run_id, *, lease_id=None):
    target = _submission_target(project, submission)
    run = scoped_run(project, run_id)
    _match_run(run, submission, target)
    if run.status == 'cleaned':
        return run
    _preflight(submission, run.recipe.steps, cleanup=True)
    with locked_project(project):
        run = FactoryRun.objects.select_for_update().get(project=project, pk=run_id)
        if run.status == 'cleaned':
            return run
        if run.hold:
            raise FactoryConflict('运行已保留，请先解除现场保留')
        if _active(run) or run.status in ('pending', 'preparing', 'unconfirmed'):
            raise FactoryConflict('准备尚未结束，请先核对配方写入结果')
        if active_uses(run.environment_id).exclude(pk=lease_id).exists():
            raise FactoryConflict('测试环境仍有人员或任务使用，请结束占用后再清理')
        claim = _acquire(run, 'cleaning')
    try:
        for obj in run.objects_created.exclude(cleanup_state='cleaned').order_by('-id'):
            require_manage(project, user)
            state = _attempt_cleanup(run, claim, obj, run.recipe.steps[obj.step_index], submission)
            _record_cleanup(run.pk, claim, obj, state)
            if state != 'cleaned':
                return _finish(run.pk, claim, f'cleanup_{state}', hold=True)
        return _finish(run.pk, claim, 'cleaned')
    except FactoryConflict:
        raise
    except ValueError:
        unknown = run.objects_created.filter(cleanup_state__in=('sending', 'unconfirmed')).exists()
        _finish(run.pk, claim, 'cleanup_unconfirmed' if unknown else 'cleanup_failed', hold=True)
        raise
