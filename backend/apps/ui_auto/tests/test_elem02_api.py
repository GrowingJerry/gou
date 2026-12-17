"""US-ELEM-02：元素库三 Tab + 手动合并 + 孤儿清理（后端服务/接口/定时任务）。

覆盖：列表治理注解（绑定用例数/步骤数/失效状态、零 N+1）、失效待处理分组、
疑似重复扫描、合并预览与执行（脚本引用硬阻断）、删除留痕、孤儿口径与边界/幂等/
失败隔离、定时任务注册、审计列表，以及 US-ELEM-01 / US-SUITE-03 回归。
"""
import json
import shutil
import uuid
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from apscheduler.triggers.cron import CronTrigger
from django.contrib.auth.models import User
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto import scheduler as scheduler_module
from apps.ui_auto.models import (
    Element, ElementCandidateStat, ElementChangeLog, HealCandidate, RecordSession,
    RecordStep, TestCase as UiTestCase, TestReport,
)
from apps.ui_auto.services import element_admin
from apps.ui_auto.services.element_repair import apply_locator

BUTTON_HTML = '<button id="submit" class="primary">提交</button>'

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_elem02_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class Elem02Base(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='elem02_owner', password='12345')
        self.other = User.objects.create_user(username='elem02_other', password='12345')
        self.project = Project.objects.create(name='元素治理项目', owner=self.user)
        self.client.force_authenticate(user=self.user)
        self.elements_url = f'/api/v1/ui/projects/{self.project.id}/elements/'
        self.merge_activity_patch = mock.patch(
            'apps.ui_auto.services.element_merge._activity_blockers', return_value=[])
        self.merge_activity_patch.start()
        self.addCleanup(self.merge_activity_patch.stop)

    # ---- 夹具 ----
    def _element(self, name='元素', project=None, **kwargs):
        project = project or self.project
        kwargs.setdefault('method', 'css selector')
        kwargs.setdefault('value', f'#{name}')
        return Element.objects.create(project=project, name=name, **kwargs)

    def _auto_element(self, name='自动元素', days_old=8, project=None):
        element = self._element(name=name, project=project, source='record',
                                auto_created=True)
        Element.objects.filter(pk=element.pk).update(
            updated_at=timezone.now() - timedelta(days=days_old))
        element.refresh_from_db()
        return element

    def _case(self, name='用例', project=None, **kwargs):
        return UiTestCase.objects.create(
            project=project or self.project, name=name, created_by=self.user, **kwargs)

    def _session(self, case=None, name='会话', project=None):
        return RecordSession.objects.create(
            project=project or self.project, name=name, host='https://e.com',
            created_by=self.user, bound_case=case)

    def _step(self, session, seq, element=None, action='click', value='#x'):
        return RecordStep.objects.create(
            session=session, seq=seq, action=action, element=element,
            method='css selector', value=value)

    def _report(self, case=None, status='failed', project=None, created_at=None):
        report = TestReport.objects.create(
            project=project or self.project, case=case, status=status)
        if created_at is not None:
            TestReport.objects.filter(pk=report.pk).update(created_at=created_at)
            report.refresh_from_db()
        return report

    def _heal(self, run, element, old_value='#old', candidates=None, applied=False):
        return HealCandidate.objects.create(
            run=run, element=element, old_method='css selector', old_value=old_value,
            candidates=candidates if candidates is not None
            else [{'method': 'css selector', 'value': '#new', 'similarity': 0.91}],
            confidence=0.91,
            applied_at=timezone.now() if applied else None)

    def _write_script(self, filename, content):
        """在临时 CLIENT_ROOT 下写一个落盘用例脚本（脚本引用阻断夹具）。"""
        cases_dir = Path(_TEST_CLIENT_ROOT) / f'client_{self.project.id}' / 'cases'
        cases_dir.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, cases_dir, ignore_errors=True)
        (cases_dir / filename).write_text(content, encoding='utf-8')
        return cases_dir


