from django.conf import settings
from django.contrib.auth import logout
from django.http import JsonResponse
from django.utils import timezone

from apps.core.utils.response import api_response

from apps.core.models import PlatformAccount

ADMIN_USERNAME = 'admin'


def loopback_deployment():
    hosts = set(settings.ALLOWED_HOSTS)
    return bool(hosts) and hosts <= {'localhost', '127.0.0.1', '[::1]'}


def usable_here(user):
    if user.username != ADMIN_USERNAME or loopback_deployment():
        return True
    profile = getattr(user, 'platform_account', None)
    return not (profile and profile.local_demo_only)


def restrict_demo_session(get_response):
    def middleware(request):
        if request.user.is_authenticated and not usable_here(request.user):
            logout(request)
        return get_response(request)
    return middleware


def restrict_inactive_session(get_response):
    """停用账号后立即失效：已登录会话在下次请求时被登出。"""

    def middleware(request):
        if request.user.is_authenticated:
            profile = getattr(request.user, 'platform_account', None)
            absolute = getattr(settings, 'SESSION_ABSOLUTE_AGE', None)
            expired = absolute and timezone.now().timestamp() - request.session.get('platform_login_time', 0) >= absolute
            if (expired or not request.user.is_active or
                    request.session.get('platform_session_version', 0) != getattr(profile, 'session_version', 0)):
                logout(request)
            elif getattr(profile, 'must_change_password', False) and request.path.startswith(('/api/', '/admin/')) and request.path not in {
                '/api/v1/auth/me/', '/api/v1/auth/change-password/', '/api/v1/auth/csrf/', '/api/v1/auth/logout/',
            }:
                return JsonResponse(api_response(code=403, message='请先修改临时密码'), status=403)
        return get_response(request)

    return middleware


def is_fixed_admin(user):
    profile = getattr(user, 'platform_account', None)
    return bool(profile and profile.is_fixed_admin and user.username == ADMIN_USERNAME)


def can_reset_password(actor, target):
    """固定管理员可重置任意普通账号；主管只能重置普通用户。"""
    if not actor or not target or actor.pk == target.pk:
        return False
    if is_fixed_admin(actor):
        return not is_fixed_admin(target)
    return is_supervisor(actor) and business_role(target) == PlatformAccount.Role.TESTER


def business_role(user):
    profile = getattr(user, 'platform_account', None)
    if profile:
        return profile.role
    return PlatformAccount.Role.TESTER


def is_supervisor(user):
    return bool(user and user.is_authenticated and user.is_active and business_role(user) == PlatformAccount.Role.SUPERVISOR)


def can_manage_system_accounts(user):
    return bool(user and user.is_authenticated and user.is_active and is_fixed_admin(user))


def legacy_operator(user):
    # 历史 Django 运维授权独立于业务角色；新账号不会因成为主管而获得它。
    return bool(user and user.is_authenticated and user.is_active and user.is_staff
                and getattr(user, 'platform_account', None) is None)


def manages_project(user, project):
    """需要主管身份的项目配置和凭据管理权限。"""
    return is_supervisor(user)


def can_edit_project_business(user, project, member_project_ids=None):
    """项目业务由参与者办理，跨项目主管可办理全部项目。"""
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if is_supervisor(user) or project.owner_id == user.pk:
        return True
    if member_project_ids is not None:
        return project.pk in member_project_ids
    return project.members.filter(pk=user.pk).exists()


def can_manage_business(user, project):
    """跨项目业务管理：主管负责项目/任务状态审核、任务分派和成员维护。"""
    return is_supervisor(user)


def account_data(user):
    profile = getattr(user, 'platform_account', None)
    role = business_role(user)
    fixed = bool(profile and profile.is_fixed_admin and user.username == ADMIN_USERNAME)
    return {'id': user.pk, 'username': user.username, 'role': role, 'is_fixed_admin': fixed}


def session_data(user):
    account = account_data(user)
    return {'id': user.pk, 'username': user.username, 'email': user.email, 'is_staff': user.is_staff,
            'must_change_password': getattr(getattr(user, 'platform_account', None), 'must_change_password', False),
            'role': account['role'], 'can_manage_users': can_manage_system_accounts(user),
            'can_reset_passwords': account['is_fixed_admin'] or account['role'] == PlatformAccount.Role.SUPERVISOR}
