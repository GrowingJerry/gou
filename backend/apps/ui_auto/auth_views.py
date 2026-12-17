"""登录态管理端点（US-AUTH-01）：捕获会话族 A1-A4 + 管理族 A5-A6 + 重放提取族 A7-A8
+ 环境默认标记 set/unset-default。

安全红线（BR-4）：所有响应仅元数据，storage_state 永不回显；仅项目成员+staff
（user_can_access_project 既有口径）；一次性 password 即用即弃不落库不回显。
"""
import logging

from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.core.utils.response import api_response
from apps.ui_auto.models import AuthProfile
from apps.ui_auto.recorder_views import (
    _get_project_or_err, _get_session_or_err, _parse_agent,
)
from apps.ui_auto.services import agent_service
from apps.ui_auto.services.auth_service import AuthCaptureService, CaptureUnavailable
from apps.ui_auto.views import _safe_page_params

logger = logging.getLogger(__name__)

# 模块级单例：捕获/提取登记表需跨请求共享
auth_service = AuthCaptureService()


def _meta(profile) -> dict:
    """AuthProfile 元数据序列化（红线：永不包含 storage_state）。"""
    return {
        'id': profile.id,
        'name': profile.name,
        'host': profile.host,
        'is_default': profile.is_default,
        'last_refreshed_at': profile.last_refreshed_at,
        'created_at': profile.created_at,
    }


# ============ 捕获会话族（主路径 A1-A4） ============

