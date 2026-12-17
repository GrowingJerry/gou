from contextlib import contextmanager
from datetime import timedelta
from urllib.parse import quote

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.core.models import Project
from apps.core.permissions import user_can_access_project
from .delivery_models import DeliveryEnvironment, DeliveryUse, TestSubmission
from .gitlab_delivery import DeliveryError, GitLab, SHA, fetch, integer, target, target_headers, text
from .models import TodoItem
from .project_policy import project_policy
from .resources import audit, can_manage


MODULE = 'application-delivery'
SOURCE_FIELDS = ('pipeline_ref', 'contract_path', 'artifact_job', 'artifact_path')
IN_PROGRESS = {'triggering', 'queued', 'running', 'pipeline_unconfirmed', 'checking'}
FAILED = {
    'build_failed': '镜像构建失败',
    'migration_failed': '数据库迁移失败',
    'pipeline_failed': '部署流水线失败或已取消',
    'pipeline_unconfirmed': '触发结果待核对，请核对 GitLab 中的流水线编号',
    'not_ready': '应用未通过就绪检查',
    'version_mismatch': '实际运行版本与申请版本不一致',
}


@contextmanager
def locked_project(project):
    with transaction.atomic():
        if not Project.objects.filter(pk=project.pk).update(name=F('name')):
            raise DeliveryError('项目不存在', 404)
        controlled, archived = project_policy(project)
        if controlled:
            raise DeliveryError('受控项目仅展示目录', 403)
        if archived:
            raise DeliveryError('项目已归档，业务记录仅可读取', 409)
        yield


def pipeline_variables(submission):
    return {
        'QUALITY_SUBMISSION_ID': str(submission.pk),
        'QUALITY_REQUESTED_SHA': submission.requested_sha,
        'QUALITY_DEPLOYMENT_ATTEMPT': str(submission.attempt),
        'QUALITY_DEPLOYMENT_ENVIRONMENT': submission.environment.gitlab_environment,
        'QUALITY_DEPLOYMENT_KIND': 'rollback' if submission.rollback_of_id else 'deploy',
    }


def submit(project, user, env, title, kind, ref, *, resolved=None, module=''):
    repo = env.repository
    source = {}
    if env.mode != 'ci' and kind == 'delivery':
        sha = text(ref, '交付版本', 120)
        changes = []
    elif repo and kind in {'branch', 'tag', 'merge_request'}:
        gitlab = GitLab.approved(project, repo.key, repository=repo)
        sha = resolved or gitlab.resolve(repo, kind, ref)
        current = env.current_submission
        previous = current.actual_sha if (current and current.repository_id == repo.pk
                                          and SHA.fullmatch(current.actual_sha)) else None
        changes = gitlab.changes(sha, previous)
        source = {key: getattr(repo, key) for key in SOURCE_FIELDS}
    else:
        raise DeliveryError('请选择此环境支持的交付版本类型')
    with locked_project(project):
        live_env = DeliveryEnvironment.objects.get(project=project, pk=env.pk)
        if live_env.updated_at != env.updated_at or (repo and (
                not live_env.repository_id or live_env.repository.updated_at != repo.updated_at)):
            raise DeliveryError('接入配置已变更，请刷新后重新申请', 409)
        submission = TestSubmission.objects.create(
            project=project, environment=env, repository=repo if source else None, created_by=user,
            title=title, ref_type=kind, ref=ref, requested_sha=sha, access_url=target(project, env.target)['access_url'],
            source={**source, 'module': module or (repo.key if repo else '')}, changes=changes,
        )
        audit(user, project, MODULE, 'submit', submission.pk, requested_sha=sha, environment_id=env.pk)
        return submission


def active_uses(environment):
    return DeliveryUse.objects.filter(submission__environment=environment, ended_at=None,
                                      expires_at__gt=timezone.now())


