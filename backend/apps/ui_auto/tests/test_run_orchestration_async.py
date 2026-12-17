"""#39 编排异步化：run_case/run_batch 即建主用例 queued 报告并立即返回 run_id，
前置链编排移交后台线程（测试同步驱动 executor._run_orchestration，不起线程）；
前置失败 → 主报告 blocked 留痕；无前置用例维持同步派发快路径（零回归）。

编排等待/409 重试等口径单测见 test_reuse01.py（pre_case_runner 不变）。
"""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import executor

HOST = 'https://example.com'
RUNNER = 'apps.ui_auto.services.pre_case_runner'


class RunCaseAsyncAPITest(TestCase):
    """run_case：绑前置 → 立即 202 + queued 报告 + 编排入后台；冲突立即 409。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.pre = UiTestCase.objects.create(
            project=self.project, name='公共登录', created_by=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='本用例', pre_cases=[self.pre.id],
            created_by=self.user)
        self.url = f'/api/v1/ui/cases/{self.case.id}/run/'
        self.client.force_authenticate(user=self.user)

    @patch.object(executor, 'enqueue_orchestration')
    @patch.object(executor, 'enqueue')
    def test_pre_cases_case_returns_queued_immediately(self, mock_enqueue, mock_orch):
        """即建 queued 主报告立即返回 run_id；编排移交后台线程，请求线程不入队不跑前置"""
        response = self.client.post(self.url, {'host': HOST}, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data['message'], '任务已提交')
        run_id = response.data['data']['run_id']
        report = TestReport.objects.get(id=run_id)
        self.assertEqual(report.status, 'queued')
        self.assertEqual(report.case_id, self.case.id)
        self.assertEqual(report.host, HOST)
        mock_orch.assert_called_once_with(report.id, self.case.id, HOST,
                                          user_id=self.user.id, trigger_type='manual')
        mock_enqueue.assert_not_called()

    @patch.object(executor, 'enqueue_orchestration')
    def test_conflict_returns_409_before_orchestration(self, mock_orch):
        """已有活跃 run → 立即 409（不再等前置链跑完才撞冲突），不启动编排"""
        ExecutionService.create_run(self.case.id, HOST)
        response = self.client.post(self.url, {'host': HOST}, format='json')
        self.assertEqual(response.status_code, 409)
        mock_orch.assert_not_called()

    @patch.object(executor, 'enqueue_orchestration')
    @patch.object(executor, 'enqueue')
    def test_no_pre_cases_keeps_sync_dispatch(self, mock_enqueue, mock_orch):
        """零回归：无前置用例维持同步派发（铸 run 绑定 Token + enqueue）"""
        self.case.pre_cases = []
        self.case.save(update_fields=['pre_cases'])
        response = self.client.post(self.url, {'host': HOST}, format='json')
        self.assertEqual(response.status_code, 202)
        run_id = response.data['data']['run_id']
        mock_orch.assert_not_called()
        mock_enqueue.assert_called_once()
        args, kwargs = mock_enqueue.call_args
        self.assertEqual(args[0], run_id)
        self.assertEqual(args[1], self.case.id)
        self.assertEqual(args[2], HOST)
        self.assertTrue(kwargs.get('token'))
        # #53：快路径签发的 Token 绑定本 run 且为短有效期（任务超时+缓冲，默认 1h）
        token_row = ApiToken.objects.get(run_id=run_id, is_active=True)
        delta = token_row.expired_at - timezone.now()
        self.assertLessEqual(delta.total_seconds(), 61 * 60)


class RunBatchAsyncAPITest(TestCase):
    """run_batch：每个并发用例即建报告；绑前置的入后台编排，未绑的同步派发。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.pre = UiTestCase.objects.create(
            project=self.project, name='公共登录', created_by=self.user)
        self.c1 = UiTestCase.objects.create(
            project=self.project, name='C1', join_concurrency=True,
            pre_cases=[self.pre.id], created_by=self.user)
        self.c2 = UiTestCase.objects.create(
            project=self.project, name='C2', join_concurrency=True, created_by=self.user)
        self.url = f'/api/v1/ui/projects/{self.project.id}/run-batch/'
        self.client.force_authenticate(user=self.user)

    @patch.object(executor, 'enqueue_orchestration')
    @patch.object(executor, 'enqueue')
    def test_batch_mixed_orchestration_and_sync_dispatch(self, mock_enqueue, mock_orch):
        """C1（绑前置）入后台编排 + C2（无前置）同步派发；响应立即返回两条 run_id"""
        response = self.client.post(self.url, {'host': HOST}, format='json')
        self.assertEqual(response.status_code, 202)
        data = response.data['data']
        self.assertEqual(len(data['run_ids']), 2)
        self.assertEqual(data['failed'], [])
        for run_id in data['run_ids']:
            self.assertEqual(TestReport.objects.get(id=run_id).status, 'queued')
        mock_orch.assert_called_once()
        self.assertEqual(mock_orch.call_args[0][1], self.c1.id)
        mock_enqueue.assert_called_once()
        self.assertEqual(mock_enqueue.call_args[0][1], self.c2.id)

    @patch.object(executor, 'enqueue_orchestration')
    @patch.object(executor, 'enqueue')
    def test_batch_conflict_case_goes_failed_list(self, mock_enqueue, mock_orch):
        """部分用例已有活跃 run → 立即进 failed 列表，其余照常提交"""
        ExecutionService.create_run(self.c1.id, HOST)
        response = self.client.post(self.url, {'host': HOST}, format='json')
        self.assertEqual(response.status_code, 202)
        data = response.data['data']
        self.assertEqual(len(data['run_ids']), 1)
        self.assertEqual(len(data['failed']), 1)
        self.assertEqual(data['failed'][0]['case_id'], self.c1.id)
        mock_orch.assert_not_called()
        mock_enqueue.assert_called_once()
        self.assertEqual(mock_enqueue.call_args[0][1], self.c2.id)