class ElementListAnnotationTest(Elem02Base):
    """列表治理注解：绑定用例数/步骤数/失效待处理状态 + 零 N+1。"""

    def test_bound_case_count_dedup_by_case_and_excludes_temp(self):
        """同用例多步骤只算 1；试跑临时用例不计入绑定用例数"""
        element = self._element()
        case = self._case(name='正式用例')
        session = self._session(case=case)
        self._step(session, 1, element)
        self._step(session, 2, element)
        temp_case = self._case(name='试跑用例', is_temp=True)
        temp_session = self._session(case=temp_case, name='试跑会话')
        self._step(temp_session, 1, element)

        row = self.client.get(self.elements_url).data['data']['results'][0]
        self.assertEqual(row['bound_case_count'], 1)
        self.assertEqual(row['bound_step_count'], 3)

    def test_bound_step_count_includes_unbound_session_steps(self):
        """绑定步骤数含未保存为用例的录制会话步骤"""
        element = self._element()
        session = self._session(case=self._case())
        free_session = self._session(name='未保存会话')
        self._step(session, 1, element)
        self._step(free_session, 1, element)
        self._step(free_session, 2, element)

        row = self.client.get(self.elements_url).data['data']['results'][0]
        self.assertEqual(row['bound_case_count'], 1)
        self.assertEqual(row['bound_step_count'], 3)

    def test_status_stale_when_pending_heal_candidate(self):
        """存在未采纳自愈留痕 → status=stale/待处理"""
        element = self._element()
        self._heal(self._report(), element)
        row = self.client.get(self.elements_url).data['data']['results'][0]
        self.assertEqual(row['status'], 'stale')
        self.assertEqual(row['status_display'], '待处理')

    def test_status_normal_after_candidate_applied(self):
        """留痕已采纳 → status=normal/正常"""
        element = self._element()
        self._heal(self._report(), element, applied=True)
        row = self.client.get(self.elements_url).data['data']['results'][0]
        self.assertEqual(row['status'], 'normal')
        self.assertEqual(row['status_display'], '正常')

    def test_status_normal_without_any_candidate(self):
        """无自愈留痕 → normal"""
        self._element()
        row = self.client.get(self.elements_url).data['data']['results'][0]
        self.assertEqual(row['status'], 'normal')

    def test_detail_and_create_payload_carry_governance_fields(self):
        """详情/新建回包同样透出治理列（行级兜底，不依赖注解）"""
        response = self.client.post(self.elements_url, {
            'name': '新元素', 'page': '登录页', 'method': 'css selector', 'value': '#n',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        self.assertEqual((data['bound_case_count'], data['bound_step_count']), (0, 0))
        self.assertEqual(data['status'], 'normal')

        detail = self.client.get(f'/api/v1/ui/elements/{data["id"]}/').data['data']
        self.assertEqual(detail['bound_step_count'], 0)
        self.assertEqual(detail['status_display'], '正常')

    def test_list_has_no_n_plus_one(self):
        """列表查询数不随行数增长（注解一次成型）"""
        for index in range(2):
            self._element(name=f'预热{index}')
        self.client.get(self.elements_url)  # 预热：跳过首次请求的惰性初始化开销

        with CaptureQueriesContext(connection) as first:
            response = self.client.get(self.elements_url)
        self.assertEqual(response.status_code, 200)

        case = self._case()
        session = self._session(case=case)
        for index in range(4):
            element = self._element(name=f'批量{index}')
            self._step(session, index + 1, element)
            self._heal(self._report(), element)
        with CaptureQueriesContext(connection) as second:
            response = self.client.get(self.elements_url)
        self.assertEqual(len(response.data['data']['results']), 6)
        self.assertEqual(len(second.captured_queries), len(first.captured_queries))

    def test_search_and_pagination_keep_annotations(self):
        """关键字搜索 + 分页仍返回注解值（不因切片丢注解）"""
        hit = self._element(name='登录按钮')
        self._element(name='其它按钮')
        case = self._case()
        session = self._session(case=case)
        self._step(session, 1, hit)

        response = self.client.get(self.elements_url, {'keyword': '登录', 'page_size': 1})
        data = response.data['data']
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['results'][0]['id'], hit.id)
        self.assertEqual(data['results'][0]['bound_case_count'], 1)


class StaleGroupsTest(Elem02Base):
    """失效待处理 Tab：按用例分组、元素去重取最新、项目隔离与空态。"""

    def setUp(self):
        super().setUp()
        self.url = f'/api/v1/ui/projects/{self.project.id}/elements/stale-groups/'

    def test_groups_by_case(self):
        """不同用例的失效元素分到各自分组"""
        case_a, case_b = self._case(name='用例A'), self._case(name='用例B')
        element_a, element_b = self._element(name='元素A'), self._element(name='元素B')
        self._heal(self._report(case=case_a), element_a, old_value='#a')
        self._heal(self._report(case=case_b), element_b, old_value='#b')

        data = self.client.get(self.url).data['data']
        self.assertEqual(data['total'], 2)
        by_name = {group['case_name']: group for group in data['groups']}
        self.assertEqual(set(by_name), {'用例A', '用例B'})
        self.assertEqual(by_name['用例A']['elements'][0]['element_id'], element_a.id)
        self.assertEqual(by_name['用例A']['elements'][0]['old_value'], '#a')
        self.assertEqual(by_name['用例A']['elements'][0]['candidates_count'], 1)

    def test_dedup_element_keeps_latest_run(self):
        """同用例同元素多次失败：只保留最新 run 的一次留痕"""
        case = self._case(name='重试用例')
        element = self._element()
        older = self._report(case=case, created_at=timezone.now() - timedelta(hours=2))
        latest = self._report(case=case, created_at=timezone.now())
        self._heal(older, element, old_value='#older')
        self._heal(latest, element, old_value='#latest')

        data = self.client.get(self.url).data['data']
        self.assertEqual(data['total'], 1)
        elements = data['groups'][0]['elements']
        self.assertEqual(len(elements), 1)
        self.assertEqual(elements[0]['run_id'], latest.id)
        self.assertEqual(elements[0]['old_value'], '#latest')

    def test_applied_candidate_excluded(self):
        """已采纳（applied_at 非空）的留痕不再进入失效待处理"""
        case = self._case()
        self._heal(self._report(case=case), self._element(), applied=True)
        data = self.client.get(self.url).data['data']
        self.assertEqual(data, {'total': 0, 'groups': []})

    def test_deleted_case_grouped_as_unbound(self):
        """用例已删（run.case 为空）归「未绑定用例」组，case_id=None"""
        element = self._element()
        self._heal(self._report(case=None), element)
        data = self.client.get(self.url).data['data']
        self.assertEqual(data['total'], 1)
        group = data['groups'][0]
        self.assertIsNone(group['case_id'])
        self.assertEqual(group['case_name'], '未绑定用例')
        self.assertEqual(group['elements'][0]['element_id'], element.id)

    def test_null_element_candidate_excluded(self):
        """元素已删除（HealCandidate.element 置空）不算失效待处理"""
        run = self._report()
        HealCandidate.objects.create(
            run=run, element=None, old_method='css selector', old_value='#gone',
            candidates=[], confidence=0.0)
        data = self.client.get(self.url).data['data']
        self.assertEqual(data['total'], 0)

    def test_project_isolation(self):
        """其它项目的留痕不进制分组"""
        other_project = Project.objects.create(name='其它项目', owner=self.other)
        self._heal(self._report(case=None, project=other_project),
                   self._element(name='外部元素', project=other_project))
        data = self.client.get(self.url).data['data']
        self.assertEqual(data['total'], 0)

    def test_permission_and_missing_project(self):
        """非成员 403，项目不存在 404"""
        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_authenticate(user=self.user)
        response = self.client.get('/api/v1/ui/projects/999999/elements/stale-groups/')
        self.assertEqual(response.status_code, 404)

    def test_response_json_serializable(self):
        """真实渲染 JSON 不抛错：返回体不得携带 set 等非 JSON 类型内部字段"""
        case = self._case(name='渲染用例')
        self._heal(self._report(case=case), self._element(), old_value='#render')
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        response.render()  # 触发 JSONRenderer，等价于生产序列化
        payload = json.loads(response.content)
        self.assertEqual(payload['code'], 0)
        group = payload['data']['groups'][0]
        self.assertNotIn('_seen', group)
        self.assertEqual(group['elements'][0]['old_value'], '#render')


class DuplicateScanTest(Elem02Base):
    """疑似重复扫描：相似度阈值、排序、上限、只读、项目隔离。"""

    def setUp(self):
        super().setUp()
        self.url = f'/api/v1/ui/projects/{self.project.id}/elements/duplicates-scan/'

    def test_similar_elements_paired(self):
        """tag_html 完全一致 → 相似度 1.0 成对输出"""
        first = self._element(name='甲', tag_html=BUTTON_HTML)
        second = self._element(name='乙', tag_html=BUTTON_HTML)
        data = self.client.post(self.url).data['data']
        self.assertEqual(data['total'], 1)
        self.assertFalse(data['truncated'])
        pair = data['pairs'][0]
        self.assertEqual(pair['similarity'], 1.0)
        self.assertEqual({pair['source']['id'], pair['target']['id']},
                         {first.id, second.id})
        self.assertEqual(pair['source']['auto_created'], False)

    def test_dissimilar_elements_not_paired(self):
        """tag/文本差异大 → 低于阈值不成对"""
        self._element(name='按钮甲', tag_html='<button>提交订单</button>')
        self._element(name='按钮乙', tag_html='<a href="/x">帮助中心</a>')
        data = self.client.post(self.url).data['data']
        self.assertEqual(data['total'], 0)
        self.assertEqual(data['pairs'], [])

    def test_empty_tag_html_falls_back_to_locator(self):
        """无 HTML 快照（存量/手动元素）退回定位值相似度，同 method 才参与比对"""
        self._element(name='空快照甲', value='#login-btn', tag_html='')
        self._element(name='空快照乙', value='#login-btn2', tag_html='')
        self._element(name='空快照丙', value='//button[1]', method='xpath', tag_html='')
        data = self.client.post(self.url).data['data']
        self.assertEqual(data['total'], 1)
        pair = data['pairs'][0]
        self.assertEqual({pair['source']['name'], pair['target']['name']},
                         {'空快照甲', '空快照乙'})
        self.assertLess(pair['similarity'], 1.0)

    def test_pairs_sorted_by_similarity_desc(self):
        """多对命中按相似度降序（完全一致 1.0 排在最前）"""
        self._element(name='基准', tag_html=BUTTON_HTML)
        self._element(name='一致', tag_html=BUTTON_HTML)
        self._element(name='近似', tag_html=BUTTON_HTML.replace('primary', 'primary2'))
        data = self.client.post(self.url).data['data']
        similarities = [pair['similarity'] for pair in data['pairs']]
        self.assertEqual(len(similarities), 3)
        self.assertEqual(similarities[0], 1.0)
        self.assertEqual(similarities, sorted(similarities, reverse=True))

    @override_settings(ELEMENT_DUPLICATE_THRESHOLD=1.0)
    def test_threshold_from_settings(self):
        """阈值取 settings（1.0 时只留完全一致的对）"""
        self._element(name='基准', tag_html=BUTTON_HTML)
        self._element(name='近似', tag_html='<button id="submit" class="primary">提交订单</button>')
        data = self.client.post(self.url).data['data']
        self.assertEqual(data['total'], 0)

    def test_truncated_when_element_cap_exceeded(self):
        """元素数超过扫描上限 → truncated=True"""
        for index in range(3):
            self._element(name=f'元素{index}', tag_html=BUTTON_HTML)
        with mock.patch.object(element_admin, 'DUPLICATE_SCAN_LIMIT', 2):
            data = self.client.post(self.url).data['data']
        self.assertTrue(data['truncated'])
        self.assertEqual(data['total'], 1)

    def test_scan_is_read_only(self):
        """扫描不写库：元素与审计行数都不变"""
        self._element(name='甲', tag_html=BUTTON_HTML)
        self._element(name='乙', tag_html=BUTTON_HTML)
        before = (Element.objects.count(), ElementChangeLog.objects.count())
        self.client.post(self.url)
        self.assertEqual((Element.objects.count(), ElementChangeLog.objects.count()),
                         before)

    def test_project_isolation_and_permission(self):
        """只比对项目内元素；非成员 403"""
        other_project = Project.objects.create(name='其它项目', owner=self.other)
        self._element(name='本项目', tag_html=BUTTON_HTML)
        self._element(name='外项目', tag_html=BUTTON_HTML, project=other_project)
        data = self.client.post(self.url).data['data']
        self.assertEqual(data['total'], 0)

        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.post(self.url).status_code, 403)


