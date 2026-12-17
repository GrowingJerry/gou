"""PM 2.4.1 project snapshots and authenticated, versioned workflow commands."""

import base64
import hashlib
import io
import json
import logging
import math
import re
import subprocess
from datetime import UTC, date, datetime, time, timedelta
from time import monotonic

from django.conf import settings
from django.contrib.auth import get_user_model
from functools import lru_cache
from pathlib import Path
from uuid import UUID, uuid4

from django.core import signing
from django.core.exceptions import RequestDataTooBig
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Q
from django.http import FileResponse
from django.utils import timezone
from playwright._impl._driver import compute_driver_executable
from requests import RequestException

from apps.core.accounts import can_manage_business, is_supervisor, manages_project
from apps.core.models import PlatformAccount, Project
from apps.core.permissions import user_can_access_project
from apps.core.utils.platform import (
    accessible_projects,
    auth_required,
    progress_projects,
    resolve_project,
)

from . import services
from .documents import revision_data
from .integrations import configuration
from .models import ActivityLog, PmCommand, PmEvidence, PmState, WorkLog
from .pm_progress import AccountNames, TaskOwners, audit_view, project_view, task_submitter, user_ref
from .pm_progress import label as name
from .resources import reply, todo_capabilities
from .worklogs import PM_STAGES, PM_STATES, actor_name, task_state, task_stage

logger = logging.getLogger(__name__)
RUNNER = Path(__file__).resolve().parent / "pm_engine" / "run.cjs"
LIFECYCLE_PHASES = json.loads(RUNNER.with_name("phases.json").read_text(encoding="utf-8"))
PHASE_KEYS = frozenset(phase["key"] for phase in LIFECYCLE_PHASES)
PROFILE = "name description basis knownAt knownEvidence start end chief lead product technical tester"
CASE = "title precondition source steps expected"
FIELDS = {
    "PROJECT_CREATE": "code memberIds phases currentPhase " + PROFILE,
    "PROJECT_EDIT": PROFILE,
    "PROJECT_PAUSE": "reason",
    "PROJECT_ARCHIVE": "evidence",
    "PROJECT_PHASE_SETTINGS": "phases currentPhase",
    "PROJECT_PHASE_COMPLETE": "phaseKey",
    "PROJECT_STAGE_SCOPE": "excludedStageIds reason",
    "STAGE_SETTINGS": "reason owner applicable start end dependencies",
    "STAGE_INPUT": "scope source contract requirement prototype location safeguards reason",
    "STAGE_START": "",
    "STAGE_PAUSE": "reason",
    "STAGE_COMPLETE": "",
    "STAGE_REOPEN": "reason",
    "CHECK_SAVE": "id contract metric description requirement prototype status missingReason",
    "ISSUE_CREATE": "title checkId kind contract metric requirement prototype missingReason raisedBy raisedAt owner due",
    "ISSUE_ACTION": "id action resolvedBy resolvedAt evidence reason conclusion",
    "DOC_LINK_SOURCE": "docType documentId revisionId",
    "DOC_SUBMIT": "docType",
    "DOC_REVIEW": "docType action conclusion",
    "DOC_OPINION": "docType text owner",
    "DOC_OPINION_ACTION": "id action docType conclusion evidence",
    "CASE_CREATE": "code " + CASE,
    "CASE_EDIT": "id reason " + CASE,
    "CASE_APPROVE": "id evidence",
    "BATCH_CREATE": "build baseline environment deliveryEvidence",
    "RESULT_SAVE": "batchId caseId result actual evidence",
    "DEFECT_CREATE": "title severity owner caseId steps evidence",
    "DEFECT_ACTION": "id action fixBuild evidence reason",
    "TASK_CREATE": "title owner ownerId stageId due confirm_add_member",
    "TASK_ACTION": "id action evidence conclusion",
    "EXTERNAL_SAVE": "organization contact scope planned handover report conclusion",
    "EXTERNAL_VERIFY": "",
    "COLLAB_CREATE": "title kind owner ownerId due confirm_add_member",
    "COLLAB_ACTION": "id action evidence conclusion",
    "IMPACT_CREATE": "sourceType title reason requester sourceReference",
    "LEGACY_IMPACT_ASSIGN": "id evidence stageId",
    "IMPACT_RESOLVE": "id decision evidence",
    "IMPACT_VERIFY": "id action conclusion",
}
ACTIONS = {
    "TASK_ACTION": "start submit withdraw verify reject",
    "DOC_REVIEW": "approve reject",
    "DOC_OPINION_ACTION": "resolve verify reject",
    "COLLAB_ACTION": "resolve verify reject",
    "IMPACT_VERIFY": "verify reject",
    "ISSUE_ACTION": "resolve verify reject reopen",
    "DEFECT_ACTION": "fix close fail reopen",
}
ATTACHABLE = {"ISSUE_CREATE", "BATCH_CREATE", "DEFECT_CREATE", "RESULT_SAVE"}
MAX_FILE = 10 * 1024 * 1024
MAX_MODEL = 16 * 1024 * 1024


class Invalid(Exception):
    def __init__(self, message, reason="VALIDATION", status=400):
        super().__init__(message)
        self.reason, self.status = reason, status


def conflict():
    return Invalid("数据已更新，请刷新后重新核对。", "CONFLICT", 409)


def actor(user, project=None, *, participating=None):
    if project is None or is_supervisor(user):
        role = "SUPERVISOR" if is_supervisor(user) else "TESTER"
    else:
        if participating is None:
            participating = user_can_access_project(user, project)
        role = "TESTER" if participating else "VIEWER"
    return {"id": user_ref(user.pk), "name": name(user), "role": role}


def dump(data):
    return json.dumps(
        data, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False
    )


def engine(**payload):
    started = monotonic()
    try:
        output = subprocess.run(
            [compute_driver_executable()[0], str(RUNNER)],
            input=dump(payload),
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=settings.PM_ENGINE_TIMEOUT_SECONDS,
        )
        result = json.loads(output.stdout)
    except subprocess.TimeoutExpired:
        logger.warning('PM engine timeout limit_seconds=%s', settings.PM_ENGINE_TIMEOUT_SECONDS)
        raise Invalid('项目流程处理超时，请刷新项目状态后用原提交标识重试。', 'TIMEOUT', 503)
    except (OSError, subprocess.SubprocessError, ValueError):
        logger.exception("Project workflow engine failed")
        raise Invalid("项目流程服务暂不可用，请稍后重试。", "UNAVAILABLE", 503)
    finally:
        logger.info('PM engine elapsed_ms=%.1f', (monotonic() - started) * 1000)
    if "reason" in result:
        reason = result["reason"]
        status = (
            403
            if reason in {"FORBIDDEN", "SELF_REVIEW", "CONTROLLED"}
            else 409
            if reason in {"READ_ONLY", "STALE", "IDEMPOTENCY"}
            else 400
        )
        raise Invalid(result["message"], reason, status)
    return result["data"]


