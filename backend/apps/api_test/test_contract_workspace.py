import json
import os
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import include, path

from apps.core.models import PlatformAccount, Project
from apps.test_mgmt import factory
from apps.test_mgmt.delivery_models import DeliveryEnvironment, DeliveryUse, TestSubmission
from apps.test_mgmt.factory_models import FactoryRun
from apps.test_mgmt.models import ManagedTestCase, ReportArtifact, TodoItem

from .contracts import apply_preview, create_preview, save_scenario
from .models import ContractOperation, ContractRevision, ContractRun
from .test_contract_schema import contract, response


urlpatterns = [path("api/v1/mgmt/<int:project_id>/contracts/", include("apps.api_test.contract_urls"))]


@override_settings(ROOT_URLCONF=__name__)
class ContractWorkspaceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("contract-owner")
        PlatformAccount.objects.create(user=self.user, role=PlatformAccount.Role.SUPERVISOR)
        self.project = Project.objects.create(name="Orders QA", owner=self.user)
        self.case = ManagedTestCase.objects.create(project=self.project, case_id="CT-1", name="取消订单")
        self.submission = SimpleNamespace(pk=8, requested_sha="a" * 40, actual_sha="a" * 40, repository_id=1)

    def draft(self, name, *, required=False, changed=False):
        schema = {"type": "object", "properties": {"state": {"type": "integer" if changed else "string"}}}
        return create_preview(self.project, self.user, self.submission, "manual", contract({
            name: {"post": {"parameters": [{"in": "query", "name": "revision", "required": required,
                                           "schema": {"type": "integer"}}],
                            "responses": {"200": response(schema)}}}}
        ), "")

    def test_confirmed_rename_keeps_operation_id_scenario_and_old_snapshot(self):
        old_key, new_key = "POST /orders/{id}/cancel", "POST /v2/orders/{id}/cancel"
        old = apply_preview(self.project, self.user, self.draft(old_key[5:]).id, [])
        op_id = old.operation_ids[old_key]
        scenario = save_scenario(self.project, self.user, None, {
            "name": "取消后核对", "case_id": self.case.id,
            "steps": [{"key": "cancel", "operation_id": op_id, "path": {"id": "{{data.id}}"},
                       "assertions": [{"op": "equals", "pointer": "/state", "value": "CANCELLED"}]}],
        })
        preview = self.draft(new_key[5:], required=True, changed=True)
        self.assertEqual(preview.diff["added"][0]["key"], new_key)
        self.assertEqual(preview.diff["removed"][0]["affected"][0]["id"], scenario.id)
        applied = apply_preview(self.project, self.user, preview.id, [{"from": old_key, "to": new_key}])
        self.assertEqual(applied.operation_ids[new_key], op_id)
        self.assertEqual(ContractOperation.objects.get(pk=op_id).path, new_key[5:])
        self.assertEqual(applied.diff["renamed"][0]["required_added"], ["query.revision"])
        self.assertEqual(applied.diff["renamed"][0]["responses_changed"][0]["status"], "200")
        scenario.refresh_from_db()
        old.refresh_from_db()
        self.assertEqual(scenario.version, 1)
        self.assertEqual(scenario.steps[0]["assertions"][0]["value"], "CANCELLED")
        self.assertEqual(scenario.steps[0]["path"]["id"], "{{data.id}}")
        self.assertIn(old_key, old.operations)
        self.assertNotIn(new_key, old.operations)

    def test_changed_required_and_schema_preview_is_persisted_and_stale_import_rejected(self):
        apply_preview(self.project, self.user, self.draft("/orders").id, [])
        preview = self.draft("/orders", required=True, changed=True)
        stale = self.draft("/orders-v2")
        stored = ContractRevision.objects.get(pk=preview.id)
        change = stored.diff["changed"][0]
        self.assertEqual(change["required_added"], ["query.revision"])
        self.assertEqual(change["responses_changed"][0]["after"]["properties"]["state"]["type"], "integer")
        apply_preview(self.project, self.user, preview.id, [])
        with self.assertRaisesMessage(ValueError, "已更新"):
            apply_preview(self.project, self.user, stale.id, [])
        stale.refresh_from_db()
        self.assertIsNone(stale.version)

    def test_project_permissions_and_no_preview_overwrite(self):
        other = User.objects.create_user("unrelated")
        preview = self.draft("/orders")
        url = f"/api/v1/mgmt/{self.project.id}/contracts/imports/{preview.id}/"
        self.client.force_login(other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(f"{url}apply/", {"renames": []}, content_type="application/json").status_code, 404)
        PlatformAccount.objects.create(user=other, role=PlatformAccount.Role.TESTER)
        self.project.members.add(other)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(f"{url}apply/", json.dumps({"renames": []}),
                                          content_type="application/json").status_code, 200)
        self.client.force_login(self.user)
        self.assertEqual(self.client.patch(url, "{}", content_type="application/json").status_code, 405)

    def test_all_three_import_sources_use_the_submission_and_never_fetch_arbitrary_url(self):
        sub = self.delivery()
        self.client.force_login(self.user)
        raw = contract({"/orders": {"get": {"responses": {"200": response()}}}})
        with patch("apps.api_test.contract_views.delivery.read_contract", return_value=(raw, "spec/openapi.json")) as read:
            for source in ("repository", "artifact", "manual"):
                body = {"submission_id": sub.pk, "source": source}
                if source == "manual":
                    body["content"] = raw.decode()
                draft = self.post("imports/", body)
                self.assertEqual(draft.status_code, 201)
                data = draft.json()["data"]
                self.assertEqual((data["commit_sha"], data["source"], data["version"]), (sub.requested_sha, source, None))
                self.assertEqual(data["source_path"], "" if source == "manual" else "spec/openapi.json")
            self.assertEqual([call.args[1] for call in read.call_args_list], ["repository", "artifact"])
            self.assertEqual(self.post("imports/", {"submission_id": sub.pk, "source": "repository",
                                                  "content": "https://unapproved.example.test"}).status_code, 400)
            self.assertEqual(read.call_count, 2)

    def delivery(self):
        base = "https://orders-qa.example.test"
        targets = {base + "/orders": ["POST"]}
        for step in factory.cancellation_preset("pending")["steps"]:
            for field, method in (("path", "POST"), ("verify_path", "GET"),
                                  ("cleanup_path", "POST"), ("cleanup_verify_path", "GET")):
                targets[base + step[field]] = [method]
        env = DeliveryEnvironment.objects.create(project=self.project, name="验收环境", target="orders-qa",
                                                 access_url=base, mode="shared", responsible=self.user)
        requested = self.submission.requested_sha
        row = TestSubmission.objects.create(project=self.project, environment=env, title="订单送测", ref_type="manual",
                                            ref=requested, requested_sha=requested, actual_sha=requested, access_url=base,
                                            status="ready")
        env.current_submission = row
        env.save(update_fields=["current_submission"])
        scope = str(self.project.pk)
        self.enterContext(patch.dict(os.environ, {
            "QUALITY_DELIVERY_APPROVALS": json.dumps({scope: {"targets": {"orders-qa": {
                "access_url": base, "health_url": base + "/version", "headers_env": "CONTRACT_FIXTURE_HEADERS",
            }}}}),
            "CONTRACT_FIXTURE_HEADERS": '{"Authorization":"Bearer fixture-only"}',
            "QUALITY_HTTP_TARGETS": json.dumps({scope: targets}),
        }))
        return row

    def post(self, suffix, body, **headers):
        return self.client.post(f"/api/v1/mgmt/{self.project.pk}/contracts/{suffix}", body,
                                content_type="application/json", **headers)

    def execution_fixture(self, sub):
        self.client.force_login(self.user)
        rules = [{"name": "quantity", "kind": "integer", "min": 1, "max": 5},
                 {"name": "description", "kind": "constant", "value": "fixture-private-input"}]
        rows = factory.generate_samples(rules, 2, 2)
        rows[1].update(intent="重复取消不得重复退款", expected="原退款次数不变")
        version = factory.create_template(self.project, self.user, {"name": "订单行", "rules": rules, "rows": rows})
        recipe = factory.create_recipe(self.project, self.user, factory.cancellation_preset("pending"))
        raw = contract({"/orders": {"post": {"parameters": [
            {"in": "query", "name": name, "schema": {"type": "string"}} for name in ("order", "quantity")
        ], "responses": {"200": response({"type": "object", "required": ["state"]})}}}})
        rev = apply_preview(self.project, self.user, create_preview(self.project, self.user, sub, "manual", raw, "").id, [])
        scenario = save_scenario(self.project, self.user, None, {
            "name": "取消后核对", "case_id": self.case.id,
            "steps": [{"key": "cancel", "operation_id": rev.operation_ids["POST /orders"],
                       "query": {"order": "{{data.recipe.order_id}}", "quantity": "{{data.quantity}}"},
                       "assertions": [{"op": "equals", "pointer": "/state", "value": "CANCELLED"}]}],
        })
        selection = {"template_version_id": version.pk, "recipe_id": recipe.pk,
                     "row_ids": [row["row_id"] for row in reversed(version.rows)]}
        return scenario, version, {"submission_id": sub.pk, "selection": selection}

    @override_settings(ROOT_URLCONF="config.urls")
    @patch("apps.api_test.contract_execution.evidence_for_case", return_value=["expert-opinion:7:2", "non-report-source-text"])
    @patch("apps.api_test.contract_runner.send")
    @patch("apps.test_mgmt.delivery.health")
    @patch("apps.test_mgmt.factory_runs.exchange")
    def test_run_combines_factory_sample_and_recipe_used_under_lease_and_freezes_report(self, exchange, health, send, _knowledge):
        sub = self.delivery()
        health.return_value = "ready", sub.requested_sha
        scenario, version, payload = self.execution_fixture(sub)
        from apps.test_mgmt.models import TestPlan

        plan = TestPlan.objects.create(project=self.project, name="契约计划", case_ids=[self.case.pk])
        payload["plan_id"] = plan.pk
        selection = payload["selection"]

        def prepare(submission, method, endpoint, values):
            self.assertTrue(DeliveryUse.objects.filter(submission=submission, ended_at__isnull=True).exists())
            created = "fixture-business-user-7777" if endpoint.endswith("users") else "fixture-business-order-8888"
            return 201, {"state": "applied", "created": True, "id": created,
                         "factory_owner": values["factory_owner"], "factory_operation": values["factory_operation"]}

        def runtime(url, method, query, headers, body, read_body):
            self.assertTrue(DeliveryUse.objects.filter(submission=sub, ended_at__isnull=True).exists())
            self.assertEqual(headers["Authorization"], "Bearer fixture-only")
            self.assertEqual(query["order"], "fixture-business-order-8888")
            return 200, {"state": "sensitive-response"}, None

        exchange.side_effect, send.side_effect = prepare, runtime
        path = f"scenarios/{scenario.pk}/runs/"
        preview = self.post(path + "preview/", payload)
        self.assertEqual(preview.status_code, 200, preview.json())
        self.assertEqual((preview.json()["data"]["health_calls"], preview.json()["data"]["total_calls"]), (1, 7))
        self.assertFalse(DeliveryUse.objects.exists())
        key = str(uuid4())
        run = self.post(path, payload, HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(run.status_code, 201, run.json())
        data = run.json()["data"]
        evidence = data["summary"]
        self.assertEqual(data["status"], "failed")
        self.assertEqual(evidence["first_failure"]["reason"], "business_assertion")
        self.assertEqual(evidence["contract"]["commit_sha"], sub.requested_sha)
        self.assertEqual(evidence["environment"]["actual_sha"], sub.actual_sha)
        self.assertEqual(evidence["case"]["id"], scenario.case_id)
        actions = f"/api/v1/mgmt/{self.project.pk}/actions/"
        preview = self.client.post(actions + "plan-preview/", {"id": plan.pk}, content_type="application/json").json()["data"]
        row = preview["cases"][0]
        self.assertEqual(row["suggested"], "failed")
        self.assertEqual(row["execution"], {"source": "contract", "run_id": data["id"],
                                            "report_id": data["report_id"], "status": "failed"})
        confirmed = self.client.post(actions + "plan/", {"id": plan.pk, "plan_version": plan.version,
            "confirmation": preview["confirmation"], "results": [{"case_id": self.case.pk, "status": "failed",
            "version": row["version"], "execution": row["execution"]}]}, content_type="application/json")
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        saved = ReportArtifact.objects.get(pk=confirmed.json()["data"]["report_id"]).summary["cases"][0]
        self.assertEqual((saved["method"], saved["execution"]), ("execution", row["execution"]))
        self.assertEqual(evidence["knowledge"], ["expert-opinion:7:2"])
        self.assertEqual(evidence["sample"]["version_id"], version.pk)
        self.assertEqual(evidence["recipe"]["id"], selection["recipe_id"])
        self.assertEqual([row["row_id"] for row in evidence["data"]["rows"]], selection["row_ids"])
        self.assertEqual(evidence["data"]["rows"][0]["intent"], "重复取消不得重复退款")
        self.assertEqual(evidence["data"]["rows"][0]["expected"], "原退款次数不变")
        self.assertEqual([call.args[2]["quantity"] for call in send.call_args_list],
                         [row["values"]["quantity"] for row in reversed(version.rows)])
        self.assertEqual(evidence["data"]["rows"][0]["inputs"]["quantity"], "[已隐藏]")
        self.assertEqual(evidence["data"]["rows"][0]["inputs"]["description"], "[已隐藏]")
        self.assertIn("8888", evidence["data"]["rows"][0]["outputs"]["order_id"])
        for secret in ("fixture-only", "sensitive-response", "fixture-business-order-8888",
                       "non-report-source-text", "fixture-private-input"):
            self.assertNotIn(secret, json.dumps(evidence))
        todo = TodoItem.objects.get(project=self.project, payload__report_id=data["report_id"])
        self.assertFalse({"factory_run_id", "factory_step", "factory_row"} & todo.payload.keys())
        self.assertFalse(DeliveryUse.objects.filter(ended_at__isnull=True).exists())
        self.assertEqual(self.post(path, payload, HTTP_IDEMPOTENCY_KEY=key).json()["data"]["id"], data["id"])
        self.assertEqual((exchange.call_count, send.call_count, health.call_count), (4, 2, 1))
        self.case.expected = "更新用例不影响历史快照"
        self.case.save()
        self.assertEqual(ReportArtifact.objects.get(pk=data["report_id"]).summary, evidence)
        self.assertEqual(ContractRun.objects.count(), 1)

    @patch("apps.api_test.contract_runner.send")
    @patch("apps.test_mgmt.delivery.health")
    @patch("apps.test_mgmt.factory_runs.exchange")
    def test_recipe_failures_link_todo_to_first_row_and_zero_based_step(self, exchange, health, send):
        sub = self.delivery()
        health.return_value = "ready", sub.requested_sha
        scenario, _, payload = self.execution_fixture(sub)
        path = f"scenarios/{scenario.pk}/runs/"
        row_id = payload["selection"]["row_ids"][0]

        def not_applied(submission, method, endpoint, values):
            return 422, {"state": "not_applied", "message": "fixture-private-response",
                         "factory_owner": values["factory_owner"], "factory_operation": values["factory_operation"]}

        for status, state, reason in (("data_failed", "failed", "data_preparation"),
                                      ("unconfirmed", "unconfirmed", "recipe_unconfirmed")):
            with self.subTest(status=status):
                exchange.side_effect = not_applied if status == "data_failed" else lambda *args: (None, {})
                response = self.post(path, payload)
                self.assertEqual(response.status_code, 201, response.json())
                result = response.json()["data"]
                summary = result["summary"]
                run = FactoryRun.objects.get(project=self.project, pk=summary["recipe"]["run_id"])
                self.assertEqual(run.status, state)
                self.assertEqual(result["status"], status)
                self.assertEqual(summary["steps"], [])
                self.assertEqual(summary["first_failure"], {"reason": reason, "row_id": row_id, "recipe_step": 0, "state": state})
                self.assertEqual(summary["data"]["recipe_run_id"], run.pk)
                self.assertEqual(summary["data"]["rows"][0]["intent"], "重复取消不得重复退款")
                self.assertEqual(summary["data"]["rows"][0]["expected"], "原退款次数不变")
                self.assertEqual(summary["data"]["rows"][0]["inputs"]["description"], "[已隐藏]")
                self.assertNotIn("fixture-private", json.dumps(summary))
                todo = TodoItem.objects.get(project=self.project, payload__report_id=result["report_id"])
                self.assertEqual({key: todo.payload[key] for key in ("factory_run_id", "factory_step", "factory_row")},
                                 {"factory_run_id": run.pk, "factory_step": 0, "factory_row": row_id})
                self.assertEqual(todo.payload["requires_review"], status == "unconfirmed")
                self.assertFalse(DeliveryUse.objects.filter(ended_at__isnull=True).exists())
        blocked = self.post(path, payload)
        self.assertEqual(blocked.status_code, 409, blocked.json())
        self.assertEqual(exchange.call_count, 2)
        send.assert_not_called()
