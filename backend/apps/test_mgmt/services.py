"""Project-scoped adapters for the supplied ZenTao v1 and TDSP Java services."""

import json
import os
import re
import shutil
from pathlib import Path
from uuid import uuid4

import requests
from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.core.models import Project

from .models import DeploymentJob, KnowledgeArticle, ManagedTestCase
from .resources import audit, invalidate_plans, reply


class SourceLimitExceeded(ValueError):
    """Safe, user-facing explanation of an upstream read limit."""


def fetch(url, headers=None, params=None, *, payload=None):
    with requests.request(
        "GET" if payload is None else "POST",
        url,
        headers=headers,
        params=params,
        json=payload,
        timeout=(2, 5),
        allow_redirects=False,
        stream=True,
    ) as res:
        if res.status_code != 200:
            raise ValueError(f"上游返回 HTTP {res.status_code}")
        data = bytearray()
        for block in res.iter_content(65536):
            data.extend(block)
            if len(data) > 2_000_000:
                raise SourceLimitExceeded("单次响应超过 2 MB，请在原系统缩小数据范围后重试")
        return json.loads(data)


def sync_source(project, user, source):
    mapping = json.loads(os.getenv("QUALITY_SOURCE_MAP", "{}")).get(str(project.pk), {})
    remote = mapping.get(source)
    base = os.getenv(f"QUALITY_{source.upper()}_URL", "").rstrip("/")
    if not remote or not base:
        raise ValueError("未配置该项目的上游服务与项目映射")
    remote = int(remote)
    if source == "zentao":
        rows = []
        ids = set()
        total = None
        for page in range(1, 101):
            raw = fetch(
                f"{base}/projects/{remote}/testcases",
                {"Token": os.environ.get("QUALITY_ZENTAO_TOKEN", "")},
                {"page": page, "limit": 50, "order": "id_asc"},
            )
            if not isinstance(raw, dict) or not isinstance(raw.get("cases"), list):
                raise TypeError("禅道分页格式无效")
            batch = raw["cases"]
            page_total = source_integer(raw.get("total"))
            if "page" in raw and source_integer(raw["page"]) != page:
                raise ValueError("禅道返回了错误的分页编号，请重新同步")
            if not 0 <= page_total <= 5000 or (total is not None and total != page_total):
                raise ValueError("禅道分页总数变化或超过 5000 条，请重新同步")
            total = page_total
            if len(batch) != min(50, total - len(rows)):
                raise ValueError("禅道分页记录数不一致，请重新同步")
            for row in batch:
                the_id = source_row_id(row, "title", ids)
                if row.get("steps") is not None and not isinstance(row["steps"], (dict, list)):
                    raise TypeError("禅道用例步骤格式无效")
                ids.add(the_id)
            rows.extend(batch)
            if len(rows) == total:
                break
        else:
            raise ValueError("单次同步超过 5000 条")
        with transaction.atomic():
            Project.objects.select_for_update().get(pk=project.pk)
            for r in rows:
                the_id = int(r["id"])
                ref = f"zentao:{remote}:{the_id}"
                case = ManagedTestCase.objects.filter(project=project, source_ref=ref).first()
                steps = r.get("steps") or []
                if isinstance(steps, dict):
                    steps = list(steps.values())
                if not case:
                    case = ManagedTestCase(project=project, source_ref=ref,
                                           case_id="ZT-" + uuid4().hex, created_by=user)
                changes = {"name": r["title"].strip()[:200], "steps": steps,
                           "priority": f"P{r.get('pri', 1)}"[:10],
                           "owner_name": str(r.get("openedBy", ""))[:100]}
                if not case.pk or any(getattr(case, k) != v for k, v in changes.items()):
                    if case.pk and (case.name != changes["name"] or case.steps != steps):
                        case.status = "draft"
                        invalidate_plans(project, case.pk)
                    for k, value in changes.items():
                        setattr(case, k, value)
                    case.save()
            audit(user, project, "integrations", "sync-zentao", project.pk, count=len(rows))
    else:
        raw = fetch(f"{base}/api/stages/{remote}/documents")
        if not isinstance(raw, dict) or raw.get("code") != 0 or not isinstance(raw.get("data"), list):
            raise ValueError("TDSP 阶段文档返回格式无效")
        rows = raw["data"]
        ids = set()
        for row in rows:
            ids.add(source_row_id(row, "name", ids))
        with transaction.atomic():
            Project.objects.select_for_update().get(pk=project.pk)
            for r in rows:
                doc_id = int(r["id"])
                text = "\n".join(
                    f"{k}: {r[k]}"
                    for k in (
                        "fileNumber",
                        "documentTypeName",
                        "currentVersionLabel",
                        "templateName",
                        "status",
                    )
                    if r.get(k)
                )
                KnowledgeArticle.objects.update_or_create(
                    project=project,
                    source_ref=f"tdsp:{remote}:{doc_id}",
                    defaults={
                        "title": r["name"][:200],
                        "category": "TDSP 文档索引",
                        "content": text,
                        "status": "published",
                        "created_by": user,
                    },
                )
            audit(user, project, "integrations", "sync-tdsp", project.pk, count=len(rows))
    return len(rows)