def ensure_available(environment):
    running = active_uses(environment)
    if running.exists():
        raise DeliveryError('测试环境有正在使用的人员或任务，请待使用结束后再发布', 409)
    if (environment.changing_submission_id and environment.changing_submission.status in IN_PROGRESS):
        raise DeliveryError('测试环境有待核对的部署，请确认流水线状态', 409)


def get_submission(project, pk):
    if not (submission := TestSubmission.objects.select_related('environment', 'repository').filter(project=project, pk=pk).first()):
        raise DeliveryError('送测单不存在', 404)
    return submission


def approved_environment(submission):
    config = target(submission.project, submission.environment.target)
    if config['access_url'] != submission.access_url:
        raise DeliveryError('测试环境接入地址已变化，请重新登记', 409)
    if submission.environment.mode == 'ci':
        checked_gitlab(submission).validate_environment(submission.environment.gitlab_environment,
                                                        submission.environment.target)
    return config


def environment_headers(submission):
    return target_headers(approved_environment(submission))


def health(submission):
    try:
        config = approved_environment(submission)
        payload = fetch('GET', config['health_url'], headers=target_headers(config), limit=32768)
        if not isinstance(payload, dict) or payload.get('ready') is not True:
            return 'not_ready', ''
        version = text(payload.get('version'), '实际版本', 120)
    except DeliveryError:
        return 'not_ready', ''
    return ('ready' if version == submission.requested_sha else 'version_mismatch'), version


def delivery_update(submission, status, actual='', *, actor=None, pipeline_id=None, pipeline_url='', job_url=''):
    project = submission.project
    with locked_project(project):
        current = get_submission(project, submission.pk)
        env = current.environment
        if current.attempt != submission.attempt or env.changing_submission_id != current.pk:
            raise DeliveryError('部署记录已被替换，请重新核对当前环境', 409)
        if pipeline_id and current.pipeline_id not in (None, pipeline_id):
            raise DeliveryError('送测单已关联其他流水线', 409)
        if ((current.status == 'ready' or current.status in FAILED and current.status != 'pipeline_unconfirmed')
                and status in IN_PROGRESS):
            return current
        if current.status == 'running' and status == 'queued':
            return current
        previous = (current.status, current.actual_sha, current.pipeline_id, current.deploy_job_url)
        current.status = status
        current.message = FAILED.get(status, '')
        current.actual_sha = actual
        if pipeline_id:
            current.pipeline_id = pipeline_id
            current.pipeline_url = pipeline_url
        if job_url:
            current.deploy_job_url = job_url
        changed = previous != (current.status, current.actual_sha, current.pipeline_id, current.deploy_job_url)
        if not changed:
            return current
        if status == 'ready':
            current.ready_at = current.ready_at or timezone.now()
            env.current_submission = current
            env.save(update_fields=['current_submission', 'updated_at'])
        elif env.current_submission_id == current.pk:
            env.current_submission = None
            env.save(update_fields=['current_submission', 'updated_at'])
        current.save()
        audit(actor, project, MODULE, 'deployment-status', current.pk, result=status,
              pipeline_id=current.pipeline_id, actual_sha=actual, requested_sha=current.requested_sha)
        if status in FAILED:
            owner_id = env.responsible_id or project.owner_id
            if not TodoItem.objects.filter(project=project, owner_id=owner_id, status='pending',
                                           payload__submission_id=current.pk, payload__failure=status).exists():
                TodoItem.objects.create(project=project, owner_id=owner_id, created_by=actor,
                                        title=f'{FAILED[status]} · {current.title}'[:200], todo_type='delivery', priority='high',
                                        payload={'submission_id': current.pk, 'failure': status})
        elif status == 'ready':
            TodoItem.objects.filter(project=project, todo_type='delivery', status='pending',
                                    payload__submission_id=current.pk).update(status='done', updated_at=timezone.now())
        return current


