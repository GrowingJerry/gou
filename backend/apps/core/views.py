from uuid import uuid4

from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Q, Subquery
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.accounts import (
    can_edit_project_business,
    is_supervisor,
    manages_project,
    session_data,
    usable_here,
)
from apps.core.login_throttle import LoginThrottle
from apps.core.models import Project
from apps.core.permissions import user_can_access_project
from apps.core.serializers_nav import nav_project_dict, project_role
from apps.core.utils.platform import accessible_projects, parse_json
from apps.core.utils.response import api_response
from apps.core.utils.validators import is_valid_host
from apps.test_mgmt.project_policy import project_policy
from apps.ui_auto.models import TestReport


class PingView(APIView):
    """健康检查：不设置权限类，吃全局默认 IsAuthenticated（未登录应返回 403）。"""

    def get(self, request):
        return Response(api_response(data={'status': 'up'}))


def csrf_view(request):
    """获取 CSRF Token（公开接口）：种 csrftoken cookie 并返回 token 值。"""
    return JsonResponse(api_response(data={'csrfToken': get_token(request)}))


@csrf_protect
def login_view(request):
    """登录（公开接口，POST + JSON）。"""
    if request.method != 'POST':
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)
    data, error = parse_json(request)
    if error is not None:
        return error
    username = data.get('username')
    password = data.get('password')
    if not all(isinstance(value, str) and value for value in (username, password)):
        return JsonResponse(api_response(code=400, message='Username and password required'), status=400)
    throttle = LoginThrottle(request, username)
    try:
        retry_after = throttle.check()
    except Exception:
        return JsonResponse(api_response(code=503, message='登录服务暂时不可用'), status=503)
    if retry_after:
        response = JsonResponse(api_response(code=429, message='登录尝试过于频繁，请稍后重试'), status=429)
        response['Retry-After'] = str(retry_after)
        return response
    # 分类中文提示（内部平台，用户明确要求；接受用户名可枚举的代价）
    if not User.objects.filter(username=username).exists():
        try:
            throttle.record_failure()
        except Exception:
            return JsonResponse(api_response(code=503, message='登录服务暂时不可用'), status=503)
        return JsonResponse(api_response(code=400, message='账号不存在'), status=400)
    user = authenticate(request, username=username, password=password)
    if user is None or not usable_here(user):
        try:
            throttle.record_failure()
        except Exception:
            return JsonResponse(api_response(code=503, message='登录服务暂时不可用'), status=503)
        return JsonResponse(api_response(code=400, message='密码错误'), status=400)
    try:
        retry_after = throttle.retry_after()
    except Exception:
        return JsonResponse(api_response(code=503, message='登录服务暂时不可用'), status=503)
    if retry_after:
        response = JsonResponse(api_response(code=429, message='登录尝试过于频繁，请稍后重试'), status=429)
        response['Retry-After'] = str(retry_after)
        return response
    login(request, user)
    return JsonResponse(api_response(message='Login success', data=session_data(user)))


def logout_view(request):
    """登出（POST）。"""
    if request.method != 'POST':
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)
    logout(request)
    return JsonResponse(api_response(message='Logout success'))


def me_view(request):
    """当前用户信息（未认证返回 403，与 DRF 未认证口径一致）。"""
    if not request.user.is_authenticated:
        return JsonResponse(api_response(code=403, message='未认证'), status=403)
    return JsonResponse(api_response(data=session_data(request.user)))


def register_view(request):
    """保留旧路由，公开注册已停用；创建账号仅走管理员接口。"""
    if request.method != 'POST':
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)
    return JsonResponse(api_response(code=403, message='Registration is disabled'), status=403)


