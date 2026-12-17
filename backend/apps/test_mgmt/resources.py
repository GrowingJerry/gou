"""Resource definitions used for validation, project filtering and Vue forms."""

from dataclasses import dataclass
from datetime import date, timedelta
from django.utils import timezone
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.db.models.deletion import RestrictedError
from django.http import JsonResponse

from apps.api_test.contract_schema import SECRET_VALUE, sensitive
from apps.api_test.models import ApiCollection, ApiEnvironment, ApiRequest, ApiRun
from apps.core.accounts import is_supervisor
from apps.core.models import Project
from apps.core.permissions import can_operate_project
from apps.core.utils.platform import (
    auth_required,
    json_row,
    parse_json,
    progress_projects,
    resolve_project,
)
from apps.core.utils.response import api_response
from apps.perf_test.models import PerfRun, PerfScenario

from .models import (
    ActivityLog,
    DataSet,
    DeploymentJob,
    KnowledgeArticle,
    ManagedTestCase,
    ReportArtifact,
    TestPlan,
    TodoItem,
    WorkLog,
)
from .project_policy import project_policy
from .report_sync import REPORT_HOT_DAYS, sync_ui_reports


@dataclass(frozen=True)
class Resource:
    model: type
    writable: tuple
    extra: tuple = ()
    scope: str = "project"


R = Resource
RESOURCES = {
    "collections": R(ApiCollection, ("name", "description")),
    "environments": R(ApiEnvironment, ("name", "base_url", "variables", "enabled")),
    "requests": R(
        ApiRequest,
        (
            "name",
            "collection_id",
            "method",
            "path",
            "query",
            "headers",
            "body",
            "expected_status",
            "enabled",
        ),
        scope="collection__project",
    ),
    "api-runs": R(
        ApiRun,
        (),
        (
            "collection_id",
            "status",
            "total",
            "passed",
            "failed",
            "duration_ms",
            "summary",
        ),
        "collection__project",
    ),
    "scenarios": R(
        PerfScenario,
        ("name", "endpoint", "users", "duration_seconds", "ramp_up_seconds"),
    ),
    "perf-runs": R(
        PerfRun,
        (),
        (
            "scenario_id",
            "status",
            "throughput",
            "avg_latency",
            "p95_latency",
            "error_rate",
            "metrics",
        ),
        "scenario__project",
    ),
    "datasets": R(DataSet, ("name", "schema", "rows")),
    "cases": R(
        ManagedTestCase,
        ("name", "priority", "case_type", "steps", "expected", "status"),
        ("case_id", "source_ref"),
    ),
    "plans": R(
        TestPlan, ("name", "version", "case_ids", "start_at", "due_at"), ("status",)
    ),
    "knowledge": R(
        KnowledgeArticle,
        ("title", "category", "expert_name", "client_name", "content", "tags", "status"),
        ("source_ref",),
    ),
    "todos": R(TodoItem, ("title", "priority", "due_at", "owner_id"), ("status",)),
    "deployments": R(
        DeploymentJob, ("name", "target"), ("last_run_at", "status", "last_message", "previous_release", "pending_change")
    ),
    "activity": R(
        ActivityLog, (), ("module", "action", "target", "actor_id", "detail", "result")
    ),
    "reports": R(
        ReportArtifact,
        (),
        (
            "name",
            "reported_at",
            "source",
            "status",
            "total",
            "passed",
            "failed",
            "duration_ms",
            "summary",
        ),
    ),
}
ENUMS = {
    ("cases", "case_type"): ["ui", "api", "perf"],
    ("cases", "status"): ["draft", "ready", "passed", "failed"],
    ("cases", "priority"): ["P0", "P1", "P2", "P3"],
    ("todos", "priority"): ["normal", "high", "low"],
    ("requests", "method"): ["GET", "POST", "PUT", "PATCH", "DELETE"],
    ("knowledge", "status"): ["draft", "published"],
    ("deployments", "target"): ["staging", "production"],
}
LIMITS = {
    "users": (1, 4),
    "duration_seconds": (1, 10),
    "ramp_up_seconds": (0, 5),
    "expected_status": (100, 599),
}


def reply(data=None, status=200, message="ok"):
    # The same URL may represent different people's progress as sessions change.
    return JsonResponse(api_response(0 if status < 400 else status, message, data), status=status,
                        headers={"Cache-Control": "private, no-store"})


def can_manage(user, project):
    return can_operate_project(user, project)