def reserve_change(submission, user, *, rollback_target=None):
    project = submission.project
    with locked_project(project):
        submission = get_submission(project, submission.pk)
        env = submission.environment
        approved_environment(submission)
        ensure_available(env)
        if rollback_target:
            failed_change = (env.current_submission_id is None and env.changing_submission_id == submission.pk
                             and submission.status in FAILED and submission.status not in IN_PROGRESS)
            if env.current_submission_id != submission.pk and not failed_change:
                raise DeliveryError('只能从当前运行版本或最近已确认失败的送测单发起回滚', 409)
            rollback_target = get_submission(project, rollback_target)
            if (rollback_target.environment_id != env.pk or rollback_target.pk == submission.pk
                    or not rollback_target.ready_at or rollback_target.requested_sha == submission.requested_sha):
                raise DeliveryError('请选择此环境曾经通过就绪检查的其他版本')
            submission = TestSubmission.objects.create(
                project=project, environment=env, repository=rollback_target.repository,
                created_by=user, rollback_of=submission, title=f'回滚至 {rollback_target.title}'[:200],
                ref_type=rollback_target.ref_type, ref=rollback_target.ref, requested_sha=rollback_target.requested_sha,
                access_url=rollback_target.access_url, source=rollback_target.source, changes=rollback_target.changes,
            )
        elif submission.status != 'requested':
            raise DeliveryError('送测单已提交部署，请查看当前状态', 409)
        submission.status = 'triggering' if env.mode == 'ci' else 'checking'
        submission.save(update_fields=['status', 'updated_at'])
        env.changing_submission = submission
        env.current_submission = None
        env.save(update_fields=['changing_submission', 'current_submission', 'updated_at'])
        audit(user, project, MODULE, 'rollback' if rollback_target else 'deployment-request', submission.pk,
              requested_sha=submission.requested_sha, environment_id=env.pk)
        return submission


def checked_gitlab(submission):
    repo = submission.repository
    if not repo:
        raise DeliveryError('送测单未绑定 GitLab', 409)
    return GitLab.approved(submission.project, repo.key, repository=repo)


def change(submission, user, *, actual_version=None, rollback_target=None):
    ci = submission.environment.mode == 'ci'
    if not ci and rollback_target is None:
        text(actual_version, '登记的交付版本', 120)
        if actual_version != submission.requested_sha:
            raise DeliveryError('登记版本必须与申请版本相同，请核对后重新登记', 409)
    if ci and actual_version is not None:
        raise DeliveryError('流水线部署由 GitLab 回写状态', 409)
    gitlab = None
    if ci:
        candidate = get_submission(submission.project, rollback_target) if rollback_target else submission
        if candidate.environment_id != submission.environment_id:
            raise DeliveryError('请选择此环境的回滚版本', 404)
        gitlab = checked_gitlab(candidate)
        gitlab.validate_environment(candidate.environment.gitlab_environment, candidate.environment.target)
        ref = candidate.source.get('pipeline_ref')
        if not ref:
            raise DeliveryError('该送测单缺少已批准的编排分支', 409)
        gitlab.validate_access(ref, write=True)
    submission = reserve_change(submission, user, rollback_target=rollback_target)
    if not ci:
        status, actual = health(submission)
        if actual_version and actual and actual_version != actual:
            status = 'version_mismatch'
        return delivery_update(submission, status, actual, actor=user)
    try:
        result = gitlab.api('/pipeline', body={
            'ref': submission.source['pipeline_ref'],
            'variables': [{'key': name, 'value': value} for name, value in pipeline_variables(submission).items()],
        })
        if (not isinstance(result, dict) or result.get('project_id') != gitlab.project_id
                or result.get('ref') != submission.source['pipeline_ref']):
            raise DeliveryError('返回的流水线与申请不匹配', 502)
        identifier = integer(result.get('id'))
    except DeliveryError as exc:
        status = 'pipeline_failed' if exc.status in (403, 404, 422) else 'pipeline_unconfirmed'
        return delivery_update(submission, status, actor=user)
    return delivery_update(submission, 'queued', actor=user, pipeline_id=identifier,
                           pipeline_url=gitlab.job_link(submission.repository, 'pipelines', identifier))


