"""客户端回连接口（X-Client-Token 鉴权，不走 session——与 Web 通道物理隔离）。"""
import logging
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

from apps.core.permissions import ClientTokenAuthentication
from apps.core.utils.response import api_response
from apps.ui_auto.models import Element, HealCandidate, TestCase, TestReport
from apps.ui_auto.services.candidate_stats import aggregate_run_steps
from apps.ui_auto.services.element_channel import (
    SelfHealRejected, apply_self_heal, element_locator_payload,
)
from apps.ui_auto.services.execution import ExecutionService

logger = logging.getLogger(__name__)


def _bound_run_active(request) -> bool:
    """#53：run 绑定的执行临时 Token 仅在绑定 run 活跃（queued/running）时可访问敏感端点；
    未绑定 run 的长期 Token（客户端下载通道）不受此限。"""
    run_id = getattr(getattr(request, 'auth', None), 'run_id', None)
    if run_id is None:
        return True
    return TestReport.objects.filter(id=run_id, status__in=['queued', 'running']).exists()


def _bound_run_inactive_response():
    return Response(api_response(code=403, message='Token 绑定的运行已结束，禁止访问'),
                    status=status.HTTP_403_FORBIDDEN)


@api_view(['POST'])
@authentication_classes([ClientTokenAuthentication])
@permission_classes([])  # 客户端走 Token 鉴权，不走 Web session 权限
def self_heal_element(request, element_id):
    """自愈回写：接收客户端自愈结果，更新元素库并记录审计日志。

    请求体: { method, value, confidence (float), run_id (optional),
              tag_html (optional，#42：命中节点 outerHTML，基准快照随行演进) }
    """
    # 401：未携带或 Token 无效（无效 Token 已在 authenticate 阶段抛 401）
    token_project = getattr(request, 'auth_project', None)
    if not token_project:
        return Response(api_response(code=401, message='未提供有效 Token'),
                        status=status.HTTP_401_UNAUTHORIZED)

    try:
        apply_self_heal(token_project, element_id, request.data)
    except SelfHealRejected as exc:
        return Response(api_response(code=exc.code, message=exc.message),
                        status=exc.code)
    return Response(api_response(message='自愈回写成功'))


