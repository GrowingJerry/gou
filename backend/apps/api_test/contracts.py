from hashlib import sha256

from django.db import transaction

from apps.core.models import Project
from apps.test_mgmt.models import ManagedTestCase

from .contract_runner import normalize_steps
from .contract_schema import parse_contract, required_fields, samples
from .models import ContractOperation, ContractRevision, ContractScenario


class ContractError(ValueError):
    def __init__(self, message, status=400, data=None):
        super().__init__(message)
        self.status = status
        self.data = data


def positive_id(value, label):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ContractError(f"请选择有效的{label}")
    return value


def lock_project(project):
    Project.objects.select_for_update().only("id").get(pk=project.pk)


def current_revision(project, *, submission_id=None):
    versions = ContractRevision.objects.filter(project=project, version__isnull=False)
    if submission_id is not None:
        versions = versions.filter(submission_id=submission_id)
    return versions.order_by("-version").first()


def revision_operations(revision):
    return {op_id: revision.operations[key] for key, op_id in revision.operation_ids.items()} if revision else {}


def _change(key, old, new):
    old_required, new_required = set(required_fields(old)), set(required_fields(new))
    responses = []
    for status in sorted(old["responses"].keys() | new["responses"].keys()):
        before, after = old["responses"].get(status), new["responses"].get(status)
        has_before, has_after = status in old["responses"], status in new["responses"]
        if before != after or has_before != has_after:
            responses.append({"status": status, "change": "added" if not has_before else "removed" if not has_after else "changed",
                              "before": before, "after": after})
    return {"key": key, "required_added": sorted(new_required - old_required),
            "required_removed": sorted(old_required - new_required), "responses_changed": responses,
            "request_changed": old["parameters"] != new["parameters"] or old["body"] != new["body"]}


def _operation_row(key, operation):
    return {"key": key, "method": operation["method"], "path": operation["path"],
            "required": required_fields(operation)}


def _impact(project, operation_ids):
    impact = {op_id: [] for op_id in operation_ids}
    if impact:
        scenarios = ContractScenario.objects.filter(project=project).values("id", "case_id", "name", "steps").order_by("id")
        for scenario in scenarios.iterator():
            affected = {step["operation_id"] for step in scenario.pop("steps")} & impact.keys()
            for op_id in affected:
                impact[op_id].append(scenario)
    return impact


def build_diff(project, base, operations, renames):
    old_ops = base.operations if base else {}
    ids = base.operation_ids if base else {}
    moves = renames.items()
    remaining_old, remaining_new = old_ops.keys() - renames.keys(), operations.keys() - set(renames.values())
    removed = sorted(remaining_old - remaining_new)
    added = sorted(remaining_new - remaining_old)
    changed = [key for key in sorted(remaining_old & remaining_new) if old_ops[key] != operations[key]]
    impact = _impact(project, {ids[key] for key in [*removed, *changed, *renames]})
    return {
        "added": [_operation_row(key, operations[key]) for key in added],
        "removed": [{**_operation_row(key, old_ops[key]), "operation_id": ids[key], "affected": impact[ids[key]]}
                    for key in removed],
        "changed": [{**_change(key, old_ops[key], operations[key]), "operation_id": ids[key], "affected": impact[ids[key]]}
                    for key in changed],
        "renamed": [{**_change(to, old_ops[orig], operations[to]), "from": orig, "to": to,
                     "operation_id": ids[orig], "affected": impact[ids[orig]]} for orig, to in moves],
    }


def create_preview(project, user, submission, source, raw, configured_path):
    operations = parse_contract(raw)
    with transaction.atomic():
        lock_project(project)
        base = current_revision(project)
        return ContractRevision.objects.create(
            project=project, submission_id=submission.pk, commit_sha=submission.requested_sha,
            source=source, source_path=configured_path, digest=sha256(raw).hexdigest(),
            base_revision_id=base.pk if base else None, operations=operations,
            diff=build_diff(project, base, operations, {}), created_by=user,
        )


def _confirmed_mapping(base, operations, renames):
    if not isinstance(renames, list) or len(renames) > len(operations):
        raise ContractError("路径更名映射无效")
    old = base.operations if base else {}
    mapping, destinations = {}, set()
    for row in renames:
        if not isinstance(row, dict) or row.keys() != {"from", "to"}:
            raise ContractError("路径更名须明确选择旧接口和新接口")
        origin, target = row["from"], row["to"]
        if (not isinstance(origin, str) or not isinstance(target, str) or origin not in old or origin in operations
                or target in old or target not in operations or origin in mapping or target in destinations
                or old[origin]["method"] != operations[target]["method"]):
            raise ContractError("更名须一对一映射被删除和新增的同方法接口")
        mapping[origin] = target
        destinations.add(target)
    return mapping


