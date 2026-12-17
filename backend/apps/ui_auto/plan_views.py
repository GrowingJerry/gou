"""计划端点（US-PLAN-01/02/03）：计划 CRUD + 单向状态机 + 阶段编排 + 计划运行闭环。

口径：项目成员鉴权与测试集/用例 API 同族（不存在 404 / 无权限 403）；统一
api_response；列表用 Count('stages') + 最近一轮 PlanRun 的 Subquery 注解消除 N+1。
状态机（draft→active→archived）与阶段编排规则收敛在本文件：active 编排只读，
修改走 duplicate 复制为新草稿（BR-1）；阶段重排两阶段写序避开 (plan, stage_no)
唯一约束。PlanRun 写在 US-PLAN-02（启动/进度/继续）与 US-PLAN-03（重跑失败项/
带条件继续/终止/验收报告/导出），推进逻辑在 services/plan_service.py，报告与导出在
services/plan_report.py，本文件只做鉴权与响应口径。
"""
import logging

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, OuterRef, Subquery
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.accounts import is_supervisor
from apps.core.permissions import project_request_allowed
from apps.core.utils.response import api_response
from apps.ui_auto.models import PlanRun, PlanStage, TestPlan, TestSuite
from apps.ui_auto.recorder_views import _get_project_or_err
from apps.ui_auto.serializers import (
    PlanDetailSerializer, PlanRunSerializer, PlanSerializer, PlanStageSerializer,
)
from apps.ui_auto.services.plan_report import build_plan_report, export_docx, export_pdf
from apps.ui_auto.services.plan_service import (
    PlanRunConflict, PlanRunStateError, abort_plan_run, build_plan_run_payload,
    continue_conditional, continue_plan_run, retry_failed_stage, start_plan_run,
)
from apps.ui_auto.suite_views import (
    _normalize_case_ids, _service_error_response, _validation_error_response,
)
from apps.ui_auto.views import _safe_page_params

logger = logging.getLogger(__name__)

DUPLICATE_NAME_MESSAGE = '同名计划已存在'
PLAN_NOT_EDITABLE_MESSAGE = '进行中/已归档计划不可编辑，请复制为新草稿'
ARCHIVED_NOT_ACTIVATABLE_MESSAGE = '已归档计划不可激活，请复制为新草稿'
STAGE_IDS_CONFLICT_MESSAGE = '阶段列表已变化，请刷新后重试'
RUNNING_PLAN_MESSAGE = '有进行中的计划运行，请先终止或等待结束'
DRAFT_NOT_ARCHIVABLE_MESSAGE = '草稿计划不可归档，请先激活'
ACTIVE_NOT_DELETABLE_MESSAGE = '进行中计划不可删除，请先归档'
# 归档前必须等运行收口的 PlanRun 状态（paused 同样占位，避免归档后无法续跑）
RUNNING_STATUSES = ('running', 'paused')
COPY_SUFFIX = ' 副本'
NAME_MAX_LENGTH = 100


def _plan_queryset():
    """计划基础查询：阶段数 + 最近一轮 PlanRun（status/id/started_at/current_stage_no）。"""
    latest = PlanRun.objects.filter(plan=OuterRef('pk')).order_by('-run_no')
    return (
        TestPlan.objects
        .select_related('project', 'created_by')
        .annotate(
            stage_count=Count('stages'),
            last_run_status=Subquery(latest.values('status')[:1]),
            last_run_id=Subquery(latest.values('id')[:1]),
            last_run_at=Subquery(latest.values('started_at')[:1]),
            last_run_current_stage_no=Subquery(latest.values('current_stage_no')[:1]),
        )
    )


def _plan_detail_queryset():
    """详情查询：注解同列表 + 阶段及其测试集一次预取（阶段卡片零 N+1）。"""
    return _plan_queryset().prefetch_related('stages__suite')


