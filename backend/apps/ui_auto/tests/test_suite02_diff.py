"""US-SUITE-02 相邻轮次 diff 测试：新增失败/已修复/持续失败计数与端点透出。

覆盖 BR-2：首轮 diff=None；计数按用例维度（新增失败 = 本轮失败且上轮非失败/缺失，
已修复 = 本轮 success 且上轮失败，持续失败 = 两轮都失败）；失败判定含 timeout/blocked；
跨 suite 同 run_no 数据不串；运行历史列表逐行挂 diff 与 trigger_source_display、详情端点
diff 为 None；列表查询数不随轮次线性增长（CaptureQueriesContext）。
不连接真实 Redis、不拉起进程（全部为 DB 读）。
"""
import shutil
import tempfile

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import SuiteRun, TestReport, TestSuite
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services.suite_report import attach_diffs

HOST = 'https://example.com'

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_suite02_diff_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class SuiteDiffBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='suite02_diff', password='12345')
        self.project = Project.objects.create(name='diff项目', owner=self.user)
        self.suite = TestSuite.objects.create(
            project=self.project, name='diff集', created_by=self.user)
        self._case_seq = 0
        self._run_seq = 0

    def _case(self, name=None):
        self._case_seq += 1
        return UiTestCase.objects.create(
            project=self.project, name=name or f'用例{self._case_seq}', created_by=self.user)

    def _suite_run(self, total=0, suite=None, run_no=None, **kwargs):
        if run_no is None:
            self._run_seq += 1
            run_no = self._run_seq
        # 默认终态（partial）：diff 只以已终态前轮为基准（running 前轮跳过）
        kwargs.setdefault('status', 'partial')
        return SuiteRun.objects.create(
            suite=suite or self.suite, run_no=run_no, total=total, **kwargs)

    def _report(self, suite_run, status, case=None, **kwargs):
        return TestReport.objects.create(
            project=self.project, case=case or self._case(), host=HOST,
            status=status, suite_run=suite_run, **kwargs)

    def _attach(self, run):
        runs = [run]
        attach_diffs(run.suite, runs)
        return runs[0].diff


class DiffCountTest(SuiteDiffBase):
    """BR-2：相邻轮次 diff 计数口径。"""

    def test_first_run_has_no_diff(self):
        first = self._suite_run(total=1)
        self._report(first, 'failed')

        self.assertIsNone(self._attach(first))

    def test_running_previous_run_is_skipped(self):
        """上轮 running 数据不完整：基准回退到最近一个已终态轮（不误报）。"""
        case = self._case()
        terminal = self._suite_run(total=1, status='partial')
        self._report(terminal, 'failed', case=case)
        running = self._suite_run(total=1, status='running')
        self._report(running, 'running', case=case)
        current = self._suite_run(total=1, status='success')
        self._report(current, 'success', case=case)

        self.assertEqual(self._attach(current),
                         {'new_fail': 0, 'fixed': 1, 'persist_fail': 0})

    def test_only_running_previous_gives_no_diff(self):
        first = self._suite_run(total=1, status='running')
        self._report(first, 'running')
        current = self._suite_run(total=1, status='success')
        self._report(current, 'success')

        self.assertIsNone(self._attach(current))

    def test_new_failure_counted(self):
        case_a = self._case('用例A')
        case_b = self._case('用例B')
        previous = self._suite_run(total=2)
        self._report(previous, 'success', case=case_a)
        self._report(previous, 'success', case=case_b)
        current = self._suite_run(total=2)
        self._report(current, 'failed', case=case_a)
        self._report(current, 'success', case=case_b)

        self.assertEqual(self._attach(current),
                         {'new_fail': 1, 'fixed': 0, 'persist_fail': 0})

    def test_fixed_counts_success_after_failure(self):
        case_a = self._case('用例A')
        case_b = self._case('用例B')
        case_c = self._case('用例C')
        case_d = self._case('用例D')
        previous = self._suite_run(total=4)
        self._report(previous, 'failed', case=case_a)
        self._report(previous, 'timeout', case=case_b)
        self._report(previous, 'blocked', case=case_c)
        self._report(previous, 'success', case=case_d)
        current = self._suite_run(total=4)
        for case in (case_a, case_b, case_c, case_d):
            self._report(current, 'success', case=case)

        self.assertEqual(self._attach(current),
                         {'new_fail': 0, 'fixed': 3, 'persist_fail': 0})

    def test_persist_fail_counts_both_rounds(self):
        case_a = self._case('用例A')
        case_b = self._case('用例B')
        previous = self._suite_run(total=2)
        self._report(previous, 'failed', case=case_a)
        self._report(previous, 'timeout', case=case_b)
        current = self._suite_run(total=2)
        self._report(current, 'failed', case=case_a)
        self._report(current, 'blocked', case=case_b)

        self.assertEqual(self._attach(current),
                         {'new_fail': 0, 'fixed': 0, 'persist_fail': 2})

    def test_new_fail_includes_timeout_and_blocked(self):
        """失败判定含 timeout/blocked：上轮成功、本轮超时/阻断均计新增失败。"""
        case_a = self._case('用例A')
        case_b = self._case('用例B')
        previous = self._suite_run(total=2)
        self._report(previous, 'success', case=case_a)
        self._report(previous, 'failed', case=case_b)
        current = self._suite_run(total=2)
        self._report(current, 'timeout', case=case_a)
        self._report(current, 'blocked', case=case_b)

        self.assertEqual(self._attach(current),
                         {'new_fail': 1, 'fixed': 0, 'persist_fail': 1})

    def test_missing_previous_reports_count_as_new(self):
        """上轮无该用例报告（含上轮报告缺失）：本轮失败计新增失败。"""
        case_a = self._case('用例A')
        previous = self._suite_run(total=2)
        current = self._suite_run(total=2)
        self._report(current, 'failed', case=case_a)

        self.assertEqual(self._attach(current),
                         {'new_fail': 1, 'fixed': 0, 'persist_fail': 0})

    def test_other_suite_same_run_no_not_mixed(self):
        """另一个 suite 的同 run_no 数据不参与本集 diff。"""
        case_a = self._case('用例A')
        previous = self._suite_run(total=1)
        self._report(previous, 'success', case=case_a)
        current = self._suite_run(total=1)
        self._report(current, 'failed', case=case_a)

        other_suite = TestSuite.objects.create(
            project=self.project, name='隔离集', created_by=self.user)
        other_previous = self._suite_run(total=1, suite=other_suite, run_no=1)
        self._report(other_previous, 'failed', case=case_a)
        self._suite_run(total=1, suite=other_suite, run_no=2)

        self.assertEqual(self._attach(current),
                         {'new_fail': 1, 'fixed': 0, 'persist_fail': 0})


