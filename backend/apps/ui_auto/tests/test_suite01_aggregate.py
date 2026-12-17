"""US-SUITE-01 聚合与登录态解析链测试。

覆盖：recompute_suite_run 终态判定（全 success→success / 全 failed→failed / 混合→partial）、
blocked 计数、timeout 计入 fail_count、pass_rate 与 duration；transition_status 终态
on_commit 触发重算（captureOnCommitCallbacks）；cleanup_stale_runs 滞留收割后补重算；
A-7/A-8 运行历史与聚合详情序列化；BR-4 登录态四级链（case > suite > 环境默认 > 匿名）
直接断言 resolve_auth_profile，以及 _execute_task 的 cmd 含/不含 --auth-profile-id。
不连接真实 Redis、不拉起真实进程（subprocess.Popen 全程 mock）。
"""
import shutil
import tempfile
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import AuthProfile, SuiteRun, TestReport, TestSuite
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services.auth_resolve import resolve_auth_profile
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import ExecutionQueue
from apps.ui_auto.services.suite_service import recompute_suite_run

HOST = 'https://example.com'
OTHER_HOST = 'https://other.example.com'
POPEN = 'apps.ui_auto.services.execution_queue.subprocess.Popen'

_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_suite01_aggregate_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class SuiteAggregateBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='suite_agg', password='12345')
        self.project = Project.objects.create(name='聚合项目', owner=self.user)
        self.suite = TestSuite.objects.create(
            project=self.project, name='聚合集', created_by=self.user)
        self._case_seq = 0

    def _case(self, **kwargs):
        self._case_seq += 1
        return UiTestCase.objects.create(
            project=self.project, name=f'用例{self._case_seq}', created_by=self.user, **kwargs)

    def _next_run_no(self):
        last = (SuiteRun.objects.filter(suite=self.suite)
                .order_by('-run_no').values_list('run_no', flat=True).first())
        return (last or 0) + 1

    def _suite_run(self, total, started_at=None, **kwargs):
        return SuiteRun.objects.create(
            suite=self.suite, run_no=self._next_run_no(), total=total,
            started_at=started_at, **kwargs)

    def _report(self, suite_run, status, case=None, **kwargs):
        return TestReport.objects.create(
            project=self.project, case=case or self._case(), host=HOST,
            status=status, suite_run=suite_run, **kwargs)


class SuiteRecomputeTest(SuiteAggregateBase):
    """recompute_suite_run：计数、通过率、耗时与终态判定。"""

    def test_all_success(self):
        suite_run = self._suite_run(total=3)
        for _ in range(3):
            self._report(suite_run, 'success')
        # 非本集报告不得计入
        TestReport.objects.create(project=self.project, case=self._case(), host=HOST,
                                  status='success')

        recompute_suite_run(suite_run.id)

        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'success')
        self.assertEqual(suite_run.pass_count, 3)
        self.assertEqual(suite_run.fail_count, 0)
        self.assertEqual(suite_run.blocked_count, 0)
        self.assertEqual(suite_run.pass_rate, 100.0)
        self.assertIsNotNone(suite_run.finished_at)

    def test_all_failed(self):
        suite_run = self._suite_run(total=2)
        self._report(suite_run, 'failed')
        self._report(suite_run, 'failed')

        recompute_suite_run(suite_run.id)

        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'failed')
        self.assertEqual(suite_run.pass_count, 0)
        self.assertEqual(suite_run.fail_count, 2)
        self.assertEqual(suite_run.pass_rate, 0.0)

    def test_mixed_is_partial_with_blocked_count(self):
        suite_run = self._suite_run(total=3)
        self._report(suite_run, 'success')
        self._report(suite_run, 'failed')
        self._report(suite_run, 'blocked')

        recompute_suite_run(suite_run.id)

        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'partial')
        self.assertEqual(suite_run.pass_count, 1)
        self.assertEqual(suite_run.fail_count, 1)
        self.assertEqual(suite_run.blocked_count, 1)
        self.assertEqual(suite_run.pass_rate, 33.33)

    def test_timeout_counts_as_fail(self):
        suite_run = self._suite_run(total=2)
        self._report(suite_run, 'success')
        self._report(suite_run, 'timeout')

        recompute_suite_run(suite_run.id)

        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'partial')
        self.assertEqual(suite_run.pass_count, 1)
        self.assertEqual(suite_run.fail_count, 1)  # timeout 计入失败
        self.assertEqual(suite_run.pass_rate, 50.0)

    def test_all_timeout_is_failed(self):
        suite_run = self._suite_run(total=1)
        self._report(suite_run, 'timeout')

        recompute_suite_run(suite_run.id)

        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'failed')
        self.assertEqual(suite_run.fail_count, 1)

    def test_active_reports_keep_running(self):
        suite_run = self._suite_run(total=2, started_at=timezone.now())
        self._report(suite_run, 'success')
        self._report(suite_run, 'running')

        recompute_suite_run(suite_run.id)

        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'running')
        self.assertEqual(suite_run.pass_count, 1)
        self.assertIsNone(suite_run.finished_at)
        self.assertEqual(suite_run.duration, 0)

    def test_duration_from_started_at(self):
        suite_run = self._suite_run(
            total=2, started_at=timezone.now() - timedelta(seconds=42))
        self._report(suite_run, 'success')
        self._report(suite_run, 'success')

        recompute_suite_run(suite_run.id)

        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'success')
        self.assertGreaterEqual(suite_run.duration, 41)
        self.assertLessEqual(suite_run.duration, 120)

    def test_missing_suite_run_returns_none(self):
        self.assertIsNone(recompute_suite_run(999999))


