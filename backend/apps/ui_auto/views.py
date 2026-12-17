from io import BytesIO
from html.parser import HTMLParser
from pathlib import Path
import base64
from functools import wraps
from collections import defaultdict
import json
import logging
import os
import re
import uuid
import zipfile

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
import psutil
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.decorators import api_view
from werkzeug.utils import secure_filename

from apps.core.models import Project
from apps.core.permissions import project_and_access, project_request_allowed
from apps.core.utils.response import api_response
from apps.core.utils.validators import is_valid_host
from apps.ui_auto.models import (
    Element, ElementChangeLog, ElementMergeOperation, HealCandidate, PlanRun, ProjectConfig, RecordSession,
    RecordStep, SuiteRun, TestCase, TestReport,
)
from apps.ui_auto.serializers import (
    ElementSerializer, TestCaseSerializer, TestReportSerializer, success_duration_map,
)
from apps.ui_auto.services.candidate_stats import (
    norm_value, record_signal, stats_map_for_element,
)
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import executor
from apps.ui_auto.services.report_html import enable_step_screenshot_zoom
from apps.ui_auto.services.nav_overview import (
    accessible_project_ids, aggregate_collection, aggregate_overview,
)
from apps.ui_auto.services.recent_runs import recent_runs

logger = logging.getLogger(__name__)


@api_view(['POST'])
def upload_script(request, case_id):
    """上传用例脚本（.py/.xlsx，≤10MB）到 clients/client_<project_id>/cases/ 并更新 script_name。"""
    try:
        case = TestCase.objects.select_related('project').get(id=case_id)
    except TestCase.DoesNotExist:
        return Response(api_response(code=404, message='用例不存在'),
                        status=status.HTTP_404_NOT_FOUND)

    if not project_request_allowed(request, case.project):
        return Response(api_response(code=403, message='无权限操作此用例'),
                        status=status.HTTP_403_FORBIDDEN)

    if 'file' not in request.FILES:
        return Response(api_response(code=400, message='未找到上传文件'),
                        status=status.HTTP_400_BAD_REQUEST)

    uploaded_file = request.FILES['file']

    # 文件名安全过滤（防路径穿越）
    secure_name = secure_filename(uploaded_file.name)
    if not secure_name:
        return Response(api_response(code=400, message='文件名不合法'),
                        status=status.HTTP_400_BAD_REQUEST)

    # 白名单校验
    allowed_extensions = {'.py', '.xlsx'}
    ext = os.path.splitext(secure_name)[1].lower()
    if ext not in allowed_extensions:
        return Response(api_response(
            code=400,
            message=f'不支持的文件类型，仅允许: {", ".join(sorted(allowed_extensions))}'),
            status=status.HTTP_400_BAD_REQUEST)

    # 大小限制 10MB
    if uploaded_file.size > 10 * 1024 * 1024:
        return Response(api_response(code=400, message='文件大小超过 10MB 限制'),
                        status=status.HTTP_400_BAD_REQUEST)

    project_dir = Path(settings.CLIENT_ROOT) / f'client_{case.project.id}' / 'cases'
    project_dir.mkdir(parents=True, exist_ok=True)

    file_path = project_dir / secure_name
    with open(file_path, 'wb+') as destination:
        for chunk in uploaded_file.chunks():
            destination.write(chunk)

    case.script_name = secure_name
    case.save(update_fields=['script_name', 'updated_at'])

    return Response(api_response(message='上传成功', data={
        'filename': secure_name,
        'path': str(file_path),
        'size': uploaded_file.size,
    }))


def _safe_page_params(request, max_size=100):
    """分页参数安全解析：非数字/非法值回退默认，避免 int() 抛 ValueError 变 500。

    max_size 供需要更大候选集（如前置用例选择器）的列表覆盖，默认仍 100。
    """
    try:
        page = max(int(request.query_params.get('page', 1)), 1)
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = min(max(int(request.query_params.get('page_size', 10)), 1), max_size)
    except (TypeError, ValueError):
        page_size = 10
    return page, page_size


def _validate_pre_cases(project_id, case_id, pre_ids):
    """pre_cases 校验族（US-REUSE-01：新建/编辑共用）。

    校验：元素必须同项目存在（400）、不含自身（400）、一层约束——任一前置自身
    pre_cases 非空 → 400「仅支持一层」（BR-3 无环）；反向锁死——当前用例已被其他
    用例绑定为前置时禁止再绑前置（400）。case_id 仅编辑通道有（新建无自身）。
    返回 (归一化去重保序 id 列表, None) 或 (None, 错误 Response)。
    """
    if not isinstance(pre_ids, list):
        return None, Response(api_response(code=400, message='pre_cases 必须是用例 id 列表'),
                              status=status.HTTP_400_BAD_REQUEST)
    # 归一化：转 int + 去重保序
    norm_ids = []
    for pid in pre_ids:
        if isinstance(pid, bool):  # bool 是 int 子类，单独拦
            return None, Response(api_response(code=400, message='pre_cases 元素必须是用例 id'),
                                  status=status.HTTP_400_BAD_REQUEST)
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return None, Response(api_response(code=400, message='pre_cases 元素必须是用例 id'),
                                  status=status.HTTP_400_BAD_REQUEST)
        if pid not in norm_ids:
            norm_ids.append(pid)
    if case_id is not None and case_id in norm_ids:
        return None, Response(api_response(code=400, message='前置用例不能包含自身'),
                              status=status.HTTP_400_BAD_REQUEST)
    # 反向检查：当前用例已被其他用例绑定为前置时，禁止再为其绑前置（一层约束双向锁死，
    # 否则 pre_case_runner 跑前置时不会递归执行该用例的前置，执行环境断裂）
    if case_id is not None and norm_ids:
        referrers = [c.name for c in TestCase.objects.filter(project_id=project_id)
                     if case_id in (c.pre_cases or [])]
        if referrers:
            names = '、'.join(f'「{name}」' for name in referrers)
            return None, Response(api_response(
                code=400,
                message=f'该用例已被用例 {names} 绑定为前置，不可再绑定前置（前置绑定仅支持一层）'),
                status=status.HTTP_400_BAD_REQUEST)
    # 同项目存在（试跑临时用例对用户不可见，不可被绑定）；一层约束：前置自身不得再有前置
    pre_map = {c.id: c for c in TestCase.objects.filter(id__in=norm_ids, is_temp=False)}
    for pid in norm_ids:
        pre = pre_map.get(pid)
        if pre is None or pre.project_id != project_id:
            return None, Response(api_response(
                code=400, message=f'前置用例 {pid} 不存在或不属于本项目'),
                status=status.HTTP_400_BAD_REQUEST)
        if pre.pre_cases:
            return None, Response(api_response(
                code=400, message=f'前置用例「{pre.name}」自身已绑定前置，前置绑定仅支持一层'),
                status=status.HTTP_400_BAD_REQUEST)
    return norm_ids, None


class ProjectCasesView(APIView):
    """项目下的用例列表（分页+搜索）/ 新建。"""

    def _get_project(self, request, project_id):
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return None, Response(api_response(code=404, message='项目不存在'),
                                  status=status.HTTP_404_NOT_FOUND)
        if not project_request_allowed(request, project):
            return None, Response(api_response(code=403, message='无权访问该项目'),
                                  status=status.HTTP_403_FORBIDDEN)
        return project, None

    def get(self, request, project_id):
        project, err = self._get_project(request, project_id)
        if err:
            return err
        keyword = request.query_params.get('keyword', '').strip()
        # US-VERIFY-01 BR-8：试跑临时用例对用户不可见（is_temp 隔离）
        qs = project.ui_cases.filter(is_temp=False).order_by('id')
        if keyword:
            qs = qs.filter(name__icontains=keyword)
        # US-GUIDE-01 C-2：创建人过滤（me=当前用户），供引导区步骤②存在性探测
        created_by = request.query_params.get('created_by')
        if created_by == 'me':
            qs = qs.filter(created_by=request.user)
        elif created_by:
            try:
                qs = qs.filter(created_by_id=int(created_by))
            except (TypeError, ValueError):
                return Response(api_response(code=400, message='created_by 不合法'),
                                status=status.HTTP_400_BAD_REQUEST)
        # 注解最近一次执行（状态列持久化：刷新页面后仍能显示上次执行状态）
        latest = TestReport.objects.filter(case=OuterRef('pk')).order_by('-id')
        # 注解来源录制会话（US-ENTRY-01 AC-4 双向溯源）
        # #33：仅 generated 为有效来源口径——中途放弃的空重录会话（recording/stopped）
        # 不污染来源列与数据驱动参数抽取（fetchSheetColumns 依赖 source_session_id）
        latest_session = RecordSession.objects.filter(
            bound_case=OuterRef('pk'), status='generated').order_by('-id')
        # US-RECORD-05：可作录制前置（有非进行中来源会话且有步骤）——相关子查询注解，
        # 零额外查询（列表 N+1 基线不变）；与 pre_recordable_case_ids 同口径
        has_source_steps = Exists(
            RecordSession.objects.filter(bound_case=OuterRef('pk'),
                                         status__in=('stopped', 'generated'),
                                         steps__isnull=False))
        qs = qs.annotate(
            last_run_status=Subquery(latest.values('status')[:1]),
            last_run_id=Subquery(latest.values('id')[:1]),
            last_run_at=Subquery(latest.values('finished_at')[:1]),
            source_session_id=Subquery(latest_session.values('id')[:1]),
            source_session_name=Subquery(latest_session.values('name')[:1]),
            pre_recordable_annot=has_source_steps,
        )
        # 前置用例选择器一次取 500：前端按 500 请求，默认 100 会让大项目后续用例
        # 静默不可选（候选列表口径）
        page, page_size = _safe_page_params(request, max_size=500)
        total = qs.count()
        rows = list(qs[(page - 1) * page_size: page * page_size])
        # P6：序列化前一次性预取，消除 pre_case_items 逐行 2 次查询的 N+1——
        # 本页全部用例 pre_cases 并集的名称（1 次 in 查询）+ 并集 ∪ 本页用例各自
        # 最近一次成功报告的耗时（1 次 grouped 查询，顺带出行级 last_duration_ms）
        pre_ids = {pid for row in rows for pid in (row.pre_cases or [])}
        row_ids = {row.id for row in rows}
        context = {
            'pre_case_name_map': dict(
                TestCase.objects.filter(id__in=pre_ids).values_list('id', 'name')),
            'success_duration_map': success_duration_map(
                pre_ids | row_ids),
        }
        return Response(api_response(data={
            'results': TestCaseSerializer(rows, many=True, context=context).data,
            'total': total,
        }))

    def post(self, request, project_id):
        project, err = self._get_project(request, project_id)
        if err:
            return err
        # 前置用例绑定（US-REUSE-01）：与编辑通道同一校验族（新建无自身可引，case_id=None）
        pre_cases = None
        if 'pre_cases' in request.data:
            pre_cases, err = _validate_pre_cases(project.id, None, request.data.get('pre_cases'))
            if err:
                return err
        # 数据表（审核 P2）：创建通道同 PATCH 校验族（此前完全无校验，存量缺口）
        if 'data_sheet' in request.data:
            err = _validate_data_sheet(request.data.get('data_sheet'))
            if err:
                return err
        serializer = TestCaseSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(api_response(code=400, message=str(serializer.errors)),
                            status=status.HTTP_400_BAD_REQUEST)
        validated_data = dict(serializer.validated_data)
        if pre_cases is not None:
            validated_data['pre_cases'] = pre_cases  # 落归一化（去重保序）后的 id 列表
        case = TestCase.objects.create(
            project=project, created_by=request.user, **validated_data
        )
        return Response(api_response(message='创建成功',
                                     data=TestCaseSerializer(case).data),
                        status=status.HTTP_201_CREATED)