def empty():
    return {
        "projects": [],
        "worklogs": [],
        "audit": [],
        "personalTodos": [],
        "assignees": [],
        "phaseDefinitions": [dict(phase) for phase in LIFECYCLE_PHASES],
        "processedCommands": {},
        "schema": 3,
        "revision": 0,
    }


@lru_cache(maxsize=1)
def initial_template():
    # The six stages and sixteen task identities are constant. Cache only the template;
    # owner and name are always bound from this request's current shared project.
    return engine(
        op="initialize",
        projects=[{"id": "{pk}", "name": "", "owner": "", "registeredAt": ""}],
    )[0]


def project_lead(project):
    owner = project.owner
    return {"lead": name(owner), "leadId": user_ref(owner.pk)}


def initialize(projects):
    if not projects:
        return []
    template = dump(initial_template())
    result = []
    for p in projects:
        doc = json.loads(template.replace("{pk}", str(p.pk)))
        owner = name(p.owner)
        doc.update(name=p.name, registeredAt=p.created_at.isoformat(), **project_lead(p))
        for task in doc["tasks"]:
            task["ownerId"] = user_ref(p.owner_id)
        for record in [*doc["stages"], *doc["tasks"]]:
            record["owner"] = owner
        result.append(doc)
    return result


def state_of(project):
    state = getattr(project, "pm_state", None)
    if state:
        doc = dict(state.state["project"], name=project.name, **project_lead(project))
        return doc, state.revision
    return initialize([project])[0], 0


def phase_risk(stage, now=None):
    """Calculate the live countdown and escalation level for one stage."""
    now = now or timezone.now()
    result = {
        "deadlineAt": None,
        "countdownSeconds": None,
        "nextRiskAt": None,
        "countdownDays": None,
        "riskLevel": "normal",
        "riskMessage": "",
    }
    end = stage.get("deadlineAt") or stage.get("end")
    if not end:
        return result
    try:
        if isinstance(end, str) and "T" in end:
            deadline = datetime.fromisoformat(end)
            if timezone.is_naive(deadline):
                return result
        else:
            deadline = timezone.make_aware(
                datetime.combine(date.fromisoformat(end), time(23, 59, 59)),
                timezone.get_current_timezone(),
            )
    except (TypeError, ValueError, OverflowError):
        return result
    result["deadlineAt"] = deadline.isoformat()
    if stage.get("completed") or not stage.get("applicable", True) or stage.get("status") in {"COMPLETED", "CANCELLED"}:
        return result
    seconds = (deadline.astimezone(UTC) - now.astimezone(UTC)).total_seconds()
    result["countdownSeconds"] = max(0, math.ceil(seconds))
    result["countdownDays"] = max(0, math.ceil(seconds / 86400))
    if seconds > 0:
        result["nextRiskAt"] = deadline.isoformat()
        return result
    zone = timezone.get_default_timezone()
    today = timezone.localdate(now, zone)
    overdue_days = (today - timezone.localdate(deadline, zone)).days
    result["riskLevel"] = "critical" if overdue_days >= 1 else "warning"
    if today < date.max:
        result["nextRiskAt"] = datetime.combine(today + timedelta(days=1), time.min, zone).isoformat()
    node_name = stage.get("nodeName") or "阶段节点"
    result["riskMessage"] = (
        f"{node_name}已延期 {overdue_days} 天，尚未完成"
        if result["riskLevel"] == "critical" else f"{node_name}已到截止时间，尚未完成"
    )
    return result


def project_phase_projection(doc, now=None):
    """Add current-stage, countdown and risk fields to a PM projection."""
    current = next(
        (
            stage
            for stage in doc.get("stages", [])
            if stage.get("applicable", True)
            and stage.get("status") not in {"COMPLETED", "CANCELLED"}
        ),
        None,
    )
    current_key = current.get("key") if current else None
    stages = [
        {**stage, **phase_risk(stage, now), "isCurrent": stage.get("key") == current_key}
        for stage in doc.get("stages", [])
    ]
    current_view = None
    if current:
        current_view = {"key": current.get("key"), "name": current.get("name"),
                        "status": current.get("status"), "start": current.get("start"),
                        "end": current.get("end"), **phase_risk(current, now)}
    rank = {"normal": 0, "warning": 1, "critical": 2}
    risk_level = max((row["riskLevel"] for row in stages), key=rank.get, default="normal")
    return stages, current_view, risk_level


def schedule_risk_level(lifecycle, stages, archived=False):
    if archived:
        return "normal"
    rank = {"normal": 0, "warning": 1, "critical": 2}
    return max((lifecycle, stages), key=rank.get)


def lifecycle_phase_projection(doc, now=None):
    """Project lifecycle deadline and risk fields independently of test stages."""
    current_key = doc.get("currentPhase") or "requirement"
    configured = {phase.get("key"): phase for phase in doc.get("phases", [])}
    phases = []
    now = now or timezone.now()
    for definition in LIFECYCLE_PHASES:
        key = definition["key"]
        phase = {"start": "", "end": "", "completed": False, **definition, **configured.get(key, {})}
        phase["isCurrent"] = key == current_key
        phase.update(phase_risk(phase, now))
        if not phase["isCurrent"]:
            phase.update(riskLevel="normal", riskMessage="", nextRiskAt=None)
        phases.append(phase)
    current = next((phase for phase in phases if phase["key"] == current_key), None)
    risk_level = current["riskLevel"] if current else "normal"
    return phases, current, risk_level


