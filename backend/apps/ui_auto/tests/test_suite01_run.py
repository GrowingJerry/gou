"""US-SUITE-01 集运行测试：报告生成/轮次递增/环境定值/派发分支/409 守卫回归。

覆盖 A-6：一条成员用例一条 TestReport 且 suite_run_id 正确；run_no 集内自增；
同集连续两次运行均成功（allow_duplicate 绕开「同用例执行中」守卫，AC 边界 2）；
环境优先级（Suite.environment 覆盖请求 host > 请求 host）；非法/缺失环境 400；
空集 400；临时成员不入队；有前置链走 enqueue_orchestration（透传集级登录态），
无前置直投 enqueue；run_batch/run_case 的 409 守卫保持（回归）。
executor.enqueue / enqueue_orchestration 全程 mock，不连接真实 Redis、不拉起进程。
"""
import shutil
import tempfile
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import IntegrityError
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import AuthProfile, SuiteCase, SuiteRun, TestReport, TestSuite
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services import suite_service
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import ExecutionQueue
from apps.ui_auto.services.suite_service import SuiteRunConflict

HOST = 'https://example.com'
OTHER_HOST = 'https://other.example.com'
ENQUEUE = 'apps.ui_auto.services.execution_queue.executor.enqueue'
ORCHESTRATE = 'apps.ui_auto.services.execution_queue.executor.enqueue_orchestration'

_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_suite01_run_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class SuiteRunBase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='suite_run', password='12345')
        self.project = Project.objects.create(name='运行项目', owner=self.user)
        self.client.force_authenticate(user=self.user)
        self.suite = TestSuite.objects.create(
            project=self.project, name='运行集', created_by=self.user)

    def _case(self, name='用例', **kwargs):
        return UiTestCase.objects.create(
            project=self.project, name=name, created_by=self.user, **kwargs)

    def _add(self, *cases, suite=None):
        for case in cases:
            SuiteCase.objects.create(suite=suite or self.suite, case=case)

    def _auth_profile(self, name='集登录态', host=HOST):
        return AuthProfile.objects.create(
            project=self.project, name=name, host=host, storage_state={},
            last_refreshed_at=self.suite.created_at)

    def _run_url(self, suite=None):
        return f'/api/v1/ui/suites/{(suite or self.suite).id}/run/'

    def _post_run(self, body=None, suite=None):
        return self.client.post(
            self._run_url(suite), {'host': HOST} if body is None else body, format='json')


class SuiteRunCreateApiTest(SuiteRunBase):
    """运行创建：报告落库、轮次自增、响应口径。"""

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_run_creates_reports_linked_to_suite_run(self, mock_enqueue, mock_orchestrate):
        case1 = self._case('用例一')
        case2 = self._case('用例二')
        self._add(case1, case2)

        response = self._post_run()

        self.assertEqual(response.status_code, 202)
        data = response.data['data']
        suite_run = SuiteRun.objects.get(id=data['suite_run_id'])
        reports = list(TestReport.objects.filter(suite_run=suite_run).order_by('id'))
        self.assertEqual([r.id for r in reports], data['run_ids'])
        self.assertEqual(data['run_no'], 1)
        self.assertEqual(data['total'], 2)
        self.assertEqual(len(data['run_ids']), 2)
        for report in reports:
            self.assertEqual(report.status, 'queued')
            self.assertEqual(report.trigger_type, 'batch')
            self.assertEqual(report.host, HOST)
            self.assertEqual(report.created_by_id, self.user.id)
        self.assertEqual(suite_run.total, 2)
        self.assertEqual(suite_run.status, 'running')
        self.assertEqual(suite_run.run_no, 1)
        self.assertIsNotNone(suite_run.started_at)
        self.assertEqual(suite_run.created_by_id, self.user.id)
        self.assertEqual(mock_enqueue.call_count, 2)
        self.assertEqual(mock_orchestrate.call_count, 0)
        # 直投参数：报告/用例/host 位置参数 + 既有重试/视口/登录态透传
        first_call = mock_enqueue.call_args_list[0]
        self.assertEqual(first_call.args, (reports[0].id, case1.id, HOST))
        self.assertEqual(first_call.kwargs['retry_count'], case1.retry_counts)
        self.assertIsNone(first_call.kwargs['viewport'])
        self.assertFalse(first_call.kwargs['ignore_https_errors'])
        self.assertIsNone(first_call.kwargs['suite_auth_profile_id'])

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_run_twice_increments_run_no_without_409(self, mock_enqueue, mock_orchestrate):
        """同集两次运行：run_no 1→2，两次都 202（不被「同用例执行中」守卫挡）。"""
        case = self._case()
        self._add(case)

        first = self._post_run()
        second = self._post_run()

        self.assertEqual(first.status_code, 202)
        self.assertEqual(second.status_code, 202)
        self.assertEqual(first.data['data']['run_no'], 1)
        self.assertEqual(second.data['data']['run_no'], 2)
        suite_runs = list(SuiteRun.objects.filter(suite=self.suite).order_by('run_no'))
        self.assertEqual([r.run_no for r in suite_runs], [1, 2])
        self.assertEqual(len(set(first.data['data']['run_ids']) &
                             set(second.data['data']['run_ids'])), 0)
        # 第一轮报告仍 queued 时第二轮已入队：同用例并发放行（AC 边界 2）
        self.assertEqual(TestReport.objects.filter(case=case, status='queued').count(), 2)
        self.assertEqual(mock_enqueue.call_count, 2)

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_run_bypasses_active_run_guard(self, mock_enqueue, mock_orchestrate):
        """已存在单跑排队记录时集运行仍放行（allow_duplicate=True）。"""
        case = self._case()
        self._add(case)
        manual = ExecutionService.create_run(case.id, HOST, created_by=self.user)

        response = self._post_run()

        self.assertEqual(response.status_code, 202)
        active = TestReport.objects.filter(case=case, status='queued')
        self.assertEqual(active.count(), 2)
        self.assertIn(manual.id, active.values_list('id', flat=True))


