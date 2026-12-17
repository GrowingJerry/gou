"""Exercise session isolation, real local runners, immutable reports and source contracts."""

import json
import os
from datetime import timedelta
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from apps.core.tests.factories import create_supervisor
from apps.core.models import Project
from .services import sync_source

from .models import (
    ActionReceipt,
    ActivityLog,
    DeploymentJob,
    KnowledgeArticle,
    ManagedTestCase,
    ReportArtifact,
    TestPlan,
    TodoItem,
    WorkLog,
)


class WorkLogTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_supervisor("workbench-owner")
        cls.member = User.objects.create_user("workbench-member")
        cls.peer = User.objects.create_user("workbench-peer")
        cls.project = Project.objects.create(owner=cls.owner, name="工作台项目")
        cls.other = Project.objects.create(owner=cls.owner, name="另一项目")
        cls.project.members.add(cls.member, cls.peer)
        cls.task = TodoItem.objects.create(project=cls.project, owner=cls.member, title="验收核对",
                                           payload={"stage": "acceptance", "requires_review": True})
        cls.today = timezone.localdate().isoformat()

    def setUp(self):
        self.client.force_login(self.member)
        self.path = f"/api/v1/mgmt/{self.project.pk}/work-logs/"
        self.overview = "/api/v1/mgmt/workspace/"
        self.fields = {"work_date": self.today, "stage": "acceptance", "task_id": self.task.pk,
                       "content": "执行验收检查", "outcome": "登记差异", "original": "今天检查验收 2.5小时", "hours": "2.50"}

    def create(self, fields=None, key=None):
        return self.client.post(self.path, self.fields if fields is None else fields, content_type="application/json",
                                headers={"Idempotency-Key": str(key or uuid4())})

    def test_record_save_retry_correction_void_and_shared_views(self):
        key = uuid4()
        response = self.create(key=key)
        self.assertEqual(response.status_code, 201, response.content)
        row = response.json()["data"]
        self.assertEqual(self.create(key=key).json()["data"]["id"], row["id"])
        self.assertEqual(self.create(self.fields | {"outcome": "不同结果"}, key).status_code, 409)
        url = f"{self.path}{row['id']}/"
        before = self.client.get(self.overview, {"person": "", "task": self.task.pk}).json()["data"]
        self.assertEqual(before["metrics"]["hours"], "2.50")
        self.assertEqual(before["metrics"]["verified"], 0)
        self.assertEqual(before["events"][0]["id"], row["id"])
        self.assertEqual(before["trend"][self.today], 1)
        correct = {**self.fields, "outcome": "已复核差异", "hours": None,
                   "reason": "修订工时", "version": 1, "action": "correct"}
        response = self.client.patch(url, correct, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        corrected = response.json()["data"]
        self.assertEqual(corrected["corrections"][0]["before"]["outcome"], "登记差异")
        self.assertIsNone(corrected["hours"])
        self.assertEqual(self.client.patch(url, correct, content_type="application/json").status_code, 409)
        response = self.client.patch(url, {"version": 2, "action": "void", "reason": "重复录入"}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["original"], self.fields["original"])
        after = self.client.get(self.overview, {"voided": "1"}).json()["data"]
        self.assertEqual(after["metrics"]["count"], 0)
        self.assertFalse(after["events"])
        self.assertEqual(after["rows"][0]["void_reason"], "重复录入")
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "pending")
        self.assertCountEqual(ActivityLog.objects.values_list("action", flat=True), ["create", "correct", "void"])

    def test_invalid_write_rolls_back_and_scope_is_enforced(self):
        invalid = [
            {"hours": "24.01"}, {"hours": "NaN"}, {"hours": "0.001"}, {"hours": True},
            {"stage": "project"}, {"work_date": "2026-02-30"}, {"work_date": "9999-01-01"},
            {"content": "  "}, {"task_id": 2**60}, {"outcome": "x" * 4001},
        ]
        for changes in invalid:
            self.assertEqual(self.create(self.fields | changes).status_code, 400, changes)
        self.assertFalse(WorkLog.objects.exists())
        self.assertFalse(ActivityLog.objects.exists())
        row = self.create(self.fields | {"hours": "0"}).json()["data"]
        self.assertEqual(row["hours"], "0.00")
        self.client.force_login(self.peer)
        self.assertEqual(self.create().status_code, 201)
        self.assertEqual(self.client.get(f"{self.path}{row['id']}/").status_code, 200)
        self.assertEqual(self.client.get(self.overview, {"project": self.other.pk}).status_code, 404)
        self.assertEqual(self.client.get(self.overview, {"person": self.member.pk}).status_code, 200)
        self.assertEqual(self.client.get(self.overview, {"person": "all"}).status_code, 200)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.overview, {"person": "all"}).json()["data"]["total"], 2)

    def test_statistics_use_planned_due_or_verified_date_and_preserve_zero_hours(self):
        stamp = timezone.now()
        scheduled = TodoItem.objects.create(project=self.project, owner=self.member, due_at=stamp, title="今日到期")
        TodoItem.objects.filter(pk=scheduled.pk).update(created_at=stamp - timedelta(days=30))
        TodoItem.objects.create(project=self.project, owner=self.member, status="verified", due_at=stamp, title="按期验证")
        self.create(self.fields | {"hours": "0"})
        self.create(self.fields | {"hours": None})
        result = self.client.get(self.overview, {"start": self.today, "end": self.today}).json()["data"]
        self.assertEqual(result["task_states"], {"pending": 1, "in_progress": 0, "review": 0, "verified": 1})
        self.assertEqual(result["metrics"]["filled"], 1)
        self.assertEqual(result["daily"][0]["count"], 2)
        self.assertEqual(float(result["daily"][0]["hours"]), 0)
        self.assertEqual(result["calendar_total"], 2)
        self.assertEqual(len(result["calendar_rows"]), 2)

    def test_task_context_lists_active_history_across_dates_and_respects_scope(self):
        old = (timezone.localdate() - timedelta(days=35)).isoformat()
        created = self.create(self.fields | {"work_date": old}).json()["data"]
        voided = self.create().json()["data"]
        self.client.patch(f"{self.path}{voided['id']}/", {"version": 1, "action": "void", "reason": "重复"},
                          content_type="application/json")
        url = f"/api/v1/mgmt/{self.project.pk}/todos/{self.task.pk}/work-logs/"
        for user in (self.member, self.owner):
            self.client.force_login(user)
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, response.content)
            result = response.json()["data"]
            self.assertEqual(result["task"]["project_id"], self.project.pk)
            self.assertEqual(result["total"], 1)
            self.assertEqual([row["id"] for row in result["rows"]], [created["id"]])
            self.assertEqual(self.client.get(url, {"page": 0}).status_code, 400)
        self.client.force_login(self.peer)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(User.objects.create_user('outside-work-log'))
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_work_records_do_not_convert_general_todos_to_verified_tasks(self):
        TodoItem.objects.create(project=self.project, owner=self.member, status="done", title="办结待办")
        TodoItem.objects.create(project=self.project, owner=self.member, status="verified", title="独立验证",
                                payload={"stage": "acceptance"})
        TestPlan.objects.create(project=self.project, created_by=self.member, name="阶段计划", start_at=timezone.now())
        result = self.client.get(self.overview).json()["data"]
        self.assertEqual(result["metrics"]["verified"], 1)
        self.assertIn("milestone", {event["kind"] for event in result["events"]})
        self.assertEqual(self.client.get(self.overview, {"stage": "system"}).json()["data"]["metrics"]["verified"], 0)
        self.assertEqual(self.client.get(self.overview, {"start": "2026-08-02", "end": "2026-08-01"}).status_code, 400)