def personal_todos(user, projects):
    active = {
        str(pid): project for pid, project in projects.items()
        if project.get("classification") != "CONTROLLED" and not project.get("archived")
    }
    uid = user_ref(user.pk)
    pm_tasks = {pid: {task["id"]: task for task in p["tasks"]} for pid, p in active.items()}
    pm_stages = {pid: {stage["id"]: stage for stage in project.get("stages", [])}
                 for pid, project in active.items()}
    logs = WorkLog.objects.filter(
        Q(task__isnull=False) | ~Q(pm_task_id=""), project_id__in=active, voided_at__isnull=True,
    ).select_related("created_by", "task__owner").order_by("-created_at", "-pk")
    supervisor = is_supervisor(user)
    contributed = (
        set(logs.filter(created_by=user, task__isnull=False).values_list("task_id", flat=True))
        if supervisor else set()
    )
    rows, seen = [], set()
    for log in logs:
        pid = str(log.project_id)
        if log.pm_task_id:
            task = pm_tasks[pid].get(log.pm_task_id)
            if not task or not task["applicable"]:
                continue
            status = PM_STATES.get(task.get("status"))
            owned, can_review = task.get("ownerId") == uid, task["canReview"]
            task_stage_info = pm_stages[pid].get(task.get("stageId"), {})
            if task_stage_info.get("status") in {"COMPLETED", "CANCELLED"}:
                continue
            can_handle = owned and status in {"pending", "in_progress"} and task.get("canRecord", False)
            stage_key = task_stage_info.get("key", "project")
            stage = PM_STAGES.get(stage_key, stage_key)
            key = (pid, "pm", log.pm_task_id)
            title, owner = task["title"], task.get("owner") or "待分配"
            due, priority = task.get("due"), "normal"
        elif log.task_id and log.task.project_id == log.project_id:
            status = task_state(log.task)
            owned = log.task.owner_id == user.pk
            caps = todo_capabilities(log.task, user, True, supervisor, log.task_id in contributed)
            can_handle, can_review = caps["can_handle"], caps["can_review"]
            if can_review:
                status = "review"
            stage = task_stage(log.task)
            key = (pid, "todo", log.task_id)
            title, owner = log.task.title, actor_name(log.task.owner)
            due, priority = log.task.due_at, log.task.priority
        else:
            continue
        if status not in {"pending", "in_progress", "review"} or key in seen:
            continue
        if not (owned or can_review or log.created_by_id == user.pk):
            continue
        seen.add(key)
        rows.append({
            "id": log.pk, "project_id": log.project_id, "project_name": active[pid]["name"],
            "title": title, "status": status, "owner_name": owner, "due_at": due, "priority": priority,
            "todo_type": "worklog", "requires_review": status == "review", "can_review": can_review,
            "can_handle": can_handle, "stage": stage, "pm_task_id": log.pm_task_id or "",
            "task_id": None if log.pm_task_id else log.task_id,
            "source_type": "worklog", "source_id": log.pk, "worklog_id": log.pk,
        })
    return rows


def snapshot(user):
    model = empty()
    uid = user_ref(user.pk)
    participants = set(accessible_projects(user).values_list("pk", flat=True))
    team = is_supervisor(user) or bool(participants)
    projects = progress_projects(user).select_related("owner__platform_account", "pm_state").prefetch_related("members").order_by("-id")
    roles, task_ids, names, projected_projects = {}, {}, AccountNames(), {}
    for project in projects:
        doc, revision = state_of(project)
        pid = str(project.pk)
        role = actor(user, project, participating=project.pk in participants)["role"]
        if doc["classification"] == "CONTROLLED":
            role = "VIEWER"
        roles[pid] = role
        projected = project_view(doc, TaskOwners(project, names, user), uid, team, role, revision)
        if doc["classification"] == "CONTROLLED":
            model["projects"].append(projected)
            continue
        projected_stages, current_stage, stage_risk = project_phase_projection(doc)
        if projected.get("stages"):
            risk_by_key = {stage["key"]: stage for stage in projected_stages}
            if role == "SUPERVISOR":
                projected["stages"] = projected_stages
            else:
                projected["stages"] = [
                    {**stage, **{
                        key: risk_by_key.get(stage.get("key"), {}).get(key)
                        for key in ("deadlineAt", "countdownSeconds", "countdownDays", "riskLevel", "riskMessage", "nextRiskAt", "isCurrent")
                    }}
                    for stage in projected["stages"]
                ]
        projected["currentStage"] = current_stage
        phases, current_phase, lifecycle_risk = lifecycle_phase_projection(doc)
        projected["phases"] = phases
        projected["currentPhase"] = doc.get("currentPhase") or "requirement"
        projected["currentPhaseInfo"] = current_phase
        projected["riskLevel"] = schedule_risk_level(lifecycle_risk, stage_risk, projected.get("archived"))
        model["projects"].append(projected)
        projected_projects[pid] = projected
        model["revision"] += projected["revision"]
        if doc["classification"] != "CONTROLLED":
            task_ids[pid] = {task["id"] for task in projected["tasks"]}
    allowed_ids = list(task_ids)
    receipts = PmCommand.objects.filter(project_id__in=allowed_ids).order_by("-id")
    for receipt in receipts:
        pid = str(receipt.project_id)
        entry = audit_view(receipt, team, roles[pid], user.pk, task_ids[pid])
        if entry is not None:
            model["audit"].append(entry)
    if is_supervisor(user):
        model["assignees"] = [
            {"id": str(account.pk), "name": name(account), "username": account.username, "external": False}
            for account in get_user_model().objects.filter(
                is_active=True,
                platform_account__role=PlatformAccount.Role.TESTER,
                platform_account__is_fixed_admin=False,
            ).select_related("platform_account").order_by("username")
        ]
    model["personalTodos"] = personal_todos(user, {pid: p for pid, p in projected_projects.items() if roles[pid] != "VIEWER"})
    stages = {
        "configuration": "config",
        "third_party": "third",
        "delivery": "outbound",
        "system": "system",
        "acceptance": "acceptance",
        "range": "range",
    }
    logs = WorkLog.objects.filter(project_id__in=allowed_ids).select_related("created_by")
    if not team:
        logs = logs.filter(created_by=user)
    model["worklogs"] = [
        {
            "id": str(l.pk),
            "projectId": str(l.project_id),
            "stageId": f"{l.project_id}-{stages[l.stage]}"
            if l.stage in stages
            else None,
            "taskId": l.pm_task_id if l.pm_task_id in task_ids[str(l.project_id)] else None,
            "date": l.work_date.isoformat(),
            "content": l.content,
            "result": l.outcome,
            "hours": float(l.hours) if l.hours is not None else None,
            "status": "VOIDED" if l.voided_at else "ACTIVE",
            "recorderId": f"user-{l.created_by_id}" if l.created_by_id else None,
            "recorderName": actor_name(l.created_by),
        }
        for l in logs
    ]
    return {"model": model, "actor": {**actor(user), "projectRoles": roles}}


