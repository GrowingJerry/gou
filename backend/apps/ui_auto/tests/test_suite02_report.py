"""US-SUITE-02 集报告聚合测试：失败分类、元素次级聚类、矩阵分页与失败聚合全集。

覆盖 BR-1/BR-2/BR-4/BR-5：五类失败原因（blocked/timeout 由状态判定、error_info.reason
优先、旧客户端按 HealCandidate 降级为 locator/other）、locator 类内元素次级聚类
（同元素合并、无绑定单独成簇、非 locator 组无 elements）、矩阵失败优先排序与分页切片、
耗时字段优先 + 起止时间兜底、报告缺口合成行、incomplete 口径、分页不影响分组计数、
error_info.message 在矩阵与分组同时透出、报告端点权限 403/404。
不连接真实 Redis、不拉起进程（全部为 DB 读）。
"""
import shutil
import tempfile
from datetime import timedelta

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Element, HealCandidate, SuiteRun, TestReport, TestSuite
from apps.ui_auto.models import AuthProfile
from apps.ui_auto.models import RecordSession, RecordStep
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services.suite_report import build_suite_report, classify_failure

HOST = 'https://example.com'

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_suite02_report_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class SuiteReportBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='suite02_report', password='12345')
        self.stranger = User.objects.create_user(username='suite02_stranger', password='12345')
        self.project = Project.objects.create(name='报告项目', owner=self.user)
        self.other_project = Project.objects.create(name='外部项目', owner=self.stranger)
        self.suite = TestSuite.objects.create(
            project=self.project, name='报告集', created_by=self.user)
        self._case_seq = 0
        self._run_seq = 0

    def _case(self, name=None):
        self._case_seq += 1
        return UiTestCase.objects.create(
            project=self.project, name=name or f'用例{self._case_seq}', created_by=self.user)

    def _suite_run(self, total=0, **kwargs):
        self._run_seq += 1
        return SuiteRun.objects.create(
            suite=self.suite, run_no=self._run_seq, total=total, **kwargs)

    def _report(self, suite_run, status, case=None, **kwargs):
        return TestReport.objects.create(
            project=self.project, case=case or self._case(), host=HOST,
            status=status, suite_run=suite_run, **kwargs)

    def _element(self, name='提交按钮'):
        return Element.objects.create(project=self.project, name=name)

    def _heal(self, report, element=None):
        return HealCandidate.objects.create(run=report, element=element, candidates=[])

    def _group(self, data, reason):
        return next(g for g in data['failures']['groups'] if g['reason'] == reason)


