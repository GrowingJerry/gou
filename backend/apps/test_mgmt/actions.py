import json
from datetime import timedelta
from hashlib import sha256
from uuid import UUID

from django.core import signing
from django.core.exceptions import ObjectDoesNotExist
from django.db import OperationalError, transaction
from django.http import JsonResponse
from django.utils import timezone
from requests import RequestException

from apps.api_test.models import ApiCollection, ApiEnvironment, ApiRun, ContractRun
from apps.api_test.perf_inputs import manual_snapshot
from apps.api_test.runner import execute
from apps.api_test.sample_manifest import manual_sample_manifest
from apps.core.accounts import is_supervisor
from apps.core.permissions import can_operate_project
from apps.core.models import Project
from apps.core.utils.platform import auth_required, parse_json, resolve_project
from apps.perf_test.chain import run_linked, sqlite_contention
from apps.perf_test.models import PerfRun, PerfScenario
from apps.perf_test.runner import measure
from apps.perf_test.upstream import LinkError
from apps.ui_auto.models import TestReport

from .expert_assets import case_version
from .expert_sources import content_version
from .gitlab_delivery import DeliveryError
from .models import (
    ActionReceipt,
    DataSet,
    ManagedTestCase,
    ReportArtifact,
    TestPlan,
    TodoItem,
    WorkLog,
)
from .project_policy import project_policy
from .resources import audit, can_manage, reply, scoped, todo_capabilities
from .services import release_action

ACTIONS = {
    "api", "cancel-api", "perf", "generate-data", "complete", "complete-batch", "plan", "plan-preview",
    "deploy", "rollback-deploy", "reconcile-deploy", "sync-zentao", "sync-tdsp",
}


def snapshot(request, project_id):
    if (err := auth_required(request)) is not None:
        return err
    p = resolve_project(request.user, project_id, request=request)
    if not p:
        return reply(status=404, message="项目不存在")
    if request.method != "GET":
        return reply(status=405, message="仅支持读取")
    controlled, archived = project_policy(p)
    if controlled:
        return reply(status=403, message="受控项目仅展示目录")
    from .pm import actor, personal_todos, state_of
    from .pm_progress import TaskOwners, project_tasks, user_ref
    from .report_sync import sync_ui_reports

    sync_ui_reports(p)
    document, _ = state_of(p)
    tasks = project_tasks(document, TaskOwners(p, operator=request.user), user_ref(request.user.pk),
                          True, actor(request.user, p)["role"])
    personal = personal_todos(request.user, {p.pk: {**document, "tasks": tasks}})
    return reply(
        {
            k: scoped(k, p, request.user).count()
            for k in ("cases", "plans", "reports", "datasets", "knowledge")
        }
        | {
            "pending": sum(row["status"] == "pending" for row in personal),
            "ui_reports": TestReport.objects.filter(project=p).count(),
            "manage": not archived and can_manage(request.user, p),
        }
    )


