from datetime import datetime, timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.core.models import PlatformAccount, Project

from . import pm
from .models import PmCommand, PmState


class ProjectLifecycleTests(TestCase):
    url = "/api/v1/mgmt/pm/"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.supervisor = users.create_user("phase-supervisor")
        PlatformAccount.objects.create(user=cls.supervisor, role=PlatformAccount.Role.SUPERVISOR)
        cls.tester = users.create_user("phase-tester")
        PlatformAccount.objects.create(user=cls.tester, role=PlatformAccount.Role.TESTER)
        cls.other = users.create_user("phase-other")
        PlatformAccount.objects.create(user=cls.other, role=PlatformAccount.Role.TESTER)

    def send(self, kind, data, project=None, revision=0, actor=None, request_id=None):
        self.client.force_login(actor or self.supervisor)
        return self.client.post(
            self.url + "commands/",
            {"id": request_id or str(uuid4()), "type": kind,
             "projectId": str(project.pk) if project else None, "stageId": None,
             "expectedRevision": revision, "data": data},
            content_type="application/json",
        )

    def create(self, **data):
        response = self.send("PROJECT_CREATE", {"code": "PHASE-1", "name": "生命周期项目", **data})
        self.assertEqual(response.status_code, 200, response.content)
        return Project.objects.get(name="生命周期项目"), response.json()["data"]["model"]["projects"][0]

    def test_snapshot_exposes_phase_definitions_for_project_creation_form(self):
        self.client.force_login(self.supervisor)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["data"]["model"]["phaseDefinitions"],
            [
                {"key": "requirement", "name": "需求阶段", "nodeName": "需求评审"},
                {"key": "development", "name": "开发阶段", "nodeName": "开发完成"},
                {"key": "testing", "name": "测试阶段", "nodeName": "测试完成"},
                {"key": "acceptance", "name": "验收阶段", "nodeName": "验收签核"},
            ],
        )

    def test_new_project_has_independent_requirement_and_development_phases(self):
        _, row = self.create()
        self.assertEqual(row["currentPhase"], "requirement")
        self.assertEqual([phase["key"] for phase in row["phases"]],
                         ["requirement", "development", "testing", "acceptance"])
        self.assertEqual(row["currentPhaseInfo"]["nodeName"], "需求评审")
        self.assertEqual(len(row["stages"]), 6)

    def test_creation_accepts_deadline_and_current_phase(self):
        deadline = "2026-12-10T08:00:00+00:00"
        _, row = self.create(currentPhase="development", phases=[
            {"key": "development", "deadlineAt": deadline, "nodeName": "开发评审"},
        ])
        self.assertEqual(row["currentPhase"], "development")
        self.assertEqual(row["currentPhaseInfo"]["deadlineAt"], deadline)
        self.assertEqual(row["currentPhaseInfo"]["nodeName"], "开发评审")

    def test_phase_cannot_advance_without_completing_current_node(self):
        project, _ = self.create()
        response = self.send("PROJECT_PHASE_SETTINGS", {"currentPhase": "development"}, project, 1)
        self.assertEqual(response.status_code, 400, response.content)

        response = self.send("PROJECT_PHASE_COMPLETE", {"phaseKey": "requirement"}, project, 1)
        self.assertEqual(response.status_code, 200, response.content)
        response = self.send("PROJECT_PHASE_SETTINGS", {"currentPhase": "development"}, project, 2)
        self.assertEqual(response.status_code, 200, response.content)
        response = self.send("PROJECT_PHASE_SETTINGS", {"currentPhase": "acceptance"}, project, 3)
        self.assertEqual(response.status_code, 400, response.content)

    def test_member_can_configure_dates_but_cannot_complete_nodes(self):
        project, _ = self.create()
        project.members.add(self.tester)
        response = self.send("PROJECT_PHASE_SETTINGS", {
            "currentPhase": "requirement",
            "phases": [{"key": "requirement", "deadlineAt": "2026-12-10T08:00:00+00:00"}],
        }, project, 1, self.tester)
        self.assertEqual(response.status_code, 200, response.content)
        response = self.send("PROJECT_PHASE_COMPLETE", {"phaseKey": "requirement"}, project, 2, self.tester)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertFalse(PmState.objects.get(project=project).state["project"]["phases"][0]["completed"])

    def test_settings_cannot_bypass_node_review(self):
        project, _ = self.create()
        project.members.add(self.tester)
        response = self.send("PROJECT_PHASE_SETTINGS", {
            "phases": [{"key": "requirement", "completed": True}],
        }, project, 1, self.tester)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(PmState.objects.get(project=project).revision, 1)

    def test_supervisor_completion_clears_risk_and_retry_is_idempotent(self):
        project, _ = self.create(phases=[{
            "key": "requirement", "deadlineAt": "2026-12-01T00:00:00+00:00",
        }])
        request_id = str(uuid4())
        first = self.send("PROJECT_PHASE_COMPLETE", {"phaseKey": "requirement"}, project, 1, request_id=request_id)
        second = self.send("PROJECT_PHASE_COMPLETE", {"phaseKey": "requirement"}, project, 1, request_id=request_id)
        self.assertEqual(first.status_code, 200, first.content)
        self.assertEqual(second.status_code, 200, second.content)
        row = first.json()["data"]["model"]["projects"][0]
        self.assertTrue(row["currentPhaseInfo"]["completed"])
        self.assertEqual(row["riskLevel"], "normal")
        self.assertEqual(PmState.objects.get(project=project).revision, 2)
        self.assertEqual(PmCommand.objects.filter(project=project).count(), 2)

    def test_stale_phase_update_and_unrelated_user_are_rejected(self):
        project, _ = self.create()
        response = self.send("PROJECT_PHASE_SETTINGS", {"currentPhase": "development"}, project, 0)
        self.assertEqual(response.status_code, 409, response.content)
        response = self.send("PROJECT_PHASE_SETTINGS", {"currentPhase": "development"}, project, 1, self.other)
        self.assertEqual(response.status_code, 404, response.content)
        self.assertEqual(PmState.objects.get(project=project).revision, 1)

    def test_invalid_phase_dates_keys_and_naive_deadline_are_rejected(self):
        for phase in [
            {"key": "unknown"},
            {"key": "requirement", "start": "2026-12-12", "end": "2026-12-10"},
            {"key": "development", "start": "2026-12-12", "deadlineAt": "2026-12-10T08:00:00+00:00"},
            {"key": "requirement", "deadlineAt": "2026-12-10T12:00:00"},
            {"key": []},
        ]:
            response = self.send("PROJECT_CREATE", {"code": "PHASE-INVALID", "name": "无效阶段", "phases": [phase]})
            self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(Project.objects.filter(name="无效阶段").exists())

    def test_risk_boundary_uses_local_calendar_days(self):
        deadline = timezone.make_aware(datetime(2026, 12, 10, 23, 50), timezone.get_current_timezone())
        doc = {"currentPhase": "requirement", "phases": [
            {"key": "requirement", "deadlineAt": deadline.isoformat(), "completed": False},
            {"key": "development", "deadlineAt": (deadline - timedelta(days=2)).isoformat(), "completed": False},
        ]}
        for at, expected in [
            (deadline - timedelta(microseconds=1), "normal"),
            (deadline, "warning"),
            (deadline + timedelta(minutes=9, seconds=59), "warning"),
            (deadline + timedelta(minutes=10), "critical"),
        ]:
            phases, current, risk = pm.lifecycle_phase_projection(doc, at)
            self.assertEqual(current["riskLevel"], expected)
            self.assertEqual(risk, expected)
            self.assertEqual(phases[1]["riskLevel"], "normal")

    def test_scope_crops_multiple_stages_and_restores_without_rewiring_dependencies(self):
        project, row = self.create()
        original = {s['id']: s['dependencies'] for s in row['stages']}
        excluded = [s['id'] for s in row['stages'] if s['key'] in {'range', 'acceptance'}]
        data = {'excludedStageIds': excluded, 'reason': '本期范围'}
        response = self.send('PROJECT_STAGE_SCOPE', data, project, 1)
        self.assertEqual(response.status_code, 200, response.content)
        stages = self.client.get(self.url).json()['data']['model']['projects'][0]['stages']
        self.assertEqual({s['id'] for s in stages if not s['applicable']}, set(excluded))
        self.assertEqual({s['id']: s['dependencies'] for s in stages}, original)
        invalid = self.send('PROJECT_STAGE_SCOPE', {**data, 'excludedStageIds': ['other-range']}, project, 2)
        self.assertEqual(invalid.status_code, 400)
        restored = self.send('PROJECT_STAGE_SCOPE', {**data, 'excludedStageIds': []}, project, 2)
        self.assertTrue(all(s['applicable'] for s in restored.json()['data']['model']['projects'][0]['stages']))

    def test_stage_schedule_accepts_exact_start_and_rejects_earlier_deadline(self):
        start = '2026-12-10T23:45:00+08:00'
        phase = {'key': 'requirement', 'start': start, 'deadlineAt': '2026-12-10T23:50:00+08:00'}
        project, row = self.create(phases=[phase])
        self.assertEqual(row['currentPhaseInfo']['start'], start)
        response = self.send('PROJECT_PHASE_SETTINGS', {'phases': [{**phase, 'deadlineAt': '2026-12-10T23:44:00+08:00'}]}, project, 1)
        self.assertEqual(response.status_code, 400)

    def test_legacy_project_gets_default_lifecycle_without_data_loss(self):
        project = Project.objects.create(owner=self.supervisor, name="旧项目")
        self.client.force_login(self.supervisor)
        row = self.client.get(self.url).json()["data"]["model"]["projects"][0]
        self.assertEqual(row["currentPhase"], "requirement")
        self.assertEqual(len(row["phases"]), 4)
        self.assertEqual(len(row["stages"]), 6)
        self.assertFalse(PmState.objects.filter(project=project).exists())

    def test_legacy_saved_state_can_configure_phase_without_changing_test_stages(self):
        project, _ = self.create()
        state = PmState.objects.get(project=project)
        original = state.state["project"]
        original.pop("phases")
        original.pop("currentPhase")
        stages = original["stages"]
        state.save(update_fields=["state"])
        response = self.send("PROJECT_PHASE_SETTINGS", {"currentPhase": "testing"}, project, 1)
        self.assertEqual(response.status_code, 200, response.content)
        state.refresh_from_db()
        self.assertEqual(state.state["project"]["stages"], stages)
        self.assertEqual(state.state["project"]["currentPhase"], "testing")
        self.assertEqual(len(state.state["project"]["phases"]), 4)

    def test_workspace_exposes_same_current_phase_and_risk_only_to_project_members(self):
        project, created = self.create(currentPhase="requirement", phases=[
            {"key": "requirement", "deadlineAt": "2000-12-10T08:00:00+00:00", "nodeName": "需求会议"},
        ])
        project.members.add(self.tester)
        self.client.force_login(self.tester)
        row, = self.client.get("/api/v1/mgmt/workspace/").json()["data"]["projects"]
        self.assertEqual(row["current_phase"], created["currentPhase"])
        self.assertEqual(row["current_phase_info"]["node_name"], "需求会议")
        self.assertEqual(row["risk_level"], created["riskLevel"])
        self.assertEqual(row["risk_level"], "critical")
        self.assertEqual(row["phases"][0]["deadline_at"], created["currentPhaseInfo"]["deadlineAt"])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get("/api/v1/mgmt/workspace/").json()["data"]["projects"], [])

    def test_overdue_stage_updates_both_snapshots_and_preserves_quality_source(self):
        project, _ = self.create()
        persisted = PmState.objects.get(project=project)
        stage = persisted.state["project"]["stages"][0]
        stage["end"] = "2000-01-01"
        stage["defects"] = [{"id": "risk-1", "title": "接口异常", "severity": "S1", "status": "OPEN"}]
        persisted.save(update_fields=["state"])
        row, = self.client.get("/api/v1/mgmt/workspace/").json()["data"]["projects"]
        snapshot, = self.client.get(self.url).json()["data"]["model"]["projects"]
        self.assertEqual(snapshot["currentPhaseInfo"]["riskLevel"], "normal")
        self.assertEqual((row["risk_level"], snapshot["riskLevel"]), ("critical", "critical"))
        summary = next(view for view in row["brief"]["stages"] if view["key"] == stage["key"])
        self.assertEqual(summary["riskLevel"], "critical")
        self.assertEqual(summary["defects"][0]["id"], "risk-1")
        from .worklogs import brief_stages
        self.assertNotIn("defects", brief_stages([stage], "VIEWER")[0])

    def test_controlled_project_snapshot_does_not_expose_phase_configuration(self):
        project, _ = self.create(phases=[{"key": "requirement", "nodeName": "受控项目节点"}])
        state = PmState.objects.get(project=project)
        state.state["project"]["classification"] = "CONTROLLED"
        state.save(update_fields=["state"])
        row, = self.client.get(self.url).json()["data"]["model"]["projects"]
        self.assertNotIn("phases", row)
        self.assertNotIn("currentPhaseInfo", row)
        self.assertNotIn("受控项目节点", str(row))
