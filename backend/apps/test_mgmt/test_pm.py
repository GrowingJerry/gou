import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase

from apps.core.models import PlatformAccount, Project


class PmFlows(TestCase):
    url = "/api/v1/mgmt/pm/"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("lead")
        PlatformAccount.objects.create(user=cls.owner, role=PlatformAccount.Role.SUPERVISOR)
        cls.member = users.create_user("tester")
        cls.admin = users.create_user("reviewer", is_staff=True)
        PlatformAccount.objects.create(user=cls.admin, role=PlatformAccount.Role.SUPERVISOR)
        cls.p = Project.objects.create(name="真实项目", owner=cls.owner)
        cls.p.members.add(cls.member)
        cls.other = Project.objects.create(name="其他项目", owner=cls.admin)

    def project_row(self, model):
        return next(p for p in model["projects"] if p["id"] == str(self.p.pk))

    def setUp(self):
        self.client.force_login(self.owner)

    def post(self, kind, data, rev=0, key=None, target=None, stage=None, file=None):
        cmd = {
            "id": key or str(uuid4()),
            "type": kind,
            "data": data,
            "expectedRevision": rev,
            "projectId": None if kind == "PROJECT_CREATE" else str(target or self.p.pk),
            "stageId": stage,
        }
        if file:
            return self.client.post(
                self.url + "commands/", {"command": json.dumps(cmd), "attachment": file}
            )
        return self.client.post(
            self.url + "commands/", cmd, content_type="application/json"
        )

    def test_read_only_snapshot_of_core_project_and_empty_scope(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        snapshot = response.json()["data"]
        p = self.project_row(snapshot["model"])
        self.assertEqual(
            (p["name"], p["id"], p["revision"]), (self.p.name, str(self.p.pk), 0)
        )
        self.assertEqual((len(p["stages"]), len(p["tasks"])), (6, 16))
        self.assertEqual(p["tasks"][0]["owner"], "lead")
        self.assertFalse(hasattr(Project.objects.get(pk=self.p.pk), "pm_state"))
        self.client.force_login(get_user_model().objects.create_user("empty"))
        self.assertEqual(
            self.client.get(self.url).json()["data"]["model"]["projects"], []
        )
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_task_review_replay_and_conflict(self):
        data = {"id": f"{self.p.pk}-task-1", "action": "submit", "evidence": "交付物"}
        key = str(uuid4())
        for _ in range(2):
            result = self.post("TASK_ACTION", data, key=key)
            self.assertEqual(result.status_code, 200, result.content)
            self.assertEqual(
                self.project_row(result.json()["data"]["model"])["revision"], 1
            )
        self.assertEqual(
            self.post(
                "TASK_ACTION", {**data, "evidence": "不同依据"}, key=key
            ).status_code,
            409,
        )
        self.assertEqual(self.post("PROJECT_EDIT", {"name": "旧名称"}).status_code, 409)
        review = {"id": data["id"], "action": "verify", "conclusion": "已核实"}
        self.assertEqual(self.post("TASK_ACTION", review, 1).status_code, 403)
        self.client.force_login(self.member)
        self.assertEqual(self.post("TASK_ACTION", review, 1).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.post("TASK_ACTION", review, 1).status_code, 200)
        self.client.force_login(self.owner)
        p = self.project_row(self.client.get(self.url).json()["data"]["model"])
        self.assertEqual((p["tasks"][0]["status"], p["revision"]), ("DONE", 2))

    def test_isolation_and_invalid_inputs_have_no_effect(self):
        self.client.force_login(self.member)
        self.assertEqual(
            self.post(
                "PROJECT_EDIT", {"name": "拒绝"}, target=self.other.pk
            ).status_code,
            404,
        )
        self.assertEqual(
            self.post(
                "TASK_CREATE",
                {"title": "错项目", "owner": "A", "stageId": f"{self.other.pk}-config"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.post(
                "TASK_CREATE", {"title": "注入", "owner": "A", "contributors": []}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.post("STAGE_START", {}, stage=f"{self.p.pk}-config").status_code, 403
        )
        self.p.members.remove(self.member)
        self.assertEqual(
            self.post("TASK_CREATE", {"title": "禁止", "owner": "A"}).status_code, 404
        )

    def test_create_is_atomic_and_tracks_real_project(self):
        result = self.post(
            "PROJECT_CREATE",
            {
                "name": "不能留下",
                "code": "ERR",
                "start": "2026-12-02",
                "end": "2026-12-01",
            },
        )
        self.assertEqual(result.status_code, 400)
        self.assertFalse(Project.objects.filter(name="不能留下").exists())
        key = str(uuid4())
        values = {"name": "新项目", "code": "PM-A", "tester": "乙"}
        for _ in range(2):
            result = self.post("PROJECT_CREATE", values, key=key)
            self.assertEqual(result.status_code, 200, result.content)
        record = Project.objects.get(name="新项目")
        self.assertEqual(str(record.pk), result.json()["data"]["projectId"])
        self.assertEqual(
            self.post("PROJECT_CREATE", {"name": "另一个", "code": "PM-A"}).status_code,
            409,
        )
        self.assertFalse(Project.objects.filter(name="另一个").exists())
        self.assertEqual(
            self.post(
                "PROJECT_EDIT", {"name": "改名"}, 1, target=record.pk
            ).status_code,
            200,
        )
        record.refresh_from_db()
        self.assertEqual(record.name, "改名")

    def test_attachment_commits_only_with_valid_command_and_scoped_download(self):
        stage = f"{self.p.pk}-config"
        fields = {
            "title": "问题",
            "contract": "C",
            "metric": "M",
            "kind": "MISSING",
            "missingReason": "缺项",
            "owner": "甲",
            "raisedBy": "乙",
            "raisedAt": "2026-01-01T01:00:00Z",
        }
        result = self.post(
            "ISSUE_CREATE",
            fields,
            stage=stage,
            file=SimpleUploadedFile("证据.txt", b"paper"),
        )
        self.assertEqual(result.status_code, 200, result.content)
        issue = self.project_row(result.json()["data"]["model"])["stages"][0]["issues"][0]
        file_id = issue["attachmentId"]
        path = f"{self.url}{self.p.pk}/attachments/{file_id}/"
        download = self.client.get(path)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(b"".join(download.streaming_content), b"paper")
        self.assertEqual(
            self.client.get(
                path.replace(f"/{self.p.pk}/", f"/{self.other.pk}/")
            ).status_code,
            404,
        )
        self.assertEqual(
            self.post(
                "ISSUE_CREATE", dict(fields, attachmentId=file_id), 1, stage=stage
            ).status_code,
            400,
        )

    def test_projection_respects_personal_todo_and_log_visibility(self):
        from .models import TodoItem, WorkLog

        for user in (self.owner, self.member):
            for status in ("pending", "done"):
                task = TodoItem.objects.create(
                    project=self.p,
                    owner=user,
                    title=f"{user.username}-{status}",
                    status=status,
                )
                if status == "pending":
                    source_task = task
            WorkLog.objects.create(
                project=self.p,
                task=source_task,
                created_by=user,
                work_date="2026-01-01",
                request_key=uuid4(),
                request_fingerprint="0" * 64,
                stage="configuration",
                content="工作",
                outcome="结果",
            )
        self.client.force_login(self.member)
        model = self.client.get(self.url).json()["data"]["model"]
        self.assertEqual(
            [x["title"] for x in model.get("personalTodos", [])], ["tester-pending"]
        )
        self.assertEqual(
            [(x["recorderName"], x["stageId"]) for x in model["worklogs"]],
            [("tester", f"{self.p.pk}-config"), ("lead", f"{self.p.pk}-config")],
        )
        self.assertEqual(len(self.project_row(model)["tasks"]), 16)

    def test_signed_restore_is_atomic_project_wide_and_preserves_audit(self):
        backup = self.client.get(self.url + "backup/")
        self.assertEqual(backup.status_code, 200)
        backup = backup.json()["data"]
        self.assertEqual(
            self.post(
                "TASK_ACTION", {"id": f"{self.p.pk}-task-1", "action": "start"}
            ).status_code,
            200,
        )

        def restore(version, package=backup):
            return self.client.post(
                self.url + "restore/",
                {"backup": package, "expectedRevisions": {
                    str(self.p.pk): version,
                    str(self.other.pk): 0,
                }},
                content_type="application/json",
            )

        self.assertEqual(restore(0).status_code, 409)
        self.assertEqual(
            restore(1, dict(backup, signed=backup["signed"] + "X")).status_code, 400
        )
        self.client.force_login(self.member)
        self.assertEqual(restore(1).status_code, 403)
        self.client.force_login(self.owner)
        response = restore(1)
        self.assertEqual(response.status_code, 200, response.content)
        model = response.json()["data"]["model"]
        self.assertEqual(self.project_row(model)["tasks"][0]["status"], "TODO")
        self.assertEqual(self.project_row(model)["revision"], 2)
        project_audit = [a for a in model["audit"] if a["projectId"] == str(self.p.pk)]
        self.assertEqual(
            [a["type"] for a in project_audit], ["BACKUP_RESTORE", "TASK_ACTION"]
        )

    def test_project_name_boundary_matches_prototype(self):
        data = {"code": "PM200", "name": "测" * 200}
        self.assertEqual(self.post("PROJECT_CREATE", data).status_code, 200)
        self.assertTrue(Project.objects.filter(name=data["name"]).exists())
        self.assertEqual(
            self.post(
                "PROJECT_CREATE", {"code": "PM201", "name": "测" * 201}
            ).status_code,
            400,
        )

    def test_archived_and_controlled_projects_reject_changes(self):
        from .models import PmState

        self.assertEqual(
            self.post(
                "TASK_CREATE", {"title": "待复核", "owner": self.owner.username}
            ).status_code,
            200,
        )
        saved = PmState.objects.get(project=self.p)
        saved.state["project"]["archived"] = {"id": "archive-finished"}
        saved.save()
        self.assertEqual(
            self.post("PROJECT_PAUSE", {"reason": "测试"}, 1).status_code, 409
        )
        from .models import PmEvidence

        file = PmEvidence.objects.create(
            id=uuid4(), project=self.p, name="e.txt", content=b"x"
        )
        saved.state["project"].update(archived=None, classification="CONTROLLED")
        saved.save()
        self.assertEqual(
            self.post(
                "TASK_ACTION", {"action": "start", "id": f"{self.p.pk}-task-1"}, 1
            ).status_code,
            403,
        )
        self.assertEqual(PmState.objects.get(project=self.p).revision, 1)
        self.assertEqual(
            self.client.get(
                f"{self.url}{self.p.pk}/attachments/{file.pk}/"
            ).status_code,
            404,
        )

    def test_cross_stage_and_forged_check_or_role_are_refused(self):
        fields = {
            "metric": "MET-001",
            "contract": "HT",
            "description": "明确来源",
            "status": "PENDING",
        }
        stage = f"{self.p.pk}-config"
        bad = self.post("CHECK_SAVE", dict(fields, id="made-up"), stage=stage)
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(
            self.post(
                "CHECK_SAVE", fields, stage=f"{self.other.pk}-config"
            ).status_code,
            400,
        )
        self.client.force_login(self.member)
        raw = {
            "type": "PROJECT_PAUSE",
            "data": {"reason": "请求暂停"},
            "projectId": str(self.p.pk),
            "stageId": None,
            "expectedRevision": 0,
            "id": str(uuid4()),
            "actor": {"role": "SUPERVISOR"},
        }
        self.assertEqual(
            self.client.post(
                self.url + "commands/", raw, content_type="application/json"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.post("PROJECT_PAUSE", {"reason": "权限不足"}).status_code, 403
        )

    def test_never_exports_controlled_source_data(self):
        from .models import PmState

        self.assertEqual(
            self.post(
                "TASK_CREATE", {"title": "仅限内部", "owner": self.owner.username}
            ).status_code,
            200,
        )
        saved = PmState.objects.get(project=self.p)
        saved.state["project"]["classification"] = "CONTROLLED"
        saved.save()
        response = self.client.get(self.url)
        self.assertNotIn("仅限内部", response.json()["data"]["model"].__str__())

    def source_setup(self):
        import os
        from unittest.mock import patch

        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "QUALITY_TDSP_URL": "https://source.example.test",
                    "QUALITY_SOURCE_MAP": json.dumps({str(self.p.pk): {"tdsp": 18}}),
                },
            )
        )
        self.upstream = self.enterContext(patch("apps.test_mgmt.services.fetch"))
        self.source_state = {
            "stage": {"id": 18},
            "document": {
                "id": 21,
                "stageId": 18,
                "name": "计划",
                "documentType": "STP",
            },
            "selectedRevisionId": 31,
            "latestRevisionId": 31,
            "selectedRevision": {
                "id": 31,
                "versionLabel": "V1.0",
                "revisionBy": "tester",
            },
            "template": {
                "id": 12,
                "version": 3,
                "name": "计划模板",
                "documentType": "STP",
            },
            "fields": [{"body": "不得保存源系统正文"}],
        }
        self.upstream.return_value = {"code": 0, "data": self.source_state}
        self.link_data = {"docType": "PLAN", "documentId": "21", "revisionId": "31"}
        self.config_stage = f"{self.p.pk}-config"

    def test_source_link_keeps_revision_and_requires_independent_review(self):
        self.source_setup()
        key = str(uuid4())
        for _ in range(2):
            res = self.post(
                "DOC_LINK_SOURCE", self.link_data, stage=self.config_stage, key=key
            )
            self.assertEqual(res.status_code, 200, res.content)
        self.upstream.assert_called_once_with(
            "https://source.example.test/api/documents/21", params={"revisionId": 31}
        )
        model = res.json()["data"]["model"]
        doc = self.project_row(model)["stages"][0]["docs"][0]
        self.assertEqual(
            (
                doc["status"],
                doc["sourceRef"],
                doc["sourceRevisionId"],
                doc["cycle"],
                doc["sourceRevision"],
            ),
            ("DRAFT", "tdsp:18:21", 31, 1, 1),
        )
        self.assertNotIn("不得保存源系统正文", str(model))
        self.assertEqual(len(model["audit"]), 1)
        self.assertEqual(
            self.post(
                "DOC_SUBMIT", {"docType": "PLAN"}, 1, stage=self.config_stage
            ).status_code,
            200,
        )
        review = {
            "docType": "PLAN",
            "action": "approve",
            "conclusion": "核对来源及修订完成",
        }
        self.assertEqual(
            self.post("DOC_REVIEW", review, 2, stage=self.config_stage).status_code, 403
        )
        self.client.force_login(self.admin)
        ok = self.post("DOC_REVIEW", review, 2, stage=self.config_stage)
        self.assertEqual(ok.status_code, 200, ok.content)
        project = next(
            p
            for p in ok.json()["data"]["model"]["projects"]
            if p["id"] == str(self.p.pk)
        )
        self.assertEqual(project["stages"][0]["docs"][0]["status"], "APPROVED")

    def test_source_author_cannot_review_and_new_request_cannot_link_twice(self):
        self.source_setup()
        self.source_state["selectedRevision"]["revisionBy"] = self.admin.username
        linked = self.post("DOC_LINK_SOURCE", self.link_data, stage=self.config_stage)
        self.assertEqual(linked.status_code, 200, linked.content)
        again = self.post("DOC_LINK_SOURCE", self.link_data, 1, stage=self.config_stage)
        self.assertEqual(again.status_code, 409, again.content)
        self.assertIn("已关联", again.json()["message"])
        submitted = self.post(
            "DOC_SUBMIT", {"docType": "PLAN"}, 1, stage=self.config_stage
        )
        self.assertEqual(submitted.status_code, 200, submitted.content)
        self.client.force_login(self.admin)
        refused = self.post(
            "DOC_REVIEW",
            {"docType": "PLAN", "action": "approve", "conclusion": "审核"},
            2,
            stage=self.config_stage,
        )
        self.assertEqual(refused.status_code, 403, refused.content)
        self.assertEqual(refused.json()["data"]["reason"], "SELF_REVIEW")

    def test_config_stage_start_and_result_document_batch_identity(self):
        self.source_setup()
        revision = 0

        def act(kind, data, user=None):
            nonlocal revision
            self.client.force_login(user or self.owner)
            response = self.post(
                kind,
                data,
                revision,
                stage=None if kind == "PROJECT_EDIT" else self.config_stage,
            )
            self.assertEqual(response.status_code, 200, response.content)
            project = next(
                p
                for p in response.json()["data"]["model"]["projects"]
                if p["id"] == str(self.p.pk)
            )
            revision += 1
            self.assertEqual(project["revision"], revision)
            return project["stages"][0]

        def source(kind):
            upstream_type, doc_id = {
                "PLAN": ("STP", 21),
                "SPEC": ("STD", 22),
                "RECORD": ("STREC", 23),
                "REPORT": ("STR", 24),
            }[kind]
            self.source_state["document"].update(id=doc_id, documentType=upstream_type)
            self.source_state["template"]["documentType"] = upstream_type
            self.source_state["selectedRevisionId"] = doc_id + 10
            self.source_state["selectedRevision"]["id"] = doc_id + 10
            self.source_state["latestRevisionId"] = doc_id + 10
            return {
                "docType": kind,
                "documentId": str(doc_id),
                "revisionId": str(doc_id + 10),
            }

        act(
            "PROJECT_EDIT",
            {
                "name": self.p.name,
                "basis": "合同",
                "knownAt": "2025-01-01",
                "knownEvidence": "交接单",
                "start": "2025-01-02",
                "end": "2025-03-01",
                "chief": "负责人",
                "lead": self.owner.username,
                "product": "产品经理",
                "technical": "技术负责人",
                "tester": "测试员",
            },
        )
        act(
            "STAGE_INPUT",
            {
                "scope": "登录",
                "source": "基线一",
                "contract": "C1",
                "requirement": "R1",
                "prototype": "P1",
            },
        )
        act(
            "CHECK_SAVE",
            {
                "contract": "C1",
                "metric": "1",
                "description": "登录",
                "requirement": "R1",
                "prototype": "P1",
                "status": "MATCH",
            },
        )
        for kind in ("RECORD", "REPORT"):
            refused = self.post(
                "DOC_LINK_SOURCE", source(kind), revision, stage=self.config_stage
            )
            self.assertEqual(refused.status_code, 400, refused.content)
            self.assertIn("本周期送测批次", refused.json()["message"])
        for kind in ("PLAN", "SPEC"):
            act("DOC_LINK_SOURCE", source(kind))
            act("DOC_SUBMIT", {"docType": kind})
            act(
                "DOC_REVIEW",
                {"docType": kind, "action": "approve", "conclusion": "依据已核对"},
                self.admin,
            )
        stage = act(
            "CASE_CREATE",
            {
                "code": "TC-01",
                "title": "登录",
                "source": "R1",
                "precondition": "登录页",
                "steps": "输入",
                "expected": "进入工作台",
            },
        )
        act(
            "CASE_APPROVE",
            {"id": stage["cases"][0]["id"], "evidence": "评审单一"},
            self.admin,
        )
        batch = {
            "build": "构建一",
            "baseline": "基线一",
            "environment": "本机",
            "deliveryEvidence": "交付单一",
        }
        stage = act("BATCH_CREATE", batch)
        first = stage["batches"][0]
        self.assertEqual({d["type"] for d in first["docs"]}, {"PLAN", "SPEC"})
        stage = act("STAGE_START", {})
        self.assertEqual(
            (stage["status"], stage["batches"][0]["status"]), ("EXECUTING", "RUNNING")
        )
        for kind in ("RECORD", "REPORT"):
            stage = act("DOC_LINK_SOURCE", source(kind))
            doc = next(d for d in stage["docs"] if d["type"] == kind)
            self.assertEqual(
                (doc["batchId"], doc["cycle"], doc["sourceRevision"]),
                (first["id"], stage["cycle"], stage["inputRevision"]),
            )
        stage = act("BATCH_CREATE", dict(batch, build="构建二"))
        data = source("REPORT")
        old = self.post("DOC_LINK_SOURCE", data, revision, stage=self.config_stage)
        self.assertEqual(old.status_code, 409, old.content[:300])
        self.assertEqual(old.json()["data"]["reason"], "STALE")
        self.source_state["selectedRevisionId"] = self.source_state["selectedRevision"][
            "id"
        ] = self.source_state["latestRevisionId"] = 74
        stage = act("DOC_LINK_SOURCE", dict(data, revisionId="74"))
        report = next(d for d in stage["docs"] if d["type"] == "REPORT")
        self.assertEqual(report["history"][-1]["batchId"], first["id"])
        self.assertEqual(report["batchId"], stage["batches"][-1]["id"])

    def test_source_link_rejects_wrong_revision_type_project_or_outage(self):
        from requests import Timeout

        self.source_setup()
        for data in [
            dict(self.link_data, revisionId="99"),
            dict(self.link_data, docType="REPORT"),
            dict(self.link_data, documentId="22"),
        ]:
            result = self.post("DOC_LINK_SOURCE", data, stage=self.config_stage)
            self.assertGreaterEqual(result.status_code, 400)
        self.source_state["stage"]["id"] = 99
        self.assertEqual(
            self.post(
                "DOC_LINK_SOURCE", self.link_data, stage=self.config_stage
            ).status_code,
            409,
        )
        self.upstream.side_effect = Timeout("private host and diagnostics")
        res = self.post("DOC_LINK_SOURCE", self.link_data, stage=self.config_stage)
        self.assertEqual(res.status_code, 502)
        self.assertNotIn("private host", str(res.json()))
        bad = self.post(
            "DOC_LINK_SOURCE",
            dict(self.link_data, authorId="tester"),
            stage=self.config_stage,
        )
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(hasattr(Project.objects.get(pk=self.p.pk), "pm_state"))


@skipUnless(connection.vendor == "postgresql", "requires real PostgreSQL row locks")
class PmConcurrency(TransactionTestCase):
    def test_withdraw_racing_independent_review(self):
        from .models import PmCommand, PmState

        lead = get_user_model().objects.create_user('reviewer')
        PlatformAccount.objects.create(user=lead, role=PlatformAccount.Role.SUPERVISOR)
        member = get_user_model().objects.create_user('submitter')
        project = Project.objects.create(name='并发撤回', owner=lead)
        project.members.add(member)
        url = '/api/v1/mgmt/pm/commands/'
        clients = [Client(), Client()]
        clients[0].force_login(member)
        clients[1].force_login(lead)

        def post(client, kind, data, rev, key=None):
            return client.post(url, {'type': kind, 'data': data, 'projectId': str(project.pk),
                                     'stageId': None, 'expectedRevision': rev, 'id': key or str(uuid4())},
                               content_type='application/json').status_code

        key = str(uuid4())
        self.assertEqual(post(clients[1], 'TASK_CREATE', {'title': '交付', 'ownerId': f'user-{member.pk}'}, 0, key), 200)
        tid = key + '-object'
        self.assertEqual(post(clients[0], 'TASK_ACTION', {'id': tid, 'action': 'submit', 'evidence': '记录'}, 1), 200)
        barrier = Barrier(2, timeout=10)

        def race(client, data):
            try:
                barrier.wait()
                return post(client, 'TASK_ACTION', {'id': tid, **data}, 2)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(race, clients, [{'action': 'withdraw'}, {'action': 'verify', 'conclusion': '通过'}]))
        self.assertCountEqual(results, [200, 409])
        saved = PmState.objects.get(project=project)
        self.assertEqual(saved.revision, 3)
        self.assertEqual(PmCommand.objects.filter(project=project).count(), 3)
        task = next(t for t in saved.state['project']['tasks'] if t['id'] == tid)
        self.assertEqual(task['status'], 'IN_PROGRESS' if results[0] == 200 else 'DONE')

    def test_one_of_two_writers_at_the_same_revision_commits(self):
        user = get_user_model().objects.create_user("concurrent-owner")
        PlatformAccount.objects.create(user=user, role=PlatformAccount.Role.SUPERVISOR)
        p = Project.objects.create(name="并发测试", owner=user)
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(user)
        barrier = Barrier(2, timeout=10)

        def write(client):
            try:
                barrier.wait()
                return client.post(
                    "/api/v1/mgmt/pm/commands/",
                    {
                        "type": "TASK_CREATE",
                        "data": {"title": "仅一次", "owner": user.username},
                        "projectId": str(p.pk),
                        "stageId": None,
                        "expectedRevision": 0,
                        "id": str(uuid4()),
                    },
                    content_type="application/json",
                ).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(write, clients))
        self.assertCountEqual(statuses, [200, 409])
        saved = clients[0].get("/api/v1/mgmt/pm/").json()["data"]["model"]
        self.assertEqual(
            (saved["projects"][0]["revision"], len(saved["audit"])), (1, 1)
        )