def run(request, project_id, action):
    if (err := auth_required(request)) is not None:
        return err
    try:
        p = resolve_project(request.user, project_id, request=request)
    except OperationalError as exc:
        if action == 'perf' and request.method == 'POST' and sqlite_contention(exc):
            body, error = parse_json(request)
            if error is None and 'upstream' in body:
                return reply({'state': 'processing'}, status=409, message='项目正被占用，未执行联动')
        raise
    if p is None:
        return reply(status=404, message="项目不存在")
    if request.method != "POST":
        return reply(status=405, message="仅支持提交")
    user = request.user
    if action not in ACTIONS:
        return reply(status=404, message="未知操作")
    if not can_operate_project(user, p):
        return reply(status=403, message="无本项目执行权限")
    if action in {"deploy", "rollback-deploy", "reconcile-deploy"} and not can_manage(user, p):
        return reply(status=403, message="仅项目维护人可处理发布")
    if action == 'reconcile-deploy' and not is_supervisor(user):
        return reply(status=403, message='仅主管可确认发布结果')
    if action in {"sync-zentao", "sync-tdsp"}:
        return reply(status=405, message="同步接口已停用，请通过聚合页面读取并前往原系统操作")
    controlled, archived = project_policy(p)
    if controlled:
        return reply(status=403, message="受控项目仅展示目录")
    if archived:
        return reply(status=409, message="项目已归档，业务记录仅可读取")
    if action == "generate-data":
        return reply(status=410, message="按列名追加占位数据已停用，请使用数据工厂的样本模板或场景配方")
    data, err = parse_json(request)
    if err is not None:
        return err
    key = request.headers.get("Idempotency-Key")
    if action == "perf" and "upstream" in data:
        return execute_action(p, user, action, data, perf_key=key)
    if key is None:
        return execute_action(p, user, action, data)
    try:
        key = UUID(key)
        fingerprint = sha256(json.dumps([action, data], sort_keys=True).encode()).hexdigest()
    except ValueError:
        return reply(status=400, message="提交标识无效")
    receipt, claimed = ActionReceipt.objects.get_or_create(
        project=p, owner=user, key=key, defaults={"fingerprint": fingerprint}
    )
    if not claimed:
        if receipt.fingerprint != fingerprint:
            return reply(status=409, message="提交标识已用于其他操作")
        if receipt.http_status is not None:
            return JsonResponse(receipt.response, status=receipt.http_status)
        recent = receipt.created_at > timezone.now() - timedelta(minutes=3)
        return reply(
            {"state": "processing" if recent else "unconfirmed"}, status=409,
            message="原操作仍在处理，请稍后核对" if recent else "原操作结果未确认，请核对执行记录，不要重新提交",
        )
    response = execute_action(p, user, action, data)
    ActionReceipt.objects.filter(pk=receipt.pk).update(
        response=json.loads(response.content), http_status=response.status_code
    )
    return response


PLAN_CONFIRM_SALT = "test_mgmt.plan.confirm.v1"


def plan_rows(project, plan, cases):
    binding = {"project_id": project.pk, "id": plan.pk, "version": plan.version,
               "updated_at": plan.updated_at.isoformat()}
    runs = ContractRun.objects.filter(
        scenario__project=project, revision__project=project, report__project=project,
        report__source="api", report__summary__workflow="contract", report__summary__plan=binding,
        status__in=("passed", "failed"),
    ).select_related("report").order_by("-pk")
    matches = {}
    for run in runs:
        summary = run.report.summary
        case = summary.get("case")
        if (not isinstance(case, dict) or type(case.get("id")) is not int
                or not isinstance(case.get("version"), str) or not isinstance(case.get("case_id"), str)
                or summary.get("run_id") != run.pk or run.report.status != run.status):
            continue
        key = (case["id"], case["case_id"], case["version"])
        matches.setdefault(key, {"source": "contract", "run_id": run.pk,
                                 "report_id": run.report_id, "status": run.status})
    rows = []
    for case in cases:
        version = case_version(case)
        evidence = matches.get((case.pk, case.case_id, version)) if case.case_type == "api" else None
        rows.append({"id": case.pk, "case_id": case.case_id, "name": case.name, "case_type": case.case_type,
                     "version": version, "updated_at": case.updated_at.isoformat(), "current": case.status,
                     "suggested": evidence["status"] if evidence else "", "execution": evidence,
                     "evidence": f"接口契约执行 #{evidence['run_id']}" if evidence else ""})
    return binding, rows