# #87 收窄（审核 P1 放宽口径）：列名与 executor 占位匹配 [^}]+ 同族——非空、不含
# {}、空白、控制字符即合法（中文参数名「账号」合法，与 US-REUSE-02 已交付能力一致）；
# 单元格值 ≤500 字符、不含控制字符。防 {{param.x}} 占位符静默失配/脏数据，非防攻击。
_SHEET_COL_INVALID_RE = re.compile(r'[{}\s]')
_CTRL_CHAR_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


def _validate_data_sheet(data_sheet):
    """数据表校验族（POST 创建/PATCH 编辑共用——审核 P2 创建通道补齐）。
    非法 → 400 Response；合法 → None。"""
    if not isinstance(data_sheet, list):
        return Response(api_response(code=400, message='data_sheet 必须是数据行列表'),
                        status=status.HTTP_400_BAD_REQUEST)
    if len(data_sheet) > 50:
        return Response(api_response(code=400, message='数据表行数超过上限（50 行）'),
                        status=status.HTTP_400_BAD_REQUEST)
    for row in data_sheet:
        if not isinstance(row, dict):
            return Response(api_response(code=400, message='数据表每行必须是对象'),
                            status=status.HTTP_400_BAD_REQUEST)
        for col, val in row.items():
            col = str(col)
            if not col or _SHEET_COL_INVALID_RE.search(col) or _CTRL_CHAR_RE.search(col):
                return Response(api_response(
                    code=400,
                    message=f'参数列名「{col}」不合法：不能包含 {{}}、空白或控制字符'),
                    status=status.HTTP_400_BAD_REQUEST)
            if isinstance(val, str):
                if len(val) > 500:
                    return Response(api_response(
                        code=400, message=f'参数列「{col}」的值超过 500 字符上限'),
                        status=status.HTTP_400_BAD_REQUEST)
                if _CTRL_CHAR_RE.search(val):
                    return Response(api_response(
                        code=400, message=f'参数列「{col}」的值含非法控制字符'),
                        status=status.HTTP_400_BAD_REQUEST)
    return None


