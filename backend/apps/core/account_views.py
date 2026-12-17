import secrets

from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import F
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_protect

from apps.core.accounts import ADMIN_USERNAME, can_manage_system_accounts, can_reset_password, is_fixed_admin
from apps.core.models import AccountAudit, PlatformAccount, Project
from apps.core.utils.platform import parse_json
from apps.core.utils.response import api_response


def reply(data=None, *, status=200, message='ok'):
    response = JsonResponse(api_response(code=status if status >= 400 else 0, message=message, data=data), status=status)
    response['Cache-Control'] = 'private, no-store'
    return response


def audit(actor, target, action, **detail):
    AccountAudit.objects.create(actor=actor, target=target, action=action, detail=detail)


def admin_account_data(user):
    profile = getattr(user, 'platform_account', None)
    return {
        'id': user.pk,
        'username': user.username,
        'email': user.email,
        'role': profile.role if profile else 'tester',
        'is_fixed_admin': bool(profile and profile.is_fixed_admin and user.username == ADMIN_USERNAME),
        'is_active': user.is_active,
        'last_login': user.last_login.isoformat() if user.last_login else None,
    }


def _target(pk):
    return User.objects.select_related('platform_account').filter(pk=pk).first()


def _email(value):
    if value is None:
        return ''
    if not isinstance(value, str) or len(value) > 254:
        raise ValueError('邮箱格式无效')
    value = value.strip()
    if value:
        validate_email(value)
    return value


def create_account(request):
    data, error = parse_json(request)
    if error is not None:
        return reply(status=400, message='请求不是有效的 JSON')
    if not {'username', 'password', 'role'} <= data.keys() or set(data) - {'username', 'password', 'role', 'email'}:
        return reply(status=400, message='请提供用户名、密码和业务角色')
    if not all(isinstance(value, str) for key, value in data.items() if key != 'email'):
        return reply(status=400, message='账号字段格式无效')
    username = User.normalize_username(data['username'].strip())
    if username.casefold() == ADMIN_USERNAME:
        return reply(status=409, message='管理员账号名已保留')
    password, role = data['password'], data['role']
    if role not in PlatformAccount.Role.values:
        return reply(status=400, message='角色只能是测试主管或普通用户')
    if not password or len(password) > 128:
        return reply(status=400, message='请输入有效密码（最多 128 个字符）')
    try:
        email = _email(data.get('email'))
    except (ValidationError, ValueError):
        return reply(status=400, message='邮箱格式无效')
    user = User(username=username)
    try:
        user._meta.get_field('username').clean(username, user)
        validate_password(password, user)
    except ValidationError as exc:
        return reply(status=400, message='；'.join(exc.messages))
    try:
        with transaction.atomic():
            user.email = email
            user.set_password(password)
            user.save(force_insert=True)
            PlatformAccount.objects.create(user=user, role=role)
            audit(request.user, user, 'create', role=role, email=email)
    except IntegrityError:
        if User.objects.filter(username=username).exists():
            return reply(status=409, message='用户名已存在或已保留在历史记录中')
        raise
    return reply(admin_account_data(user), status=201)


@csrf_protect
def users_view(request, pk=None):
    if not can_manage_system_accounts(request.user):
        return reply(status=403, message='仅主管可管理用户')
    if not is_fixed_admin(request.user) and request.method != 'GET':
        if pk is not None:
            target = _target(pk)
            if target is None or not can_reset_password(request.user, target):
                return reply(status=403, message='主管仅可管理普通用户')
        if request.method in ('POST', 'PATCH'):
            data, error = parse_json(request)
            if error is not None:
                return error
            if data.get('role', PlatformAccount.Role.TESTER) != PlatformAccount.Role.TESTER:
                return reply(status=403, message='主管角色由固定管理员维护')
    if pk is None and request.method == 'GET':
        users = User.objects.select_related('platform_account').order_by('username', 'pk')
        if request.GET.get('include_inactive') != '1':
            users = users.filter(is_active=True)
        return reply({'results': [admin_account_data(user) for user in users]})
    if pk is None and request.method == 'POST':
        return create_account(request)
    if pk is None:
        return reply(status=405, message='不支持该操作')

    user = _target(pk)
    if user is None:
        return reply(status=404, message='用户不存在或已删除')
    if request.method == 'PATCH':
        return _update_account(request, user)
    if request.method == 'DELETE':
        if not user.is_active:
            return reply(status=404, message='用户不存在或已删除')
        if user.pk == request.user.pk or is_fixed_admin(user):
            return reply(status=403, message='固定管理员不可删除')
        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=user.pk)
            user.is_active = False
            user.set_unusable_password()
            user.save(update_fields=['is_active', 'password'])
            audit(request.user, user, 'delete')
        return reply(message='账号已删除，项目及历史记录已保留')
    return reply(status=405, message='不支持该操作')