@transaction.atomic
def plan_action(project, user, action, data):
    project = Project.objects.select_for_update().get(pk=project.pk)
    controlled, archived = project_policy(project)
    if controlled or not can_operate_project(user, project):
        return reply(status=403, message="无本项目执行权限")
    if archived:
        return reply(status=409, message="项目已归档")
    plan = TestPlan.objects.select_for_update().get(project=project, pk=data["id"])
    cases = list(ManagedTestCase.objects.select_for_update().filter(project=project, pk__in=plan.case_ids).order_by("pk"))
    if not cases or len(cases) != len(plan.case_ids):
        raise ValueError("计划用例已变更，请刷新后重试")
    binding, rows = plan_rows(project, plan, cases)
    stamp = content_version(binding, plan.case_ids, rows, user.pk)
    if action == "plan-preview":
        return reply({"plan": {**binding, "name": plan.name, "status": plan.status}, "cases": rows,
                      "confirmation": signing.dumps(stamp, salt=PLAN_CONFIRM_SALT)})
    wanted = {}
    if "results" in data or "confirmation" in data:
        token = data.get("confirmation")
        try:
            valid = isinstance(token, str) and signing.loads(token, salt=PLAN_CONFIRM_SALT, max_age=900) == stamp
        except signing.BadSignature:
            valid = False
        if not valid or data.get("plan_version") != plan.version:
            return reply(status=409, message="确认信息已失效，请刷新执行证据")
        results = data.get("results")
        if not isinstance(results, list) or len(results) != len(rows):
            raise ValueError("请逐项确认全部计划用例")
        indexed = {row["id"]: row for row in rows}
        for item in results:
            if not isinstance(item, dict) or set(item) != {"case_id", "status", "version", "execution"}:
                raise ValueError("执行结果格式无效")
            cid, status = item["case_id"], item["status"]
            if type(cid) is not int or cid not in indexed or cid in wanted or status not in ("passed", "failed"):
                raise ValueError("用例越界、重复或执行结果无效")
            row = indexed[cid]
            if item["version"] != row["version"] or item["execution"] != row["execution"]:
                return reply(status=409, message="执行证据已变更，请刷新后确认")
            wanted[cid] = status
    elif data.keys() - {"id"}:
        raise ValueError("手工汇总仅接受计划编号")
    records = []
    for case, row in zip(cases, rows):
        status = wanted.get(case.pk, case.status)
        if status not in ("passed", "failed"):
            raise ValueError("请先确认执行结果：" + case.name)
        execution = row["execution"] if wanted else None
        records.append({"id": case.pk, "case_id": case.case_id, "name": case.name, "status": status,
                        "version": row["version"], "execution": execution,
                        "method": "execution" if execution and status == row["suggested"] else "manual"})
    if plan.status in {"passed", "failed"} and not wanted:
        last = ReportArtifact.objects.filter(project=project, source="plan", summary__run_id=plan.pk).order_by("-pk").first()
        if last and last.summary.get("confirmed_plan_at") == plan.updated_at.isoformat() and last.summary.get("case_state") == [r["updated_at"] for r in rows]:
            return reply({"report_id": last.pk, "status": last.status}, message="结果已汇总")
    for case in cases:
        if case.pk in wanted and case.status != wanted[case.pk]:
            case.status = wanted[case.pk]
            case.save(update_fields=["status", "updated_at"])
    passed = sum(record["status"] == "passed" for record in records)
    plan.status = "passed" if passed == len(records) else "failed"
    plan.save(update_fields=["status", "updated_at"])
    return finish(user, project, "plan", plan.name, plan.pk, len(cases), passed, 0,
                  {"plan": binding, "cases": records, "confirmed_by": user.pk,
                   "confirmed_plan_at": plan.updated_at.isoformat(),
                   "case_state": [case.updated_at.isoformat() for case in cases]})