@csrf_exempt  # 公开接口，无需 CSRF（GET-only，装饰器作显式标注）
def portal_nodes_view(request):
    """统一门户节点配置，与业务目录入口保持一致。"""
    if request.method != 'GET':
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)
    nodes = [
        {'key': 'ui-auto', 'name': 'UI自动化平台', 'icon': 'Monitor',
         'route': '/ui-testing', 'status': 'active'},
        {'key': 'api-test', 'name': '接口测试平台', 'icon': 'Connection',
         'route': '/api-test', 'status': 'active', 'desc': '接口编排 · 环境管理 · 执行报告'},
        {'key': 'perf-test', 'name': '轻量冒烟负载', 'icon': 'Odometer',
         'route': '/perf-test', 'status': 'active', 'desc': '授权目标 · 短时 GET 采样 · 延迟与错误率'},
        {'key': 'test-mgmt', 'name': '项目管理', 'icon': 'Files',
         'route': '/project-management', 'status': 'active', 'desc': '项目阶段 · 用例计划 · 执行与交付'},
    ]
    return JsonResponse(api_response(data=nodes))


# ===================== 项目 CRUD（实体归 core，路由挂在 ui_auto 前缀下，见说明书 2.2 脚注） =====================


def _auth_required(request):
    """API 鉴权：未认证返回 403 JSON（不用 @login_required 的 302 重定向）。"""
    if not request.user.is_authenticated:
        return JsonResponse(api_response(code=403, message='未认证'), status=403)
    return None


def _project_dict(p, user):
    return {
        'id': p.id,
        'name': p.name,
        'environments': p.environments,
        **({'env_vars': p.env_vars or {}} if manages_project(user, p) else {}),
        'ignore_https_errors': p.ignore_https_errors,  # US-ENV-01：HTTPS 证书放行（项目级默认）
        'owner_username': p.owner.username,
        'created_at': p.created_at,
        # US-VIEW-04：项目卡片墙聚合透出；仅列表分支有注解，PUT/详情走 getattr 兜底为 None
        'env_count': len(p.environments or []),
        'case_count': getattr(p, 'case_count', None),
        'last_run_status': getattr(p, 'last_run_status', None),
        'last_run_at': getattr(p, 'last_run_at', None),
    }


def _nav_project_row(user, p, member_project_ids=None):
    """US-NAV-01 B1 列表行：九字段白名单 + 卡片墙聚合四字段（不含 env_vars）。"""
    controlled, archived = project_policy(p)
    row = nav_project_dict(
        p, project_role(user, p, member_project_ids),
        can_manage=can_edit_project_business(user, p, member_project_ids) and not (controlled or archived),
        can_download=manages_project(user, p) and not (controlled or archived))
    row.update({
        'env_count': len(p.environments or []),
        'case_count': getattr(p, 'case_count', None),
        'last_run_status': getattr(p, 'last_run_status', None),
        'last_run_at': getattr(p, 'last_run_at', None),
    })
    return row


def _normalize_env_vars(raw, env_list):
    """#114：环境键值规范化（{环境地址: {变量名: 值}}）。

    仅保留 ``env_list`` 内的地址（环境删除后孤儿配置自动丢弃）；空变量名跳过，
    变量名/值做长度与花括号校验。返回 ``(value, error)``；raw 为 None 表示未提交。
    """
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        return None, 'env_vars 必须是对象（环境地址 → 键值对象）'
    allowed = {str(e).strip() for e in (env_list or []) if str(e).strip()}
    result = {}
    for url, pairs in raw.items():
        url_text = str(url or '').strip()
        if not url_text or url_text not in allowed:
            continue
        if not isinstance(pairs, dict):
            return None, f'环境变量必须是键值对象：{url_text}'
        if len(pairs) > 50:
            return None, f'环境变量过多：{url_text}（最多 50 个）'
        clean = {}
        for key, value in pairs.items():
            name = str(key or '').strip()
            if not name:
                continue
            if len(name) > 50:
                return None, f'环境变量名过长：{name}（最多 50 字符）'
            if '{' in name or '}' in name:
                return None, f'环境变量名不合法：{name}'
            text = str(value if value is not None else '')
            if len(text) > 500:
                return None, f'环境变量值过长：{name}（最多 500 字符）'
            clean[name] = text
        if clean:
            result[url_text] = clean
    return result, None