class MergePreviewTest(Elem02Base):
    """合并预览：校验、影响面计数、脚本引用阻断。"""

    def _preview_url(self, element, target_id=None):
        url = f'/api/v1/ui/elements/{element.id}/merge-preview/'
        return f'{url}?target={target_id}' if target_id is not None else url

    def test_same_element_400(self):
        """源=目标 → 400"""
        element = self._element()
        response = self.client.get(self._preview_url(element, element.id))
        self.assertEqual(response.status_code, 400)
        self.assertIn('不能相同', response.data['message'])

    def test_missing_target_param_400(self):
        """缺少 target 参数 → 400"""
        element = self._element()
        self.assertEqual(self.client.get(self._preview_url(element)).status_code, 400)
        self.assertEqual(
            self.client.get(self._preview_url(element, 'abc')).status_code, 400)

    def test_cross_project_target_404(self):
        """跨项目目标按不存在处理（404），不泄漏其它项目元素"""
        source = self._element(name='源')
        other_project = Project.objects.create(name='其它项目', owner=self.other)
        target = self._element(name='外项目目标', project=other_project)
        response = self.client.get(self._preview_url(source, target.id))
        self.assertEqual(response.status_code, 404)

    def test_target_missing_404(self):
        """目标元素不存在 → 404"""
        source = self._element(name='源')
        self.assertEqual(
            self.client.get(self._preview_url(source, 999999)).status_code, 404)

    def test_preview_counts_bound_and_unbound_steps(self):
        """影响面：绑定用例/步骤 + 未绑定会话步骤数"""
        source = self._element(name='源元素')
        target = self._element(name='目标元素')
        case = self._case(name='受影响用例')
        session = self._session(case=case)
        self._step(session, 1, source)
        self._step(session, 2, source)
        free_session = self._session(name='未保存会话')
        self._step(free_session, 1, source)

        data = self.client.get(self._preview_url(source, target.id)).data['data']
        self.assertEqual(data['source']['id'], source.id)
        self.assertEqual(data['target']['id'], target.id)
        self.assertEqual(data['impact']['total_cases'], 1)
        self.assertEqual(data['impact']['total_steps'], 2)
        self.assertEqual(data['unbound_steps'], 1)
        self.assertFalse(data['blocked'])
        self.assertEqual(data['block_reason'], '')

    def test_preview_blocked_by_script_refs(self):
        """落盘脚本硬编码元素 id → blocked=True 且给出阻断原因"""
        source = self._element(name='脚本源元素')
        target = self._element(name='目标元素')
        hit_case = self._case(name='脚本引用用例', script_name='elem02_hit.py')
        self._write_script('elem02_hit.py', f'tool_get_object(page, {source.id})\n')

        data = self.client.get(self._preview_url(source, target.id)).data['data']
        self.assertTrue(data['blocked'])
        self.assertIn(hit_case.name, data['block_reason'])
        self.assertEqual(data['impact']['script_refs'], [hit_case.name])

    def test_permission_403(self):
        """非成员预览 403"""
        source = self._element(name='源')
        target = self._element(name='目标')
        self.client.force_authenticate(user=self.other)
        self.assertEqual(
            self.client.get(self._preview_url(source, target.id)).status_code, 403)