class FailureClassifyTest(SuiteReportBase):
    """BR-1/BR-5：五类失败原因分类口径与旧客户端降级。"""

    def test_blocked_uses_last_pre_run_error(self):
        suite_run = self._suite_run(total=1)
        self._report(suite_run, 'blocked', pre_runs=[
            {'case_id': 1, 'name': '前置一', 'status': 'failed', 'error': '第一条错误'},
            {'case_id': 2, 'name': '前置二', 'status': 'failed', 'error': '第二条错误'},
            # 末条 error 为空时向前取最近一条非空
            {'case_id': 3, 'name': '前置三', 'status': 'failed', 'error': '  '},
        ])

        data = build_suite_report(suite_run)

        row = data['matrix']['results'][0]
        self.assertEqual(row['reason'], 'blocked')
        self.assertEqual(row['reason_label'], '前置阻断')
        self.assertEqual(row['message'], '第二条错误')
        self.assertEqual(self._group(data, 'blocked')['cases'][0]['message'], '第二条错误')

    def test_blocked_without_pre_run_error_uses_default(self):
        suite_run = self._suite_run(total=1)
        report = self._report(suite_run, 'blocked')

        self.assertEqual(classify_failure(report), 'blocked')
        self.assertEqual(build_suite_report(suite_run)['matrix']['results'][0]['message'],
                         '前置用例未通过')

    def test_timeout_status_wins_over_error_info_reason(self):
        suite_run = self._suite_run(total=2)
        self._report(suite_run, 'timeout', error_info={'reason': 'assert'})
        self._report(suite_run, 'timeout')

        data = build_suite_report(suite_run)

        rows = data['matrix']['results']
        self.assertEqual([row['reason'] for row in rows], ['timeout', 'timeout'])
        self.assertEqual([row['message'] for row in rows], ['执行超时', '执行超时'])
        self.assertEqual(self._group(data, 'timeout')['count'], 2)

    def test_error_info_reason_adopted(self):
        suite_run = self._suite_run(total=4)
        for reason in ('locator', 'assert', 'timeout', 'other'):
            report = self._report(suite_run, 'failed', error_info={'reason': reason})
            self.assertEqual(classify_failure(report), reason)

        data = build_suite_report(suite_run)

        for reason in ('locator', 'assert', 'timeout', 'other'):
            self.assertEqual(self._group(data, reason)['count'], 1, reason)

    def test_failed_with_heal_candidate_is_locator(self):
        suite_run = self._suite_run(total=1)
        report = self._report(suite_run, 'failed')
        self._heal(report, self._element())

        self.assertEqual(classify_failure(report, has_heal_candidate=True), 'locator')
        self.assertEqual(build_suite_report(suite_run)['matrix']['results'][0]['reason'],
                         'locator')

    def test_failed_without_any_info_is_other(self):
        suite_run = self._suite_run(total=1)
        report = self._report(suite_run, 'failed')

        self.assertEqual(classify_failure(report), 'other')
        data = build_suite_report(suite_run)
        self.assertEqual(data['matrix']['results'][0]['reason'], 'other')
        self.assertEqual(self._group(data, 'other')['count'], 1)

    def test_non_failure_statuses_not_classified(self):
        suite_run = self._suite_run(total=3)
        for status in ('success', 'queued', 'running'):
            report = self._report(suite_run, status)
            self.assertIsNone(classify_failure(report), status)
            self.assertIsNone(classify_failure(report, has_heal_candidate=True), status)

        data = build_suite_report(suite_run)

        self.assertEqual([g['count'] for g in data['failures']['groups']], [0, 0, 0, 0, 0])
        self.assertEqual([row['reason'] for row in data['matrix']['results']], [None] * 3)
        self.assertEqual([row['message'] for row in data['matrix']['results']], [''] * 3)

    def test_unknown_error_info_reason_degrades(self):
        suite_run = self._suite_run(total=2)
        plain = self._report(suite_run, 'failed', error_info={'reason': 'weird'})
        healed = self._report(suite_run, 'failed', error_info={'reason': 'weird'})
        self._heal(healed, self._element())

        self.assertEqual(classify_failure(plain), 'other')
        self.assertEqual(classify_failure(healed, has_heal_candidate=True), 'locator')

    def test_old_client_without_error_info_degrades_to_other(self):
        """旧客户端不传 error_info：无候选 → other，有候选 → locator（服务端降级）。"""
        suite_run = self._suite_run(total=2)
        self._report(suite_run, 'failed')
        healed = self._report(suite_run, 'failed', error_info=None)
        self._heal(healed, self._element())

        data = build_suite_report(suite_run)

        reasons = {row['case_id']: row['reason'] for row in data['matrix']['results']}
        self.assertEqual(reasons[healed.case_id], 'locator')
        self.assertEqual(self._group(data, 'other')['count'], 1)


class ElementClusterTest(SuiteReportBase):
    """BR-4：locator 类内按 HealCandidate.element 次级聚类。"""

    def test_same_element_merged_and_unbound_separate(self):
        suite_run = self._suite_run(total=4)
        element = self._element('提交按钮')
        first = self._report(suite_run, 'failed', error_info={'reason': 'locator'})
        second = self._report(suite_run, 'failed', error_info={'reason': 'locator'})
        self._heal(first, element)
        self._heal(second, element)
        unbound = self._report(suite_run, 'failed', error_info={'reason': 'locator'})
        self._report(suite_run, 'failed', error_info={'reason': 'assert'})

        data = build_suite_report(suite_run)

        locator = self._group(data, 'locator')
        self.assertEqual(locator['count'], 3)
        self.assertEqual([(c['element_name'], c['count']) for c in locator['elements']],
                         [('提交按钮', 2), ('未绑定元素', 1)])
        self.assertEqual(locator['elements'][0]['element_id'], element.id)
        self.assertIsNone(locator['elements'][1]['element_id'])
        self.assertEqual([c['run_id'] for c in locator['elements'][1]['cases']], [unbound.id])

    def test_non_locator_groups_have_no_elements(self):
        suite_run = self._suite_run(total=3)
        self._report(suite_run, 'failed', error_info={'reason': 'assert'})
        self._report(suite_run, 'timeout')
        self._report(suite_run, 'blocked')

        data = build_suite_report(suite_run)

        self.assertEqual(self._group(data, 'locator')['elements'], [])
        for reason in ('assert', 'timeout', 'blocked', 'other'):
            self.assertNotIn('elements', self._group(data, reason), reason)


