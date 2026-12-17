import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, F, Sum
from django.utils import timezone

from apps.core.accounts import is_supervisor
from apps.core.models import Project
from apps.core.permissions import can_operate_project
from apps.core.utils.platform import (
    auth_required,
    json_row,
    operating_projects,
    parse_json,
    progress_projects,
    resolve_project,
)

from .models import TestPlan, TodoItem, WORK_STAGES, WorkLog
from .pm_progress import AccountNames, TaskOwners, owns_pm_task, project_tasks, task_progress, task_scope, user_ref
from .project_policy import business_projects, project_policy
from .resources import audit, can_manage, reply


PAGE_SIZE = 30
EXPORT_LIMIT = 3000
FIELDS = ("work_date", "stage", "hours", "content", "outcome", "original", "version",
          "created_at", "updated_at", "voided_at", "void_reason", "task_id", "pm_task_id", "pm_task_title")
TASK_STATES = {"pending": "待接收", "in_progress": "进行中", "review": "待独立验证",
               "verified": "已验证完成"}
PM_STATES = {"TODO": "pending", "IN_PROGRESS": "in_progress", "IN_REVIEW": "review", "DONE": "verified"}
PM_STAGES = {"config": "configuration", "third": "third_party", "outbound": "delivery"}


def signed_date(value):
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("日期格式无效")
    return date.fromisoformat(value)


def positive_id(value):
    if type(value) is not int or not 0 < value < 2**31:
        raise ValueError("关联编号无效")
    return value


def text(data, key, label, limit, required=True):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value.strip()) > limit or (required and not value.strip()):
        raise ValueError(f"{label}不能为空或超过 {limit} 字" if required else f"{label}不能超过 {limit} 字")
    return value.strip()


def task_stage(task):
    stage = task.payload.get("stage")
    return stage if isinstance(stage, str) and stage in WORK_STAGES else "project"


def task_state(task):
    if task.status == "verified":
        return "verified"
    if task.status == "done":
        return "done"
    if task.payload.get("requires_review") or task.status == "review":
        return "review"
    return "in_progress" if task.status == "in_progress" else "pending"


def actor_name(user):
    return (user.get_full_name() or user.username) if user else "已注销账号"


def can_handle(user, project, person_id):
    return person_id == user.pk or can_manage(user, project)


def log_fields(log):
    return json_row(log, FIELDS) | {"hours": str(log.hours) if log.hours is not None else None}


class WorkLogRows:
    """Project historical links against current task ownership without altering the audit trail."""

    def __init__(self, user):
        self.user = user
        self.visible_project_ids = set(progress_projects(user).values_list('pk', flat=True))
        self.names = AccountNames()
        self.pm_statuses = {}

    def remember_pm_tasks(self, project, tasks):
        self.pm_statuses[project.pk] = {t['id']: (PM_STATES.get(t.get('status'), ''), t['title']) for t in tasks}

    def pm_links(self, project):
        if project.pk not in self.pm_statuses:
            from .pm import state_of
            owners = TaskOwners(project, self.names, self.user)
            self.remember_pm_tasks(project, project_tasks(state_of(project)[0], owners, user_ref(self.user.pk),
                                                          project.pk in self.visible_project_ids, 'VIEWER'))
        return self.pm_statuses[project.pk]

    def scoped_links(self, fields, project, todo_ids):
        if fields.get("task_id") and fields["task_id"] not in todo_ids:
            fields["task_id"] = None
        if fields.get("pm_task_id") or fields.get("pm_task_title"):
            link = self.pm_links(project).get(fields.get("pm_task_id"))
            if link is None:
                fields.update(pm_task_id="", pm_task_title="")
            elif 'pm_task_title' in fields:
                fields['pm_task_title'] = link[1]
        return fields

    def __call__(self, log, *, writable, detail=False):
        task = log.task
        if task and (task.project_id != log.project_id or task.project_id not in self.visible_project_ids):
            task = None
        result = self.scoped_links(log_fields(log), log.project, {task.pk} if task else ())
        pm_status = ""
        if result['pm_task_id']:
            pm_status = self.pm_links(log.project)[result['pm_task_id']][0]
        result.update(person=actor_name(log.created_by), person_id=log.created_by_id, project_name=log.project.name,
                      task=task.title if task else result["pm_task_title"], task_status=task_state(task) if task else pm_status,
                      can_edit=writable and not log.voided_at and can_handle(self.user, log.project, log.created_by_id))
        if detail:
            prior_ids = {c['before'].get('task_id') for c in log.corrections} - {None}
            todo_ids = set(visible(TodoItem.objects.filter(project=log.project, pk__in=prior_ids), self.user, "owner")
                           .values_list("pk", flat=True))
            result["corrections"] = [c | {"before": self.scoped_links(c['before'].copy(), log.project, todo_ids)}
                                     for c in log.corrections]
        return result


