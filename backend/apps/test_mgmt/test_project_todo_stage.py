from datetime import datetime
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.core.models import PlatformAccount, Project

from . import pm
from .models import PmState, TodoItem, WorkLog


class ProjectTodoStageRulesTests(TestCase):
    url = "/api/v1/mgmt/pm/"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.supervisor = users.create_user("project-supervisor", first_name="主管")
        PlatformAccount.objects.create(user=cls.supervisor, role=PlatformAccount.Role.SUPERVISOR)
        cls.tester = users.create_user("project-tester", first_name="测试员")
        PlatformAccount.objects.create(user=cls.tester, role=PlatformAccount.Role.TESTER)
        cls.other = users.create_user("project-other", first_name="其他人")
        PlatformAccount.objects.create(user=cls.other, role=PlatformAccount.Role.TESTER)

    def command(self, actor, data):
        self.client.force_login(actor)
        return self.client.post(
            self.url + "commands/",
            {
                "id": str(uuid4()),
                "type": "PROJECT_CREATE",
                "projectId": None,
                "stageId": None,
                "expectedRevision": 0,
                "data": data,
            },
            content_type="application/json",
        )

    def test_supervisor_project_creation_binds_selected_testers_to_project_and_snapshot(self):
        self.client.force_login(self.supervisor)
        people = self.client.get(self.url).json()["data"]["model"]["assignees"]
        selected = next(person["id"] for person in people if person["username"] == self.tester.username)
        response = self.command(
            self.supervisor,
            {"code": "ASSIGN-1", "name": "已分配项目", "memberIds": [selected]},
        )

        self.assertEqual(response.status_code, 200, response.content)
        project = Project.objects.get(name="已分配项目")
        self.assertTrue(project.members.filter(pk=self.tester.pk).exists())
        self.client.force_login(self.tester)
        snapshot = self.client.get(self.url).json()["data"]
        self.assertEqual([row["id"] for row in snapshot["model"]["projects"]], [str(project.pk)])

        self.client.force_login(self.supervisor)
        url = f"/api/v1/ui/projects/{project.pk}/members/"
        self.assertEqual(self.client.delete(url + str(self.tester.pk) + "/").status_code, 200)
        self.client.force_login(self.tester)
        self.assertEqual(self.client.get(self.url).json()["data"]["model"]["projects"], [])

    def test_six_test_stage_schedules_round_trip_with_offset_and_validate_partial_edit(self):
        created = self.command(self.supervisor, {"code": "SCHED", "name": "阶段时刻"})
        row = created.json()["data"]["model"]["projects"][0]
        start, end = "2025-04-02T09:00:00+08:00", "2025-04-02T09:30:00+08:00"
        def schedule(stage, **fields):
            return self.client.post(self.url + "commands/", {
                "id": str(uuid4()), "type": "STAGE_SETTINGS", "projectId": row["id"],
                "stageId": stage["id"], "expectedRevision": row["revision"],
                "data": {"reason": "确认阶段排期", **fields},
            }, content_type="application/json")
        for stage in row["stages"]:
            response = schedule(stage, start=start, end=end)
            self.assertEqual(response.status_code, 200, response.content)
            row = response.json()["data"]["model"]["projects"][0]
            saved = next(s for s in row["stages"] if s["id"] == stage["id"])
            self.assertEqual((saved["start"], saved["deadlineAt"]), (start, end))
            self.assertEqual(saved["riskLevel"], "critical")
        self.assertGreaterEqual(schedule(stage, end="2025-04-02T08:59:00+08:00").status_code, 400)
        self.assertGreaterEqual(schedule(stage, end="2025-04-02T09:01").status_code, 400)

    def test_ordinary_todo_permissions_match_detail_and_mutations(self):
        project = Project.objects.create(owner=self.supervisor, name="对象权限")
        project.members.add(self.tester, self.other)
        todo = TodoItem.objects.create(project=project, owner=self.tester, title="核对记录")
        base = f"/api/v1/mgmt/{project.pk}/"
        url = f"{base}todos/{todo.pk}/"
        self.client.force_login(self.other)
        detail = self.client.get(url).json()["data"]
        self.assertFalse(any(detail[key] for key in ("can_handle", "can_edit", "can_assign", "can_review", "can_delete")))
        self.assertEqual(self.client.patch(url, {"title": "变更"}, content_type="application/json").status_code, 403)
        self.assertEqual(self.client.delete(url, {}, content_type="application/json").status_code, 403)
        self.assertEqual(self.client.post(base + "actions/complete/", {"id": todo.pk}, content_type="application/json").status_code, 403)
        todo.refresh_from_db()
        self.assertEqual((todo.title, todo.status), ("核对记录", "pending"))
        self.client.force_login(self.supervisor)
        detail = self.client.get(url).json()["data"]
        self.assertTrue(detail["can_assign"])
        self.assertFalse(detail["can_handle"])
        self.client.force_login(self.tester)
        self.assertTrue(self.client.get(url).json()["data"]["can_handle"])
        self.assertEqual(self.client.post(base + "actions/complete/", {"id": todo.pk}, content_type="application/json").status_code, 200)
        self.assertFalse(self.client.get(url).json()["data"]["can_edit"])

    def test_review_excludes_work_record_contributor_and_preserves_independent_review(self):
        project = Project.objects.create(owner=self.supervisor, name="独立复核")
        project.members.add(self.tester)
        todo = TodoItem.objects.create(project=project, owner=self.tester, title="待复核", status="review")
        log = WorkLog.objects.create(project=project, task=todo, created_by=self.supervisor, work_date="2026-12-10",
                                     request_key=uuid4(), stage="system", content="核对记录", outcome="已提交")
        self.client.force_login(self.supervisor)
        base = f"/api/v1/mgmt/{project.pk}/"
        row, = self.client.get(self.url).json()["data"]["model"]["personalTodos"]
        self.assertEqual((row["task_id"], row["pm_task_id"], row["worklog_id"]), (todo.pk, "", log.pk))
        self.assertFalse(row["can_handle"] or row["can_review"])
        self.assertFalse(self.client.get(f"{base}todos/{todo.pk}/").json()["data"]["can_review"])
        complete = base + "actions/complete/"
        self.assertEqual(self.client.post(complete, {"id": todo.pk}, content_type="application/json").status_code, 403)
        reviewer = get_user_model().objects.create_user("independent-reviewer")
        PlatformAccount.objects.create(user=reviewer, role=PlatformAccount.Role.SUPERVISOR)
        project.members.add(reviewer)
        self.client.force_login(reviewer)
        self.assertTrue(self.client.get(f"{base}todos/{todo.pk}/").json()["data"]["can_review"])
        self.assertEqual(self.client.post(complete, {"id": todo.pk}, content_type="application/json").status_code, 200)

    def test_active_pm_inbox_uses_task_stage_and_excludes_locked_stage(self):
        project = Project.objects.create(owner=self.supervisor, name="已准出的阶段")
        doc = pm.initialize([project])[0]
        task = next(item for item in doc["tasks"] if item["stageId"])
        stage = next(item for item in doc["stages"] if item["id"] == task["stageId"])
        state = PmState.objects.create(project=project, code=doc["code"], revision=1, state={"project": doc})
        WorkLog.objects.create(project=project, pm_task_id=task["id"], created_by=self.supervisor,
                               request_key=uuid4(), work_date="2026-12-10", stage="project", content="历史来源", outcome="已登记")
        self.client.force_login(self.supervisor)
        row, = self.client.get(self.url).json()["data"]["model"]["personalTodos"]
        self.assertTrue(row["can_handle"])
        self.assertEqual(row["stage"], pm.PM_STAGES.get(stage["key"], stage["key"]))
        stage["status"] = "COMPLETED"
        state.save(update_fields=["state"])
        self.assertEqual(self.client.get(self.url).json()["data"]["model"]["personalTodos"], [])

    def test_todo_snapshot_uses_worklog_records_as_the_only_source(self):
        project = Project.objects.create(owner=self.supervisor, name="待办来源项目")
        project.members.add(self.tester)
        project.members.add(self.other)
        todo = TodoItem.objects.create(project=project, owner=self.tester, title="新任务")
        peer = TodoItem.objects.create(project=project, owner=self.other, title="同事工作")
        TodoItem.objects.create(project=project, owner=self.tester, title="无来源待办")

        def record(author, task=None, **extra):
            return WorkLog.objects.create(
                project=project, created_by=author, task=task, work_date="2026-12-10", request_key=uuid4(),
                stage="system", content="来自新增工作记录", outcome="已登记", **extra,
            )

        def todos(user):
            self.client.force_login(user)
            return self.client.get(self.url).json()["data"]["model"]["personalTodos"]

        record(self.tester)
        record(self.tester, todo)
        latest = record(self.tester, todo)
        record(self.tester, todo, voided_at=timezone.now())
        record(self.other, peer)
        row, = todos(self.tester)
        self.assertEqual((row["title"], row["source_type"], row["source_id"], row["status"]),
                         (todo.title, "worklog", latest.pk, "pending"))
        pending_count = f"/api/v1/mgmt/{project.pk}/snapshot/"
        self.assertEqual(self.client.get(pending_count).json()["data"]["pending"], 1)
        self.assertEqual(todos(self.supervisor), [])
        self.assertEqual(self.client.get(pending_count).json()["data"]["pending"], 0)
        todo.status = "in_progress"
        todo.save()
        self.assertEqual(todos(self.tester)[0]["status"], "in_progress")
        todo.status = "review"
        todo.save()
        self.assertTrue(todos(self.supervisor)[0]["can_review"])
        self.assertFalse(todos(self.tester)[0]["can_review"])
        self.assertEqual([item["title"] for item in todos(self.other)], [peer.title])
        for state in ("verified", "done"):
            todo.status = state
            todo.save()
            self.assertEqual(todos(self.tester), [])
            self.assertEqual(todos(self.supervisor), [])

    def test_stage_risk_warns_at_deadline_and_escalates_at_local_midnight(self):
        tz = timezone.get_current_timezone()
        before = timezone.make_aware(datetime(2026, 12, 10, 12), tz)
        due = timezone.make_aware(datetime(2026, 12, 10, 23, 59, 59), tz)
        midnight = timezone.make_aware(datetime(2026, 12, 11, 0), tz)
        after_day = timezone.make_aware(datetime(2026, 12, 11, 23, 59, 59), tz)
        stage = {"status": "EXECUTING", "applicable": True, "end": "2026-12-10"}

        self.assertEqual(pm.phase_risk(stage, before)["riskLevel"], "normal")
        self.assertEqual(pm.phase_risk(stage, due)["riskLevel"], "warning")
        self.assertEqual(pm.phase_risk(stage, midnight)["riskLevel"], "critical")
        self.assertEqual(pm.phase_risk(stage, due)["nextRiskAt"], midnight.isoformat())
        self.assertEqual(pm.phase_risk(stage, before)["countdownSeconds"], 43199)
        self.assertEqual(pm.phase_risk(stage, after_day)["riskLevel"], "critical")