def _detail_payload(plan_id):
    """按 id 重新取注解 + 预取后的详情，保证写操作回包与 GET 同形。"""
    plan = _plan_detail_queryset().get(id=plan_id)
    return PlanDetailSerializer(plan).data


def _plan_or_err(request, plan_id, queryset=None):
    """按 id 取计划并做项目成员鉴权（不存在 404 / 无权限 403）。"""
    qs = queryset if queryset is not None else _plan_queryset()
    try:
        plan = qs.get(id=plan_id)
    except TestPlan.DoesNotExist:
        return None, Response(api_response(code=404, message='计划不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, plan.project):
        return None, Response(api_response(code=403, message='无权访问该计划'),
                              status=status.HTTP_403_FORBIDDEN)
    return plan, None


def _payload(request):
    """请求体归一化为可 get 的映射（非法/空体按空字典处理，避免 500）。"""
    data = request.data
    return data if hasattr(data, 'get') else {}


def _bad_request(message, data=None):
    return Response(api_response(code=400, message=message, data=data),
                    status=status.HTTP_400_BAD_REQUEST)


def _conflict(message):
    return Response(api_response(code=409, message=message),
                    status=status.HTTP_409_CONFLICT)


def _draft_only(plan):
    """编排写入口（阶段增删改/重排）统一状态闸门：仅 draft 可改。"""
    if plan.status == 'draft':
        return None
    return _conflict(PLAN_NOT_EDITABLE_MESSAGE)


def _stage_or_err(plan, stage_id):
    """阶段必须属于该计划，否则 404（跨计划 id 不泄露存在性）。"""
    stage = plan.stages.select_related('suite').filter(id=stage_id).first()
    if stage is None:
        return None, Response(api_response(code=404, message='阶段不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    return stage, None


def _suite_for_stage(plan, suite_id):
    """阶段绑定校验：测试集必须存在且与计划同项目（不存在/跨项目统一 400）。"""
    if suite_id in (None, ''):
        return None, _bad_request('请选择测试集')
    if isinstance(suite_id, bool):
        return None, _bad_request('测试集不存在或不属于本项目')
    try:
        suite_id = int(suite_id)
    except (TypeError, ValueError):
        return None, _bad_request('测试集不存在或不属于本项目')
    suite = TestSuite.objects.filter(id=suite_id, project_id=plan.project_id).first()
    if suite is None:
        return None, _bad_request('测试集不存在或不属于本项目')
    return suite, None


def _normalize_stage_ids(raw):
    """stage_ids 归一化：整数列表（bool 非法）；非列表返回 None。"""
    if not isinstance(raw, list):
        return None
    stage_ids = []
    for value in raw:
        if isinstance(value, bool):
            return None
        try:
            stage_ids.append(int(value))
        except (TypeError, ValueError):
            return None
    return stage_ids


def _copy_name(plan, index=None):
    """复制名：{name} 副本 / {name} 副本 2 / …（截断保 name.max_length=100）。"""
    suffix = COPY_SUFFIX if index is None else f'{COPY_SUFFIX} {index}'
    return f'{(plan.name or "")[:max(NAME_MAX_LENGTH - len(suffix), 1)]}{suffix}'


def _free_copy_name(plan):
    """项目内未被占用的复制名：副本 → 副本 2 → 副本 3 …"""
    taken = set(TestPlan.objects.filter(project_id=plan.project_id)
                .values_list('name', flat=True))
    candidate = _copy_name(plan)
    if candidate not in taken:
        return candidate
    index = 2
    while True:
        candidate = _copy_name(plan, index)
        if candidate not in taken:
            return candidate
        index += 1


class PlanListCreateView(APIView):
    """A-1/A-2：项目下计划列表（分页 + 阶段数/最近运行注解）/ 新建草稿。"""

    def get(self, request, project_id):
        project, err = _get_project_or_err(request, project_id)
        if err:
            return err
        qs = (_plan_queryset().filter(project=project)
              .order_by('-updated_at', '-id'))
        page, page_size = _safe_page_params(request)
        total = qs.count()
        rows = qs[(page - 1) * page_size: page * page_size]
        return Response(api_response(data={
            'results': PlanSerializer(rows, many=True).data,
            'total': total,
        }))

    def post(self, request, project_id):
        project, err = _get_project_or_err(request, project_id)
        if err:
            return err
        serializer = PlanSerializer(data=request.data, context={'project_id': project.id})
        if not serializer.is_valid():
            return _validation_error_response(serializer.errors)
        try:
            with transaction.atomic():
                plan = TestPlan.objects.create(
                    project=project, created_by=request.user, **serializer.validated_data)
        except IntegrityError:
            # 并发同名：唯一约束兜底（与前置 validate_name 同文案）
            return _bad_request(DUPLICATE_NAME_MESSAGE)
        return Response(api_response(message='创建成功', data=PlanSerializer(plan).data),
                        status=status.HTTP_201_CREATED)


class PlanDetailView(APIView):
    """A-3：详情 / 编辑（仅草稿）/ 删除（active 需先归档；PlanRun 置空保留）。"""

    def get(self, request, plan_id):
        plan, err = _plan_or_err(request, plan_id, _plan_detail_queryset())
        if err:
            return err
        return Response(api_response(data=PlanDetailSerializer(plan).data))

    def patch(self, request, plan_id):
        plan, err = _plan_or_err(request, plan_id)
        if err:
            return err
        if plan.status != 'draft':
            return _conflict(PLAN_NOT_EDITABLE_MESSAGE)
        serializer = PlanSerializer(plan, data=request.data, partial=True,
                                    context={'project_id': plan.project_id})
        if not serializer.is_valid():
            return _validation_error_response(serializer.errors)
        try:
            with transaction.atomic():
                serializer.save()
        except IntegrityError:
            return _bad_request(DUPLICATE_NAME_MESSAGE)
        return Response(api_response(message='保存成功', data=_detail_payload(plan.id)))

    def delete(self, request, plan_id):
        plan, err = _plan_or_err(request, plan_id)
        if err:
            return err
        if plan.status == 'active':
            # 先归档再删除：避免在跑计划被直接删掉（BR-5）
            return _conflict(ACTIVE_NOT_DELETABLE_MESSAGE)
        plan.delete()
        return Response(api_response(message='删除成功'))


class PlanActivateView(APIView):
    """A-4：草稿激活（draft→active 单向）；active 幂等 200，archived 409。

    校验：至少一个阶段 + 每个阶段都已绑定测试集（被删测试集置空同样阻断）；
    逐项收集错误一并回传，前端可直接在卡片上标红。
    """

    def post(self, request, plan_id):
        plan, err = _plan_or_err(request, plan_id)
        if err:
            return err
        if plan.status == 'active':
            return Response(api_response(message='计划已激活', data=_detail_payload(plan.id)))
        if plan.status == 'archived':
            return _conflict(ARCHIVED_NOT_ACTIVATABLE_MESSAGE)

        stages = list(plan.stages.order_by('stage_no'))
        errors = []
        if not stages:
            errors.append('至少添加一个阶段')
        for stage in stages:
            if stage.suite_id is None:
                errors.append(f'阶段 {stage.stage_no} 未选择测试集')
        if errors:
            return _bad_request(errors[0], data={'errors': errors})

        # 条件更新（compare-and-set）替代读-改-写：并发归档时以库里状态为准
        changed = TestPlan.objects.filter(id=plan.id, status='draft').update(
            status='active', updated_at=timezone.now())
        if not changed:
            plan.refresh_from_db(fields=['status', 'updated_at'])
            if plan.status == 'archived':
                return _conflict(ARCHIVED_NOT_ACTIVATABLE_MESSAGE)
        return Response(api_response(message='计划已激活', data=_detail_payload(plan.id)))


class PlanArchiveView(APIView):
    """A-5：激活计划归档（active→archived）；archived 幂等 200，draft 409。

    运行中/暂停的 PlanRun 未收口时阻断归档（否则「进行中」计划无从续跑）。
    """

    def post(self, request, plan_id):
        plan, err = _plan_or_err(request, plan_id)
        if err:
            return err
        if plan.status == 'archived':
            return Response(api_response(message='计划已归档', data=_detail_payload(plan.id)))
        if plan.status != 'active':
            return _conflict(DRAFT_NOT_ARCHIVABLE_MESSAGE)

        with transaction.atomic():
            if plan.runs.filter(status__in=RUNNING_STATUSES).exists():
                return _conflict(RUNNING_PLAN_MESSAGE)
            changed = TestPlan.objects.filter(id=plan.id, status='active').update(
                status='archived', updated_at=timezone.now())
        if not changed:
            plan.refresh_from_db(fields=['status', 'updated_at'])
            if plan.status == 'draft':
                return _conflict(DRAFT_NOT_ARCHIVABLE_MESSAGE)
        return Response(api_response(message='计划已归档', data=_detail_payload(plan.id)))


class PlanDuplicateView(APIView):
    """A-6：任意状态复制为新草稿（active/archived 的修改通道）。

    名称 {name} 副本，冲突依次 {name} 副本 2/3…；goal 与全部阶段（含 gate_rule）
    原样拷贝，复制件不继承任何 PlanRun。
    """

    def post(self, request, plan_id):
        plan, err = _plan_or_err(request, plan_id)
        if err:
            return err
        copy = None
        for _ in range(3):
            try:
                with transaction.atomic():
                    copy = TestPlan.objects.create(
                        project_id=plan.project_id, name=_free_copy_name(plan),
                        goal=plan.goal, status='draft', created_by=request.user)
                    PlanStage.objects.bulk_create([
                        PlanStage(plan=copy, stage_no=stage.stage_no, name=stage.name,
                                  suite_id=stage.suite_id, gate_rule=stage.gate_rule,
                                  created_by=request.user)
                        for stage in plan.stages.order_by('stage_no')])
                break
            except IntegrityError:
                # 并发复制撞名：重算副本序号再试（每次尝试独立事务）
                copy = None
        if copy is None:
            return _bad_request('复制失败，请重试')
        return Response(api_response(message='已复制为新草稿', data=_detail_payload(copy.id)),
                        status=status.HTTP_201_CREATED)


class PlanStageListCreateView(APIView):
    """A-7：追加阶段（仅草稿）。

    stage_no 取当前最大值 +1（删除后的空档不回填，DELETE 会整体重排）；
    name 缺省用测试集名；gate_rule 缺省 strict。
    """

    def post(self, request, plan_id):
        plan, err = _plan_or_err(request, plan_id)
        if err:
            return err
        conflict = _draft_only(plan)
        if conflict:
            return conflict

        data = _payload(request)
        suite, error = _suite_for_stage(plan, data.get('suite_id', data.get('suite')))
        if error:
            return error
        gate_rule = data.get('gate_rule') or 'strict'
        if gate_rule not in dict(PlanStage.GATE_CHOICES):
            return _bad_request('门禁规则不合法')
        name = str(data.get('name') or '').strip()[:NAME_MAX_LENGTH] or suite.name

        try:
            with transaction.atomic():
                max_no = plan.stages.aggregate(max_no=Max('stage_no'))['max_no'] or 0
                stage = PlanStage.objects.create(
                    plan=plan, stage_no=max_no + 1, name=name, suite=suite,
                    gate_rule=gate_rule, created_by=request.user)
        except IntegrityError:
            # 并发追加撞 (plan, stage_no)：唯一约束兜底，提示重试
            return _bad_request('阶段顺序冲突，请刷新后重试')
        return Response(api_response(message='已添加', data=PlanStageSerializer(stage).data),
                        status=status.HTTP_201_CREATED)


class PlanStageDetailView(APIView):
    """A-8：阶段编辑/删除（仅草稿；阶段必须属于该计划）。

    删除后剩余阶段按序重排 1..n：升序遍历逐个回写（被删空档先空出，
    故不会撞 uniq_plan_stage_no）。
    """

    def patch(self, request, plan_id, stage_id):
        plan, err = _plan_or_err(request, plan_id)
        if err:
            return err
        conflict = _draft_only(plan)
        if conflict:
            return conflict
        stage, err = _stage_or_err(plan, stage_id)
        if err:
            return err

        data = _payload(request)
        updates = []
        if 'name' in data:
            name = str(data.get('name') or '').strip()[:NAME_MAX_LENGTH]
            if name:
                stage.name = name
                updates.append('name')
        if 'gate_rule' in data:
            gate_rule = data.get('gate_rule')
            if gate_rule not in dict(PlanStage.GATE_CHOICES):
                return _bad_request('门禁规则不合法')
            stage.gate_rule = gate_rule
            updates.append('gate_rule')
        if 'suite_id' in data or 'suite' in data:
            suite, error = _suite_for_stage(plan, data.get('suite_id', data.get('suite')))
            if error:
                return error
            stage.suite = suite
            updates.append('suite')
        if updates:
            stage.save(update_fields=updates + ['updated_at'])
        return Response(api_response(message='保存成功', data=PlanStageSerializer(stage).data))

    def delete(self, request, plan_id, stage_id):
        plan, err = _plan_or_err(request, plan_id)
        if err:
            return err
        conflict = _draft_only(plan)
        if conflict:
            return conflict
        stage, err = _stage_or_err(plan, stage_id)
        if err:
            return err

        with transaction.atomic():
            stage.delete()
            remaining = list(plan.stages.order_by('stage_no'))
            for index, item in enumerate(remaining, start=1):
                if item.stage_no != index:
                    item.stage_no = index
                    item.save(update_fields=['stage_no', 'updated_at'])
        return Response(api_response(message='删除成功'))


class PlanStageReorderView(APIView):
    """A-9：阶段拖拽排序（仅草稿）。

    stage_ids 必须与当前阶段 id 集合完全一致（含数量/去重），否则 400 提示刷新；
    两阶段写序（先 +1000 偏移再 1..n）避开 (plan, stage_no) 唯一约束。
    """

    def post(self, request, plan_id):
        plan, err = _plan_or_err(request, plan_id)
        if err:
            return err
        conflict = _draft_only(plan)
        if conflict:
            return conflict

        stage_ids = _normalize_stage_ids(_payload(request).get('stage_ids'))
        if stage_ids is None:
            return _bad_request('参数错误')
        current_ids = set(plan.stages.values_list('id', flat=True))
        if len(stage_ids) != len(set(stage_ids)) or set(stage_ids) != current_ids:
            return _bad_request(STAGE_IDS_CONFLICT_MESSAGE)

        with transaction.atomic():
            for offset, stage_id in enumerate(stage_ids, start=1):
                PlanStage.objects.filter(id=stage_id, plan=plan).update(stage_no=1000 + offset)
            for index, stage_id in enumerate(stage_ids, start=1):
                PlanStage.objects.filter(id=stage_id, plan=plan).update(stage_no=index)

        stages = plan.stages.select_related('suite').order_by('stage_no')
        return Response(api_response(message='重排成功', data={
            'stages': PlanStageSerializer(stages, many=True).data,
        }))


class PlanRunListView(APIView):
    """A-10：计划运行历史（只读分页，最新轮次在前；写入见下方 US-PLAN-02 端点）。"""

    def get(self, request, plan_id):
        plan, err = _plan_or_err(request, plan_id)
        if err:
            return err
        qs = plan.runs.select_related('trigger_by').order_by('-run_no')
        page, page_size = _safe_page_params(request)
        total = qs.count()
        rows = qs[(page - 1) * page_size: page * page_size]
        return Response(api_response(data={
            'results': PlanRunSerializer(rows, many=True).data,
            'total': total,
        }))


def _plan_run_or_err(request, plan_run_id):
    """按 id 取计划运行并做项目成员鉴权（不存在/计划已删 404，无权限 403）。"""
    plan_run = (PlanRun.objects
                .select_related('plan', 'plan__project', 'trigger_by', 'aborted_by')
                .filter(id=plan_run_id).first())
    if plan_run is None or plan_run.plan is None:
        return None, Response(api_response(code=404, message='计划运行不存在'),
                              status=status.HTTP_404_NOT_FOUND)
    if not project_request_allowed(request, plan_run.plan.project):
        return None, Response(api_response(code=403, message='无权访问该计划运行'),
                              status=status.HTTP_403_FORBIDDEN)
    return plan_run, None


class PlanStartView(APIView):
    """B-1：启动计划（仅 active；同计划同时最多一轮进行中）→ 202 首轮摘要。

    首个阶段在服务层同步触发：阶段/测试集/环境不可用时计划已置 failed，
    响应里 plan_run.status 如实反映。
    """

    def post(self, request, plan_id):
        plan, err = _plan_or_err(request, plan_id)
        if err:
            return err
        try:
            plan_run, suite_run = start_plan_run(plan, user=request.user)
        except PlanRunConflict as exc:
            return _conflict(str(exc))
        except ValidationError as exc:
            messages = getattr(exc, 'messages', None) or [str(exc)]
            return _bad_request('；'.join(str(message) for message in messages))
        return Response(api_response(message='计划已启动', data={
            'plan_run': PlanRunSerializer(plan_run).data,
            'suite_run_id': suite_run.id if suite_run is not None else None,
            'status': plan_run.status,
        }), status=status.HTTP_202_ACCEPTED)


class PlanRunDetailView(APIView):
    """B-2：计划运行进度（A-2 数据源：运行摘要 + 阶段进度行 + 门禁待办）。"""

    def get(self, request, plan_run_id):
        plan_run, err = _plan_run_or_err(request, plan_run_id)
        if err:
            return err
        return Response(api_response(data=build_plan_run_payload(plan_run)))


class PlanRunContinueView(APIView):
    """B-3：人工门禁继续（仅 paused）→ 200 最新进度；推进下一阶段或收口 passed/failed。

    US-PLAN-03：有进行中的重跑时 409（避免与重跑结果互相覆盖）。
    """

    def post(self, request, plan_run_id):
        plan_run, err = _plan_run_or_err(request, plan_run_id)
        if err:
            return err
        if not is_supervisor(request.user):
            return Response(api_response(code=403, message='仅主管可放行人工门禁'), status=403)
        try:
            plan_run = continue_plan_run(plan_run)
        except PlanRunStateError as exc:
            return _conflict(str(exc))
        return Response(api_response(message='已继续',
                                     data=build_plan_run_payload(plan_run)))


class PlanRunRetryFailedView(APIView):
    """B-4：重跑当前阶段失败项（仅 paused）→ 202 重跑轮摘要。

    无失败项 400；状态不符或已有进行中的重跑 409（含唯一约束兜底路径）。
    """

    def post(self, request, plan_run_id):
        plan_run, err = _plan_run_or_err(request, plan_run_id)
        if err:
            return err
        try:
            suite_run = retry_failed_stage(plan_run, user=request.user)
        except PlanRunStateError as exc:
            return _conflict(str(exc))
        except ValidationError as exc:
            return _service_error_response(exc)
        return Response(api_response(message='已发起重跑', data={
            'suite_run_id': suite_run.id,
            'run_no': suite_run.run_no,
            'total': suite_run.total,
        }), status=status.HTTP_202_ACCEPTED)


class PlanRunContinueConditionalView(APIView):
    """B-5：带条件继续（仅 paused）：登记已知问题后推进 → 200 最新进度。

    body known_issue_case_ids 必须与当前阶段失败/阻塞用例集合一致（空/缺项/多项 400）。
    """

    def post(self, request, plan_run_id):
        plan_run, err = _plan_run_or_err(request, plan_run_id)
        if err:
            return err
        if not is_supervisor(request.user):
            return Response(api_response(code=403, message='仅主管可放行人工门禁'), status=403)
        case_ids = _normalize_case_ids(_payload(request).get('known_issue_case_ids'))
        if case_ids is None:
            return _bad_request('参数错误')
        try:
            plan_run = continue_conditional(
                plan_run, user=request.user, case_ids=case_ids)
        except PlanRunStateError as exc:
            return _conflict(str(exc))
        except ValidationError as exc:
            return _service_error_response(exc)
        return Response(api_response(message='已带条件继续',
                                     data=build_plan_run_payload(plan_run)))


class PlanRunAbortView(APIView):
    """B-6：终止计划运行（仅 running/paused）→ 200 最新进度；其余状态 409。"""

    def post(self, request, plan_run_id):
        plan_run, err = _plan_run_or_err(request, plan_run_id)
        if err:
            return err
        try:
            plan_run = abort_plan_run(plan_run, user=request.user)
        except PlanRunStateError as exc:
            return _conflict(str(exc))
        return Response(api_response(message='已终止',
                                     data=build_plan_run_payload(plan_run)))


class PlanRunReportView(APIView):
    """B-7：验收报告数据（阶段合并概览 + 已知问题 + 用例明细分页；非终态 incomplete）。"""

    def get(self, request, plan_run_id):
        plan_run, err = _plan_run_or_err(request, plan_run_id)
        if err:
            return err
        page, page_size = _safe_page_params(request)
        return Response(api_response(
            data=build_plan_report(plan_run, page=page, page_size=page_size)))


class PlanRunExportView(APIView):
    """B-8：验收报告导出（word/pdf，同步生成）→ 文件流附件。

    非终态 409「计划尚未结束，暂不能导出」；format 非法 400。?format=word|pdf 是本
    端点的导出格式参数，不参与 DRF 渲染器协商（默认会把未知 format 直接 404）。
    """

    def perform_content_negotiation(self, request, force=False):
        return JSONRenderer(), 'application/json'

    def get(self, request, plan_run_id):
        plan_run, err = _plan_run_or_err(request, plan_run_id)
        if err:
            return err
        if plan_run.status in RUNNING_STATUSES:
            return _conflict('计划尚未结束，暂不能导出')
        export_format = str(request.query_params.get('format') or '').strip().lower()
        if export_format not in ('word', 'pdf'):
            return _bad_request('导出格式仅支持 word 或 pdf')
        report = build_plan_report(plan_run)
        stamp = timezone.now().strftime('%Y%m%d_%H%M%S')
        try:
            if export_format == 'word':
                content = export_docx(report)
                content_type = ('application/vnd.openxmlformats-officedocument'
                                '.wordprocessingml.document')
                filename = f'plan_run_{plan_run.id}_{stamp}.docx'
            else:
                content = export_pdf(report)
                content_type = 'application/pdf'
                filename = f'plan_run_{plan_run.id}_{stamp}.pdf'
        except Exception:
            logger.exception(f'计划报告导出失败: plan_run={plan_run.id}, format={export_format}')
            return Response(api_response(code=500, message='报告导出失败，请稍后重试'),
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        logger.info(f'计划报告导出: plan_run={plan_run.id}, format={export_format}, '
                    f'操作人={request.user.username}, 文件={filename}')
        response = HttpResponse(content, content_type=content_type)
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response