class CaseDetailView(APIView):
    """用例详情 / 更新 / 删除。"""

    def _get_case(self, request, pk):
        try:
            case = TestCase.objects.select_related('project').get(id=pk)
        except TestCase.DoesNotExist:
            return None, Response(api_response(code=404, message='用例不存在'),
                                  status=status.HTTP_404_NOT_FOUND)
        if not project_request_allowed(request, case.project):
            return None, Response(api_response(code=403, message='无权访问该项目'),
                                  status=status.HTTP_403_FORBIDDEN)
        return case, None

    def get(self, request, pk):
        case, err = self._get_case(request, pk)
        if err:
            return err
        return Response(api_response(data=TestCaseSerializer(case).data))

    def patch(self, request, pk):
        case, err = self._get_case(request, pk)
        if err:
            return err
        # 前置用例绑定（US-REUSE-01）：写前校验族——同项目存在/不含自身/仅一层（BR-3 无环）
        pre_cases = None
        if 'pre_cases' in request.data:
            pre_cases, err = _validate_pre_cases(case.project_id, case.id,
                                                 request.data.get('pre_cases'))
            if err:
                return err
        # 数据表（US-REUSE-02 + #87 收窄）：POST/PATCH 同一校验族
        if 'data_sheet' in request.data:
            err = _validate_data_sheet(request.data.get('data_sheet'))
            if err:
                return err
        serializer = TestCaseSerializer(case, data=request.data, partial=True)
        if not serializer.is_valid():
            return Response(api_response(code=400, message=str(serializer.errors)),
                            status=status.HTTP_400_BAD_REQUEST)
        # US-ENV-02 审核：viewport 「创建后不可改」收口——NULL 存量用例允许补设一次基线，
        # 已有值则拒绝变更（同值幂等放行，比对走解析后规整值）；变更分辨率请重录
        if 'viewport' in serializer.validated_data:
            new_vp = serializer.validated_data['viewport']
            if case.viewport is not None and new_vp != case.viewport:
                return Response(api_response(
                    code=400, message='viewport 创建后不可修改（防回放基线漂移）；变更分辨率请重录'),
                    status=status.HTTP_400_BAD_REQUEST)
        if pre_cases is not None:
            # 落归一化（去重保序）后的 id 列表；#126：用户已重新确认前置绑定，软失效标记清除
            serializer.save(pre_cases=pre_cases, pre_case_stale=False)
        else:
            serializer.save()
        return Response(api_response(message='保存成功', data=serializer.data))

    def delete(self, request, pk):
        case, err = self._get_case(request, pk)
        if err:
            return err
        # US-REUSE-01：被其他用例绑定为前置时需显式确认（?force=1），
        # force 后事务内删除并同步摘除全部引用方的 pre_cases
        bound_by = [c for c in TestCase.objects.filter(project=case.project)
                    if case.id in (c.pre_cases or [])]
        if bound_by and request.query_params.get('force') != '1':
            return Response(api_response(
                code=400,
                message=f'该用例被 {len(bound_by)} 个用例绑定为前置，删除后自动解除绑定',
                data={'bound_count': len(bound_by),
                      # #85 收窄：受影响名单随 400 透出，前端确认框可列名评估影响
                      'bound_cases': [{'id': c.id, 'name': c.name} for c in bound_by]}),
                status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            for referrer in bound_by:
                referrer.pre_cases = [pid for pid in referrer.pre_cases if pid != case.id]
                # #126：前置被删自动解绑 → 消费者置软失效标记，列表可见、执行前提醒
                referrer.pre_case_stale = True
                referrer.save(update_fields=['pre_cases', 'pre_case_stale', 'updated_at'])
            case.delete()
        return Response(api_response(message='删除成功'))


@api_view(['POST'])
def case_ack_pre_stale(request, pk):
    """#126：确认前置软失效（编辑对话框展示前置绑定区/用户知情）→ 清标。

    幂等：未置标也返回成功；仅清标记，不改 pre_cases。
    """
    try:
        case = TestCase.objects.select_related('project').get(id=pk)
    except TestCase.DoesNotExist:
        return Response(api_response(code=404, message='用例不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, case.project):
        return Response(api_response(code=403, message='无权限操作该用例'),
                        status=status.HTTP_403_FORBIDDEN)
    if case.pre_case_stale:
        TestCase.objects.filter(id=case.id).update(
            pre_case_stale=False, updated_at=timezone.now())
        case.refresh_from_db()
    return Response(api_response(message='已确认前置失效提醒',
                                 data={'id': case.id,
                                       'pre_case_stale': case.pre_case_stale}))


def _element_conflict_message(project_id, *, name=None, method=None, value=None,
                              exclude_id=None):
    """元素名称/定位唯一性前置校验（US-ELEM-01）：返回中文冲突文案，无冲突返回空串。

    并发竞态仍由 DB 唯一约束兜底（IntegrityError 分支给通用文案）；这里负责把常见
    冲突区分为「同名」与「同定位」，避免新建/编辑时提示失真。
    """
    qs = Element.objects.filter(project_id=project_id)
    if exclude_id is not None:
        qs = qs.exclude(id=exclude_id)
    if name and qs.filter(name=name).exists():
        return '同名元素已存在（同一项目内元素名称唯一）'
    if method and value and qs.filter(method=method, value=value).exists():
        return '该定位已存在对应元素（同一项目内 method+value 唯一）'
    return ''


def _project_for_request(request, project_id):
    """项目作用域视图的公共入口：404 不存在 / 403 无权访问。"""
    try:
        project = Project.objects.get(id=project_id)
    except Project.DoesNotExist:
        return None, Response(api_response(code=404, message='项目不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, project):
        return None, Response(api_response(code=403, message='无权访问该项目'),
                              status=status.HTTP_403_FORBIDDEN)
    return project, None


class ElementListCreateView(APIView):
    """项目下的元素列表（分页 + page_keyword 按页面过滤）/ 新建。"""

    def _get_project(self, request, project_id):
        return _project_for_request(request, project_id)

    def get(self, request, project_id):
        project, err = self._get_project(request, project_id)
        if err:
            return err
        qs = project.ui_elements.filter(merged_into__isnull=True).order_by('id')
        # BUG-019：补回名称模糊搜索（API 参考 §5 既定口径：keyword + page_keyword 双参）
        keyword = request.query_params.get('keyword', '').strip()
        if keyword:
            qs = qs.filter(name__icontains=keyword)
        page_keyword = request.query_params.get('page_keyword', '').strip()
        if page_keyword:
            qs = qs.filter(page__icontains=page_keyword)
        # US-ELEM-02：治理列注解——绑定用例数（临时用例不计）/绑定步骤数/失效待处理，
        # 全部走聚合与 EXISTS 子查询，列表每行零额外查询
        qs = qs.annotate(
            bound_case_count=Count(
                'record_steps__session__bound_case', distinct=True,
                filter=Q(record_steps__session__bound_case__isnull=False,
                         record_steps__session__bound_case__is_temp=False)),
            bound_step_count=Count('record_steps', distinct=True),
            pending_stale=Exists(
                HealCandidate.objects.filter(
                    element_id=OuterRef('pk'), applied_at__isnull=True)),
        )
        page, page_size = _safe_page_params(request)
        total = qs.count()
        rows = qs[(page - 1) * page_size: page * page_size]
        return Response(api_response(data={
            'results': ElementSerializer(rows, many=True).data,
            'total': total,
        }))

    def post(self, request, project_id):
        project, err = self._get_project(request, project_id)
        if err:
            return err
        serializer = ElementSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(api_response(code=400, message=str(serializer.errors)),
                            status=status.HTTP_400_BAD_REQUEST)
        conflict = _element_conflict_message(
            project.id, name=serializer.validated_data.get('name'),
            method=serializer.validated_data.get('method'),
            value=serializer.validated_data.get('value'))
        if conflict:
            return Response(api_response(code=400, message=conflict),
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            # atomic 包住：TestCase 外层事务下捕获 IntegrityError 不污染后续查询
            with transaction.atomic():
                element = Element.objects.create(
                    project=project, created_by=request.user, **serializer.validated_data
                )
        except IntegrityError:
            # 并发竞态兜底：名称或定位其一撞唯一约束（前置校验已给出精确文案）
            return Response(api_response(code=400, message='元素名称或定位已存在，请检查后重试'),
                            status=status.HTTP_400_BAD_REQUEST)
        return Response(api_response(message='创建成功',
                                     data=ElementSerializer(element).data),
                        status=status.HTTP_201_CREATED)


def _element_ref_pattern(element_id):
    """正式用例脚本中引用元素库 id 的调用形态（script_generator 产出 + tools.py 客户端入口）。"""
    return re.compile(
        rf'(?:healed_click|healed_fill|healed_contextmenu|healed_dblclick)'
        rf'\(\s*\w+\s*,\s*[\w.]+\s*,\s*{element_id}\b'
        rf'|tool_get_object\(\s*[\w.]+\s*,\s*{element_id}\b'
        rf'|\.get_element\(\s*{element_id}\b')


def _find_element_references(element):
    """元素删除前反向引用扫描：返回引用该元素的用例/录制会话名称列表（去重保序）。

    两路：a. RecordStep.element 外键（经会话归属本项目；已保存为用例的记用例名，
    未保存的记会话名）；b. 正式用例落盘脚本源码硬编码元素 id（脚本把 id 固化在
    调用参数里，元素删除后执行期拉元素 404 直接崩溃）。
    """
    referenced = {}
    steps = (RecordStep.objects
             .filter(element_id=element.id, session__project_id=element.project_id)
             .select_related('session', 'session__bound_case'))
    for step in steps:
        bound = step.session.bound_case
        if bound and bound.project_id == element.project_id and not bound.is_temp:
            referenced[f'case#{bound.id}'] = bound.name
        elif not bound:
            referenced[f'session#{step.session_id}'] = step.session.name
    pattern = _element_ref_pattern(element.id)
    cases_dir = (Path(settings.CLIENT_ROOT) / f'client_{element.project_id}' / 'cases').resolve()
    for case in TestCase.objects.filter(project_id=element.project_id, is_temp=False):
        if not case.script_name or not case.script_name.endswith('.py'):
            continue
        script_path = (cases_dir / case.script_name).resolve()
        if not script_path.is_relative_to(cases_dir) or not script_path.is_file():
            continue
        try:
            if pattern.search(script_path.read_text(encoding='utf-8', errors='ignore')):
                referenced[f'case#{case.id}'] = case.name
        except OSError:
            continue
    return list(referenced.values())


class ElementDetailView(APIView):
    """元素详情 / 更新 / 删除。"""

    def _get_element(self, request, pk):
        try:
            element = Element.objects.select_related('project').get(id=pk)
        except Element.DoesNotExist:
            return None, Response(api_response(code=404, message='元素不存在'),
                                  status=status.HTTP_404_NOT_FOUND)
        if not project_request_allowed(request, element.project):
            return None, Response(api_response(code=403, message='无权访问该项目'),
                                  status=status.HTTP_403_FORBIDDEN)
        return element, None

    def get(self, request, pk):
        element, err = self._get_element(request, pk)
        if err:
            return err
        return Response(api_response(data=ElementSerializer(element).data))

    def patch(self, request, pk):
        element, err = self._get_element(request, pk)
        if err:
            return err
        if element.merged_into_id is not None:
            return Response(api_response(
                code=409, message='退役元素不可作为活跃元素编辑',
                data={'reason': 'element_retired'}), status=status.HTTP_409_CONFLICT)
        serializer = ElementSerializer(element, data=request.data, partial=True)
        if not serializer.is_valid():
            return Response(api_response(code=400, message=str(serializer.errors)),
                            status=status.HTTP_400_BAD_REQUEST)
        merged = {field: serializer.validated_data.get(field, getattr(element, field))
                  for field in ('name', 'method', 'value')}
        conflict = _element_conflict_message(
            element.project_id, exclude_id=element.id, **merged)
        if conflict:
            return Response(api_response(code=400, message=conflict),
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            with transaction.atomic():
                locator_fields = ('method', 'value', 'elem_index', 'locators')
                before = {field: getattr(element, field) for field in locator_fields}
                disabled_before = element.disabled
                element = serializer.save()
                # 仅定位字段实际变化才涨版本：编辑弹窗原样保存不应制造假冲突
                locator_changed = any(
                    getattr(element, field) != before[field] for field in locator_fields)
                if locator_changed:
                    # US-SUITE-03 R-1：定位变更即涨版本（失败修复弹窗的乐观锁依据）
                    Element.objects.filter(pk=element.pk).update(
                        locators_version=F('locators_version') + 1)
                    element.refresh_from_db(fields=['locators_version'])
                # US-ELEM-04：停用态非定位字段——不涨 locators_version、不进定位审计链，
                # 单独 detail 注记留痕（F5 停用/启用管理）
                if element.disabled != disabled_before:
                    ElementChangeLog.objects.create(
                        element=element,
                        element_name=element.name,
                        project_id=element.project_id,
                        action='update',
                        operator=request.user,
                        source='manual',
                        detail={'disabled': element.disabled},
                        created_by=request.user,
                    )
        except IntegrityError:
            # 并发竞态兜底：名称或定位其一撞唯一约束（前置校验已给出精确文案）
            return Response(api_response(code=400, message='元素名称或定位已存在，请检查后重试'),
                            status=status.HTTP_400_BAD_REQUEST)
        return Response(api_response(message='保存成功', data=serializer.data))

    def delete(self, request, pk):
        element, err = self._get_element(request, pk)
        if err:
            return err
        if element.merged_into_id is not None or element.retired_sources.exists() \
                or ElementMergeOperation.objects.filter(
                    Q(source_element_id=element.id) | Q(target_element_id=element.id)).exists():
            return Response(api_response(
                code=409, message='退役源或合并关系中的元素不可物理删除',
                data={'reason': 'merge_blocked', 'block_type': 'merge_relation'}),
                status=status.HTTP_409_CONFLICT)
        # 反向引用校验：被录制步骤/正式用例脚本引用的元素禁止删除（执行期拉元素 404 崩溃面）
        referenced = _find_element_references(element)
        if referenced:
            names = '、'.join(f'「{name}」' for name in referenced)
            return Response(api_response(
                code=400,
                message=f'该元素正被 {len(referenced)} 处引用 {names}，请先解除引用后再删除',
                data={'cases': referenced, 'bound_count': len(referenced)}),
                status=status.HTTP_400_BAD_REQUEST)
        # US-ELEM-02：删除留痕——先写 action=delete 审计再删元素；日志 element 由
        # SET_NULL 置空，靠 element_name/project 快照仍可查（引用非空时已在上方阻断）
        with transaction.atomic():
            ElementChangeLog.objects.create(
                element=element,
                element_name=element.name,
                project_id=element.project_id,
                action='delete',
                operator=request.user,
                old_method=element.method,
                old_value=element.value,
                confidence=1.0,
                source='manual',
                created_by=request.user,
                detail={'bound_steps': 0},
            )
            element.delete()
        return Response(api_response(message='删除成功'))


# ===================== 元素库治理（US-ELEM-02） =====================

def _element_for_request(request, pk):
    """元素作用域视图的公共入口：404 不存在 / 403 无权访问。"""
    try:
        element = Element.objects.select_related('project').get(id=pk)
    except Element.DoesNotExist:
        return None, Response(api_response(code=404, message='元素不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, element.project):
        return None, Response(api_response(code=403, message='无权访问该项目'),
                              status=status.HTTP_403_FORBIDDEN)
    return element, None


def _parse_element_id(raw):
    """元素 id 参数解析：空/非数字返回 None（视图据此回 400 或跳过过滤）。"""
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


@api_view(['GET'])
def element_stale_groups(request, project_id):
    """失效待处理 Tab：未采纳自愈留痕按用例分组、组内元素去重取最新一次。"""
    project, err = _project_for_request(request, project_id)
    if err:
        return err
    from apps.ui_auto.services.element_admin import stale_groups

    return Response(api_response(data=stale_groups(project)))


@api_view(['POST'])
def element_duplicates_scan(request, project_id):
    """疑似重复扫描：tag_html 相似度成对输出（只读，不落库）。"""
    project, err = _project_for_request(request, project_id)
    if err:
        return err
    from apps.ui_auto.services.element_admin import scan_duplicates

    return Response(api_response(data=scan_duplicates(project)))


def _merge_error_response(exc):
    data = dict(exc.details)
    data.update({
        'reason': exc.reason,
        'block_type': exc.block_type,
        'error_code': exc.error_code,
    })
    return Response(api_response(code=exc.http_status, message=str(exc), data=data),
                    status=exc.http_status)


@api_view(['GET'])
def element_merge_preview(request, pk):
    source, err = _element_for_request(request, pk)
    if err:
        return err
    if source.merged_into_id is not None:
        return Response(api_response(
            code=409, message='源元素已退役', data={'reason': 'element_retired'}),
            status=status.HTTP_409_CONFLICT)
    target_id = _parse_element_id(request.query_params.get('target'))
    if target_id is None:
        return Response(api_response(code=400, message='目标元素 id 必填（target）'),
                        status=status.HTTP_400_BAD_REQUEST)
    if target_id == source.id:
        return Response(api_response(code=400, message='源元素与目标元素不能相同'),
                        status=status.HTTP_400_BAD_REQUEST)
    target = Element.objects.filter(
        id=target_id, project_id=source.project_id, merged_into__isnull=True).first()
    if target is None:
        return Response(api_response(code=404, message='目标元素不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    from apps.ui_auto.services.element_merge import MergeError, merge_preview

    try:
        data = merge_preview(source, target)
    except MergeError as exc:
        return _merge_error_response(exc)
    except ValueError as e:
        return Response(api_response(code=400, message=str(e)),
                        status=status.HTTP_400_BAD_REQUEST)
    return Response(api_response(data=data))


@api_view(['POST'])
def element_merge(request, pk):
    source, err = _element_for_request(request, pk)
    if err:
        return err
    target_id = _parse_element_id(request.data.get('target'))
    if target_id is None:
        return Response(api_response(code=400, message='目标元素 id 必填（target）'),
                        status=status.HTTP_400_BAD_REQUEST)
    if target_id == source.id:
        return Response(api_response(code=400, message='源元素与目标元素不能相同'),
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        source_version = int(request.data['source_version'])
        target_version = int(request.data['target_version'])
        if source_version < 0 or target_version < 0:
            raise ValueError
        operation_id = uuid.UUID(str(request.data['merge_operation_id']))
    except (KeyError, TypeError, ValueError):
        return Response(api_response(
            code=400, message='source_version、target_version、merge_operation_id 均为必传有效值'),
            status=status.HTTP_400_BAD_REQUEST)
    target = Element.objects.filter(
        id=target_id, project_id=source.project_id, merged_into__isnull=True).first()
    if target is None:
        return Response(api_response(code=404, message='目标元素不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    from apps.ui_auto.services.element_merge import MergeError, confirm_merge

    try:
        code, data = confirm_merge(
            request.user, source, target, source_version, target_version, operation_id)
    except MergeError as exc:
        return _merge_error_response(exc)
    if code >= 400:
        data.setdefault('reason', 'merge_blocked')
    return Response(api_response(
        code=code, message='合并完成' if code == 200 else '合并 operation 当前状态', data=data),
        status=code)


@api_view(['GET'])
def element_merge_operation_detail(request, operation_id):
    from apps.ui_auto.services.element_merge import MergeError, get_operation

    try:
        code, data = get_operation(request.user, operation_id)
    except MergeError as exc:
        return _merge_error_response(exc)
    return Response(api_response(data=data))


@api_view(['GET'])
def element_orphan_preview(request, project_id):
    """孤儿清理预览（项目内）：符合 auto_created ∧ 无引用 ∧ 7 天口径的元素清单。"""
    project, err = _project_for_request(request, project_id)
    if err:
        return err
    from apps.ui_auto.services.element_admin import orphan_candidates

    rows = orphan_candidates(project)
    return Response(api_response(data={
        'total': len(rows),
        'results': [{
            'id': element.id,
            'name': element.name,
            'page': element.page,
            'source': element.source,
            'updated_at': element.updated_at.isoformat() if element.updated_at else None,
        } for element in rows],
    }))


@api_view(['POST'])
def element_orphan_cleanup(request, project_id):
    """孤儿清理执行（项目内手动触发）：逐元素事务删除并写 cleanup 审计。"""
    project, err = _project_for_request(request, project_id)
    if err:
        return err
    from apps.ui_auto.services.element_admin import cleanup_orphans

    result = cleanup_orphans(project, operator=request.user)
    return Response(api_response(
        message=f'已清理 {result["deleted"]} 个孤儿元素', data=result))


@api_view(['GET'])
def element_change_logs(request, project_id):
    """元素变更审计列表：action/element_id 过滤 + 分页；已删元素日志 element 为空但名称快照可查。"""
    project, err = _project_for_request(request, project_id)
    if err:
        return err
    qs = (ElementChangeLog.objects
          .filter(project_id=project.id)
          .select_related('operator'))
    action = (request.query_params.get('action') or '').strip()
    if action:
        qs = qs.filter(action=action)
    element_id = _parse_element_id(request.query_params.get('element_id'))
    if element_id is not None:
        qs = qs.filter(element_id=element_id)
    page, page_size = _safe_page_params(request)
    qs = qs.order_by('-created_at', '-id')
    total = qs.count()
    rows = qs[(page - 1) * page_size: page * page_size]
    return Response(api_response(data={
        'total': total,
        'results': [{
            'id': log.id,
            'element_id': log.element_id,
            'element_name': log.element_name,
            'action': log.action,
            'action_display': log.get_action_display(),
            'operator_name': log.operator.username if log.operator_id else '',
            'source': log.source,
            'old_method': log.old_method,
            'old_value': log.old_value,
            'new_method': log.new_method,
            'new_value': log.new_value,
            'confidence': log.confidence,
            'run_id': log.run_id,
            'detail': log.detail or {},
            'created_at': log.created_at.isoformat() if log.created_at else None,
        } for log in rows],
    }))


# ===================== 执行引擎 API（H1：仅建记录+状态机；拉起进程在 H2） =====================

# BUG-024：校验函数已上收 apps.core.utils.validators（项目环境配置复用同一口径）
_is_valid_host = is_valid_host


@api_view(['POST'])
def run_case(request, case_id):
    """单用例执行：202 + run_id；幂等 409；权限 403。

    #39：绑定前置用例时即建主用例 queued 报告并立即返回 run_id，前置链编排移交
    后台线程（前置失败 → 主报告 blocked 留痕，前端轮询可见）；无前置走同步派发快路径。
    """
    try:
        case = TestCase.objects.select_related('project').get(id=case_id)
    except TestCase.DoesNotExist:
        return Response(api_response(code=404, message='用例不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, case.project):
        return Response(api_response(code=403, message='无权限执行此用例'),
                        status=status.HTTP_403_FORBIDDEN)

    host = request.data.get('host')
    if not host:
        return Response(api_response(code=400, message='host 参数必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not _is_valid_host(host):
        return Response(api_response(code=400, message='环境地址格式不正确（需 http(s):// 完整 URL，如 https://example.com）'),
                        status=status.HTTP_400_BAD_REQUEST)

    try:
        report = ExecutionService.create_run(case_id, host, created_by=request.user,
                                             trigger_type='manual')
    except ValidationError as e:
        return Response(api_response(code=409, message=str(e)),
                        status=status.HTTP_409_CONFLICT)

    if case.pre_case_stale:
        # #126：单次执行确认框已透出提醒，用户确认执行即视为知情（本次跳过），清软失效标记
        TestCase.objects.filter(id=case.id).update(
            pre_case_stale=False, updated_at=timezone.now())

    if case.pre_cases:
        # US-REUSE-01：绑定了前置用例 → 后台线程按序跑前置，全部成功才入队本用例
        executor.enqueue_orchestration(report.id, case.id, host, user_id=request.user.id,
                                       trigger_type='manual')
    else:
        from apps.core.token_service import generate_token
        run_token = generate_token(case.project.id, subsystem='ui', created_by=request.user,
                                   deactivate_existing=False, run_id=report.id)
        executor.enqueue(report.id, case_id, host, retry_count=case.retry_counts, token=run_token,
                         ignore_https_errors=case.project.ignore_https_errors,  # US-ENV-01 项目级取值下发
                         viewport=case.viewport)  # US-ENV-02 录制视口下发（NULL=客户端回退默认）

    return Response(api_response(message='任务已提交', data={'run_id': report.id}),
                    status=status.HTTP_202_ACCEPTED)


@api_view(['POST'])
def run_batch(request, project_id):
    """并发执行项目下所有 join_concurrency=True 的用例：202 + run_ids。

    #39：与 run_case 同口径——即建 queued 报告立即返回；绑前置的用例编排移交后台线程。
    """
    try:
        project = Project.objects.get(id=project_id)
    except Project.DoesNotExist:
        return Response(api_response(code=404, message='项目不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, project):
        return Response(api_response(code=403, message='无权限执行此项目用例'),
                        status=status.HTTP_403_FORBIDDEN)

    host = request.data.get('host')
    if not host:
        return Response(api_response(code=400, message='host 参数必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not _is_valid_host(host):
        return Response(api_response(code=400, message='环境地址格式不正确（需 http(s):// 完整 URL，如 https://example.com）'),
                        status=status.HTTP_400_BAD_REQUEST)

    cases = TestCase.objects.filter(project=project, join_concurrency=True)
    if not cases.exists():
        return Response(api_response(code=400, message='该项目没有启用并发的用例'),
                        status=status.HTTP_400_BAD_REQUEST)

    run_ids, failed_cases = [], []
    from apps.core.token_service import generate_token
    for case in cases:
        try:
            report = ExecutionService.create_run(case.id, host, created_by=request.user,
                                                 trigger_type='batch')
        except ValidationError as e:
            failed_cases.append({'case_id': case.id, 'reason': str(e)})
            continue
        if case.pre_cases:
            # US-REUSE-01：绑定了前置用例 → 后台线程按序跑前置，全部成功才入队本用例
            executor.enqueue_orchestration(report.id, case.id, host, user_id=request.user.id,
                                           trigger_type='batch')
        else:
            run_token = generate_token(project.id, subsystem='ui', created_by=request.user,
                                       deactivate_existing=False, run_id=report.id)
            executor.enqueue(report.id, case.id, host, retry_count=case.retry_counts,
                             token=run_token,
                             ignore_https_errors=project.ignore_https_errors,  # US-ENV-01 项目级取值下发
                             viewport=case.viewport)  # US-ENV-02 录制视口下发
        run_ids.append(report.id)

    return Response(api_response(message=f'已提交 {len(run_ids)} 个任务', data={
        'run_ids': run_ids, 'failed': failed_cases,
    }), status=status.HTTP_202_ACCEPTED)


@api_view(['GET'])
def get_run_status(request, run_id):
    """查询运行状态（前端轮询用）。"""
    try:
        report = TestReport.objects.select_related('project').get(id=run_id)
    except TestReport.DoesNotExist:
        return Response(api_response(code=404, message='运行记录不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, report.project):
        return Response(api_response(code=403, message='无权限查看此运行记录'),
                        status=status.HTTP_403_FORBIDDEN)
    return Response(api_response(data=TestReportSerializer(report).data))


def _terminate_process_tree(run_pid: int):
    """#50 终止执行进程树：SIGTERM（等 3s）→ 未死 SIGKILL。

    进程已不在/权限不足/杀不动一律吞异常——调用方兜底置 failed，绝不允许抛 500。
    Windows 下 psutil terminate/kill 语义可用；children(recursive=True) 覆盖客户端
    拉起的浏览器子进程。
    """
    try:
        proc = psutil.Process(run_pid)
        tree = proc.children(recursive=True) + [proc]
    except Exception:
        logger.info(f'执行进程已不存在，跳过强杀: pid={run_pid}')
        return
    for p in tree:
        try:
            p.terminate()
        except Exception:
            pass
    try:
        _, alive = psutil.wait_procs(tree, timeout=3)
    except Exception:
        alive = []
    for p in alive:
        try:
            p.kill()
        except Exception:
            pass


def _terminate_process_tree_checked(run_pid: int, run_started_at):
    """PID 复用防护的兜底强杀（审核 P2）：Popen 句柄不在/已退出时才走到这——
    先校验目标进程创建时间不早于 run 启动（早于=PID 已被 OS 复用，杀错进程），
    校验不过只记录不动作。"""
    try:
        create_ts = psutil.Process(run_pid).create_time()
    except Exception:
        logger.info(f'执行进程已不存在，跳过强杀: pid={run_pid}')
        return
    if run_started_at and create_ts < run_started_at.timestamp() - 2:
        logger.warning(f'PID 疑似被复用（进程创建于 run 启动前），拒绝强杀: pid={run_pid}, '
                       f'create={create_ts}, run_started={run_started_at.timestamp()}')
        return
    _terminate_process_tree(run_pid)


@api_view(['POST'])
def abort_run(request, run_id):
    """#50 用户主动终止执行：queued 直接置 failed（worker 取到任务时状态非 queued 自动
    跳过）；running 先按 run_pid 强杀进程树再收口 failed，并从执行队列 running_tasks 摘除。

    终态（success/failed/timeout/blocked）→ 409。编排中的 queued 主报告（前置链在跑）
    同样只置 failed：worker 出队状态校验会拦下本用例，编排线程随之收口；边界——在跑的
    前置 run 是独立 run_id，不在此强杀。终态钩子（#53）随状态机吊销本 run 的执行临时
    Token；不加新状态不加 migration，统一按 failed 收口。
    """
    try:
        report = TestReport.objects.select_related('project').get(id=run_id)
    except TestReport.DoesNotExist:
        return Response(api_response(code=404, message='运行记录不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, report.project):
        return Response(api_response(code=403, message='无权限操作此运行记录'),
                        status=status.HTTP_403_FORBIDDEN)
    if report.status not in ('queued', 'running'):
        return Response(api_response(code=409, message='已结束，无需终止'),
                        status=status.HTTP_409_CONFLICT)

    was_running = report.status == 'running'
    if was_running:
        # 审核 P2：优先用 running_tasks 里的 Popen 句柄定位进程（Windows 句柄化，
        # 不受 PID 复用影响）；句柄已退出（poll 非 None）说明进程已死、PID 可能被
        # OS 复用——此时按 run_pid 兜底强杀必须先校验进程创建时间不早于 run 启动
        entry = executor.running_tasks.get(run_id)
        proc = entry.get('process') if entry else None
        if proc is not None and proc.poll() is None:
            _terminate_process_tree(proc.pid)
        elif report.run_pid:
            _terminate_process_tree_checked(report.run_pid, report.started_at)

    try:
        # 终态钩子（#53）随 transition_status 吊销本 run 绑定的执行临时 Token
        ExecutionService.transition_status(run_id, 'failed', aborted=True)
    except ValidationError:
        # 竞态：监控线程/并发终止请求已先行收口——幂等视为成功
        logger.info(f'终止请求到达时已被并行收口: run_id={run_id}')
    if was_running:
        executor.running_tasks.pop(run_id, None)

    logger.info(f'用户主动终止执行: run_id={run_id}, operator={request.user.username}')
    return Response(api_response(message='已终止执行',
                                 data={'run_id': run_id, 'status': 'failed'}))


# ===================== 报告 API（P4-I1） =====================

class ReportListView(APIView):
    """项目报告列表（手动分页，按项目过滤，最新在前）。"""

    def get(self, request, project_id):
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return Response(api_response(code=404, message='项目不存在'),
                            status=status.HTTP_404_NOT_FOUND)
        if not project_request_allowed(request, project):
            return Response(api_response(code=403, message='无权访问该项目'),
                            status=status.HTTP_403_FORBIDDEN)
        # US-VERIFY-01 BR-8：试跑报告（挂临时用例）对用户不可见
        qs = TestReport.objects.filter(project=project, case__is_temp=False).select_related('case').order_by('-created_at')
        keyword = request.query_params.get('keyword', '').strip()
        if keyword:
            qs = qs.filter(Q(case__name__icontains=keyword) | Q(host__icontains=keyword))
        page, page_size = _safe_page_params(request)
        total = qs.count()
        rows = qs[(page - 1) * page_size: page * page_size]
        return Response(api_response(data={
            'results': TestReportSerializer(rows, many=True).data,
            'total': total,
        }))


_CASE_STATUS_LABELS = {
    'queued': '排队中', 'running': '执行中', 'success': '通过',
    'failed': '失败', 'timeout': '超时', 'blocked': '前置失败',
}
_SUITE_STATUS_LABELS = {
    'queued': '排队中', 'running': '执行中', 'success': '全部通过',
    'failed': '全部失败', 'partial': '部分通过',
}
_PLAN_STATUS_LABELS = {
    'running': '执行中', 'paused': '已暂停', 'passed': '已通过',
    'failed': '未通过', 'conditional': '有条件通过', 'aborted': '已终止',
}
_REPORT_TYPES = ('all', 'case', 'suite', 'plan')


def _plan_run_rates(plan_run_ids):
    """#115：计划行通过率——各阶段按用例跨轮合并最新结果后求和（与计划报告
    `_merge_stage_runs` 同口径）。

    失败重试只跑失败子集，若只取最新一轮 SuiteRun 聚合会把总数/通过率算小；
    按 (阶段, 用例) 取 id 最大的报告行再计数。两次查询（SuiteRun + TestReport），无 N+1。
    """
    if not plan_run_ids:
        return {}
    runs = SuiteRun.objects.filter(
        plan_run_id__in=plan_run_ids, stage_no__isnull=False
    ).values('id', 'plan_run_id', 'stage_no')
    stage_of_run = {row['id']: (row['plan_run_id'], row['stage_no']) for row in runs}
    if not stage_of_run:
        return {}
    reports = TestReport.objects.filter(
        suite_run_id__in=stage_of_run.keys()
    ).order_by('id').values('id', 'case_id', 'status', 'suite_run_id')
    latest = {}
    for row in reports:
        stage_key = stage_of_run.get(row['suite_run_id'])
        if stage_key is None:
            continue
        # 与 plan_service._case_key 同口径：用例已删按报告 id 单列，避免互相覆盖
        case_key = row['case_id'] if row['case_id'] is not None else f'report-{row["id"]}'
        latest[(stage_key, case_key)] = row
    agg = defaultdict(lambda: {'total': 0, 'passed': 0, 'failed': 0})
    for (stage_key, _case_key), row in latest.items():
        bucket = agg[stage_key[0]]
        bucket['total'] += 1
        if row['status'] == 'success':
            bucket['passed'] += 1
        elif row['status'] in ('failed', 'timeout'):
            bucket['failed'] += 1
    return {
        run_id: {
            **counts,
            'pass_rate': (round(counts['passed'] / counts['total'] * 100, 2)
                          if counts['total'] else 0.0),
        }
        for run_id, counts in agg.items()
    }


class ReportAggregateView(APIView):
    """#115 报告中心三源聚合：单用例 / 测试集 / 测试计划统一列表。

    时间倒序混排 + 类型过滤 + keyword 三源名称匹配；各源取够 page*page_size 条
    后归并切片（无需 union 化，保持各模型索引可用）。
    """

    def get(self, request, project_id):
        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            return Response(api_response(code=404, message='项目不存在'),
                            status=status.HTTP_404_NOT_FOUND)
        if not project_request_allowed(request, project):
            return Response(api_response(code=403, message='无权访问该项目'),
                            status=status.HTTP_403_FORBIDDEN)

        report_type = (request.query_params.get('type') or 'all').strip().lower()
        if report_type not in _REPORT_TYPES:
            return Response(api_response(code=400, message='type 仅支持 all/case/suite/plan'),
                            status=status.HTTP_400_BAD_REQUEST)
        keyword = request.query_params.get('keyword', '').strip()
        page, page_size = _safe_page_params(request)
        limit = page * page_size
        rows = []
        total = 0

        if report_type in ('all', 'case'):
            qs = TestReport.objects.filter(
                project=project, case__is_temp=False).select_related('case')
            if keyword:
                qs = qs.filter(Q(case__name__icontains=keyword) | Q(host__icontains=keyword))
            total += qs.count()
            for row in qs.order_by('-created_at')[:limit]:
                passed = row.passed or 0
                all_count = row.total or 0
                rows.append({
                    'type': 'case',
                    'type_label': '单用例',
                    'id': row.id,
                    'name': row.case.name if row.case else '-',
                    'host': row.host or '',
                    'status': row.status,
                    'status_label': _CASE_STATUS_LABELS.get(row.status, row.status),
                    'total': all_count,
                    'passed': passed,
                    'failed': row.failed or 0,
                    'pass_rate': round(passed / all_count * 100, 2) if all_count else 0.0,
                    'time': row.created_at,
                    'url': f'/ui-auto/projects/{project.id}/reports/{row.id}/detail',
                })

        if report_type in ('all', 'suite'):
            qs = SuiteRun.objects.filter(suite__project=project).select_related('suite')
            if keyword:
                qs = qs.filter(suite__name__icontains=keyword)
            total += qs.count()
            for row in qs.order_by('-created_at')[:limit]:
                rows.append({
                    'type': 'suite',
                    'type_label': '测试集',
                    'id': row.id,
                    'name': f'{row.suite.name}·第{row.run_no}轮',
                    'host': row.suite.environment or '',
                    'status': row.status,
                    'status_label': _SUITE_STATUS_LABELS.get(row.status, row.status),
                    'total': row.total or 0,
                    'passed': row.pass_count or 0,
                    'failed': row.fail_count or 0,
                    'pass_rate': row.pass_rate or 0.0,
                    'time': row.created_at,
                    'url': (f'/ui-auto/projects/{project.id}/suites/{row.suite_id}'
                            f'/runs/{row.id}'),
                })

        if report_type in ('all', 'plan'):
            qs = PlanRun.objects.filter(
                plan__project=project, plan__isnull=False).select_related('plan')
            if keyword:
                qs = qs.filter(plan__name__icontains=keyword)
            total += qs.count()
            plan_runs = list(qs.order_by('-created_at')[:limit])
            rates = _plan_run_rates([run.id for run in plan_runs])
            for row in plan_runs:
                rate = rates.get(row.id, {'total': 0, 'passed': 0,
                                          'failed': 0, 'pass_rate': 0.0})
                rows.append({
                    'type': 'plan',
                    'type_label': '测试计划',
                    'id': row.id,
                    'name': f'{row.plan.name}·第{row.run_no}次',
                    'host': '',
                    'status': row.status,
                    'status_label': _PLAN_STATUS_LABELS.get(row.status, row.status),
                    'total': rate['total'],
                    'passed': rate['passed'],
                    'failed': rate['failed'],
                    'pass_rate': rate['pass_rate'],
                    'time': row.created_at,
                    'url': (f'/ui-auto/projects/{project.id}/plans/{row.plan_id}'
                            f'/runs/{row.id}/report'),
                })

        rows.sort(key=lambda item: (item['time'], item['type'], item['id']), reverse=True)
        start = (page - 1) * page_size
        return Response(api_response(data={
            'results': rows[start:start + page_size],
            'total': total,
            'page': page,
            'page_size': page_size,
        }))


@api_view(['GET'])
def report_detail(request, report_id):
    """报告详情（元数据 + html_url 访问端点）。"""
    try:
        report = TestReport.objects.select_related('project', 'case').get(id=report_id)
    except TestReport.DoesNotExist:
        return Response(api_response(code=404, message='报告不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, report.project):
        return Response(api_response(code=403, message='无权限查看此报告'),
                        status=status.HTTP_403_FORBIDDEN)
    from apps.test_mgmt.report_sync import ui_artifact_id

    data = TestReportSerializer(report).data
    data['artifact_id'] = ui_artifact_id(report)
    data['html_url'] = f'/api/v1/ui/reports/{report_id}/html/' if report.html_path else None
    return Response(api_response(data=data))


# 报告 HTML 深色注入样式（仅 ?theme=dark 读取层注入；选择器对齐 client_runtime html_runner 模板；
# 色值与 glass.css html.dark 深色 token 同族：--bg #0f1420 / --surface #151b2b / --fg #e8eaf0）
_DARK_REPORT_STYLE = '''<style>
body{background:#0f1420;color:#e8eaf0;}
.summary{background:#151b2b;color:#e8eaf0;}
th{background:#151b2b;}
th,td{border-color:#2a3445;color:#e8eaf0;}
tr.fail td{background:rgba(248,113,113,.12);}
tr.continued td{background:rgba(251,191,36,.10);}
.pass{color:#34d399;} .fail{color:#f87171;}
.screenshots-section{border-top-color:#2a3445;}
.screenshots-section h2{color:#f87171;}
.screenshot-item{border-color:#2a3445;background:#151b2b;}
.screenshot-label{color:#e8eaf0;}
.screenshot-time{color:#9aa3b2;}
</style>'''


@api_view(['GET'])
def report_html(request, report_id):
    """提供 HTML 报告内容（CSP sandbox 隔离，禁脚本）。"""
    try:
        report = TestReport.objects.select_related('project').get(id=report_id)
    except TestReport.DoesNotExist:
        return Response(api_response(code=404, message='报告不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, report.project):
        return Response(api_response(code=403, message='无权限查看此报告'),
                        status=status.HTTP_403_FORBIDDEN)
    if not report.html_path:
        return Response(api_response(code=404, message='报告 HTML 文件不存在'),
                        status=status.HTTP_404_NOT_FOUND)

    # html_path 存的是相对 REPORT_ROOT 的路径（P4-H3 起）；客户端可自带路径，
    # 必须校验逃逸（防 ../ 读取 REPORT_ROOT 之外的文件）
    report_root = Path(settings.REPORT_ROOT).resolve()
    file_path = (report_root / report.html_path).resolve()
    if not file_path.is_relative_to(report_root):
        logger.warning(f'报告路径越界访问被拒绝: run_id={report_id}, html_path={report.html_path}')
        return Response(api_response(code=404, message='报告文件不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not file_path.exists():
        logger.warning(f'报告文件缺失: run_id={report_id}, path={file_path}')
        return Response(api_response(code=404, message='报告文件不存在'),
                        status=status.HTTP_404_NOT_FOUND)

    with open(file_path, 'r', encoding='utf-8') as f:
        html_content = f.read()
    html_content = enable_step_screenshot_zoom(html_content)
    # W5 审核追加：报告页随主题——`?theme=dark` 时读取层注入深色样式（文件产物不变；
    # 截图 <img> 不重着色，BR-5 不动）。下载/导出不经此参数，保持原始浅色。
    if request.GET.get('theme') == 'dark' and '</head>' in html_content:
        html_content = html_content.replace('</head>', _DARK_REPORT_STYLE + '</head>', 1)
    response = HttpResponse(html_content, content_type='text/html; charset=utf-8')
    # 沙箱：禁脚本/禁表单/禁弹窗，防存储型 XSS（报告内容是纯 HTML+内联 CSS，无需脚本）
    response['Content-Security-Policy'] = 'sandbox allow-same-origin'
    # 报告页需被平台详情页 iframe 引用：豁免 X-Frame-Options（安全性由 CSP sandbox 兜底）
    response.xframe_options_exempt = True
    return response


@api_view(['GET'])
def report_heal_candidates_list(request, report_id):
    """报告自愈留痕列表（US-REPAIR-03）：报告详情页「自愈候选」卡数据源。

    截图由 screenshot_path 读文件转 base64 内嵌下发（读失败退空串，不阻断列表）。
    """
    try:
        report = TestReport.objects.select_related('project').get(id=report_id)
    except TestReport.DoesNotExist:
        return Response(api_response(code=404, message='报告不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, report.project):
        return Response(api_response(code=403, message='无权限查看此报告'),
                        status=status.HTTP_403_FORBIDDEN)

    results = []
    qs = (HealCandidate.objects.filter(run=report)
          .select_related('element', 'applied_by').order_by('created_at', 'id'))
    for heal in qs:
        screenshot_b64 = ''
        if heal.screenshot_path:
            try:
                screenshot_b64 = base64.b64encode(
                    Path(heal.screenshot_path).read_bytes()).decode('ascii')
            except OSError as e:
                logger.warning(f'自愈留痕截图读取失败: id={heal.id}, path={heal.screenshot_path}, err={e}')
        results.append({
            'id': heal.id,
            'element_id': heal.element_id,
            'element_name': heal.element.name if heal.element else '',
            'old_method': heal.old_method,
            'old_value': heal.old_value,
            # US-REPAIR-04：候选附历史统计并按 相似度×权重 降序（不落库）
            'candidates': _weighted_candidates(heal),
            'confidence': heal.confidence,
            'screenshot_b64': screenshot_b64,
            # #44：采纳状态透出（已采纳卡片灰显禁用，刷新后不再误导重复改库）
            'applied_at': heal.applied_at,
            'applied_by': heal.applied_by.username if heal.applied_by else '',
            'created_at': heal.created_at,
        })
    return Response(api_response(data={'results': results}))


def _weighted_candidates(heal):
    """US-REPAIR-04：留痕候选逐条附 stats（无记录=None），按 相似度×权重 降序重排。

    稳定排序：权重全 1.0 的冷启动场景退化为原相似度序，行为与存量一致。
    """
    stats_map = stats_map_for_element(heal.element) if heal.element else {}

    def _score(cand):
        if not isinstance(cand, dict):
            return 0.0
        try:
            similarity = float(cand.get('similarity') or 0.0)
        except (TypeError, ValueError):
            similarity = 0.0
        payload = stats_map.get(
            f"{cand.get('method') or ''}|{norm_value(cand.get('value'))}")
        weight = payload['weight'] if payload else 1.0
        return similarity * weight

    candidates = []
    for cand in (heal.candidates or []):
        if isinstance(cand, dict):
            cand = dict(cand)
            cand['stats'] = stats_map.get(
                f"{cand.get('method') or ''}|{norm_value(cand.get('value'))}")
        candidates.append(cand)
    candidates.sort(key=_score, reverse=True)
    return candidates


@api_view(['GET'])
def report_timeline(request, report_id):
    """报告时间线步骤流（US-REPORT-01）：读 run 目录 steps.jsonl，原样行下发。

    容错口径对齐 recorder_views._read_dry_run_steps：文件缺失/读取失败/解析后 0 条
    → has_trace=false（历史报告或未开埋点，前端降级提示）；半行/坏行跳过。
    screenshot 为执行侧落盘的服务端路径，原样透传（前端只用 basename 拼截图 URL）。
    """
    try:
        report = TestReport.objects.select_related('project').get(id=report_id)
    except TestReport.DoesNotExist:
        return Response(api_response(code=404, message='报告不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, report.project):
        return Response(api_response(code=403, message='无权限查看此报告'),
                        status=status.HTTP_403_FORBIDDEN)

    from apps.ui_auto.services.execution_steps import read_run_steps
    steps = read_run_steps(report_id)
    if steps:
        # #91-C：渲染时判同 + 失败行安全例外（响应仅新增可选 group 字段）
        from client_runtime.public.shot_group import group_same_shots
        steps = group_same_shots(steps)
        # US-METRICS-03：逐步骤附中文描述（元素名取自 steps.jsonl，不做元素库回查；未知动作原文）
        from apps.ui_auto.services.report_labels import enrich_steps
        steps = enrich_steps(report.project_id, steps)
    return Response(api_response(data={'has_trace': bool(steps), 'steps': steps}))


@api_view(['GET'])
def report_run_screenshot(request, report_id, filename):
    """报告步骤截图服务（US-REPORT-01）：流式返回 run 目录 screenshots/ 下的 png。

    安全：filename 必须是纯文件名（含路径分隔符/.. → 400）；解析后真实路径必须
    落在该 run 的 screenshots 目录内（软链越界等 → 404，防路径穿越）。
    """
    try:
        report = TestReport.objects.select_related('project').get(id=report_id)
    except TestReport.DoesNotExist:
        return Response(api_response(code=404, message='报告不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, report.project):
        return Response(api_response(code=403, message='无权限查看此报告'),
                        status=status.HTTP_403_FORBIDDEN)

    # 仅接受纯文件名：路径分隔符（/ 或 \）与 .. 一律拒绝
    if (not filename or '..' in filename or '/' in filename or '\\' in filename
            or os.path.basename(filename) != filename):
        return Response(api_response(code=400, message='文件名不合法'),
                        status=status.HTTP_400_BAD_REQUEST)

    shot_dir = (Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
                / f'run_{report_id}' / 'screenshots').resolve()
    file_path = (shot_dir / filename).resolve()
    if not file_path.is_relative_to(shot_dir) or not file_path.is_file():
        return Response(api_response(code=404, message='截图不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    return FileResponse(open(file_path, 'rb'), content_type='image/png')


@api_view(['GET'])
def report_fail_screenshot(request, report_id, filename):
    """#116 失败截图端点：按文件名从该 run 的 screenshots/ 读取首失败截图。

    安全红线（与 #96 Agent 文件通道同款）：项目权限校验 + 文件名白名单
    （``file_service.validate_filename``，显式 re.ASCII）+ resolve 越界防护。
    """
    from apps.ui_auto.services import file_service

    try:
        report = TestReport.objects.select_related('project').get(id=report_id)
    except TestReport.DoesNotExist:
        return Response(api_response(code=404, message='报告不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, report.project):
        return Response(api_response(code=403, message='无权限查看此报告'),
                        status=status.HTTP_403_FORBIDDEN)

    try:
        name = file_service.validate_filename(filename)
        shot_dir = (Path(settings.BASE_DIR) / 'client_runtime' / 'reports'
                    / f'run_{report_id}' / 'screenshots')
        file_path = file_service.safe_join(shot_dir, name)
    except (file_service.InvalidFilename, FileNotFoundError):
        return Response(api_response(code=400, message='文件名不合法'),
                        status=status.HTTP_400_BAD_REQUEST)

    if not file_path.is_file():
        return Response(api_response(code=404, message='截图不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    return FileResponse(open(file_path, 'rb'), content_type='image/png')


def _locator_duplicate_response(conflict):
    element = conflict.element
    return Response(api_response(
        code=409, message=str(conflict),
        data={
            'reason': 'locator_conflict',
            'conflict': True,
            'conflict_element': {
                'id': element.id,
                'name': element.name,
                'method': element.method,
                'value': element.value,
            },
        }), status=status.HTTP_409_CONFLICT)


def _map_locator_duplicate(view_func):
    @wraps(view_func)
    def wrapper(*args, **kwargs):
        from apps.ui_auto.services.element_repair import LocatorDuplicateConflict

        try:
            return view_func(*args, **kwargs)
        except LocatorDuplicateConflict as conflict:
            return _locator_duplicate_response(conflict)
    return wrapper


@api_view(['POST'])
@_map_locator_duplicate
def apply_heal_candidate(request, element_id):
    """报告页一键改库（US-REPAIR-03）：采纳某自愈候选更新元素主定位。

    请求体: { new_method, new_value, confidence, run_id }
    事务内：主定位更新 + 旧主定位降级为 locators 首位（并入本次未选中候选，去重截断
    前 3 条）+ 审计（source='report_manual'，confidence=候选相似度）
    + 本报告该元素最新留痕标记 applied_at/applied_by（#44：采纳状态持久化）。
    幂等：新值与现状完全相同 → 提示「已更新为相同定位」且不写审计（留痕照常标记采纳）。
    """
    data = request.data
    new_method = data.get('new_method')
    new_value = data.get('new_value')
    if not new_method or not new_value:
        return Response(api_response(code=400, message='new_method 和 new_value 必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        confidence = float(data.get('confidence') or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    run_id = data.get('run_id')
    from apps.ui_auto.services.element_repair import ensure_locator_available, save_locator

    with transaction.atomic():
        try:
            element = Element.objects.select_for_update().get(id=element_id)
        except Element.DoesNotExist:
            return Response(api_response(code=404, message='元素不存在'),
                            status=status.HTTP_404_NOT_FOUND)
        if not project_request_allowed(request, element.project):
            return Response(api_response(code=403, message='无权修改此元素'),
                            status=status.HTTP_403_FORBIDDEN)
        if element.merged_into_id is not None:
            return Response(api_response(
                code=409, message='退役元素不可改库',
                data={'reason': 'element_retired'}), status=status.HTTP_409_CONFLICT)

        affected_steps = RecordStep.objects.filter(element_id=element.id).count()

        # 本报告该元素的最新留痕（#44：采纳后事务内标记持久化，刷新不再复现待处理卡片）
        heal = None
        if run_id:
            heal = (HealCandidate.objects.filter(run_id=run_id, element=element)
                    .order_by('-created_at', '-id').first())

        # 幂等：新值与现状完全相同 → 不写审计；留痕仍标记已采纳（视为采纳了现状）
        if element.method == new_method and element.value == new_value:
            newly_applied = bool(heal and heal.applied_at is None)
            if heal and heal.applied_at is None:
                heal.applied_at = timezone.now()
                heal.applied_by = request.user
                heal.save(update_fields=['applied_at', 'applied_by', 'updated_at'])
            # US-REPAIR-04：人工采纳信号——幂等同值路径仅本次新采纳才计 manual
            # （审核问题6：重复点同值不重复加分；无留痕上下文的直改不计）
            if newly_applied:
                try:
                    record_signal(element, new_method, new_value, 'manual')
                except Exception:  # noqa: BLE001
                    logger.exception(f'候选统计信号记录失败: element={element_id}')
            return Response(api_response(message='已更新为相同定位', data={
                'same': True, 'affected_steps': affected_steps}))

        ensure_locator_available(element, new_method, new_value)
        old_method, old_value = element.method, element.value

        # locators 降级口径：旧主定位降首位 + 本次未选中候选转换（{method, value}），
        # 按 (method, value) 去重后截断前 3 条
        unchosen = []
        if heal:
            unchosen = [
                {'method': cand['method'], 'value': cand['value']}
                for cand in (heal.candidates or [])
                if isinstance(cand, dict) and cand.get('method') and cand.get('value')
                and not (cand.get('method') == new_method and cand.get('value') == new_value)
            ]
        merged, seen = [], set()
        for loc in [{'method': old_method, 'value': old_value}] + unchosen:
            key = (loc['method'], loc['value'])
            if key not in seen:
                seen.add(key)
                merged.append(loc)
        element.locators = merged[:3]

        ElementChangeLog.objects.create(
            element=element,
            element_name=element.name,
            project_id=element.project_id,
            action='update',
            operator=request.user,
            old_method=old_method,
            old_value=old_value,
            new_method=new_method,
            new_value=new_value,
            confidence=confidence,
            run_id=run_id,
            source='report_manual',
            created_by=request.user,
        )
        element.method = new_method
        element.value = new_value
        # US-SUITE-03 R-1：定位写入口同事务自增版本（并行改库乐观锁基准）
        element.locators_version = (element.locators_version or 0) + 1
        save_locator(element, update_fields=['method', 'value', 'locators', 'locators_version',
                                             'updated_at'])

        if heal:
            heal.applied_at = timezone.now()
            heal.applied_by = request.user
            heal.save(update_fields=['applied_at', 'applied_by', 'updated_at'])

        # US-REPAIR-04：人工采纳信号（失败静默，不影响改库主流程）
        try:
            record_signal(element, new_method, new_value, 'manual')
        except Exception:  # noqa: BLE001
            logger.exception(f'候选统计信号记录失败: element={element_id}')

    logger.info(f'报告页一键改库: element={element_id}, {new_method}:{new_value}, '
                f'confidence={confidence}, run_id={run_id}, 影响步骤={affected_steps}')
    return Response(api_response(
        message=f'元素定位已更新，该元素被 {affected_steps} 个步骤引用',
        data={'affected_steps': affected_steps}))


# Word 汇总导出状态列中文映射（与前端展示一致）
STATUS_TEXT_MAP = {
    'queued': '排队中',
    'running': '执行中',
    'success': '通过',
    'failed': '失败',
    'timeout': '超时',
    'blocked': '前置失败',  # US-REUSE-01
}


@api_view(['GET'])
def export_word(request, project_id):
    """导出项目 Word 汇总报告（标题 + 报告列表表格 + 统计摘要），以 .docx 附件返回。"""
    project = get_object_or_404(Project, id=project_id)
    if not project_request_allowed(request, project):
        return Response(api_response(code=403, message='无权限导出'),
                        status=status.HTTP_403_FORBIDDEN)

    reports = (TestReport.objects.filter(project=project, case__is_temp=False)  # US-VERIFY-01：试跑报告不导出
               .select_related('case')
               .order_by('-created_at'))

    document = Document()
    title = document.add_heading(f'测试报告汇总 - {project.name}', 0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    document.add_paragraph(f'生成时间：{timezone.now().strftime("%Y-%m-%d %H:%M:%S")}')
    document.add_paragraph(f'报告总数：{reports.count()}')

    table = document.add_table(rows=1, cols=7)
    table.style = 'Table Grid'
    headers = ['ID', '用例名称', '环境', '状态', '总计', '通过', '失败']
    for i, text in enumerate(headers):
        table.rows[0].cells[i].text = text
    for report in reports:
        cells = table.add_row().cells
        cells[0].text = str(report.id)
        cells[1].text = report.case.name if report.case else '-'
        cells[2].text = report.host or '-'
        cells[3].text = STATUS_TEXT_MAP.get(report.status, report.status)
        cells[4].text = str(report.total)
        cells[5].text = str(report.passed)
        cells[6].text = str(report.failed)

    total_passed = sum(r.passed for r in reports)
    total_failed = sum(r.failed for r in reports)
    document.add_paragraph(
        f'汇总统计：总计 {reports.count()} 条报告，通过 {total_passed}，失败 {total_failed}')

    buffer = BytesIO()
    document.save(buffer)
    buffer.seek(0)
    filename = f'report_summary_{project.id}_{timezone.now().strftime("%Y%m%d_%H%M%S")}.docx'
    logger.info(f'Word 汇总导出: project_id={project.id}, 报告数={reports.count()}, '
                f'操作人={request.user.username}, 文件={filename}')
    return FileResponse(
        buffer,
        as_attachment=True,
        filename=filename,
        content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )


# ============ 单条报告 Word 导出（A5：详情页按条导出） ============

class _StepsTableParser(HTMLParser):
    """提取报告 HTML 的执行步骤表 + base64 截图（BUG-021：截图进 Word）。

    生成器结构固定：步骤行 <tr><td>×5</tr>（第 5 列截图：img data-URI 或 '-'）；
    底部截图记录区 <div class="screenshots-section"> 内 label 在 <strong>、img 随后。
    仅收 data-URI 内嵌图——相对路径引用的是客户端本地文件，服务端不可达。
    """

    MAX_IMAGES = 30  # 单份 Word 嵌图上限（防 docx 体积爆炸）

    def __init__(self):
        super().__init__()
        self.rows = []           # [([4 文本列], [png_bytes...])]
        self.section_shots = []  # [(label, png_bytes)]
        self.image_count = 0
        self.truncated = False
        self._in_td = False
        self._cell = ''
        self._row = []
        self._row_imgs = []
        self._in_section = False
        self._section_depth = 0
        self._in_strong = False
        self._section_label = ''

    def _take_b64(self, attrs):
        """img 标签提取 data-URI 载荷；超限/非内嵌/解码失败返回 None。"""
        if self.image_count >= self.MAX_IMAGES:
            self.truncated = True
            return None
        src = dict(attrs).get('src', '')
        if not src.startswith('data:image/'):
            return None
        try:
            data = base64.b64decode(src.split(';base64,', 1)[1], validate=True)
        except (IndexError, ValueError):
            return None
        self.image_count += 1
        return data

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self._row = []
            self._row_imgs = []
        elif tag == 'td':
            self._in_td = True
            self._cell = ''
        elif tag == 'img':
            data = self._take_b64(attrs)
            if data is not None:
                if self._in_td:
                    self._row_imgs.append(data)
                elif self._in_section:
                    self.section_shots.append((self._section_label.strip(), data))
                    self._section_label = ''
        elif tag == 'div':
            classes = dict(attrs).get('class', '')
            if 'screenshots-section' in classes:
                self._in_section = True
                self._section_depth = 1
            elif self._in_section:
                self._section_depth += 1
        elif tag == 'strong' and self._in_section:
            self._in_strong = True
            self._section_label = ''

    def handle_endtag(self, tag):
        if tag == 'td' and self._in_td:
            self._in_td = False
            self._row.append(self._cell.strip())
        elif tag == 'tr':
            # ≥4 列即收（步骤表第 5 列为截图）
            if len(self._row) >= 4:
                self.rows.append((self._row[:4], self._row_imgs))
            self._row = []
            self._row_imgs = []
        elif tag == 'strong':
            self._in_strong = False
        elif tag == 'div' and self._in_section:
            self._section_depth -= 1
            if self._section_depth <= 0:
                self._in_section = False

    def handle_data(self, data):
        if self._in_td:
            self._cell += data
        elif self._in_strong:
            self._section_label += data


@api_view(['GET'])
def export_report_word(request, report_id):
    """导出单条报告的 Word 版测试报告（标题 + 元信息 + 执行步骤表），.docx 附件返回。"""
    report = get_object_or_404(TestReport.objects.select_related('case', 'project'), id=report_id)
    if not project_request_allowed(request, report.project):
        return Response(api_response(code=403, message='无权限导出'),
                        status=status.HTTP_403_FORBIDDEN)
    if not report.html_path:
        return Response(api_response(code=400, message='该报告无 HTML 内容，无法导出'),
                        status=status.HTTP_400_BAD_REQUEST)
    # 与 report_html 同口径：resolve 后必须落在 REPORT_ROOT 内
    #（Path 拼接遇绝对路径会丢弃左操作数，html_path 可被客户端注入，防任意文件读）
    report_root = Path(settings.REPORT_ROOT).resolve()
    html_file = (report_root / report.html_path).resolve()
    if not html_file.is_relative_to(report_root):
        logger.warning(f'Word 导出路径越界访问被拒绝: report_id={report_id}, html_path={report.html_path}')
        return Response(api_response(code=400, message='报告 HTML 文件不存在'),
                        status=status.HTTP_400_BAD_REQUEST)
    if not html_file.exists():
        return Response(api_response(code=400, message='报告 HTML 文件不存在'),
                        status=status.HTTP_400_BAD_REQUEST)

    parser = _StepsTableParser()
    parser.feed(html_file.read_text(encoding='utf-8', errors='ignore'))

    # US-METRICS-03：操作列统一由 step_labels 组装（与时间线/HTML 同口径）；
    # steps.jsonl 缺失或行数不齐时该行保留 HTML 原文（老报告不报错）
    from apps.ui_auto.services.execution_steps import read_run_steps
    from apps.ui_auto.services.report_labels import enrich_steps
    labeled_steps = enrich_steps(report.project_id, read_run_steps(report_id))
    if labeled_steps:
        rows = []
        for index, (texts, imgs) in enumerate(parser.rows):
            cells = list(texts)
            if index < len(labeled_steps) and len(cells) >= 2:
                cells[1] = labeled_steps[index].get('action_label') or cells[1]
            rows.append((cells, imgs))
        parser.rows = rows

    case_name = report.case.name if report.case else f'用例#{report.case_id}'
    document = Document()
    title = document.add_heading(f'{case_name} 测试报告', 0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    meta = document.add_table(rows=0, cols=2)
    meta.style = 'Table Grid'
    fmt = lambda dt: dt.strftime('%Y-%m-%d %H:%M:%S') if dt else '-'
    for k, v in [
        ('执行环境', report.host or '-'),
        ('执行结果', STATUS_TEXT_MAP.get(report.status, report.status)),
        ('总计', report.total), ('通过', report.passed), ('失败', report.failed),
        ('开始时间', fmt(report.started_at)), ('结束时间', fmt(report.finished_at)),
    ]:
        cells = meta.add_row().cells
        cells[0].text = k
        cells[1].text = str(v)

    document.add_heading('执行步骤', level=1)
    table = document.add_table(rows=1, cols=5)
    table.style = 'Table Grid'
    for i, text in enumerate(['时间', '操作', '目标', '结果', '截图']):
        table.rows[0].cells[i].text = text
    for texts, imgs in parser.rows:
        cells = table.add_row().cells
        for i, val in enumerate(texts):
            cells[i].text = val
        for img in imgs:  # 步骤截图（base64 内嵌图，BUG-021）
            cells[4].paragraphs[0].add_run().add_picture(BytesIO(img), width=Cm(5.5))

    # 截图记录区（失败/手动截图，大图呈现）
    if parser.section_shots:
        document.add_heading('截图记录', level=1)
        for label, img in parser.section_shots:
            if label:
                document.add_paragraph(label)
            document.add_picture(BytesIO(img), width=Cm(12))
    if parser.truncated:
        document.add_paragraph(f'（截图超出 {parser.MAX_IMAGES} 张上限，更多截图见平台 HTML 报告）')

    buffer = BytesIO()
    document.save(buffer)
    buffer.seek(0)
    filename = f'report_{report.id}_{case_name}.docx'
    logger.info(f'Word 单条导出: report_id={report.id}, 步骤行数={len(parser.rows)}, '
                f'操作人={request.user.username}')
    return FileResponse(
        buffer,
        as_attachment=True,
        filename=filename,
        content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )


# ===================== 监控调度 API（P4-J1） =====================
# 说明：web 进程只写 DB（monitor_enabled/interval 等），调度任务的增删由
# run_scheduler 独立进程每 30s 对账生效（最长 30s 延迟）。web 进程不直接操作
# scheduler 实例——那是另一个进程的对象，操作无意义。

HEARTBEAT_FRESH_SECONDS = 120  # 心跳新鲜度阈值：超过视为调度器离线


@api_view(['POST'])
def monitor_toggle(request, project_id):
    """启停项目监控。请求体: {"action": "start"|"stop"}（对账生效，≤30s）。"""
    project = get_object_or_404(Project, id=project_id)
    if not project_request_allowed(request, project):
        return Response(api_response(code=403, message='无权限操作'),
                        status=status.HTTP_403_FORBIDDEN)

    action = request.data.get('action')
    if action not in ('start', 'stop'):
        return Response(api_response(code=400, message='action 参数必须为 start 或 stop'),
                        status=status.HTTP_400_BAD_REQUEST)

    config, _ = ProjectConfig.objects.get_or_create(project=project)
    config.monitor_enabled = (action == 'start')
    config.save(update_fields=['monitor_enabled', 'updated_at'])
    logger.info(f'监控{"开启" if config.monitor_enabled else "关闭"}: '
                f'project_id={project_id}, 操作人={request.user.username}（待调度器对账生效）')
    return Response(api_response(
        message=f'监控已{"开启" if config.monitor_enabled else "关闭"}（调度器对账后生效，最长 30 秒）',
        data={'monitor_enabled': config.monitor_enabled}))


@api_view(['GET'])
def monitor_status(request, project_id):
    """查询监控状态 + 调度器心跳存活状态。"""
    project = get_object_or_404(Project, id=project_id)
    if not project_request_allowed(request, project):
        return Response(api_response(code=403, message='无权限查看'),
                        status=status.HTTP_403_FORBIDDEN)

    config, _ = ProjectConfig.objects.get_or_create(project=project)
    from apps.ui_auto.scheduler import get_heartbeat  # 局部导入，避免模块级依赖调度器
    heartbeat = get_heartbeat()
    alive = bool(heartbeat) and (timezone.now() - heartbeat).total_seconds() < HEARTBEAT_FRESH_SECONDS
    return Response(api_response(data={
        'monitor_enabled': config.monitor_enabled,
        'interval_minutes': config.monitor_interval_minutes,
        'scheduler_alive': alive,
        'last_heartbeat': heartbeat.isoformat() if heartbeat else None,
    }))


@api_view(['PUT'])
def monitor_config(request, project_id):
    """更新监控配置（interval_minutes 正整数 / monitor_email / monitor_host）。"""
    project = get_object_or_404(Project, id=project_id)
    if not project_request_allowed(request, project):
        return Response(api_response(code=403, message='无权限操作'),
                        status=status.HTTP_403_FORBIDDEN)

    config, _ = ProjectConfig.objects.get_or_create(project=project)
    update_fields = ['updated_at']

    interval = request.data.get('interval_minutes')
    if interval is not None:
        try:
            interval = int(interval)
        except (TypeError, ValueError):
            return Response(api_response(code=400, message='interval_minutes 必须为整数'),
                            status=status.HTTP_400_BAD_REQUEST)
        if interval < 1:
            return Response(api_response(code=400, message='interval_minutes 必须为正整数'),
                            status=status.HTTP_400_BAD_REQUEST)
        config.monitor_interval_minutes = interval
        update_fields.append('monitor_interval_minutes')

    email = request.data.get('monitor_email')
    if email is not None:
        config.monitor_email = str(email).strip()
        update_fields.append('monitor_email')

    host = request.data.get('monitor_host')
    if host is not None:
        config.monitor_host = str(host).strip()
        update_fields.append('monitor_host')

    config.save(update_fields=update_fields)
    logger.info(f'监控配置更新: project_id={project_id}, interval={config.monitor_interval_minutes}, '
                f'操作人={request.user.username}')
    return Response(api_response(message='配置已更新', data={
        'monitor_enabled': config.monitor_enabled,
        'interval_minutes': config.monitor_interval_minutes,
        'monitor_email': config.monitor_email,
        'monitor_host': config.monitor_host,
    }))


# ===================== 客户端下载（P4-K1） =====================

# 打包排除项（开发残留，不进客户端发布包）
# .step_labels_cache.json：运行期步骤文案缓存（映射端点快照，随版本失效），必须排除——
# 否则带着旧词条打包，新客户端一开局就被缓存钉死（US-METRICS-03）
CLIENT_PACKAGE_EXCLUDES = ('__pycache__', '.pytest_cache', '.pyc', 'reports',
                           '.step_labels_cache.json')  # reports/ 为本地运行残留输出目录（运行时自建），不下发


def _is_excluded(path: Path) -> bool:
    return any(part in CLIENT_PACKAGE_EXCLUDES for part in path.parts) or path.suffix == '.pyc'


@api_view(['GET'])
def download_client(request, project_id):
    """下载客户端 zip：client_runtime 模板打包 + 注入真实 client_config.json。

    配置键遵循 tools.py 的读取契约（server/token/case_id/host/retry，CLI > config）；
    Token 滚动签发（同项目同子系统旧 Token 吊销）；BytesIO 内存打包（模板仅几百 KB，
    避免 FileResponse 惰性读取与临时目录生命周期的冲突）。
    """
    project = get_object_or_404(Project, id=project_id)
    from apps.core.accounts import manages_project
    from apps.test_mgmt.project_policy import project_policy

    if not manages_project(request.user, project) or any(project_policy(project)):
        return Response(api_response(code=403, message='无权限下载'),
                        status=status.HTTP_403_FORBIDDEN)

    template_dir = Path(settings.BASE_DIR) / 'client_runtime'
    if not template_dir.exists():
        logger.error(f'客户端模板目录不存在: {template_dir}')
        return Response(api_response(code=500, message='客户端模板目录不存在'),
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    # 滚动签发新 Token（旧 Token 吊销）；库中只存哈希，明文仅本次可得
    try:
        from apps.core.token_service import generate_token
        raw_token = generate_token(project.id, subsystem='ui', created_by=request.user)

        config, _ = ProjectConfig.objects.get_or_create(project=project)
        config_data = {
            'server': settings.PLATFORM_BASE_URL,
            'token': raw_token,
            'case_id': 0,  # 通用客户端不绑定用例，执行时由平台参数下发
            'host': config.monitor_host,
            'retry': 1,
            'screenshot_mode': 'failure',  # 截图模式文档化键；改 all 每步截图 / off 关闭
        }

        buf = BytesIO()
        file_count = 0
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
            for file_path in sorted(template_dir.rglob('*')):
                if not file_path.is_file() or _is_excluded(file_path):
                    continue
                arcname = file_path.relative_to(template_dir)
                if arcname.name == 'client_config.json' and arcname.parent == Path('.'):
                    zf.writestr('client_config.json',
                                json.dumps(config_data, indent=2, ensure_ascii=False))
                else:
                    zf.write(file_path, arcname)
                file_count += 1
    except Exception:
        # 文件锁/权限/DB 等异常兜底：不暴露堆栈，返回友好 500
        logger.exception(f'客户端打包异常: project_id={project_id}, 操作人={request.user.username}')
        return Response(api_response(code=500, message='客户端打包失败，请稍后重试'),
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    logger.info(f'客户端下载: project_id={project_id}, 操作人={request.user.username}, '
                f'打包文件数={file_count}')
    response = HttpResponse(buf.getvalue(), content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="client_{project.id}.zip"'
    return response


# ===================== 失败修复闭环（US-SUITE-03 B：元素修复） =====================


@api_view(['GET'])
def element_impact(request, element_id):
    """元素影响面（US-SUITE-03）：引用它的用例/步骤分组 + 落盘脚本引用用例名。"""
    try:
        element = Element.objects.select_related('project').get(id=element_id)
    except Element.DoesNotExist:
        return Response(api_response(code=404, message='元素不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, element.project):
        return Response(api_response(code=403, message='无权访问该项目'),
                        status=status.HTTP_403_FORBIDDEN)

    from apps.ui_auto.services.element_repair import build_impact  # 延迟 import：服务层反查本模块

    return Response(api_response(data=build_impact(element)))


def _report_hosts(element, run_id):
    """实时候选白名单补充：本报告的执行环境地址（项目环境配置之外的合法来源）。"""
    if not run_id:
        return []
    return list(
        TestReport.objects.filter(id=run_id, project_id=element.project_id)
        .exclude(host='').values_list('host', flat=True)[:1])


@api_view(['GET'])
def element_heal_candidates(request, element_id):
    """元素修复候选（US-SUITE-03）：trace 优先、live 兜底，附新旧截图对。

    查询参数：run_id（可选，优先读该 run 的自愈留痕）/ url（可选，实时候选页面地址）。
    地址不在项目环境白名单 → 400（服务层收敛为 source='none'/reason='not_allowed'）。
    """
    try:
        element = Element.objects.select_related('project').get(id=element_id)
    except Element.DoesNotExist:
        return Response(api_response(code=404, message='元素不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, element.project):
        return Response(api_response(code=403, message='无权访问该项目'),
                        status=status.HTTP_403_FORBIDDEN)

    from apps.ui_auto.services.element_repair import build_candidates

    try:
        run_id = int(request.query_params.get('run_id') or 0) or None
    except (TypeError, ValueError):
        run_id = None  # 非法 run_id 按未指定处理（读端点容错，不 500）
    data = build_candidates(element, run_id=run_id,
                            url=(request.query_params.get('url') or '').strip(),
                            user=request.user,
                            extra_allowed=_report_hosts(element, run_id))
    if data.get('source') == 'none' and data.get('reason') == 'not_allowed':
        return Response(api_response(code=400, message='目标地址不在项目环境配置内，无法实时采集候选'),
                        status=status.HTTP_400_BAD_REQUEST)
    return Response(api_response(data=data))


@api_view(['POST'])
@_map_locator_duplicate
def element_update_locator(request, element_id):
    """元素一键改库（US-SUITE-03）：版本乐观锁 + 审计 + 影响步骤数。

    请求体: {method, value, elem_index?, locators?, expected_version, run_id?}
    版本不一致 → 409 并回传库中最新定位快照，供弹窗提示刷新对比。
    """
    try:
        element = Element.objects.select_related('project').get(id=element_id)
    except Element.DoesNotExist:
        return Response(api_response(code=404, message='元素不存在'),
                        status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, element.project):
        return Response(api_response(code=403, message='无权修改此元素'),
                        status=status.HTTP_403_FORBIDDEN)
    if element.merged_into_id is not None:
        return Response(api_response(
            code=409, message='退役元素不可改库',
            data={'reason': 'element_retired'}), status=status.HTTP_409_CONFLICT)

    data = request.data
    method = data.get('method')
    value = data.get('value')
    if not method or not value:
        return Response(api_response(code=400, message='method 和 value 必填'),
                        status=status.HTTP_400_BAD_REQUEST)
    locators = data.get('locators')
    if locators is not None and not isinstance(locators, list):
        return Response(api_response(code=400, message='locators 必须是定位候选列表'),
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        elem_index = int(data.get('elem_index') or 0)
        expected_version = data.get('expected_version')
        expected_version = None if expected_version in (None, '') else int(expected_version)
        run_id = data.get('run_id')
        run_id = None if run_id in (None, '') else int(run_id)
    except (TypeError, ValueError):
        return Response(api_response(
            code=400, message='elem_index / expected_version / run_id 必须为整数'),
            status=status.HTTP_400_BAD_REQUEST)

    from apps.ui_auto.services.element_repair import LocatorConflict, apply_locator

    try:
        result = apply_locator(element, method=method, value=value, elem_index=elem_index,
                               locators=locators, expected_version=expected_version,
                               user=request.user, run_id=run_id)
    except LocatorConflict as conflict:
        latest = conflict.element
        return Response(api_response(
            code=409, message='元素定位已被其他操作更新，请刷新后重试',
            data={'conflict': True, 'reason': 'locator_version_conflict', 'element': {
                'id': latest.id,
                'name': latest.name,
                'method': latest.method,
                'value': latest.value,
                'elem_index': latest.elem_index,
                'locators': latest.locators or [],
                'locators_version': latest.locators_version,
            }}), status=status.HTTP_409_CONFLICT)

    message = ('已是最新定位，无需更新' if result['same']
               else f'元素定位已更新，影响 {result["affected_steps"]} 个步骤')
    return Response(api_response(message=message, data=result))


# ===================== 项目概览指标（US-NAV-01 B1：导航栈概览页） =====================


def project_overview_view(request, project_id):
    """项目概览：单项目聚合摊平（聚合内核 nav_overview 供 B2 多项目复用）。

    原生 Django 视图：鉴权 → 方法判定 → 对象查询/权限，错误分支统一走 api_response
    信封（与 core.project_meta 同口径，不再出现 DRF 的 detail 响应）。
    """
    if not request.user.is_authenticated:
        return JsonResponse(api_response(code=403, message='未认证'), status=403)
    if request.method != 'GET':
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)
    try:
        project, can_read = project_and_access(request.user, project_id)
    except Project.DoesNotExist:
        return JsonResponse(api_response(code=404, message='项目不存在'), status=404)
    if not can_read:
        return JsonResponse(api_response(code=403, message='无权访问该项目'), status=403)
    overview = aggregate_overview([project.id])
    payload = {
        'as_of': overview['as_of'],
        'timezone': overview['timezone'],
        'window': overview['window'],
    }
    payload.update(overview['projects'][project.id])
    return JsonResponse(api_response(data=payload))


# ===================== 全局概览 / 最近执行（US-NAV-02 B2：大屏工作台） =====================


def global_overview_view(request):
    """全局概览（API-1）：可访问项目集合 KPI + 逐项 trend；聚合异常降级 partial。

    契约：指标异常不抛 5xx——回 200 + partial:true + 空 projects，KPI 仅保留项目数。
    """
    if not request.user.is_authenticated:
        return JsonResponse(api_response(code=403, message='未认证'), status=403)
    if request.method != 'GET':
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)
    project_ids = accessible_project_ids(request.user)
    try:
        payload = aggregate_collection(
            project_ids, keyword=request.GET.get('keyword', '').strip())
    except Exception:  # 聚合/DB 异常统一降级，不把大屏首屏打成 5xx
        logger.exception('全局概览聚合失败')
        payload = {
            'partial': True,
            'kpi': {
                'project_count': len(project_ids), 'pass_count': 0, 'total_count': 0,
                'failing_projects': 0, 'today_activity_count': 0,
            },
            'projects': [],
        }
    return JsonResponse(api_response(data=payload))


def recent_runs_view(request):
    """最近执行（API-2）：当前用户三源混排时间线（url 由服务层生成）。"""
    if not request.user.is_authenticated:
        return JsonResponse(api_response(code=403, message='未认证'), status=403)
    if request.method != 'GET':
        return JsonResponse(api_response(code=405, message='Method Not Allowed'), status=405)
    return JsonResponse(api_response(data=recent_runs(request.user)))