class MergeExecuteTest(Elem02Base):
    """合并执行：改绑范围、逻辑退役、审计、脚本阻断、作用域、事务回滚。"""

    def _merge_url(self, element):
        return f'/api/v1/ui/elements/{element.id}/merge/'

    def _payload(self, source, target):
        return {
            'target': target.id,
            'source_version': source.locators_version,
            'target_version': target.locators_version,
            'merge_operation_id': str(uuid.uuid4()),
        }

    def test_merge_rebinds_all_steps_and_retires_source(self):
        """项目内全部步骤（含未绑定会话）改绑目标，源元素逻辑退役"""
        source = self._element(name='源元素')
        target = self._element(name='目标元素')
        case = self._case(name='受影响用例')
        session = self._session(case=case)
        bound_steps = [self._step(session, 1, source), self._step(session, 2, source)]
        free_session = self._session(name='未保存会话')
        free_step = self._step(free_session, 1, source)

        response = self.client.post(self._merge_url(source), self._payload(source, target),
                                    format='json')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']['result']
        self.assertEqual(data['rebound_steps'], 3)
        self.assertEqual(data['target_id'], target.id)

        for step in bound_steps + [free_step]:
            step.refresh_from_db()
            self.assertEqual(step.element_id, target.id)
        source.refresh_from_db()
        self.assertEqual(source.merged_into_id, target.id)
        self.assertIsNotNone(source.retired_at)

    def test_merge_writes_log_on_target(self):
        """合并审计写在目标元素上：源 id/名称与改绑数进 detail"""
        source = self._element(name='源元素')
        target = self._element(name='目标元素')
        case = self._case()
        self._step(self._session(case=case), 1, source)

        response = self.client.post(self._merge_url(source), self._payload(source, target),
                                    format='json')
        log = ElementChangeLog.objects.get(id=response.data['data']['result']['log_id'])
        self.assertEqual(log.action, 'merge')
        self.assertEqual(log.element_id, target.id)
        self.assertEqual(log.element_name, '目标元素')
        self.assertEqual(log.project_id, self.project.id)
        self.assertEqual(log.operator_id, self.user.id)
        self.assertEqual(log.source, 'manual')
        self.assertEqual((log.old_method, log.old_value), (source.method, source.value))
        self.assertEqual((log.new_method, log.new_value), (target.method, target.value))
        self.assertEqual(log.detail['source_element_id'], source.id)
        self.assertEqual(log.detail['source_element_name'], '源元素')
        self.assertEqual(log.detail['rebound_steps'], 1)
        self.assertEqual(log.detail['bound_cases'], 1)

    def test_merge_blocked_by_script_refs_409(self):
        """脚本引用是硬阻断：409 且不改绑、不删源、不写审计"""
        source = self._element(name='脚本源元素')
        target = self._element(name='目标元素')
        case = self._case(name='脚本引用用例', script_name='elem02_block.py')
        self._write_script('elem02_block.py', f'tool_get_object(page, {source.id})\n')
        step = self._step(self._session(case=case), 1, source)

        response = self.client.post(self._merge_url(source), self._payload(source, target),
                                    format='json')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['code'], 409)
        self.assertEqual(response.data['data']['result']['script_refs'], [case.name])
        step.refresh_from_db()
        self.assertEqual(step.element_id, source.id)
        self.assertTrue(Element.objects.filter(id=source.id).exists())
        self.assertFalse(ElementChangeLog.objects.exists())

    def test_merge_deleted_source_404(self):
        """源元素已删 → 404"""
        target = self._element(name='目标元素')
        response = self.client.post(f'/api/v1/ui/elements/999999/merge/',
                                    self._payload(target, target), format='json')
        self.assertEqual(response.status_code, 404)

    def test_merge_same_target_400(self):
        """源=目标 → 400（与预览同口径）"""
        element = self._element()
        response = self.client.post(self._merge_url(element), self._payload(element, element),
                                    format='json')
        self.assertEqual(response.status_code, 400)
        self.assertTrue(Element.objects.filter(id=element.id).exists())

    def test_merge_only_rebinds_project_scoped_steps(self):
        """改绑限定源元素所属项目：其它项目步骤不被改绑目标"""
        source = self._element(name='源元素')
        target = self._element(name='目标元素')
        other_project = Project.objects.create(name='其它项目', owner=self.other)
        other_session = RecordSession.objects.create(
            project=other_project, name='外项目会话', created_by=self.other)
        other_step = RecordStep.objects.create(
            session=other_session, seq=1, action='click', element=source)

        response = self.client.post(self._merge_url(source), self._payload(source, target),
                                    format='json')
        self.assertEqual(response.status_code, 200)
        other_step.refresh_from_db()
        # 外项目步骤不改绑；源逻辑退役不改写历史外键
        self.assertEqual(other_step.element_id, source.id)

    def test_merge_rollback_on_failure(self):
        """事务内失败回滚：步骤仍指向源、源元素仍在"""
        source = self._element(name='源元素')
        target = self._element(name='目标元素')
        step = self._step(self._session(case=self._case()), 1, source)

        with mock.patch.object(ElementChangeLog.objects, 'create',
                               side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                element_admin.merge_elements(source, target, user=self.user)

        step.refresh_from_db()
        self.assertEqual(step.element_id, source.id)
        self.assertTrue(Element.objects.filter(id=source.id).exists())

    def test_merge_permission_403(self):
        """非成员不能合并"""
        source = self._element(name='源')
        target = self._element(name='目标')
        self.client.force_authenticate(user=self.other)
        response = self.client.post(self._merge_url(source), self._payload(source, target),
                                    format='json')
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Element.objects.filter(id=source.id).exists())