def scoped(key, project, user):
    spec = RESOURCES[key]
    qs = spec.model.objects.filter(**{spec.scope: project})
    return qs if can_operate_project(user, project) else qs.none()


def invalidate_plans(project, case_pk):
    plans = TestPlan.objects.filter(project=project).exclude(status="draft")
    affected = [pk for pk, ids in plans.values_list("pk", "case_ids") if case_pk in ids]
    plans.filter(pk__in=affected).update(status="draft")


def public_business_values(value):
    if isinstance(value, dict):
        return {key: public_business_values(item) for key, item in value.items() if not sensitive(key)}
    if isinstance(value, list):
        return [public_business_values(item) for item in value]
    if isinstance(value, str) and SECRET_VALUE.search(value):
        return '[已隐藏凭据]'
    return value


def preserve_hidden_values(original, incoming):
    if isinstance(original, dict) and isinstance(incoming, dict):
        merged = {key: item for key, item in original.items() if sensitive(key)}
        merged.update({key: preserve_hidden_values(original.get(key), item) for key, item in incoming.items()})
        return merged
    if incoming == '[已隐藏凭据]' and isinstance(original, str) and SECRET_VALUE.search(original):
        return original
    return incoming


def todo_capabilities(row, user, writable, supervisor, contributed=False):
    active = writable and row.status not in {"done", "verified"}
    owned = row.owner_id == user.pk
    specialized = row.todo_type in {"api-contract-review", "factory-review"} or bool(
        row.payload.get("requires_review") and (row.payload.get("report_id") or row.payload.get("collection_id")))
    review = row.status == "review" or bool(row.payload.get("requires_review"))
    ordinary = not (specialized or review or row.todo_type == "expert_review")
    independent = not owned and row.created_by_id != user.pk and not contributed
    return {
        "can_handle": bool(active and ordinary and owned),
        "can_review": bool(active and supervisor and row.todo_type != "expert_review"
                           and (specialized or review and independent)),
        "can_edit": bool(active and ordinary and owned),
        "can_assign": bool(active and ordinary and supervisor),
        "can_delete": bool(active and ordinary and owned and not row.payload.get("report_id")),
    }


def resource_row(key, row, fields, capabilities=None):
    result = json_row(row, fields)
    if key == "api-runs":
        from apps.perf_test.upstream import perf_eligible

        result["perf_eligible"] = perf_eligible(row)
    elif key == "perf-runs":
        result["provenance"] = row.provenance
    elif key == "reports" and row.source == "perf":
        result["provenance"] = row.summary.get("provenance")
    elif key == "reports" and row.source == "api":
        from apps.api_test.sample_manifest import public_report_summary

        result["summary"] = public_report_summary(row.summary)
    if key == "todos":
        source_id = getattr(row, "source_worklog_id", None)
        result["source_type"] = "worklog" if source_id else ""
        result["source_id"] = source_id
        result.update(capabilities or {})
        result["owner_id"] = row.owner_id
        result["owner_name"] = row.owner.username
        result["report_id"] = row.payload.get("report_id")
        result["todo_type"] = row.todo_type
        result["requires_review"] = bool(row.payload.get("requires_review") or row.todo_type == "api-contract-review")
        result["review_note"] = row.payload.get("review_note", "")
        kind, field = {
            "delivery": ("submission", "submission_id"),
            "api-contract-review": ("factory-run", "factory_run_id"),
            "factory-review": ("factory-run", "factory_run_id"),
            "expert_review": ("expert-impact", "expert_impact_id"),
        }.get(row.todo_type, (None, None))
        record_id = row.payload.get(field) if field else None
        if type(record_id) is int and record_id > 0:
            result["subject"] = {"kind": kind, "id": record_id}
            if kind == "factory-run":
                step, row_id = row.payload.get("factory_step"), row.payload.get("factory_row")
                if type(step) is int and step >= 0:
                    result["subject"]["step"] = step
                if isinstance(row_id, str) and len(row_id) <= 64:
                    result["subject"]["row"] = row_id
    return public_business_values(result)


def audit(user, project, key, action, target, result="success", **detail):
    ActivityLog.objects.create(
        project=project,
        actor=user,
        created_by=user,
        module=key,
        action=action,
        target=str(target)[:200],
        detail=detail,
        result=result,
    )


class MembershipConfirmationRequired(ValueError):
    pass


