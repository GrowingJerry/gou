"""测试集端点（US-SUITE-01 A-1~A-8）：CRUD + 用例成员 + 集运行/聚合。

口径：项目成员鉴权与既有用例 API 同族（user_can_access_project，不存在 404/无权限 403）；
统一 api_response；列表用 Count('members') + 最近一轮 SuiteRun 的 Subquery 注解消除 N+1；
运行/环境/登录态解析全部委托 suite_service（视图只做参数与权限，不重复业务规则）。
"""
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Q, Subquery
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import project_request_allowed
from apps.core.utils.response import api_response
from apps.ui_auto.models import SuiteCase, SuiteRun, TestCase, TestSuite
from apps.ui_auto.recorder_views import _get_project_or_err
from apps.ui_auto.serializers import (
    SuiteDetailSerializer, SuiteRunSerializer, SuiteSerializer, success_duration_map,
)
from apps.ui_auto.services.suite_service import (
    SuiteRunConflict, member_cases, start_suite_run,
)
from apps.ui_auto.services.suite_guard import blocking_payload, find_blocking_plans
from apps.ui_auto.services.suite_report import attach_diffs, build_suite_report
from apps.ui_auto.views import _safe_page_params

DUPLICATE_NAME_MESSAGE = '同名测试集已存在'


def _suite_queryset():
    """测试集基础查询：成员数 + 最近一轮运行（status/id/started_at）注解，列表零 N+1。"""
    latest = SuiteRun.objects.filter(suite=OuterRef('pk')).order_by('-run_no')
    return (
        TestSuite.objects
        .select_related('project', 'auth_profile')
        .annotate(
            # 与运行口径对齐：临时用例不计入用例数（API 本就不允许加入，双保险）
            case_count=Count('members', filter=Q(members__case__is_temp=False)),
            last_run_status=Subquery(latest.values('status')[:1]),
            last_run_id=Subquery(latest.values('id')[:1]),
            last_run_at=Subquery(latest.values('started_at')[:1]),
            # 全 blocked 与「全部失败」文案区分（P3-5）需要计数
            last_run_pass=Subquery(latest.values('pass_count')[:1]),
            last_run_fail=Subquery(latest.values('fail_count')[:1]),
            last_run_blocked=Subquery(latest.values('blocked_count')[:1]),
        )
    )


