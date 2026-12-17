import json

from django.test import SimpleTestCase

from .contract_schema import parse_contract, response_matches, samples


def contract(paths, **components):
    return json.dumps({"openapi": "3.0.3", "info": {"title": "Orders", "version": "1"},
                       "paths": paths, "components": components}).encode()


def response(schema=None):
    result = {"description": "result"}
    if schema is not None:
        result["content"] = {"application/json": {"schema": schema}}
    return result


class ContractSchemaTests(SimpleTestCase):
    def test_local_refs_path_parameters_response_and_bounded_samples(self):
        body = {
            "type": "object", "required": ["reason", "amount"],
            "properties": {
                "reason": {"type": "string", "enum": ["DUPLICATE", "WRONG_ITEM"]},
                "amount": {"type": "integer", "minimum": 1, "maximum": 10},
                "comment": {"type": "string", "example": "never retain source examples"},
            },
        }
        paths = {"/orders/{id}/cancel": {
            "parameters": [{"name": "id", "in": "path", "required": True,
                            "schema": {"type": "string"}}],
            "post": {
                "requestBody": {"required": True, "content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/Cancel"}}}},
                "responses": {"200": response({"type": "object", "required": ["status"],
                                               "properties": {"status": {"type": "string"}}})},
            },
        }}
        op = parse_contract(contract(paths, schemas={"Cancel": body}))["POST /orders/{id}/cancel"]
        self.assertTrue(op["parameters"]["path"]["id"]["required"])
        self.assertEqual(op["responses"]["200"]["required"], ["status"])
        self.assertNotIn("example", op["body"]["schema"]["properties"]["comment"])
        variants = [item["body"] for item in samples(op)]
        self.assertTrue(any(item["reason"] == "WRONG_ITEM" for item in variants))
        self.assertTrue({0, 1, 10, 11}.issubset({item["amount"] for item in variants}))
        self.assertTrue(response_matches(op["responses"]["200"], {"status": "CANCELLED"}))
        self.assertFalse(response_matches(op["responses"]["200"], {"status": 9}))
        self.assertFalse(response_matches(op["responses"]["200"], {}))

    def test_rejects_remote_or_recursive_refs_and_non_json(self):
        for ref in ("https://example.test/schema.json", "#/components/schemas/Recursive"):
            doc = contract({"/orders": {"get": {"responses": {"200": response({"$ref": ref})}}}},
                           schemas={"Recursive": {"$ref": "#/components/schemas/Recursive"}})
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                parse_contract(doc)
        with self.assertRaisesMessage(ValueError, "JSON"):
            parse_contract(b"openapi: 3.0.3\npaths: {}")

    def test_rejects_ambiguous_json_and_unusable_operation_paths(self):
        with self.assertRaises(ValueError):
            parse_contract(b'{"openapi":"3.0.3","paths":{},"paths":{}}')
        for path in ("//orders", "/orders/../admin", "/orders?filter=1", "/orders/%25id"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                parse_contract(contract({path: {"get": {"responses": {"200": response()}}}}))

    def test_auth_shapes_keep_requiredness_without_carrying_secret_values(self):
        paths = {"/login": {"post": {"requestBody": {"content": {"application/json": {"schema": {
            "type": "object", "required": ["password"],
            "properties": {"password": {"type": "string", "enum": ["secret-value"]}},
        }}}}, "responses": {"200": response()}}}}
        op = parse_contract(contract(paths))["POST /login"]
        self.assertEqual(op["body"]["schema"]["required"], ["password"])
        self.assertNotIn("secret-value", json.dumps(op))
        self.assertNotIn("password", samples(op)[0]["body"])

    def test_large_nested_sample_arrays_are_capped_and_pattern_is_not_run(self):
        schema = {"type": "string", "minLength": 256}
        for _ in range(3):
            schema = {"type": "array", "minItems": 20, "maxItems": 20, "items": schema}
        paths = {"/orders": {"post": {"requestBody": {"content": {"application/json": {"schema": schema}}},
                                       "responses": {"200": response({"type": "string", "pattern": "(a+)+$"})}}}}
        operation = parse_contract(contract(paths))["POST /orders"]
        self.assertLess(len(json.dumps(samples(operation))), 32 * 1024)
        self.assertTrue(response_matches(operation["responses"]["200"], "a" * 32 + "!"))