class ElementDeleteAuditTest(Elem02Base):
    """删除元素：引用阻断保留 + 无引用删除写审计。"""

    def _delete_url(self, element):
        return f'/api/v1/ui/elements/{element.id}/'

    def test_delete_blocked_by_bound_step(self):
        """有绑定步骤 → 400 且不写审计、不删除"""
        element = self._element(name='被引用元素')
        self._step(self._session(name='绑定会话'), 1, element)
        response = self.client.delete(self._delete_url(element))
        self.assertEqual(response.status_code, 400)
        self.assertIn('绑定会话', response.data['message'])
        self.assertEqual(response.data['data']['bound_count'], 1)
        self.assertTrue(Element.objects.filter(id=element.id).exists())
        self.assertFalse(ElementChangeLog.objects.exists())

    def test_delete_blocked_by_script_ref(self):
        """落盘脚本引用 → 400 阻断"""
        element = self._element(name='脚本引用元素')
        case = self._case(name='脚本用例', script_name='elem02_delete.py')
        self._write_script('elem02_delete.py', f'tool_get_object(page, {element.id})\n')
        response = self.client.delete(self._delete_url(element))
        self.assertEqual(response.status_code, 400)
        self.assertIn(case.name, response.data['message'])

    def test_delete_without_refs_writes_snapshot_log(self):
        """无引用删除成功：审计 element 置空，名称/项目/操作人快照保留"""
        element = self._element(name='待删元素', method='xpath', value='//div[@id="x"]')
        response = self.client.delete(self._delete_url(element))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Element.objects.filter(id=element.id).exists())

        log = ElementChangeLog.objects.get()
        self.assertEqual(log.action, 'delete')
        self.assertIsNone(log.element_id)
        self.assertEqual(log.element_name, '待删元素')
        self.assertEqual(log.project_id, self.project.id)
        self.assertEqual(log.operator_id, self.user.id)
        self.assertEqual((log.old_method, log.old_value), ('xpath', '//div[@id="x"]'))
        self.assertEqual(log.detail, {'bound_steps': 0})