def _project_input(request):
    data, error = parse_json(request)
    if error is not None:
        return None, error
    if not isinstance(data.get('name', ''), str):
        return None, JsonResponse(api_response(code=400, message='请求体必须是对象且项目名称为文本'), status=400)
    if {'owner', 'owner_id', 'owner_username'} & data.keys():
        return None, JsonResponse(api_response(code=400, message='负责人由服务端确定，不支持通过此接口改派'), status=400)
    return data, None


def _project_activity(user, project, action, **detail):
    """项目生命周期写入平台操作记录（复用 test_mgmt.ActivityLog 的统一审计口径）。"""
    try:
        from apps.test_mgmt.models import ActivityLog

        ActivityLog.objects.create(
            project=project,
            actor=user,
            created_by=user,
            module='projects',
            action=action,
            target=str(project.name)[:200],
            detail=detail,
        )
    except Exception:  # 审计失败不影响主流程
        import logging

        logging.getLogger(__name__).exception('项目操作记录写入失败: project=%s action=%s', project.pk, action)


def project_list_create(request):
    """项目列表（分页+搜索）/ 新建项目。"""
    if (resp := _auth_required(request)) is not None:
        return resp

    if request.method == 'GET':
        try:
            page = max(int(request.GET.get('page', 1)), 1)
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = min(max(int(request.GET.get('page_size', 10)), 1), 100)
        except (TypeError, ValueError):
            page_size = 10
        keyword = request.GET.get('keyword', '').strip()
        scope = request.GET.get('scope', '').strip()
        supervisor = is_supervisor(request.user)
        sees_all = supervisor
        qs = accessible_projects(request.user).order_by('id')
        # _project_dict 与策略判定会逐行访问负责人和 PM 状态，预取防 N+1。
        qs = qs.select_related('owner')
        if scope == 'accessible':
            qs = qs.select_related('pm_state')
        if keyword:
            qs = qs.filter(name__icontains=keyword)
        # US-VIEW-04：卡片墙聚合注解——用例数排除 is_temp 试跑临时用例（与用例列表口径一致，
        # Count+filter+distinct 防多连接膨胀）；最近执行沿 ui_reports 按 id 倒序取最新一条
        latest_run = TestReport.objects.filter(project=OuterRef('pk')).order_by('-id')
        qs = qs.annotate(
            case_count=Count('ui_cases', filter=Q(ui_cases__is_temp=False), distinct=True),
            last_run_status=Subquery(latest_run.values('status')[:1]),
            last_run_at=Subquery(latest_run.values('finished_at')[:1]),
        )
        total = qs.count()
        rows = qs[(page - 1) * page_size: page * page_size]
        if scope == 'accessible':
            # 成员项目 id 一次取齐，逐行角色判定不再各自查 members（防 N+1）
            member_ids = set() if sees_all else set(
                Project.objects.filter(members=request.user).values_list('id', flat=True))
            results = [_nav_project_row(request.user, p, member_ids) for p in rows]
        else:
            results = [_project_dict(p, request.user) for p in rows]
        return JsonResponse(api_response(data={
            'results': results,
            'total': total,
        }))

    if request.method == 'POST':
        data, error = _project_input(request)
        if error is not None:
            return error
        if not is_supervisor(request.user) and {'environments', 'env_vars', 'ignore_https_errors'} & data.keys():
            return JsonResponse(api_response(code=403, message='环境接入配置仅限测试主管'), status=403)
        name = (data.get('name') or '').strip()
        if not name:
            return JsonResponse(api_response(code=400, message='项目名称必填'), status=400)
        environments = data.get('environments') or []
        if not isinstance(environments, list):
            return JsonResponse(api_response(code=400, message='environments 必须是数组'), status=400)
        env_list = [str(e).strip() for e in environments if str(e).strip()]
        invalid = next((e for e in env_list if not is_valid_host(e)), None)
        if invalid:
            return JsonResponse(api_response(
                code=400, message=f'环境地址格式不正确：{invalid}（需 http(s):// 完整 URL）'), status=400)
        env_vars, env_err = _normalize_env_vars(data.get('env_vars'), env_list)
        if env_err:
            return JsonResponse(api_response(code=400, message=env_err), status=400)
        from apps.test_mgmt import pm

        fields = {key: data[key] for key in pm.FIELDS['PROJECT_CREATE'].split() if key in data}
        cmd = {'id': request.headers.get('Idempotency-Key', str(uuid4())), 'type': 'PROJECT_CREATE',
               'data': fields, 'expectedRevision': 0, 'projectId': None, 'stageId': None}
        platform_fields = {'environments': env_list, 'env_vars': env_vars or {},
                           'ignore_https_errors': bool(data.get('ignore_https_errors', False))}
        try:
            try:
                pk = pm.create_project(request.user, cmd, platform_fields=platform_fields)
            except IntegrityError:
                pk = pm.create_project(request.user, cmd, platform_fields=platform_fields)
        except IntegrityError:
            return JsonResponse(api_response(code=400, message='同名项目已存在或编号重复'), status=400)
        except pm.Invalid as exc:
            return JsonResponse(api_response(code=exc.status, message=str(exc)), status=exc.status)
        return JsonResponse(api_response(message='创建成功', data={'id': int(pk)}))

    return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)