def source_integer(value):
    if type(value) is not int and not (isinstance(value, str) and value.isascii() and value.isdecimal()):
        raise ValueError("上游编号或记录总数无效")
    return int(value)


def source_row_id(row, field, seen):
    if not isinstance(row, dict) or not isinstance(row.get(field), str) or not row[field].strip():
        raise ValueError("上游记录格式无效")
    value = source_integer(row.get("id"))
    if value <= 0 or value in seen:
        raise ValueError("上游记录编号无效或重复，请重新同步")
    return value


def release_slot(job):
    root = os.getenv("QUALITY_RELEASE_ROOT")
    if not root or not Path(root).is_absolute():
        raise ValueError("请配置绝对路径 QUALITY_RELEASE_ROOT")
    if job.target not in ("staging", "production"):
        raise ValueError("发布环境无效")
    slot = Path(root).resolve() / str(job.project_id) / job.target
    if slot.resolve() != slot:
        raise ValueError("发布目录不可指向其他路径")
    return slot


def valid_release(slot, release):
    return (bool(re.fullmatch(r"[0-9a-f]{32}", release))
            and (slot / release).resolve() == slot.resolve() / release
            and (slot / release / "index.html").is_file())


def current_release(slot):
    current = slot / "current"
    if not current.is_symlink() and not current.exists():
        return ""
    if not current.is_symlink():
        raise ValueError("当前发布指针格式无效，需人工核对")
    release = str(current.readlink())
    if not valid_release(slot, release):
        raise ValueError("当前发布制品不可用，需人工核对")
    return release


def switch_release(slot, release, source=None):
    dest = slot / release
    slot.mkdir(parents=True, exist_ok=True)
    staging = slot / (".next-" + uuid4().hex)
    copied = False
    try:
        if source is not None:
            dest.mkdir()
            copied = True
            shutil.copytree(source, dest, dirs_exist_ok=True)
        if not valid_release(slot, release):
            raise ValueError("发布制品无效")
        staging.symlink_to(release, target_is_directory=True)
        os.replace(staging, slot / "current")
    except (OSError, ValueError):
        staging.unlink(missing_ok=True)
        if copied:
            shutil.rmtree(dest, ignore_errors=True)
        raise


def finalize_release(job, project, user, observed, change):
    if observed == change["after"]:
        job.status = "published" if change["action"] == "deploy" else "rolled_back"
        job.last_message = observed
        job.previous_release = change["before"] if job.status == "published" else ""
        job.last_run_at = timezone.now()
        result = "success"
    elif observed == change["before"]:
        result = "failed"
    else:
        return reply(status=409, message="当前版本与发布意图均不匹配，需人工核对")
    job.pending_change = {}
    job.save()
    audit(user, project, "deployments", change["action"], job.pk, result=result,
          before=change["before"], after=change["after"], observed=observed)
    return reply({"status": job.status, "release": observed},
                 message="发布状态已核对" if result == "success" else "未切换版本，可重新发起")


def release_action(project, user, pk, action):
    with transaction.atomic():
        Project.objects.select_for_update().get(pk=project.pk)
        job = DeploymentJob.objects.select_for_update().get(project=project, pk=pk)
        if job.target == "production" and not user.is_staff:
            return reply(status=403, message="生产发布需要管理员")
        if job.target == "production" and action != "reconcile-deploy":
            return reply(status=409, message="生产发布及回滚尚未接入独立审批，无法执行")
        slot = release_slot(job)
        before = current_release(slot)
        if action == "reconcile-deploy":
            if not job.pending_change:
                return reply({"status": job.status, "release": before}, message="没有待核对的发布")
            return finalize_release(job, project, user, before, job.pending_change)
        if DeploymentJob.objects.filter(project=project, target=job.target).exclude(pending_change={}).exists():
            return reply(status=409, message="此环境有未确认的发布，请先核对")
        if before != job.last_message:
            return reply(status=409, message="当前版本与任务记录不符，请核对后再操作")
        if action == "rollback-deploy":
            after = job.previous_release
            if not valid_release(slot, after) or after == before:
                return reply(status=409, message="没有可回滚的上一版本")
            source = None
        else:
            source = settings.FRONTEND_DIST
            if not (source / "index.html").is_file():
                raise ValueError("缺少前端构建产物，请先执行 npm run build")
            after = uuid4().hex
        change = {"before": before, "after": after, "action": action}
        job.pending_change = change
        job.save(update_fields=["pending_change", "updated_at"])
    with transaction.atomic():
        Project.objects.select_for_update().get(pk=project.pk)
        if not DeploymentJob.objects.filter(pk=job.pk, pending_change=change).update(status=F("status")):
            return reply(status=409, message="发布状态已变化，请先核对")
        job.refresh_from_db()
        if job.pending_change != change or current_release(slot) != before:
            return reply(status=409, message="发布状态已变化，请先核对")
        try:
            switch_release(slot, after, source)
        except (OSError, ValueError):
            finalize_release(job, project, user, current_release(slot), change)
            return reply(status=502, message="未能切换版本，请核对操作记录")
        return finalize_release(job, project, user, after, change)