def endpoint(method):
    def decorate(view):
        from functools import wraps

        @wraps(view)
        def invoke(request, *args, **kwargs):
            if (err := auth_required(request)) is not None:
                return err
            if request.method != method:
                return reply(status=405, message="请求方式不支持")
            try:
                response = view(request, *args, **kwargs)
                response["Cache-Control"] = "private, no-store"
                return response
            except Invalid as exc:
                return reply({"reason": exc.reason}, exc.status, str(exc))
            except RequestDataTooBig:
                return reply(status=413, message="提交内容过大")

        return invoke

    return decorate


@endpoint("GET")
def read(request):
    return reply(snapshot(request.user))


def parse(raw, limit=131072):
    try:
        if len(raw) > limit:
            raise Invalid("提交内容过大")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise TypeError
    except (TypeError, ValueError, RecursionError):
        raise Invalid("请求内容无效，须为 JSON 对象")
    return result


def validate_phases(phases):
    if not isinstance(phases, list) or len(phases) > len(PHASE_KEYS):
        raise Invalid("项目阶段列表无效")
    seen = set()
    for phase in phases:
        if not isinstance(phase, dict) or phase.keys() - {
            "key", "name", "start", "end", "deadlineAt", "nodeName", "completed"
        }:
            raise Invalid("阶段包含未定义的字段")
        key = phase.get("key")
        if not isinstance(key, str) or key not in PHASE_KEYS or key in seen:
            raise Invalid("项目阶段标识无效或重复")
        seen.add(key)
        for field in ("name", "nodeName"):
            if field in phase:
                value = phase[field]
                if not isinstance(value, str) or not value.strip() or len(value) > 120 or "\x00" in value:
                    raise Invalid("阶段或节点名称无效")
        if "completed" in phase and type(phase["completed"]) is not bool:
            raise Invalid("阶段节点完成标记无效")
        for field in ("start", "end", "deadlineAt"):
            value = phase.get(field, "")
            if value == "":
                continue
            try:
                if field == "deadlineAt" or field == "start" and isinstance(value, str) and "T" in value:
                    if not isinstance(value, str) or "T" not in value or timezone.is_naive(datetime.fromisoformat(value)):
                        raise ValueError
                elif date.fromisoformat(value).isoformat() != value:
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                raise Invalid("项目阶段日期或截止时刻无效")


def validate_phase_schedule(doc):
    for phase in doc["phases"]:
        if phase["start"] and phase["deadlineAt"]:
            start = datetime.fromisoformat(phase["start"])
            if timezone.is_naive(start):
                start = timezone.make_aware(start)
            if datetime.fromisoformat(phase["deadlineAt"]) < start:
                raise Invalid("阶段截止时间不能早于阶段开始时间")


def validate(cmd):
    if set(cmd) - {"id", "projectId", "stageId", "type", "data", "expectedRevision"}:
        raise Invalid("命令包含未定义的字段")
    try:
        cmd["id"] = str(UUID(cmd["id"]))
    except (KeyError, ValueError, TypeError, AttributeError):
        raise Invalid("操作 ID 无效")
    kind, data, rev = cmd.get("type"), cmd.get("data"), cmd.get("expectedRevision")
    if not isinstance(kind, str) or kind not in FIELDS:
        raise Invalid("该操作不可通过项目办理接口提交", "UNKNOWN_COMMAND")
    if type(rev) is not int or rev < 0:
        raise Invalid("缺少有效的项目版本")
    if not isinstance(data, dict) or set(data) - set(FIELDS[kind].split()):
        raise Invalid("表单包含未定义的业务字段")
    project_id, stage = cmd.get("projectId"), cmd.get("stageId")
    if kind == "PROJECT_CREATE":
        if project_id is not None or stage is not None or rev:
            raise Invalid("新建项目不可指定既有项目、阶段或版本")
    elif not isinstance(project_id, str) or not re.fullmatch(
        r"[1-9][0-9]{0,17}", project_id
    ):
        raise Invalid("项目 ID 无效")
    if stage is not None and (not isinstance(stage, str) or len(stage) > 128):
        raise Invalid("阶段 ID 无效")
    if (kind.startswith("PROJECT_PHASE_") or kind == "PROJECT_STAGE_SCOPE") and stage is not None:
        raise Invalid("项目生命周期配置属于项目本身")
    if "projectId" in data and data["projectId"] != project_id:
        raise Invalid("表单项目与请求不一致")
    for key, v in data.items():
        if key == "phases":
            validate_phases(v)
            continue
        elif key == "memberIds":
            ok = (
                isinstance(v, list)
                and len(v) <= 100
                and all(
                    (type(item) is int and item > 0)
                    or (isinstance(item, str) and re.fullmatch(r"[1-9][0-9]{0,17}", item))
                    for item in v
                )
                and len({str(item) for item in v}) == len(v)
            )
        elif key in {"applicable", "taskSubmitIntent", "confirm_add_member"}:
            ok = type(v) is bool
        elif key in {"currentPhase", "phaseKey"}:
            ok = isinstance(v, str) and v in PHASE_KEYS
        elif key == "hours":
            ok = (
                v is None
                or v == ""
                or type(v) in (float, int)
                and -24 <= v <= 24
                and math.isfinite(v)
            )
        elif key in {"dependencies", "excludedStageIds"}:
            ok = (
                isinstance(v, list)
                and len(v) <= 6
                and all(isinstance(s, str) and len(s) < 128 for s in v)
            )
        elif key in {"stageId", "taskId"} and v is None:
            ok = True
        else:
            ok = isinstance(v, str) and len(v) <= 12000 and "\x00" not in v
        if not ok:
            raise Invalid("字段格式无效：" + key)
        if key in {"due", "start", "end", "planned", "date"} and v:
            try:
                if kind == "STAGE_SETTINGS" and key in {"start", "end"} and "T" in v:
                    if timezone.is_naive(datetime.fromisoformat(v)):
                        raise ValueError
                elif date.fromisoformat(v).isoformat() != v:
                    raise ValueError
            except ValueError:
                raise Invalid("日期格式无效：" + key)
    if (
        kind in ACTIONS
        and (data.get("action") is not None or kind != "IMPACT_VERIFY")
        and data.get("action") not in ACTIONS[kind].split()
    ):
        raise Invalid("操作类型无效")
    if (
        kind.startswith("PROJECT_")
        and "name" in data
        and len(data["name"]) > Project._meta.get_field("name").max_length
    ):
        raise Invalid("项目名称最多 200 字符")
    return kind, data, rev