def todo_owner(user, project, value, confirmed):
    from django.contrib.auth.models import User

    if not is_supervisor(user):
        raise ValueError("待办派发仅限测试主管")
    if type(value) is not int or value <= 0:
        raise ValueError("负责人编号无效")
    target = User.objects.filter(
        pk=value, is_active=True, platform_account__isnull=False
    ).first()
    if target is None:
        raise ValueError("负责人不存在、已停用或不是平台账号")
    if target.pk != project.owner_id and not project.members.filter(pk=target.pk).exists():
        if not is_supervisor(user):
            raise ValueError("仅可指派当前项目内的用户")
        if confirmed is not True:
            raise MembershipConfirmationRequired("负责人不在项目中，请确认加入项目并分派")
        project.members.add(target)
        audit(user, project, "project-members", "add", target.username,
              user_id=target.pk, source="todo-assign", confirmed=True)
    return target


def validate(key, row, project):
    spec = RESOURCES[key]
    for field in spec.writable:
        value = getattr(row, field)
        if (key, field) in ENUMS and value not in ENUMS[key, field]:
            raise ValueError(f"{field} 选项无效")
        if field in LIMITS and not LIMITS[field][0] <= int(value) <= LIMITS[field][1]:
            raise ValueError(f"{field} 超出限制 {LIMITS[field]}")
        model_field = spec.model._meta.get_field(field.removesuffix("_id"))
        if isinstance(model_field, models.JSONField) and not isinstance(
            value, type(model_field.get_default())
        ):
            raise TypeError(f"{field} JSON 类型不符")
    if key == "knowledge" and any(not isinstance(tag, str) or not tag.strip() for tag in row.tags):
        raise ValueError("标签须为非空文本数组")
    if (
        key == "requests"
        and not ApiCollection.objects.filter(
            pk=row.collection_id, project=project
        ).exists()
    ):
        raise ValueError("集合不属于当前项目")
    if key == "plans":
        if any(
            type(i) is not int for i in row.case_ids
        ) or ManagedTestCase.objects.filter(
            project=project, id__in=row.case_ids
        ).count() != len(row.case_ids):
            raise ValueError("用例编号无效、重复或不属于当前项目")
        if row.start_at and row.due_at and row.start_at > row.due_at:
            raise ValueError("截止日期早于开始日期")
    if key == "datasets" and (
        len(row.rows) > 1000
        or not all(isinstance(s, str) and s.strip() == s and s for s in row.schema)
        or len(set(row.schema)) != len(row.schema)
        or not all(isinstance(r, dict) and set(r) == set(row.schema) for r in row.rows)
    ):
        raise ValueError("数据集最多 1000 行，数据行字段必须与不重复的列名一致")
    if key == "scenarios" and row.ramp_up_seconds > row.duration_seconds:
        raise ValueError("升压时间不能超过总时长")