def execute_action(p, user, action, data, *, perf_key=None):
    try:
        if action == 'complete-batch':
            ids = data.get('ids')
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 100 or
                    any(type(i) is not int or i <= 0 for i in ids) or len(set(ids)) != len(ids)):
                raise ValueError('请选择 1 至 100 条不同的待办')
            with transaction.atomic():
                for item_id in sorted(ids):
                    response = execute_action(p, user, 'complete', {'id': item_id, 'review_note': data.get('review_note')})
                    if response.status_code >= 400:
                        transaction.set_rollback(True)
                        return response
            return reply({'completed': len(ids)}, message='所选待办已完成')
        if type(data.get("id")) is not int or data["id"] <= 0:
            raise ValueError("请选择有效的记录")
        pk = int(data["id"])
        if action in {"deploy", "rollback-deploy", "reconcile-deploy"}:
            return release_action(p, user, pk, action)
        if action == 'cancel-api':
            runs = ApiRun.objects.filter(pk=pk, collection__project=p)
            if not can_manage(user, p):
                runs = runs.filter(created_by=user)
            if runs.filter(status='queued').update(status='cancelled'):
                return reply({'run_id': pk, 'status': 'cancelled'}, message='已取消排队任务')
            return reply(status=409, message='仅可取消本人或有管理权限的排队任务')
        if action == "api":
            if data.get("background") is True:
                with transaction.atomic():
                    collection = ApiCollection.objects.select_for_update().get(project=p, pk=pk)
                    if TodoItem.objects.filter(
                        project=p, status="pending", payload__collection_id=pk,
                        payload__requires_review=True,
                    ).exists():
                        return reply(status=409, message="此集合有待核对的写入结果，请先处理关联待办")
                    if type(data.get("environment_id")) is not int or (
                        data.get("dataset_id") is not None and type(data["dataset_id"]) is not int
                    ):
                        raise ValueError("测试环境或数据集编号无效")
                    env = ApiEnvironment.objects.select_for_update().get(
                        project=p, pk=data["environment_id"], enabled=True
                    )
                    dataset_id = data.get("dataset_id")
                    if dataset_id is not None:
                        DataSet.objects.get(project=p, pk=dataset_id)
                    record = ApiRun.objects.create(
                        collection=collection,
                        environment=env,
                        status="queued",
                        summary={"collection_id": pk, "background": True},
                        created_by=user,
                    )
                    from .api_background import schedule_api_execution

                    # The ORM broker and run row commit together on the default database.
                    schedule_api_execution(record.pk, user.pk, p.pk, env.pk, dataset_id)
                    return reply(
                        {"run_id": record.pk, "state": "queued", "status": "queued"},
                        status=202,
                        message=f"已提交后台执行 #{record.pk}，完成后可在报告中心查看",
                    )
            with transaction.atomic():
                collection = ApiCollection.objects.select_for_update().get(project=p, pk=pk)
                if TodoItem.objects.filter(
                    project=p, status="pending", payload__collection_id=pk,
                    payload__requires_review=True,
                ).exists():
                    return reply(status=409, message="此集合有待核对的写入结果，请先处理关联待办")
                if type(data.get("environment_id")) is not int or (
                    data.get("dataset_id") is not None and type(data["dataset_id"]) is not int
                ):
                    raise ValueError("测试环境或数据集编号无效")
                env = ApiEnvironment.objects.select_for_update().get(
                    project=p, pk=data["environment_id"], enabled=True
                )
                dataset = (
                    DataSet.objects.get(project=p, pk=data["dataset_id"])
                    if data.get("dataset_id") is not None else None
                )
                sample = manual_sample_manifest(dataset)
                reads = []
                results = execute(p, collection, env, dataset, passed_reads=reads)
                skipped = sum(r["outcome"] == "skipped" for r in results)
                total, passed = len(results) - skipped, sum(r["passed"] for r in results)
                ms = round(sum(r["ms"] for r in results))
                state = "unconfirmed" if any(r["outcome"] == "unconfirmed" for r in results) else None
                status = state or ("passed" if passed == total else "failed")
                record = ApiRun.objects.create(
                    collection=collection,
                    environment=env,
                    total=total,
                    passed=passed,
                    failed=total - passed,
                    duration_ms=ms,
                    status=status,
                    perf_snapshot=manual_snapshot(p, collection, env, results, reads, sample=sample),
                    summary={"checks": results, "skipped": skipped, "collection_id": pk, "sample": sample, "environment_id": env.pk},
                    created_by=user,
                )
                return finish(
                    user,
                    p,
                    action,
                    collection.name,
                    record.pk,
                    total,
                    passed,
                    ms,
                    record.summary,
                    state=state,
                )
        if action == "perf":
            if "upstream" in data:
                return reply(run_linked(p, user, data, publish_report, key=perf_key))
            with transaction.atomic():
                scenario = PerfScenario.objects.select_for_update().get(project=p, pk=pk)
                result = measure(scenario)
                record = PerfRun.objects.create(
                    scenario=scenario, created_by=user, **result
                )
                m = result["metrics"]
                return finish(
                    user,
                    p,
                    action,
                    scenario.name,
                    record.pk,
                    m["total"],
                    m["passed"],
                    m["duration_ms"],
                    result,
                )
        if action in {"plan", "plan-preview"}:
            return plan_action(p, user, action, data)
        with transaction.atomic():
            if action == "complete":
                # Serialize policy changes while allowing parallel receipts and request audit rows to reference the project.
                p = Project.objects.select_for_update(no_key=True).get(pk=p.pk)
                controlled, archived = project_policy(p)
                if controlled or not can_operate_project(user, p):
                    return reply(status=403, message="无本项目执行权限")
                if archived:
                    return reply(status=409, message="项目已归档")
                obj = TodoItem.objects.select_for_update().get(
                    project=p, pk=pk
                )
                supervisor = is_supervisor(user)
                if obj.todo_type == "expert_review":
                    return reply(status=409 if supervisor else 403, message="请在知识变更复核中记录处理结论")
                if obj.status in {"done", "verified"}:
                    if obj.owner_id != user.pk and not supervisor:
                        return reply(status=403, message="无此项待办办理权限")
                    return reply({"status": obj.status}, message="待办已结束")
                contributed = supervisor and WorkLog.objects.filter(
                    project=p, task=obj, created_by=user, voided_at__isnull=True).exists()
                caps = todo_capabilities(obj, user, True, supervisor, contributed)
                if not (caps["can_handle"] or caps["can_review"]):
                    return reply(status=403, message="当前账号无此项待办办理或复核权限")
                if obj.payload.get("requires_review") or obj.todo_type == "api-contract-review":
                    note = data.get("review_note")
                    if not isinstance(note, str) or not 1 <= len(note.strip()) <= 500:
                        raise ValueError("请填写核对说明（1 至 500 字）")
                    obj.payload = {**obj.payload, "review_note": note.strip()}
                obj.status = "done"
            else:
                return reply(status=404, message="未知操作")
            obj.save()
            audit(user, p, action, "execute", pk)
            return reply({"status": obj.status}, message="已完成")
    except ObjectDoesNotExist:
        return reply(status=404, message="配置不存在、未启用或不属于此项目")
    except LinkError as exc:
        return reply(exc.data, status=exc.status, message=str(exc))
    except DeliveryError as exc:
        return reply(status=exc.status, message=str(exc))
    except (ValueError, KeyError, TypeError, RequestException, OSError) as exc:
        if action in {"sync-tdsp", "sync-zentao"}:
            audit(user, p, "integrations", action, p.pk, result="failed")
        else:
            audit(user, p, action, "execute", data.get("id", ""), result="failed")
        return reply(
            status=400,
            message=str(exc)[:180]
            if isinstance(exc, (ValueError, TypeError)) and not isinstance(exc, (json.JSONDecodeError, UnicodeError))
            else "执行失败，请检查输入及服务配置",
        )


def publish_report(user, project, source, name, run_id, total, passed, ms, summary, *, state=None):
    status = state or ("passed" if passed == total else "failed")
    report = ReportArtifact.objects.create(
        project=project,
        name=name,
        source=source,
        report_type=source,
        status=status,
        total=total,
        passed=passed,
        failed=total - passed,
        duration_ms=ms,
        summary={"run_id": run_id, **summary},
        created_by=user,
    )
    if status != "passed":
        topic = "核对接口写入结果" if status == "unconfirmed" else "复核失败报告"
        TodoItem.objects.create(
            project=project,
            owner=user,
            created_by=user,
            title=f"{topic}：{name}"[:200],
            payload={"report_id": report.pk} | (
                {"requires_review": True, "collection_id": summary["collection_id"]}
                if status == "unconfirmed" else {}
            ),
        )
    audit(user, project, source, "execute", name, result=status, report_id=report.pk)
    return report


def finish(user, project, source, name, run_id, total, passed, ms, summary, *, state=None):
    report = publish_report(user, project, source, name, run_id, total, passed, ms, summary, state=state)
    return reply(
        {"report_id": report.pk, "status": report.status},
        message=("接口写入结果待核对，请勿直接重试" if state else f"已生成报告 #{report.pk}"),
    )