class WorkLogConcurrencyTests(TransactionTestCase):
    @skipUnless(connection.vendor == "postgresql", "row locking requires PostgreSQL")
    def test_concurrent_corrections_have_one_winner_and_one_audit_entry(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        user = User.objects.create_user("workbench-concurrent")
        project = Project.objects.create(owner=user, name="工作台并发测试")
        fields = {"work_date": timezone.localdate().isoformat(), "stage": "project", "task_id": None,
                  "content": "原始工作内容", "outcome": "原始成果"}
        client = Client()
        client.force_login(user)
        path = f"/api/v1/mgmt/{project.pk}/work-logs/"
        response = client.post(path, fields, content_type="application/json", headers={"Idempotency-Key": str(uuid4())})
        pk = response.json()["data"]["id"]
        barrier = Barrier(2, timeout=10)

        def change(outcome):
            try:
                worker = Client()
                worker.cookies = client.cookies.copy()
                barrier.wait()
                return worker.patch(f"{path}{pk}/", fields | {"outcome": outcome, "action": "correct",
                                    "version": 1, "reason": "同版本更正"}, content_type="application/json").status_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(change, ["成果 A", "成果 B"])), [200, 409])
        record = WorkLog.objects.get(pk=pk)
        self.assertEqual(record.version, 2)
        self.assertEqual(record.corrections[0]["before"]["outcome"], "原始成果")
        self.assertEqual(ActivityLog.objects.filter(action="correct").count(), 1)


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/projects/9/testcases"):
            payload = {"total": 1, "cases": [{"id": 8, "title": "登录流程", "pri": 1}]}
        elif self.path.startswith("/api/documents/6"):
            payload = {
                "code": 0,
                "data": {
                    "document": {"name": "验收指南", "id": 6},
                    "stage": {"id": self.server.stage},
                    "latestRevisionId": self.server.latest,
                    "selectedRevisionId": self.server.latest,
                    "revisions": [{"id": 2, "versionLabel": "v2"}],
                    "fields": [
                        {
                            "label": "范围",
                            "elementCode": "TEXT_MULTI",
                            "value": "登录测试",
                        }
                    ],
                },
            }
        elif self.path == "/api/stages/4/documents":
            payload = {
                "code": 0,
                "data": [{"id": 6, "name": "验收指南", "currentVersionLabel": "v2"}],
            }
        else:
            payload = {"ok": True}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode())

    def do_POST(self):
        if self.path == "/write":
            self.server.writes += 1
            self.close_connection = True
            return
        if self.path != "/api/documents/6/revisions":
            return self.send_error(404)
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.revisions.append(payload)
        self.server.latest += 1
        if self.server.lose_reply:
            return self.send_error(503)
        self.do_GET()

    def log_message(self, *_):
        pass


class RetiredSourceActionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_supervisor("source-owner")
        cls.member = User.objects.create_user("source-member")
        cls.outsider = User.objects.create_user("source-outsider")
        cls.project = Project.objects.create(owner=cls.owner, name="来源只读")
        cls.project.members.add(cls.member)
        case = ManagedTestCase.objects.create(
            project=cls.project, case_id="ZT-legacy", name="历史用例",
            source_ref="zentao:9:1", status="passed",
        )
        TestPlan.objects.create(project=cls.project, name="历史计划", case_ids=[case.pk], status="passed")
        KnowledgeArticle.objects.create(
            project=cls.project, title="历史文档", source_ref="tdsp:4:6",
            content="历史正文", status="published",
        )

    def test_retired_sync_rejects_before_upstream_receipts_or_business_changes(self):
        self.client.force_login(self.owner)
        models = (ManagedTestCase, KnowledgeArticle, TestPlan, ActivityLog, ActionReceipt)
        for source in ("zentao", "tdsp"):
            path = f"/api/v1/mgmt/{self.project.pk}/actions/sync-{source}/"
            previous_key = uuid4()
            ActionReceipt.objects.create(
                project=self.project, owner=self.owner, key=previous_key,
                fingerprint=sha256(json.dumps([f"sync-{source}", {}], sort_keys=True).encode()).hexdigest(),
                http_status=200, response={"code": 0, "data": {"count": 1}},
            )
            upstream_data = ({"total": 1, "cases": [{"id": 1, "title": "上游已更改"}]}
                             if source == "zentao" else {"code": 0, "data": [{"id": 6, "name": "上游已更改"}]})
            env = {"QUALITY_SOURCE_MAP": json.dumps({str(self.project.pk): {"zentao": 9, "tdsp": 4}}),
                   f"QUALITY_{source.upper()}_URL": "https://source.invalid"}
            for key in (None, str(uuid4()), "invalid-key", str(previous_key)):
                with self.subTest(source=source, key=key):
                    before = [list(model.objects.values()) for model in models]
                    headers = {} if key is None else {"HTTP_IDEMPOTENCY_KEY": key}
                    with patch.dict(os.environ, env), patch("apps.test_mgmt.services.fetch", return_value=upstream_data) as upstream:
                        response = self.client.post(path, {}, content_type="application/json", **headers)
                    self.assertEqual(response.status_code, 405, response.content)
                    upstream.assert_not_called()
                    self.assertEqual([list(model.objects.values()) for model in models], before)

    def test_retired_sync_keeps_authentication_and_project_access_checks(self):
        for source in ("zentao", "tdsp"):
            path = f"/api/v1/mgmt/{self.project.pk}/actions/sync-{source}/"
            for user, status in ((None, 403), (self.outsider, 404), (self.member, 405), (self.owner, 405)):
                with self.subTest(source=source, user=user):
                    self.client.logout()
                    if user:
                        self.client.force_login(user)
                    with patch("apps.test_mgmt.services.fetch") as upstream:
                        response = self.client.post(path, "not-json", content_type="application/json")
                    self.assertEqual(response.status_code, status, response.content)
                    upstream.assert_not_called()
        self.assertFalse(ActionReceipt.objects.exists())
        self.assertFalse(ActivityLog.objects.exists())


class PlatformTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_supervisor("owner")
        cls.member = User.objects.create_user("member")
        cls.other = User.objects.create_user("other")
        cls.project = Project.objects.create(owner=cls.owner, name="QA")
        cls.project.members.add(cls.member)

    def setUp(self):
        self.client.force_login(self.owner)
        self.root = f"/api/v1/mgmt/{self.project.id}/"

    def start_http_fixture(self):
        """仅实际发 HTTP 请求的用例启动回环服务；其余用例直接验业务和权限。"""
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        self.server.latest, self.server.stage = 2, 4
        self.server.revisions, self.server.lose_reply = [], False
        self.server.writes = 0
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        env = patch.dict(
            os.environ,
            {
                "QUALITY_HTTP_TARGETS": json.dumps(
                    {str(self.project.id): {self.base + "/health": ["GET"]}}
                ),
                "QUALITY_SOURCE_MAP": json.dumps(
                    {str(self.project.id): {"zentao": 9, "tdsp": 4}}
                ),
                "QUALITY_ZENTAO_URL": self.base,
                "QUALITY_TDSP_URL": self.base,
            },
        )
        env.start()
        self.addCleanup(env.stop)

    def post(self, path, data, status=201, **kwargs):
        response = self.client.post(
            self.root + path + "/", data, content_type="application/json", **kwargs
        )
        self.assertEqual(response.status_code, status, response.content)
        return response.json()["data"]

    def test_uncertain_post_preserves_evidence_and_does_not_replay(self):
        self.start_http_fixture()
        collection = self.post("collections", {"name": "写入与验证"})["id"]
        env = self.post("environments", {"name": "QA", "base_url": self.base})["id"]
        for method, path in [("POST", "/write"), ("GET", "/health")]:
            self.post("requests", {"name": path, "collection_id": collection, "method": method, "path": path})
        targets = json.dumps({str(self.project.pk): {self.base + "/write": ["POST"], self.base + "/health": ["GET"]}})
        body = {"id": collection, "environment_id": env}
        headers = {"HTTP_IDEMPOTENCY_KEY": str(uuid4())}
        with patch.dict(os.environ, {"QUALITY_HTTP_TARGETS": targets}):
            result = self.post("actions/api", body, 200, **headers)
            self.assertEqual(self.post("actions/api", body, 200, **headers), result)
            self.post("actions/api", {**body, "dataset_id": 82}, 409, **headers)
        self.assertEqual(self.server.writes, 1)
        report = ReportArtifact.objects.get(pk=result["report_id"])
        self.assertEqual(report.status, "unconfirmed")
        self.assertEqual([r["outcome"] for r in report.summary["checks"]], ["unconfirmed", "skipped"])
        self.assertEqual(ReportArtifact.objects.count(), 1)
        self.assertEqual(self.client.get(self.root + "todos/").json()["data"]["total"], 0)
        gate = TodoItem.objects.get(project=self.project, payload__report_id=report.pk)
        todo = self.client.get(self.root + f"todos/{gate.pk}/").json()["data"]
        self.assertEqual(todo["report_id"], report.pk)
        self.assertEqual(self.client.get(self.root + f"reports/{report.pk}/").status_code, 200)
        self.assertEqual(self.client.delete(self.root + f"todos/{todo['id']}/").status_code, 409)
        self.assertEqual(self.client.delete(self.root + f"collections/{collection}/").status_code, 409)
        self.post("actions/api", body, 409)
        self.post("actions/complete", {"id": todo["id"]}, 400)
        for _ in range(2):
            self.post("actions/complete", {"id": todo["id"], "review_note": "已核对上游实际写入"}, 200)
        self.assertEqual(ActivityLog.objects.filter(module="complete", result="success").count(), 1)
        self.assertEqual(self.client.get(self.root + f"todos/{todo['id']}/").json()["data"]["review_note"], "已核对上游实际写入")
        self.assertEqual(self.client.get(self.root + "snapshot/").json()["data"]["pending"], 0)

    def test_retired_generation_preserves_saved_dataset(self):
        self.post("datasets", {"name": "超限", "schema": ["sku"], "rows": [{"sku": 1}] * 1001}, 400)
        rows = [{"sku": "sku-0001"}, {"sku": 42}]
        ds = self.post("datasets", {"name": "已有批次", "schema": ["sku"], "rows": rows})["id"]
        headers = {"HTTP_IDEMPOTENCY_KEY": str(uuid4())}
        for extra in ({}, headers, headers):
            self.post("actions/generate-data", {"id": ds, "count": 1}, 410, **extra)
        detail = self.client.get(self.root + f"datasets/{ds}/").json()["data"]
        self.assertEqual(detail["rows"], rows)
        self.assertFalse(ActionReceipt.objects.filter(key=headers["HTTP_IDEMPOTENCY_KEY"]).exists())
        self.assertFalse(ActivityLog.objects.filter(module="generate-data", result="success").exists())

    def test_plan_invalidates_conclusion_but_preserves_original_report(self):
        case = self.post("cases", {"name": "登录", "status": "passed"})["id"]
        plan = self.post("plans", {"name": "首轮", "case_ids": [case]})["id"]
        result = self.post("actions/plan", {"id": plan}, 200)
        self.assertEqual(self.post("actions/plan", {"id": plan}, 200), result)
        for path, changes in [(f"plans/{plan}", {"version": "v2"}), (f"cases/{case}", {"expected": "显示用户"})]:
            self.assertEqual(self.client.patch(self.root + path + "/", changes, content_type="application/json").status_code, 200)
            self.assertEqual(TestPlan.objects.get(pk=plan).status, "draft")
        self.post("actions/plan", {"id": plan}, 400)
        self.assertEqual(ReportArtifact.objects.get(pk=result["report_id"]).status, "passed")

    def test_zentao_repeated_page_rolls_back_batch(self):
        self.start_http_fixture()
        batch = [{"id": n, "title": str(n)} for n in range(1, 51)]
        with patch("apps.test_mgmt.services.fetch", side_effect=[
            {"total": 51, "cases": batch}, {"total": 51, "cases": batch[:1]},
        ]):
            with self.assertRaises(ValueError):
                sync_source(self.project, self.owner, "zentao")
        self.assertFalse(ManagedTestCase.objects.exists())
        self.assertFalse(ActivityLog.objects.filter(action="sync-zentao", result="success").exists())
        sync_source(self.project, self.owner, "zentao")
        self.assertEqual(ManagedTestCase.objects.count(), 1)

    def test_release_reconciles_unconfirmed_switch_and_can_rollback(self):
        job_id = self.post("deployments", {"name": "预发布", "target": "staging"})["id"]
        self.post("deployments", {"name": "重复", "target": "staging"}, 409)
        body = {"id": job_id}
        with TemporaryDirectory() as directory:
            dist = Path(directory) / "dist"
            dist.mkdir()
            bundle = dist / "index.html"
            bundle.write_text("v1")
            slot = Path(directory) / "releases" / str(self.project.pk) / "staging"
            with self.settings(FRONTEND_DIST=dist), patch.dict(os.environ, {"QUALITY_RELEASE_ROOT": str(Path(directory) / "releases")}):
                first = self.post("actions/deploy", body, 200)["release"]
                bundle.write_text("v2")
                with patch("apps.test_mgmt.services.finalize_release", side_effect=OSError):
                    self.post("actions/deploy", body, 400)
                self.assertEqual((slot / "current" / "index.html").read_text(), "v2")
                self.assertTrue(DeploymentJob.objects.get(pk=job_id).pending_change)
                self.post("actions/deploy", body, 409)
                self.assertEqual(self.client.delete(self.root + f"deployments/{job_id}/").status_code, 409)
                self.assertNotEqual(self.post("actions/reconcile-deploy", body, 200)["release"], first)
                with patch("apps.test_mgmt.services.shutil.copytree", side_effect=OSError):
                    self.post("actions/deploy", body, 502)
                self.assertEqual((slot / "current" / "index.html").read_text(), "v2")
                self.assertEqual(self.post("actions/rollback-deploy", body, 200)["release"], first)
                self.assertEqual((slot / "current" / "index.html").read_text(), "v1")
                self.post("actions/rollback-deploy", body, 409)
        self.assertEqual(DeploymentJob.objects.get(pk=job_id).pending_change, {})

    def test_production_is_blocked_without_approval_workflow(self):
        job = self.post("deployments", {"name": "生产", "target": "production"})["id"]
        self.post("actions/deploy", {"id": job}, 403)
        self.owner.is_staff = True
        self.owner.save(update_fields=["is_staff"])
        self.post("actions/deploy", {"id": job}, 409)

    def test_denied_and_private(self):
        self.post("todos", {"title": "个人任务"}, 409)
        self.post("knowledge", {"title": "草稿"})
        self.client.force_login(self.member)
        self.assertEqual(
            self.client.get(self.root + "todos/").json()["data"]["total"], 0
        )
        self.assertEqual(
            self.client.get(self.root + "knowledge/").json()["data"]["total"], 1
        )
        self.post("cases", {"name": "成员维护"})
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.root + "snapshot/").status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.root + "reports/").status_code, 403)

    def test_api_data_report_todo(self):
        self.start_http_fixture()
        collection = self.post("collections", {"name": "冒烟"})["id"]
        env = self.post(
            "environments",
            {"name": "local", "base_url": self.base, "variables": {"key": "default"}},
        )["id"]
        dataset = self.post(
            "datasets",
            {"name": "编号", "schema": ["key"], "rows": [{"key": "A"}, {"key": "B"}]},
        )["id"]
        req = self.post(
            "requests",
            {
                "collection_id": collection,
                "name": "健康检查",
                "path": "/health",
                "expected_status": 201,
                "query": {"sku": "{{key}}"},
            },
        )["id"]
        result = self.post(
            "actions/api",
            {"id": collection, "environment_id": env, "dataset_id": dataset},
            200,
        )
        report = ReportArtifact.objects.get(pk=result["report_id"])
        self.assertEqual((report.total, report.failed), (2, 2))
        self.assertEqual(report.summary["checks"][0]["actual"], 200)
        self.assertEqual(self.client.get(self.root + "todos/").json()["data"]["total"], 0)
        task = TodoItem.objects.get(project=self.project, payload__report_id=report.pk)
        self.post("actions/complete", {"id": task.pk}, 200)
        self.assertEqual(
            self.client.patch(
                self.root + f"requests/{req}/",
                {"expected_status": 200},
                content_type="application/json",
            ).status_code,
            200,
        )
        self.assertEqual(
            self.post("actions/api", {"id": collection, "environment_id": env}, 200)[
                "status"
            ],
            "passed",
        )
        self.assertEqual(
            self.client.delete(self.root + f"reports/{report.id}/").status_code, 405
        )

    def test_perf_and_target_policy(self):
        self.start_http_fixture()
        scenario = self.post(
            "scenarios",
            {
                "name": "延迟",
                "endpoint": self.base + "/health",
                "users": 1,
                "duration_seconds": 1,
                "ramp_up_seconds": 0,
            },
        )["id"]
        result = self.post("actions/perf", {"id": scenario}, 200)
        report = ReportArtifact.objects.get(pk=result["report_id"])
        self.assertGreater(report.total, 0)
        self.assertGreater(report.summary["throughput"], 0)
        with patch.dict(os.environ, {"QUALITY_HTTP_TARGETS": "{}"}):
            self.post("actions/perf", {"id": scenario}, 400)
        self.assertEqual(ReportArtifact.objects.count(), 1)

    def test_legacy_source_records_and_plan(self):
        self.start_http_fixture()
        ManagedTestCase.objects.create(
            project=self.project, case_id="ZT-legacy", name="历史用例", source_ref="zentao:9:1",
        )
        KnowledgeArticle.objects.create(
            project=self.project, title="验收指南", source_ref="tdsp:4:6", status="published",
        )
        self.assertEqual(ManagedTestCase.objects.count(), 1)
        self.assertEqual(
            self.client.get(self.root + "knowledge/").json()["data"]["total"], 1
        )
        article_id = self.client.get(self.root + "knowledge/").json()["data"][
            "results"
        ][0]["id"]
        document = self.client.get(
            self.root + f"documents/{article_id}/revision/?revision=2"
        ).json()["data"]
        self.assertEqual(document["fields"][0]["value"], "登录测试")
        case = ManagedTestCase.objects.get()
        plan = self.post("plans", {"name": "验收", "case_ids": [case.pk]})["id"]
        self.post("actions/plan", {"id": plan}, 400)
        case.status = "passed"
        case.save()
        self.post("actions/plan", {"id": plan}, 200)
        self.assertEqual(
            self.client.delete(self.root + f"cases/{case.pk}/").status_code, 405
        )

    def test_tdsp_revision_is_read_only_even_with_legacy_write_mapping(self):
        self.start_http_fixture()
        article = KnowledgeArticle.objects.create(
            project=self.project, title="验收指南", source_ref="tdsp:4:6", status="published",
        )
        path = f"documents/{article.pk}/revision"
        mapping = json.dumps({str(self.project.pk): {"tdsp": 4, "tdsp_write": True}})
        with patch.dict(os.environ, {"QUALITY_SOURCE_MAP": mapping}):
            self.post(path, {"base_revision": 2, "label": "v3", "content": "验收"}, 405)
            data = self.client.get(self.root + path + "/").json()["data"]
            self.assertFalse(data["can_append"])
            self.assertEqual(self.server.revisions, [])
            self.server.stage = 7
            self.assertEqual(self.client.get(self.root + path + "/").status_code, 404)
            self.assertEqual(self.client.get(self.root + path + "/?revision=2&revision=3").status_code, 400)

    def test_publication(self):
        job = self.post("deployments", {"name": "前端", "target": "staging"})["id"]
        with (
            TemporaryDirectory() as d,
            self.settings(FRONTEND_DIST=Path(d) / "dist"),
            patch.dict(os.environ, {"QUALITY_RELEASE_ROOT": d + "/releases"}),
        ):
            self.post("actions/deploy", {"id": job}, 400)
            dist = Path(d) / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("QA")
            self.post("actions/deploy", {"id": job}, 200)
            self.assertEqual(
                (
                    Path(d)
                    / "releases"
                    / str(self.project.pk)
                    / "staging/current/index.html"
                ).read_text(),
                "QA",
            )
        self.assertTrue(ActivityLog.objects.filter(result="failed").exists())


