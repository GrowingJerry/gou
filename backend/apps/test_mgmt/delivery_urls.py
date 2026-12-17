from functools import wraps
from hashlib import sha256
import json
import re
from secrets import compare_digest

from django.contrib.auth.models import User
from django.core.exceptions import RequestDataTooBig
from django.db import IntegrityError
from django.db.models import Q
from django.urls import path
from django.views.decorators.csrf import csrf_exempt

from apps.core.accounts import manages_project
from apps.core.utils.platform import auth_required, json_row, resolve_project
from . import delivery
from .delivery_models import DeliveryEnvironment, DeliveryRepository, GitLabDeliveryEvent, TestSubmission
from .gitlab_delivery import DeliveryError, GitLab, SHA, approvals, file_path, git_ref, integer, matches, rules, secret, target, text, url
from .project_policy import project_policy
from .resources import audit, can_manage, reply


REPOSITORY_FIELDS = ('key', 'gitlab_project_id', 'base_url', 'branch_rules', 'tag_rules', *delivery.SOURCE_FIELDS)
SUBMISSION_FIELDS = ('title', 'environment_id', 'ref_type', 'ref', 'requested_sha', 'actual_sha', 'access_url',
                     'status', 'pipeline_id', 'pipeline_url', 'deploy_job_url', 'message', 'changes', 'ready_at',
                     'rollback_of_id', 'created_at')
ENV_FIELDS = ('name', 'target', 'access_url', 'mode', 'repository_id', 'gitlab_environment', 'auto_submit', 'responsible_id',
              'current_submission_id', 'changing_submission_id')


def protect(method, *, manager=False):
    def decorate(view):
        @wraps(view)
        def invoke(request, project_id, **kwargs):
            if (error := auth_required(request)) is not None:
                return error
            if request.method != method:
                return reply(status=405, message='请求方式不支持')
            if not (project := resolve_project(request.user, project_id)):
                return reply(status=404, message='项目不存在')
            controlled, archived = project_policy(project)
            if controlled or (manager and not manages_project(request.user, project)):
                return reply(status=403, message='此项目或操作不允许访问')
            if method != 'GET' and archived:
                return reply(status=409, message='项目已归档，业务记录仅可读取')
            return errors(view, request, project, **kwargs)
        return invoke
    return decorate


def errors(view, *args, **kwargs):
    try:
        return view(*args, **kwargs)
    except DeliveryError as exc:
        return reply(status=exc.status, message=str(exc))
    except RequestDataTooBig:
        return reply(status=413, message='提交内容过大')
    except IntegrityError:
        return reply(status=409, message='配置或流水线关联已存在，请刷新后核对')


def body(request, allowed=None, limit=16384):
    data = request.body
    if len(data) > limit:
        raise DeliveryError('提交内容过大', 413)
    try:
        fields = json.loads(data or '{}')
    except (ValueError, RecursionError):
        raise DeliveryError('请求须为 JSON 对象') from None
    if not isinstance(fields, dict) or (allowed is not None and set(fields) - set(allowed)):
        raise DeliveryError('请求体或字段无效')
    return fields


def present_submission(row):
    return {**json_row(row, SUBMISSION_FIELDS), 'module': row.source.get('module', '')}


def present_environment(row, user):
    result = json_row(row, ENV_FIELDS)
    uses = delivery.active_uses(row).select_related('user')
    result.update(
        approved=approval_matches(row),
        responsible_name=row.responsible.get_username() if row.responsible else '',
        current_version=row.current_submission.actual_sha if row.current_submission else '',
        active_uses=[{
            'id': use.pk, 'user': use.user.get_username() if use.user else '已移除账号', 'task': use.task,
            'manual': use.manual, 'can_release': use.manual and (use.user_id == user.pk or can_manage(user, row.project)),
            'expires_at': use.expires_at.isoformat(), 'submission_id': use.submission_id,
        } for use in uses.order_by('id')],
    )
    return result


def approval_matches(env):
    try:
        return target(env.project, env.target)['access_url'] == env.access_url
    except DeliveryError:
        return False