def visible(qs, user, identity):
    return qs.filter(project__in=progress_projects(user))


def for_write(qs, user, project, identity):
    qs = qs.filter(project=project)
    return qs if can_manage(user, project) else qs.filter(**{identity: user})


def read_fields(data, project, user, existing=None):
    work_date = signed_date(data.get("work_date"))
    if work_date > timezone.localdate():
        raise ValueError("工作日期不能晚于今天")
    stage = data.get("stage")
    if not isinstance(stage, str) or stage not in WORK_STAGES:
        raise ValueError("请选择所属阶段")
    if "task_id" not in data:
        raise ValueError("请选择关联任务或明确不关联")
    task = None
    if data["task_id"] is not None:
        task_id = positive_id(data["task_id"])
        tasks = for_write(TodoItem.objects.all(), user, project, "owner")
        task = tasks.filter(pk=task_id).first()
        if not task or task_stage(task) != stage:
            raise ValueError("关联任务不在当前项目或阶段内")
        if existing and existing.created_by_id != user.pk and existing.task_id != task_id and task.owner_id != existing.created_by_id:
            raise ValueError("不能将记录关联到其他成员的任务")
    pm_task_id = data.get("pm_task_id", "")
    pm_task_title = ""
    if not isinstance(pm_task_id, str) or len(pm_task_id) > 128 or (pm_task_id and task):
        raise ValueError("请选择一个有效的关联任务")
    if pm_task_id:
        from .pm import state_of
        from .models import PmState
        # Pin the workflow revision while validating the linked task and stage.
        state = PmState.objects.select_for_update().filter(project=project).first()
        doc = state.state['project'] if state else state_of(project)[0]
        linked = next((t for t in doc['tasks'] if t['id'] == pm_task_id), None)
        linked_stage, applicable = task_scope(linked or {}, {s['id']: s for s in doc.get('stages', [])})
        key = (linked_stage or {}).get('key', 'project')
        author = existing.created_by if existing else user
        keeping_link = existing and existing.created_by_id != user.pk and existing.pm_task_id == pm_task_id
        if (not linked or not applicable and not (existing and existing.pm_task_id == pm_task_id)
                or stage != PM_STAGES.get(key, key) or doc.get('archived') or doc.get('classification') == 'CONTROLLED'
                or not keeping_link and not (author and owns_pm_task(author, project, linked))):
            raise ValueError("关联交付任务不在当前可办理的项目或阶段内")
        pm_task_title = linked['title'][:255]
    hours = data.get("hours")
    if hours is not None:
        try:
            if isinstance(hours, bool) or len(str(hours)) > 32:
                raise InvalidOperation
            hours = Decimal(str(hours))
            if not hours.is_finite() or not 0 <= hours <= 24 or hours != hours.quantize(Decimal(".01")):
                raise InvalidOperation
            hours = hours.quantize(Decimal(".01"))
        except InvalidOperation as exc:
            raise ValueError("工时须为 0–24 小时，最多两位小数") from exc
    return dict(work_date=work_date, task=task, pm_task_id=pm_task_id, pm_task_title=pm_task_title, stage=stage, hours=hours,
                content=text(data, "content", "工作内容", 4000),
                outcome=text(data, "outcome", "成果说明", 4000),
                original=text(data, "original", "来源原文", 4000, required=False))


