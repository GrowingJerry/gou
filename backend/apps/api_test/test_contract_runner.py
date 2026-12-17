import json
import os
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from .contract_runner import ContractTarget, execute_steps, normalize_steps, send
from .contract_schema import parse_contract
from .test_contract_schema import contract, response


class ContractRunnerTests(SimpleTestCase):
    def setUp(self):
        self.base = "https://qa.example.test/orders-app"
        self.ops = parse_contract(contract({
            "/orders": {"post": {"responses": {"201": response({
                "type": "object", "required": ["id"], "properties": {"id": {"type": "string"}},
            })}}},
            "/orders/{id}/cancel": {"post": {"responses": {"200": response({
                "type": "object", "required": ["state"], "properties": {"state": {"type": "string"}},
            })}}},
            "/orders/{id}": {"get": {"responses": {"200": response()}}},
            "/health": {"get": {"responses": {"200": response()}}},
        }))
        self.ops = {i: op for i, op in enumerate(self.ops.values(), 1)}
        ids = {f'{op["method"]} {op["path"]}': i for i, op in self.ops.items()}
        self.steps = normalize_steps([
            {"operation_id": ids["POST /orders"], "key": "create", "extract": {"order": "/id"}},
            {"operation_id": ids["POST /orders/{id}/cancel"], "key": "cancel",
             "path": {"id": "{{steps.create.order}}"},
             "assertions": [{"pointer": "/state", "op": "equals", "value": "CANCELLED"}]},
            {"operation_id": ids["GET /orders/{id}"], "key": "verify",
             "path": {"id": "{{steps.create.order}}"}, "depends_on": ["cancel"]},
            {"operation_id": ids["GET /health"], "key": "health"},
        ], self.ops)
        allowed = {self.base + op["path"]: [op["method"]] for op in self.ops.values()}
        self.enterContext(patch.dict(os.environ, {"QUALITY_HTTP_TARGETS": json.dumps({"1": allowed})}))
        self.target = ContractTarget(1, self.base, {"Authorization": "Bearer environment-only"})

    @patch("apps.api_test.contract_runner.send")
    def test_feedback_is_chained_and_only_dependents_stop_after_business_failure(self, transport):
        transport.side_effect = [(201, {"id": "private-order-id"}, None),
                                 (200, {"state": "sensitive-return"}, None), (200, None, None)]
        evidence = execute_steps(self.target, self.steps, self.ops, [{"id": "a", "values": {}}])
        self.assertIn("/orders/private-order-id/cancel", transport.call_args_list[1].args[0])
        self.assertTrue(transport.call_args_list[2].args[0].endswith("/health"))
        self.assertEqual(evidence["first_failure"]["reason"], "business_assertion")
        self.assertEqual([step["outcome"] for step in evidence["steps"]],
                         ["passed", "failed", "dependency_skipped", "passed"])
        for private in ("private-order-id", "environment-only", "sensitive-return", "CANCELLED"):
            self.assertNotIn(private, json.dumps(evidence))

    @patch("apps.api_test.contract_runner.send")
    def test_unconfirmed_write_stops_entire_run_and_invalid_path_never_sends(self, transport):
        transport.return_value = (None, None, "unconfirmed")
        result = execute_steps(self.target, self.steps, self.ops, [{"id": "a", "values": {}}])
        self.assertEqual(result["first_failure"]["reason"], "unconfirmed")
        self.assertEqual(transport.call_count, 1)
        transport.reset_mock()
        transport.side_effect = [(201, {"id": "invalid/path"}, None), (200, None, None)]
        result = execute_steps(self.target, self.steps, self.ops, [{"id": "a", "values": {}}])
        self.assertEqual(result["first_failure"]["reason"], "invalid_inputs")
        self.assertEqual(transport.call_count, 2)
        self.assertNotIn("invalid/path", str(transport.call_args_list))

    def test_targets_and_scenario_headers_are_authorized_before_execution(self):
        with self.assertRaises(ValueError):
            ContractTarget(1, "https://other.example.test", {}).authorize(self.ops)
        with self.assertRaises(ValueError):
            ContractTarget(1, self.base, {"Host": "other.example.test"})
        with self.assertRaises(ValueError):
            normalize_steps([{"operation_id": 1, "key": "run",
                              "headers": {"Authorization": "author-value"}}], self.ops)
        with self.assertRaises(ValueError):
            normalize_steps([{"operation_id": 1, "key": "run",
                              "body": {"password": "author-value"}}], self.ops)
        with self.assertRaises(ValueError):
            normalize_steps([{"operation_id": 1, "key": "run", "assertions": [
                {"op": "equals", "pointer": "/state", "value": "Bearer hard-coded-secret"},
            ]}], self.ops)
        with self.assertRaises(ValueError):
            normalize_steps([{"operation_id": 1, "key": "run",
                              "body": "{{steps.later.other}}"}], self.ops)

    @patch("apps.api_test.contract_runner.requests.Session")
    def test_transport_uses_no_redirects_or_proxies_and_caps_response_bytes(self, session):
        context = session.return_value.__enter__.return_value
        response_obj = context.request.return_value.__enter__.return_value
        response_obj.status_code = 302
        response_obj.iter_content = Mock()
        self.assertEqual(send(self.base, "GET", {}, {}, None, True), (302, None, "redirect"))
        response_obj.iter_content.assert_not_called()
        self.assertFalse(context.trust_env)
        self.assertFalse(context.request.call_args.kwargs["allow_redirects"])
        response_obj.status_code = 200
        response_obj.headers = {}
        response_obj.iter_content.return_value = [b" " * 100_000]
        self.assertEqual(send(self.base, "GET", {}, {}, None, True), (200, None, "response_limit"))