@protect('GET')
def overview(request, project):
    _, archived = project_policy(project)
    manage = manages_project(request.user, project) and not archived
    sources, targets = approvals(project)
    page_text = request.GET.get('page', '1')
    if not re.fullmatch(r'[1-9][0-9]{0,5}', page_text):
        raise DeliveryError('页码无效')
    page, size = int(page_text), 25
    submissions = TestSubmission.objects.filter(project=project)
    if env := request.GET.get('environment'):
        if not re.fullmatch(r'[1-9][0-9]{0,17}', env):
            raise DeliveryError('测试环境编号无效')
        submissions = submissions.filter(environment_id=env)
    response = reply({
        'manage': manage, 'can_operate': can_manage(request.user, project) and not archived, 'archived': archived,
        'repositories': [json_row(row, REPOSITORY_FIELDS) for row in project.delivery_repositories.order_by('key')],
        'approved_repositories': [{'key': key, 'gitlab_project_id': integer(row.get('project_id')),
                                   'base_url': url(row.get('base_url')), 'pipeline_refs': row.get('pipeline_refs', []),
                                   'environments': list(row.get('environments', {})),
                                   'environment_targets': row.get('environments', {})}
                                  for key, row in sources.items()] if manage else [],
        'approved_targets': [{'key': key, 'access_url': target(project, key)['access_url']} for key in targets] if manage else [],
        'maintainers': [{'id': user.pk, 'name': user.get_username()} for user in maintainers(project)] if manage else [],
        'environments': [present_environment(row, request.user) for row in project.delivery_environments.select_related(
                         'current_submission', 'responsible', 'project').order_by('id')],
        'submissions': [present_submission(row) for row in submissions[(page - 1) * size:page * size]],
        'page': page, 'page_size': size, 'total': submissions.count(),
    })
    response['Cache-Control'] = 'private, no-store'
    return response


def maintainers(project):
    return User.objects.filter(Q(pk=project.owner_id) | Q(member_projects=project), is_active=True).distinct().order_by('username')


@protect('POST', manager=True)
def repository_save(request, project):
    fields = body(request, ('id', 'key', 'branch_rules', 'tag_rules', 'pipeline_ref', 'contract_path', 'artifact_job', 'artifact_path'))
    rid = integer(fields['id']) if 'id' in fields else None
    key = fields.get('key')
    gitlab = GitLab.approved(project, key)
    pipeline_ref = fields.get('pipeline_ref', '')
    if pipeline_ref:
        git_ref(pipeline_ref)
    elif pipeline_ref != '':
        raise DeliveryError('流水线分支格式无效')
    attributes = {
        'key': key, 'gitlab_project_id': gitlab.project_id, 'base_url': gitlab.base_url,
        'branch_rules': rules(fields.get('branch_rules', [])), 'tag_rules': rules(fields.get('tag_rules', [])),
        'pipeline_ref': pipeline_ref, 'contract_path': file_path(fields.get('contract_path', '')),
        'artifact_job': text(fields.get('artifact_job', ''), '制品作业名', 150, optional=True),
        'artifact_path': file_path(fields.get('artifact_path', '')),
    }
    if bool(attributes['artifact_job']) != bool(attributes['artifact_path']):
        raise DeliveryError('制品作业名和文件路径须同时填写')
    attributes['web_url'] = gitlab.validate_access(pipeline_ref, write=bool(pipeline_ref))
    with delivery.locked_project(project):
        repo = DeliveryRepository(project=project, created_by=request.user)
        if rid:
            repo = project.delivery_repositories.filter(pk=rid).first()
            if not repo:
                raise DeliveryError('仓库绑定不存在', 404)
            if (repo.key, repo.gitlab_project_id, repo.base_url) != (key, gitlab.project_id, gitlab.base_url):
                raise DeliveryError('已绑定仓库的来源不可替换，请使用新的批准项', 409)
        for field, value in attributes.items():
            setattr(repo, field, value)
        repo.save()
        audit(request.user, project, delivery.MODULE, 'repository-config', repo.pk, gitlab_project_id=repo.gitlab_project_id)
        return reply(json_row(repo, REPOSITORY_FIELDS), 200 if rid else 201)


