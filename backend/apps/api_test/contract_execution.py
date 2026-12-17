import json
import re
from hashlib import sha256
from time import monotonic
from uuid import UUID, uuid4

from django.db import transaction

from apps.test_mgmt import delivery, factory
from apps.test_mgmt.expert_assets import case_version, evidence_for_case, recipe_version
from apps.test_mgmt.factory_models import FactoryRecipe, FactoryRun, FactoryTemplateVersion
from apps.test_mgmt.factory_samples import safe_value
from apps.test_mgmt.models import DataSet, ManagedTestCase, ReportArtifact, TestPlan, TodoItem

from .contract_runner import MAX_CALLS, ContractTarget, execute_steps, normalize_steps
from .contracts import (
    ContractError, current_revision, lock_project, positive_id, revision_json, revision_operations,
)
from .models import ContractRun, ContractScenario
from .perf_inputs import contract_snapshot


VERSION_REF = re.compile(r"expert-(?:opinion|asset):[1-9]\d{0,18}:[1-9]\d{0,9}\Z")
ROW_ID = re.compile(r"[A-Za-z0-9:_-]{1,64}\Z")
OUTPUT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
BUDGET_FIELDS = ("prepare_calls", "case_calls", "health_calls", "total_calls", "call_limit", "within_budget")


def run_json(run, *, detail=False):
    result = {"id": run.pk, "scenario_id": run.scenario_id, "scenario_version": run.scenario_version,
              "revision_id": run.revision_id, "submission_id": run.submission_id, "environment_id": run.environment_id,
              "status": run.status, "report_id": run.report_id, "created_at": run.created_at.isoformat()}
    from apps.perf_test.upstream import perf_eligible

    result["perf_eligible"] = perf_eligible(run)
    if detail and run.report:
        from .sample_manifest import public_report_summary

        result["summary"] = public_report_summary(run.report.summary)
    return result


def _scenario(project, pk):
    scenario = ContractScenario.objects.filter(project=project, pk=pk).first()
    if scenario is None:
        raise ContractError("接口场景不存在", 404)
    return scenario


def _selection(data, step_count, request_key=None):
    selection = data.get("selection", {})
    if not isinstance(selection, dict) or selection.keys() - {"dataset_id", "template_version_id", "recipe_id", "row_ids"}:
        raise ContractError("数据选择只允许数据集、样本模板版本、样本行和配方编号")
    result = {**selection, "request_count": step_count}
    if request_key is not None:
        result["run_key"] = str(request_key)
    return result


def _check_versions(data, scenario, revision):
    for key, actual in (("scenario_version", scenario.version), ("revision_id", revision.id)):
        if key in data and positive_id(data[key], "执行预览版本") != actual:
            raise ContractError("场景或契约版本已更新，请重新预检", 409)


def _contract_plan(project, selection):
    try:
        plan = factory.preview_inputs(project, selection)
    except factory.FactoryBudgetError as exc:
        plan = exc.preview
    # Acquiring the submission lease sends one readiness GET, even with no recipe.
    total = plan["prepare_calls"] + plan["case_calls"] + 1
    limit = min(MAX_CALLS, plan["call_limit"])
    plan = {**plan, "health_calls": 1, "total_calls": total, "call_limit": limit, "within_budget": total <= limit}
    if not plan["within_budget"]:
        raise ContractError(f"含租约就绪检查预计调用 {total} 次，超过 {limit} 次上限，请减少样本或步骤",
                            data={key: plan[key] for key in BUDGET_FIELDS})
    return plan