def project_detail_delete(request, pk):
    """项目详情 / 修改 / 删除（删除走级联删除服务）。"""
    if (resp := _auth_required(request)) is not None:
        return resp

    # 方法语义先于对象查询：非法方法一律 405（避免以 404/405 差异探测对象是否存在）
    if request.method not in ('GET', 'PUT', 'DELETE'):
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)

    try:
        project = accessible_projects(request.user).get(pk=pk)
    except Project.DoesNotExist:
        return JsonResponse(api_response(code=404, message='项目不存在'), status=404)

    if request.method in ('PUT', 'DELETE') and not can_edit_project_business(request.user, project):
        return JsonResponse(api_response(code=403, message='仅项目参与者可维护项目业务'), status=403)

    if request.method != 'GET' and any(project_policy(project)):
        return JsonResponse(api_response(code=409, message='项目只读'), status=409)

    if request.method == 'PUT':
        data, error = _project_input(request)
        if error is not None:
            return error
        if not is_supervisor(request.user) and {'environments', 'env_vars', 'ignore_https_errors'} & data.keys():
            return JsonResponse(api_response(code=403, message='环境接入配置仅限测试主管'), status=403)
        name = (data.get('name') or '').strip()
        if not name:
            return JsonResponse(api_response(code=400, message='项目名称必填'), status=400)
        environments = data.get('environments', None)
        if environments is not None and not isinstance(environments, list):
            return JsonResponse(api_response(code=400, message='environments 必须是数组'), status=400)
        if environments is not None:
            env_list = [str(e).strip() for e in environments if str(e).strip()]
            invalid = next((e for e in env_list if not is_valid_host(e)), None)
            if invalid:
                return JsonResponse(api_response(
                    code=400, message=f'环境地址格式不正确：{invalid}（需 http(s):// 完整 URL）'), status=400)
        # #114：环境键值（未提交不改；提交时裁剪到有效环境）
        effective_envs = env_list if environments is not None else list(project.environments or [])
        env_vars, env_err = _normalize_env_vars(data.get('env_vars'), effective_envs)
        if env_err:
            return JsonResponse(api_response(code=400, message=env_err), status=400)
        project.name = name
        if environments is not None:
            project.environments = env_list
        if env_vars is not None:
            project.env_vars = env_vars
        elif environments is not None:
            keep = set(env_list)
            project.env_vars = {k: v for k, v in (project.env_vars or {}).items() if k in keep}
        # US-ENV-01：HTTPS 证书放行（项目级默认，可选键不传不动）
        ignore_https_errors = data.get('ignore_https_errors', None)
        update_fields = ['name', 'environments', 'env_vars', 'updated_at']
        if ignore_https_errors is not None:
            project.ignore_https_errors = bool(ignore_https_errors)
            update_fields.append('ignore_https_errors')
        try:
            with transaction.atomic():
                project.save(update_fields=update_fields)
        except IntegrityError:
            # unique(owner, name) 冲突
            return JsonResponse(api_response(code=400, message='同名项目已存在'), status=400)
        _project_activity(request.user, project, 'update', environments=list(project.environments or []))
        return JsonResponse(api_response(message='修改成功', data=_project_dict(project, request.user)))

    if request.method == 'DELETE':
        from apps.core.services import delete_project
        delete_project(pk)  # 级联删除 + 客户端目录归档
        return JsonResponse(api_response(message='删除成功'))

    return JsonResponse(api_response(data=_project_dict(project, request.user)))