class SuiteRunTransitionHookTest(SuiteAggregateBase):
    """transition_status 终态 on_commit 触发集重算（R-2 回传即算）。"""

    def test_success_transition_recomputes(self):
        suite_run = self._suite_run(total=1, started_at=timezone.now())
        case = self._case()
        report = self._report(suite_run, 'running', case=case)

        with self.captureOnCommitCallbacks(execute=True):
            ExecutionService.transition_status(report.id, 'success')

        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'success')
        self.assertEqual(suite_run.pass_count, 1)
        self.assertEqual(suite_run.pass_rate, 100.0)
        self.assertIsNotNone(suite_run.finished_at)

    def test_blocked_transition_recomputes(self):
        suite_run = self._suite_run(total=1)
        report = self._report(suite_run, 'queued')

        with self.captureOnCommitCallbacks(execute=True):
            ExecutionService.transition_status(report.id, 'blocked')

        suite_run.refresh_from_db()
        self.assertEqual(suite_run.blocked_count, 1)
        self.assertEqual(suite_run.status, 'failed')  # 无 success 即失败
        self.assertIsNotNone(suite_run.finished_at)

    def test_non_terminal_transition_skips_recompute(self):
        suite_run = self._suite_run(total=1)
        report = self._report(suite_run, 'queued')

        with self.captureOnCommitCallbacks(execute=True):
            ExecutionService.transition_status(report.id, 'running')

        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'queued')
        self.assertEqual(suite_run.pass_count, 0)
        self.assertIsNone(suite_run.finished_at)

    def test_aggregation_error_does_not_break_transition(self):
        """派生数据异常不得影响主链路：重算抛错时状态机仍成功收口。"""
        suite_run = self._suite_run(total=1, started_at=timezone.now())
        report = self._report(suite_run, 'running')

        with patch('apps.ui_auto.services.suite_service.recompute_suite_run',
                   side_effect=RuntimeError('agg boom')):
            with self.captureOnCommitCallbacks(execute=True):
                ExecutionService.transition_status(report.id, 'success')

        report.refresh_from_db()
        self.assertEqual(report.status, 'success')
        suite_run.refresh_from_db()
        # 聚合未更新（仍是创建时的 queued），但报告终态正常收口、接口不报错
        self.assertEqual(suite_run.status, 'queued')