class MatrixSortPageTest(SuiteReportBase):
    """A-2：矩阵失败优先排序、分页切片与耗时口径。"""

    def test_failures_first_then_case_order(self):
        suite_run = self._suite_run(total=4)
        case1 = self._case('用例一')
        case2 = self._case('用例二')
        case3 = self._case('用例三')
        case4 = self._case('用例四')
        self._report(suite_run, 'success', case=case1)
        self._report(suite_run, 'success', case=case2)
        self._report(suite_run, 'timeout', case=case4)
        self._report(suite_run, 'failed', case=case3)

        results = build_suite_report(suite_run)['matrix']['results']

        self.assertEqual([r['case_id'] for r in results],
                         [case3.id, case4.id, case1.id, case2.id])
        self.assertEqual([r['status'] for r in results],
                         ['failed', 'timeout', 'success', 'success'])

    def test_pagination_slices_matrix(self):
        suite_run = self._suite_run(total=5)
        for index in range(5):
            self._report(suite_run, 'failed' if index < 2 else 'success')

        page1 = build_suite_report(suite_run, page=1, page_size=2)
        page3 = build_suite_report(suite_run, page=3, page_size=2)

        self.assertEqual(page1['matrix']['total'], 5)
        self.assertEqual(page1['matrix']['page'], 1)
        self.assertEqual(page1['matrix']['page_size'], 2)
        self.assertEqual([r['status'] for r in page1['matrix']['results']],
                         ['failed', 'failed'])
        self.assertEqual(page3['matrix']['total'], 5)
        self.assertEqual([r['status'] for r in page3['matrix']['results']], ['success'])

    def test_duration_prefers_reported_field(self):
        suite_run = self._suite_run(total=2)
        start = timezone.now() - timedelta(seconds=5)
        self._report(suite_run, 'success', duration_ms=1200, started_at=start,
                     finished_at=start + timedelta(seconds=5))
        self._report(suite_run, 'success', duration_ms=0, started_at=start,
                     finished_at=start + timedelta(seconds=5))

        rows = build_suite_report(suite_run)['matrix']['results']

        self.assertEqual([row['duration_ms'] for row in rows], [1200, 0])

    def test_duration_falls_back_to_timestamps(self):
        suite_run = self._suite_run(total=2)
        start = timezone.now() - timedelta(seconds=3)
        self._report(suite_run, 'success', started_at=start,
                     finished_at=start + timedelta(seconds=3))
        self._report(suite_run, 'success')

        rows = {row['duration_ms'] for row in
                build_suite_report(suite_run)['matrix']['results']}

        self.assertIn(3000, rows)
        self.assertIn(None, rows)


class MissingReportTest(SuiteReportBase):
    """边界 4：报告数少于集总用例数时末页合成缺口行。"""

    def test_missing_row_only_on_last_page(self):
        suite_run = self._suite_run(total=5)
        for _ in range(3):
            self._report(suite_run, 'success')

        first = build_suite_report(suite_run, page=1, page_size=2)
        last = build_suite_report(suite_run, page=2, page_size=2)

        self.assertEqual(first['matrix']['missing_count'], 2)
        self.assertNotIn('missing', [r['status'] for r in first['matrix']['results']])
        self.assertEqual(last['matrix']['missing_count'], 2)
        # 缺口行计入 total（分页器总数与渲染行一致）
        self.assertEqual(last['matrix']['total'], 4)
        self.assertEqual(last['matrix']['report_count'], 3)
        missing = last['matrix']['results'][-1]
        self.assertEqual(missing['status'], 'missing')
        self.assertTrue(missing['missing'])
        self.assertIsNone(missing['run_id'])
        self.assertIsNone(missing['case_id'])
        self.assertEqual(missing['case_name'], '数据缺失（2 条报告已删除）')
        self.assertEqual(len(last['matrix']['results']), 2)

    def test_no_missing_row_when_report_count_matches(self):
        suite_run = self._suite_run(total=2)
        self._report(suite_run, 'success')
        self._report(suite_run, 'failed')

        data = build_suite_report(suite_run)

        self.assertEqual(data['matrix']['missing_count'], 0)
        self.assertEqual(len(data['matrix']['results']), 2)
        self.assertNotIn('missing', [r['status'] for r in data['matrix']['results']])