@csrf_protect
def project_owner(request, pk):
    from apps.test_mgmt import pm

    if (resp := _auth_required(request)) is not None:
        return resp
    if request.method != 'PUT':
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)
    if not is_supervisor(request.user):
        return JsonResponse(api_response(code=403, message='仅测试主管可改派负责人'), status=403)
    data, error = parse_json(request)
    if error is not None:
        return error
    username = data.get('username')
    if not isinstance(username, str) or not username.strip():
        return JsonResponse(api_response(code=400, message='请输入负责人用户名'), status=400)
    try:
        with transaction.atomic():
            project = Project.objects.select_for_update().get(pk=pk)
            controlled, archived = project_policy(project)
            if controlled or archived:
                status = 403 if controlled else 409
                return JsonResponse(api_response(code=status, message='项目只读'), status=status)
            owner = User.objects.select_for_update().filter(username=username.strip(), is_active=True,
                                                            platform_account__isnull=False).first()
            if owner is None:
                return JsonResponse(api_response(code=400, message='未找到有效的平台账号'), status=400)
            if owner.pk != project.owner_id:
                previous_id = project.owner_id
                doc, revision = pm.state_of(project)
                project.owner = owner
                project.save(update_fields=['owner', 'updated_at'])
                doc.update(pm.project_lead(project))
                pm.PmState.objects.update_or_create(project=project, defaults={
                    'code': doc['code'], 'revision': revision + 1, 'state': {'project': doc},
                })
                pm.ActivityLog.objects.create(project=project, actor=request.user, created_by=request.user,
                    module='projects', action='transfer-owner', target=project.name,
                    detail={'previous_owner_id': previous_id, 'owner_id': owner.pk})
    except Project.DoesNotExist:
        return JsonResponse(api_response(code=404, message='项目不存在'), status=404)
    except IntegrityError:
        return JsonResponse(api_response(code=409, message='负责人名下已有同名项目或项目状态已变更'), status=409)
    except pm.Invalid as exc:
        return JsonResponse(api_response(code=exc.status, message=str(exc)), status=exc.status)
    return JsonResponse(api_response(data={'owner_username': owner.username}))


def project_meta(request, pk):
    """项目导航元数据（US-NAV-01 B1）：只读九字段白名单，永不含 env_vars。

    鉴权先于方法判定（与 project_detail_delete 同口径）；角色按 staff → owner → members
    判定，member 可读不可管。
    """
    if (resp := _auth_required(request)) is not None:
        return resp
    if request.method != 'GET':
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)

    try:
        project = Project.objects.select_related('owner').get(id=pk)
    except Project.DoesNotExist:
        return JsonResponse(api_response(code=404, message='项目不存在'), status=404)
    if not user_can_access_project(request.user, project):
        return JsonResponse(api_response(code=403, message='无权访问该项目'), status=403)
    controlled, archived = project_policy(project)
    return JsonResponse(api_response(
        data=nav_project_dict(
            project,
            project_role(request.user, project),
            can_manage=can_edit_project_business(request.user, project) and not (controlled or archived),
            can_download=manages_project(request.user, project) and not (controlled or archived),
        )))