def unpack(request):
    if request.content_type == "multipart/form-data":
        if (
            set(request.POST) != {"command"}
            or len(request.POST.getlist("command")) != 1
            or set(request.FILES) != {"attachment"}
            or len(request.FILES.getlist("attachment")) != 1
        ):
            raise Invalid("附件表单格式无效")
        cmd = parse(request.POST["command"])
        file = request.FILES["attachment"]
        if cmd.get("type") not in ATTACHABLE or not 0 < file.size <= MAX_FILE:
            raise Invalid("该操作不接受此附件或文件超过 10 MB")
        if re.search(r"\.(exe|bat|cmd|sh|js|html|svg)$", file.name, re.IGNORECASE):
            raise Invalid("不接受可执行附件")
        return cmd, (file.name, file.read(MAX_FILE + 1))
    if request.content_type != "application/json":
        raise Invalid("请提交 JSON 或附件表单")
    return parse(request.body), None


def require_command_role(user, project, cmd):
    kind, action = cmd["type"], cmd["data"].get("action")
    if kind == "TASK_ACTION" and action in ("verify", "reject"):
        # 主管负责跨项目审核任务状态，不要求先成为项目成员。
        if not can_manage_business(user, project):
            raise Invalid("此操作需要测试主管权限", "FORBIDDEN", 403)
        return
    review = kind in {
        "PROJECT_PHASE_COMPLETE",
        "PROJECT_PAUSE", "PROJECT_ARCHIVE", "STAGE_START", "STAGE_PAUSE", "STAGE_COMPLETE", "STAGE_REOPEN",
        "CASE_APPROVE", "DOC_REVIEW", "DOC_OPINION",
        "EXTERNAL_VERIFY", "IMPACT_VERIFY",
    } or action in {"verify", "reject", "reopen", "close", "fail"}
    if review and not is_supervisor(user):
        raise Invalid("此操作需要测试主管权限", "FORBIDDEN", 403)
    if kind in {"ISSUE_CREATE", "DEFECT_CREATE"} and not is_supervisor(user):
        if cmd["data"].get("owner", "").strip() not in {"", user.get_username(), name(user)}:
            raise Invalid("只有测试主管可向他人派发整改事项", "FORBIDDEN", 403)
    if (kind in {"TASK_CREATE", "COLLAB_CREATE"}
            or kind == "STAGE_SETTINGS" and "owner" in cmd["data"]) and not is_supervisor(user):
        raise Invalid("任务派发仅限测试主管", "FORBIDDEN", 403)
    if kind in {"PROJECT_EDIT", "PROJECT_PHASE_SETTINGS", "PROJECT_STAGE_SCOPE", "STAGE_SETTINGS", "LEGACY_IMPACT_ASSIGN"} and not (
        is_supervisor(user) or project.owner_id == user.pk or project.members.filter(pk=user.pk).exists()
    ):
        raise Invalid("此操作需要当前项目管理权限", "FORBIDDEN", 403)


def assigned_task(user, doc, cmd, owners):
    task = next((t for t in doc["tasks"] if t["id"] == cmd["data"].get("id")), None)
    ref = owners.resolve(task) if task else None
    mine = ref == user_ref(user.pk)
    withdrawing = task and cmd['data']['action'] == 'withdraw' and task_submitter(task) == user_ref(user.pk)
    if not task or not (mine or withdrawing or is_supervisor(user)):
        raise Invalid("任务不存在或不可见", "NOT_FOUND", 404)
    if cmd["data"]["action"] in ("start", "submit") and not mine:
        raise Invalid("仅任务负责人可接收或提交", "FORBIDDEN", 403)
    if cmd.get("stageId") and task.get("stageId") != cmd["stageId"]:
        raise Invalid("任务不属于当前阶段")
    return task, ref


def authorize_stage_record(user, project, doc, cmd, owners):
    kind, data = cmd["type"], cmd["data"]
    source = {
        "CHECK_SAVE": ("checks", "id"), "ISSUE_CREATE": ("checks", "checkId"),
        "ISSUE_ACTION": ("issues", "id"), "DEFECT_ACTION": ("defects", "id"),
        "IMPACT_RESOLVE": ("impacts", "id"), "COLLAB_ACTION": ("items", "id"),
        "DOC_OPINION_ACTION": ("opinions", "id"),
    }.get(kind)
    if not source or not data.get(source[1]) or manages_project(user, project) or project.owner_id == user.pk or project.members.filter(pk=user.pk).exists():
        return
    stage = next((s for s in doc["stages"] if s["id"] == cmd.get("stageId")), {})
    if source[0] == "opinions":
        document = next((d for d in stage.get("docs", []) if d["type"] == data.get("docType")), {})
        rows = document.get("opinions", [])
    elif source[0] == "items":
        rows = stage.get("external", {}).get("items", [])
    else:
        rows = stage.get(source[0], [])
    row = next((r for r in rows if r["id"] == data[source[1]]), None)
    if not row or not owners.related(row, user_ref(user.pk)):
        if row and is_supervisor(user):
            raise Invalid("无权办理他人的事项", "FORBIDDEN", 403)
        raise Invalid("记录不存在或不可见", "NOT_FOUND", 404)


def lead_fields(project, data):
    lead = project_lead(project)
    if data.get("lead", "").strip() not in {"", lead["lead"], project.owner.username}:
        raise Invalid("项目负责人须与实际负责人账号一致")
    return {**data, **lead}


def project_members_for_create(user, data):
    raw_ids = data.get("memberIds", [])
    if not raw_ids:
        return []
    if not is_supervisor(user):
        raise Invalid("只有测试主管可以在创建项目时分配测试人员", "FORBIDDEN", 403)
    ids = [int(item) for item in raw_ids]
    members = list(
        get_user_model()
        .objects.filter(
            pk__in=ids,
            is_active=True,
            platform_account__role=PlatformAccount.Role.TESTER,
            platform_account__is_fixed_admin=False,
        )
        .distinct()
    )
    if len(members) != len(ids):
        raise Invalid("只能分配有效的测试人员账号")
    return sorted(members, key=lambda item: ids.index(item.pk))