def _context(project, pk, submission, data, request_key=None):
    scenario = _scenario(project, pk)
    revision = current_revision(project, submission_id=submission.pk)
    if revision is None or revision.commit_sha != submission.requested_sha:
        raise ContractError("请先为该送测单确认契约版本", 409)
    _check_versions(data, scenario, revision)
    case = ManagedTestCase.objects.filter(project=project, pk=scenario.case_id, case_type="api").first()
    if case is None:
        raise ContractError("关联接口用例已不存在，请更新场景", 409)
    binding = None
    if "plan_id" in data:
        managed_plan = TestPlan.objects.filter(project=project, pk=positive_id(data["plan_id"], "管理计划")).first()
        if managed_plan is None or case.pk not in managed_plan.case_ids:
            raise ContractError("计划不存在或未包含当前用例", 409)
        binding = {"project_id": project.pk, "id": managed_plan.pk, "version": managed_plan.version,
                   "updated_at": managed_plan.updated_at.isoformat()}
    catalog = revision_operations(revision)
    if any(step["operation_id"] not in catalog for step in scenario.steps):
        raise ContractError("场景使用的接口不在送测契约中，请核对同步差异与更名映射", 409)
    try:
        steps = normalize_steps(scenario.steps, catalog)
    except ValueError as exc:
        raise ContractError("场景绑定与送测契约不匹配，请修改后重新预检", 409) from exc
    operations = {step["operation_id"]: catalog[step["operation_id"]] for step in steps}
    config = delivery.approved_environment(submission)
    if config.get("production") is True or submission.environment.target.lower() in {"prod", "production"}:
        raise ContractError("业务接口测试仅限批准的非生产环境", 403)
    target = ContractTarget(project.pk, submission.access_url, delivery.environment_headers(submission))
    target.authorize(operations)
    selection = _selection(data, len(steps), request_key)
    plan = _contract_plan(project, selection)
    for row in plan["rows"]:
        safe_value(row["values"])
    return scenario, revision, case, steps, operations, target, plan, binding


def _row_identifier(value):
    return value if isinstance(value, str) and ROW_ID.fullmatch(value) else None


def _plan_json(plan):
    return {
        **{key: plan[key] for key in BUDGET_FIELDS},
        "rows": [{"row_id": _row_identifier(row["row_id"]), "missing_fields": row.get("missing_fields", []),
                  "invalid_fields": row.get("invalid_fields", [])} for row in plan["rows"]],
    }


def _payload(data):
    if data.keys() - {"submission_id", "selection", "scenario_version", "revision_id", "plan_id"}:
        raise ContractError("执行参数只能指定送测单、计划、预检版本和数据选择")
    return positive_id(data.get("submission_id"), "送测单")


def preview_run(project, pk, data):
    submission = delivery.ready_submission(project, _payload(data))
    scenario, revision, case, _, _, _, plan, binding = _context(project, pk, submission, data)
    return {"submission_id": submission.pk, "scenario_version": scenario.version, "revision_id": revision.pk,
            "module": submission.source.get("module", ""), "environment": _environment(submission), "case_id": case.pk, "plan": binding, **_plan_json(plan)}


def _handle_replay(run, fingerprint):
    if run.fingerprint != fingerprint:
        raise ContractError("执行标识已用于其他输入", 409)
    if run.status == "running":
        raise ContractError("原执行仍在处理或结果待核对，请查看执行记录", 409, {"state": "processing", "run_id": run.pk})
    return run_json(run, detail=True)


def _environment(submission):
    return {"id": submission.environment_id, "name": submission.environment.name,
            "requested_sha": submission.requested_sha, "actual_sha": submission.actual_sha}