def apply_preview(project, user, preview_id, renames):
    with transaction.atomic():
        lock_project(project)
        preview = ContractRevision.objects.filter(project=project, pk=preview_id).first()
        if not preview:
            raise ContractError("契约预览不存在", 404)
        if preview.version is not None:
            previous = [{"from": row["from"], "to": row["to"]} for row in preview.diff["renamed"]]
            if renames == previous:
                return preview
            raise ContractError("此预览已确认，无法修改原映射", 409)
        base = current_revision(project)
        if (base.pk if base else None) != preview.base_revision_id:
            raise ContractError("当前契约已更新，请重新预览差异后确认", 409)
        operations = preview.operations
        mapping = _confirmed_mapping(base, operations, renames)
        diff = build_diff(project, base, operations, mapping)
        ids = {key: pk for key, pk in (base.operation_ids.items() if base else []) if key in operations}
        ContractOperation.objects.filter(project=project, pk__in=[r["operation_id"] for r in diff["removed"]]).update(active=False)
        for move in diff["renamed"]:
            op_id = move["operation_id"]
            ContractOperation.objects.filter(project=project, pk=op_id).update(path=operations[move["to"]]["path"])
            ids[move["to"]] = op_id
        for item in diff["added"]:
            ids[item["key"]] = ContractOperation.objects.create(
                project=project, method=item["method"], path=item["path"], created_by=user,
            ).pk
        preview.operation_ids = ids
        preview.diff = diff
        preview.version = base.version + 1 if base else 1
        preview.save(update_fields=["operation_ids", "diff", "version", "updated_at"])
        return preview


def revision_json(revision, *, include_diff=False):
    if revision is None:
        return None
    result = {"id": revision.pk, "submission_id": revision.submission_id, "commit_sha": revision.commit_sha,
              "source": revision.source, "source_path": revision.source_path, "digest": revision.digest,
              "base_revision_id": revision.base_revision_id, "version": revision.version}
    if include_diff:
        result["diff"] = revision.diff
    return result


def operation_json(revision):
    return [{**_operation_row(key, revision.operations[key]), "id": op_id,
             "expected_status": revision.operations[key]["expected_status"]}
            for key, op_id in sorted(revision.operation_ids.items())] if revision else []


def sample_operation(revision, pk):
    operation = revision_operations(revision).get(pk)
    if operation is None:
        raise ContractError("此契约版本中没有该接口", 404)
    return {"operation": operation, "samples": samples(operation)}


def scenario_json(scenario):
    return {"id": scenario.pk, "name": scenario.name, "case_id": scenario.case_id,
            "version": scenario.version, "steps": scenario.steps, "updated_at": scenario.updated_at.isoformat()}


def save_scenario(project, user, pk, data):
    if data.keys() - {"name", "case_id", "steps", "version", "revision_id"}:
        raise ContractError("场景字段无效，认证信息须来自环境")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 200 or not name.strip().isprintable():
        raise ContractError("场景名称须为 1 至 200 个可显示字符")
    case_id = positive_id(data.get("case_id"), "接口用例")
    with transaction.atomic():
        lock_project(project)
        if not ManagedTestCase.objects.filter(project=project, pk=case_id, case_type="api").exists():
            raise ContractError("接口用例不存在或不属于本项目", 404)
        revision_id = data.get("revision_id")
        revision = current_revision(project) if revision_id is None else ContractRevision.objects.filter(
            project=project, pk=positive_id(revision_id, "契约版本"), version__isnull=False,
        ).first()
        if revision is None:
            raise ContractError("请先确认接口契约", 409)
        steps = normalize_steps(data.get("steps"), revision_operations(revision))
        if pk is None:
            return ContractScenario.objects.create(project=project, name=name.strip(), case_id=case_id, steps=steps, created_by=user)
        scenario = ContractScenario.objects.filter(project=project, pk=pk).first()
        if not scenario:
            raise ContractError("接口场景不存在", 404)
        if positive_id(data.get("version"), "场景版本") != scenario.version:
            raise ContractError("场景已更新，请重新读取", 409)
        scenario.name, scenario.case_id, scenario.steps = name.strip(), case_id, steps
        scenario.version += 1
        scenario.save(update_fields=["name", "case_id", "steps", "version", "updated_at"])
        return scenario