def existing(user, cmd, fp):
    seen = (
        PmCommand.objects.filter(request_id=cmd["id"]).select_related("project").first()
    )
    if seen:
        if seen.actor_id != user.pk or seen.fingerprint != fp:
            raise Invalid("操作 ID 已用于其他提交", "IDEMPOTENCY", 409)
        if not user_can_access_project(user, seen.project):
            raise Invalid("项目不存在", "NOT_FOUND", 404)
        require_command_role(user, seen.project, cmd)
        doc, _ = state_of(seen.project)
        if doc["classification"] == "CONTROLLED":
            raise Invalid("受控项目仅提供目录", "CONTROLLED", 403)
        owners = TaskOwners(seen.project, operator=user)
        if cmd["type"] == "TASK_ACTION":
            assigned_task(user, doc, cmd, owners)
        else:
            authorize_stage_record(user, seen.project, doc, cmd, owners)
        return str(seen.project_id)


SOURCE_KINDS = {
    "PLAN": "STP",
    "SPEC": "STD",
    "OUTLINE": "STO",
    "RECORD": "STREC",
    "REPORT": "STR",
}


def verified_document(user, cmd, expected):
    project = resolve_project(user, cmd["projectId"])
    if not project:
        raise Invalid("项目不存在", "NOT_FOUND", 404)
    current, rev = state_of(project)
    if current["classification"] == "CONTROLLED":
        raise Invalid("受控项目不能在平台关联业务资料", "CONTROLLED", 403)
    if current["archived"]:
        raise Invalid("归档项目只读", "READ_ONLY", 409)
    if rev != expected:
        raise conflict()
    stage = next((s for s in current["stages"] if s["id"] == cmd.get("stageId")), None)
    values = cmd["data"]
    kind = values.get("docType")
    doc_id = values.get("documentId", "")
    revision = values.get("revisionId", "")
    if (
        not stage
        or kind not in SOURCE_KINDS
        or not any(d["type"] == kind for d in stage["docs"])
    ):
        raise Invalid("文档类型或阶段不适用")
    if not all(
        isinstance(x, str) and re.fullmatch("[1-9][0-9]{0,14}", x)
        for x in (doc_id, revision)
    ):
        raise Invalid("来源文档及修订须为有效编号")
    try:
        remote, base, _ = configuration(project, "tdsp")
    except (ValueError, TypeError, AttributeError):
        raise Invalid("当前项目尚未配置文档助手来源", "SOURCE_UNCONFIGURED", 409)
    try:
        raw = services.fetch(
            f"{base}/api/documents/{doc_id}", params={"revisionId": int(revision)}
        )
        data = revision_data(raw, str(remote), doc_id)
        if (
            not data
            or str(data["document"].get("stageId")) != str(remote)
            or data.get("selectedRevisionId") != int(revision)
        ):
            raise Invalid("文档归属或修订不匹配，未关联。", "SOURCE_MISMATCH", 409)
        selected, document, template = (
            data["selectedRevision"],
            data["document"],
            data["template"],
        )
        if not isinstance(selected, dict) or not isinstance(template, dict):
            raise TypeError
        if (
            selected.get("id") != int(revision)
            or SOURCE_KINDS[kind] != document.get("documentType")
            or SOURCE_KINDS[kind] != template.get("documentType")
        ):
            raise Invalid("来源文档类型或修订与阶段要求不一致", "SOURCE_MISMATCH", 409)
        if (
            type(template.get("id")) is not int
            or type(template.get("version")) is not int
            or not isinstance(template.get("name"), str)
            or not template["name"].strip()
        ):
            raise ValueError
        writer = selected.get("revisionBy") or ""
        label = selected.get("versionLabel") or str(revision)
        if not isinstance(writer, str) or not isinstance(label, str):
            raise TypeError
        # TDSP exposes textual revision authors, not platform user IDs. Capture
        # all matching identities and preserve the original label for later reviews.
        return {
            "sourceRef": f"tdsp:{remote}:{doc_id}",
            "sourceRevisionId": int(revision),
            "sourceLabel": label[:200],
            "sourceAuthor": writer.strip()[:200],
            "template": f"{template['name'][:200]} / v{template['version']}",
            "templateId": template["id"],
            "templateVersion": template["version"],
        }
    except (ValueError, KeyError, TypeError, AttributeError, RequestException):
        raise Invalid(
            "未能核验文档助手的真实修订，请稍后重试。", "SOURCE_UNAVAILABLE", 502
        )


@transaction.atomic
def create_project(user, cmd, *, platform_fields=None):
    """Create the shared project, workflow draft and retry receipt together."""
    kind, data, _ = validate(cmd)
    if kind != "PROJECT_CREATE" or not user or not user.is_authenticated or not user.is_active:
        raise Invalid("只有有效登录用户可以创建项目", "FORBIDDEN", 403)
    # Keep historical PM fingerprints valid for retries after deployment.
    inputs = [cmd, None] if platform_fields is None else [cmd, platform_fields]
    fingerprint = hashlib.sha256(dump(inputs).encode()).hexdigest()
    if previous := existing(user, cmd, fingerprint):
        return previous
    title = data.get("name", "").strip()
    code = data.get("code", "").strip()
    if not title or not code and (platform_fields is None or "code" in data):
        raise Invalid("项目编号和名称不能为空")
    if re.fullmatch("PRJ-[1-9][0-9]*", code):
        raise Invalid("PRJ-数字为平台既有项目保留编号")
    members = project_members_for_create(user, data)
    project = Project.objects.create(owner=user, created_by=user, name=title, **(platform_fields or {}))
    if members:
        project.members.add(*members)
    outgoing = {k: v for k, v in cmd.items() if k != "expectedRevision"}
    workflow_data = {key: value for key, value in data.items() if key != "memberIds"}
    outgoing["data"] = lead_fields(project, {**workflow_data, "name": title, "code": code or f"PRJ-{project.pk}"})
    result = engine(op="dispatch", model=empty(), command=outgoing, actor=actor(user),
                    now=project.created_at.isoformat(), newId=str(project.pk))
    doc, = result["projects"]
    validate_phase_schedule(doc)
    audit, = result["audit"]
    PmState.objects.create(project=project, revision=1, code=doc["code"], state={"project": doc})
    PmCommand.objects.create(project=project, actor=user, request_id=cmd["id"], fingerprint=fingerprint, audit=audit)
    ActivityLog.objects.create(project=project, actor=user, created_by=user, module="projects", action="create",
                               target=title, detail={"environments": project.environments, "member_ids": [member.pk for member in members]})
    if members:
        ActivityLog.objects.create(
            project=project,
            actor=user,
            created_by=user,
            module="project-members",
            action="create-assignment",
            target=title,
            detail={"member_ids": [member.pk for member in members], "command_id": cmd["id"]},
        )
    return str(project.pk)


