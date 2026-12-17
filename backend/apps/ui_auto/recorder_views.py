"""录制会话/步骤 API 视图（1.4.1 会话；1.4.2 步骤；1.5.2 匹配入库；1.6.2 生成回填）。

口径对齐既有视图：api_response 统一响应包、_safe_page_params 分页、keyword 搜索、
404 用 code=404 业务包、删除返回 200（非 204）、未登录 403（DRF 全局 IsAuthenticated）。
"""
import ast
import logging
import re
import shutil
import uuid
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from apps.core.models import Project
from apps.core.ai_service.models import AIGenerationTask
from apps.core.permissions import project_request_allowed
from apps.core.utils.response import api_response
from apps.ui_auto.models import (
    Agent, Element, RecordSession, RecordSessionOperation, RecordStep,
    TestCase, TestReport,
)
from apps.ui_auto.serializers import (
    RecordSessionSerializer, RecordStepSerializer, success_duration_map,
)
from apps.ui_auto.services import (
    agent_service, pre_case_runner, prep_attempt, record_operation_service,
)
from apps.ui_auto.services.ai_input_locator import apply_ai_input_locator
from apps.ui_auto.services.element_autobuild import auto_bind_record_step
from apps.ui_auto.services.element_matcher import MATCHABLE_ACTIONS, ElementMatcher
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.recorder_service import RecordSessionService
from apps.ui_auto.services.recorder_service import (
    VIEWPORT_ERR_MSG, VIEWPORT_MAX_HEIGHT, VIEWPORT_MAX_WIDTH,
    VIEWPORT_MIN_HEIGHT, VIEWPORT_MIN_WIDTH, build_pre_case_snapshot,
    diff_pre_snapshot, parse_viewport, pre_recordable_case_ids,
)  # US-ENV-02：常量别名兼容既有引用/测试，实现归服务层单一来源
from apps.ui_auto.services.script_generator import ScriptGenerator
from apps.ui_auto.services.secrets import apply_secret_placeholders, sanitize_secrets
from apps.ui_auto.views import _safe_page_params, _validate_pre_cases

logger = logging.getLogger(__name__)

# 模块级单例：_browsers 登记表需跨请求共享
recorder_service = RecordSessionService()


