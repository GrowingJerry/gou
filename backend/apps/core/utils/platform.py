"""测试中台公共 API 辅助函数。

这里集中处理会话鉴权、JSON 请求和项目访问边界，新增业务 app 不重复实现认证。
"""

import json

from django.http import JsonResponse

from apps.core.accounts import is_supervisor
from apps.core.models import Project
from apps.core.permissions import project_and_access
from apps.core.utils.response import api_response


def auth_required(request):
    """未登录时返回中台统一 JSON；已登录返回 None。"""

    if not request.user.is_authenticated:
        return JsonResponse(api_response(code=403, message="未认证"), status=403)
    return None


def parse_json(request):
    """解析 JSON 对象；失败返回 ``(None, JsonResponse)``。"""

    try:
        data = json.loads(request.body or "{}")
    except (TypeError, ValueError, RecursionError):
        return None, JsonResponse(
            api_response(code=400, message="Invalid JSON"), status=400
        )
    if not isinstance(data, dict):
        return None, JsonResponse(
            api_response(code=400, message="请求体必须是对象"), status=400
        )
    return data, None


def accessible_projects(user):
    """返回当前用户可访问的项目查询集。主管全局可见。"""

    if not user or not user.is_authenticated or not user.is_active:
        return Project.objects.none()
    if is_supervisor(user):
        return Project.objects.all()
    from django.db.models import Q

    return Project.objects.filter(Q(owner=user) | Q(members=user)).distinct()


def operating_projects(user):
    return accessible_projects(user)


def progress_projects(user):
    """只供进度读接口使用，不能替代项目执行或写入的授权。"""
    if not user or not user.is_authenticated or not user.is_active:
        return Project.objects.none()
    return Project.objects.all() if is_supervisor(user) else accessible_projects(user)


def resolve_project(user, project_id, request=None):
    """按用户权限解析项目；未传项目编号时返回 None。"""

    if not project_id:
        return None
    try:
        project, allowed = project_and_access(user, int(project_id))
    except (TypeError, ValueError, Project.DoesNotExist):
        return None
    if not allowed:
        return None
    if request is not None:
        from apps.test_mgmt.project_policy import project_policy

        controlled, _ = project_policy(project)
        if not controlled:
            request.audit_project = project
    return project


def json_row(row, fields):
    """将模型按白名单转成可直接供 Vue 消费的字典。"""

    result = {"id": row.id}
    for field in fields:
        value = getattr(row, field)
        if hasattr(value, "isoformat"):
            value = value.isoformat()
        result[field] = value
    if getattr(row, "project_id", None):
        result["project_id"] = row.project_id
    return result