@skipUnless(connection.vendor == "postgresql", "requires PostgreSQL concurrency semantics")
class ReceiptConcurrencyTest(TransactionTestCase):
    def test_in_flight_submission_only_grants_one_execution(self):
        owner = create_supervisor("receipt-owner")
        project = Project.objects.create(owner=owner, name="receipt-qa")
        todo = TodoItem.objects.create(project=project, owner=owner, title="并发核对")
        endpoint = f"/api/v1/mgmt/{project.pk}/actions/complete/"
        key = str(uuid4())
        entered, release = Event(), Event()
        results = []

        def send(client):
            return client.post(endpoint, {"id": todo.pk}, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key)

        def worker():
            close_old_connections()
            try:
                client = Client()
                client.force_login(owner)
                results.append(send(client).status_code)
            finally:
                close_old_connections()

        original = TodoItem.save

        def delayed_save(row, *args, **kwargs):
            entered.set()
            if not release.wait(8):
                raise RuntimeError("test did not release writer")
            return original(row, *args, **kwargs)

        self.client.force_login(owner)
        thread = Thread(target=worker)
        with patch.object(TodoItem, "save", delayed_save):
            thread.start()
            try:
                self.assertTrue(entered.wait(8))
                self.assertEqual(send(self.client).status_code, 409)
            finally:
                release.set()
                thread.join(8)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [200])
        self.assertEqual(send(self.client).status_code, 200)
        todo.refresh_from_db()
        self.assertEqual(todo.status, "done")
        self.assertEqual(ActivityLog.objects.filter(module="complete", result="success").count(), 1)
        self.assertEqual(ActionReceipt.objects.count(), 1)