class SuiteStaleCleanupTest(SuiteAggregateBase):
    """cleanup_stale_runs（bulk update 不经状态机）后补重算集聚合。"""

    def test_stale_running_and_queued_recompute(self):
        old = timezone.now() - timedelta(minutes=90)
        suite_run = self._suite_run(total=2, started_at=old)
        running = self._report(suite_run, 'running', started_at=old)
        queued = self._report(suite_run, 'queued')
        TestReport.objects.filter(pk=queued.id).update(created_at=old)

        cleaned = ExecutionService.cleanup_stale_runs(timeout_minutes=30)

        self.assertGreaterEqual(cleaned, 2)
        running.refresh_from_db()
        queued.refresh_from_db()
        self.assertEqual(running.status, 'timeout')
        self.assertEqual(queued.status, 'timeout')
        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'failed')
        self.assertEqual(suite_run.fail_count, 2)
        self.assertEqual(suite_run.pass_rate, 0.0)
        self.assertIsNotNone(suite_run.finished_at)

    def test_fresh_runs_untouched(self):
        suite_run = self._suite_run(total=1, started_at=timezone.now())
        report = self._report(suite_run, 'running', started_at=timezone.now())

        cleaned = ExecutionService.cleanup_stale_runs(timeout_minutes=30)

        self.assertEqual(cleaned, 0)
        report.refresh_from_db()
        self.assertEqual(report.status, 'running')
        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'queued')
        self.assertIsNone(suite_run.finished_at)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class SuiteRunApiViewTest(SuiteAggregateBase):
    """A-7 运行历史 / A-8 聚合详情序列化。"""

    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_run_history_paginated_latest_first(self):
        for run_no in (1, 2, 3):
            SuiteRun.objects.create(suite=self.suite, run_no=run_no, total=run_no,
                                    status='success')

        response = self.client.get(f'/api/v1/ui/suites/{self.suite.id}/runs/?page_size=2')

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['total'], 3)
        self.assertEqual([row['run_no'] for row in data['results']], [3, 2])
        self.assertEqual(data['results'][0]['status_display'], '全部通过')

    def test_run_detail_echoes_aggregate(self):
        now = timezone.now()
        suite_run = self._suite_run(total=2, started_at=now - timedelta(seconds=20))
        self._report(suite_run, 'success')
        self._report(suite_run, 'timeout')
        recompute_suite_run(suite_run.id)

        response = self.client.get(f'/api/v1/ui/suite-runs/{suite_run.id}/')

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['id'], suite_run.id)
        self.assertEqual(data['suite'], self.suite.id)
        self.assertEqual(data['run_no'], 1)
        self.assertEqual(data['status'], 'partial')
        self.assertEqual(data['status_display'], '部分通过')
        self.assertEqual(data['total'], 2)
        self.assertEqual(data['pass_count'], 1)
        self.assertEqual(data['fail_count'], 1)
        self.assertEqual(data['blocked_count'], 0)
        self.assertEqual(data['pass_rate'], 50.0)
        self.assertGreaterEqual(data['duration'], 20)
        self.assertEqual(data['trigger_source'], 'single')
        self.assertIsNotNone(data['started_at'])
        self.assertIsNotNone(data['finished_at'])


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class AuthProfileChainTest(SuiteAggregateBase):
    """BR-4 登录态四级链：case > suite > 环境默认 > 匿名（直接断言解析结果）。"""

    def setUp(self):
        super().setUp()
        self.case_profile = self._profile('用例级')
        self.suite_profile = self._profile('集级')
        self.default_profile = self._profile('环境默认', is_default=True)

    def _profile(self, name, host=HOST, is_default=False):
        return AuthProfile.objects.create(
            project=self.project, name=name, host=host, storage_state={},
            last_refreshed_at=timezone.now(), is_default=is_default)

    def test_case_overrides_suite_and_default(self):
        case = self._case(auth_profile=self.case_profile)
        self.assertEqual(
            resolve_auth_profile(case=case, host=HOST, suite_profile=self.suite_profile),
            self.case_profile)

    def test_suite_overrides_default(self):
        case = self._case()
        self.assertEqual(
            resolve_auth_profile(case=case, host=HOST, suite_profile=self.suite_profile),
            self.suite_profile)

    def test_environment_default(self):
        case = self._case()
        self.assertEqual(resolve_auth_profile(case=case, host=HOST), self.default_profile)

    def test_anonymous_when_nothing_matches(self):
        case = self._case()
        self.assertIsNone(resolve_auth_profile(case=case, host=OTHER_HOST))
        # 无 case 时必须给 project 才查环境默认
        self.assertIsNone(resolve_auth_profile(case=None, host=HOST))

    def test_project_only_lookup(self):
        self.assertEqual(
            resolve_auth_profile(case=None, host=HOST, project=self.project),
            self.default_profile)

    def test_suite_profile_host_mismatch_falls_to_default(self):
        other_host_profile = self._profile('跨环境集级', host=OTHER_HOST)
        case = self._case()
        self.assertEqual(
            resolve_auth_profile(case=case, host=HOST, suite_profile=other_host_profile),
            self.default_profile)

    def test_case_profile_host_mismatch_falls_to_suite(self):
        other_host_profile = self._profile('跨环境用例级', host=OTHER_HOST)
        case = self._case(auth_profile=other_host_profile)
        self.assertEqual(
            resolve_auth_profile(case=case, host=HOST, suite_profile=self.suite_profile),
            self.suite_profile)