def write(user, cmd, attachment):
    kind, data, expected = validate(cmd)
    if kind == "PROJECT_CREATE":
        return create_project(user, cmd)
    fp = hashlib.sha256(
        dump(
            [
                cmd,
                [attachment[0], hashlib.sha256(attachment[1]).hexdigest()]
                if attachment
                else None,
            ]
        ).encode()
    ).hexdigest()
    # A successful retry never depends on upstream availability. A fresh lookup
    # never blocks concurrent local writers while the external service responds.
    proof = None
    if kind == "DOC_LINK_SOURCE":
        if previous := existing(user, cmd, fp):
            return previous
        proof = verified_document(user, cmd, expected)
    with transaction.atomic():
        if previous := existing(user, cmd, fp):
            return previous
        model = empty()
        project = (
            Project.objects.select_for_update().filter(pk=cmd["projectId"]).first()
        )
        if not project or not user_can_access_project(user, project):
            raise Invalid("项目不存在", "NOT_FOUND", 404)
        if previous := existing(user, cmd, fp):
            return previous
        require_command_role(user, project, cmd)
        doc, revision = state_of(project)
        if doc["classification"] == "CONTROLLED":
            raise Invalid("受控项目仅提供目录", "CONTROLLED", 403)
        if doc.get("archived"):
            raise Invalid("归档项目只读", "READ_ONLY", 409)
        owners = TaskOwners(project, operator=user)
        if kind == "TASK_ACTION":
            task, ref = assigned_task(user, doc, cmd, owners)
            task["ownerId"] = ref
        else:
            authorize_stage_record(user, project, doc, cmd, owners)
        model["projects"] = [doc]
        model["revision"] = revision
        if revision != expected:
            raise conflict()
        outgoing = {k: v for k, v in cmd.items() if k != "expectedRevision"}
        if kind == "PROJECT_EDIT":
            outgoing["data"] = lead_fields(project, data)
        elif kind == "TASK_CREATE" or (kind == "COLLAB_CREATE" and "ownerId" in data):
            ref = owners.resolve(data, assigning=True)
            assignee = owners.assignees.get(ref)
            if not assignee or not assignee.is_active:
                raise Invalid("请选择当前项目唯一且有效的负责人账号")
            if project.owner_id != assignee.pk and not project.members.filter(pk=assignee.pk).exists():
                if not is_supervisor(user):
                    raise Invalid("不可通过分派变更成员", "FORBIDDEN", 403)
                if data.get('confirm_add_member') is not True:
                    raise Invalid("负责人不在项目中，请确认加入项目并分派", "MEMBERSHIP_CONFIRMATION_REQUIRED", 409)
                project.members.add(assignee)
                ActivityLog.objects.create(
                    project=project, actor=user, created_by=user, module='project-members',
                    action='add-on-assign', target=assignee.username,
                    detail={'user_id': assignee.pk, 'command_id': cmd['id'], 'confirmed': True, 'task_title': data.get('title', '')[:200]},
                )
            outgoing["data"] = {**data, "ownerId": ref, "owner": name(assignee)}
        elif kind in {"ISSUE_CREATE", "DEFECT_CREATE"} and not is_supervisor(user):
            outgoing["data"] = {**data, "ownerId": user_ref(user.pk), "owner": name(user)}
        if proof is not None:
            from django.contrib.auth import get_user_model
            from django.db.models import Q

            contributors = {actor(user)["id"]}
            author = proof["sourceAuthor"].casefold()
            if author:
                accounts = (
                    get_user_model()
                    .objects.filter(
                        Q(pk=project.owner_id)
                        | Q(member_projects=project)
                        | Q(platform_account__role="supervisor")
                        | Q(platform_account__is_fixed_admin=True)
                    )
                    .distinct()
                )
                for person in accounts:
                    if author in {name(person).casefold(), person.username.casefold()}:
                        contributors.add(actor(person)["id"])
            outgoing["data"] = {**data, **proof, "contributors": sorted(contributors)}
        if attachment:
            evidence = PmEvidence.objects.create(
                id=uuid4(), project=project, name=attachment[0], content=attachment[1]
            )
            outgoing["data"] = {
                **outgoing["data"],
                "attachmentId": str(evidence.id),
                "attachmentName": evidence.name,
            }
        try:
            next_model = engine(
                op="dispatch",
                model=model,
                command=outgoing,
                actor=actor(user, project, participating=True),
                now=timezone.now().isoformat(),
                newId=str(project.pk),
            )
        except Invalid as exc:
            if exc.reason == "GATE_BLOCKED" and not is_supervisor(user):
                raise Invalid("项目级办理条件尚未满足，请联系项目负责人核对。", exc.reason, exc.status) from exc
            raise
        (doc,) = next_model["projects"]
        if kind == "PROJECT_PHASE_SETTINGS":
            validate_phase_schedule(doc)
        (audit,) = next_model["audit"]
        state = {"project": doc}
        if len(dump(state).encode()) > MAX_MODEL:
            raise Invalid("项目数据超过容量上限", "CAPACITY", 413)
        if revision:
            if (
                PmState.objects.filter(project=project, revision=expected).update(
                    revision=revision + 1, state=state
                )
                != 1
            ):
                raise conflict()
        else:
            PmState.objects.create(
                project=project, revision=1, code=doc["code"], state=state
            )
        if kind == "PROJECT_EDIT":
            project.name = doc["name"]
            project.save(update_fields=["name", "updated_at"])
        PmCommand.objects.create(
            project=project,
            actor=user,
            request_id=cmd["id"],
            fingerprint=fp,
            audit=audit,
        )
        return str(project.pk)


@endpoint("POST")
def command(request):
    cmd, attachment = unpack(request)
    try:
        project_id = write(request.user, cmd, attachment)
    except IntegrityError:
        # A concurrent duplicate create can win on either the project or receipt unique key.
        try:
            project_id = write(request.user, cmd, attachment)
        except IntegrityError:
            raise Invalid(
                "项目名称、编号或操作 ID 已存在，请刷新后重试。", "CONFLICT", 409
            )
    except OperationalError as exc:
        if "locked" in str(exc).lower():
            raise conflict()
        raise
    return reply({**snapshot(request.user), "projectId": project_id})