class IncompleteFlagTest(SuiteReportBase):
    """A-1：incomplete 仅 queued/running 为 true（前端提示「执行中，暂不完整」）。"""

    def test_incomplete_follows_suite_run_status(self):
        for status, expected in (('queued', True), ('running', True),
                                 ('success', False), ('partial', False), ('failed', False)):
            suite_run = self._suite_run(total=0, status=status)
            data = build_suite_report(suite_run)
            self.assertIs(data['incomplete'], expected, status)
            self.assertEqual(data['suite_run']['status'], status)


class FailureAggregateTest(SuiteReportBase):
    """BR-4：失败聚合按全集计算，分页只影响矩阵。"""

    def test_groups_cover_full_set_across_pages(self):
        suite_run = self._suite_run(total=6)
        self._report(suite_run, 'failed', error_info={'reason': 'locator'})
        self._report(suite_run, 'failed', error_info={'reason': 'locator'})
        self._report(suite_run, 'failed', error_info={'reason': 'assert'})
        for _ in range(3):
            self._report(suite_run, 'success')

        for page in (1, 2, 3):
            data = build_suite_report(suite_run, page=page, page_size=2)
            self.assertEqual(self._group(data, 'locator')['count'], 2, page)
            self.assertEqual(self._group(data, 'assert')['count'], 1, page)
            self.assertEqual(len(data['matrix']['results']), 2, page)


class ErrorInfoMessageTest(SuiteReportBase):
    """A-3：error_info.message 在矩阵行与失败分组同时透出。"""

    def test_message_surfaced_in_matrix_and_group(self):
        suite_run = self._suite_run(total=1)
        message = '期望 "A" 实际 "B"'
        self._report(suite_run, 'failed', error_info={
            'reason': 'assert', 'message': message,
            'failed_step': {'action': 'assert_text', 'target': '标题'},
        })

        data = build_suite_report(suite_run)

        row = data['matrix']['results'][0]
        self.assertEqual(row['message'], message)
        self.assertEqual(row['reason_label'], '断言失败')
        self.assertEqual(row['failed_step'], {'action': 'assert_text', 'target': '标题'})
        group_case = self._group(data, 'assert')['cases'][0]
        self.assertEqual(group_case['message'], message)
        self.assertEqual(group_case['failed_step'], {'action': 'assert_text', 'target': '标题'})

    def test_missing_failed_step_is_null(self):
        suite_run = self._suite_run(total=1)
        self._report(suite_run, 'failed', error_info={'reason': 'other', 'message': 'boom'})

        data = build_suite_report(suite_run)

        self.assertIsNone(data['matrix']['results'][0]['failed_step'])
        self.assertIsNone(self._group(data, 'other')['cases'][0]['failed_step'])