class DiffApiTest(SuiteDiffBase):
    """A-7 运行历史逐行 diff / A-8 详情 diff=None。"""

    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _history_url(self):
        return f'/api/v1/ui/suites/{self.suite.id}/runs/'

    def _three_rounds(self):
        case = self._case('用例A')
        first = self._suite_run(total=1)
        self._report(first, 'success', case=case)
        second = self._suite_run(total=1)
        self._report(second, 'failed', case=case)
        third = self._suite_run(total=1)
        self._report(third, 'success', case=case)
        return first, second, third

    def test_history_rows_carry_diff_and_trigger_display(self):
        first, second, third = self._three_rounds()

        response = self.client.get(self._history_url())

        self.assertEqual(response.status_code, 200)
        rows = {row['id']: row for row in response.data['data']['results']}
        self.assertEqual([row['run_no'] for row in response.data['data']['results']],
                         [3, 2, 1])
        self.assertEqual(rows[third.id]['diff'],
                         {'new_fail': 0, 'fixed': 1, 'persist_fail': 0})
        self.assertEqual(rows[second.id]['diff'],
                         {'new_fail': 1, 'fixed': 0, 'persist_fail': 0})
        self.assertIsNone(rows[first.id]['diff'])
        for row in response.data['data']['results']:
            self.assertEqual(row['trigger_source_display'], '单次运行')

    def test_detail_has_no_diff(self):
        _, second, _ = self._three_rounds()

        response = self.client.get(f'/api/v1/ui/suite-runs/{second.id}/')

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data['data']['diff'])
        self.assertEqual(response.data['data']['trigger_source_display'], '单次运行')

    def test_history_of_suite_without_runs(self):
        response = self.client.get(self._history_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['results'], [])
        self.assertEqual(response.data['data']['total'], 0)

    def test_history_queries_not_linear_in_rows(self):
        """3 轮历史（每轮 2 条报告）列表查询数 ≤ 8：diff 批量取数不进逐行循环。"""
        self._three_rounds()
        third = SuiteRun.objects.filter(suite=self.suite).order_by('-run_no').first()
        self._report(third, 'failed', case=self._case('用例B'))

        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(f'{self._history_url()}?page_size=10')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['total'], 3)
        # 实测 6 条：集鉴权/分页 3 + diff 批量取数 3（轮次 id、本轮报告、上轮报告）
        self.assertLessEqual(len(captured), 8)
