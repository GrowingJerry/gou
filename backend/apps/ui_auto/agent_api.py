"""Agent REST 端点组（US-AGENT-03 PBI-03）：绑定码/注册/心跳/列表/详情/吊销/会话下发。

鉴权口径：内部端点=登录 session + 项目成员（复用 core 权限判定）；外部端点
（注册/心跳）=绑定码 / Agent 令牌。凭证明文只在签发响应出现一次，日志不含明文。
"""
import logging

from django.db.models import F
from rest_framework import status
from rest_framework.decorators import (
    api_view, authentication_classes, permission_classes,
)
from rest_framework.response import Response

from apps.core.models import Project
from apps.core.permissions import AgentTokenAuthentication, project_request_allowed
from apps.core.utils.response import api_response
from apps.ui_auto.models import Agent, RecordSession
from apps.ui_auto.serializers import AgentSerializer
from apps.ui_auto.services import agent_service
from apps.ui_auto.views import _safe_page_params

logger = logging.getLogger(__name__)

SESSION_TYPES = ('record',)
HOST_INFO_KEYS = ('version', 'os', 'browser', 'device_name')


def _project_from_request(request, source):
    """项目上下文解析：缺失 400 / 不存在 404 / 非成员 403。

    兼容 ``project_id``（body/query）与 ``project`` 别名，避免前端两套字段口径。
    """
    raw = source.get('project_id') or source.get('project')
    if raw in (None, ''):
        raw = request.query_params.get('project_id')
    if raw in (None, ''):
        return None, Response(api_response(code=400, message='project_id 必填'),
                              status=status.HTTP_400_BAD_REQUEST)
    try:
        project_id = int(raw)
    except (TypeError, ValueError):
        return None, Response(api_response(code=400, message='project_id 不合法'),
                              status=status.HTTP_400_BAD_REQUEST)
    project = Project.objects.filter(id=project_id).first()
    if project is None:
        return None, Response(api_response(code=404, message='项目不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, project):
        return None, Response(api_response(code=403, message='无权访问该项目'),
                              status=status.HTTP_403_FORBIDDEN)
    return project, None


def _get_agent_or_err(request, agent_id):
    """Agent 查询：不存在/跨项目统一 404（不泄露其它项目存在性）。"""
    agent = Agent.objects.select_related('project').filter(id=agent_id).first()
    if agent is None or not project_request_allowed(request, agent.project):
        return None, Response(api_response(code=404, message='Agent 不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    return agent, None


def _host_info(data) -> dict:
    """客户端自报环境信息白名单（JSON 可序列化值才落库）。"""
    info = {}
    for key in HOST_INFO_KEYS:
        value = data.get(key)
        if isinstance(value, (str, int, float, bool, dict, list)):
            info[key] = value
    return info


@api_view(['POST'])
def agent_bind_code(request):
    """API-1 生成一次性绑定码（内部：项目成员）；明文仅本响应返回。"""
    project, err = _project_from_request(request, request.data)
    if err:
        return err
    # 可选名字提示（api-spec name_hint）：仅拼进启动命令，不落库（注册时以 Agent 自报 name 为准）
    name_hint = str(request.data.get('name_hint') or '').strip()[:100]
    platform = str(request.data.get('platform') or 'windows-x64')
    if platform not in agent_service.AGENT_BIND_LAUNCHERS:
        return Response(api_response(code=400, message='不支持的 Agent 启动平台'),
                        status=status.HTTP_400_BAD_REQUEST)
    raw_code, code = agent_service.create_bind_code(project, request.user)
    return Response(api_response(data={
        'bind_code': raw_code,
        'command': agent_service.bind_command(raw_code, name_hint or None, platform),
        'platform': platform,
        'name_hint': name_hint,
        'expires_in': agent_service.BIND_CODE_TTL_MINUTES * 60,
        'expires_at': code.expires_at.isoformat(),
    }))


@api_view(['POST'])
@authentication_classes([])
@permission_classes([])
def agent_register(request):
    """API-2 凭绑定码注册（外部）：验码失败统一 403；同名 409 且不消费码。"""
    raw_code = str(request.data.get('bind_code') or '').strip()
    name = str(request.data.get('name') or '').strip()
    if not name:
        return Response(api_response(code=400, message='name 必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    if len(name) > 100:
        return Response(api_response(code=400, message='name 长度不能超过 100'),
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        agent, raw_token = agent_service.register_agent(
            raw_code, name, host_info=_host_info(request.data))
    except agent_service.BindCodeInvalid:
        # 不区分不存在/已消费/已过期（E-6 暴力尝试口径）
        return Response(api_response(code=403, message='绑定码无效，请到平台重新获取'),
                        status=status.HTTP_403_FORBIDDEN)
    except agent_service.AgentNameConflict:
        return Response(api_response(code=409, message='同项目下 Agent 名称已存在，请改名后重试'),
                        status=status.HTTP_409_CONFLICT)
    return Response(api_response(data={
        'agent_id': agent.id,
        'client_token': raw_token,
        'token_expires_at': agent.token_expires_at.isoformat(),
    }), status=status.HTTP_201_CREATED)


@api_view(['POST'])
@authentication_classes([AgentTokenAuthentication])
@permission_classes([])
def agent_heartbeat(request):
    """API-3 HTTP 兜底心跳（外部：Agent 令牌）；无效/过期/吊销 401。"""
    agent = getattr(request, 'agent', None)
    if agent is None:
        return Response(api_response(code=401, message='未提供有效令牌'),
                        status=status.HTTP_401_UNAUTHORIZED)
    body_agent_id = request.data.get('agent_id')
    if body_agent_id not in (None, '') and str(body_agent_id) != str(agent.id):
        return Response(api_response(code=401, message='令牌与 agent_id 不匹配'),
                        status=status.HTTP_401_UNAUTHORIZED)
    changed = agent_service.touch_agent_heartbeat(agent, busy=bool(request.data.get('busy')))
    if changed:
        agent_service.broadcast_agent_status(agent)
    return Response(api_response(data={
        'agent_id': agent.id,
        'status': agent.status,
        'server_time': int(agent.last_heartbeat_at.timestamp() * 1000),
    }))


@api_view(['GET'])
def agent_list(request):
    """API-4 项目内 Agent 列表（强制按当前项目过滤；支持 ?user_id=me 与分页探测）。"""
    project, err = _project_from_request(request, request.query_params)
    if err:
        return err
    qs = Agent.objects.filter(project=project)
    user_filter = request.query_params.get('user_id')
    if user_filter == 'me':
        qs = qs.filter(user=request.user)
    elif user_filter:
        try:
            qs = qs.filter(user_id=int(user_filter))
        except (TypeError, ValueError):
            return Response(api_response(code=400, message='user_id 不合法'),
                            status=status.HTTP_400_BAD_REQUEST)
    page, page_size = _safe_page_params(request)
    total = qs.count()
    # 最近心跳优先；NULL（从未连接）排最后，PG/SQLite 口径一致
    rows = qs.order_by(
        F('last_heartbeat_at').desc(nulls_last=True), '-id'
    )[(page - 1) * page_size: page * page_size]
    return Response(api_response(data={
        'results': AgentSerializer(rows, many=True).data,
        'count': total,
    }))


@api_view(['GET'])
def agent_detail(request, agent_id):
    """API-5 详情（项目内；跨项目 404）。"""
    agent, err = _get_agent_or_err(request, agent_id)
    if err:
        return err
    return Response(api_response(data=AgentSerializer(agent).data))


@api_view(['POST'])
def agent_revoke(request, agent_id):
    """API-6 吊销：清令牌 + 置 offline + 断开活跃 WS（4401）。"""
    agent, err = _get_agent_or_err(request, agent_id)
    if err:
        return err
    agent_service.revoke_agent(agent)
    return Response(api_response(data={'agent_id': agent.id, 'status': agent.status}))


@api_view(['POST'])
def agent_session(request, agent_id):
    """API-7 发起会话：忙闲检查（Redis NX）+ 项目一致性 + 经 WS 下发 start_session。"""
    agent, err = _get_agent_or_err(request, agent_id)
    if err:
        return err
    try:
        session_id = int(request.data.get('session_id'))
    except (TypeError, ValueError):
        return Response(api_response(code=400, message='session_id 必填且为整数'),
                        status=status.HTTP_400_BAD_REQUEST)
    session_type = str(request.data.get('session_type') or 'record')
    if session_type not in SESSION_TYPES:
        return Response(api_response(
            code=400,
            message='session_type 仅支持 record；单步调试走会话页调试入口（服务端 debug），'
                    '批量拾取走测试集批量拾取（kind=pick）'),
            status=status.HTTP_400_BAD_REQUEST)
    session = RecordSession.objects.select_related('project').filter(id=session_id).first()
    if session is None or session.project_id != agent.project_id:
        # 跨项目按不存在处理（404，不泄露存在性）
        return Response(api_response(code=404, message='录制会话不存在或不属于该 Agent 项目'),
                        status=status.HTTP_404_NOT_FOUND)
    if session.status != 'recording':
        return Response(api_response(code=400, message=f'会话当前状态为 {session.status}，无法下发'),
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        data = agent_service.start_agent_session(agent, session)
    except agent_service.AgentSessionBusy as e:
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)
    except agent_service.AgentOffline as e:
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)
    except agent_service.AgentChannelUnavailable as e:
        return Response(api_response(code=503, message=str(e)),
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)
    return Response(api_response(data=data))


# ---------------- Agent 元素通道（WP4 前置链元素回源） ----------------
# 前置链在 Agent 本机执行，绑定元素库的步骤要按 element_id 回源（停用阻断 + 自愈回写）。
# 载荷与回写复用 services.element_channel 的同一份实现（与 ZIP 客户端口径不分裂），
# 只把凭证来源从 X-Client-Token 换成 Agent 长期令牌；项目按令牌反查，请求不带 project。

def _agent_element_or_404(request, element_id):
    """令牌 → Agent → 项目范围取元素；跨项目按不存在 404 处理（不泄露存在性）。"""
    agent = getattr(request, 'agent', None)
    if agent is None:
        return None, Response(api_response(code=401, message='未提供有效令牌'),
                              status=status.HTTP_401_UNAUTHORIZED)
    from apps.ui_auto.services.element_merge import MergeChainError, resolve_element

    try:
        element = resolve_element(element_id, agent.project_id)
    except MergeChainError:
        element = None
    if element is None:
        return None, Response(api_response(code=404, message='元素不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    return agent, None


@api_view(['GET'])
@authentication_classes([AgentTokenAuthentication])
@permission_classes([])
def agent_element_detail(request, element_id):
    """Agent 读取元素定位（外部：Agent 令牌；disabled 透出由执行侧阻断报错）。"""
    from apps.ui_auto.services.element_channel import element_locator_payload
    from apps.ui_auto.services.element_merge import resolve_element

    agent, err = _agent_element_or_404(request, element_id)
    if err:
        return err
    element = resolve_element(element_id, agent.project_id)
    if element is None:
        return Response(api_response(code=404, message='元素不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    logger.info(f'Agent 读取元素: agent={agent.id}, project={agent.project_id}, '
                f'element={element_id}')
    return Response(api_response(data=element_locator_payload(element)))


@api_view(['POST'])
@authentication_classes([AgentTokenAuthentication])
@permission_classes([])
def agent_element_self_heal(request, element_id):
    """Agent 自愈回写（外部：Agent 令牌）：审计 + locators_version 自增同客户端口径。

    前置链没有正式 run（run_id 缺省），因此不计入候选历史统计；同一元素的并发回写
    由服务端行锁串行化，Agent 侧只在自愈重试成功后调用一次。
    """
    from apps.ui_auto.services.element_channel import SelfHealRejected, apply_self_heal

    agent, err = _agent_element_or_404(request, element_id)
    if err:
        return err
    logger.info(f'Agent 自愈回写: agent={agent.id}, project={agent.project_id}, '
                f'element={element_id}')
    try:
        apply_self_heal(agent.project, element_id, request.data)
    except SelfHealRejected as exc:
        return Response(api_response(code=exc.code, message=exc.message),
                        status=exc.code)
    return Response(api_response(message='自愈回写成功'))