@protect('POST', manager=True)
def environment_save(request, project):
    fields = body(request, ('id', 'name', 'target', 'mode', 'repository_id', 'gitlab_environment', 'auto_submit', 'responsible_id'))
    eid = integer(fields['id']) if 'id' in fields else None
    key, mode = fields.get('target'), fields.get('mode')
    config = target(project, key)
    if mode not in ('ci', 'shared', 'package'):
        raise DeliveryError('请选择环境交付方式')
    name = text(fields.get('name'), '环境名称', 120)
    upstream = text(fields.get('gitlab_environment', ''), 'GitLab 环境名', optional=True)
    auto = fields.get('auto_submit', False)
    if type(auto) is not bool or (auto and mode != 'ci'):
        raise DeliveryError('只有流水线环境支持 Webhook 自动创建送测单')
    responsible = integer(fields.get('responsible_id'))
    rid = integer(fields['repository_id']) if fields.get('repository_id') is not None else None
    with delivery.locked_project(project):
        repo = project.delivery_repositories.filter(pk=rid).first() if rid else None
        if (rid and not repo) or (mode == 'ci' and (not repo or not repo.pipeline_ref or not upstream)):
            raise DeliveryError('流水线环境须绑定有效仓库、编排分支及 GitLab 环境名')
        if mode == 'ci':
            GitLab.approved(project, repo.key, repository=repo).validate_environment(upstream, key)
        if not maintainers(project).filter(pk=responsible).exists():
            raise DeliveryError('环境负责人必须是项目成员')
        env = DeliveryEnvironment(project=project, created_by=request.user)
        if eid:
            env = project.delivery_environments.filter(pk=eid).first()
            if not env:
                raise DeliveryError('环境不存在', 404)
            if (env.target, env.mode, env.repository_id, env.gitlab_environment, env.access_url) != (key, mode, rid, upstream, config['access_url']) and env.submissions.exists():
                raise DeliveryError('已有送测记录的环境不可更换目标或交付方式', 409)
        env.target, env.mode, env.name, env.access_url = key, mode, name, config['access_url']
        env.repository, env.gitlab_environment, env.auto_submit, env.responsible_id = repo, upstream, auto, responsible
        env.save()
        audit(request.user, project, delivery.MODULE, 'environment-config', env.pk)
        return reply(present_environment(env, request.user), 200 if eid else 201)


@protect('POST')
def submission_create(request, project):
    fields = body(request, ('environment_id', 'title', 'ref_type', 'ref', 'module'))
    env = project.delivery_environments.select_related('repository', 'current_submission').filter(pk=integer(fields.get('environment_id'))).first()
    if not env:
        raise DeliveryError('应用测试环境不存在', 404)
    row = delivery.submit(project, request.user, env, text(fields.get('title'), '送测标题', 200),
                          text(fields.get('ref_type'), '版本类型', 20), text(fields.get('ref'), '交付版本'),
                          module=text(fields.get('module', ''), '业务模块', 100, optional=True))
    return reply(present_submission(row), 201)


@protect('GET')
def submission_detail(request, project, pk):
    row = delivery.get_submission(project, pk)
    result = present_submission(row)
    result['rollback_targets'] = [json_row(previous, ('title', 'requested_sha', 'ready_at')) for previous in
                                  row.environment.submissions.filter(ready_at__isnull=False)
                                  .exclude(requested_sha=row.requested_sha).order_by('-id')[:25]]
    return reply(result)


@protect('POST')
def submission_action(request, project, pk, action):
    allowed = {
        'trigger': (), 'register': ('actual_version',), 'refresh': ('pipeline_id',),
        'rollback': ('target_submission_id', 'confirm_data_limit'), 'start-use': ('task',), 'end-use': ('use_id',),
    }
    if action not in allowed:
        raise DeliveryError('未知送测操作', 404)
    user = request.user
    if action not in ('start-use', 'end-use') and not can_manage(user, project):
        raise DeliveryError('仅项目维护人可处理部署', 403)
    row = delivery.get_submission(project, pk)
    fields = body(request, allowed[action])
    if action == 'trigger':
        if row.environment.mode != 'ci':
            raise DeliveryError('此环境须登记已安装的交付版本', 409)
        row = delivery.change(row, user)
    elif action == 'register':
        actual = text(fields.get('actual_version'), '实际交付版本', 120)
        row = delivery.change(row, user, actual_version=actual)
    elif action == 'refresh':
        row = delivery.refresh(row, actor=user, pipeline_id=fields.get('pipeline_id'))
    elif action == 'rollback':
        if fields.get('confirm_data_limit') is not True:
            raise DeliveryError('请确认回滚应用版本与数据库恢复限制')
        row = delivery.change(row, user, rollback_target=integer(fields.get('target_submission_id')))
    elif action == 'start-use':
        _, use = delivery.claim_use(project, pk, user, fields.get('task'), manual=True)
        return reply(json_row(use, ('submission_id', 'task', 'expires_at')))
    elif action == 'end-use':
        delivery.release_use(row, user, fields.get('use_id'))
        return reply()
    return reply(present_submission(row))