@api_view(['POST'])
def auth_capture_create(request, project_id):
    """A1 发起半自动捕获：{host, name, profile_id?（覆盖重捕）, agent?（#100 Agent 通道）}。

    不带 agent = 服务端开干净 headed 浏览器（单机形态）；带 agent = 下发到用户本机
    Agent（远程形态）：Agent 离线/被占用 409，通道不可用 503，不静默回退服务端。
    """
    project, err = _get_project_or_err(request, project_id)
    if err:
        return err
    host = (request.data.get('host') or '').strip()
    name = (request.data.get('name') or '').strip()
    profile_id = request.data.get('profile_id')
    if not host:
        return Response(api_response(code=400, message='目标环境必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not name:
        return Response(api_response(code=400, message='登录态名称必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    agent, err = _parse_agent(request, project)
    if err:
        return err
    try:
        capture_id = auth_service.start_capture(project, host, name, profile_id, agent=agent)
    except CaptureUnavailable as e:
        return Response(api_response(code=400, message=str(e)),
                        status=status.HTTP_400_BAD_REQUEST)
    except agent_service.AgentSessionBusy as e:
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)
    except agent_service.AgentOffline:
        # #100 拍板：远程发起显式报错引导，不静默回退服务端 headed
        return Response(api_response(code=409, message='无可用 Agent，请本机安装或回服务机操作'),
                        status=status.HTTP_409_CONFLICT)
    except agent_service.AgentChannelUnavailable as e:
        return Response(api_response(code=503, message=str(e)),
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)
    except RuntimeError as e:
        msg = str(e)
        code = 400 if '已存在' in msg else 502
        return Response(api_response(code=code, message=msg),
                        status=status.HTTP_400_BAD_REQUEST if code == 400
                        else status.HTTP_502_BAD_GATEWAY)
    message = ('捕获浏览器已在 Agent 设备打开，请在其中完成登录' if agent is not None
               else '捕获浏览器已打开，请在其中完成登录')
    return Response(api_response(message=message, data={'capture_id': capture_id}))


@api_view(['GET'])
def auth_capture_status(request, capture_id):
    """A2 轮询捕获会话状态（waiting_login/completed/failed/cancelled/timeout）。"""
    entry = auth_service.get_capture(capture_id)
    if not entry:
        return Response(api_response(code=404, message='捕获会话不存在或已结束'),
                        status=status.HTTP_404_NOT_FOUND)
    _, err = _get_project_or_err(request, entry['state']['project_id'])  # 仅项目成员+staff
    if err:
        return err
    state = entry['state']
    data = {'status': state['status'], 'host': state['host'], 'name': state['name']}
    if state['status'] == 'failed' and state.get('error'):
        data['error'] = state['error']  # #100：Agent 通路失败原因透出（单机路径不设 error）
    if state['status'] == 'completed' and state.get('profile_id'):
        try:
            data['profile'] = _meta(AuthProfile.objects.get(id=state['profile_id']))
        except AuthProfile.DoesNotExist:
            pass
    return Response(api_response(data=data))


@api_view(['POST'])
def auth_capture_complete(request, capture_id):
    """A3 「完成并导出」：导出 storage_state 覆盖入库，响应仅元数据。"""
    entry = auth_service.get_capture(capture_id)
    if not entry:
        return Response(api_response(code=400, message='捕获会话不存在或已结束（浏览器可能已被关闭/超时回收）'),
                        status=status.HTTP_400_BAD_REQUEST)
    _, err = _get_project_or_err(request, entry['state']['project_id'])
    if err:
        return err
    try:
        profile = auth_service.complete_capture(capture_id)
    except RuntimeError as e:
        return Response(api_response(code=400, message=str(e)),
                        status=status.HTTP_400_BAD_REQUEST)
    entry['state']['profile_id'] = profile.id
    return Response(api_response(message='登录态已保存', data={'profile': _meta(profile)}))


@api_view(['POST'])
def auth_capture_cancel(request, capture_id):
    """A4 取消捕获：关浏览器不落库（幂等）。"""
    entry = auth_service.get_capture(capture_id)
    if entry:
        _, err = _get_project_or_err(request, entry['state']['project_id'])
        if err:
            return err
    auth_service.cancel_capture(capture_id)
    return Response(api_response(data={'cancelled': True}))


# ============ 管理族（A5-A6 + 默认标记） ============

@api_view(['GET'])
def auth_profile_list(request, project_id):
    """A5 登录态列表：仅元数据（分页+keyword），红线=不含 storage_state。"""
    project, err = _get_project_or_err(request, project_id)
    if err:
        return err
    page, page_size = _safe_page_params(request)
    keyword = (request.query_params.get('keyword') or '').strip()
    qs = AuthProfile.objects.filter(project=project).order_by('-last_refreshed_at')
    if keyword:
        qs = qs.filter(name__icontains=keyword)
    total = qs.count()
    return Response(api_response(data={
        'results': [_meta(p) for p in qs[(page - 1) * page_size: page * page_size]],
        'total': total, 'page': page, 'page_size': page_size,
    }))


@api_view(['DELETE'])
def auth_profile_delete(request, profile_id):
    """A6 删除 AuthProfile（物理删除）。"""
    try:
        profile = AuthProfile.objects.select_related('project').get(id=profile_id)
    except AuthProfile.DoesNotExist:
        return Response(api_response(code=404, message='登录态不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    _, err = _get_project_or_err(request, profile.project_id)
    if err:
        return err
    profile.delete()
    return Response(api_response(message='已删除'))


@api_view(['POST'])
def auth_profile_set_default(request, profile_id):
    """设为环境默认（每 project+host 至多一个；切换时清掉同环境其它默认）。"""
    try:
        profile = AuthProfile.objects.select_related('project').get(id=profile_id)
    except AuthProfile.DoesNotExist:
        return Response(api_response(code=404, message='登录态不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    _, err = _get_project_or_err(request, profile.project_id)
    if err:
        return err
    AuthProfile.objects.filter(
        project=profile.project, host=profile.host, is_default=True).update(is_default=False)
    profile.is_default = True
    profile.save(update_fields=['is_default', 'updated_at'])
    return Response(api_response(message='已设为环境默认', data={'profile': _meta(profile)}))


@api_view(['POST'])
def auth_profile_unset_default(request, profile_id):
    """取消环境默认。"""
    try:
        profile = AuthProfile.objects.select_related('project').get(id=profile_id)
    except AuthProfile.DoesNotExist:
        return Response(api_response(code=404, message='登录态不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    _, err = _get_project_or_err(request, profile.project_id)
    if err:
        return err
    profile.is_default = False
    profile.save(update_fields=['is_default', 'updated_at'])
    return Response(api_response(message='已取消默认', data={'profile': _meta(profile)}))


# ============ 一键刷新（US-AUTH-02 B6：重放优先 / 手工回退） ============

@api_view(['POST'])
def auth_profile_refresh(request, profile_id):
    """B6 一键刷新登录态：有来源登录会话 → 一键重放（复用 AUTH-01 提取引擎覆盖）；
    无来源 → 返回手工刷新引导（前端走 AUTH-01 捕获 profile_id 覆盖重捕，BR-5）。"""
    try:
        profile = AuthProfile.objects.select_related('project', 'source_session').get(id=profile_id)
    except AuthProfile.DoesNotExist:
        return Response(api_response(code=404, message='登录态不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    _, err = _get_project_or_err(request, profile.project_id)
    if err:
        return err

    if not profile.source_session_id:
        return Response(api_response(
            message='该登录态无来源会话，请经半自动捕获手工刷新',
            data={'mode': 'manual', 'profile': _meta(profile)}))

    # 同 profile（同源会话）已有进行中的提取 → 409；跨 profile 不互斥，僵死任务自动复位
    if auth_service.has_running_extraction(session_id=profile.source_session_id):
        return Response(api_response(code=409, message='已有进行中的刷新/提取任务'),
                        status=status.HTTP_409_CONFLICT)
    try:
        extraction_id = auth_service.start_extraction(
            profile.source_session, profile.name)
    except RuntimeError as e:
        return Response(api_response(code=400, message=f'一键重放不可用：{e}；请改用半自动捕获手工刷新',
                                     data={'mode': 'manual', 'profile': _meta(profile)}),
                        status=status.HTTP_400_BAD_REQUEST)
    return Response(api_response(message='一键重放刷新已启动',
                                 data={'mode': 'replay', 'extraction_id': extraction_id}))


# ============ 重放提取族（备选路径 A7-A8） ============
@api_view(['POST'])
def record_session_extract_auth(request, session_id):
    """A7 发起重放提取：{name, password?} —— 对已停止会话独立重放导出（异步）。"""
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err
    name = (request.data.get('name') or '').strip()
    password = (request.data.get('password') or '').strip()
    if not name:
        return Response(api_response(code=400, message='登录态名称必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    if AuthProfile.objects.filter(project=session.project, host=session.host, name=name).exists():
        return Response(api_response(code=400, message='同环境同名登录态已存在，请改用「重新捕获」覆盖或换个名称'),
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        extraction_id = auth_service.start_extraction(session, name, password or None)
    except RuntimeError as e:
        return Response(api_response(code=400, message=str(e)),
                        status=status.HTTP_400_BAD_REQUEST)
    return Response(api_response(message='重放提取已启动',
                                 data={'extraction_id': extraction_id}))


@api_view(['GET'])
def auth_extraction_status(request, extraction_id):
    """A8 轮询提取任务结果（running/success/failed+原因）。"""
    entry = auth_service.get_extraction(extraction_id)
    if not entry:
        return Response(api_response(code=404, message='提取任务不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    _, err = _get_session_or_err(request, entry['state']['session_id'])  # 仅项目成员+staff
    if err:
        return err
    state = entry['state']
    data = {'status': state['status'], 'error': state.get('error', '')}
    if state['status'] == 'success' and state.get('profile_id'):
        try:
            data['profile'] = _meta(AuthProfile.objects.get(id=state['profile_id']))
        except AuthProfile.DoesNotExist:
            pass
    return Response(api_response(data=data))