def _suite_or_err(request, suite_id, queryset=None):
    """按 id 取测试集并做项目成员鉴权（与用例 API 同口径）。"""
    try:
        suite = (queryset or TestSuite.objects.select_related('project')).get(id=suite_id)
    except TestSuite.DoesNotExist:
        return None, Response(api_response(code=404, message='测试集不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, suite.project):
        return None, Response(api_response(code=403, message='无权访问该测试集'),
                              status=status.HTTP_403_FORBIDDEN)
    return suite, None


def _validation_error_response(errors):
    """serializer.errors → 400：message 取首条可读文案，完整错误细节随 data 返回。"""
    for value in errors.values():
        message = value[0] if isinstance(value, (list, tuple)) and value else value
        return Response(api_response(code=400, message=str(message), data=errors),
                        status=status.HTTP_400_BAD_REQUEST)
    return Response(api_response(code=400, message='参数错误'),
                    status=status.HTTP_400_BAD_REQUEST)


def _service_error_response(exc):
    """服务层 ValidationError（环境/空集等）→ 400，多条消息用分号合并。"""
    messages = getattr(exc, 'messages', None) or [str(exc)]
    return Response(api_response(code=400, message='；'.join(str(m) for m in messages)),
                    status=status.HTTP_400_BAD_REQUEST)


def _normalize_case_ids(raw):
    """case_ids 归一化：必须为 id 列表（bool 非法），去重保序；非法返回 None。"""
    if not isinstance(raw, list):
        return None
    case_ids = []
    for case_id in raw:
        if isinstance(case_id, bool):
            return None
        try:
            case_id = int(case_id)
        except (TypeError, ValueError):
            return None
        if case_id not in case_ids:
            case_ids.append(case_id)
    return case_ids


class SuiteListCreateView(APIView):
    """A-1/A-2：项目下测试集列表（分页）/ 新建。"""

    def get(self, request, project_id):
        project, err = _get_project_or_err(request, project_id)
        if err:
            return err
        qs = _suite_queryset().filter(project=project).order_by('-id')
        # 计划添加阶段弹窗的远程搜索/目的标签过滤（US-PLAN-01 P-4）
        keyword = (request.query_params.get('keyword') or '').strip()
        if keyword:
            qs = qs.filter(name__icontains=keyword)
        purpose_tag = (request.query_params.get('purpose_tag') or '').strip()
        if purpose_tag in dict(TestSuite.PURPOSE_CHOICES):
            qs = qs.filter(purpose_tag=purpose_tag)
        page, page_size = _safe_page_params(request)
        total = qs.count()
        rows = qs[(page - 1) * page_size: page * page_size]
        return Response(api_response(data={
            'results': SuiteSerializer(rows, many=True).data,
            'total': total,
        }))

    def post(self, request, project_id):
        project, err = _get_project_or_err(request, project_id)
        if err:
            return err
        serializer = SuiteSerializer(data=request.data, context={'project_id': project.id})
        if not serializer.is_valid():
            return _validation_error_response(serializer.errors)
        try:
            with transaction.atomic():
                suite = TestSuite.objects.create(
                    project=project, created_by=request.user, **serializer.validated_data)
        except IntegrityError:
            # 并发同名：唯一约束兜底（与前置 validate_name 同文案）
            return Response(api_response(code=400, message=DUPLICATE_NAME_MESSAGE),
                            status=status.HTTP_400_BAD_REQUEST)
        return Response(api_response(message='创建成功', data=SuiteSerializer(suite).data),
                        status=status.HTTP_201_CREATED)


class SuiteDetailView(APIView):
    """A-3：详情（含成员用例）/ 编辑 / 删除。

    删除保护（US-SUITE-03 BR-4）：被 active/draft 计划引用时 409 + 计划清单；
    Plan 表未落地前 guard 恒放行（R-3 接口预留）。
    """

    def get(self, request, suite_id):
        suite, err = _suite_or_err(request, suite_id, _suite_queryset())
        if err:
            return err
        cases = member_cases(suite)  # 一次取回有效成员用例，序列化不逐行查询
        return Response(api_response(data=SuiteDetailSerializer(
            suite, context={'member_cases': cases}).data))

    def patch(self, request, suite_id):
        suite, err = _suite_or_err(request, suite_id, _suite_queryset())
        if err:
            return err
        serializer = SuiteSerializer(suite, data=request.data, partial=True,
                                     context={'project_id': suite.project_id})
        if not serializer.is_valid():
            return _validation_error_response(serializer.errors)
        try:
            with transaction.atomic():
                serializer.save()
        except IntegrityError:
            return Response(api_response(code=400, message=DUPLICATE_NAME_MESSAGE),
                            status=status.HTTP_400_BAD_REQUEST)
        return Response(api_response(message='保存成功', data=serializer.data))

    def delete(self, request, suite_id):
        suite, err = _suite_or_err(request, suite_id)
        if err:
            return err
        # US-SUITE-03 BR-4：归档感知阻断（active/draft 计划引用 → 409 + 清单）；
        # archived/无引用放行。SuiteRun 级联删，TestReport.suite_run 置 NULL（历史报告保留）
        blocking = find_blocking_plans(suite.id)
        if blocking:
            return Response(api_response(
                code=409,
                message='该测试集被进行中的计划引用，请先归档关联计划',
                data=blocking_payload(suite.id, blocking),
            ), status=status.HTTP_409_CONFLICT)
        suite.delete()
        return Response(api_response(message='删除成功'))


class SuiteCasesView(APIView):
    """A-4：批量添加成员（重复加入幂等跳过，返回 {added, skipped}）。"""

    def post(self, request, suite_id):
        suite, err = _suite_or_err(request, suite_id)
        if err:
            return err
        raw_case_ids = request.data.get('case_ids') if hasattr(request.data, 'get') else None
        case_ids = _normalize_case_ids(raw_case_ids)
        if not case_ids:
            return Response(api_response(code=400, message='请选择要添加的用例'),
                            status=status.HTTP_400_BAD_REQUEST)

        case_map = {c.id: c for c in TestCase.objects.filter(id__in=case_ids)}
        for case_id in case_ids:
            case = case_map.get(case_id)
            if case is None or case.project_id != suite.project_id:
                return Response(
                    api_response(code=400, message=f'用例 {case_id} 不存在或不属于本项目'),
                    status=status.HTTP_400_BAD_REQUEST)
            if case.is_temp:
                # US-VERIFY-01 BR-8：试跑临时用例对用户不可见，不进测试集
                return Response(api_response(code=400, message='试跑临时用例不能加入测试集'),
                                status=status.HTTP_400_BAD_REQUEST)

        existing = set(SuiteCase.objects.filter(
            suite=suite, case_id__in=case_ids).values_list('case_id', flat=True))
        created = [SuiteCase(suite=suite, case_id=case_id, created_by=request.user)
                   for case_id in case_ids if case_id not in existing]
        if created:
            with transaction.atomic():
                SuiteCase.objects.bulk_create(created, ignore_conflicts=True)
        return Response(api_response(message='已添加', data={
            'added': len(created), 'skipped': len(case_ids) - len(created),
        }))


class SuiteCaseDetailView(APIView):
    """A-5：移除成员（不影响历史 SuiteRun）。"""

    def delete(self, request, suite_id, case_id):
        suite, err = _suite_or_err(request, suite_id)
        if err:
            return err
        deleted, _ = SuiteCase.objects.filter(suite=suite, case_id=case_id).delete()
        if not deleted:
            return Response(api_response(code=404, message='用例不在该测试集中'),
                            status=status.HTTP_404_NOT_FOUND)
        return Response(api_response(message='已移除'))


class SuiteRunCreateView(APIView):
    """A-6：发起集运行 → 202 {suite_run_id, run_ids, run_no, total}；空集/环境非法 400。"""

    def post(self, request, suite_id):
        suite, err = _suite_or_err(request, suite_id)
        if err:
            return err
        host = request.data.get('host') if hasattr(request.data, 'get') else None
        if host is not None and not isinstance(host, str):
            host = str(host)  # 非字符串入参走同一条 host 校验（400），不在服务层抛 500
        try:
            suite_run, run_ids = start_suite_run(suite, user=request.user, host=host)
        except ValidationError as exc:
            return _service_error_response(exc)
        except SuiteRunConflict as exc:
            return Response(api_response(code=409, message=str(exc)),
                            status=status.HTTP_409_CONFLICT)
        return Response(api_response(message='任务已提交', data={
            'suite_run_id': suite_run.id,
            'run_ids': run_ids,
            'run_no': suite_run.run_no,
            'total': suite_run.total,
        }), status=status.HTTP_202_ACCEPTED)


class SuiteEstimateView(APIView):
    """A-9：运行前耗时预估（AC3「X 条用例 + 预计耗时」）。

    口径：对集内每个用例取最近一次成功报告的执行耗时（毫秒）累加，不含并发折算；
    无任何历史时不编造数值（estimated_seconds=null），sampled 表示有历史样本的用例数。
    """

    def get(self, request, suite_id):
        suite, err = _suite_or_err(request, suite_id)
        if err:
            return err
        cases = member_cases(suite)
        duration_map = success_duration_map([c.id for c in cases])
        total_ms = sum(duration_map.get(c.id, 0) for c in cases)
        return Response(api_response(data={
            'total': len(cases),
            'sampled': len(duration_map),
            'estimated_seconds': round(total_ms / 1000) if total_ms else None,
        }))


class SuiteRunListView(APIView):
    """A-7：运行历史（分页，最新轮次在前）；行挂相邻轮次 diff（US-SUITE-02）。

    US-GUIDE-01 C-3/C-4：支持 `created_by=me|<id>` 与 `status=a,b` 过滤，
    供引导区步骤③④以最小负载探测存在性（只加查询参数，不新增端点）。
    """

    def get(self, request, suite_id):
        suite, err = _suite_or_err(request, suite_id)
        if err:
            return err
        qs = SuiteRun.objects.filter(suite=suite)
        created_by = request.query_params.get('created_by')
        if created_by == 'me':
            qs = qs.filter(created_by=request.user)
        elif created_by:
            try:
                qs = qs.filter(created_by_id=int(created_by))
            except (TypeError, ValueError):
                return Response(api_response(code=400, message='created_by 不合法'),
                                status=status.HTTP_400_BAD_REQUEST)
        status_filter = request.query_params.get('status')
        if status_filter:
            statuses = [s for s in status_filter.split(',') if s]
            valid = {choice[0] for choice in SuiteRun.STATUS_CHOICES}
            if not statuses or not set(statuses) <= valid:
                return Response(api_response(code=400, message='status 不合法'),
                                status=status.HTTP_400_BAD_REQUEST)
            qs = qs.filter(status__in=statuses)
        qs = qs.order_by('-run_no')
        page, page_size = _safe_page_params(request)
        total = qs.count()
        rows = list(qs[(page - 1) * page_size: page * page_size])
        attach_diffs(suite, rows)
        return Response(api_response(data={
            'results': SuiteRunSerializer(rows, many=True).data,
            'total': total,
        }))


class SuiteRunReportView(APIView):
    """US-SUITE-02 A-1：SuiteReport 聚合（头部 + 用例矩阵分页 + 失败聚合全集）。

    running/queued 时返回部分聚合并带 incomplete=true（前端提示「执行中，暂不完整」）。
    """

    def get(self, request, suite_run_id):
        try:
            suite_run = (SuiteRun.objects
                         .select_related('suite', 'suite__project', 'created_by')
                         .get(id=suite_run_id))
        except SuiteRun.DoesNotExist:
            return Response(api_response(code=404, message='运行记录不存在'),
                            status=status.HTTP_404_NOT_FOUND)
        if not project_request_allowed(request, suite_run.suite.project):
            return Response(api_response(code=403, message='无权访问该运行记录'),
                            status=status.HTTP_403_FORBIDDEN)
        page, page_size = _safe_page_params(request)
        return Response(api_response(
            data=build_suite_report(suite_run, page=page, page_size=page_size)))


class SuiteRunDetailView(APIView):
    """A-8：集运行聚合详情（running 态前端轮询）。"""

    def get(self, request, suite_run_id):
        try:
            suite_run = (SuiteRun.objects.select_related('suite', 'suite__project')
                         .get(id=suite_run_id))
        except SuiteRun.DoesNotExist:
            return Response(api_response(code=404, message='运行记录不存在'),
                            status=status.HTTP_404_NOT_FOUND)
        if not project_request_allowed(request, suite_run.suite.project):
            return Response(api_response(code=403, message='无权访问该运行记录'),
                            status=status.HTTP_403_FORBIDDEN)
        return Response(api_response(data=SuiteRunSerializer(suite_run).data))