def pipeline_spec(submission, pipeline_id):
    gitlab = checked_gitlab(submission)
    identifier = integer(pipeline_id)
    if submission.pipeline_id not in (None, identifier):
        raise DeliveryError('送测单已关联其他流水线', 409)
    pipeline = gitlab.api(f'/pipelines/{identifier}')
    values = gitlab.api(f'/pipelines/{identifier}/variables')
    actual = {row.get('key'): row.get('value') for row in values if isinstance(row, dict)} if isinstance(values, list) else {}
    if (not isinstance(pipeline, dict) or pipeline.get('project_id') != gitlab.project_id
            or pipeline.get('ref') != submission.source.get('pipeline_ref') or pipeline.get('id') != identifier
            or any(actual.get(key) != value for key, value in pipeline_variables(submission).items())):
        raise DeliveryError('流水线与送测版本或部署请求不匹配', 409)
    return gitlab, pipeline


def refresh(submission, *, actor=None, pipeline_id=None, callback_job_id=None):
    if submission.environment.changing_submission_id != submission.pk:
        raise DeliveryError('当前环境未部署此送测单', 409)
    if submission.environment.mode != 'ci':
        if pipeline_id is not None or callback_job_id is not None:
            raise DeliveryError('此环境没有流水线', 409)
        return delivery_update(submission, *health(submission), actor=actor)
    identifier = pipeline_id if pipeline_id is not None else submission.pipeline_id
    if identifier is None:
        raise DeliveryError('请从 GitLab 查看触发结果并填写流水线编号', 409)
    gitlab, pipeline = pipeline_spec(submission, identifier)
    if callback_job_id is not None:
        job = gitlab.api(f'/jobs/{integer(callback_job_id)}')
        if (not isinstance(job, dict) or job.get('id') != callback_job_id
                or not isinstance(job.get('pipeline'), dict) or job['pipeline'].get('id') != identifier):
            raise DeliveryError('回调作业与流水线不匹配', 409)
    actual, job_id = '', callback_job_id
    raw = pipeline.get('status')
    if raw == 'success':
        status, actual = health(submission)
    elif raw in ('failed', 'canceled', 'skipped'):
        status = 'pipeline_failed'
        jobs = gitlab.api(f'/pipelines/{identifier}/jobs', params={'scope[]': 'failed', 'per_page': 100})
        if isinstance(jobs, list):
            for row in jobs:
                if isinstance(row, dict) and row.get('status') == 'failed':
                    phase = row.get('stage')
                    failed = {'build': 'build_failed', 'migration': 'migration_failed', 'readiness': 'not_ready'}
                    if phase in failed:
                        status = failed[phase]
                    if type(row.get('id')) is int and 0 < row['id'] < 2**63:
                        job_id = row['id']
                    break
    elif raw == 'running':
        status = 'running'
    elif raw in ('created', 'waiting_for_resource', 'preparing', 'pending', 'manual', 'scheduled'):
        status = 'queued'
    else:
        raise DeliveryError('GitLab 返回了无法识别的流水线状态', 502)
    return delivery_update(submission, status, actual, actor=actor, pipeline_id=identifier,
                           pipeline_url=gitlab.job_link(submission.repository, 'pipelines', identifier),
                           job_url=gitlab.job_link(submission.repository, 'jobs', job_id) if job_id else '')


def ready_submission(project, submission_id, *, environment=None):
    submission = get_submission(project, integer(submission_id))
    if (submission.status != 'ready' or submission.actual_sha != submission.requested_sha
            or submission.environment.current_submission_id != submission.pk
            or (environment is not None and getattr(environment, 'pk', environment) != submission.environment_id)):
        raise DeliveryError('送测环境尚未就绪、版本不符或已换版', 409)
    approved_environment(submission)
    return submission