class SuiteRunEnvironmentApiTest(SuiteRunBase):
    """BR-3 环境定值：Suite.environment 覆盖请求 host；非法/缺失 400。"""

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_suite_environment_overrides_request_host(self, mock_enqueue, mock_orchestrate):
        self.suite.environment = OTHER_HOST
        self.suite.save(update_fields=['environment', 'updated_at'])
        case = self._case()
        self._add(case)

        response = self._post_run({'host': HOST})

        self.assertEqual(response.status_code, 202)
        report = TestReport.objects.get(id=response.data['data']['run_ids'][0])
        self.assertEqual(report.host, OTHER_HOST)
        self.assertEqual(mock_enqueue.call_args.args[2], OTHER_HOST)

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_request_host_used_when_suite_environment_empty(self, mock_enqueue, mock_orchestrate):
        self._add(self._case())

        response = self._post_run({'host': OTHER_HOST})

        self.assertEqual(response.status_code, 202)
        report = TestReport.objects.get(id=response.data['data']['run_ids'][0])
        self.assertEqual(report.host, OTHER_HOST)

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_missing_environment_400(self, mock_enqueue, mock_orchestrate):
        self._add(self._case())

        response = self._post_run({})

        self.assertEqual(response.status_code, 400)
        self.assertIn('缺少执行环境', response.data['message'])
        self.assertEqual(SuiteRun.objects.count(), 0)
        self.assertEqual(TestReport.objects.count(), 0)
        mock_enqueue.assert_not_called()
        mock_orchestrate.assert_not_called()

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_invalid_environment_400(self, mock_enqueue, mock_orchestrate):
        self.suite.environment = 'ftp://example.com'
        self.suite.save(update_fields=['environment', 'updated_at'])
        self._add(self._case())

        response = self._post_run()
        self.assertEqual(response.status_code, 400)
        self.assertIn('环境地址格式不正确', response.data['message'])

        self.suite.environment = ''
        self.suite.save(update_fields=['environment', 'updated_at'])
        response = self._post_run({'host': 'example.com'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('环境地址格式不正确', response.data['message'])

        # 非字符串 host（JSON 数字）同样按 400 收口，不 500
        response = self._post_run({'host': 123})
        self.assertEqual(response.status_code, 400)
        self.assertIn('环境地址格式不正确', response.data['message'])

        self.assertEqual(SuiteRun.objects.count(), 0)
        mock_enqueue.assert_not_called()

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_empty_suite_400(self, mock_enqueue, mock_orchestrate):
        response = self._post_run()

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '请先添加用例')
        self.assertEqual(SuiteRun.objects.count(), 0)
        mock_enqueue.assert_not_called()

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_temp_member_excluded(self, mock_enqueue, mock_orchestrate):
        """试跑临时用例即使混入成员表也不发起运行；正式成员照常。"""
        normal = self._case('正式用例')
        temp = self._case('_dryrun_s1', is_temp=True)
        self._add(normal, temp)

        response = self._post_run()

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data['data']['total'], 1)
        reports = TestReport.objects.filter(suite_run_id=response.data['data']['suite_run_id'])
        self.assertEqual([r.case_id for r in reports], [normal.id])
        self.assertEqual(mock_enqueue.call_count, 1)

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_only_temp_members_is_empty_400(self, mock_enqueue, mock_orchestrate):
        temp = self._case('_dryrun_s1', is_temp=True)
        self._add(temp)

        response = self._post_run()

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '请先添加用例')
        self.assertEqual(SuiteRun.objects.count(), 0)