def project_logs(request, project_id, pk=None):
    if (err := auth_required(request)) is not None:
        return err
    user = request.user
    row = WorkLogRows(user)
    project = (progress_projects(user).filter(pk=project_id).first() if request.method == "GET"
               else resolve_project(user, project_id))
    if project is None:
        return reply(status=404, message="项目不存在")
    if request.method not in ({"GET", "PATCH"} if pk else {"POST"}):
        return reply(status=405, message="不支持的操作")
    controlled, archived = project_policy(project)
    if controlled:
        return reply(status=403, message="受控项目仅展示目录")
    if archived and request.method != "GET":
        return reply(status=409, message="项目已归档，业务记录仅可读取")
    if request.method == "GET":
        logs = visible(WorkLog.objects.filter(project=project), user, "created_by")
        entry = logs.select_related("created_by", "project", "task").filter(pk=pk).first()
        if entry is None:
            return reply(status=404, message="工作记录不存在")
        return reply(row(entry, detail=True, writable=not archived and can_operate_project(user, project)))
    data, err = parse_json(request)
    if err is not None:
        return err
    try:
        with transaction.atomic():
            project = Project.objects.select_for_update().get(pk=project.pk)
            if not can_operate_project(user, project):
                return reply(status=404, message="项目不存在")
            controlled, archived = project_policy(project)
            if controlled:
                return reply(status=403, message="受控项目仅展示目录")
            if archived:
                return reply(status=409, message="项目已归档，业务记录仅可读取")
            if pk is None:
                try:
                    key = UUID(request.headers.get("Idempotency-Key", ""))
                except ValueError as exc:
                    raise ValueError("保存标识无效，请重新打开表单") from exc
                fingerprint = sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
                lookup = dict(project=project, created_by=user, request_key=key)
                entry = WorkLog.objects.filter(**lookup).first()
                created = False
                if entry is None:
                    fields = read_fields(data, project, user)
                    entry, created = WorkLog.objects.get_or_create(
                        **lookup, defaults=dict(fields, request_fingerprint=fingerprint))
                if entry.request_fingerprint != fingerprint:
                    return reply(status=409, message="此保存标识已用于其他工作记录")
                if created:
                    audit(user, project, "work-logs", "create", entry.id, work_date=entry.work_date.isoformat())
                return reply(row(entry, writable=True), status=201 if created else 200)
            entry = for_write(WorkLog.objects.select_for_update(), user, project, "created_by").filter(pk=pk).first()
            if not entry:
                return reply(status=404, message="工作记录不存在")
            if entry.voided_at:
                return reply(status=409, message="工作记录已作废，不可更改")
            if positive_id(data.get("version")) != entry.version:
                return reply(status=409, message="记录已更新，请刷新后重试")
            action = data.get("action")
            if action not in ("correct", "void"):
                raise ValueError("请选择更正或作废")
            reason = text(data, "reason", "修改原因" if action == "correct" else "作废原因", 500)
            if action == "correct":
                fields = read_fields(data, project, user, entry)
                before = log_fields(entry)
                entry.corrections.append({"version": entry.version, "reason": reason,
                                          "at": timezone.now().isoformat(), "person": actor_name(user),
                                          "before": {field: before[field] for field in FIELDS}})
                for field, value in fields.items():
                    setattr(entry, field, value)
            else:
                entry.voided_at = timezone.now()
                entry.void_reason = reason
            entry.version += 1
            entry.save()
            audit(user, project, "work-logs", action, entry.id, version=entry.version)
            return reply(row(entry, writable=True, detail=True))
    except ValueError as exc:
        return reply(status=400, message=str(exc))


def task_logs(request, project_id, pk):
    if (err := auth_required(request)) is not None:
        return err
    if request.method != "GET":
        return reply(status=405, message="仅支持读取")
    user = request.user
    project = progress_projects(user).filter(pk=project_id).first()
    if project is None:
        return reply(status=404, message="项目不存在")
    controlled, archived = project_policy(project)
    if controlled:
        return reply(status=403, message="受控项目仅展示目录")
    task = visible(TodoItem.objects.filter(project=project), user, "owner").select_related("owner").filter(pk=pk).first()
    if task is None:
        return reply(status=404, message="关联任务不存在")
    active = visible(WorkLog.objects.filter(project=project, task=task, voided_at__isnull=True), user, "created_by")
    try:
        offset = (positive_id(int(request.GET.get("page", "1"))) - 1) * PAGE_SIZE
    except ValueError:
        return reply(status=400, message="页码无效")
    rows = active.select_related("created_by", "project", "task")[offset:offset + PAGE_SIZE]
    writable = not archived and can_operate_project(user, project)
    row = WorkLogRows(user)
    return reply({
        "task": json_row(task, ("title", "due_at")) | {"project_name": project.name, "stage": task_stage(task),
                    "can_record": writable and can_handle(user, project, task.owner_id),
                    "owner": actor_name(task.owner), "person_id": task.owner_id, "status": task_state(task),
                    "completed_at": task.updated_at.isoformat() if task.status in ("done", "verified") else None},
        "rows": [row(log, writable=writable) for log in rows], "total": active.count(),
    })