@endpoint("GET")
def attachment(request, project_id, key):
    project = resolve_project(request.user, project_id)
    if (
        project
        and getattr(project, "pm_state", None)
        and project.pm_state.state["project"]["classification"] == "CONTROLLED"
    ):
        raise Invalid("附件不存在", "NOT_FOUND", 404)
    if not project:
        raise Invalid("附件不存在", "NOT_FOUND", 404)
    item = PmEvidence.objects.filter(project=project, pk=key).first()
    if not item:
        raise Invalid("附件不存在", "NOT_FOUND", 404)
    response = FileResponse(
        io.BytesIO(bytes(item.content)),
        as_attachment=True,
        filename=item.name,
        content_type="application/octet-stream",
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


BACKUP_SALT = "test-mgmt.pm.backup.v1"
BACKUP_FORMAT = "pm-platform-v1"
BACKUP_LIMIT = 60 * 1024 * 1024


@endpoint("GET")
def backup(request):
    # Project participants can export their own snapshot. Restoring one remains
    # supervisor-only because the snapshot can replace assignment and review state.
    with transaction.atomic():
        project_ids = accessible_projects(request.user).order_by().values("pk")
        query = Project.objects.filter(pk__in=project_ids).order_by("pk").select_for_update()
        projects = []
        files = []
        size = 0
        for project in query:
            doc, rev = state_of(project)
            if doc["classification"] == "CONTROLLED":
                continue
            size += len(dump(doc).encode())
            if size > BACKUP_LIMIT // 2:
                raise Invalid("备份超过 60 MB，请缩减项目资料后重试", "CAPACITY", 413)
            projects.append({"id": str(project.pk), "state": doc, "revision": rev})
            for item in PmEvidence.objects.filter(project=project).iterator(
                chunk_size=1
            ):
                size += len(item.content) * 2
                if size > BACKUP_LIMIT // 2:
                    raise Invalid("备份超过 60 MB，请缩减附件后重试", "CAPACITY", 413)
                files.append(
                    {
                        "id": str(item.pk),
                        "projectId": str(project.pk),
                        "name": item.name,
                        "bytes": base64.b64encode(item.content).decode("ascii"),
                    }
                )
    if not projects:
        raise Invalid("无可备份的项目", "FORBIDDEN", 403)
    signed = signing.dumps(
        {"user": request.user.pk, "projects": projects, "files": files},
        salt=BACKUP_SALT,
        compress=False,
    )
    result = reply({"format": BACKUP_FORMAT, "signed": signed})
    result["Cache-Control"] = "no-store"
    return result


def restore_data(request, payload, versions):
    if (
        not isinstance(payload, dict)
        or payload.get("format") != BACKUP_FORMAT
        or not isinstance(payload.get("signed"), str)
        or not isinstance(versions, dict)
    ):
        raise Invalid("不是有效的平台项目备份")
    try:
        data = signing.loads(payload["signed"], salt=BACKUP_SALT)
    except (ValueError, signing.BadSignature):
        raise Invalid("备份签名无效，未恢复任何数据。", "INVALID_BACKUP")
    if data["user"] != request.user.pk:
        raise Invalid("不能使用其他账号的备份", "FORBIDDEN", 403)
    with transaction.atomic():
        file_scopes = {}
        for entry in data["projects"]:
            pk = entry["id"]
            project = Project.objects.select_for_update().filter(pk=pk).first()
            if not project or not manages_project(request.user, project):
                raise Invalid("项目不存在或无管理权限", "FORBIDDEN", 403)
            current, rev = state_of(project)
            doc = dict(entry["state"], **project_lead(project))
            if current["classification"] == "CONTROLLED" or doc["classification"] == "CONTROLLED":
                raise Invalid("受控项目不可恢复", "CONTROLLED", 403)
            file_scopes[pk] = not current.get("archived")
            expected = versions.get(pk)
            if type(expected) is not int or expected != rev:
                raise conflict()
            if current.get("archived"):
                if current == doc:
                    continue
                raise Invalid("归档或受控项目只读", "READ_ONLY", 409)
            state = {"project": doc}
            if rev:
                if not PmState.objects.filter(project=project, revision=rev).update(
                    revision=rev + 1, state=state
                ):
                    raise conflict()
            else:
                PmState.objects.create(
                    project=project, code=doc["code"], revision=1, state=state
                )
            project.name = doc["name"]
            project.save(update_fields=["name", "updated_at"])
            key = uuid4()
            audit = {
                "id": f"audit-{key}",
                "commandId": str(key),
                "type": "BACKUP_RESTORE",
                "at": timezone.now().isoformat(),
                "actor": name(request.user),
                "role": "SUPERVISOR",
                "projectId": pk,
                "stageId": None,
                "objectId": pk,
                "action": "核验并恢复签名备份",
                "before": {"revision": rev},
                "after": {"revision": rev + 1},
                "details": {"sourceRevision": entry["revision"]},
            }
            PmCommand.objects.create(
                request_id=key,
                project=project,
                actor=request.user,
                fingerprint=hashlib.sha256(payload["signed"].encode()).hexdigest(),
                audit=audit,
            )
        for file in data["files"]:
            if file["projectId"] not in file_scopes:
                raise Invalid("附件不属于本次恢复项目", "FORBIDDEN", 403)
            if not file_scopes[file["projectId"]] and not PmEvidence.objects.filter(pk=file["id"]).exists():
                raise Invalid("归档项目附件只读", "READ_ONLY", 409)
            item, created = PmEvidence.objects.get_or_create(
                id=file["id"],
                defaults={
                    "project_id": int(file["projectId"]),
                    "name": file["name"],
                    "content": base64.b64decode(file["bytes"], validate=True),
                },
            )
            if not created and (
                str(item.project_id) != file["projectId"]
                or item.name != file["name"]
                or base64.b64encode(item.content).decode("ascii") != file["bytes"]
            ):
                raise Invalid("附件归属或摘要不一致", "INVALID_BACKUP")


@endpoint("POST")
def restore(request):
    if not is_supervisor(request.user):
        raise Invalid("恢复备份需要测试主管权限", "FORBIDDEN", 403)
    body = parse(request.read(BACKUP_LIMIT + 1), BACKUP_LIMIT)
    try:
        restore_data(request, body.get("backup"), body.get("expectedRevisions"))
    except IntegrityError:
        raise conflict()
    except OperationalError as exc:
        if "locked" in str(exc).lower():
            raise conflict()
        raise
    return reply(snapshot(request.user))
