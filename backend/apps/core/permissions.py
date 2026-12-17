"""统一权限判定（红线 R1：权限逻辑只在 core 定义，子系统消费）。"""

from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from apps.core.accounts import is_supervisor
from apps.core.models import Project
from apps.core.token_service import verify_token


def user_can_access_project(user, project: Project) -> bool:
    """显式主管全局可访问；其他用户仅负责人/成员。

    先判 owner/member，避免普通用户/负责人每次请求都多查一次 PlatformAccount。
    """
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if project.owner_id == user.id:
        return True
    if project.members.filter(id=user.id).exists():
        return True
    return is_supervisor(user)


def can_read_project(user, project: Project) -> bool:
    """读权限：主管全局，普通用户按项目成员关系。"""
    return user_can_access_project(user, project)


def can_operate_project(user, project: Project) -> bool:
    """业务写入范围与项目读取范围一致；审核与系统配置单独鉴权。"""
    return user_can_access_project(user, project)


def project_request_allowed(request, project):
    """受控项目仅展示目录；归档后保留业务读取，不再接受业务写入。"""
    from apps.test_mgmt.project_policy import project_policy

    read = request.method in ('GET', 'HEAD', 'OPTIONS')
    allowed = can_read_project if read else can_operate_project
    if not allowed(request.user, project):
        return False
    controlled, archived = project_policy(project)
    if controlled or (archived and not read):
        return False
    getattr(request, '_request', request).audit_project = project
    return True


def project_and_access(user, pk):
    """保留不存在与无权的区别；主管走统一的全局访问判定。"""
    project = Project.objects.get(pk=pk)
    return project, user_can_access_project(user, project)


class ClientTokenAuthentication(BaseAuthentication):
    """客户端回连 Token 认证（X-Client-Token 头）。

    成功时将 request.auth_project 设为 Token 对应的项目，供视图做项目级校验。
    校验逻辑复用 token_service.verify_token（哈希匹配 + is_active + 未过期）。
    """

    def authenticate(self, request):
        raw_token = request.headers.get('X-Client-Token')
        if not raw_token:
            return None  # 无 Token 头：交给视图返回 401

        api_token = verify_token(raw_token)
        if not api_token:
            raise AuthenticationFailed('无效或过期的 Token')

        request.auth_project = api_token.project
        getattr(request, '_request', request).audit_project = api_token.project
        return (None, api_token)  # 无用户实体，仅作凭证


class AgentTokenAuthentication(BaseAuthentication):
    """Agent 回连 Token 认证（US-AGENT-03 API-3 外部通道）。

    载体：``Authorization: Bearer <client_token>`` 优先，兼容既有 X-Client-Token 头；
    校验口径=哈希匹配 + 未过期（吊销即清哈希，天然失效）。成功时写 request.agent。
    """

    def authenticate(self, request):
        raw_token = ''
        header = request.headers.get('Authorization') or ''
        if header.lower().startswith('bearer '):
            raw_token = header[7:].strip()
        if not raw_token:
            raw_token = request.headers.get('X-Client-Token') or ''
        if not raw_token:
            return None  # 无凭证：交给视图返回 401

        from apps.ui_auto.services.agent_service import verify_agent_token

        agent = verify_agent_token(raw_token)
        if agent is None:
            raise AuthenticationFailed('无效或过期的 Agent 令牌')

        request.agent = agent
        return (None, agent)  # 无用户实体，仅作凭证

    def authenticate_header(self, request):
        """声明 Bearer 方案：鉴权失败由 DRF 返回 401（而非 403）。"""
        return 'Bearer'