def machine(request, project_id, pk, *, callback=False):
    if request.method != 'POST':
        raise DeliveryError('请求方式不支持', 405)
    repo = DeliveryRepository.objects.select_related('project').filter(project_id=project_id, pk=pk).first()
    if not repo:
        raise DeliveryError('接入不存在', 404)
    gitlab = GitLab.approved(repo.project, repo.key, repository=repo)
    header, field = ('X-Quality-Deploy-Token', 'callback_token_env') if callback else ('X-Gitlab-Token', 'webhook_token_env')
    provided = request.headers.get(header, '')
    if not provided or len(provided) > 4096 or not compare_digest(provided.encode(), secret(gitlab.config.get(field)).encode()):
        raise DeliveryError('接入凭据无效', 403)
    controlled, archived = project_policy(repo.project)
    if controlled or archived:
        raise DeliveryError('项目已停止接收部署事件', 403)
    return repo, gitlab


def same_repository(fields, gitlab):
    project_info = fields.get('project')
    ids = [fields['project_id']] if 'project_id' in fields else []
    if 'project' in fields:
        ids.append(project_info.get('id') if isinstance(project_info, dict) else None)
    if not ids or any(type(value) is not int or value != gitlab.project_id for value in ids):
        raise DeliveryError('事件仓库与接入配置不符')


def webhook_push(request, repo, gitlab, fields, kind):
    prefix = 'refs/heads/' if kind == 'branch' else 'refs/tags/'
    reference = fields.get('ref')
    sha = fields.get('after')
    if not isinstance(reference, str) or not reference.startswith(prefix) or not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise DeliveryError('推送事件缺少有效引用和提交 SHA')
    ref = git_ref(reference.removeprefix(prefix))
    pattern = repo.branch_rules if kind == 'branch' else repo.tag_rules
    eligible = sha.strip('0') and matches(ref, pattern)
    event_key = request.headers.get('Idempotency-Key') or request.headers.get('X-Gitlab-Event-UUID') or sha256(request.body).hexdigest()
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,120}', event_key):
        raise DeliveryError('Webhook 投递标识无效')
    fingerprint = sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    project = repo.project
    with delivery.locked_project(project):
        event = GitLabDeliveryEvent.objects.filter(repository=repo, event_id=event_key).first()
        if event:
            if event.fingerprint != fingerprint:
                raise DeliveryError('投递标识已用于不同事件', 409)
            return reply(event.result, 202)
        created = 0
        envs = repo.deliveryenvironment_set.filter(mode='ci', auto_submit=True).order_by('id') if eligible else []
        live_repo = project.delivery_repositories.get(pk=repo.pk)
        if live_repo.updated_at != repo.updated_at:
            raise DeliveryError('仓库规则已变更，请重新投递', 409)
        event_changes = fields.get('commits', [])
        changes = [{'sha': item['id'], 'title': str(item.get('title', ''))[:200]} for item in event_changes[:25]
                   if isinstance(item, dict) and SHA.fullmatch(str(item.get('id', '')))] if isinstance(event_changes, list) else []
        for env in envs:
            config = target(project, env.target)
            if config['access_url'] != env.access_url:
                raise DeliveryError('事件环境的接入地址已变化', 409)
            row = TestSubmission.objects.create(
                project=project, environment=env, repository=repo, title=f'GitLab {ref}'[:200], ref_type=kind, ref=ref,
                requested_sha=sha, access_url=config['access_url'], changes=changes,
                source={'module': repo.key, **{key: getattr(repo, key) for key in delivery.SOURCE_FIELDS}},
            )
            created += 1
            audit(None, project, delivery.MODULE, 'webhook-submit', row.pk, requested_sha=sha, environment_id=env.pk)
        result = {'created': created}
        GitLabDeliveryEvent.objects.create(repository=repo, event_id=event_key, fingerprint=fingerprint, result=result)
        return reply(result, 202)