class OrphanCleanupTest(Elem02Base):
    """孤儿清理：口径、7 天边界、项目范围、幂等、失败隔离、定时入口。"""

    def setUp(self):
        super().setUp()
        self.preview_url = f'/api/v1/ui/projects/{self.project.id}/elements/orphan-preview/'
        self.cleanup_url = f'/api/v1/ui/projects/{self.project.id}/elements/orphan-cleanup/'

    def test_manual_element_never_selected(self):
        """auto_created=False 的存量元素永不在清理范围（反目标 8）"""
        element = self._element(name='手工老元素', source='manual')
        Element.objects.filter(pk=element.pk).update(
            updated_at=timezone.now() - timedelta(days=30))
        self.assertEqual(element_admin.orphan_candidates(self.project), [])

    def test_referenced_by_step_excluded(self):
        """有绑定步骤 → 不算孤儿"""
        element = self._auto_element(name='有步骤自动元素')
        self._step(self._session(), 1, element)
        self.assertEqual(element_admin.orphan_candidates(self.project), [])

    def test_referenced_by_heal_candidate_excluded(self):
        """有自愈留痕 → 不算孤儿"""
        element = self._auto_element(name='有留痕自动元素')
        self._heal(self._report(), element)
        self.assertEqual(element_admin.orphan_candidates(self.project), [])

    def test_referenced_by_candidate_stat_excluded(self):
        """有候选统计 → 不算孤儿"""
        element = self._auto_element(name='有统计自动元素')
        ElementCandidateStat.objects.create(element=element, method='css selector',
                                            value='#stat')
        self.assertEqual(element_admin.orphan_candidates(self.project), [])

    def test_seven_day_boundary(self):
        """7 天边界：7d+1s 入选，7d-1s 不入选"""
        fresh = self._auto_element(name='差一秒元素')
        Element.objects.filter(pk=fresh.pk).update(
            updated_at=timezone.now() - timedelta(days=7) + timedelta(seconds=1))
        stale = self._auto_element(name='超期元素')
        Element.objects.filter(pk=stale.pk).update(
            updated_at=timezone.now() - timedelta(days=7) - timedelta(seconds=1))

        ids = [element.id for element in element_admin.orphan_candidates(self.project)]
        self.assertEqual(ids, [stale.id])

    def test_project_scope_and_preview_payload(self):
        """预览只含本项目候选，payload 带 id/name/page/source/updated_at"""
        own = self._auto_element(name='本项目孤儿')
        other_project = Project.objects.create(name='其它项目', owner=self.other)
        self._auto_element(name='外项目孤儿', project=other_project)

        data = self.client.get(self.preview_url).data['data']
        self.assertEqual(data['total'], 1)
        row = data['results'][0]
        self.assertEqual(row['id'], own.id)
        self.assertEqual(row['name'], '本项目孤儿')
        self.assertEqual(row['source'], 'record')
        self.assertIn('updated_at', row)

    def test_script_reference_is_excluded_from_preview_and_cleanup(self):
        """落盘脚本引用在预览与执行中使用同一保护口径。"""
        protected = self._auto_element(name='脚本保护元素')
        ordinary = self._auto_element(name='普通清理元素')
        self._case(name='脚本引用用例', script_name='orphan_protect.py')
        self._write_script('orphan_protect.py', f'tool_get_object(page, {protected.id})\n')

        preview = self.client.get(self.preview_url).data['data']
        self.assertEqual(preview['total'], 1)
        self.assertEqual(preview['results'][0]['id'], ordinary.id)
        result = self.client.post(self.cleanup_url).data['data']
        self.assertEqual(result, {'deleted': 1, 'skipped': 0, 'ids': [ordinary.id]})
        self.assertTrue(Element.objects.filter(id=protected.id).exists())
        self.assertFalse(Element.objects.filter(id=ordinary.id).exists())

    def test_cleanup_deletes_and_writes_logs(self):
        """清理删除候选并写 action=cleanup 审计（element 置空、名称/项目保留）"""
        first = self._auto_element(name='孤儿甲')
        second = self._auto_element(name='孤儿乙')
        response = self.client.post(self.cleanup_url)
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['deleted'], 2)
        self.assertEqual(sorted(data['ids']), sorted([first.id, second.id]))
        self.assertFalse(Element.objects.filter(id__in=[first.id, second.id]).exists())

        logs = ElementChangeLog.objects.filter(action='cleanup').order_by('id')
        self.assertEqual([log.element_name for log in logs], ['孤儿甲', '孤儿乙'])
        self.assertTrue(all(log.element_id is None for log in logs))
        self.assertTrue(all(log.project_id == self.project.id for log in logs))
        self.assertTrue(all(log.detail == {'reason': 'orphan'} for log in logs))
        self.assertTrue(all(log.operator_id == self.user.id for log in logs))

    def test_cleanup_is_idempotent(self):
        """重复执行：第二次 0 删除"""
        self._auto_element(name='孤儿甲')
        first = self.client.post(self.cleanup_url).data['data']
        second = self.client.post(self.cleanup_url).data['data']
        self.assertEqual(first['deleted'], 1)
        self.assertEqual(second, {'deleted': 0, 'skipped': 0, 'ids': []})

    def test_cleanup_limit_per_run(self):
        """单轮上限生效（超出部分留待下轮）"""
        for index in range(3):
            self._auto_element(name=f'孤儿{index}')
        data = element_admin.cleanup_orphans(self.project, limit=2)
        self.assertEqual(data['deleted'], 2)
        self.assertEqual(Element.objects.count(), 1)

    def test_cleanup_single_failure_isolated(self):
        """单元素失败只跳过该元素，其余照删"""
        good = self._auto_element(name='正常孤儿')
        bad = self._auto_element(name='坏元素')
        original_create = ElementChangeLog.objects.create

        def _create(**kwargs):
            if kwargs.get('element_name') == '坏元素':
                raise RuntimeError('boom')
            return original_create(**kwargs)

        with mock.patch.object(ElementChangeLog.objects, 'create', side_effect=_create):
            result = element_admin.cleanup_orphans(self.project)

        self.assertEqual((result['deleted'], result['skipped']), (1, 1))
        self.assertEqual(result['ids'], [good.id])
        self.assertFalse(Element.objects.filter(id=good.id).exists())
        self.assertTrue(Element.objects.filter(id=bad.id).exists())

    def test_scheduled_cleanup_across_projects(self):
        """定时入口逐项目清理并汇总"""
        self._auto_element(name='本项目孤儿')
        other_project = Project.objects.create(name='其它项目', owner=self.other)
        self._auto_element(name='外项目孤儿', project=other_project)

        summary = element_admin.run_scheduled_orphan_cleanup()
        self.assertEqual(summary['projects'], 2)
        self.assertEqual(summary['deleted'], 2)
        self.assertFalse(Element.objects.filter(auto_created=True).exists())

    def test_scheduled_cleanup_swallows_project_failure(self):
        """单项目异常不抛出，其它项目继续"""
        self._auto_element(name='本项目孤儿')
        other_project = Project.objects.create(name='其它项目', owner=self.other)
        self._auto_element(name='外项目孤儿', project=other_project)

        original = element_admin.cleanup_orphans

        def _cleanup(project=None, limit=element_admin.ORPHAN_BATCH_LIMIT, operator=None):
            if getattr(project, 'id', project) == self.project.id:
                raise RuntimeError('boom')
            return original(project, limit=limit, operator=operator)

        with mock.patch.object(element_admin, 'cleanup_orphans', side_effect=_cleanup):
            summary = element_admin.run_scheduled_orphan_cleanup()
        self.assertEqual(summary['projects'], 2)
        self.assertEqual(summary['deleted'], 1)
        self.assertEqual(Element.objects.filter(auto_created=True).count(), 1)

    def test_cleanup_permission_and_project_scope(self):
        """手动清理只作用于本项目；非成员 403"""
        self._auto_element(name='本项目孤儿')
        other_project = Project.objects.create(name='其它项目', owner=self.other)
        other = self._auto_element(name='外项目孤儿', project=other_project)

        self.client.post(self.cleanup_url)
        self.assertTrue(Element.objects.filter(id=other.id).exists())

        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.post(self.cleanup_url).status_code, 403)