class RunOrchestrationBodyTest(TestCase):
    """executor._run_orchestration 同步驱动：前置链全过派发放行 / 未过 blocked 留痕。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.pre1 = UiTestCase.objects.create(
            project=self.project, name='前置1', created_by=self.user)
        self.pre2 = UiTestCase.objects.create(
            project=self.project, name='前置2', created_by=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='本用例', created_by=self.user)

    def _finish_pre_on_enqueue(self, status):
        """enqueue 替身：前置 run 被调即置成指定终态（模拟执行器瞬时完成）；
        主 run 不翻动（断言「已派发」而非执行结果）。返回 (调用序列表, 替身)。"""
        calls = []

        def fake_enqueue(run_id, case_id, host, **kwargs):
            calls.append(case_id)
            if case_id != self.case.id:
                TestReport.objects.filter(id=run_id).update(
                    status=status, finished_at=timezone.now())

        return calls, fake_enqueue

    def _new_main_report(self, pre_ids):
        self.case.pre_cases = pre_ids
        self.case.save(update_fields=['pre_cases'])
        return ExecutionService.create_run(self.case.id, HOST, created_by=self.user)

    def test_pre_success_dispatches_main_and_writes_pre_runs(self):
        """前置全 success → 主 run 铸绑定 Token 入队（仍 queued 待 worker），pre_runs 落主报告"""
        report = self._new_main_report([self.pre1.id, self.pre2.id])
        calls, fake_enqueue = self._finish_pre_on_enqueue('success')
        with patch.object(executor, 'enqueue', side_effect=fake_enqueue), \
                patch(f'{RUNNER}.generate_token', return_value='pre-tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            executor._run_orchestration(report.id, self.case.id, HOST, user_id=self.user.id)

        self.assertEqual(calls, [self.pre1.id, self.pre2.id, self.case.id])
        report.refresh_from_db()
        self.assertEqual(report.status, 'queued')  # 已入队待执行，未被 blocked
        self.assertEqual(len(report.pre_runs), 2)
        self.assertEqual([e['case_id'] for e in report.pre_runs],
                         [self.pre1.id, self.pre2.id])
        self.assertEqual([e['name'] for e in report.pre_runs], ['前置1', '前置2'])
        self.assertTrue(all(e['status'] == 'success' for e in report.pre_runs))
        self.assertTrue(all(e['run_id'] for e in report.pre_runs))
        # #53：主 run 的执行临时 Token 绑定本 run（pre_case_runner 铸的前置 Token 已 mock）
        bound = ApiToken.objects.filter(run_id=report.id, is_active=True)
        self.assertEqual(bound.count(), 1)

    def test_pre_failed_blocks_main(self):
        """前置 failed → 主报告 blocked + 留痕含 error；后续前置与本用例不再入队"""
        report = self._new_main_report([self.pre1.id, self.pre2.id])
        calls, fake_enqueue = self._finish_pre_on_enqueue('failed')
        with patch.object(executor, 'enqueue', side_effect=fake_enqueue), \
                patch(f'{RUNNER}.generate_token', return_value='pre-tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            executor._run_orchestration(report.id, self.case.id, HOST, user_id=self.user.id)

        self.assertEqual(calls, [self.pre1.id])  # pre2 与本用例未执行
        report.refresh_from_db()
        self.assertEqual(report.status, 'blocked')
        self.assertIsNotNone(report.finished_at)
        self.assertEqual(len(report.pre_runs), 1)
        entry = report.pre_runs[0]
        self.assertEqual(entry['case_id'], self.pre1.id)
        self.assertEqual(entry['name'], '前置1')
        self.assertEqual(entry['status'], 'failed')
        self.assertTrue(entry['error'])
        # 前置未过：未给主 run 铸 Token
        self.assertFalse(ApiToken.objects.filter(run_id=report.id).exists())

    def test_pre_missing_blocks_main(self):
        """前置用例不存在/已删除 → 主报告 blocked「前置用例不存在或已删除」，不入队"""
        report = self._new_main_report([99999])
        with patch.object(executor, 'enqueue') as mock_enqueue:
            executor._run_orchestration(report.id, self.case.id, HOST, user_id=self.user.id)
        mock_enqueue.assert_not_called()
        report.refresh_from_db()
        self.assertEqual(report.status, 'blocked')
        self.assertEqual(report.pre_runs[0]['case_id'], 99999)
        self.assertIn('不存在', report.pre_runs[0]['error'])

    def test_pre_conflict_exhausted_blocks_main(self):
        """前置 create_run 持续 409 → 重试耗尽，主报告 blocked「前置执行冲突超时」"""
        report = self._new_main_report([self.pre1.id])
        with patch(f'{RUNNER}.ExecutionService.create_run',
                   side_effect=ValidationError('该用例已有正在执行的任务，请勿重复触发')), \
                patch.object(executor, 'enqueue') as mock_enqueue, \
                patch(f'{RUNNER}.PRE_CONFLICT_RETRY_INTERVAL', 0), \
                patch(f'{RUNNER}.PRE_CONFLICT_RETRY_LIMIT', 0):
            executor._run_orchestration(report.id, self.case.id, HOST, user_id=self.user.id)
        mock_enqueue.assert_not_called()
        report.refresh_from_db()
        self.assertEqual(report.status, 'blocked')
        self.assertIn('前置执行冲突超时', report.pre_runs[0]['error'])

    def test_orchestration_exception_marks_failed(self):
        """编排线程体异常兜底：主报告置 failed（不留 queued 悬案等 30 分钟看门狗）"""
        report = self._new_main_report([self.pre1.id])
        with patch(f'{RUNNER}._execute_pre_case', side_effect=Exception('boom')), \
                patch.object(executor, 'enqueue'):
            executor._run_orchestration(report.id, self.case.id, HOST, user_id=self.user.id)
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')

    def test_non_queued_report_skipped(self):
        """防御：主报告已非 queued（并发收敛）时编排直接跳过，不入队"""
        report = self._new_main_report([self.pre1.id])
        ExecutionService.transition_status(report.id, 'failed')
        with patch.object(executor, 'enqueue') as mock_enqueue:
            executor._run_orchestration(report.id, self.case.id, HOST, user_id=self.user.id)
        mock_enqueue.assert_not_called()