def callback_status(repo, identifier, job_id=None, *, submission_id=None, requested_sha=None, gitlab_environment=None):
    records = TestSubmission.objects.filter(project=repo.project, repository=repo)
    if submission_id is not None:
        row = records.filter(pk=integer(submission_id)).first()
        if row and (row.pipeline_id not in (None, identifier) or row.requested_sha != requested_sha):
            raise DeliveryError('回调版本或流水线不匹配', 409)
    else:
        row = records.filter(pipeline_id=identifier).first()
    if not row:
        return reply({'ignored': True}, 202)
    if gitlab_environment is not None and row.environment.gitlab_environment != gitlab_environment:
        raise DeliveryError('回调环境与送测环境不匹配', 409)
    if row.environment.changing_submission_id != row.pk:
        return reply({'ignored': True}, 202)
    result = delivery.refresh(row, pipeline_id=identifier, callback_job_id=job_id)
    return reply({'id': result.pk, 'status': result.status})


def accept_webhook(request, project_id, pk):
    repo, gitlab = machine(request, project_id, pk)
    fields = body(request, limit=1024 * 1024)
    event = request.headers.get('X-Gitlab-Event')
    if event in ('Push Hook', 'Tag Push Hook'):
        same_repository(fields, gitlab)
        kind = 'branch' if event == 'Push Hook' else 'tag'
        if fields.get('object_kind') != ('push' if kind == 'branch' else 'tag_push'):
            raise DeliveryError('事件头与推送事件不匹配')
        return webhook_push(request, repo, gitlab, fields, kind)
    if event == 'Pipeline Hook':
        same_repository(fields, gitlab)
        attributes = fields.get('object_attributes')
        if fields.get('object_kind') != 'pipeline' or not isinstance(attributes, dict):
            raise DeliveryError('流水线事件格式无效')
        return callback_status(repo, integer(attributes.get('id')))
    if event == 'Deployment Hook':
        same_repository(fields, gitlab)
        if fields.get('object_kind') != 'deployment':
            raise DeliveryError('部署事件格式无效')
        if fields.get('deployable_id') is None:
            return reply({'ignored': True}, 202)
        identifier = integer(fields.get('deployable_id'))
        environment = text(fields.get('environment'), 'GitLab 回调环境')
        job = gitlab.api(f'/jobs/{identifier}')
        if not isinstance(job, dict) or not isinstance(job.get('pipeline'), dict):
            raise DeliveryError('无法核对部署作业', 502)
        return callback_status(repo, integer(job['pipeline'].get('id')), identifier, gitlab_environment=environment)
    return reply({'ignored': True}, 202)


def accept_callback(request, project_id, pk):
    repo, gitlab = machine(request, project_id, pk, callback=True)
    fields = body(request, ('project_id', 'submission_id', 'pipeline_id', 'job_id', 'requested_sha', 'phase', 'status'))
    same_repository(fields, gitlab)
    if fields.get('phase') not in ('build', 'migration', 'deploy', 'readiness') or fields.get('status') not in ('running', 'success', 'failed'):
        raise DeliveryError('部署回调阶段或状态不支持')
    return callback_status(repo, integer(fields.get('pipeline_id')), integer(fields.get('job_id')),
                           submission_id=integer(fields.get('submission_id')), requested_sha=fields.get('requested_sha'))


@csrf_exempt
def webhook(request, project_id, pk):
    return errors(accept_webhook, request, project_id, pk)


@csrf_exempt
def callback(request, project_id, pk):
    return errors(accept_callback, request, project_id, pk)


urlpatterns = [
    path('', overview),
    path('repositories/', repository_save),
    path('repositories/<int:pk>/webhook/', webhook),
    path('repositories/<int:pk>/callback/', callback),
    path('environments/', environment_save),
    path('submissions/', submission_create),
    path('submissions/<int:pk>/', submission_detail),
    path('submissions/<int:pk>/<slug:action>/', submission_action),
]
