"""项目导航元数据（US-NAV-01 B1）：九字段白名单，永不含 env_vars。"""


from apps.core.accounts import is_supervisor


def project_role(user, project, member_project_ids=None):
    """项目内角色按显式主管、负责人和成员关系判定。

    ``member_project_ids`` 为调用方一次取齐的成员项目 id 集合；给了就不再逐行
    查 members（列表场景防 N+1），默认 None 保持单行 exists() 判定。
    """
    if not user or not user.is_authenticated or not user.is_active:
        return ''
    if is_supervisor(user):
        return 'owner' if project.owner_id == user.pk else 'supervisor'
    if project.owner_id == user.id:
        return 'member'
    if member_project_ids is not None:
        if project.id in member_project_ids:
            return 'member'
    elif project.members.filter(id=user.id).exists():
        return 'member'
    return ''


def nav_project_dict(project, role, *, can_manage=None, can_download=None):
    """导航栈只读项目字段（白名单固定九键）。"""
    if can_manage is None:
        can_manage = role in ('owner', 'member', 'supervisor')
    if can_download is None:
        can_download = role in ('owner', 'supervisor')
    return {
        'id': project.id,
        'name': project.name,
        'environments': project.environments or [],
        'created_at': project.created_at,
        'owner_username': project.owner.username,
        'ignore_https_errors': project.ignore_https_errors,
        'role': role,
        'can_manage': can_manage,
        'can_download': can_download,
    }