def _get_project_or_err(request, project_id):
    try:
        project = Project.objects.get(id=project_id)
    except Project.DoesNotExist:
        return None, Response(api_response(code=404, message='项目不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, project):
        return None, Response(api_response(code=403, message='无权访问该项目'),
                              status=status.HTTP_403_FORBIDDEN)
    return project, None


def _get_session_or_err(request, session_id):
    try:
        session = RecordSession.objects.select_related('project').get(id=session_id)
    except RecordSession.DoesNotExist:
        return None, Response(api_response(code=404, message='录制会话不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, session.project):
        return None, Response(api_response(code=403, message='无权访问该会话'),
                              status=status.HTTP_403_FORBIDDEN)
    return session, None


def _parse_auth_profile(request, project, host):
    """「启动登录态」参数解析（US-AUTH-02 B1/B2）：profile 属本项目 + host 匹配
    （规范化比对）；未携带返回 (None, None)=不注入现状行为不变（D12）。"""
    from apps.ui_auto.models import AuthProfile
    from apps.ui_auto.services.auth_resolve import _norm_host
    pid = request.data.get('auth_profile')
    if not pid:
        return None, None
    try:
        profile = AuthProfile.objects.get(id=int(pid), project=project)
    except (AuthProfile.DoesNotExist, ValueError, TypeError):
        return None, Response(api_response(code=400, message='登录态不存在或不属于本项目'),
                              status=status.HTTP_400_BAD_REQUEST)
    if _norm_host(profile.host) != _norm_host(host):
        return None, Response(api_response(code=400, message='所选登录态与目标环境不匹配（host 不一致）'),
                              status=status.HTTP_400_BAD_REQUEST)
    return profile, None


def _parse_auth_mode(request, auth_profile, default_mode):
    """解析会话三态策略；老请求未传 auth_mode 时按档案与继承默认推导。"""
    mode = request.data.get('auth_mode')
    if mode is None:
        return ('profile' if auth_profile is not None else default_mode), None
    if mode not in ('inherit', 'profile', 'anonymous'):
        return None, Response(api_response(code=400, message='auth_mode 仅支持 inherit/profile/anonymous'),
                              status=status.HTTP_400_BAD_REQUEST)
    if mode != 'profile' and auth_profile is not None:
        return None, Response(api_response(code=400, message='继承或明确不注入时不能同时指定登录态'),
                              status=status.HTTP_400_BAD_REQUEST)
    if mode == 'profile' and auth_profile is None:
        return None, Response(api_response(code=400, message='指定登录态策略需要选择档案'),
                              status=status.HTTP_400_BAD_REQUEST)
    return mode, None


def _parse_viewport(raw):
    """「视口分辨率」参数解析（US-ENV-02）：委托 recorder_service.parse_viewport。

    未携带返回 (None, None)=NULL 落库（录制端回退默认 1280x720，现状行为不变）；
    非法（非整数/超范围/缺键）→ (None, 400 响应)，提示含合法范围。
    """
    value, err_msg = parse_viewport(raw)
    if err_msg:
        return None, Response(api_response(code=400, message=err_msg),
                              status=status.HTTP_400_BAD_REQUEST)
    return value, None


def _parse_agent(request, project):
    """可选 Agent（US-AGENT-03）：存在则校验归属本项目；不传=NULL 平台自建会话。"""
    raw = request.data.get('agent')
    if raw in (None, ''):
        return None, None
    try:
        agent = Agent.objects.get(id=int(raw), project=project)
    except (Agent.DoesNotExist, TypeError, ValueError):
        return None, Response(api_response(code=400, message='Agent 不存在或不属于本项目'),
                              status=status.HTTP_400_BAD_REQUEST)
    return agent, None


# WP5/WP6：Agent＋前置入口能力门禁（唯一开通点）。任务书 0.2 开通门禁：WP6 本机
# 端到端验收全部满足前保持关闭——三个入口（人工/AI 新建、重录）在候选/拓扑/Agent/
# 权限校验通过后仍返回明确 400，不静默降级本地、跳过前置或直接开录；验收通过后置
# True 放开。前端配对开关为 CaseListView 的 AGENT_PRE_CASE_ENABLED，两侧需同时置位/回滚。
AGENT_PRE_CHAIN_ENABLED = False


def agent_pre_chain_capability(agent):
    """Agent＋前置能力判定：返回 (是否放行, 拒绝文案)。

    平台级门禁：入口先校验候选/拓扑/Agent/权限，再按本函数决定是否走 Agent 前置
    协调；未放开时明确 400，调用方不得回退本地 worker 或忽略前置。
    """
    if agent is None:
        return True, ''
    if not AGENT_PRE_CHAIN_ENABLED:
        return False, 'Agent 录制暂不支持前置链'
    return True, ''


def _parse_record_pre_cases(request, project_id):
    """US-RECORD-05：创建会话的 pre_cases 解析——校验族 + 「录制形态」过滤。

    返回 (归一化 id 列表, None) / (None, 400 响应)。未携带 → ([], None)（零回归）。
    仅允许有来源录制会话且有步骤的用例；纯脚本/无来源会话用例无法在录制浏览器原地回放。
    """
    if 'pre_cases' not in request.data:
        return [], None
    ids, err = _validate_pre_cases(project_id, None, request.data.get('pre_cases'))
    if err:
        return None, err
    if not ids:
        return ids, None
    recordable = pre_recordable_case_ids(project_id, ids)
    missing = [pid for pid in ids if pid not in recordable]
    if missing:
        names = dict(TestCase.objects.filter(id__in=missing).values_list('id', 'name'))
        labels = '、'.join(f'「{names.get(pid, f"用例#{pid}")}」' for pid in missing)
        return None, Response(api_response(
            code=400,
            message=f'前置用例 {labels} 不是录制形态用例（缺少来源录制会话或录制步骤），'
                    '无法作为录制前置'),
            status=status.HTTP_400_BAD_REQUEST)
    return ids, None


def _agent_pre_dispatch_drift(session):
    """Agent 前置下发前的来源快照比对（5.1/5.3）：漂移则一步不执行。

    新会话的快照在创建/重录时刚写入，正常恒等；重录继承上一会话快照时，来源被
    删除或步骤变化会在此命中。命中后落 prep_failed + drift（供确认/改链后
    prep-retry），不创建 attempt、不下发 Agent。
    """
    stored = session.pre_case_snapshot
    if not isinstance(stored, dict) or not stored:
        return None
    drift = diff_pre_snapshot(
        stored, build_pre_case_snapshot(session.project_id, list(session.pre_cases or [])))
    if not drift:
        return None
    case_id = drift.get('case_id')
    name = (TestCase.objects.filter(id=case_id).values_list('name', flat=True).first()
            if isinstance(case_id, int) else '')
    drift['case_name'] = name or ''
    recorder_service._mark_prep_failed(
        session.id, drift.get('message') or '前置步骤已变更，需确认使用最新步骤',
        case_id=case_id or 0, case_name=drift['case_name'], drift=drift)
    session.refresh_from_db()
    return drift


def _dispatch_to_agent(agent, session):
    """Agent 会话下发（US-AGENT-03）：忙/离线 409、通道不可用 503；失败撤回会话记录。

    WP2：前置 attempt 创建竞争/计划已变更（PrepAttemptConflict）→ 409，不静默跳过前置。
    WP5：前置会话下发前先比对来源快照，漂移不建 attempt、不下发（201 + prep_failed）。
    """
    if session.pre_cases:
        drift = _agent_pre_dispatch_drift(session)
        if drift is not None:
            return Response(api_response(
                message='前置来源已变更，未执行；请确认使用最新步骤后重试',
                data={**RecordSessionSerializer(session).data, 'drift': drift}),
                status=status.HTTP_201_CREATED)
    try:
        result = agent_service.start_agent_session(agent, session)
    except agent_service.AgentSessionBusy as e:
        session.delete()
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)
    except agent_service.AgentOffline as e:
        session.delete()
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)
    except agent_service.AgentChannelUnavailable as e:
        session.delete()
        return Response(api_response(code=503, message=str(e)),
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)
    except agent_service.PrepAttemptConflict as e:
        session.delete()
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)
    return Response(api_response(message='录制会话已下发至 Agent',
                                 data={**RecordSessionSerializer(session).data,
                                       'request_seq': result.get('request_seq')}),
                    status=status.HTTP_201_CREATED)


def _operation_payload(operation) -> dict:
    return {'operation_id': str(operation.operation_id),
            'status': operation.status, 'executor': operation.executor}


def _create_record_session_with_operation(request, project, overrides,
                                          *, created_message='录制会话已启动',
                                          fingerprint_extra=None):
    """公共编排（#128 D1 批二）：operation 登记 → 创建会话 → 四路径派发 → 迁移。

    D-3：无 operation_id 一律 400（一次性切净，无旧端兼容分支）。调用方（人工/AI
    新建与 case_rerecord 两端点）先完成各自的参数解析与校验族；本函数只负责
    operation 登记/幂等/指纹核对、会话创建与派发收口。四条派发路径内部
    （start_session/_dispatch_to_agent/attempt 协议）逐字节不变（零改动锚）。
    executor 由 overrides['agent'] 决定，创建后不可变；本地失败保留会话 500 时
    operation 置 failed 且保留 session_id，挂入截止扫描池（L2/L8）。
    """
    raw_operation_id = str(request.data.get('operation_id') or '').strip()
    if not raw_operation_id:
        return Response(api_response(
            code=400, message='operation_id 必填（录制创建已 operation 化）'),
            status=status.HTTP_400_BAD_REQUEST)
    try:
        operation_uuid = uuid.UUID(raw_operation_id)
    except (ValueError, AttributeError):
        return Response(api_response(code=400, message='operation_id 必须是合法 UUID'),
                        status=status.HTTP_400_BAD_REQUEST)

    payload = dict(request.data) if isinstance(request.data, dict) else {}
    payload.update(fingerprint_extra or {})
    agent = overrides.get('agent')
    operation, conflict = record_operation_service.register_operation(
        project=project, user=request.user,
        executor='agent' if agent is not None else 'local', agent=agent,
        operation_id=operation_uuid, payload=payload)
    if conflict == 'fingerprint':
        # 同 id 异参数：标签页 ID 不能代替授权，服务端始终拒绝；响应携带
        # data.reason='fingerprint'，前端仅对该标识换新 id 重交（Agent 忙/离线等
        # 409 语义不同，不重交）
        return Response(api_response(
            code=409, message='检测到参数已修改，将按新录制重新提交',
            data={'reason': 'fingerprint'}),
            status=status.HTTP_409_CONFLICT)
    if conflict == 'ownership':
        return Response(api_response(
            code=409, message='该创建编号已被其他用户占用，请重新提交'),
            status=status.HTTP_409_CONFLICT)
    if operation is None:
        return Response(api_response(code=500, message='operation 登记失败'),
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    if operation.status != 'pending':
        data = {'operation': _operation_payload(operation)}
        if operation.session_id:
            data['session'] = RecordSessionSerializer(operation.session).data
        return Response(api_response(message='该创建请求已在处理（幂等重放）', data=data),
                        status=status.HTTP_200_OK)
    if not record_operation_service.mark_dispatched(operation):
        # 并发重放单赢家：pending→dispatched 已被另一请求认领
        data = {'operation': _operation_payload(operation)}
        if operation.session_id:
            data['session'] = RecordSessionSerializer(operation.session).data
        return Response(api_response(message='该创建请求已在处理（幂等重放）', data=data),
                        status=status.HTTP_200_OK)

    session = RecordSession.objects.create(**overrides)
    RecordSessionOperation.objects.filter(pk=operation.pk).update(session=session)
    operation.session = session

    if agent is not None:
        response = _dispatch_to_agent(agent, session)
        if response.status_code == status.HTTP_201_CREATED:
            record_operation_service.mark_started(operation)  # A3（含 reused 幂等）
        else:
            record_operation_service.mark_failed(operation)  # A2：会话已撤回
        operation.refresh_from_db()
        if isinstance(response.data.get('data'), dict):
            response.data['data']['operation'] = _operation_payload(operation)
        return response

    success = recorder_service.start_session(session.id)
    if not success:
        # 保持 recording（可重试；recycle_stale_sessions 兜底回收），不回滚为 stopped；
        # operation 置 failed 并保留 session_id，由截止扫描池接管（L2/L8）
        logger.warning(f'录制会话 {session.id} 启动失败（保留 recording 供重试）')
        if session.pre_cases:
            # US-RECORD-05：前置链会话启动失败落 prep_failed（前端据 prep-retry 重试）
            recorder_service._mark_prep_failed(
                session.id, '录制浏览器启动失败，可重试；请检查 host 或服务端日志')
            session.refresh_from_db()
        record_operation_service.mark_failed(operation)
        operation.refresh_from_db()
        return Response(api_response(code=500, message='录制会话启动失败，可重试；请检查 host 或服务端日志',
                                     data={**RecordSessionSerializer(session).data,
                                           'operation': _operation_payload(operation)}),
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    record_operation_service.mark_started(operation)  # L3
    operation.refresh_from_db()
    return Response(api_response(message=created_message,
                                 data={**RecordSessionSerializer(session).data,
                                       'operation': _operation_payload(operation)}),
                    status=status.HTTP_201_CREATED)


@api_view(['GET', 'POST'])
def record_session_list_create(request, project_id):
    """GET 列表（分页+keyword）/ POST 创建并启动录制。"""
    project, err = _get_project_or_err(request, project_id)
    if err:
        return err

    if request.method == 'GET':
        keyword = request.query_params.get('keyword', '').strip()
        # prefetch steps：step_count 走缓存，避免每行一次 COUNT 查询（N+1）
        qs = RecordSession.objects.filter(project=project).prefetch_related('steps').order_by('-created_at')
        if keyword:
            qs = qs.filter(name__icontains=keyword)
        page, page_size = _safe_page_params(request)
        total = qs.count()
        rows = list(qs[(page - 1) * page_size: page * page_size])
        # US-RECORD-05：pre_case_items 一次预取（前置名称 + 最近成功耗时），零逐行查询
        pre_ids = {pid for row in rows for pid in (row.pre_cases or [])
                   if isinstance(pid, int)}
        context = {
            'pre_case_name_map': dict(
                TestCase.objects.filter(id__in=pre_ids).values_list('id', 'name')),
            'success_duration_map': success_duration_map(pre_ids),
        }
        return Response(api_response(data={
            'results': RecordSessionSerializer(rows, many=True, context=context).data,
            'total': total,
        }))

    # POST：创建 + 启动（headed 浏览器）
    name = str(request.data.get('name', '')).strip()
    host = str(request.data.get('host', '')).strip()
    if not name:
        return Response(api_response(code=400, message='name 必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    mode = str(request.data.get('mode', 'manual')).strip() or 'manual'
    if mode not in ('manual', 'ai'):
        return Response(api_response(code=400, message='mode 仅支持 manual/ai'),
                        status=status.HTTP_400_BAD_REQUEST)

    # 录制要素入库（US-ENTRY-01 BR-10）：保存为用例时透传到用例属性
    screenshot_all = bool(request.data.get('screenshot_all', True))
    try:
        retry_count = min(max(int(request.data.get('retry_count', 1)), 1), 5)
    except (TypeError, ValueError):
        retry_count = 1
    # US-ENV-01：HTTPS 证书放行（会话级覆盖；不传=NULL 继承项目级）
    ignore_https_errors = request.data.get('ignore_https_errors', None)
    if ignore_https_errors is not None:
        ignore_https_errors = bool(ignore_https_errors)
    # US-ENV-02：视口分辨率（可选；对象或 'WxH' 字符串；不传=NULL 录制端回退默认）
    viewport, err = _parse_viewport(request.data.get('viewport'))
    if err:
        return err
    # US-AUTH-02 B1：「启动登录态」选择（可空=不注入；属本项目+host 匹配校验）
    auth_profile, err = _parse_auth_profile(request, project, host)
    if err:
        return err
    auth_mode, err = _parse_auth_mode(request, auth_profile, 'anonymous')
    if err:
        return err
    if auth_mode == 'inherit' and auth_profile is None:
        from apps.ui_auto.services.auth_resolve import resolve_auth_profile
        auth_profile = resolve_auth_profile(case=None, host=host, project=project)
    # US-AGENT-03：可选 Agent（存在则不启本地浏览器，改由 Agent 执行）
    agent, err = _parse_agent(request, project)
    if err:
        return err
    # US-RECORD-05 / WP5.1：录制前置链声明（校验族 + 仅录制形态用例）；候选与拓扑
    # 未通过时一律 400。Agent＋前置在能力门禁放开后走 Agent 前置协调（同一 attempt
    # 协议），未放开时明确 400，不静默降级本地或跳过前置。
    pre_cases, err = _parse_record_pre_cases(request, project.id)
    if err:
        return err
    if pre_cases and agent is not None:
        allowed, reason = agent_pre_chain_capability(agent)
        if not allowed:
            return Response(api_response(code=400, message=reason),
                            status=status.HTTP_400_BAD_REQUEST)
    # H5：绑定时写入前置来源快照，预备前据此检测漂移
    pre_snapshot = (build_pre_case_snapshot(project.id, pre_cases)
                    if pre_cases else {})

    return _create_record_session_with_operation(
        request, project,
        overrides=dict(
            project=project, name=name, host=host, mode=mode,
            # US-RECORD-05：有前置 → 预备中（worker 跑完前置链再置 recording）；无前置保持现状
            status='preparing' if pre_cases else 'recording',
            session_type='web', created_by=request.user,
            screenshot_all=screenshot_all, retry_count=retry_count,
            ignore_https_errors=ignore_https_errors, auth_mode=auth_mode,
            auth_profile=auth_profile, viewport=viewport, agent=agent, pre_cases=pre_cases,
            pre_case_snapshot=pre_snapshot,
        ))


@api_view(['GET', 'DELETE'])
def record_session_detail(request, session_id):
    """GET 详情 / DELETE 删除（录制中先停止；前置现场未收口一律 409）。"""
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    if request.method == 'GET':
        # 信号②（#128 D1 批二 §4.5）：created_by 的详情轮询心跳（60s 滑窗，Redis 承载）
        if request.user.is_authenticated and session.created_by_id == request.user.id:
            record_operation_service.mark_poll_claim(session.id, request.user.id)
        return Response(api_response(data=RecordSessionSerializer(session).data))

    # D1：attempt 未收口（执行中/清理协调中）时不得删行——session:<id> 与
    # agent:<id>:session 会失去归属继续占着设备，后续下发 409。只下发停止，等
    # prep_ack 的 cleaned/lost 或丢失扫描收口后才允许删除。
    state = prep_attempt.state_of(session)
    if prep_attempt.attempt_needs_cleanup(state):
        if (state.get('execution') == prep_attempt.EXECUTION_AGENT
                and session.agent_id):
            if state.get('internal_phase') == prep_attempt.PHASE_CLEANUP_PENDING:
                agent_service.request_prep_cleanup_stop(session)  # 清理协调中：重发 stop
            else:
                agent_service.stop_agent_session(session)  # 条件取消 + 带 attempt 的 stop
        else:
            recorder_service.stop_session(session.id)  # 本地：中断 worker，由其收口
        return Response(
            api_response(code=409, message='前置清理未完成，请稍候重试删除'),
            status=status.HTTP_409_CONFLICT)

    if session.status in ('recording', 'preparing'):
        if session.agent_id:
            agent_service.stop_agent_session(session)
        else:
            recorder_service.stop_session(session.id)
        session.refresh_from_db()
        if prep_attempt.attempt_needs_cleanup(prep_attempt.state_of(session)):
            # 停止期间 attempt 又被推进（整链重试/ready 竞争）：保留映射等回执/扫描
            return Response(
                api_response(code=409, message='前置清理未完成，请稍候重试删除'),
                status=status.HTTP_409_CONFLICT)
    if session.agent_id:
        # 已收口的会话删除前幂等补释放占用：删行后 prep_ack/扫描都不再找得到归属
        agent_service.release_session_occupancy(session)
    _purge_dryrun_residue(session)  # #36：级联清试跑临时用例/报告/磁盘残留
    session.delete()
    return Response(api_response(message='删除成功'))


def _get_operation_or_err(request, operation_id):
    """operation 归属三重校验（#128 D1 批二 1.4）：存在性+项目+创建者。

    不存在或跨项目统一 404（不泄露存在性）；非创建者 403（权限撤销后驱动类操作
    一律拒绝，服务端清理链不受影响——D-7）。
    """
    try:
        operation = RecordSessionOperation.objects.select_related(
            'session', 'agent', 'project').get(operation_id=operation_id)
    except RecordSessionOperation.DoesNotExist:
        return None, Response(api_response(code=404, message='operation 不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, operation.project):
        return None, Response(api_response(code=404, message='operation 不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if operation.created_by_id != request.user.id:
        return None, Response(api_response(code=403, message='仅 operation 创建者可操作'),
                              status=status.HTTP_403_FORBIDDEN)
    return operation, None


def _operation_detail_payload(operation) -> dict:
    session = operation.session
    return {
        'operation_id': str(operation.operation_id),
        'status': operation.status,
        'executor': operation.executor,
        'session': ({'id': session.id, 'name': session.name, 'status': session.status}
                    if session else None),
        'cleanup_result': operation.cleanup_result,
        'created_at': operation.created_at,
        'updated_at': operation.updated_at,
    }


@api_view(['GET'])
def record_operation_detail(request, operation_id):
    """GET /ui/record-operations/<operation_id>/ —— 创建编排状态查询（恢复/重放核对用）。"""
    operation, err = _get_operation_or_err(request, operation_id)
    if err:
        return err
    if operation.session_id:
        # 信号②：created_by 的查询也计入轮询心跳（重进页面即恢复认领信号）
        if request.user.is_authenticated and operation.created_by_id == request.user.id:
            record_operation_service.mark_poll_claim(operation.session_id,
                                                     request.user.id)
    return Response(api_response(data=_operation_detail_payload(operation)))


@api_view(['POST'])
def record_operation_cancel(request, operation_id):
    """POST /ui/record-operations/<operation_id>/cancel/ —— 取消创建编排（幂等，终态 409）。

    local=补偿停止（L5；核对通过才 abandoned，未过留 compensating 交截止扫描）；
    agent+preparing=cancel_agent_prep，Agent 离线受理即返回、收口交既有 attempt
    截止扫描（D-6 推论）；agent+recording 不动（D-4 可恢复拍板）。operation 终态
    一律由「会话终态」驱动（扫描收口），本端点不代置 agent 路径终态。
    """
    operation, err = _get_operation_or_err(request, operation_id)
    if err:
        return err
    if operation.status in ('closed', 'abandoned', 'failed'):
        return Response(api_response(code=409, message=f'operation 已终态（{operation.status}）'),
                        status=status.HTTP_409_CONFLICT)
    session = operation.session
    if operation.executor == 'agent':
        if session is not None and session.status == 'preparing':
            if session.agent_id and session.agent.status == 'online':
                try:
                    agent_service.cancel_agent_prep(session, reason='cancelled')
                except Exception as e:
                    logger.warning(f'operation {operation.operation_id} '
                                   f'取消下发失败（交扫描收口）: {e}')
        return Response(api_response(message='已受理取消（Agent 路径按会话终态收口）',
                                     data=_operation_detail_payload(operation)))
    # local：无进行中资源时直接收口；有则补偿停止 + 核对
    if session is None or session.status not in ('recording', 'preparing'):
        if operation.status in ('pending', 'dispatched'):
            record_operation_service.mark_failed(operation)
        elif (operation.status == 'started'
                and (session is None or session.status != 'prep_failed')):
            # prep_failed 保留给扫描 settle（用户仍可 prep-retry）
            record_operation_service.mark_closed(operation)
        return Response(api_response(message='已受理取消',
                                     data=_operation_detail_payload(operation)))
    record_operation_service.start_compensation(operation)
    operation.refresh_from_db()
    stop_ok = recorder_service.stop_session(session.id)
    verify = recorder_service.verify_session_processes_cleaned(session.id)
    if verify.get('ok'):
        record_operation_service.mark_abandoned(operation, stop_ok=stop_ok,
                                                resource_cleaned=True)
    else:
        record_operation_service.record_compensate_retry(
            operation, stop_ok=stop_ok, last_error='进程标签或会话映射未清除')
    operation.refresh_from_db()
    return Response(api_response(message='已受理取消（资源清理完成或转入扫描退避）',
                                 data=_operation_detail_payload(operation)))


@api_view(['POST'])
def record_session_stop(request, session_id):
    """停止录制（US-RECORD-05：preparing 中停止=中止前置预备，worker 收口 prep_failed）。"""
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    state = prep_attempt.state_of(session)
    if (session.status not in ('recording', 'preparing')
            and prep_attempt.attempt_needs_cleanup(state)):
        # D1 停止路径：前置现场尚未收口（如 prep_failed + cleanup_pending）时只下发
        # 停止并 409，不谎称已停止、也不把会话写成 stopped
        if (state.get('execution') == prep_attempt.EXECUTION_AGENT
                and session.agent_id):
            agent_service.request_prep_cleanup_stop(session)
        else:
            recorder_service.stop_session(session.id)
        session.refresh_from_db()
        return Response(
            api_response(code=409, message='前置清理未完成，请稍候重试停止',
                         data=RecordSessionSerializer(session).data),
            status=status.HTTP_409_CONFLICT)

    if session.status not in ('recording', 'preparing'):
        return Response(api_response(code=400, message=f'会话当前状态为 {session.status}，无法停止'),
                        status=status.HTTP_400_BAD_REQUEST)

    was_preparing = session.status == 'preparing'
    if session.agent_id:
        agent_service.stop_agent_session(session)
    else:
        recorder_service.stop_session(session.id)
    session.refresh_from_db()

    # AI 录制：停录即自动精确匹配（绿标直接关联，黄标建议仍留人工）——
    # 否则紧跟着的 AI 任务自动提交拿不到 element_id，元素库优先写法形同虚设
    if session.mode == 'ai' and not was_preparing:
        try:
            ElementMatcher.match_session_steps(session.id, auto_apply_exact=True)
        except Exception as e:  # 匹配失败绝不阻塞停止（故障隔离）
            logger.warning(f'AI 会话 {session.id} 停录自动匹配失败（忽略）: {e}')

    return Response(api_response(
        message=('中止信号已下发，等待收口' if was_preparing and session.status == 'preparing'
                 else ('已中止前置预备' if was_preparing else '录制已停止')),
        data=RecordSessionSerializer(session).data))


@api_view(['POST'])
def record_session_prep_retry(request, session_id):
    """POST prep-retry/ —— 前置预备失败后重试（US-RECORD-05）。

    仅 prep_failed 可重发：原子认领（filter(status=prep_failed).update 判受影响行数，
    并发下只有一个请求能启动新链）、清空失败留痕与链变量、状态置 preparing 后重启。
    上一次 worker 仍在收尾时 409：否则两个 worker 会重复执行前置、按同一会话标签
    互相清理浏览器。

    H5/H6（2026-10-24 拍板）：可选 accept_drift=true 表示用户确认「使用最新前置步骤」，
    按当前来源重建快照后重发；可选 pre_cases 表示改链后重发（校验族+录制形态同创建口径，
    原子改链并重建快照）。存在未确认的漂移且两者都没带 → 409，不允许绕过确认。
    """
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    info = recorder_service.get_browser(session.id)
    thread = (info or {}).get('thread')
    if thread is not None and thread.is_alive():
        return Response(api_response(code=409, message='上一次前置预备仍在收尾，请稍候重试'),
                        status=status.HTTP_409_CONFLICT)
    if session.status == 'preparing':
        return Response(api_response(code=409, message='前置预备进行中，请稍候'),
                        status=status.HTTP_409_CONFLICT)
    if session.status == 'stopped':
        return Response(api_response(
            code=400, message='会话已停止，无法重发预备；请从用例管理重新录制发起'),
            status=status.HTTP_400_BAD_REQUEST)
    if session.status != 'prep_failed':
        return Response(api_response(code=400,
                                     message=f'会话当前状态为 {session.status}，仅预备失败可重试'),
                        status=status.HTTP_400_BAD_REQUEST)

    # H6：改链重发（链清空按「未声明前置」拒绝；校验族与创建同口径）
    new_chain = None
    if 'pre_cases' in request.data:
        new_chain, err = _parse_record_pre_cases(request, session.project_id)
        if err:
            return err
        if not new_chain:
            return Response(api_response(code=400, message='会话未声明前置用例，无法发起预备'),
                            status=status.HTTP_400_BAD_REQUEST)

    accept_drift = bool(request.data.get('accept_drift'))
    target_chain = new_chain if new_chain is not None else list(session.pre_cases or [])
    if not target_chain:
        return Response(api_response(code=400, message='会话未声明前置用例，无需预备重试'),
                        status=status.HTTP_400_BAD_REQUEST)
    snapshot = build_pre_case_snapshot(session.project_id, target_chain)
    if new_chain is None:
        # H5：每次预备前按库中快照与当前来源重算比对（不能先重建再比，否则会吞掉
        # 「非漂移失败后来源变更」的漂移）；改链视为重建新链快照，跳过比对。
        drift = diff_pre_snapshot(session.pre_case_snapshot, snapshot)
        if drift:
            # 漂移一旦检测到即落 prep_state（即使本次重发被拒），卡片据此展示差异与
            # 「使用最新」出口；不改变 prep_failed 状态与已完成进度。
            # WP2：条件写合并（有 attempt 时带 version CAS），不做整字段读改写覆盖。
            merged_state = prep_attempt.merge_prep_state(session.id, {'drift': drift})
            if merged_state is not None:
                session.prep_state = merged_state
            if not accept_drift:
                message = ('前置来源已删除，需重新绑定' if drift.get('source_deleted')
                           else '前置步骤已变更，需确认使用最新步骤后重发')
                return Response(api_response(code=409, message=message,
                                             data={'drift': drift}),
                                status=status.HTTP_409_CONFLICT)
            if drift.get('source_deleted'):
                return Response(api_response(code=400, message='前置来源已删除，需重新绑定或修改前置'),
                                status=status.HTTP_400_BAD_REQUEST)
    broken = [v for v in snapshot.values() if v.get('error')]
    if broken:
        # 来源已删除/无可用步骤：确认或改链都救不了，直接给明确文案
        return Response(api_response(code=409, message=broken[0]['error'],
                                     data={'drift': broken[0]}),
                        status=status.HTTP_409_CONFLICT)

    # WP3/P0：Agent 会话必须重建 Agent attempt 再下发，不得落到本地 worker；
    # 本地会话按「attempt 已清理 + attempt_id/version 条件认领」重启，不整字段重置 prep_state。
    if session.agent_id:
        return _prep_retry_agent(session, snapshot, new_chain, target_chain)
    return _prep_retry_local(session, snapshot, new_chain, target_chain)


def _prep_retry_agent(session, snapshot, new_chain, target_chain):
    """Agent 前置重试：released + 占用校验后建新 attempt，再重新下发 start_session。"""
    agent = Agent.objects.filter(
        pk=session.agent_id, project_id=session.project_id).first()
    if agent is None:
        return Response(api_response(code=409, message='执行设备已解绑，无法重发前置预备'),
                        status=status.HTTP_409_CONFLICT)
    if agent.status not in ('online', 'busy'):
        return Response(api_response(code=409, message='Agent 当前离线，无法重发前置预备'),
                        status=status.HTTP_409_CONFLICT)

    updates = {'pre_case_snapshot': snapshot}
    if new_chain is not None:
        updates['pre_cases'] = target_chain
    claimed = RecordSession.objects.filter(
        id=session.id, status='prep_failed').update(**updates)
    if not claimed:
        session.refresh_from_db()
        return Response(api_response(code=409, message='会话状态已被其他操作变更，请刷新后重试'),
                        status=status.HTTP_409_CONFLICT)
    session.refresh_from_db()

    try:
        # 只接受已清理（cleaned/lost）的上一 attempt 且 Agent 无残留占用
        agent_service.retry_prep_attempt(session)
    except agent_service.PrepAttemptConflict as e:
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)

    try:
        agent_service.start_agent_session(agent, session)
    except agent_service.AgentSessionBusy as e:
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)
    except agent_service.AgentOffline as e:
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)
    except agent_service.AgentChannelUnavailable as e:
        # 计划/attempt 已就绪但指令未送达：不静默降级本地，等待通道恢复或截止扫描收口
        logger.warning(f'会话 {session.id} 前置重试下发失败: {e}')
        return Response(api_response(code=503, message=str(e)),
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)

    session.refresh_from_db()
    logger.info(f'会话 {session.id} 前置预备已重新下发 Agent（pre_cases={session.pre_cases}）')
    return Response(api_response(message='已重新下发前置预备',
                                 data=RecordSessionSerializer(session).data))


def _prep_retry_local(session, snapshot, new_chain, target_chain):
    """本地前置重试：上一 attempt 未清理一律 409；认领带 attempt_id/version 条件。"""
    state = prep_attempt.state_of(session)
    attempt_id = state.get('attempt_id')
    if attempt_id and not prep_attempt.attempt_released(state):
        return Response(api_response(code=409, message='上一前置 attempt 清理未完成，暂不可重试'),
                        status=status.HTTP_409_CONFLICT)
    if state.get('execution') == prep_attempt.EXECUTION_AGENT:
        return Response(api_response(code=409, message='会话仍绑定 Agent 前置 attempt，暂不可本地重试'),
                        status=status.HTTP_409_CONFLICT)

    filters = {'id': session.id, 'status': 'prep_failed'}
    updates = {'status': 'preparing', 'pre_chain_vars': {},
               'pre_case_snapshot': snapshot}
    if attempt_id:
        filters['prep_state__attempt_id'] = attempt_id
        if isinstance(state.get('version'), int):
            filters['prep_state__version'] = state['version']
    else:
        filters['prep_state__attempt_id__isnull'] = True
    if new_chain is not None:
        updates['pre_cases'] = target_chain
    claimed = RecordSession.objects.filter(**filters).update(**updates)
    if not claimed:
        session.refresh_from_db()
        return Response(api_response(code=409, message='会话状态已被其他操作变更，请刷新后重试'),
                        status=status.HTTP_409_CONFLICT)
    session.refresh_from_db()

    if not recorder_service.start_session(session.id):
        logger.warning(f'会话 {session.id} 预备重试启动失败')
        # 回滚认领：仍 preparing 且未创建新 attempt（attempt_id/version 未变）才回落
        rollback = {'id': session.id, 'status': 'preparing'}
        if attempt_id:
            rollback['prep_state__attempt_id'] = attempt_id
            if isinstance(state.get('version'), int):
                rollback['prep_state__version'] = state['version']
        else:
            rollback['prep_state__attempt_id__isnull'] = True
        RecordSession.objects.filter(**rollback).update(status='prep_failed')
        session.refresh_from_db()
        return Response(api_response(code=500, message='前置预备重启失败，可重试',
                                     data=RecordSessionSerializer(session).data),
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    logger.info(f'会话 {session.id} 前置预备已重试（pre_cases={session.pre_cases}）')
    return Response(api_response(message='已重新开始前置预备',
                                 data=RecordSessionSerializer(session).data))


# ============ 录制步骤 API（1.4.2） ============

def _get_step_or_err(request, step_id):
    try:
        step = RecordStep.objects.select_related('session__project').get(id=step_id)
    except RecordStep.DoesNotExist:
        return None, Response(api_response(code=404, message='步骤不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, step.session.project):
        return None, Response(api_response(code=403, message='无权操作该步骤'),
                              status=status.HTTP_403_FORBIDDEN)
    return step, None


@api_view(['GET', 'POST'])
def record_step_list(request, session_id):
    """GET 步骤列表（seq 升序）/ POST 插入断言步骤（US-ASSERT-02 A1）。"""
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    if request.method == 'GET':
        # select_related('element')：element_name/locator_desc（US-ELEM-04 N3）逐行取值不制造 N+1
        steps = session.steps.select_related('element').order_by('seq')
        return Response(api_response(data={
            'results': RecordStepSerializer(steps, many=True).data,
            'total': steps.count(),
        }))

    # POST：插入断言步骤（停录后操作口径：录制中一律拒绝）
    if session.status == 'recording':
        return Response(api_response(code=400, message='录制中不可插入断言，请先停止录制'),
                        status=status.HTTP_400_BAD_REQUEST)

    action = str(request.data.get('action', '')).strip()
    allowed = ('assert_text', 'assert_visible', 'assert_count', 'assert_hidden',
               'assert_attribute', 'assert_url', 'assert_title')
    if action not in allowed:
        return Response(api_response(code=400, message=f'action 仅支持 {"/".join(allowed)}'),
                        status=status.HTTP_400_BAD_REQUEST)
    method = str(request.data.get('method', '')).strip()
    value = str(request.data.get('value', '')).strip()
    # #112：URL/标题断言是页面级断言，无元素定位
    page_level = action in ('assert_url', 'assert_title')
    if not page_level and (not method or not value):
        return Response(api_response(code=400, message='method、value 必填'),
                        status=status.HTTP_400_BAD_REQUEST)

    input_value = str(request.data.get('input_value', '')).strip()
    # 期望值必填族：text/attribute/url/title（visible/hidden 不需要）
    if action in ('assert_text', 'assert_attribute', 'assert_url', 'assert_title') \
            and not input_value:
        return Response(api_response(code=400, message=f'{action} 的期望值（input_value）必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    if action == 'assert_count':
        if not input_value:
            return Response(api_response(code=400, message='计数断言的期望数量（input_value）必填'),
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            if int(input_value) < 0:
                raise ValueError
        except (TypeError, ValueError):
            return Response(api_response(code=400, message='计数断言的期望数量必须为非负整数'),
                            status=status.HTTP_400_BAD_REQUEST)

    # #112 操作符/属性名（extra 白名单；非法操作符按动作拒绝）
    raw_extra = request.data.get('extra')
    raw_extra = raw_extra if isinstance(raw_extra, dict) else {}
    operator = str(raw_extra.get('operator') or '').strip().lower()
    attribute = str(raw_extra.get('attribute') or '').strip()
    allowed_operators = {
        'assert_text': ('contains', 'eq', 'not_contains', 'regex'),
        'assert_count': ('eq', 'ge', 'le'),
        'assert_attribute': ('eq', 'contains'),
        'assert_url': ('contains', 'eq', 'regex'),
        'assert_title': ('contains', 'eq', 'regex'),
    }.get(action, ())
    if operator and operator not in allowed_operators:
        return Response(api_response(
            code=400, message=f'{action} 不支持的操作符 {operator}（可选 {"/".join(allowed_operators)}）'),
            status=status.HTTP_400_BAD_REQUEST)
    if action == 'assert_attribute' and not attribute:
        return Response(api_response(code=400, message='属性断言需提供属性名（extra.attribute）'),
                        status=status.HTTP_400_BAD_REQUEST)
    step_extra = {}
    if operator:
        step_extra['operator'] = operator
    if attribute:
        step_extra['attribute'] = attribute

    try:
        elem_index = int(request.data.get('elem_index', 0))
    except (TypeError, ValueError):
        elem_index = 0

    # element 归属校验：只能关联同项目元素（与 record_step_detail PATCH 同口径，1.7.3-Y4）
    element_id = request.data.get('element')
    if element_id is not None and not Element.objects.filter(
            id=element_id, project=session.project).exists():
        return Response(api_response(code=400, message='element 不属于该项目'),
                        status=status.HTTP_400_BAD_REQUEST)

    # after_seq 缺省=追加末尾；给定=插到该 seq 之后，后续步骤 seq 顺延保持连续
    # （两阶段偏移避开 unique_together(session, seq)，与 reorder 同套路）
    after_seq = request.data.get('after_seq')
    if after_seq is not None:
        try:
            after_seq = int(after_seq)
        except (TypeError, ValueError):
            return Response(api_response(code=400, message='after_seq 必须为整数'),
                            status=status.HTTP_400_BAD_REQUEST)

    with transaction.atomic():
        max_seq = session.steps.aggregate(m=models.Max('seq'))['m'] or 0
        if after_seq is None:
            new_seq = max_seq + 1
        else:
            # 收敛到 [0, max_seq]，越界视为追加末尾，保证 seq 连续不断档
            after_seq = max(0, min(after_seq, max_seq))
            RecordStep.objects.filter(
                session=session, seq__gt=after_seq
            ).update(seq=models.F('seq') + 1000000)
            RecordStep.objects.filter(
                session=session, seq__gt=after_seq + 1000000
            ).update(seq=models.F('seq') - 1000000 + 1)
            new_seq = after_seq + 1
        step = RecordStep.objects.create(
            session=session, seq=new_seq, action=action,
            method=method, value=value, elem_index=elem_index,
            input_value=input_value, element_id=element_id, extra=step_extra,
        )

    # US-ELEM-01：断言步骤落库后同样自动建库；page_title 可选（缺失走「未命名元素-序号」降级）
    page_title = request.data.get('page_title')
    if not isinstance(page_title, str):
        page_title = ''
    try:
        auto_bind_record_step(step, page_title=page_title)
    except Exception as e:
        logger.warning(f'断言步骤 {step.id} 自动建库异常（忽略）: {e}')

    return Response(api_response(message='断言步骤已插入',
                                 data=RecordStepSerializer(step).data),
                    status=status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
def record_step_detail(request, step_id):
    """PATCH 更新步骤（action/method/value/input_value/extra/element）/ DELETE 删除并前移后续 seq。

    #51：步骤已关联元素库且改定位（method/value）时必须显式带 sync_element——
    step=仅改本步并解绑元素库；library=同事务同步更新关联 Element 定位；缺省 400（不再静默丢弃）。
    US-ELEM-04 审查修复：定位与现值逐字节比对，未实际改动（前端恒提交 method/value，
    仅改输入值等非定位字段）时保持绑定并忽略 sync_element，不再误解绑/误同步改库。
    """
    step, err = _get_step_or_err(request, step_id)
    if err:
        return err

    if request.method == 'PATCH':
        # element 归属校验：只能关联同项目元素（1.7.3-Y4，防跨项目串链）
        element_id = request.data.get('element')
        if element_id is not None and not Element.objects.filter(
                id=element_id, project=step.session.project).exists():
            return Response(api_response(code=400, message='element 不属于该项目'),
                            status=status.HTTP_400_BAD_REQUEST)
        # #51：已关联元素库的步骤改定位——生成脚本元素库优先（tool_get_object），
        # 步骤内联定位会被吞掉，必须显式二选一（缺省 400，不再静默丢弃）
        sync_element = str(request.data.get('sync_element', '') or '').strip()
        if sync_element not in ('', 'step', 'library'):
            return Response(api_response(code=400, message='sync_element 仅支持 step/library'),
                            status=status.HTTP_400_BAD_REQUEST)
        linked_element_id = step.element_id
        # 定位真值比对：仅在 method/value 与现值不同时才算「改定位」，
        # 未变时保持绑定、忽略随包提交的 sync_element
        locator_changed = (
            ('method' in request.data and str(request.data.get('method') or '') != step.method)
            or ('value' in request.data and str(request.data.get('value') or '') != step.value))
        if linked_element_id and locator_changed and not sync_element:
            return Response(api_response(
                code=400,
                message='该步骤已关联元素库，请指定 sync_element=step（仅改本步并解绑）或 library（同步改库）'),
                status=status.HTTP_400_BAD_REQUEST)
        serializer = RecordStepSerializer(step, data=request.data, partial=True)
        if not serializer.is_valid():
            return Response(api_response(code=400, message='参数错误', data=serializer.errors),
                            status=status.HTTP_400_BAD_REQUEST)
        message = '保存成功'
        with transaction.atomic():
            serializer.save()
            if linked_element_id and locator_changed and sync_element == 'step':
                # 仅改本步：解绑元素库（内联定位自此生效），元素本身不动
                step.element = None
                step.save(update_fields=['element'])
                message = '保存成功，已解除与元素库的关联'
            elif linked_element_id and locator_changed and sync_element == 'library':
                # 同步改库：关联元素定位随本步更新（影响所有引用该元素处）
                element = Element.objects.get(id=linked_element_id)
                element.method = step.method
                element.value = step.value
                element.save(update_fields=['method', 'value', 'updated_at'])
                message = '保存成功，已同步更新元素库定位'
        step.refresh_from_db()
        return Response(api_response(message=message, data=RecordStepSerializer(step).data))

    # DELETE：删除后重排后续步骤的 seq，保持连续
    session_id = step.session_id
    deleted_seq = step.seq
    with transaction.atomic():
        step.delete()
        RecordStep.objects.filter(
            session_id=session_id, seq__gt=deleted_seq
        ).update(seq=models.F('seq') - 1)
    return Response(api_response(message='删除成功'))


@api_view(['PUT'])
def record_step_reorder(request, session_id):
    """PUT steps/reorder/ —— 请求体 {"step_ids": [3,1,5,2]} 按目标顺序重排。

    两阶段提交避开 unique_together(session, seq)：先整体加大偏移量
    （不能置负——PositiveIntegerField 带 CHECK 约束 seq>=0），再按目标顺序写入 1..N。
    """
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    step_ids = request.data.get('step_ids')
    if not isinstance(step_ids, list) or not step_ids:
        return Response(api_response(code=400, message='step_ids 必须为非空数组'),
                        status=status.HTTP_400_BAD_REQUEST)

    existing_ids = set(session.steps.values_list('id', flat=True))
    if set(step_ids) != existing_ids:
        return Response(api_response(code=400, message='step_ids 与会话步骤不匹配'),
                        status=status.HTTP_400_BAD_REQUEST)

    with transaction.atomic():
        RecordStep.objects.filter(session=session).update(seq=models.F('seq') + 1000000)
        for idx, sid in enumerate(step_ids, start=1):
            RecordStep.objects.filter(id=sid, session=session).update(seq=idx)

    steps = session.steps.all().order_by('seq')
    return Response(api_response(message='重排成功',
                                 data={'results': RecordStepSerializer(steps, many=True).data}))


# ============ 元素匹配与一键入库 API（1.5.2） ============

@api_view(['POST'])
def record_session_match_elements(request, session_id):
    """POST match-elements/ —— 批量匹配会话步骤与项目元素库。

    auto_apply（默认 True）：精确命中自动回填 step.element（仅填空位，BR-7）；
    相似建议只返回不自动关联。
    since_seq（可选，US-RECORDUX-01 BR-5）：仅对 seq > 水位的步骤跑匹配（角标增量
    轮询用，配 auto_apply=False 纯只读）；非法/缺失按全量（向后兼容）。
    step_id（可选，US-ELEM-04 N2）：单步反查模式——唯一精确命中且 auto_apply 时
    回填该步骤 element；多命中/建议返回列表人工挑（A2 PATCH 落绑）。
    """
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    auto_apply = request.data.get('auto_apply', True)
    if not isinstance(auto_apply, bool):
        auto_apply = True

    step_id = request.data.get('step_id')
    if step_id is not None:
        return _match_single_step(session, step_id, auto_apply)

    since_seq = request.data.get('since_seq')
    if not isinstance(since_seq, int) or isinstance(since_seq, bool) or since_seq < 0:
        since_seq = None

    try:
        result = ElementMatcher.match_session_steps(
            session_id=session.id, auto_apply_exact=auto_apply, since_seq=since_seq)
    except Exception as e:
        logger.error(f'批量匹配失败: session={session_id}, error={e}')
        return Response(api_response(code=500, message='匹配失败，请查看服务端日志'),
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    return Response(api_response(
        message=f"匹配完成：精确命中 {result['exact_matched']}，建议 {result['has_suggestions']}，未匹配 {result['unmatched']}",
        data=result))


def _element_brief(element):
    """N2/换绑场景的元素摘要行（disabled 供前端置灰「已停用」，E3）。"""
    return {'id': element.id, 'name': element.name, 'method': element.method,
            'value': element.value, 'disabled': element.disabled}


def _match_single_step(session, step_id, auto_apply):
    """US-ELEM-04 N2：单步反查绑定（步骤编辑器「绑定到元素库」/歧义列表数据源）。

    唯一精确命中且 auto_apply → 回填 step.element（仅填空位，ELEM-01 BR-6/BR-7 口径，
    disabled 元素不自动绑——绑了也会在执行链被阻断）；多命中（理论防御分支：项目内
    method+value 有唯一约束）或零命中转相似建议 → 返回列表人工挑，bound=False；
    步骤已绑定 → 幂等 bound=True。
    """
    if isinstance(step_id, bool):
        step_id = None
    try:
        step_id = int(step_id)
    except (TypeError, ValueError):
        step_id = None
    step = session.steps.filter(id=step_id).first() if step_id else None
    if step is None:
        return Response(api_response(code=400, message='step_id 非法或步骤不属于该会话'),
                        status=status.HTTP_400_BAD_REQUEST)

    if step.element_id:
        element = Element.objects.filter(id=step.element_id).first()
        return Response(api_response(message='步骤已绑定元素', data={
            'step_id': step.id, 'bound': True,
            'exact': [_element_brief(element)] if element else [],
            'suggestions': [],
        }))

    exacts = []
    if step.method and step.value:
        exacts = list(Element.objects.filter(
            project_id=session.project_id, method=step.method, value=step.value))

    if len(exacts) == 1:
        element = exacts[0]
        bound = False
        if auto_apply and not element.disabled:
            step.element_id = element.id
            step.save(update_fields=['element'])
            bound = True
        return Response(api_response(
            message='已绑定元素' if bound else '命中候选（未自动绑定）',
            data={'step_id': step.id, 'bound': bound,
                  'exact': [_element_brief(element)], 'suggestions': []}))

    if len(exacts) > 1:
        return Response(api_response(message='存在多个同定位元素，请人工选择', data={
            'step_id': step.id, 'bound': False,
            'exact': [_element_brief(el) for el in exacts], 'suggestions': [],
        }))

    # 零精确命中：相似建议（与批量模式同口径，人工确认后走 A2 PATCH 落绑）
    suggestions = [
        {'element_id': s['element'].id, 'element_name': s['element'].name,
         'method': s['element'].method, 'value': s['element'].value,
         'disabled': s['element'].disabled, 'similarity': s['similarity']}
        for s in ElementMatcher.suggest_candidates(session.project_id, step.tag_html)
    ]
    return Response(api_response(message='无精确命中元素', data={
        'step_id': step.id, 'bound': False, 'exact': [], 'suggestions': suggestions,
    }))


@api_view(['POST'])
def record_step_save_as_element(request, step_id):
    """POST save-as-element/ —— 步骤定位信息入库为新元素，并回填 step.element。

    已存在相同 method+value 的元素时直接关联，不重复创建（created=false）。
    请求体（可选）：{name, page}。
    """
    step, err = _get_step_or_err(request, step_id)
    if err:
        return err

    if not step.method or not step.value:
        return Response(api_response(code=400, message='该步骤无定位信息，无法入库'),
                        status=status.HTTP_400_BAD_REQUEST)

    name = str(request.data.get('name') or '').strip() or f'step_{step.id}_{step.action}'
    page = str(request.data.get('page') or '').strip() or 'recorded'

    # 查重→关联/创建→回填整体在同一事务（get_or_create 消除并发查-建窗口，1.5 审查 U1）。
    # PG 下的最终护栏（Element 加 (project,method,value) 唯一约束）留作后续可选硬化。
    defaults = {
        'name': name, 'page': page,
        'tag_html': step.tag_html or '', 'elem_index': 0,
        'created_by': request.user,
        # US-REPAIR-01：备用定位候选仅创建时沉淀；已存在元素不覆盖（保守口径）
        'locators': step.locators or [],
        # US-ELEM-01：手动入库显式标记来源（与模型默认一致，写明便于来源列口径）
        'source': 'manual', 'auto_created': False,
    }
    # US-SELECTOR-03 BR-7：frame 内步骤入库时 frame 链随 extra 透传到元素（回放逐层进入的凭据）
    frame_chain = (step.extra or {}).get('frame_chain')
    if frame_chain:
        defaults['extra'] = {'frame_chain': frame_chain}
    with transaction.atomic():
        element, created = Element.objects.get_or_create(
            project=step.session.project, method=step.method, value=step.value,
            defaults=defaults,
        )
        step.element = element
        step.save(update_fields=['element'])

    if not created:
        return Response(api_response(message='该定位已存在对应元素，已自动关联', data={
            'element_id': element.id, 'element_name': element.name, 'created': False,
        }))

    logger.info(f'步骤 {step_id} 已入库为新元素 {element.id} ({name})')
    return Response(api_response(message='已入库并关联', data={
        'element_id': element.id, 'element_name': element.name, 'created': True,
    }), status=status.HTTP_201_CREATED)


# ============ 脚本生成与回填 API（1.6.2） ============

MAX_SCRIPT_SIZE = 10 * 1024 * 1024  # 与 P4-C 上传大小基线一致


def _get_case_or_err(request, case_id):
    try:
        case = TestCase.objects.select_related('project').get(id=case_id)
    except TestCase.DoesNotExist:
        return None, Response(api_response(code=404, message='用例不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    return case, None


@api_view(['POST'])
def record_session_generate(request, session_id):
    """POST generate/ —— 生成脚本（不落盘），返回内容供前端预览（1.8）。

    请求体（可选）：{unique_input: bool（默认 True）, include_header: bool（默认 True）}
    """
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    if session.status == 'recording':
        return Response(api_response(code=400, message='请先停止录制再生成脚本'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not session.steps.exists():
        return Response(api_response(code=400, message='会话无步骤，无法生成脚本'),
                        status=status.HTTP_400_BAD_REQUEST)

    options = {
        'unique_input': request.data.get('unique_input', True),
        'include_header': request.data.get('include_header', True),
    }
    try:
        result = ScriptGenerator.generate_for_session(session.id, options)
    except Exception as e:
        logger.error(f'脚本生成失败: session={session_id}, error={e}')
        return Response(api_response(code=500, message='脚本生成失败，请查看服务端日志'),
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    # US-REUSE-02：生成期校验错误（var/param 引用与标记不一致）→ 400 不产出
    if result.get('errors'):
        return Response(api_response(code=400, message='；'.join(result['errors'])),
                        status=status.HTTP_400_BAD_REQUEST)

    if session.status != 'generated':
        session.status = 'generated'
        session.save(update_fields=['status'])

    result['session_status'] = session.status
    return Response(api_response(message=f"脚本已生成：{result['step_count']} 个步骤", data=result))


@api_view(['POST'])
def record_session_apply(request, session_id):
    """POST apply/ —— 用户确认后将脚本回填到用例（落盘 clients/client_<pid>/cases/）。

    请求体：{case_id（必填）, script（可选，前端编辑后内容）, unique_input（可选，仅自动生成时生效）,
            secrets（可选，US-SECRET-01：{键名: 真实值} → 脚本写占位符 + 值存 TestCase.secrets）,
            pre_cases（可选，US-SESSION-01 #117：前置用例 id 列表 → 目标用例 patch，未携带不动现值）}
    """
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    case_id = request.data.get('case_id')
    if not case_id:
        return Response(api_response(code=400, message='case_id 必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    case, err = _get_case_or_err(request, case_id)
    if err:
        return err
    if case.project_id != session.project_id:
        return Response(api_response(code=400, message='用例与会话不属于同一项目'),
                        status=status.HTTP_400_BAD_REQUEST)

    # pre_cases（#117）：与用例编辑通道同一校验族，apply 口径=以目标用例为 case_id
    pre_cases = None
    if 'pre_cases' in request.data:
        pre_cases, err = _validate_pre_cases(case.project_id, case.id,
                                             request.data.get('pre_cases'))
        if err:
            return err

    script_content = request.data.get('script')
    if script_content:
        # 前端编辑后的脚本：语法校验（防落盘坏脚本）+ 大小基线（对齐 P4-C 10MB 上传上限）
        if len(script_content.encode('utf-8')) > MAX_SCRIPT_SIZE:
            return Response(api_response(code=400, message='脚本超过 10MB 大小限制'),
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            ast.parse(script_content)
        except SyntaxError as e:
            return Response(api_response(code=400, message=f'脚本语法错误：{e}'),
                            status=status.HTTP_400_BAD_REQUEST)
    else:
        if not session.steps.exists():
            return Response(api_response(code=400, message='会话无步骤，无法生成脚本'),
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            result = ScriptGenerator.generate_for_session(
                session.id, {'unique_input': request.data.get('unique_input', True), 'include_header': True})
            script_content = result['script']
        except Exception as e:
            logger.error(f'脚本生成失败: session={session_id}, error={e}')
            return Response(api_response(code=500, message='脚本生成失败'),
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        # US-REUSE-02：生成期校验错误（var/param 引用与标记不一致）→ 400 不产出
        if result.get('errors'):
            return Response(api_response(code=400, message='；'.join(result['errors'])),
                            status=status.HTTP_400_BAD_REQUEST)

    case_dir = Path(settings.CLIENT_ROOT) / f'client_{session.project_id}' / 'cases'
    script_name = f'recorded_{session.id}_{case.id}_{uuid.uuid4().hex}.py'
    script_path = case_dir / script_name

    # US-SECRET-01：敏感行写占位符 + 明文值兜底清除（保存期权威替换，BR-2 不落明文）；
    # 替换后 AST 复验（占位符/值替换发生在字符串字面量内，语法保持但显式兜底）
    secrets = sanitize_secrets(request.data.get('secrets'))
    if secrets:
        script_content = apply_secret_placeholders(script_content, secrets)
        try:
            ast.parse(script_content)
        except SyntaxError as e:
            return Response(api_response(code=400, message=f'脚本语法错误：{e}'),
                            status=status.HTTP_400_BAD_REQUEST)
    try:
        case_dir.mkdir(parents=True, exist_ok=True)
        with transaction.atomic():
            case = TestCase.objects.select_for_update().get(pk=case.pk, project_id=session.project_id)
            old_script_name = case.script_name
            script_path.write_text(script_content, encoding='utf-8')
            case.script_name = script_name
            case.viewport = session.viewport
            update_fields = ['script_name', 'viewport', 'updated_at']
            if secrets:  # secrets 以最新填写值覆盖更新（无历史版本，AC-4）
                case.secrets = secrets
                update_fields.append('secrets')
            if pre_cases is not None:  # #117：携带即 patch（归一化后值），未携带不动现值
                case.pre_cases = pre_cases
                update_fields.append('pre_cases')
            case.save(update_fields=update_fields)
            # 高级回填同样建立双向绑定（US-ENTRY-01 AC-4：来源=最近一次回填它的会话）
            session.bound_case = case
            session.save(update_fields=['bound_case'])
            if re.fullmatch(r'recorded_\d+_\d+(?:_[0-9a-f]{32})?\.py', old_script_name or ''):
                def remove_previous_if_unused():
                    if not TestCase.objects.filter(project_id=session.project_id, script_name=old_script_name).exists():
                        (case_dir / old_script_name).unlink(missing_ok=True)
                transaction.on_commit(remove_previous_if_unused, robust=True)
    except Exception:
        script_path.unlink(missing_ok=True)
        logger.error('用例脚本回填失败: session=%s, case=%s', session_id, case_id)
        return Response(api_response(code=500, message='回填失败，请重试'),
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    logger.info(f'脚本已回填: session={session_id}, case={case_id}, path={script_path}')
    return Response(api_response(message='脚本已回填到用例', data={
        'case_id': case.id,
        'case_name': case.name,
        'script_name': script_name,
        'script_size': len(script_content.encode('utf-8')),
    }))


@api_view(['POST'])
def case_rerecord(request, case_id):
    """POST /ui/cases/<cid>/rerecord/ —— 用例页「重新录制」（US-ENTRY-02 迭代正门）。

    继承用例属性开新会话：host 取 body.host / 最新绑定会话 host / 项目首个环境；
    screenshot_all/retry_count 继承用例现值；bound_case 绑定该用例（BR-2）。

    WP5.3：Agent 录制同样继承前置声明、来源快照和 Agent 选择；有前置时进入
    preparing 走同一 attempt 协议（能力门禁未放开时明确 400），不再落本地服务。
    """
    case, err = _get_case_or_err(request, case_id)
    if err:
        return err
    if not project_request_allowed(request, case.project):
        return Response(api_response(code=403, message='无权访问该项目'),
                        status=status.HTTP_403_FORBIDDEN)

    # 该用例最近一次录制会话：host、前置来源快照与 Agent 选择的继承来源
    bound = (RecordSession.objects.filter(bound_case=case)
             .select_related('agent').order_by('-id').first())
    host = str(request.data.get('host', '')).strip()
    if not host:
        host = (bound.host if bound and bound.host else '')
    if not host:
        envs = case.project.environments or []
        host = envs[0] if envs else ''
    if not host:
        return Response(api_response(code=400, message='无可用环境地址，请指定 host'),
                        status=status.HTTP_400_BAD_REQUEST)

    mode = str(request.data.get('mode', 'manual')).strip() or 'manual'
    if mode not in ('manual', 'ai'):
        return Response(api_response(code=400, message='mode 仅支持 manual/ai'),
                        status=status.HTTP_400_BAD_REQUEST)

    # US-ENV-01：HTTPS 证书放行（重录表单值优先；缺省→项目级取值，BR-1/AC-7）
    ignore_https_errors = request.data.get('ignore_https_errors', None)
    if ignore_https_errors is not None:
        ignore_https_errors = bool(ignore_https_errors)
    else:
        ignore_https_errors = case.project.ignore_https_errors
    # US-AUTH-02 B2：重录同享「启动登录态」（默认=用例覆盖 ?? 环境默认，可改选）
    auth_profile, err = _parse_auth_profile(request, case.project, host)
    if err:
        return err
    auth_mode, err = _parse_auth_mode(request, auth_profile, case.auth_mode)
    if err:
        return err
    if auth_profile is None and request.data.get('auth_mode') is None:
        from apps.ui_auto.services.auth_resolve import resolve_auth_profile
        auth_profile = resolve_auth_profile(case=case, host=host)

    # US-ENV-02 审核：重录是「变更分辨率」的正式路径——接受新 viewport（未传继承用例值）
    viewport, err = _parse_viewport(request.data.get('viewport'))
    if err:
        return err
    if viewport is None:
        viewport = case.viewport  # NULL 也行——录制端回退默认 1280x720

    # US-AGENT-03 / WP5.3：显式 body.agent 优先（含显式 null=改本地）；
    # 未携带时继承该用例最近一次录制会话的 Agent，避免重录静默换执行位置。
    if 'agent' in request.data:
        agent, err = _parse_agent(request, case.project)
        if err:
            return err
    else:
        agent = bound.agent if bound is not None and bound.agent_id else None

    # US-RECORD-05：重录自动继承目标用例的 pre_cases（有前置则 preparing + 同一条预备链）
    # 继承与普通创建同口径校验「录制形态」：存量脚本形态前置（纯 .py/.xlsx）无来源会话
    # 步骤，进入预备链会直接失败，此处显式 400 而不是静默带上
    pre_cases = []
    for raw in case.pre_cases or []:
        try:
            pre_cases.append(int(raw))
        except (TypeError, ValueError):
            continue
    if pre_cases:
        recordable = pre_recordable_case_ids(case.project_id, pre_cases)
        missing = [pid for pid in pre_cases if pid not in recordable]
        if missing:
            names = dict(TestCase.objects.filter(id__in=missing).values_list('id', 'name'))
            labels = '、'.join(f'「{names.get(pid, f"用例#{pid}")}」' for pid in missing)
            return Response(api_response(
                code=400,
                message=f'前置用例 {labels} 不是录制形态用例（缺少非进行中的来源录制会话或录制步骤），'
                        '无法重录；请先调整前置绑定'),
                status=status.HTTP_400_BAD_REQUEST)

    # WP5.1/5.3：候选与拓扑校验通过后，Agent＋前置仍需能力门禁；未放开明确 400。
    if pre_cases and agent is not None:
        allowed, reason = agent_pre_chain_capability(agent)
        if not allowed:
            return Response(api_response(code=400, message=reason),
                            status=status.HTTP_400_BAD_REQUEST)

    # WP5.3：优先继承上一会话的来源快照（漂移才可被识别并一步不执行）；
    # 无快照/前置集合已变化时按当前来源建立基线，避免旧关系串味。
    pre_snapshot = {}
    if pre_cases:
        inherited = (bound.pre_case_snapshot
                     if bound is not None
                     and list(bound.pre_cases or []) == pre_cases
                     and isinstance(bound.pre_case_snapshot, dict) else {})
        keys = {str(pid) for pid in pre_cases}
        pre_snapshot = ({key: inherited[key] for key in keys}
                        if inherited and keys <= set(inherited)
                        else build_pre_case_snapshot(case.project_id, pre_cases))

    return _create_record_session_with_operation(
        request, case.project,
        overrides=dict(
            project=case.project, name=f'{case.name}-重录', host=host, mode=mode,
            status='preparing' if pre_cases else 'recording',
            session_type='web', created_by=request.user,
            screenshot_all=case.screenshot_all, retry_count=case.retry_counts,
            ignore_https_errors=ignore_https_errors,
            bound_case=case, auth_mode=auth_mode, auth_profile=auth_profile,
            viewport=viewport, agent=agent, pre_cases=pre_cases,
            pre_case_snapshot=pre_snapshot,
        ),
        created_message='已开启重新录制',
        fingerprint_extra={'case_id': case.id})


@api_view(['POST'])
def record_session_rerecord(request, session_id):
    """按原会话配置重新开录，支持尚未绑定正式用例的会话。"""
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err
    if session.status not in ('stopped', 'generated'):
        return Response(api_response(code=400, message='仅已停止的会话可重新录制'),
                        status=status.HTTP_400_BAD_REQUEST)
    return _create_record_session_with_operation(
        request, session.project,
        overrides=dict(
            project=session.project, name=session.name, host=session.host, mode=session.mode,
            status='preparing' if session.pre_cases else 'recording',
            session_type=session.session_type, created_by=request.user,
            screenshot_all=session.screenshot_all, retry_count=session.retry_count,
            ignore_https_errors=session.ignore_https_errors,
            bound_case=session.bound_case, auth_mode=session.auth_mode,
            auth_profile=session.auth_profile, viewport=session.viewport,
            agent=session.agent, pre_cases=list(session.pre_cases or []),
            pre_case_snapshot=dict(session.pre_case_snapshot or {}),
        ),
        created_message='已重新开启录制',
        fingerprint_extra={'source_session_id': session.id})


@api_view(['POST'])
def record_session_abandon_rerecord(request, session_id):
    """POST abandon-rerecord/ —— 放弃本次重录（#33）：解绑 bound_case + 清理重录试跑残留。

    重录会话创建即绑定用例，中途反悔不处置会污染源会话口径（用例列表来源列被空会话劫持）
    并遗留 stopped 孤儿会话数据；解绑后用例来源回退历史有效会话，本会话转为普通会话。
    """
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err
    if not session.bound_case_id:
        return Response(api_response(code=400, message='该会话未绑定用例，无需放弃重录'),
                        status=status.HTTP_400_BAD_REQUEST)

    if session.status in ('recording', 'preparing'):
        recorder_service.stop_session(session.id)
        session.refresh_from_db()
    _purge_dryrun_residue(session)
    session.bound_case = None
    session.save(update_fields=['bound_case', 'updated_at'])

    logger.info(f'已放弃重录: session={session_id}（原绑定用例已解绑，试跑残留已清理）')
    return Response(api_response(message='已放弃本次重录',
                                 data=RecordSessionSerializer(session).data))


@api_view(['POST'])
def record_session_save_as_case(request, session_id):
    """POST save-as-case/ —— 录制后建用例（US-ENTRY-01）：命名 + 撞名阻断 + 创建用例 + 落盘 + 双向绑定。

    请求体：{name（必填）, script（可选，前端编辑后内容）, unique_input（可选，仅自动生成时生效）,
            secrets（可选，US-SECRET-01：{键名: 真实值} → 脚本写占位符 + 值存 TestCase.secrets）,
            pre_cases（可选，US-SESSION-01 #117：前置用例 id 列表，新建时落值）}
    P0a 直存无试跑门禁（D8 限定）；未提供 secrets 时密码维持掩码 ***+TODO 现状（AC-1）。
    """
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    name = str(request.data.get('name', '')).strip()
    if not name:
        return Response(api_response(code=400, message='用例名称必填'),
                        status=status.HTTP_400_BAD_REQUEST)

    # 边界 3：录制中不可保存（无生成即无保存）
    if session.status == 'recording':
        return Response(api_response(code=400, message='录制中不可保存，请先停止录制'),
                        status=status.HTTP_400_BAD_REQUEST)

    # 撞名阻断（D5/BR-2）：不落任何数据、不产生脚本文件
    if TestCase.objects.filter(project_id=session.project_id, name=name).exists():
        return Response(api_response(code=400, message=f'已存在同名用例「{name}」，请改名'),
                        status=status.HTTP_400_BAD_REQUEST)

    # pre_cases（#117 / WP5.4）：省略时继承会话已声明的前置关系（不再落空列表）；
    # 显式提供时走同一校验族（case_id=None 无自身可引），以归一化结果建用例。
    if 'pre_cases' in request.data:
        pre_cases, err = _validate_pre_cases(session.project_id, None,
                                             request.data.get('pre_cases'))
        if err:
            return err
    else:
        pre_cases = list(session.pre_cases or [])

    script_content = request.data.get('script')
    if script_content:
        # 前端编辑后的脚本：语法校验 + 大小基线（与 apply 同款）
        if len(script_content.encode('utf-8')) > MAX_SCRIPT_SIZE:
            return Response(api_response(code=400, message='脚本超过 10MB 大小限制'),
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            ast.parse(script_content)
        except SyntaxError as e:
            return Response(api_response(code=400, message=f'脚本语法错误：{e}'),
                            status=status.HTTP_400_BAD_REQUEST)
    else:
        if not session.steps.exists():
            return Response(api_response(code=400, message='会话无步骤，无法生成脚本'),
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            result = ScriptGenerator.generate_for_session(
                session.id, {'unique_input': request.data.get('unique_input', True), 'include_header': True})
            script_content = result['script']
        except Exception as e:
            logger.error(f'脚本生成失败: session={session_id}, error={e}')
            return Response(api_response(code=500, message='脚本生成失败'),
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        # US-REUSE-02：生成期校验错误（var/param 引用与标记不一致）→ 400 不产出
        if result.get('errors'):
            return Response(api_response(code=400, message='；'.join(result['errors'])),
                            status=status.HTTP_400_BAD_REQUEST)

    # 事务收口：建用例 → 落盘 → script_name 更新 + bound_case 绑定；
    # 失败回滚（用例删除由事务保证）+ 清理落盘文件（无孤儿，BR-5）
    # US-SECRET-01：敏感行写占位符 + 明文值兜底清除（BR-2 不落明文），替换后 AST 复验
    secrets = sanitize_secrets(request.data.get('secrets'))
    if secrets:
        script_content = apply_secret_placeholders(script_content, secrets)
        try:
            ast.parse(script_content)
        except SyntaxError as e:
            return Response(api_response(code=400, message=f'脚本语法错误：{e}'),
                            status=status.HTTP_400_BAD_REQUEST)
    case_dir = Path(settings.CLIENT_ROOT) / f'client_{session.project_id}' / 'cases'
    case_dir.mkdir(parents=True, exist_ok=True)
    script_path = None
    try:
        with transaction.atomic():
            case = TestCase.objects.create(
                project_id=session.project_id, name=name, script_name='',
                retry_counts=session.retry_count, screenshot_all=session.screenshot_all,
                viewport=session.viewport,  # US-ENV-02：会话视口透传（与 retry_counts/screenshot_all 同族）
                auth_mode=session.auth_mode, auth_profile=session.auth_profile,
                secrets=secrets,  # 未提供为 {}（无历史版本，AC-4）
                pre_cases=pre_cases or [],  # #117：归一化（去重保序）后的 id 列表，未携带为 []
                created_by=request.user,
            )
            script_name = f'recorded_{session.id}_{case.id}.py'
            script_path = case_dir / script_name
            script_path.write_text(script_content, encoding='utf-8')
            case.script_name = script_name
            case.save(update_fields=['script_name'])
            session.bound_case = case
            session.save(update_fields=['bound_case'])
    except Exception as e:
        if script_path is not None:
            script_path.unlink(missing_ok=True)
        logger.error(f'保存为用例失败（已回滚）: session={session_id}, name={name}, error={e}')
        return Response(api_response(code=500, message='保存失败，请重试'),
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    logger.info(f'录制直存用例: session={session_id}, case={case.id}, name={name}')
    return Response(api_response(message='已保存为用例', data={
        'case_id': case.id,
        'case_name': case.name,
        'script_name': script_name,
        'script_size': len(script_content.encode('utf-8')),
    }))



# ---- 试跑（US-VERIFY-01：先试跑后保存，is_temp 临时通道 + D8 强制门禁） ----

DRY_RUN_SCRIPT_DIR = '_dryrun'  # 临时脚本隔离子目录（cases/_dryrun/，不入 recorded_ 命名体系）


def _purge_dryrun_residue(session):
    """会话试跑残留级联清理（#36）：_dryrun 临时用例 + 其报告 + 磁盘脚本 + 报告目录/HTML。

    临时用例与 RecordSession 无外键级联（仅 name 约定 _dryrun_s<sid>），会话删除/
    放弃重录（#33）时显式清；报告目录与 html_path 清理口径同 dry-run 旧产物段。
    """
    case = TestCase.objects.filter(
        project_id=session.project_id, name=f'_dryrun_s{session.id}', is_temp=True).first()
    if case:
        reports = TestReport.objects.filter(case=case)
        run_ids = list(reports.values_list('id', flat=True))
        html_paths = [p for p in reports.values_list('html_path', flat=True) if p]
        reports.delete()
        case.delete()
        for run_id in run_ids:
            shutil.rmtree(Path(settings.BASE_DIR) / 'client_runtime' / 'reports' / f'run_{run_id}',
                          ignore_errors=True)
        for p in html_paths:
            try:
                Path(p).unlink(missing_ok=True)
            except OSError:
                pass
    script = (Path(settings.CLIENT_ROOT) / f'client_{session.project_id}' / 'cases'
              / DRY_RUN_SCRIPT_DIR / f'dryrun_{session.id}.py')
    script.unlink(missing_ok=True)


@api_view(['POST'])
def record_session_dry_run(request, session_id):
    """POST dry-run/ —— 试跑触发（US-VERIFY-01 BR-8）：不建正式用例，is_temp 临时用例走既有执行管线真跑。

    请求体：{script（可选，前端编辑后内容）, unique_input（可选，仅自动生成时生效）,
            secrets（可选，BR-6：随脚本一次传输，试跑结束即弃——report_result 终态清 temp case.secrets）}
    临时用例每会话一个（_dryrun_s<sid>），create_run 的 409 幂等直接覆盖同会话试跑并发；
    409 响应附带进行中 run_id（前端挂轮询即刷新恢复，AC-4）。
    """
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    # 前置校验（沿用生成/保存口径 + AC-7 环境检查）
    if session.status == 'recording':
        return Response(api_response(code=400, message='录制中不可试跑，请先停止录制'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not session.steps.exists():
        return Response(api_response(code=400, message='会话无步骤，无法试跑'),
                        status=status.HTTP_400_BAD_REQUEST)
    host = (session.host or '').strip()
    if not host:
        return Response(api_response(code=400, message='会话未配置目标环境，无法试跑'),
                        status=status.HTTP_400_BAD_REQUEST)
    from apps.ui_auto.views import _is_valid_host
    if not _is_valid_host(host):
        return Response(api_response(code=400, message='会话目标环境地址格式不正确'),
                        status=status.HTTP_400_BAD_REQUEST)

    script_content = request.data.get('script')
    if script_content:
        if len(script_content.encode('utf-8')) > MAX_SCRIPT_SIZE:
            return Response(api_response(code=400, message='脚本超过 10MB 大小限制'),
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            ast.parse(script_content)  # AC-6：语法错误试跑启动前拦截
        except SyntaxError as e:
            return Response(api_response(code=400, message=f'脚本语法错误：{e}'),
                            status=status.HTTP_400_BAD_REQUEST)
    else:
        try:
            result = ScriptGenerator.generate_for_session(
                session.id, {'unique_input': request.data.get('unique_input', True), 'include_header': True})
            script_content = result['script']
        except Exception as e:
            logger.error(f'试跑脚本生成失败: session={session_id}, error={e}')
            return Response(api_response(code=500, message='脚本生成失败'),
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        # US-REUSE-02：生成期校验错误（var/param 引用与标记不一致）→ 400 不产出
        if result.get('errors'):
            return Response(api_response(code=400, message='；'.join(result['errors'])),
                            status=status.HTTP_400_BAD_REQUEST)

    # 敏感值（BR-6）：随脚本一次传输 → 占位符形态落临时脚本 + secrets 暂存临时用例（结束即弃）
    secrets = sanitize_secrets(request.data.get('secrets'))
    if secrets:
        script_content = apply_secret_placeholders(script_content, secrets)
        try:
            ast.parse(script_content)
        except SyntaxError as e:
            return Response(api_response(code=400, message=f'脚本语法错误：{e}'),
                            status=status.HTTP_400_BAD_REQUEST)

    # US-REUSE-02 试跑兜底：脚本含 {{param.x}} 占位时，临时用例本无数据表会撞
    # 执行端「空表+占位直接失败」校验——用会话步骤的 param 标记 + 录制原值合成
    # 单行数据表，走真实分组渲染管线试跑（占位含意随之验证）；无占位时重置为空，
    # 避免残留旧兜底行干扰后续试跑
    param_fallback = []
    if '{{param.' in script_content:
        row = {}
        for st in session.steps.all().order_by('seq'):
            extra = st.extra or {}
            if extra.get('param_name'):
                row[extra['param_name']] = st.input_value or ''
        if row:
            param_fallback = [row]

    case_dir = Path(settings.CLIENT_ROOT) / f'client_{session.project_id}' / 'cases' / DRY_RUN_SCRIPT_DIR
    case_dir.mkdir(parents=True, exist_ok=True)

    # 临时用例每会话一个（name 唯一约定）；先取后查进行中 run（409 预检，避免覆盖活动试跑的脚本）
    case, _ = TestCase.objects.get_or_create(
        project_id=session.project_id, name=f'_dryrun_s{session.id}', is_temp=True,
        defaults={'retry_counts': session.retry_count,
                  'screenshot_all': session.screenshot_all, 'created_by': request.user,
                  'auth_mode': session.auth_mode, 'auth_profile': session.auth_profile,
                  'viewport': session.viewport})  # US-ENV-02：会话视口随行
    active = TestReport.objects.filter(case=case, status__in=['queued', 'running']).first()
    if active:
        return Response(api_response(code=409, message='该会话已有进行中的试跑任务',
                                     data={'run_id': active.id}),
                        status=status.HTTP_409_CONFLICT)

    def run_fn(injected_vars=None, pre_session_state=None, chain_vars=None):
        """原「事务内换脚本/清旧试跑 + create_run + 铸 Token 入队」段（前置全过后跑本用例试跑）。
        injected_vars/pre_session_state/chain_vars：#40/#41/#105 编排注入上下文（无前置时为 None，零回归）。"""
        old_ids = []
        old_html_paths = []
        with transaction.atomic():
            case.script_name = f'{DRY_RUN_SCRIPT_DIR}/dryrun_{session.id}.py'
            case.retry_counts = session.retry_count
            case.screenshot_all = session.screenshot_all
            case.secrets = secrets
            case.data_sheet = param_fallback  # US-REUSE-02：含占位→录制原值单行；无占位→清空
            # 会话三态策略随临时用例走，anonymous 不再回落环境默认
            case.auth_mode = session.auth_mode
            case.auth_profile = session.auth_profile
            # US-ENV-02：会话视口随临时用例走（与 auth_profile 随行修复同部位）
            case.viewport = session.viewport
            case.save(update_fields=['script_name', 'retry_counts', 'screenshot_all',
                                     'secrets', 'data_sheet', 'auth_mode', 'auth_profile', 'viewport',
                                     'updated_at'])
            (case_dir / f'dryrun_{session.id}.py').write_text(script_content, encoding='utf-8')

            # 清旧试跑数据（临时数据本就对用户不可见；BR-8 清理隔离）
            old = TestReport.objects.filter(
                case=case, status__in=['success', 'failed', 'timeout'])
            old_ids = list(old.values_list('id', flat=True))
            old_html_paths = [p for p in old.values_list('html_path', flat=True) if p]
            old.delete()
            main_report = ExecutionService.create_run(case.id, host, created_by=request.user)

        # 旧试跑产物清理（事务外；客户端报告目录 + 平台 HTML 报告文件）
        for old_id in old_ids:
            shutil.rmtree(Path(settings.BASE_DIR) / 'client_runtime' / 'reports' / f'run_{old_id}',
                          ignore_errors=True)
        for p in old_html_paths:
            try:
                Path(p).unlink(missing_ok=True)
            except OSError:
                pass

        # 铸本次运行专用 Token 入队（沿用 run_case 口径：#53 绑定本 run，终态即吊销）
        from apps.core.token_service import generate_token
        run_token = generate_token(session.project_id, subsystem='ui', created_by=request.user,
                                   deactivate_existing=False, run_id=main_report.id)
        from apps.ui_auto.views import executor
        # US-ENV-01：试跑有效值=会话级覆盖项目级（BR-6 触发时定型；与录制端同一计算）
        from apps.ui_auto.services.recorder_service import effective_ignore_https_errors
        ignore_https_errors = effective_ignore_https_errors(session)
        executor.enqueue(main_report.id, case.id, host, retry_count=case.retry_counts, token=run_token,
                         ignore_https_errors=ignore_https_errors,
                         viewport=case.viewport,  # US-ENV-02：试跑视口下发（实测缺口修复）
                         injected_vars=injected_vars, pre_session_state=pre_session_state,
                         chain_vars=chain_vars,
                         # #105：主用例试跑与正式执行同口径——只有前置角色（链上）可生成，
                         # 主用例未拿到链变量时同样报「链变量缺失」，避免试跑通过、正式失败
                         chain_generate=False)
        return main_report

    # US-REUSE-01：会话已保存为用例（bound_case）且绑了前置时，先按序以正式 run 跑前置；
    # 前置列表仅内存注入临时用例（不落库），blocked 留痕落临时用例（BR-8 试跑报告隔离）
    # US-RECORD-05：会话自身声明的录制前置优先（录制浏览器已原地跑过），否则沿用绑定
    # 用例的 pre_cases（老路径零回归）；两处都只写内存，绝不写回临时用例。
    bound = session.bound_case
    if session.pre_cases:
        case.pre_cases = list(session.pre_cases)
    else:
        case.pre_cases = list(bound.pre_cases) if bound and bound.pre_cases else []
    try:
        report = pre_case_runner.run_with_pre_cases(case, host, request.user, run_fn)
    except ValidationError as e:  # create_run 409 兜底（预检与事务间的竞态）
        active = TestReport.objects.filter(case=case, status__in=['queued', 'running']).first()
        return Response(api_response(code=409, message=str(e),
                                     data={'run_id': active.id if active else None}),
                        status=status.HTTP_409_CONFLICT)

    if report.status == 'blocked':
        # 前置未通过：试跑未启动，留痕见该 blocked 报告的 pre_runs（可经 dry-runs 轮询）
        return Response(api_response(message='前置用例执行失败，试跑未启动',
                                     data={'run_id': report.id}),
                        status=status.HTTP_202_ACCEPTED)

    logger.info(f'试跑已触发: session={session_id}, run_id={report.id}, host={host}')
    return Response(api_response(message='试跑已启动', data={'run_id': report.id}),
                    status=status.HTTP_202_ACCEPTED)


def _read_dry_run_steps(run_id, project_id=None):
    """读试跑步骤流（html_runner 落盘的 steps.jsonl；共享文件系统，容错读取）。"""
    from apps.ui_auto.services.execution_steps import read_run_steps
    steps = read_run_steps(run_id)
    if steps:
        # #91-C：与时间线端点共用同一分组规则（失败行断组、无图不打断）
        from client_runtime.public.shot_group import group_same_shots
        steps = group_same_shots(steps)
        # US-METRICS-03：与时间线同口径的中文步骤描述
        if project_id is not None:
            from apps.ui_auto.services.report_labels import enrich_steps
            steps = enrich_steps(project_id, steps)
    return steps


def _dry_run_payload(report):
    """试跑载荷组装（dry_run_status 轮询 / dry_run_latest 恢复共用，结构一致）。"""
    steps = _read_dry_run_steps(report.id, report.project_id)
    payload = {
        'run_id': report.id,
        'status': report.status,
        'total': report.total,
        'passed': report.passed,
        'failed': report.failed,
        'steps': steps,
    }
    if report.status in ('failed', 'timeout'):
        fail_step = next((s for s in reversed(steps) if not s.get('ok', True)), None)
        if fail_step:
            payload['error'] = fail_step.get('result', '')
        elif report.status == 'timeout':
            payload['error'] = '执行超时（步骤卡住被收割），请检查目标环境或定位'
        # 失败截图：优先失败步骤自带截图；否则取 run 截图目录最新一张非 step_ 图
        # （失败截图走 _capture_and_register_failure 落盘，不挂在步骤行上）
        shot = (fail_step or {}).get('screenshot') or _latest_failure_shot(report.id)
        if shot:
            try:
                import base64
                b64 = base64.b64encode(Path(shot).read_bytes()).decode('ascii')
                payload['failure_screenshot'] = 'data:image/png;base64,' + b64
            except OSError:
                pass
    return payload


@api_view(['GET'])
def dry_run_status(request, run_id):
    """GET dry-runs/<run_id>/ —— 试跑轮询（BR-2：状态 + 最新落库步骤≈正在跑 + 失败截图/错误信息）。"""
    try:
        report = TestReport.objects.select_related('project', 'case').get(id=run_id)
    except TestReport.DoesNotExist:
        return Response(api_response(code=404, message='试跑记录不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, report.project):
        return Response(api_response(code=403, message='无权访问该试跑'),
                        status=status.HTTP_403_FORBIDDEN)
    if not report.case or not report.case.is_temp:
        return Response(api_response(code=400, message='非试跑运行记录（正式执行请走 runs 接口）'),
                        status=status.HTTP_400_BAD_REQUEST)
    return Response(api_response(data=_dry_run_payload(report)))


@api_view(['GET'])
def record_session_dry_run_latest(request, session_id):
    """GET dry-run/latest/ —— 本会话最近一次试跑（US-SESSION-01 状态签持久口径：
    刷新/重进后按会话恢复「已验证/失败」结论，不再退回「尚未试跑」）。

    按临时用例命名约定 _dryrun_s<sid> 取最新 run；无试跑记录时 data=None；
    载荷与 dry_run_status 同结构（进行中 run 也返回，前端可挂轮询）。
    """
    session, err = _get_session_or_err(request, session_id)
    if err:
        return err
    case = TestCase.objects.filter(
        project_id=session.project_id, name=f'_dryrun_s{session.id}', is_temp=True).first()
    if case is None:
        return Response(api_response(data=None))
    report = TestReport.objects.filter(case=case).order_by('-id').first()
    if report is None:
        return Response(api_response(data=None))
    return Response(api_response(data=_dry_run_payload(report)))


def _latest_failure_shot(run_id):
    """run 截图目录里最新一张失败/现场图（排除 step_ 逐步截图；无则空串）。"""
    shot_dir = (Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
                / f'run_{run_id}' / 'screenshots')
    try:
        candidates = [p for p in shot_dir.glob('*.png') if not p.name.startswith('step_')]
        if not candidates:
            return ''
        return str(max(candidates, key=lambda p: p.stat().st_mtime))
    except OSError:
        return ''


# ============ 定位体检（US-VERIFY-02：逐步试定位红/绿/黄 + 全部体检双入口） ============

@api_view(['POST'])
def record_session_probe_locator(request, session_id):
    """POST probe-locator/ —— 试定位：对会话步骤定位在目标环境在线求命中数。

    请求体：{step_id?: int}——带 step_id=逐步，不带=批量全部带定位步骤（BR-9 双入口共用）。
    响应逐步 {step_id, hit_count, elem_index, page_url, detail}；批量 {results, page_url, probed}。
    US-VIEW-03：detail=命中详情（属性树/祖先链/稳定特征标注；hit_count>=1 时同步采集，
    红态或采集失败为 None——前端「命中详情」抽屉数据源）。
    口径（拍板）：体检环境=session.host（D4）；录制中复用录制浏览器（BR-7，当前页=
    用户实时页）、停录后新起临时 headless（BR-8，仅导航 host 首页）；纯只读不落库。
    """
    from apps.ui_auto.services.locator_probe import probe_steps

    session, err = _get_session_or_err(request, session_id)
    if err:
        return err

    if not (session.host or '').strip():
        return Response(api_response(code=400, message='会话未配置目标环境，无法试定位'),
                        status=status.HTTP_400_BAD_REQUEST)

    step_id = request.data.get('step_id')
    if step_id is not None:
        step, err = _get_step_or_err(request, step_id)
        if err:
            return err
        if step.session_id != session.id:
            return Response(api_response(code=400, message='步骤不属于该会话'),
                            status=status.HTTP_400_BAD_REQUEST)
        if step.action not in MATCHABLE_ACTIONS:
            return Response(api_response(code=400, message='该步骤无元素定位语义，不支持试定位'),
                            status=status.HTTP_400_BAD_REQUEST)
        steps = [step]
    else:
        steps = [s for s in session.steps.all().order_by('seq')
                 if s.action in MATCHABLE_ACTIONS]
        if not steps:
            return Response(api_response(code=400, message='会话无可体检的带定位步骤'),
                            status=status.HTTP_400_BAD_REQUEST)

    # 录制中复用录制浏览器：先判存活（BR-7 拍板 + AC-边界 8 降级文案）
    if session.status == 'recording' and not recorder_service.get_browser(session.id):
        return Response(api_response(code=409, message='录制浏览器已关闭（可能被回收/手关），请停录后重试'),
                        status=status.HTTP_409_CONFLICT)

    try:
        result = probe_steps(session, steps)
    except RuntimeError as e:
        msg = str(e)
        # 环境/浏览器问题与"定位失效"分责（AC-边界 3：不染色为红）
        if '不可达' in msg or '环境异常' in msg:
            return Response(api_response(code=502, message=msg),
                            status=status.HTTP_502_BAD_GATEWAY)
        # 浏览器已关闭/试定位超时等 → 409
        return Response(api_response(code=409, message=msg),
                        status=status.HTTP_409_CONFLICT)
    except Exception as e:  # noqa: BLE001
        logger.error(f'试定位失败: session={session_id}, error={e}')
        return Response(api_response(code=500, message='试定位失败，请查看服务端日志'),
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    if step_id is not None:
        one = result['results'][0]
        return Response(api_response(message='试定位完成',
                                     data={**one, 'page_url': result.get('page_url', '')}))
    return Response(api_response(
        message=f"体检完成：{len(result['results'])} 步",
        data={'results': result['results'], 'page_url': result.get('page_url', ''),
              'probed': len(result['results'])}))


# ============ AI 步骤草稿确认转正（US-AI-01） ============

# AI 草稿动作白名单（与 core.ai_service.validator.STEPS_ACTION_WHITELIST 一致）
AI_STEP_ACTIONS = ('open', 'click', 'input', 'key_press',
                   'assert_text', 'assert_visible', 'assert_count', 'wait', 'sleep')


def _ai_locator(raw_value):
    """AI 草稿定位值解析：css=/xpath= 前缀剥离为对应方法（容错——契约引导模型写
    页面可见文本，但用户审阅可手改）；否则按文本语义 method='text'。"""
    value = str(raw_value or '').strip()
    lowered = value.lower()
    for prefix, method in (('css=', 'css selector'), ('xpath=', 'xpath')):
        if lowered.startswith(prefix):
            return method, value[len(prefix):].strip()
    return 'text', value


def _ai_seconds(raw, position, warnings):
    """固定等待秒数容错解析：非法值降级为 1 秒并入 warnings。"""
    try:
        secs = float(str(raw).strip())
        if secs < 0:
            raise ValueError
    except (TypeError, ValueError):
        warnings.append(f'第 {position} 步等待秒数「{raw}」非法，已按 1 秒落库')
        return '1'
    return str(secs)


def _build_ai_step(seq, item, position, warnings, project):
    """AI 草稿步 → RecordStep 实例（未落库）；非法项返回 None 并入 warnings。

    字段映射对齐既有管线消费口径（script_generator._render_step / debug_interpreter）：
    open.value=URL；click/assert_* 为文本定位（css=/xpath= 前缀剥离）；
    input 优先复用真实元素属性，缺省为 placeholder 并携带 label/name/id 备用定位；
    key_press 键名存 extra.key（录制链同口径，method/value 留空=无焦点空按）；
    wait/sleep 的固定秒数存 value（生成端/解释器均消费 value）。
    """
    if not isinstance(item, dict):
        warnings.append(f'第 {position} 步格式非法（应为对象），已丢弃')
        return None
    action = str(item.get('action') or '').strip()
    if action not in AI_STEP_ACTIONS:
        warnings.append(f'第 {position} 步 action「{action or "(空)"}」不在白名单，已丢弃')
        return None

    value = str(item.get('value') or '').strip()[:500]
    input_value = str(item.get('input_value') or '').strip()[:500]
    extra = {}
    target_desc = str(item.get('target_desc') or '').strip()[:100]
    if target_desc:
        extra['target_desc'] = target_desc  # 审阅展示溯源

    step = RecordStep(seq=seq, action=action)
    if action == 'open':
        step.value = value
    elif action in ('click', 'assert_visible'):
        step.method, step.value = _ai_locator(value)
    elif action == 'input':
        step.method, step.value = _ai_locator(value)
        if step.method == 'text':
            apply_ai_input_locator(step, project)
        step.input_value = input_value
    elif action == 'key_press':
        extra['key'] = value or 'Enter'
    elif action == 'assert_text':
        step.method, step.value = _ai_locator(value)
        step.input_value = input_value
    elif action == 'assert_count':
        step.method, step.value = _ai_locator(value)
        try:
            if int(input_value) <= 0:
                raise ValueError
            step.input_value = input_value
        except (TypeError, ValueError):
            warnings.append(f'第 {position} 步计数断言数量「{input_value}」非法，已按 1 落库')
            step.input_value = '1'
    elif action == 'wait':
        # 固定秒数等待（契约已对齐管线：wait 与 sleep 同义，秒数在 value 或
        # input_value——契约双写位，复核实证只读 value 会把 input_value 的 3 秒
        # 静默吞成 1 秒）；非数值降级为默认 1 秒（原文留存 extra.wait_text 溯源）并出警告
        raw_secs = value or input_value
        try:
            secs = float(raw_secs)
            if secs < 0:
                raise ValueError
            step.value = str(secs)
        except (TypeError, ValueError):
            if raw_secs:
                extra['wait_text'] = raw_secs
                warnings.append(
                    f'第 {position} 步等待目标「{raw_secs}」不是有效秒数，管线仅支持'
                    f'固定时长等待，已按默认 1 秒落库（文本留存 extra.wait_text）')
            step.value = ''
    elif action == 'sleep':
        # 契约秒数在 input_value（value 兼容兜底）；管线消费 value，故镜像双写
        secs = _ai_seconds(input_value or value, position, warnings)
        step.value = secs
        step.input_value = secs
    step.extra = extra
    return step


@api_view(['POST'])
def ai_step_task_confirm(request, project_id, task_id):
    """POST projects/<pid>/ai-step-tasks/<task_id>/confirm/ —— AI 步骤草稿确认转正。

    把审阅后的草稿步骤写入新录制会话（status=stopped、mode=manual——不触发 AI
    录制链），seq 从 1 连续 bulk_create，随后跑元素库精确匹配自动回填 element FK；
    任务 output_json 写回 confirmed_session_id/confirmed_at（幂等：重复确认 409）。
    请求体（可选覆盖）：{name?, host?, steps?}——steps 传入则以审阅编辑后版本为准。
    """
    project, err = _get_project_or_err(request, project_id)
    if err:
        return err

    try:
        task = AIGenerationTask.objects.get(id=task_id)
    except AIGenerationTask.DoesNotExist:
        return Response(api_response(code=404, message='任务不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if task.project_id != project.id:
        # 404 而非 400/403：不泄露任务存在性（防跨项目探测）
        return Response(api_response(code=404, message='任务不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if task.task_type != 'intent_to_steps':
        return Response(api_response(code=400, message='仅意图生成步骤（intent_to_steps）任务支持转正'),
                        status=status.HTTP_400_BAD_REQUEST)
    if task.status != 'success':
        return Response(api_response(code=400, message='任务未完成或已失败，无法转正'),
                        status=status.HTTP_400_BAD_REQUEST)

    output = task.output_json or {}
    confirmed_session_id = output.get('confirmed_session_id')
    if confirmed_session_id:
        return Response(api_response(code=409, message='该草稿已转正过',
                                     data={'session_id': confirmed_session_id}),
                        status=status.HTTP_409_CONFLICT)

    # steps 来源：请求体 steps（用户审阅编辑后版本）优先，否则任务产出
    payload = task.input_payload or {}
    body_steps = request.data.get('steps')
    if body_steps is not None:
        if not isinstance(body_steps, list) or not body_steps:
            return Response(api_response(code=400, message='steps 必须为非空数组'),
                            status=status.HTTP_400_BAD_REQUEST)
        raw_steps = body_steps
    else:
        raw_steps = output.get('steps')
        if not isinstance(raw_steps, list) or not raw_steps:
            return Response(api_response(code=400, message='草稿产出步骤为空，无法转正'),
                            status=status.HTTP_400_BAD_REQUEST)

    name = (str(request.data.get('name') or '').strip()
            or str(payload.get('name') or '').strip()
            or str(payload.get('intent') or '').strip()[:20]
            or f'AI 步骤转正-任务{task.id}')
    host = str(request.data.get('host') or payload.get('host') or '').strip()
    # US-ENV-02 审核：转正会话可带 viewport（AI 生成无录制基线，缺省 NULL 回退默认）
    viewport, err = _parse_viewport(request.data.get('viewport'))
    if err:
        return err

    warnings = []
    steps = []
    for position, item in enumerate(raw_steps, start=1):
        step = _build_ai_step(len(steps) + 1, item, position, warnings, project)
        if step is not None:
            steps.append(step)
    if not steps:
        return Response(api_response(code=400, message='草稿步骤全部非法，无法转正',
                                     data={'warnings': warnings}),
                        status=status.HTTP_400_BAD_REQUEST)

    # 行锁复核幂等标记（审核：并发重放窗口——两并发请求不得重复建会话）
    with transaction.atomic():
        locked = AIGenerationTask.objects.select_for_update().get(id=task.id)
        locked_output = locked.output_json or {}
        existing_session_id = locked_output.get('confirmed_session_id')
        if existing_session_id:
            return Response(api_response(code=409, message='该草稿已转正过',
                                         data={'session_id': existing_session_id}),
                            status=status.HTTP_409_CONFLICT)
        session = RecordSession.objects.create(
            project=project, name=name, host=host, status='stopped', mode='manual',
            session_type='web', created_by=request.user, viewport=viewport,
            auth_mode='anonymous')
        for step in steps:
            step.session = session
        RecordStep.objects.bulk_create(steps)
        locked_output['confirmed_session_id'] = session.id
        locked_output['confirmed_at'] = timezone.now().isoformat()
        locked.output_json = locked_output
        locked.save(update_fields=['output_json'])

    # 元素库精确匹配自动回填（故障隔离：匹配失败不阻塞转正，入 warnings）
    # unmatched 口径：仅统计有定位语义的步骤（open/key_press/wait/sleep 无定位不计）
    locator_step_count = sum(
        1 for s in steps
        if s.action in ('click', 'input', 'assert_text', 'assert_visible', 'assert_count'))
    matched = 0
    try:
        result = ElementMatcher.match_session_steps(session.id)
        matched = result['exact_matched']
    except Exception as e:  # noqa: BLE001
        logger.warning(f'AI 转正会话 {session.id} 元素匹配失败（忽略）: {e}')
        warnings.append('元素库匹配失败，可稍后在会话页手动触发匹配')
    unmatched = max(locator_step_count - matched, 0)

    logger.info(f'AI 草稿已转正: task={task.id}, session={session.id}, '
                f'steps={len(steps)}, matched={matched}')
    return Response(api_response(message='草稿已转正为录制会话', data={
        'session_id': session.id,
        'session_name': session.name,
        'step_count': len(steps),
        'matched': matched,
        'unmatched': unmatched,
        'warnings': warnings,
    }), status=status.HTTP_201_CREATED)