class ElementChangeLogListTest(Elem02Base):
    """审计列表：分页、action/element_id 过滤、已删元素可查、权限。"""

    def setUp(self):
        super().setUp()
        self.url = f'/api/v1/ui/projects/{self.project.id}/element-change-logs/'
        self.element = self._element(name='审计元素')

    def _log(self, action='update', **kwargs):
        kwargs.setdefault('element', self.element)
        kwargs.setdefault('element_name', self.element.name)
        kwargs.setdefault('project_id', self.project.id)
        kwargs.setdefault('operator', self.user)
        return ElementChangeLog.objects.create(action=action, **kwargs)

    def test_list_returns_operator_and_action_display(self):
        """列表透出 action_display/operator_name/source/旧新定位"""
        self._log(old_method='css selector', old_value='#old',
                  new_method='xpath', new_value='//new')
        data = self.client.get(self.url).data['data']
        self.assertEqual(data['total'], 1)
        row = data['results'][0]
        self.assertEqual(row['action'], 'update')
        self.assertEqual(row['action_display'], '改库')
        self.assertEqual(row['operator_name'], self.user.username)
        self.assertEqual((row['old_value'], row['new_value']), ('#old', '//new'))

    def test_filter_by_action_and_element_id(self):
        """action / element_id 过滤"""
        other_element = self._element(name='另一个元素')
        self._log(action='merge')
        self._log(action='cleanup', element=other_element,
                  element_name=other_element.name)

        merged = self.client.get(self.url, {'action': 'merge'}).data['data']
        self.assertEqual(merged['total'], 1)
        self.assertEqual(merged['results'][0]['action'], 'merge')

        by_element = self.client.get(
            self.url, {'element_id': str(other_element.id)}).data['data']
        self.assertEqual(by_element['total'], 1)
        self.assertEqual(by_element['results'][0]['element_name'], '另一个元素')

    def test_pagination(self):
        """分页参数生效（page_size + page）"""
        for _ in range(3):
            self._log()
        first = self.client.get(self.url, {'page_size': 2, 'page': 1}).data['data']
        second = self.client.get(self.url, {'page_size': 2, 'page': 2}).data['data']
        self.assertEqual(first['total'], 3)
        self.assertEqual(len(first['results']), 2)
        self.assertEqual(len(second['results']), 1)

    def test_deleted_element_log_still_queryable(self):
        """元素删除后日志仍可查（element 为空 + 名称快照）"""
        element = self._element(name='删后留痕元素')
        self.client.delete(f'/api/v1/ui/elements/{element.id}/')

        data = self.client.get(self.url, {'action': 'delete'}).data['data']
        self.assertEqual(data['total'], 1)
        row = data['results'][0]
        self.assertIsNone(row['element_id'])
        self.assertEqual(row['element_name'], '删后留痕元素')

    def test_group_by_project_and_permission(self):
        """其它项目日志不可见；非成员 403"""
        other_project = Project.objects.create(name='其它项目', owner=self.other)
        ElementChangeLog.objects.create(
            element=None, element_name='外项目日志', project_id=other_project.id,
            action='cleanup')
        self.assertEqual(self.client.get(self.url).data['data']['total'], 0)

        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(self.url).status_code, 403)