def _update_account(request, user):
    if is_fixed_admin(user):
        return reply(status=403, message='固定管理员账号不可修改')
    data, error = parse_json(request)
    if error is not None:
        return reply(status=400, message='请求不是有效的 JSON')
    allowed = {'role', 'email', 'is_active'}
    if not data or set(data) - allowed:
        return reply(status=400, message='仅支持修改角色、邮箱和启用状态')
    profile = getattr(user, 'platform_account', None)
    if profile is None:
        return reply(status=409, message='账号缺少平台角色，无法修改')
    before = admin_account_data(user)
    try:
        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=user.pk)
            if 'role' in data:
                if data['role'] not in PlatformAccount.Role.values:
                    raise ValueError('角色只能是测试主管或普通用户')
                if data['role'] == PlatformAccount.Role.TESTER and Project.objects.filter(owner=user).exists():
                    raise ValueError('该账号仍负责项目，请先转让项目负责人后再调整角色')
                profile.role = data['role']
            if 'email' in data:
                user.email = _email(data['email'])
            if 'is_active' in data:
                if type(data['is_active']) is not bool:
                    raise ValueError('启用状态必须是布尔值')
                if not data['is_active'] and Project.objects.filter(owner=user).exists():
                    raise ValueError('该账号仍负责项目，请先转让项目负责人后再停用')
                user.is_active = data['is_active']
                if not user.is_active:
                    PlatformAccount.objects.filter(user=user).update(session_version=F('session_version') + 1)
            profile.save(update_fields=['role'])
            user.save(update_fields=['email', 'is_active'])
            audit(request.user, user, 'update', before=before, after=admin_account_data(user))
    except (ValidationError, ValueError) as exc:
        return reply(status=400, message='；'.join(exc.messages) if isinstance(exc, ValidationError) else str(exc))
    return reply(admin_account_data(user))


@csrf_protect
def reset_password_view(request, pk):
    if not request.user.is_authenticated:
        return reply(status=403, message='未认证')
    if request.method != 'POST':
        return reply(status=405, message='不支持该操作')
    user = _target(pk)
    if user is None or not user.is_active:
        return reply(status=404, message='用户不存在或已停用')
    if not can_reset_password(request.user, user):
        return reply(status=403, message='仅固定管理员或测试主管可重置该账号密码')
    temporary = secrets.token_urlsafe(12)
    with transaction.atomic():
        user.set_password(temporary)
        user.save(update_fields=['password'])
        PlatformAccount.objects.filter(user=user).update(must_change_password=True)
        audit(request.user, user, 'reset-password')
    return reply({'temporary_password': temporary}, message='密码已重置，请让用户首次登录后修改')


@csrf_protect
def toggle_active_view(request, pk):
    if not can_manage_system_accounts(request.user):
        return reply(status=403, message='仅主管可启停账号')
    if not is_fixed_admin(request.user) and not can_reset_password(request.user, _target(pk)):
        return reply(status=403, message='主管仅可启停普通用户')
    if request.method != 'POST':
        return reply(status=405, message='不支持该操作')
    user = _target(pk)
    if user is None:
        return reply(status=404, message='用户不存在')
    if user.pk == request.user.pk or is_fixed_admin(user):
        return reply(status=403, message='固定管理员或本人账号不可停用')
    data, error = parse_json(request)
    if error is not None:
        return reply(status=400, message='请求不是有效的 JSON')
    if type(data.get('is_active')) is not bool:
        return reply(status=400, message='请提供启用状态')
    if not data['is_active'] and Project.objects.filter(owner=user).exists():
        return reply(status=409, message='该账号仍负责项目，请先转让项目负责人后再停用')
    with transaction.atomic():
        user.is_active = data['is_active']
        user.save(update_fields=['is_active'])
        if not user.is_active:
            PlatformAccount.objects.filter(user=user).update(session_version=F('session_version') + 1)
        audit(request.user, user, 'enable' if user.is_active else 'disable')
    return reply(admin_account_data(user), message='账号已启用' if user.is_active else '账号已停用')


@csrf_protect
def change_password_view(request):
    if not request.user.is_authenticated:
        return reply(status=403, message='未认证')
    if request.method != 'POST':
        return reply(status=405, message='不支持该操作')
    data, error = parse_json(request)
    if error is not None:
        return reply(status=400, message='请求不是有效的 JSON')
    old, new = data.get('old_password'), data.get('new_password')
    if not isinstance(old, str) or not isinstance(new, str) or not old or not new:
        return reply(status=400, message='请填写原密码和新密码')
    if not request.user.check_password(old):
        return reply(status=400, message='原密码不正确')
    if new == old:
        return reply(status=400, message='新密码必须与原密码不同')
    if len(new) > 128:
        return reply(status=400, message='新密码最多 128 个字符')
    try:
        validate_password(new, request.user)
    except ValidationError as exc:
        return reply(status=400, message='；'.join(exc.messages))
    with transaction.atomic():
        request.user.set_password(new)
        request.user.save(update_fields=['password'])
        PlatformAccount.objects.filter(user=request.user).update(must_change_password=False)
        audit(request.user, request.user, 'change-password')
    update_session_auth_hash(request, request.user)
    audit(request.user, request.user, 'change-password')
    return reply(message='密码已修改')