def _snapshots(project, user, revision, case, submission, plan):
    selection = plan["selection"]
    snapshot = {"workflow": "contract", "contract": revision_json(revision), "submission_id": submission.pk,
                "environment": _environment(submission),
                "case": {"id": case.pk, "case_id": case.case_id, "version": case_version(case)},
                "knowledge": sorted({ref for ref in evidence_for_case(project, case.pk, user)
                                     if isinstance(ref, str) and VERSION_REF.fullmatch(ref)})[:100],
                "planned_calls": {key: plan[key] for key in ("prepare_calls", "case_calls", "total_calls")}}
    if version_id := selection.get("template_version_id"):
        version = FactoryTemplateVersion.objects.select_related("template").filter(pk=version_id, template__project=project).first()
        if version:
            snapshot["sample"] = {"template_id": version.template_id, "version_id": version.pk, "version": version.version}
            if version.template.source_dataset_id:
                snapshot["sample"]["dataset_id"] = version.template.source_dataset_id
    elif dataset_id := selection.get("dataset_id"):
        dataset = DataSet.objects.filter(project=project, pk=dataset_id).first()
        if dataset:
            snapshot["sample"] = {"dataset_id": dataset.pk, "version": dataset.updated_at.isoformat()}
    if recipe_id := selection.get("recipe_id"):
        recipe = FactoryRecipe.objects.filter(project=project, pk=recipe_id).first()
        if recipe:
            snapshot["recipe"] = {"id": recipe.pk, "version": recipe_version(recipe)}
    return snapshot


def _masked_output(value):
    text = str(value) if type(value) in (str, int) else ""
    return f"***{text[-4:]}" if len(text) >= 12 and OUTPUT_ID.fullmatch(text) else "***"


def _recipe_failure(run, status):
    result = {"reason": "recipe_unconfirmed" if status == "unconfirmed" else "data_preparation"}
    if run:
        failures = [(str(row), str(index), item["state"])
                    for row, steps in run.progress.items() for index, item in steps.items()
                    if item.get("state") in {"sending", "unconfirmed", "failed", "rejected", "blocked"}]
        if failures:
            row_id, index, state = failures[0]
            result.update(row_id=_row_identifier(row_id), recipe_step=int(index) if index.isdigit() else None, state=state)
    return result


def _execute(project, user, submission, steps, operations, target, plan, snapshot):
    selection = plan["selection"]
    prepared = plan
    recipe_run_id = None
    fresh_recipe = 'recipe_id' not in selection or not FactoryRun.objects.filter(
        project=project, run_key=selection['run_key']).exists()
    try:
        prepared = factory.prepare_inputs(project, user, submission, selection)
        recipe_run_id = prepared.get("recipe_run_id")
        status = prepared["status"]
    except ValueError:
        recipe_run = FactoryRun.objects.filter(project=project, run_key=selection["run_key"]).first()
        recipe_run_id = recipe_run.pk if recipe_run else None
        status = "unconfirmed" if recipe_run and recipe_run.status in {"preparing", "unconfirmed"} else "data_failed"
    if "recipe" in snapshot:
        snapshot["recipe"]["run_id"] = recipe_run_id
    snapshot["data"] = factory.report_inputs(prepared)
    snapshot["data"]["recipe_run_id"] = recipe_run_id
    for row in snapshot["data"]["rows"]:
        row["outputs"] = {key: _masked_output(value) for key, value in row["outputs"].items()}
    if status != "ready":
        recipe_run = FactoryRun.objects.filter(project=project, pk=recipe_run_id).first() if recipe_run_id else None
        state = "unconfirmed" if status in {"unconfirmed", "preparing"} else "data_failed"
        return {"steps": [], "first_failure": _recipe_failure(recipe_run, state), "status": state}, None
    execution_rows = []
    for row in prepared["rows"]:
        sample, outputs = row["values"], row.get("outputs", {})
        execution_rows.append({"values": {**outputs, **sample, "recipe": outputs}})
    case_calls = len(execution_rows) * len(steps)
    if not 1 <= case_calls <= plan["call_limit"] - plan["health_calls"] - prepared["prepare_calls"]:
        return {"steps": [], "first_failure": {"reason": "data_budget"}, "status": "data_failed"}, None
    reads = []
    evidence = execute_steps(target, steps, operations, execution_rows, passed_reads=reads)
    replay = contract_snapshot(project, submission, snapshot, prepared, steps, evidence, reads, fresh_recipe=fresh_recipe)
    return evidence, replay