class SuiteReportApiTest(SuiteReportBase):
    """A-1 端点：数据形态、分页透传与权限口径。"""

    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _url(self, suite_run):
        return f'/api/v1/ui/suite-runs/{suite_run.id}/report/'

    def test_report_endpoint_shape_and_paging(self):
        suite_run = self._suite_run(total=3, status='partial')
        self._report(suite_run, 'success', case=self._case('登录'), duration_ms=800)
        self._report(suite_run, 'failed',
                     error_info={'reason': 'locator', 'message': '找不到元素'})
        self._report(suite_run, 'success', duration_ms=100)

        response = self.client.get(f'{self._url(suite_run)}?page=1&page_size=2')

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['suite_run']['id'], suite_run.id)
        self.assertEqual(data['suite_run']['suite_name'], '报告集')
        self.assertEqual(data['suite_run']['run_no'], suite_run.run_no)
        self.assertEqual(data['suite_run']['trigger_source_display'], '单次运行')
        self.assertFalse(data['incomplete'])
        self.assertEqual(data['summary']['total'], 3)
        self.assertEqual(data['matrix']['page'], 1)
        self.assertEqual(data['matrix']['page_size'], 2)
        self.assertEqual([r['status'] for r in data['matrix']['results']],
                         ['failed', 'success'])
        self.assertEqual(data['failures']['groups'][0]['count'], 1)

    def test_non_member_403(self):
        foreign_suite = TestSuite.objects.create(
            project=self.other_project, name='外部集', created_by=self.stranger)
        suite_run = SuiteRun.objects.create(suite=foreign_suite, run_no=1, total=0)

        response = self.client.get(self._url(suite_run))

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['message'], '无权访问该运行记录')

    def test_missing_suite_run_404(self):
        response = self.client.get('/api/v1/ui/suite-runs/999999/report/')

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['message'], '运行记录不存在')

    def test_project_member_can_read(self):
        self.project.members.add(self.stranger)
        suite_run = self._suite_run(total=1)
        self._report(suite_run, 'success')
        self.client.force_authenticate(user=self.stranger)

        response = self.client.get(self._url(suite_run))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['matrix']['total'], 1)


class SuiteRunHostTest(SuiteReportBase):
    """US-SUITE-03：集报告头部透出执行环境 host（改库/批量拾取的导航入口）。"""

    def test_host_from_first_report(self):
        run = self._suite_run(total=1)
        self._report(run, 'success')
        data = build_suite_report(run)
        self.assertEqual(data['suite_run']['host'], HOST)

    def test_host_falls_back_to_suite_environment(self):
        self.suite.environment = 'https://env.example.com'
        self.suite.save(update_fields=['environment'])
        run = self._suite_run(total=1)
        TestReport.objects.create(project=self.project, status='failed', suite_run=run,
                                  host='')
        data = build_suite_report(run)
        self.assertEqual(data['suite_run']['host'], 'https://env.example.com')


class BatchMetaTest(SuiteReportBase):
    """US-SUITE-03 AC6：失败条目带登录态分组口径（用例覆盖 > 集绑定 > 无登录态）。"""

    def test_case_profile_and_no_auth_label(self):
        profile = AuthProfile.objects.create(
            project=self.project, name='admin', host=HOST, storage_state={},
            last_refreshed_at=timezone.now())
        case = self._case('带登录态用例')
        case.auth_profile = profile
        case.save(update_fields=['auth_profile'])
        run = self._suite_run(total=2)
        self._report(run, 'failed', case=case, error_info={'reason': 'locator'})
        self._report(run, 'failed', error_info={'reason': 'locator'})
        data = build_suite_report(run)
        group = next(g for g in data['failures']['groups'] if g['reason'] == 'locator')
        by_case = {entry['case_id']: entry for entry in group['cases']}
        self.assertEqual(by_case[case.id]['auth_profile_id'], profile.id)
        self.assertEqual(by_case[case.id]['auth_profile_name'], 'admin')
        other = next(entry for cid, entry in by_case.items() if cid != case.id)
        self.assertIsNone(other['auth_profile_id'])
        self.assertEqual(other['auth_profile_name'], '无登录态')

    def test_suite_profile_fallback(self):
        profile = AuthProfile.objects.create(
            project=self.project, name='集登录态', host=HOST, storage_state={},
            last_refreshed_at=timezone.now())
        self.suite.auth_profile = profile
        self.suite.save(update_fields=['auth_profile'])
        run = self._suite_run(total=1)
        self._report(run, 'failed', error_info={'reason': 'locator'})
        data = build_suite_report(run)
        entry = next(g for g in data['failures']['groups'] if g['reason'] == 'locator')['cases'][0]
        self.assertEqual(entry['auth_profile_id'], profile.id)
        self.assertEqual(entry['auth_profile_name'], '集登录态')