def read_range(params, start_key, end_key, default_start, default_end, limit):
    start = signed_date(params[start_key]) if params.get(start_key) else default_start
    end = signed_date(params[end_key]) if params.get(end_key) else default_end
    if start > end or (end - start).days > limit:
        raise ValueError(f"日期区间无效，范围不可超过 {limit + 1} 天")
    return start, end


def pm_day(value):
    if not value:
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        stamp = datetime.fromisoformat(value)
        return timezone.localtime(stamp).date() if timezone.is_aware(stamp) else stamp.date()
    except (ValueError, TypeError):
        return None


def brief_stages(stages, role):
    """Send only names, timing, dependencies and representative open quality items for the compact summary."""
    result = []
    for stage in stages:
        view = {key: stage.get(key) for key in ("id", "key", "name", "status", "applicable", "end", "deadlineAt",
                                                 "riskLevel", "nextRiskAt", "nodeName")}
        if role != "VIEWER":
            view["dependencies"] = stage.get("dependencies", [])
            for field in ("issues", "defects", "impacts"):
                candidates = {}
                for item in stage.get(field, []):
                    if item.get("status") == "CLOSED":
                        continue
                    severity = item.get("severity") or ""
                    previous = candidates.get(severity)
                    if previous is None or (item.get("due") or "9999") < (previous.get("due") or "9999"):
                        candidates[severity] = item
                view[field] = [{key: item[key] for key in ("id", "title", "status", "due", "severity") if key in item}
                               for item in candidates.values()]
        result.append(view)
    return result


def delivery_rows(project_ids, participating, row):
    from .pm import actor, lifecycle_phase_projection, project_phase_projection, schedule_risk_level, state_of
    rows, stages = [], {}
    projects = Project.objects.filter(pk__in=project_ids).select_related('pm_state', 'owner__platform_account').prefetch_related('members')
    for project in projects:
        doc, _ = state_of(project)
        if doc.get('classification') == 'CONTROLLED':
            continue
        role = actor(row.user, project, participating=project.pk in participating)['role']
        owners = TaskOwners(project, row.names, row.user)
        source = list(project_tasks(doc, owners, user_ref(row.user.pk), project.pk in row.visible_project_ids, role))
        row.remember_pm_tasks(project, source)
        stage_keys = {s['id']: PM_STAGES.get(s['key'], s['key']) for s in doc.get('stages', [])}
        projected_stages, current_stage, stage_risk = project_phase_projection(doc)
        phases, current_phase, risk_level = lifecycle_phase_projection(doc)
        brief = {"lifecycle": doc.get("lifecycle"), "archived": bool(doc.get("archived")), "paused": doc.get("paused"),
                 "currentPhaseInfo": current_phase, "stages": brief_stages(projected_stages, role)}
        phases = [{
            'key': phase['key'], 'name': phase['name'], 'start': phase['start'], 'end': phase['end'],
            'node_name': phase['nodeName'], 'completed': phase['completed'], 'deadline_at': phase['deadlineAt'],
            'countdown_seconds': phase['countdownSeconds'], 'countdown_days': phase['countdownDays'],
            'risk_level': phase['riskLevel'], 'risk_message': phase['riskMessage'], 'next_risk_at': phase['nextRiskAt'], 'is_current': phase['isCurrent'],
        } for phase in phases]
        stages[project.pk] = {
            'rows': [
            {'key': stage_keys[s['id']], 'applicable': s.get('applicable', True),
             'status': s.get('status', ''), 'countdown_seconds': s.get('countdownSeconds'),
             'countdown_days': s.get('countdownDays'), 'risk_level': s.get('riskLevel', 'normal'),
             'risk_message': s.get('riskMessage', ''), 'is_current': s.get('isCurrent', False)}
            for s in projected_stages
            ],
            'current_stage': current_stage,
            'phases': phases,
            'current_phase': current_phase['key'] if current_phase else None,
            'current_phase_info': next((phase for phase in phases if phase['is_current']), None),
            'risk_level': schedule_risk_level(risk_level, stage_risk, doc.get('archived')),
            'brief': brief,
        }
        for task in source:
            if not task['applicable']:
                continue
            ref = task['ownerId']
            person_id = int(ref[5:]) if ref and len(ref) <= 15 else None
            rows.append({'id': task['id'], 'pm_task_id': task['id'], 'pm': True, 'project_id': project.pk,
                         'project_name': project.name, 'stage': stage_keys.get(task.get('stageId'), 'project'),
                         'title': task['title'], 'owner': task.get('owner', ''), 'person_id': person_id,
                         'status': PM_STATES.get(task.get('status'), 'pending'), 'due_at': task.get('due'),
                         'completed_at': task.get('completedAt'), 'review_pending': task['reviewPending'],
                         'can_review': is_supervisor(row.user) and task['canReview'], 'can_record': task['canRecord']})
    return rows, stages