def resource(request, project_id, key, pk=None):
    if (err := auth_required(request)) is not None:
        return err
    project = resolve_project(request.user, project_id, request=request)
    progress_read = (request.method == "GET" and key == "todos" and (pk is not None or request.GET.get("scope") == "progress")
                     and (is_supervisor(request.user) or project is not None))
    if project is None and progress_read:
        project = progress_projects(request.user).filter(pk=project_id).first()
    if project is None or key not in RESOURCES:
        return reply(status=404, message="资源不存在")
    controlled, archived = project_policy(project)
    if controlled:
        return reply(status=403, message="受控项目仅展示目录")
    spec = RESOURCES[key]
    writable = (can_manage if key == "deployments" else can_operate_project)(request.user, project)
    supervisor = key == "todos" and is_supervisor(request.user)

    def serialize(item):
        caps = (todo_capabilities(item, request.user, writable and not archived and request.GET.get("scope") != "progress",
                                  supervisor, getattr(item, "contributed", False)) if key == "todos" else None)
        return resource_row(key, item, fields, caps)

    if key == "reports" and request.method == "GET" and pk is None:
        sync_ui_reports(project)
    qs = TodoItem.objects.filter(project=project) if progress_read else scoped(key, project, request.user)
    if key == "todos":
        if request.method == "POST" and pk is None:
            return reply(status=409, message="待办仅由新增工作记录生成，不支持直接新增")
        if request.method == "GET":
            sources = WorkLog.objects.filter(
                project=project, task_id=OuterRef("pk"), voided_at__isnull=True,
            ).order_by("-created_at", "-pk")
            qs = qs.annotate(contributed=Exists(sources.filter(created_by=request.user)))
            if pk is None and not progress_read:
                if archived:
                    qs = qs.none()
                qs = qs.exclude(status__in=("done", "verified"))
                own_record = Exists(sources.filter(created_by=request.user))
                related = Q(owner=request.user) | Q(own_record)
                if is_supervisor(request.user):
                    independent = ~Q(owner=request.user) & ~Q(created_by=request.user) & ~Q(own_record)
                    related |= ~Q(todo_type="expert_review") & (
                        independent & (Q(status="review") | Q(payload__requires_review=True))
                        | Q(todo_type__in=("api-contract-review", "factory-review"))
                        | Q(payload__requires_review=True) & (Q(payload__has_key="report_id") | Q(payload__has_key="collection_id")))
                qs = qs.filter(related)
                if not is_supervisor(request.user):
                    sources = sources.filter(Q(created_by=request.user) | Q(task__owner=request.user))
            qs = qs.select_related("owner").annotate(source_worklog_id=Subquery(sources.values("pk")[:1]))
            if pk is None and not progress_read:
                qs = qs.filter(source_worklog_id__isnull=False)
    source = request.GET.get("source")
    if key == "knowledge" and source == "tdsp":
        qs = qs.filter(source_ref__startswith="tdsp:")
    if key == "cases" and source == "zentao":
        qs = qs.filter(source_ref__startswith="zentao:")
    if key == "reports" and source:
        qs = qs.filter(source=source)
    if key == 'reports' and pk is None and request.method == 'GET':
        params = request.GET
        if params.get('status'):
            qs = qs.filter(status=params['status'])
        cutoff = timezone.now() - timedelta(days=REPORT_HOT_DAYS)
        if params.get('period') == 'hot':
            qs = qs.filter(reported_at__gte=cutoff)
        elif params.get('period') == 'archive':
            qs = qs.filter(reported_at__lt=cutoff)
        elif params.get('period'):
            return reply(status=400, message='无效保留期')
        try:
            for param, lookup in [('from', 'gte'), ('to', 'lte')]:
                if params.get(param):
                    qs = qs.filter(**{f'reported_at__date__{lookup}': date.fromisoformat(params[param])})
            for field, paths in [('actor', ['created_by_id']), ('environment', ['summary__environment_id', 'summary__environment__id', 'summary__provenance__environment_id']), ('submission', ['summary__submission_id', 'summary__provenance__submission_id'])]:
                if params.get(field):
                    value = int(params[field])
                    if not 0 < value < 2**63:
                        raise ValueError
                    condition = models.Q()
                    for path in paths:
                        condition |= models.Q(**{path: value})
                    qs = qs.filter(condition)
        except ValueError:
            return reply(status=400, message='请使用有效日期或正整数编号')
    if key == "activity" and source == "zentao":
        qs = qs.filter(module="integrations", action="sync-zentao")
    fields = (*spec.writable, *spec.extra, "updated_at")
    row = qs.filter(pk=pk).first() if pk else None
    if pk and row is None:
        return reply(status=404, message="记录不存在")
    if request.method == "GET":
        if pk:
            return reply(serialize(row))
        search = request.GET.get("q", "").strip()[:200]
        if search:
            filters = Q()
            for name in fields:
                if isinstance(
                    spec.model._meta.get_field(name.removesuffix("_id")),
                    (models.CharField, models.TextField),
                ):
                    filters |= Q(**{name + "__icontains": search})
            qs = qs.filter(filters)
        try:
            offset = (min(100000, max(1, int(request.GET.get("page", 1)))) - 1) * 25
        except ValueError:
            return reply(status=400, message="页码无效")
        return reply(
            {
                "results": [
                    serialize(x)
                    for x in qs.order_by("-reported_at" if key == "reports" else "-updated_at", "-pk")[offset : offset + 25]
                ],
                "total": qs.count(),
                "editable": not progress_read and not archived and bool(spec.writable)
                and writable,
                "can_assign": key == "todos" and writable and not archived and is_supervisor(request.user),
            }
        )
    if not spec.writable or request.method not in (
        ("PATCH", "DELETE") if pk else ("POST",)
    ):
        return reply(status=405, message="不支持此操作")
    if key != "todos" and not can_manage(request.user, project):
        return reply(status=403, message="仅项目负责人或管理员可修改")
    if archived:
        return reply(status=409, message="项目已归档，业务记录仅可读取")
    data, err = parse_json(request)
    if err is not None:
        return err
    confirmed = data.pop('confirm_add_member', False) if key == 'todos' else False
    if type(confirmed) is not bool:
        return reply(status=400, message='入组确认须为布尔值')
    if set(data) - set(spec.writable):
        return reply(status=400, message="包含不可写字段")
    if key == "todos" and "owner_id" in data and not is_supervisor(request.user):
        return reply(status=403, message="待办派发仅限测试主管")
    try:
        with transaction.atomic():
            project = Project.objects.select_for_update().get(pk=project.pk)
            if not can_operate_project(request.user, project):
                return reply(status=403, message="无本项目操作权限")
            controlled, archived = project_policy(project)
            if controlled:
                return reply(status=403, message="受控项目仅展示目录")
            if archived:
                return reply(status=409, message="项目已归档，业务记录仅可读取")
            if pk:
                row = qs.select_for_update().get(pk=pk)
            else:
                row = spec.model(created_by=request.user)
                if spec.scope == "project":
                    row.project = project
                if key == "todos":
                    row.owner = request.user
                if key == "cases":
                    row.case_id = "TC-" + uuid4().hex[:16]
            if key in {"knowledge", "cases"} and row.source_ref.startswith(("tdsp:", "zentao:")):
                return reply(status=405, message="来源记录仅可读取，请前往原系统办理")
            if key == "todos" and row.todo_type == "expert_review":
                return reply(status=409, message="知识变更复核待办请在知识库办理")
            if key == "todos" and (row.payload.get("requires_review") or row.status in {"review", "verified"}
                                   or row.todo_type in {"api-contract-review", "factory-review"}):
                return reply(status=409, message="复核待办不可通过通用编辑或删除处理")
            if key == "todos":
                caps = todo_capabilities(row, request.user, True, supervisor)
                if row.status in {"done", "verified"}:
                    return reply(status=409, message="已结束的待办仅可查看")
                required = "can_edit"
                if request.method == "DELETE":
                    required = "can_delete"
                    if row.payload.get("report_id"):
                        return reply(status=409, message="请先核对关联记录并完成待办")
                elif set(data) == {"owner_id"}:
                    required = "can_assign"
                if not caps[required]:
                    return reply(status=403, message="当前账号无此项待办操作权限")
            if request.method == "DELETE":
                if key == "deployments" and (row.pending_change or row.last_message):
                    return reply(status=409, message="已发布或待核对的任务不可删除")
                if key == "cases" and any(
                    pk in ids
                    for ids in TestPlan.objects.filter(project=project).values_list(
                        "case_ids", flat=True
                    )
                ):
                    return reply(status=409, message="请先从计划中移除此用例")
                audit(request.user, project, key, "delete", pk)
                row.delete()
                return reply()
            before = {name: getattr(row, name) for name in data}
            for name, value in data.items():
                if key == "todos" and name == "owner_id":
                    value = todo_owner(request.user, project, value, confirmed).pk
                elif key == "knowledge" and name in {"expert_name", "client_name"}:
                    if not isinstance(value, str):
                        raise ValueError("专家姓名和甲方名称须为文本")
                    value = value.strip()
                if pk and key in {'environments', 'requests'}:
                    value = preserve_hidden_values(getattr(row, name), value)
                setattr(row, name, value)
            row.full_clean()
            validate(key, row, project)
            changed = {name for name, value in before.items() if getattr(row, name) != value}
            if key == "deployments":
                if pk and (row.pending_change or row.last_message) and "target" in changed:
                    return reply(status=409, message="已发布或待核对的任务不可更改目标")
                if DeploymentJob.objects.filter(project=project, target=row.target).exclude(pk=row.pk).exists():
                    return reply(status=409, message="同一项目的每个环境仅可配置一个发布任务")
            if pk and key == "plans" and changed:
                row.status = "draft"
            case_content = changed & {"name", "case_type", "steps", "expected"}
            if pk and key == "cases" and (case_content or "status" in changed):
                if case_content and row.status in {"passed", "failed"}:
                    row.status = "draft"
                invalidate_plans(project, row.pk)
            row.save()
            audit(
                request.user, project, key, "update" if pk else "create", row.pk,
                **({"owner": row.owner_id} if key == "todos" else {}),
            )
            return reply(serialize(row), 200 if pk else 201)
    except MembershipConfirmationRequired as exc:
        return reply(status=409, message=str(exc))
    except RestrictedError:
        return reply(status=409, message="此配置已有执行证据，不可删除")
    except IntegrityError:
        return reply(status=409, message="记录已变更，请刷新后重试")
    except (ValidationError, ValueError, TypeError) as exc:
        return reply(
            status=400,
            message="；".join(exc.messages)
            if isinstance(exc, ValidationError)
            else str(exc),
        )
    except spec.model.DoesNotExist:
        return reply(status=404, message="记录已删除")