def _save_report(project, user, run, snapshot, evidence, start, replay):
    records = evidence["steps"]
    status, first = evidence["status"], evidence["first_failure"]
    total, passed = len(records), sum(item["outcome"] == "passed" for item in records)
    skipped = sum(item["outcome"] in {"dependency_skipped", "unconfirmed_skipped"} for item in records)
    ms = round((monotonic() - start) * 1000)
    with transaction.atomic():
        report = ReportArtifact.objects.create(
            project=project, name=f"接口契约报告 #{run.pk}", report_type="接口契约", source="api", status=status,
            total=total, passed=passed, failed=total - passed - skipped, duration_ms=ms, created_by=user,
            summary={**snapshot, **evidence, "skipped": skipped, "run_id": run.pk,
                     "scenario": {"id": run.scenario_id, "version": run.scenario_version}},
        )
        if status != "passed":
            title = {"unconfirmed": "核对接口写入结果", "data_failed": "复核接口数据准备"}.get(status, "复核接口业务失败")
            payload = {"report_id": report.pk, "contract_run_id": run.pk, "contract_scenario_id": run.scenario_id,
                       "environment_id": run.environment_id, "requires_review": status == "unconfirmed", "reason": first["reason"]}
            if status == "data_failed" or first["reason"] == "recipe_unconfirmed":
                payload.update(factory_run_id=snapshot.get("recipe", {}).get("run_id"),
                               factory_step=first.get("recipe_step"), factory_row=first.get("row_id"))
            TodoItem.objects.create(
                project=project, owner=user, created_by=user, title=f"{title} #{run.pk}", todo_type="api-contract-review",
                payload=payload,
            )
        run.report, run.status, run.perf_snapshot = report, status, replay
        run.save(update_fields=["report", "status", "perf_snapshot", "updated_at"])
    return run_json(run, detail=True)


def start_run(project, user, pk, data, idempotency_key=None):
    submission_id = _payload(data)
    try:
        key = UUID(idempotency_key) if idempotency_key else uuid4()
        fingerprint = sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()
    except (ValueError, TypeError, RecursionError):
        raise ContractError("执行提交标识或参数无效") from None
    prior = ContractRun.objects.select_related("report").filter(scenario__project=project, scenario_id=pk, request_key=key).first()
    if prior:
        return _handle_replay(prior, fingerprint)
    # Refuse an invalid plan before the first network request. Revalidate under the lease below.
    _context(project, pk, delivery.ready_submission(project, submission_id), data, key)
    with delivery.use_submission(project, submission_id, user, f"接口契约场景 #{pk}") as submission:
        with transaction.atomic():
            lock_project(project)
            prior = ContractRun.objects.select_related("report").filter(scenario__project=project, scenario_id=pk, request_key=key).first()
            if prior:
                return _handle_replay(prior, fingerprint)
            scenario, revision, case, steps, operations, target, plan, binding = _context(project, pk, submission, data, key)
            if ContractRun.objects.filter(scenario=scenario, environment_id=submission.environment_id, status="running").exists():
                raise ContractError("原执行仍在处理或结果待核对，请先核对执行记录", 409, {"state": "processing"})
            if TodoItem.objects.filter(project=project, status="pending", payload__requires_review=True,
                                       payload__contract_scenario_id=scenario.pk, payload__environment_id=submission.environment_id).exists():
                raise ContractError("此场景有待核对的写入结果，请先处理关联待办", 409)
            snapshot = _snapshots(project, user, revision, case, submission, plan)
            if binding:
                snapshot["plan"] = binding
            run = ContractRun.objects.create(
                scenario=scenario, revision=revision, submission_id=submission.pk, environment_id=submission.environment_id,
                request_key=key, fingerprint=fingerprint, scenario_version=scenario.version, created_by=user,
            )
        start = monotonic()
        evidence, replay = _execute(project, user, submission, steps, operations, target, plan, snapshot)
        return _save_report(project, user, run, snapshot, evidence, start, replay)
