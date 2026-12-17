from django.core.exceptions import RequestDataTooBig

from apps.core.utils.platform import auth_required, resolve_project
from apps.test_mgmt import delivery
from apps.test_mgmt.models import ManagedTestCase
from apps.test_mgmt.project_policy import project_policy
from apps.core.permissions import can_operate_project
from apps.test_mgmt.resources import reply

from .contract_execution import preview_run, run_json, start_run
from .contract_schema import MAX_IMPORT_BYTES, read_json
from .contracts import (
    ContractError, apply_preview, create_preview, current_revision, operation_json, positive_id,
    revision_json, sample_operation, save_scenario, scenario_json,
)
from .models import ContractRevision, ContractRun, ContractScenario


METHODS = {
    "catalog": {"GET"}, "imports": {"GET", "POST"}, "import": {"GET"}, "apply": {"POST"},
    "samples": {"GET"}, "scenarios": {"GET", "POST"}, "scenario": {"GET", "PATCH"},
    "preflight": {"POST"}, "execute": {"POST"}, "runs": {"GET"}, "run": {"GET"},
}


def _query_id(request, key):
    value = request.GET.get(key)
    if value is None:
        return None
    try:
        if not value.isascii() or not value.isdecimal() or len(value) > 19:
            raise ValueError
        return positive_id(int(value), key)
    except ValueError:
        raise ContractError("查询编号无效") from None


def _body(request, endpoint):
    try:
        raw = request.body
        limit = 4 * MAX_IMPORT_BYTES if endpoint == "imports" else 64 * 1024
        if len(raw) > limit:
            raise ContractError("请求数据超过限制", 413)
        data = read_json(raw or b"{}")
        if not isinstance(data, dict):
            raise ValueError
        return data
    except RequestDataTooBig:
        raise ContractError("请求数据超过限制", 413) from None
    except ContractError:
        raise
    except (ValueError, RecursionError, UnicodeError):
        raise ContractError("请求体须为有效 JSON 对象") from None


def _create(project, user, data):
    source = data.get("source")
    if source not in ("repository", "artifact", "manual") or data.keys() - {"submission_id", "source", "content"}:
        raise ContractError("请选择有效的契约来源")
    submission = delivery.get_submission(project, positive_id(data.get("submission_id"), "送测单"))
    if source == "manual":
        content = data.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ContractError("请上传或粘贴 OpenAPI JSON")
        try:
            raw, source_path = content.encode("utf-8"), ""
        except UnicodeError:
            raise ContractError("JSON 文件须使用 UTF-8 编码") from None
    else:
        if "content" in data:
            raise ContractError("仓库路径和制品作业来自送测配置")
        raw, source_path = delivery.read_contract(submission, source)
    return create_preview(project, user, submission, source, raw, source_path)


def _revision(project, request):
    return current_revision(project, submission_id=_query_id(request, "submission"))


def _read(request, project, endpoint, pk):
    if endpoint == "catalog":
        revision = _revision(project, request)
        cases = ManagedTestCase.objects.filter(project=project, case_type="api").values("id", "case_id", "name").order_by("-id")[:200]
        return reply({"revision": revision_json(revision), "operations": operation_json(revision), "cases": list(cases)})
    if endpoint == "imports":
        versions = ContractRevision.objects.filter(project=project)
        if (submission := _query_id(request, "submission")) is not None:
            versions = versions.filter(submission_id=submission)
        return reply({"results": [revision_json(row) for row in versions.defer("operations", "operation_ids", "diff").order_by("-id")[:30]]})
    if endpoint == "import":
        row = ContractRevision.objects.filter(project=project, pk=pk).first()
        if not row:
            raise ContractError("契约预览不存在", 404)
        return reply(revision_json(row, include_diff=True))
    if endpoint == "samples":
        return reply(sample_operation(_revision(project, request), pk))
    if endpoint in {"scenarios", "scenario"}:
        scenarios = ContractScenario.objects.filter(project=project)
        if endpoint == "scenarios":
            return reply({"results": [scenario_json(row) for row in scenarios.order_by("-id")[:100]]})
        row = scenarios.filter(pk=pk).first()
        if not row:
            raise ContractError("接口场景不存在", 404)
        return reply(scenario_json(row))
    runs = ContractRun.objects.filter(scenario__project=project)
    if endpoint == "run":
        row = runs.select_related("report").filter(pk=pk).first()
        if not row:
            raise ContractError("接口运行不存在", 404)
        return reply(run_json(row, detail=True))
    if (submission := _query_id(request, "submission")) is not None:
        runs = runs.filter(submission_id=submission)
    return reply({"results": [run_json(row) for row in runs.order_by("-id")[:50]]})


def workspace(request, project_id, endpoint, pk=None):
    if (error := auth_required(request)) is not None:
        return error
    project = resolve_project(request.user, project_id)
    if project is None:
        return reply(status=404, message="项目不存在")
    if request.method not in METHODS[endpoint]:
        return reply(status=405, message="请求方式不受支持")
    controlled, archived = project_policy(project)
    if controlled:
        return reply(status=403, message="受控项目仅展示目录")
    try:
        if request.method == "GET":
            return _read(request, project, endpoint, pk)
        if archived:
            return reply(status=409, message="项目已归档，业务记录仅可读取")
        if not can_operate_project(request.user, project):
            return reply(status=403, message="仅项目成员可执行")
        data = _body(request, endpoint)
        if endpoint == "imports":
            return reply(revision_json(_create(project, request.user, data), include_diff=True), status=201)
        if endpoint == "apply":
            if data.keys() != {"renames"}:
                raise ContractError("必须提交更名映射，未更名请使用空数组")
            return reply(revision_json(apply_preview(project, request.user, pk, data["renames"]), include_diff=True))
        if endpoint in {"scenarios", "scenario"}:
            row = save_scenario(project, request.user, pk, data)
            return reply(scenario_json(row), status=200 if pk else 201)
        if endpoint == "preflight":
            return reply(preview_run(project, pk, data))
        return reply(start_run(project, request.user, pk, data, request.headers.get("Idempotency-Key")), status=201)
    except ValueError as exc:
        return reply(getattr(exc, "data", None), status=getattr(exc, "status", 400), message=str(exc)[:220])