class SuiteRunDispatchApiTest(SuiteRunBase):
    """派发分支：有前置链走编排（带 allow_duplicate/集级登录态），无前置直投。"""

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_pre_cases_use_orchestration(self, mock_enqueue, mock_orchestrate):
        pre = self._case('前置用例')
        case = self._case('主用例', pre_cases=[pre.id])
        self._add(case)

        response = self._post_run()

        self.assertEqual(response.status_code, 202)
        report_id = response.data['data']['run_ids'][0]
        mock_enqueue.assert_not_called()
        mock_orchestrate.assert_called_once()
        call = mock_orchestrate.call_args
        self.assertEqual(call.args, (report_id, case.id, HOST))
        self.assertEqual(call.kwargs['user_id'], self.user.id)
        self.assertEqual(call.kwargs['trigger_type'], 'batch')
        self.assertEqual(call.kwargs['allow_duplicate'], True)
        self.assertIsNone(call.kwargs['suite_auth_profile_id'])

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_mixed_members_dispatch_by_branch(self, mock_enqueue, mock_orchestrate):
        pre = self._case('前置用例')
        chained = self._case('带前置用例', pre_cases=[pre.id])
        direct = self._case('直投用例')
        self._add(chained, direct)

        response = self._post_run()

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data['data']['total'], 2)
        self.assertEqual(mock_orchestrate.call_count, 1)
        self.assertEqual(mock_enqueue.call_count, 1)
        self.assertEqual(mock_orchestrate.call_args.args[1], chained.id)
        self.assertEqual(mock_enqueue.call_args.args[1], direct.id)

    @patch(ORCHESTRATE)
    @patch(ENQUEUE)
    def test_suite_auth_profile_passed_to_both_branches(self, mock_enqueue, mock_orchestrate):
        """BR-4：集级登录态经两个派发点透传（解析链在实际执行器内判定）。"""
        profile = self._auth_profile()
        self.suite.auth_profile = profile
        self.suite.save(update_fields=['auth_profile', 'updated_at'])
        pre = self._case('前置用例')
        chained = self._case('带前置用例', pre_cases=[pre.id])
        direct = self._case('直投用例')
        self._add(chained, direct)

        response = self._post_run()

        self.assertEqual(response.status_code, 202)
        self.assertEqual(mock_enqueue.call_args.kwargs['suite_auth_profile_id'], profile.id)
        self.assertEqual(
            mock_orchestrate.call_args.kwargs['suite_auth_profile_id'], profile.id)


class ExistingRunGuardRegressionTest(SuiteRunBase):
    """回归：集运行放行并发不得放宽既有单跑/批量的 409 守卫。"""

    @patch(ENQUEUE)
    def test_run_batch_keeps_409_guard(self, mock_enqueue):
        case = self._case('并发用例', join_concurrency=True)
        ExecutionService.create_run(case.id, HOST, created_by=self.user)

        response = self.client.post(
            f'/api/v1/ui/projects/{self.project.id}/run-batch/', {'host': HOST},
            format='json')

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data['data']['run_ids'], [])
        failed = response.data['data']['failed']
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]['case_id'], case.id)
        self.assertIn('该用例已有正在执行的任务，请勿重复触发', failed[0]['reason'])
        self.assertEqual(TestReport.objects.filter(case=case).count(), 1)
        mock_enqueue.assert_not_called()

    @patch(ENQUEUE)
    def test_run_case_keeps_409_guard(self, mock_enqueue):
        case = self._case()
        ExecutionService.create_run(case.id, HOST, created_by=self.user)

        response = self.client.post(f'/api/v1/ui/cases/{case.id}/run/', {'host': HOST},
                                    format='json')

        self.assertEqual(response.status_code, 409)
        self.assertEqual(TestReport.objects.filter(case=case).count(), 1)
        mock_enqueue.assert_not_called()