class StepBoundAttributionTest(SuiteReportBase):
    """#95：留痕未命中的 locator 失败按最新 bound session 的步骤元素反查归属。"""

    def _session(self, case, name='会话'):
        return RecordSession.objects.create(
            project=self.project, name=name, host=HOST, bound_case=case,
            created_by=self.user)

    def _step(self, session, element, seq=1, action='click',
              method='css selector', value='#btn'):
        return RecordStep.objects.create(
            session=session, seq=seq, action=action, method=method,
            value=value, element=element)

    def _locator_report(self, suite_run, case, target=None, action='click'):
        error_info = {'reason': 'locator'}
        if target is not None:
            error_info['failed_step'] = {'action': action, 'target': target}
        return self._report(suite_run, 'failed', case=case, error_info=error_info)

    def _clusters(self, data):
        return self._group(data, 'locator')['elements']

    def test_numeric_target_matches_element_id_with_seq(self):
        case, element = self._case(), self._element('按钮')
        self._step(self._session(case), element, seq=3)
        suite_run = self._suite_run(total=1)
        report = self._locator_report(suite_run, case, target=str(element.id))

        clusters = self._clusters(build_suite_report(suite_run))

        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0]['element_id'], element.id)
        self.assertEqual(clusters[0]['source'], 'step')
        self.assertEqual(clusters[0]['cases'][0]['run_id'], report.id)
        self.assertEqual(clusters[0]['cases'][0]['failed_step']['seq'], 3)

    def test_normalized_exact_match(self):
        case, element = self._case(), self._element('按钮')
        self._step(self._session(case), element, value='#btn')
        suite_run = self._suite_run(total=1)
        self._locator_report(suite_run, case, target='css selector=#btn')

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(clusters[0]['element_id'], element.id)
        self.assertEqual(clusters[0]['source'], 'step')

    def test_css_alias_folds_to_css_selector(self):
        case, element = self._case(), self._element('按钮')
        self._step(self._session(case), element, value='#btn')
        suite_run = self._suite_run(total=1)
        self._locator_report(suite_run, case, target='css=#btn')

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(clusters[0]['element_id'], element.id)

    def test_containment_match_requires_unique_element(self):
        case = self._case()
        target_element = self._element('长定位按钮')
        other = self._element('其它按钮')
        session = self._session(case)
        self._step(session, target_element, seq=1, value='#btn-primary-long')
        self._step(session, other, seq=2, value='#other')
        suite_run = self._suite_run(total=1)
        self._locator_report(suite_run, case, target='css=#btn-primary')

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(clusters[0]['element_id'], target_element.id)
        self.assertEqual(clusters[0]['source'], 'step')

    def test_multi_element_without_match_falls_back_to_unbound(self):
        case = self._case()
        session = self._session(case)
        self._step(session, self._element('甲'), seq=1, value='#a')
        self._step(session, self._element('乙'), seq=2, value='#b')
        suite_run = self._suite_run(total=1)
        self._locator_report(suite_run, case, target='css=#nope')

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(clusters[0]['element_name'], '未绑定元素')
        self.assertNotIn('source', clusters[0])

    def test_missing_failed_step_uses_unique_element_fallback(self):
        case, element = self._case(), self._element('唯一按钮')
        self._step(self._session(case), element)
        suite_run = self._suite_run(total=1)
        self._locator_report(suite_run, case, target=None)

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(clusters[0]['element_id'], element.id)
        self.assertEqual(clusters[0]['source'], 'step')

    def test_missing_failed_step_with_multi_elements_stays_unbound(self):
        case = self._case()
        session = self._session(case)
        self._step(session, self._element('甲'), seq=1, value='#a')
        self._step(session, self._element('乙'), seq=2, value='#b')
        suite_run = self._suite_run(total=1)
        self._locator_report(suite_run, case, target=None)

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(clusters[0]['element_name'], '未绑定元素')

    def test_heal_candidate_wins_over_step_binding(self):
        case = self._case()
        healed = self._element('留痕元素')
        bound = self._element('绑定元素')
        session = self._session(case)
        self._step(session, bound, value='#bound')
        suite_run = self._suite_run(total=1)
        report = self._locator_report(suite_run, case, target='css=#bound')
        self._heal(report, healed)

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0]['element_id'], healed.id)
        self.assertEqual(clusters[0]['source'], 'heal')

    def test_cross_run_same_element_upgrades_source_to_heal(self):
        suite_run = self._suite_run(total=2)
        element = self._element('跨 run 元素')
        step_case, heal_case = self._case(), self._case()
        self._step(self._session(step_case, '新会话'), element, value='#x')
        self._locator_report(suite_run, step_case, target='css=#x')
        heal_report = self._locator_report(suite_run, heal_case, target='css=#y')
        self._heal(heal_report, element)

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0]['element_id'], element.id)
        self.assertEqual(clusters[0]['count'], 2)
        self.assertEqual(clusters[0]['source'], 'heal')

    def test_deleted_case_or_no_bound_steps_stays_unbound(self):
        suite_run = self._suite_run(total=2)
        self._report(suite_run, 'failed', case=None,
                     error_info={'reason': 'locator'})
        case = self._case()
        self._session(case)  # 有绑定会话但无步骤
        self._locator_report(suite_run, case, target='css=#x')

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0]['element_name'], '未绑定元素')
        self.assertEqual(clusters[0]['count'], 2)

    def test_assert_failure_not_attributed_to_element(self):
        case, element = self._case(), self._element('断言元素')
        self._step(self._session(case), element)
        suite_run = self._suite_run(total=1)
        self._report(suite_run, 'failed', case=case,
                     error_info={'reason': 'assert',
                                 'failed_step': {'action': 'assert_text',
                                                 'target': 'css=#msg'}})

        self.assertEqual(self._clusters(build_suite_report(suite_run)), [])

    def test_exact_ambiguity_across_elements_does_not_pick_first(self):
        case = self._case()
        first, second = self._element('甲'), self._element('乙')
        session = self._session(case)
        self._step(session, first, seq=1, value='#dup')
        self._step(session, second, seq=2, value='#dup')
        suite_run = self._suite_run(total=1)
        self._locator_report(suite_run, case, target='css selector=#dup')

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(clusters[0]['element_name'], '未绑定元素')

    def test_only_latest_bound_session_participates(self):
        case = self._case()
        old_element, new_element = self._element('旧元素'), self._element('新元素')
        self._step(self._session(case, '旧会话'), old_element, value='#old')
        self._step(self._session(case, '新会话'), new_element, value='#new')
        suite_run = self._suite_run(total=1)
        self._locator_report(suite_run, case, target='css selector=#old')

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(clusters[0]['element_name'], '未绑定元素')

    def test_query_count_is_constant(self):
        suite_run = self._suite_run(total=2)

        def add_case(index):
            case = self._case(name=f'查询用例{index}')
            element = self._element(name=f'查询元素{index}')
            self._step(self._session(case, f'查询会话{index}'), element,
                       value=f'#q{index}')
            self._locator_report(suite_run, case, target=f'css selector=#q{index}')

        add_case(0)
        add_case(1)
        with CaptureQueriesContext(connection) as small:
            build_suite_report(suite_run)
        for index in range(2, 8):
            add_case(index)
        with CaptureQueriesContext(connection) as large:
            build_suite_report(suite_run)

        self.assertEqual(len(large), len(small))
        self.assertGreater(len(small), 0)

    def test_steps_exist_but_all_unbound_stays_unbound(self):
        """步骤存在但 element 全为空（已解绑）→ 不归属，回落未绑定"""
        case = self._case()
        session = self._session(case)
        self._step(session, None, seq=1, value='#x')
        suite_run = self._suite_run(total=1)
        self._locator_report(suite_run, case, target='css selector=#x')

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(clusters[0]['element_name'], '未绑定元素')
        self.assertNotIn('source', clusters[0])

    def test_bare_xpath_target_matches_via_containment(self):
        """无 '=' 的纯 //xpath target：② 按 value 处理，靠 ③ 互相包含命中"""
        case, element = self._case(), self._element('xpath 按钮')
        self._step(self._session(case), element,
                   method='xpath', value='//button[@id="go"]')
        suite_run = self._suite_run(total=1)
        self._locator_report(suite_run, case, target='//button[@id="go"]')

        clusters = self._clusters(build_suite_report(suite_run))
        self.assertEqual(clusters[0]['element_id'], element.id)
        self.assertEqual(clusters[0]['source'], 'step')