@api_view(['POST'])
@authentication_classes([ClientTokenAuthentication])
@permission_classes([])  # 客户端走 Token 鉴权，不走 Web session 权限
def report_heal_candidates(request):
    """自愈留痕上报（US-REPAIR-03）：执行期自愈未救回但有候选时，每次失败尝试一行。

    请求体: { run_id, element_id, old_method, old_value,
              candidates: [{method, value, similarity}], screenshot_path（可选） }
    #43：同 (run, element) 幂等收敛——重试/参数化重复上报 update_or_create 覆盖为
    最新候选与截图（同时复位采纳标记，新一轮失败重新待人工处理），不再堆叠卡片。
    """
    # 401：未携带或 Token 无效（无效 Token 已在 authenticate 阶段抛 401）
    token_project = getattr(request, 'auth_project', None)
    if not token_project:
        return Response(api_response(code=401, message='未提供有效 Token'),
                        status=status.HTTP_401_UNAUTHORIZED)

    data = request.data
    run_id = data.get('run_id')
    element_id = data.get('element_id')
    if not run_id or not element_id:
        return Response(api_response(code=400, message='run_id 和 element_id 必填'),
                        status=status.HTTP_400_BAD_REQUEST)

    try:
        run = TestReport.objects.get(id=run_id)
    except TestReport.DoesNotExist:
        return Response(api_response(code=404, message='运行记录不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    # 403：Token 对应的项目与报告所属项目不一致
    if token_project.id != run.project_id:
        return Response(api_response(code=403, message='无权操作此报告'),
                        status=status.HTTP_403_FORBIDDEN)

    try:
        element = Element.objects.get(id=element_id)
    except Element.DoesNotExist:
        return Response(api_response(code=404, message='元素不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if token_project.id != element.project_id:
        return Response(api_response(code=403, message='无权访问此元素'),
                        status=status.HTTP_403_FORBIDDEN)

    old_method = data.get('old_method')
    old_value = data.get('old_value')
    candidates = data.get('candidates')
    screenshot_path = data.get('screenshot_path') or ''

    if not old_method or not old_value:
        return Response(api_response(code=400, message='old_method 和 old_value 必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not isinstance(candidates, list) or not candidates:
        return Response(api_response(code=400, message='candidates 必填且为非空数组'),
                        status=status.HTTP_400_BAD_REQUEST)
    for cand in candidates:
        if (not isinstance(cand, dict)
                or not isinstance(cand.get('method'), str) or not cand.get('method')
                or not isinstance(cand.get('value'), str) or not cand.get('value')):
            return Response(api_response(code=400, message='candidates 项需含非空 method/value'),
                            status=status.HTTP_400_BAD_REQUEST)

    # 最佳候选相似度作为置信度（similarity 缺失/非数值按 0.0 兜底，不阻断留痕）
    def _similarity(cand):
        try:
            return float(cand.get('similarity') or 0.0)
        except (TypeError, ValueError):
            return 0.0
    confidence = max(_similarity(cand) for cand in candidates)

    heal_candidate, _created = HealCandidate.objects.update_or_create(
        run=run, element=element,
        defaults={
            'old_method': old_method,
            'old_value': old_value,
            'candidates': candidates,
            'confidence': confidence,
            'screenshot_path': screenshot_path,
            # 重复上报=新一轮失败现场：复位采纳标记（#44），卡片恢复待处理
            'applied_at': None,
            'applied_by': None,
            'created_by': None,  # 客户端上报无用户实体
        },
    )
    logger.info(f'自愈留痕上报成功: run={run_id}, element={element_id}, '
                f'候选数={len(candidates)}, confidence={confidence}')
    return Response(api_response(message='留痕成功', data={'id': heal_candidate.id}),
                    status=status.HTTP_201_CREATED)


@api_view(['GET'])
@authentication_classes([ClientTokenAuthentication])
@permission_classes([])
def get_client_element(request, element_id):
    """客户端拉取元素定位信息（替代旧 waibu_get_object）。

    返回：method / value / tag_html / elem_index 等定位字段。
    """
    token_project = getattr(request, 'auth_project', None)
    if not token_project:
        return Response(api_response(code=401, message='未提供有效 Token'),
                        status=status.HTTP_401_UNAUTHORIZED)

    from apps.ui_auto.services.element_merge import MergeChainError, resolve_element

    try:
        element = resolve_element(element_id, token_project.id)
    except MergeChainError:
        return Response(api_response(code=404, message='元素合并链无效'),
                        status=status.HTTP_404_NOT_FOUND)
    if element is None:
        return Response(api_response(code=404, message='元素不存在'),
                        status=status.HTTP_404_NOT_FOUND)

    if token_project.id != element.project_id:
        return Response(api_response(code=403, message='无权访问此元素'),
                        status=status.HTTP_403_FORBIDDEN)

    # 载荷口径与 Agent 元素通道共用一份（service.element_channel）
    return Response(api_response(data=element_locator_payload(element)))


@api_view(['GET'])
@authentication_classes([ClientTokenAuthentication])
@permission_classes([])  # 客户端走 Token 鉴权，不走 Web session 权限
def get_case_secrets(request, case_id):
    """执行器拉取用例敏感值（US-SECRET-01 BR-3：执行器侧内存渲染的数据来源）。

    此通道是 secrets 值唯一允许出平台的出口（"只流向执行器"红线）；Web API 响应
    一律序列化剔除值仅含键名。日志只记键名不记值。
    返回：{'secrets': {键名: 真实值}}（无敏感值时为空 dict）。
    """
    token_project = getattr(request, 'auth_project', None)
    if not token_project:
        return Response(api_response(code=401, message='未提供有效 Token'),
                        status=status.HTTP_401_UNAUTHORIZED)
    if not _bound_run_active(request):
        return _bound_run_inactive_response()

    try:
        case = TestCase.objects.get(id=case_id)
    except TestCase.DoesNotExist:
        return Response(api_response(code=404, message='用例不存在'),
                        status=status.HTTP_404_NOT_FOUND)

    if token_project.id != case.project_id:
        return Response(api_response(code=403, message='无权访问此用例'),
                        status=status.HTTP_403_FORBIDDEN)

    secrets = case.secrets or {}
    logger.info(f'客户端拉取用例敏感值: case={case_id}, keys={sorted(secrets.keys())}')
    return Response(api_response(data={'secrets': secrets}))


@api_view(['GET'])
@authentication_classes([ClientTokenAuthentication])
@permission_classes([])  # 客户端走 Token 鉴权，不走 Web session 权限
def get_case_data_sheet(request, case_id):
    """执行器拉取用例数据表（US-REUSE-02 数据驱动参数化：{{param.名}} 逐组渲染来源）。

    返回：{'data_sheet': [{参数列名: 值}, ...]}（未配置数据表时为空 list，走单跑路径）。
    """
    token_project = getattr(request, 'auth_project', None)
    if not token_project:
        return Response(api_response(code=401, message='未提供有效 Token'),
                        status=status.HTTP_401_UNAUTHORIZED)

    try:
        case = TestCase.objects.get(id=case_id)
    except TestCase.DoesNotExist:
        return Response(api_response(code=404, message='用例不存在'),
                        status=status.HTTP_404_NOT_FOUND)

    if token_project.id != case.project_id:
        return Response(api_response(code=403, message='无权访问此用例'),
                        status=status.HTTP_403_FORBIDDEN)

    data_sheet = case.data_sheet or []
    logger.info(f'客户端拉取用例数据表: case={case_id}, 组数={len(data_sheet)}')
    return Response(api_response(data={'data_sheet': data_sheet}))


@api_view(['GET'])
@authentication_classes([ClientTokenAuthentication])
@permission_classes([])  # 客户端走 Token 鉴权，不走 Web session 权限
def get_auth_storage_state(request, profile_id):
    """执行器拉取登录态 storage_state（US-AUTH-02 B8：红线内唯一例外出口）。

    此通道是 storage_state 唯一允许出平台的出口（"只流向执行器"红线，BR-7；
    与 SECRET-01 get_case_secrets 同族口径）。返回 {'storage_state': {...}}。
    日志只记元数据（profile_id/项目），不记凭证内容。
    """
    token_project = getattr(request, 'auth_project', None)
    if not token_project:
        return Response(api_response(code=401, message='未提供有效 Token'),
                        status=status.HTTP_401_UNAUTHORIZED)
    if not _bound_run_active(request):
        return _bound_run_inactive_response()

    from apps.ui_auto.models import AuthProfile
    try:
        profile = AuthProfile.objects.get(id=profile_id)
    except AuthProfile.DoesNotExist:
        return Response(api_response(code=404, message='登录态不存在'),
                        status=status.HTTP_404_NOT_FOUND)

    if token_project.id != profile.project_id:
        return Response(api_response(code=403, message='无权访问此登录态'),
                        status=status.HTTP_403_FORBIDDEN)

    logger.info(f'客户端拉取登录态: profile={profile_id}, project={profile.project_id}, host={profile.host}')
    return Response(api_response(data={'storage_state': profile.storage_state}))


@api_view(['POST'])
@authentication_classes([ClientTokenAuthentication])
@permission_classes([])
def report_result(request, run_id):
    """客户端执行结果回传：更新统计字段 + 状态机收口 + HTML 报告落盘。

    请求体: { total, passed, failed, html_content（可选，直接传 HTML 内容）,
              html_path（可选，客户端已保存的路径）, screenshots（可选）,
              extracted_vars（可选，#40 脚本提取变量 dict，供编排链合并注入主用例）,
              session_state（可选，#41 前置登录态导出 dict，含凭证仅编排链消费、派发后即焚） }
    """
    token_project = getattr(request, 'auth_project', None)
    if not token_project:
        return Response(api_response(code=401, message='未提供有效 Token'),
                        status=status.HTTP_401_UNAUTHORIZED)

    data = request.data
    total = int(data.get('total') or 0)
    passed = int(data.get('passed') or 0)
    failed = int(data.get('failed') or 0)
    # 终态判定：全部通过且无失败 → success，否则 failed
    final_status = 'success' if (total > 0 and failed == 0) else 'failed'

    with transaction.atomic():
        try:
            report = TestReport.objects.select_for_update().get(id=run_id)
        except TestReport.DoesNotExist:
            return Response(api_response(code=404, message='运行记录不存在'),
                            status=status.HTTP_404_NOT_FOUND)

        # 403：Token 对应的项目与报告所属项目不一致
        if token_project.id != report.project_id:
            return Response(api_response(code=403, message='无权操作此报告'),
                            status=status.HTTP_403_FORBIDDEN)

        # HTML 报告落盘（html_content 优先；html_path 仅校验存在性）
        html_path = data.get('html_path') or ''
        html_content = data.get('html_content')
        if html_content:
            project_dir = Path(settings.REPORT_ROOT) / f'project_{report.project_id}'
            project_dir.mkdir(parents=True, exist_ok=True)
            filename = f'run_{run_id}_{timezone.now().strftime("%Y%m%d_%H%M%S")}.html'
            file_path = project_dir / filename
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(html_content)
            # 存相对 REPORT_ROOT 的路径，稳定可移植
            html_path = str(file_path.relative_to(Path(settings.REPORT_ROOT)))
        elif html_path:
            # 客户端自带路径必须纯相对且不含 ..（防下游按 REPORT_ROOT 拼接后越界读文件）
            if Path(html_path).is_absolute() or '..' in Path(html_path).parts:
                logger.warning(f'非法 html_path 已拒收: run_id={run_id}, html_path={html_path}')
                return Response(api_response(code=400, message='html_path 必须为相对路径且不得包含 ..'),
                                status=status.HTTP_400_BAD_REQUEST)
            if not Path(html_path).exists():
                logger.warning(f'HTML 报告文件不存在: {html_path}')
                html_path = ''

        # #50 审核 P1：终态不可变——abort/超时收割后落到的迟到回传，只收数据不改状态
        # （防 failed 被覆盖回 success 的「复活」窗口）；终态下的统计/聚合也不再写
        TERMINAL = ('success', 'failed', 'timeout', 'blocked')
        if report.status in TERMINAL:
            logger.info(f'回传到达时报告已终态（{report.status}），结果不覆盖: run_id={run_id}')
            return Response(api_response(message='报告已终态，回传结果未覆盖',
                                         data={'run_id': run_id, 'status': report.status}))

        report.total = total
        report.passed = passed
        report.failed = failed
        if html_path:
            report.html_path = html_path
        # #40/#41：前置上下文随结果落库（提取变量 / 登录态导出），供编排链消费；
        # 仅接受 JSON 对象形态，其余形态忽略（零回归）；终态守卫在前——终态不覆盖
        extracted_vars = data.get('extracted_vars')
        if isinstance(extracted_vars, dict):
            report.extracted_vars = extracted_vars or None
        # #105：链级变量随 extracted_vars 预留键落库（无迁移），编排链拆分后经
        # pre_context.json 的 chain_vars 注入主用例；不进入 {{var.x}} 命名空间
        chain_vars = data.get('chain_vars')
        if isinstance(chain_vars, dict) and chain_vars:
            from apps.ui_auto.services.execution_queue import CHAIN_VARS_KEY, non_empty_chain_vars
            merged_vars = dict(report.extracted_vars or {})
            merged_vars[CHAIN_VARS_KEY] = non_empty_chain_vars(chain_vars)
            report.extracted_vars = merged_vars
        session_state = data.get('session_state')
        if isinstance(session_state, dict):
            report.session_state_export = session_state or None
        # US-SUITE-02：执行端结构化耗时与失败信息（旧客户端缺省，保持 NULL 由服务端降级）
        duration_ms = data.get('duration_ms')
        if isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool) \
                and duration_ms >= 0:
            report.duration_ms = int(duration_ms)
        error_info = data.get('error_info')
        if isinstance(error_info, dict) and error_info:
            report.error_info = error_info
        if not report.finished_at:
            report.finished_at = timezone.now()
        report.save(update_fields=['total', 'passed', 'failed', 'html_path',
                                   'extracted_vars', 'session_state_export',
                                   'duration_ms', 'error_info',
                                   'finished_at', 'updated_at'])

        # US-VERIFY-01 BR-6：试跑临时用例的敏感值结束即弃（不落库留存）
        if report.case_id and report.case.is_temp and report.case.secrets:
            report.case.secrets = {}
            report.case.save(update_fields=['secrets', 'updated_at'])
            logger.info(f'试跑临时用例敏感值已清除: case_id={report.case_id}')

        # 状态机收口：queued 需先过 running（回传说明已在执行）
        try:
            if report.status == 'queued':
                ExecutionService.transition_status(run_id, 'running')
            ExecutionService.transition_status(run_id, final_status)
        except Exception as e:
            # 审核 P1 补强：兜底直写同样不得覆盖终态（终态不可变红线）
            report.refresh_from_db(fields=['status'])
            if report.status in TERMINAL:
                logger.info(f'状态机拒绝且报告已终态，兜底直写跳过: run_id={run_id}, '
                            f'status={report.status}')
            else:
                logger.warning(f'状态转换失败（兜底直接写状态）: {e}')
                report.status = final_status
                report.save(update_fields=['status', 'updated_at'])
                # US-SUITE-01：兜底直写绕过 transition_status 钩子，这里补一次集聚合
                if report.suite_run_id:
                    from apps.ui_auto.services.execution import _safe_recompute_suite_run
                    _safe_recompute_suite_run(report.suite_run_id)

    # US-REPAIR-04：终态落库后聚合 steps.jsonl 定位信号（事务外，异常静默不阻断回传）
    try:
        aggregate_run_steps(report)
    except Exception:  # noqa: BLE001
        logger.exception(f'候选统计聚合失败: run_id={run_id}')

    logger.info(f'结果回传成功: run_id={run_id}, total={total}, passed={passed}, failed={failed}')
    return Response(api_response(message='结果回传成功'))


@api_view(['GET'])
@authentication_classes([ClientTokenAuthentication])
@permission_classes([])
def get_step_labels(request):
    """客户端拉取步骤中文口径（US-METRICS-03）：{version, labels} 全量小表。

    客户端本地缓存缺失/过期时调用；成功即覆写缓存，端点不可达时客户端降级内置表。
    纯静态口径，不含任何业务数据或敏感值。
    """
    token_project = getattr(request, 'auth_project', None)
    if not token_project:
        return Response(api_response(code=401, message='未提供有效 Token'),
                        status=status.HTTP_401_UNAUTHORIZED)
    from client_runtime.public.step_labels import payload
    return Response(api_response(data=payload()))