class OrphanCleanupScheduleTest(SimpleTestCase):
    """定时任务注册（APScheduler cron）与单轮异常隔离。"""

    @mock.patch('apps.ui_auto.scheduler.sync_jobs')
    @mock.patch('apps.ui_auto.scheduler.scheduler')
    def test_start_scheduler_registers_daily_cleanup(self, mock_scheduler, mock_sync_jobs):
        mock_scheduler.running = False
        with mock.patch(
                'apps.ui_auto.services.process_manager.cleanup_stale_client_processes',
                return_value={'killed': 0, 'pids': []}):
            scheduler_module.start_scheduler()

        calls = [call for call in mock_scheduler.add_job.call_args_list
                 if call.kwargs.get('id') == 'element_orphan_cleanup']
        self.assertEqual(len(calls), 1)
        args, kwargs = calls[0]
        self.assertIs(args[0], scheduler_module.element_orphan_cleanup_job)
        self.assertIsInstance(args[1], CronTrigger)
        fields = {field.name: str(field) for field in args[1].fields}
        self.assertEqual(fields['hour'], '3')
        self.assertEqual(fields['minute'], '17')
        self.assertTrue(kwargs['replace_existing'])

    def test_job_calls_service_and_returns_summary(self):
        summary = {'projects': 1, 'deleted': 2, 'skipped': 0, 'ids': [1, 2]}
        with mock.patch.object(element_admin, 'run_scheduled_orphan_cleanup',
                               return_value=summary):
            self.assertEqual(scheduler_module.element_orphan_cleanup_job(), summary)

    def test_job_swallows_service_failure(self):
        with mock.patch.object(element_admin, 'run_scheduled_orphan_cleanup',
                               side_effect=RuntimeError('boom')):
            self.assertIsNone(scheduler_module.element_orphan_cleanup_job())


class Elem02RegressionTest(Elem02Base):
    """回归：US-SUITE-03 改库审计字段、US-ELEM-01 自动建库标记不变。"""

    def test_apply_locator_log_carries_project_and_operator(self):
        """改库（US-SUITE-03）审计补齐 project/element_name/action/operator"""
        element = self._element(name='改库元素')
        apply_locator(element, method='xpath', value='//button', user=self.user,
                      source='report_manual', run_id=7)
        log = ElementChangeLog.objects.get()
        self.assertEqual(log.action, 'update')
        self.assertEqual(log.element_name, '改库元素')
        self.assertEqual(log.project_id, self.project.id)
        self.assertEqual(log.operator_id, self.user.id)
        self.assertEqual(log.source, 'report_manual')
        self.assertEqual(log.run_id, 7)

    def test_same_locator_does_not_write_log(self):
        """同值改库幂等：不写审计（既有行为不变）"""
        element = self._element(name='幂等元素', method='xpath', value='//a')
        apply_locator(element, method='xpath', value='//a', user=self.user)
        self.assertFalse(ElementChangeLog.objects.exists())

    def test_autobuild_element_still_marked_auto(self):
        """US-ELEM-01 自动建库：新元素 auto_created=True/source=record"""
        from apps.ui_auto.services.element_autobuild import auto_bind_record_step

        session = self._session()
        step = RecordStep.objects.create(
            session=session, seq=1, action='click', method='css selector',
            value='#auto', tag_html=BUTTON_HTML)
        element = auto_bind_record_step(step, '登录页')
        self.assertTrue(element.auto_created)
        self.assertEqual(element.source, 'record')
        step.refresh_from_db()
        self.assertEqual(step.element_id, element.id)
