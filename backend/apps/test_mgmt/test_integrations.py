import json
import os
import time
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from requests import Timeout

from apps.core.tests.factories import create_supervisor
from apps.core.models import Project
from .models import KnowledgeArticle, ManagedTestCase, PmState


class IntegrationReadTests(TestCase):
    def setUp(self):
        self.user = create_supervisor("aggregation-owner")
        self.project = Project.objects.create(name="只读聚合", owner=self.user)
        self.other = Project.objects.create(name="其他项目", owner=User.objects.create_user("other-owner"))
        self.client.force_login(self.user)
        self.root = f"/api/v1/mgmt/{self.project.pk}/integrations/"
        self.env = patch.dict(os.environ, {
            "QUALITY_SOURCE_MAP": json.dumps({str(self.project.pk): {"tdsp": 4, "zentao": 9, "tdsp_write": True}}),
            "QUALITY_TDSP_URL": "https://documents.example.test",
            "QUALITY_ZENTAO_URL": "https://zentao.example.test/api.php/v1",
            "QUALITY_ZENTAO_TOKEN": "test-only-secret",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        cache.clear()

    def test_document_entry_is_independent_of_source_mapping_and_private_api_url(self):
        entry = "/api/v1/mgmt/integrations/tdsp/entry/"
        with patch.dict(os.environ, {"QUALITY_SOURCE_MAP": "{}", "QUALITY_TDSP_WEB_URL": "https://web.example.test/tdsp/"}):
            self.assertEqual(self.client.get(entry).json()["data"], {"url": "https://web.example.test/tdsp/"})
            self.assertEqual(self.client.get(self.root + "tdsp/").status_code, 409)
            self.assertEqual(self.client.post(entry).status_code, 405)
        for invalid in ("", "javascript:alert(1)", "//other.example.test", "https://user:password@web.example.test/", "https://web.example.test/?token=secret", "https://web.example.test/#fragment"):
            with self.subTest(invalid=invalid), patch.dict(os.environ, {"QUALITY_TDSP_WEB_URL": invalid}):
                self.assertEqual(self.client.get(entry).json()["data"], {"url": None})
        self.client.logout()
        self.assertEqual(self.client.get(entry).status_code, 403)

    def test_documents_paginate_search_and_do_not_persist_source_objects(self):
        raw = {"code": 0, "data": [{"id": n, "name": f"文档 {n}", "status": "draft"} for n in range(1, 29)]}
        with patch("apps.test_mgmt.services.fetch", return_value=raw) as upstream:
            first = self.client.get(self.root + "tdsp/")
            self.assertEqual(first.status_code, 200)
            data = first.json()["data"]
            self.assertEqual((data["total"], len(data["results"]), data["editable"]), (28, 25, False))
            self.assertNotIn("test-only-secret", first.content.decode())
            second = self.client.get(self.root + "tdsp/?page=2").json()["data"]
            self.assertEqual([r["id"] for r in second["results"]], [26, 27, 28])
            found = self.client.get(self.root + "tdsp/?q=文档%2028").json()["data"]
            self.assertEqual(found["total"], 1)
            self.assertEqual(upstream.call_count, 1)
        self.assertFalse(KnowledgeArticle.objects.exists())

    def test_oversized_source_has_actionable_error_and_can_recover(self):
        path = self.root + 'tdsp/'
        with patch('apps.test_mgmt.services.fetch', side_effect=[
            {'code': 0, 'data': [{}] * 5001}, {'code': 0, 'data': []},
        ]):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 502)
            self.assertIn('5000', response.json()['message'])
            self.assertEqual(self.client.get(path).status_code, 200)
        cache.clear()
        with patch('apps.test_mgmt.services.requests.request') as request:
            upstream = request.return_value.__enter__.return_value
            upstream.status_code = 200
            upstream.iter_content.return_value = [b'x' * 2_000_001]
            response = self.client.get(path)
            self.assertEqual(response.status_code, 502)
            self.assertIn('2 MB', response.json()['message'])

    def test_tdsp_cache_isolated_by_user_project_mapping_and_endpoint(self):
        other_user = User.objects.create_user('source-reader')
        self.project.members.add(other_user)
        self.other.members.add(other_user)
        mapping = {str(p.pk): {'tdsp': 4} for p in (self.project, self.other)}
        with patch.dict(os.environ, QUALITY_SOURCE_MAP=json.dumps(mapping)), patch(
            'apps.test_mgmt.services.fetch', return_value={'code': 0, 'data': []}
        ) as upstream:
            path = self.root + 'tdsp/'
            self.assertFalse(self.client.get(path).json()['data']['cached'])
            self.assertTrue(self.client.get(path).json()['data']['cached'])
            self.client.force_login(other_user)
            self.assertFalse(self.client.get(path).json()['data']['cached'])
            other_path = f'/api/v1/mgmt/{self.other.pk}/integrations/tdsp/'
            self.assertFalse(self.client.get(other_path).json()['data']['cached'])
            for key, value in (
                ('QUALITY_SOURCE_MAP', json.dumps({str(self.project.pk): {'tdsp': 10}})),
                ('QUALITY_TDSP_URL', 'https://rotated.example.test'),
            ):
                with self.subTest(key=key), patch.dict(os.environ, {key: value}):
                    self.assertFalse(self.client.get(path).json()['data']['cached'])
            self.assertEqual(upstream.call_count, 5)

    def test_cache_expiry_refetches_and_health_retains_sanitized_error(self):
        path = self.root + 'tdsp/'
        raw = {'code': 0, 'data': []}
        with patch('apps.test_mgmt.services.fetch', side_effect=[Timeout('internal diagnostic'), raw, raw]) as upstream:
            self.assertEqual(self.client.get(path).status_code, 502)
            first = self.client.get(path).json()['data']
            hit = self.client.get(path).json()['data']
            self.assertFalse(first['cached'])
            self.assertTrue(hit['cached'])
            self.assertEqual(hit['fetched_at'], first['fetched_at'])
            health = self.client.get('/api/v1/core/health/config/').json()['data']['items']
            detail = next(item['detail'] for item in health if item['key'] == 'TDSP_CACHE')
            for text in ('缓存命中', first['fetched_at'], '[connection]'):
                self.assertIn(text, detail)
            self.assertNotIn('internal diagnostic', detail)
            with patch('django.core.cache.backends.locmem.time.time', return_value=time.time() + 31):
                self.assertFalse(self.client.get(path).json()['data']['cached'])
            self.assertEqual(upstream.call_count, 3)

    def test_zentao_reads_one_page_and_validates_remote_contract(self):
        with patch("apps.test_mgmt.services.fetch", return_value={"total": 26, "page": 2, "cases": [{"id": 7, "title": "登录", "steps": [{"desc": "打开页面"}]}]}) as upstream:
            data = self.client.get(self.root + "zentao/?page=2").json()["data"]
            self.assertEqual((data["total"], data["results"][0]["name"]), (26, "登录"))
            self.assertEqual(upstream.call_args.kwargs["params"]["page"], 2)
            self.assertEqual(upstream.call_count, 1)
        self.assertFalse(ManagedTestCase.objects.exists())
        cache.clear()
        with patch("apps.test_mgmt.services.fetch", return_value={"total": 1, "cases": [{"id": 7, "title": "错误项目", "project": 999}]}):
            self.assertEqual(self.client.get(self.root + "zentao/").status_code, 502)

    def test_auth_method_mapping_timeout_and_invalid_page_fail_closed(self):
        with patch("apps.test_mgmt.services.fetch", side_effect=Timeout("secret upstream URL")) as upstream:
            self.client.force_login(self.other.owner)
            self.assertEqual(self.client.get(self.root + 'tdsp/').status_code, 404)
            self.client.force_login(self.user)
            self.assertEqual(self.client.post(self.root + "tdsp/", {}).status_code, 405)
            self.assertEqual(self.client.get(self.root + "tdsp/?page=0").status_code, 400)
            upstream.assert_not_called()
            failure = self.client.get(self.root + "tdsp/")
            self.assertEqual(failure.status_code, 502)
            self.assertNotIn("secret upstream", failure.content.decode())
        with patch.dict(os.environ, {"QUALITY_SOURCE_MAP": "{}"}):
            self.assertEqual(self.client.get(self.root + "tdsp/").status_code, 409)
        self.client.logout()
        self.assertEqual(self.client.get(self.root + "tdsp/").status_code, 403)

    def test_zentao_project_links_and_lazy_steps_follow_the_real_contract(self):
        linked = {"id": "case_7", "case": 7, "caseID": 7, "project": 0, "product": 4,
                  "version": 2, "title": "产品用例"}
        raw = {"total": 26, "page": 2, "limit": 25, "cases": [
            {"id": 7, "title": "场景分组", "isScene": True}, linked,
        ]}
        detail = {"id": 7, "product": 4, "currentVersion": 2, "steps": [{"desc": "打开工作台"}]}
        with patch("apps.test_mgmt.services.fetch", side_effect=[raw, raw, detail, raw]) as upstream:
            listing = self.client.get(self.root + "zentao/?page=2")
            self.assertEqual(listing.status_code, 200)
            row = listing.json()["data"]["results"][0]
            self.assertEqual((row["id"], row["source_ref"], row["steps"]), (7, "zentao:9:7", None))
            self.assertEqual(upstream.call_count, 1)
            url = self.root + "zentao/7/case/"
            self.assertEqual(self.client.post(url, {}).status_code, 405)
            self.assertEqual(self.client.get(url + "?page=2").json()["data"]["steps"], detail["steps"])
            self.assertTrue(upstream.call_args.args[0].endswith("/testcases/7"))
            self.assertEqual(upstream.call_args.kwargs["params"], {"version": 2})
            self.assertEqual(self.client.get(self.root + "zentao/8/case/?page=2").status_code, 404)
            self.assertEqual(upstream.call_count, 4)
        for invalid in ({**linked, "caseID": 8}, {**linked, "project": 99}):
            cache.clear()
            with patch("apps.test_mgmt.services.fetch", return_value={**raw, "cases": [invalid]}):
                self.assertEqual(self.client.get(self.root + "zentao/?page=2").status_code, 502)

    def test_zentao_never_reads_controlled_project_cases(self):
        PmState.objects.create(project=self.project, code="CONTROLLED-ZENTAO", revision=1,
                              state={"project": {"classification": "CONTROLLED"}})
        with patch("apps.test_mgmt.services.fetch") as upstream:
            self.assertEqual(self.client.get(self.root + "zentao/").status_code, 403)
            self.assertEqual(self.client.get(self.root + "zentao/7/case/").status_code, 403)
            upstream.assert_not_called()

    def test_tdsp_revision_projects_resolved_fields_and_preserves_legacy_values(self):
        raw = {"code": 0, "data": {
            "stage": {"id": 4}, "document": {"id": 8, "name": "借阅验收"},
            "selectedRevisionId": 2, "revisions": [{"id": 2}], "fields": [
                {"elementKey": "标识", "elementCode": "TEXT_MULTI", "value": "{{文档编号}}",
                 "resolvedValue": "LIB-QA-01"},
                {"label": "备注", "elementCode": "TEXT_SINGLE", "value": "旧内容", "resolvedValue": ""},
                {"label": "旧版日期", "elementCode": "DATE", "value": "2026-12-02"},
                {"label": "关联单号", "elementCode": "TABLE", "value": [{"编号": "{{文档编号}}"}],
                 "resolvedValue": [{"编号": "LIB-QA-01"}]},
            ],
        }}
        with patch("apps.test_mgmt.services.fetch", return_value=raw):
            data = self.client.get(self.root + "tdsp/8/revision/?revision=2").json()["data"]
        self.assertEqual(data["fields"], [
            {"label": "标识", "value": "LIB-QA-01"}, {"label": "备注", "value": ""},
            {"label": "旧版日期", "value": "2026-12-02"},
            {"label": "关联单号", "value": [{"编号": "LIB-QA-01"}]},
        ])
        self.assertFalse(data["can_append"])

    def test_revision_checks_stage_and_never_allows_write(self):
        data = {"code": 0, "data": {"stage": {"id": 4}, "document": {"id": 8, "name": "验收方案"}, "fields": [], "revisions": [{"id": 2}], "selectedRevisionId": 2, "latestRevisionId": 2}}
        with patch("apps.test_mgmt.services.fetch", return_value=data) as upstream:
            url = self.root + "tdsp/8/revision/"
            result = self.client.get(url).json()["data"]
            self.assertFalse(result["can_append"])
            self.assertEqual(self.client.post(url, {}).status_code, 405)
            self.assertEqual(self.client.get(url + "?revision=0").status_code, 400)
            self.assertEqual(upstream.call_count, 1)
            cache.clear()
            data["data"]["stage"]["id"] = 99
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_malformed_revision_contract_returns_502_and_list_rejects_revision(self):
        samples = [
            {"code": 0},
            {"code": 0, "data": {"stage": {"id": 4}, "document": {"id": 8, "name": "文档"}}},
            {"code": 0, "data": {"stage": {"id": 4}, "document": {"id": 8, "name": "文档"}, "selectedRevisionId": 2, "fields": [None], "revisions": []}},
        ]
        for raw in samples:
            cache.clear()
            with patch("apps.test_mgmt.services.fetch", return_value=raw):
                self.assertEqual(self.client.get(self.root + "tdsp/8/revision/").status_code, 502)
        with patch("apps.test_mgmt.services.fetch") as upstream:
            self.assertEqual(self.client.get(self.root + "tdsp/?revision=1").status_code, 400)
            self.assertEqual(self.client.get(self.root + "zentao/?revision=2").status_code, 400)
            upstream.assert_not_called()

    def test_imported_records_cannot_be_modified_in_platform(self):
        article = KnowledgeArticle.objects.create(project=self.project, title="源文档", source_ref="tdsp:4:8", status="published")
        case = ManagedTestCase.objects.create(project=self.project, name="源用例", case_id="ZT-1", source_ref="zentao:9:8")
        root = f"/api/v1/mgmt/{self.project.pk}/"
        for kind, row, body in [("knowledge", article, {"title": "改动"}), ("cases", case, {"status": "passed"})]:
            path = root + f"{kind}/{row.pk}/"
            self.assertEqual(self.client.patch(path, body, content_type="application/json").status_code, 405)
            self.assertEqual(self.client.delete(path).status_code, 405)
        article.refresh_from_db()
        case.refresh_from_db()
        self.assertEqual(article.title, "源文档")
        self.assertEqual(case.status, "draft")