class SuiteDispatchOrderTest(TransactionTestCase):
    """回归：派发必须在事务提交后。

    集运行最初在 atomic 内 create_run + enqueue，Redis 队列不感知事务，worker 抢到任务时
    DB 不可见 → 「任务状态异常，跳过执行」，只能等 processing 恢复重投（实测拖延 2 分钟）。
    """

    def setUp(self):
        self.user = User.objects.create_user(username='suite_order', password='12345')
        self.project = Project.objects.create(name='派发项目', owner=self.user)
        self.suite = TestSuite.objects.create(
            project=self.project, name='派发集', created_by=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='派发用例', created_by=self.user)
        SuiteCase.objects.create(suite=self.suite, case=self.case)

    def test_dispatch_runs_after_commit(self):
        from django.db import connection

        from apps.ui_auto.services import suite_service

        observed = []

        def probe(case, report, host, user, profile_id):
            observed.append({
                'in_atomic': connection.in_atomic_block,
                'status': TestReport.objects.filter(id=report.id)
                          .values_list('status', flat=True).first(),
            })

        with patch.object(suite_service, '_dispatch', side_effect=probe):
            suite_run, run_ids = suite_service.start_suite_run(
                self.suite, user=self.user, host=HOST)

        self.assertEqual(len(observed), 1)
        self.assertFalse(observed[0]['in_atomic'])
        # 派发时报告已提交且为 queued（worker 能读到）
        self.assertEqual(observed[0]['status'], 'queued')
        self.assertEqual(len(run_ids), 1)
        suite_run.refresh_from_db()
        self.assertEqual(suite_run.status, 'running')


class SuiteRecoveryParamsTest(SuiteRunBase):
    """回归：DB 补队必须带回集级登录态与用例级参数（否则重启后 BR-4 静默降级）。"""

    def test_recover_queued_restores_suite_profile_and_case_params(self):
        profile = self._auth_profile(host=HOST)
        self.suite.auth_profile = profile
        self.suite.save(update_fields=['auth_profile'])
        case = self._case(viewport={'width': 800, 'height': 600}, retry_counts=3)
        self.project.ignore_https_errors = True
        self.project.save(update_fields=['ignore_https_errors'])
        self._add(case)
        suite_run = SuiteRun.objects.create(
            suite=self.suite, run_no=1, total=1, status='running',
            started_at=timezone.now())
        report = ExecutionService.create_run(
            case.id, HOST, created_by=self.user, trigger_type='batch',
            allow_duplicate=True, suite_run=suite_run)

        queue = ExecutionQueue()
        with patch.object(queue, '_memory_run_ids', return_value=set()), \
                patch.object(queue, 'enqueue') as enqueue:
            queue._recover_queued_tasks()

        call = enqueue.call_args
        self.assertEqual(call.args[0], report.id)
        self.assertEqual(call.kwargs['suite_auth_profile_id'], profile.id)
        self.assertEqual(call.kwargs['viewport'], {'width': 800, 'height': 600})
        self.assertEqual(call.kwargs['retry_count'], 3)
        self.assertTrue(call.kwargs['ignore_https_errors'])


class SuiteRunNoRetryTest(SuiteRunBase):
    """BR-6 并发兜底：run_no 唯一约束冲突可重试，不落 500。"""

    @patch('apps.ui_auto.services.suite_service._dispatch')
    def test_integrity_error_retried(self, mock_dispatch):
        case = self._case()
        self._add(case)
        real_create = SuiteRun.objects.create
        state = {'calls': 0}

        def flaky(**kwargs):
            state['calls'] += 1
            if state['calls'] == 1:
                raise IntegrityError('duplicate run_no')
            return real_create(**kwargs)

        with patch.object(SuiteRun.objects, 'create', side_effect=flaky):
            suite_run, run_ids = suite_service.start_suite_run(
                self.suite, user=self.user, host=HOST)

        self.assertEqual(state['calls'], 2)
        self.assertEqual(suite_run.run_no, 1)
        self.assertEqual(len(run_ids), 1)

    @patch('apps.ui_auto.services.suite_service._dispatch')
    def test_conflict_exhausted_raises(self, mock_dispatch):
        case = self._case()
        self._add(case)

        with patch.object(SuiteRun.objects, 'create',
                          side_effect=IntegrityError('duplicate run_no')):
            with self.assertRaises(SuiteRunConflict):
                suite_service.start_suite_run(self.suite, user=self.user, host=HOST)