def overview(request):
    if (err := auth_required(request)) is not None:
        return err
    if request.method != "GET":
        return reply(status=405, message="仅支持读取")
    user, params = request.user, request.GET
    today = timezone.localdate()
    month_start = today.replace(day=1)
    month_end = (month_start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    try:
        start, end = read_range(params, "start", "end", month_start, month_end, 365)
        cal_start, cal_end = read_range(params, "cal_start", "cal_end", today, today, 41)
        stage = params.get("stage", "")
        if stage and stage not in WORK_STAGES:
            raise ValueError("无效的测试阶段")
        page = positive_id(int(params.get("page", "1")))
        person = params.get("person") or None
        if person is not None and person != "all":
            person = positive_id(int(person))
        project_id = positive_id(int(params["project"])) if params.get("project") else None
        task_id = positive_id(int(params["task"])) if params.get("task") else None
    except ValueError as exc:
        return reply(status=400, message=str(exc))

    allowed_projects = list(business_projects(progress_projects(user)).only("id", "name", "owner_id").annotate(
        archived=F("pm_state__state__project__archived"), paused=F("pm_state__state__project__paused")).order_by("name", "pk"))
    projects = [p for p in allowed_projects if not project_id or p.pk == project_id]
    if project_id and not projects:
        return reply(status=404, message="项目不存在")
    project_ids = [project.pk for project in projects]
    participating = set(operating_projects(user).values_list("pk", flat=True))
    writable_project_ids = [p.pk for p in allowed_projects if p.pk in participating and not p.archived]
    writable = set(writable_project_ids)
    base = visible(WorkLog.objects.filter(project_id__in=project_ids), user, "created_by")
    task_qs = visible(TodoItem.objects.filter(project_id__in=project_ids), user, "owner")
    plans = visible(TestPlan.objects.filter(project_id__in=project_ids), user, "created_by")
    team = bool(allowed_projects)
    if person is None:
        person = "all" if team else user.pk
    row = WorkLogRows(user)
    pm_tasks, pm_stages = delivery_rows(project_ids, participating, row)
    people = {user.pk: actor_name(user)}
    pm_people = {}
    if team:
        for records, prefix in ((base, "created_by"), (task_qs, "owner"), (plans, "created_by")):
            for pid, name, first, last in records.order_by().values_list(
                f"{prefix}_id", f"{prefix}__username", f"{prefix}__first_name", f"{prefix}__last_name"
            ).distinct():
                if pid:
                    people[pid] = f"{first} {last}".strip() or name
        extra_ids = {t['person_id'] for t in pm_tasks if t['person_id']} - people.keys()
        for account in get_user_model().objects.filter(pk__in=extra_ids).only('pk', 'username', 'first_name', 'last_name'):
            pm_people[account.pk] = actor_name(account)
    if person not in people and person not in pm_people and person != "all":
        return reply(status=403, message="当前人员不在可查看范围")
    if person == "all" and not team:
        return reply(status=403, message="无权查看团队记录")

    period = base.filter(work_date__range=(start, end))
    if task_id:
        if not task_qs.filter(pk=task_id).exists():
            return reply(status=404, message="关联任务不存在")
        period = period.filter(task_id=task_id)
    if stage:
        period = period.filter(stage=stage)
    if person != "all":
        period = period.filter(created_by_id=person)
    active = period.filter(voided_at__isnull=True)
    listed = (period if params.get("voided") == "1" else active).select_related("project", "task", "created_by")
    if params.get("export") == "1":
        entries = list(listed.order_by("-work_date", "-pk")[:EXPORT_LIMIT + 1])
        if len(entries) > EXPORT_LIMIT:
            return reply(status=400, message=f"导出上限为 {EXPORT_LIMIT} 条，请缩小筛选范围。")
        return reply({"rows": [row(log, writable=log.project_id in writable) for log in entries], "total": len(entries)})
    totals = active.aggregate(count=Count("pk"), people=Count("created_by", distinct=True),
                              total_hours=Sum("hours"), filled=Count("hours"))
    hours = totals.pop("total_hours") or Decimal("0.00")
    daily = [{"date": day.isoformat(), "count": n, "hours": str(total) if total is not None else None}
             for day, n, total in active.order_by("work_date").values("work_date").annotate(
                 count=Count("pk"), hours_sum=Sum("hours")).values_list("work_date", "count", "hours_sum")]
    trend = {item["date"]: item["count"] for item in daily}
    people_counts = [{"id": pid, "name": people.get(pid, "已注销账号"), "count": count}
                     for pid, count in active.order_by().values("created_by_id").annotate(
                         count=Count("pk")).values_list("created_by_id", "count")]

    progress = {}
    distribution = dict.fromkeys(TASK_STATES, 0)
    blockers, tasks, events = [], [], []
    delivery_by_stage, pm_reviews = defaultdict(list), []
    for item in pm_tasks:
        if person != 'all' and item['person_id'] != person:
            continue
        delivery_by_stage[item['project_id'], item['stage']].append(item)
        if stage and stage != item['stage']:
            continue
        if item['review_pending']:
            pm_reviews.append(item)
        due = pm_day(item['due_at'])
        verified = pm_day(item['completed_at']) if item['status'] == 'verified' else None
        if any(day and start <= day <= end for day in (due, verified)):
            distribution[item['status']] += 1
        for day, kind in ((due, 'task'), (verified, 'verified')):
            if day and cal_start <= day <= cal_end and start <= day <= end:
                events.append({'day': day.isoformat(), 'kind': kind, 'id': item['id'], 'pm_task_id': item['id'],
                               'title': item['title'], 'stage': item['stage'], 'project_id': item['project_id'],
                               'person': item['owner']})
    selected_tasks = task_qs if person == 'all' else task_qs.filter(owner_id=person)
    for task in selected_tasks.select_related("project", "owner"):
        s, state = task_stage(task), task_state(task)
        tasks.append({"id": task.pk, "title": task.title, "project_id": task.project_id,
                      "stage": s, "owner": actor_name(task.owner), "person_id": task.owner_id, "status": state,
                      "can_record": task.project_id in writable and can_handle(user, task.project, task.owner_id)})
        completed, total = progress.get((task.project_id, s), (0, 0))
        progress[task.project_id, s] = (completed + (state == "verified"), total + 1)
        if stage and stage != s:
            continue
        if state == "review":
            blockers.append({"id": task.pk, "title": task.title, "project_id": task.project_id,
                             "project_name": task.project.name, "stage": s})
        if person != "all" and task.owner_id != person:
            continue
        scheduled = timezone.localtime(task.due_at).date() if task.due_at else None
        verified_at = timezone.localtime(task.updated_at).date() if state == "verified" else None
        if state in distribution and any(day and start <= day <= end for day in (scheduled, verified_at)):
            distribution[state] += 1
        for day, kind in ((scheduled, "task"), (verified_at, "verified")):
            if day and cal_start <= day <= cal_end and start <= day <= end:
                events.append({"day": day.isoformat(), "kind": kind, "id": task.id, "title": task.title,
                               "project_id": task.project_id, "person": actor_name(task.owner)})
    if not stage or stage == "project":
        if person != "all":
            plans = plans.filter(created_by_id=person)
        for plan in plans:
            for stamp, label in ((plan.start_at, "开始"), (plan.due_at, "截止")):
                day = timezone.localtime(stamp).date() if stamp else None
                if day and cal_start <= day <= cal_end and start <= day <= end:
                    events.append({"day": day.isoformat(), "kind": "milestone", "id": plan.pk,
                                   "title": f"{plan.name} · {label}", "project_id": plan.project_id})

    calendar = active.filter(work_date__range=(cal_start, cal_end)).select_related("created_by", "project", "task")
    calendar_count = calendar.count()
    for log in calendar[:500]:
        events.append({"day": log.work_date.isoformat(), "kind": "record", "id": log.pk,
                       "title": log.content.splitlines()[0][:120], "project_id": log.project_id,
                       "person": actor_name(log.created_by)})
    panels = []
    for project in projects:
        counts = {s: progress.get((project.pk, s), (0, 0)) for s in WORK_STAGES}
        selected = [stage] if stage else [s for s in WORK_STAGES if s != "project"]
        progress_scope = [stage] if stage else list(WORK_STAGES)
        done = sum(counts[s][0] for s in progress_scope)
        total = sum(counts[s][1] for s in progress_scope)
        delivery_meta = pm_stages.get(project.pk, {'rows': [], 'current_stage': None, 'risk_level': 'normal'})
        delivery_stages = list(delivery_meta['rows'])
        current_stage = delivery_meta['current_stage']
        project_risk = delivery_meta['risk_level']
        if delivery_by_stage.get((project.pk, 'project')) or stage == 'project':
            delivery_stages.append({'key': 'project', 'applicable': True, 'status': ''})
        delivery_items, stage_panels = [], []
        for s in delivery_stages:
            if stage and s['key'] != stage:
                continue
            items = delivery_by_stage[project.pk, s['key']]
            delivery_items.extend(items)
            stage_panels.append(s | task_progress(items, done_status='verified'))
        panels.append({"id": project.pk, "name": project.name,
                       "percent": round(100 * done / total) if total else 0,
                       "todo_done": done, "todo_total": total, "paused": bool(project.paused),
                       "archived": bool(project.archived), "can_view_stages": is_supervisor(user) or project.pk in participating,
                       "delivery": task_progress(delivery_items, done_status='verified'), "delivery_stages": stage_panels,
                       "current_stage": current_stage, "risk_level": project_risk, "brief": delivery_meta.get("brief"),
                       "phases": delivery_meta.get("phases", []), "current_phase": delivery_meta.get("current_phase"),
                       "current_phase_info": delivery_meta.get("current_phase_info"),
                       "stages": [{"key": s, "done": counts[s][0], "total": counts[s][1]} for s in selected]})
    offset = (page - 1) * PAGE_SIZE
    return reply({"rows": [row(log, writable=log.project_id in writable) for log in listed[offset:offset + PAGE_SIZE]],
                  "project_options": [{"id": p.pk, "name": p.name} for p in allowed_projects],
                  "writable_project_ids": writable_project_ids,
                  "total": listed.count(), "page_size": PAGE_SIZE,
                  "metrics": totals | {"hours": f"{hours:.2f}", "verified": distribution["verified"],
                                      "tasks": sum(distribution.values()), "blockers": len(blockers)},
                  "people": [{"id": pid, "name": name} for pid, name in people.items()], "team": team,
                  "pm_people": [{"id": pid, "name": name} for pid, name in pm_people.items()],
                  "trend": trend, "daily": daily, "people_counts": people_counts, "task_states": distribution,
                  "projects": panels, "blockers": blockers[:5], "tasks": tasks, "events": events,
                  "pm_tasks": pm_tasks, "pm_reviews": pm_reviews, "pm_review_count": len(pm_reviews),
                  "calendar_rows": [row(log, writable=log.project_id in writable) for log in calendar[:5]], "calendar_total": calendar_count,
                  "calendar_limited": calendar_count > 500, "stages": WORK_STAGES})