def claim_use(project, submission_id, user, task, *, manual=False):
    if not user_can_access_project(user, project):
        raise DeliveryError('项目不存在', 404)
    with locked_project(project):
        submission = ready_submission(project, submission_id)
        row = DeliveryUse.objects.create(submission=submission, user=user, task=text(task, '关联任务', 160),
                                         manual=manual, expires_at=timezone.now() + timedelta(hours=8 if manual else 1))
    status, actual = health(submission)
    if status != 'ready':
        try:
            delivery_update(submission, status, actual, actor=user)
        finally:
            DeliveryUse.objects.filter(pk=row.pk).update(ended_at=timezone.now())
        raise DeliveryError(FAILED[status], 409)
    return submission, row


def release_use(submission, user, use_id):
    with locked_project(submission.project):
        rows = DeliveryUse.objects.filter(submission=submission, pk=integer(use_id), manual=True)
        if not can_manage(user, submission.project):
            rows = rows.filter(user=user)
        if not rows.filter(ended_at=None).update(ended_at=timezone.now()):
            raise DeliveryError('未找到可结束的占用记录', 404)


@contextmanager
def use_submission(project, submission_id, user, task):
    submission, row = claim_use(project, submission_id, user, task)
    try:
        yield submission
    finally:
        DeliveryUse.objects.filter(pk=row.pk, ended_at=None).update(ended_at=timezone.now())


def _contract_artifact(gitlab, pipeline_id, commit, name, path):
    jobs = gitlab.api(f'/pipelines/{pipeline_id}/jobs', params={'scope[]': 'success', 'per_page': 100})
    if not isinstance(jobs, list):
        raise DeliveryError('无法核对 GitLab 制品作业', 502)
    for job in jobs:
        if (not isinstance(job, dict) or job.get('name') != name or job.get('status') != 'success'
                or not isinstance(job.get('commit'), dict) or job['commit'].get('id') != commit):
            continue
        if 'pipeline' in job and (not isinstance(job['pipeline'], dict) or job['pipeline'].get('id') != pipeline_id):
            continue
        job_id = integer(job.get('id'))
        return gitlab.api(f'/jobs/{job_id}/artifacts/{quote(path, safe="/")}', raw=True, artifact=True)
    return None


def read_contract(submission, source):
    if not SHA.fullmatch(submission.requested_sha):
        raise DeliveryError('此交付版本未关联 Git 提交，可手工导入契约', 409)
    gitlab = checked_gitlab(submission)
    if source == 'repository':
        path = submission.source.get('contract_path')
        if not path:
            raise DeliveryError('仓库未配置契约文件路径', 409)
        return gitlab.api(f'/repository/files/{quote(path, safe="")}/raw',
                          params={'ref': submission.requested_sha}, raw=True), path
    if source == 'artifact':
        path, name = submission.source.get('artifact_path'), submission.source.get('artifact_job')
        if not path or not name:
            raise DeliveryError('仓库未配置契约制品路径及作业', 409)
        pipelines = gitlab.api('/pipelines', params={'sha': submission.requested_sha, 'status': 'success', 'per_page': 10})
        for candidate in pipelines if isinstance(pipelines, list) else []:
            if not isinstance(candidate, dict) or candidate.get('sha') != submission.requested_sha:
                continue
            pipeline_id = integer(candidate.get('id'))
            artifact = _contract_artifact(gitlab, pipeline_id, submission.requested_sha, name, path)
            if artifact is not None:
                return artifact, path
        if submission.pipeline_id:
            # The protected orchestration branch can build a different, pinned application SHA.
            gitlab.validate_access(submission.source['pipeline_ref'])
            _, pipeline = pipeline_spec(submission, submission.pipeline_id)
            commit = pipeline.get('sha')
            if pipeline.get('status') == 'success' and isinstance(commit, str) and SHA.fullmatch(commit):
                artifact = _contract_artifact(gitlab, submission.pipeline_id, commit, name, path)
                if artifact is not None:
                    return artifact, path
        raise DeliveryError('该提交没有对应的已成功契约作业', 404)
    raise DeliveryError('契约来源无效')
