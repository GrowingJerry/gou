"""项目成员管理：主管维护普通用户与项目的参与关系。

产品口径只有主管和普通用户两类业务角色；项目成员关系只决定普通用户能参与
哪些项目，不引入项目内角色。主管默认可以维护任意项目成员。
"""

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_protect

from apps.core.accounts import is_supervisor
from apps.core.models import PlatformAccount, Project
from apps.core.permissions import user_can_access_project
from apps.core.utils.platform import auth_required, parse_json
from apps.core.utils.response import api_response

MAX_MEMBERS = 200
MAX_ADD = 50


def reply(data=None, *, status=200, message='ok'):
    response = JsonResponse(
        api_response(code=status if status >= 400 else 0, message=message, data=data),
        status=status,
    )
    response['Cache-Control'] = 'private, no-store'
    return response


def _project(request, pk):
    try:
        project = Project.objects.select_related('owner').get(pk=pk)
    except Project.DoesNotExist:
        return None, reply(status=404, message='项目不存在')
    if not (is_supervisor(request.user) or user_can_access_project(request.user, project)):
        return None, reply(status=403, message='无权访问该项目')
    return project, None


def _policy(project):
    """复用 test_mgmt 的受控/归档判定，避免 core 另建一套口径。"""
    from apps.test_mgmt.project_policy import project_policy

    return project_policy(project)


def _audit(user, project, action, target, **detail):
    from apps.test_mgmt.models import ActivityLog

    ActivityLog.objects.create(
        project=project,
        actor=user,
        created_by=user,
        module='project-members',
        action=action,
        target=str(target)[:200],
        detail=detail,
    )


def _row(user, *, owner=False):
    profile = getattr(user, 'platform_account', None)
    return {
        'id': user.pk,
        'username': user.username,
        'role': profile.role if profile else 'tester',
        'is_owner': owner,
        'removable': not owner,
    }


def _rows(project):
    owner = _row(project.owner, owner=True)
    members = [
        _row(user)
        for user in project.members.filter(is_active=True).order_by('username', 'pk')
        if user.pk != project.owner_id
    ]
    return [owner, *members]


def _payload(project):
    rows = _rows(project)
    return {'results': rows, 'total': len(rows)}


def _eligible_users():
    return User.objects.filter(is_active=True, platform_account__role=PlatformAccount.Role.TESTER)


def _read_members(request, project):
    controlled, archived = _policy(project)
    if controlled:
        return reply(status=403, message='受控项目仅展示目录')
    data = _payload(project)
    data['can_manage'] = is_supervisor(request.user) and not archived
    if data['can_manage']:
        try:
            page = int(request.GET.get('page', 1))
            size = int(request.GET.get('page_size', 20))
        except ValueError:
            return reply(status=400, message='候选分页参数无效')
        if page < 1 or not 1 <= size <= 100:
            return reply(status=400, message='页码须为正数，每页可显示 1 至 100 人')
        users = (_eligible_users().exclude(pk=project.owner_id)
                 .exclude(pk__in=project.members.values('pk'))
                 .filter(username__icontains=request.GET.get('q', '').strip())
                 .order_by('username', 'pk'))
        total = users.count()
        start = (page - 1) * size
        data['candidates'] = list(users.values('id', 'username')[start:start + size]) if start < total else []
        data['candidate_total'] = total
        data['candidate_page'] = page
        data['candidate_page_size'] = size
    return reply(data)


def _writable_policy(project):
    controlled, archived = _policy(project)
    if controlled:
        return reply(status=403, message='受控项目仅展示目录')
    if archived:
        return reply(status=409, message='项目已归档，成员不可变更')
    return None


@csrf_protect
def project_members(request, pk):
    if (err := auth_required(request)) is not None:
        return err
    project, error = _project(request, pk)
    if error is not None:
        return error

    if request.method == 'GET':
        return _read_members(request, project)

    if request.method != 'POST':
        return reply(status=405, message='不支持此操作')
    if not is_supervisor(request.user):
        return reply(status=403, message='仅测试主管可维护项目成员')
    if (denied := _writable_policy(project)) is not None:
        return denied

    data, parse_error = parse_json(request)
    if parse_error is not None:
        return parse_error
    raw_ids = data.get('user_ids', data.get('user_id'))
    if type(raw_ids) is int:
        raw_ids = [raw_ids]
    if (
        not isinstance(raw_ids, list)
        or not 1 <= len(raw_ids) <= MAX_ADD
        or any(type(value) is not int or value <= 0 for value in raw_ids)
    ):
        return reply(status=400, message='请提供 1 至 50 个有效用户编号')
    ids = list(dict.fromkeys(raw_ids))
    try:
        with transaction.atomic():
            project = Project.objects.select_for_update().get(pk=project.pk)
            if (denied := _writable_policy(project)) is not None:
                return denied
            users = list(
                _eligible_users().select_for_update().filter(pk__in=ids)
                .exclude(pk=project.owner_id)
            )
            if len(users) != len(ids):
                return reply(status=400, message='存在不可用、非平台账号或项目负责人账号')
            existing = set(project.members.values_list('id', flat=True))
            project.members.add(*users)
            added = [user for user in users if user.pk not in existing]
            if project.members.count() > MAX_MEMBERS:
                raise ValueError('项目成员超过上限')
            for user in added:
                _audit(request.user, project, 'add', user.username, user_id=user.pk)
    except ValueError as exc:
        return reply(status=400, message=str(exc))
    except IntegrityError:
        return reply(status=409, message='成员关系已变化，请刷新后重试')
    return reply(_payload(project), status=201 if len(ids) else 200, message='成员已添加')


@csrf_protect
def project_member_detail(request, pk, user_id):
    if (err := auth_required(request)) is not None:
        return err
    project, error = _project(request, pk)
    if error is not None:
        return error
    if request.method != 'DELETE':
        return reply(status=405, message='不支持此操作')
    if not is_supervisor(request.user):
        return reply(status=403, message='仅测试主管可维护项目成员')
    if user_id == project.owner_id:
        return reply(status=409, message='项目负责人不可从成员中移除')
    if (denied := _writable_policy(project)) is not None:
        return denied
    with transaction.atomic():
        project = Project.objects.select_for_update().get(pk=project.pk)
        if (denied := _writable_policy(project)) is not None:
            return denied
        if user_id == project.owner_id:
            return reply(status=409, message='项目负责人不可从成员中移除')
        target = project.members.filter(pk=user_id, is_active=True).first()
        if target is None:
            return reply(status=404, message='成员不存在或已移除')
        project.members.remove(target)
        _audit(request.user, project, 'remove', target.username, user_id=target.pk)
    return reply(_payload(project), message='成员已移除')