def _make_queue():
    """独立执行队列实例（不触碰全局单例），ensure_started 打桩防 worker 线程消费队列。"""
    queue = object.__new__(ExecutionQueue)
    queue._initialized = False
    queue.__init__()
    queue.max_concurrent = 2
    queue._startup_repaired = True
    queue._use_redis = lambda: False
    queue.ensure_started = lambda: None
    return queue


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class AuthProfileCmdTest(SuiteAggregateBase):
    """执行器 cmd：集级登录态参与解析（BR-4），最终 cmd 含/不含 --auth-profile-id。"""

    def setUp(self):
        super().setUp()
        self.queue = _make_queue()
        self._cmd_seq = 0

    def _profile(self, name, project=None, host=HOST, is_default=False):
        return AuthProfile.objects.create(
            project=project or self.project, name=name, host=host, storage_state={},
            last_refreshed_at=timezone.now(), is_default=is_default)

    def _cmd(self, suite_profile_id=None, case_profile=None, project=None):
        self._cmd_seq += 1
        case = UiTestCase.objects.create(
            project=project or self.project, name=f'cmd用例{self._cmd_seq}',
            created_by=self.user, auth_profile=case_profile)
        report = ExecutionService.create_run(case.id, HOST, created_by=self.user)
        task = {'run_id': report.id, 'case_id': case.id, 'host': HOST,
                'retry_count': 1, 'token': 't'}
        if suite_profile_id is not None:
            task['suite_auth_profile_id'] = suite_profile_id
        with patch(POPEN) as mock_popen:
            mock_popen.return_value.pid = 12345
            mock_popen.return_value.poll.return_value = None
            self.queue._execute_task(task)
        return mock_popen.call_args[0][0]

    def _profile_arg(self, cmd):
        self.assertIn('--auth-profile-id', cmd)
        return cmd[cmd.index('--auth-profile-id') + 1]

    def test_suite_profile_injected(self):
        suite_profile = self._profile('集级')
        cmd = self._cmd(suite_profile_id=suite_profile.id)
        self.assertEqual(self._profile_arg(cmd), str(suite_profile.id))

    def test_case_profile_wins_over_suite(self):
        suite_profile = self._profile('集级')
        case_profile = self._profile('用例级')
        cmd = self._cmd(suite_profile_id=suite_profile.id, case_profile=case_profile)
        self.assertEqual(self._profile_arg(cmd), str(case_profile.id))

    def test_environment_default_without_suite_profile(self):
        default_profile = self._profile('环境默认', is_default=True)
        cmd = self._cmd()
        self.assertEqual(self._profile_arg(cmd), str(default_profile.id))

    def test_suite_profile_host_mismatch_falls_to_default(self):
        default_profile = self._profile('环境默认', is_default=True)
        suite_profile = self._profile('跨环境集级', host=OTHER_HOST)
        cmd = self._cmd(suite_profile_id=suite_profile.id)
        self.assertEqual(self._profile_arg(cmd), str(default_profile.id))

    def test_foreign_project_suite_profile_ignored(self):
        foreign_project = Project.objects.create(name='外部项目', owner=self.user)
        foreign_profile = self._profile('外部档案', project=foreign_project)
        cmd = self._cmd(suite_profile_id=foreign_profile.id)
        self.assertNotIn('--auth-profile-id', cmd)

    def test_anonymous_without_any_profile(self):
        cmd = self._cmd()
        self.assertNotIn('--auth-profile-id', cmd)
