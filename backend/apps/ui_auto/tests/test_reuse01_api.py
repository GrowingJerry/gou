"""US-REUSE-01 前置用例绑定——端点 + 报告呈现 API 测试。

覆盖：用例 PATCH pre_cases 校验族（同项目/非自身/一层）、DELETE 引用检测与 force 解绑、
四入口（run_case/run_batch/dry_run/monitor_task）接编排、run_case 真实全链（内联同步驱动
后台编排：前置成功带 pre_runs / 前置失败本用例 blocked）、报告序列化 pre_runs 呈现、
非项目成员 403。
编排单测（轮询/409 重试/blocked 落库口径）见 test_reuse01.py；
#39 异步化请求口径（即建 queued 立即返回/冲突即 409/无前置同步快路径）
见 test_run_orchestration_async.py。
"""
import shutil
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import ProjectConfig, RecordSession, RecordStep
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.scheduler import monitor_task
from apps.ui_auto.services.execution_queue import executor

HOST = 'https://example.com'
RUNNER = 'apps.ui_auto.services.pre_case_runner'


class PreCaseBindAPITest(TestCase):
    """用例 PATCH pre_cases 绑定 + 校验族。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='本用例', created_by=self.user)
        self.p1 = UiTestCase.objects.create(project=self.project, name='公共登录', created_by=self.user)
        self.p2 = UiTestCase.objects.create(project=self.project, name='造数据', created_by=self.user)
        self.url = f'/api/v1/ui/cases/{self.case.id}/'
        self.client.force_authenticate(user=self.user)

    def test_patch_pre_cases_saved(self):
        """正常绑定：保存成功且按 id 顺序回显 pre_case_names；重复 id 去重保序"""
        response = self.client.patch(self.url, {
            'pre_cases': [self.p1.id, self.p2.id, self.p1.id]}, format='json')
        self.assertEqual(response.status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.pre_cases, [self.p1.id, self.p2.id])
        self.assertEqual(response.data['data']['pre_cases'], [self.p1.id, self.p2.id])
        self.assertEqual(response.data['data']['pre_case_names'], ['公共登录', '造数据'])

    def test_patch_pre_cases_clear(self):
        """置空列表解除绑定"""
        self.case.pre_cases = [self.p1.id]
        self.case.save(update_fields=['pre_cases'])
        response = self.client.patch(self.url, {'pre_cases': []}, format='json')
        self.assertEqual(response.status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.pre_cases, [])

    def test_patch_pre_cases_other_project_400(self):
        """前置 id 不属于本项目（他项目用例 / 不存在 id / 试跑临时用例）→ 400"""
        other_project = Project.objects.create(name='P2', owner=self.user)
        outsider = UiTestCase.objects.create(project=other_project, name='外部用例', created_by=self.user)
        temp_case = UiTestCase.objects.create(
            project=self.project, name='_dryrun_s1', is_temp=True, created_by=self.user)
        for bad_ids in ([outsider.id], [99999], [temp_case.id], 'not-a-list'):
            response = self.client.patch(self.url, {'pre_cases': bad_ids}, format='json')
            self.assertEqual(response.status_code, 400, f'{bad_ids!r} 应返回 400')
        self.case.refresh_from_db()
        self.assertEqual(self.case.pre_cases, [])

    def test_patch_pre_cases_self_400(self):
        """前置包含自身 → 400"""
        response = self.client.patch(self.url, {'pre_cases': [self.p1.id, self.case.id]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('自身', response.data['message'])

    def test_patch_pre_cases_one_layer_400(self):
        """任一前置自身已绑定前置 → 400「仅支持一层」（BR-3 无环）"""
        self.p1.pre_cases = [self.p2.id]
        self.p1.save(update_fields=['pre_cases'])
        response = self.client.patch(self.url, {'pre_cases': [self.p1.id]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('一层', response.data['message'])
        self.case.refresh_from_db()
        self.assertEqual(self.case.pre_cases, [])

    def test_patch_pre_cases_non_member_403(self):
        """非项目成员绑定前置 → 403"""
        other = User.objects.create_user(username='other', password='12345')
        self.client.force_authenticate(user=other)
        response = self.client.patch(self.url, {'pre_cases': [self.p1.id]}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_create_with_pre_cases(self):
        """新建即绑定前置（前端创建对话框同 payload）：合法保存；非法 id 走同一校验族 400"""
        url = f'/api/v1/ui/projects/{self.project.id}/cases/'
        response = self.client.post(url, {
            'name': '新用例', 'pre_cases': [self.p1.id, self.p2.id]}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['pre_cases'], [self.p1.id, self.p2.id])
        new_case = UiTestCase.objects.get(id=response.data['data']['id'])
        self.assertEqual(new_case.pre_cases, [self.p1.id, self.p2.id])
        # 非法：前置自身已绑前置 → 400 一层约束
        self.p1.pre_cases = [self.p2.id]
        self.p1.save(update_fields=['pre_cases'])
        response = self.client.post(url, {'name': '非法用例', 'pre_cases': [self.p1.id]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('一层', response.data['message'])


class PreCaseDeleteAPITest(TestCase):
    """用例 DELETE 引用检测 + force 解绑。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.pre = UiTestCase.objects.create(project=self.project, name='公共登录', created_by=self.user)
        self.c1 = UiTestCase.objects.create(
            project=self.project, name='引用方1', pre_cases=[self.pre.id], created_by=self.user)
        self.c2 = UiTestCase.objects.create(
            project=self.project, name='引用方2', pre_cases=[self.pre.id], created_by=self.user)
        self.url = f'/api/v1/ui/cases/{self.pre.id}/'
        self.client.force_authenticate(user=self.user)

    def test_delete_referenced_400_bound_count(self):
        """被引用中删除 → 400 含 bound_count，且用例未删"""
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['data']['bound_count'], 2)
        self.assertIn('2 个用例', response.data['message'])
        self.assertTrue(UiTestCase.objects.filter(id=self.pre.id).exists())

    def test_delete_referenced_400_bound_cases_names(self):
        """#85 收窄：400 响应 data 含受影响用例名单（id+name），bound_count 兼容不变"""
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 400)
        data = response.data['data']
        self.assertEqual(data['bound_count'], 2)
        names = sorted(c['name'] for c in data['bound_cases'])
        self.assertEqual(names, ['引用方1', '引用方2'])
        ids = sorted(c['id'] for c in data['bound_cases'])
        self.assertEqual(ids, sorted([self.c1.id, self.c2.id]))

    def test_delete_referenced_bound_cases_over_five(self):
        """#85：绑定方 6 个时名单完整返回（前端折叠展示由 spec 负责，后端全量给）"""
        for i in range(3, 7):
            UiTestCase.objects.create(
                project=self.project, name=f'引用方{i}', pre_cases=[self.pre.id], created_by=self.user)
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['data']['bound_count'], 6)
        self.assertEqual(len(response.data['data']['bound_cases']), 6)

    def test_delete_force_unbinds_referrers(self):
        """force=1 → 删除成功，全部引用方 pre_cases 同步摘除并置软失效标记（#126）"""
        response = self.client.delete(f'{self.url}?force=1')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(UiTestCase.objects.filter(id=self.pre.id).exists())
        self.c1.refresh_from_db()
        self.c2.refresh_from_db()
        self.assertEqual(self.c1.pre_cases, [])
        self.assertEqual(self.c2.pre_cases, [])
        self.assertTrue(self.c1.pre_case_stale)
        self.assertTrue(self.c2.pre_case_stale)

    def test_patch_pre_cases_clears_stale(self):
        """#126：编辑保存 pre_cases（重绑/解绑）即清软失效标记"""
        self.c1.pre_case_stale = True
        self.c1.save(update_fields=['pre_case_stale'])
        response = self.client.patch(
            f'/api/v1/ui/cases/{self.c1.id}/', {'pre_cases': [self.pre.id]}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.c1.refresh_from_db()
        self.assertFalse(self.c1.pre_case_stale)

    def test_ack_pre_stale_clears(self):
        """#126：编辑对话框打开前置绑定区 → ack 清标（幂等）"""
        self.c1.pre_case_stale = True
        self.c1.save(update_fields=['pre_case_stale'])
        url = f'/api/v1/ui/cases/{self.c1.id}/ack-pre-stale/'
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200, response.data)
        self.c1.refresh_from_db()
        self.assertFalse(self.c1.pre_case_stale)
        self.assertEqual(self.client.post(url).status_code, 200)

    def test_ack_pre_stale_non_member_403(self):
        other = User.objects.create_user(username='other2', password='12345')
        self.client.force_authenticate(user=other)
        response = self.client.post(f'/api/v1/ui/cases/{self.c1.id}/ack-pre-stale/')
        self.assertEqual(response.status_code, 403)

    def test_serializer_exposes_pre_case_stale(self):
        self.c1.pre_case_stale = True
        self.c1.save(update_fields=['pre_case_stale'])
        response = self.client.get(f'/api/v1/ui/cases/{self.c1.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['data']['pre_case_stale'])

    def test_delete_unreferenced_no_force_needed(self):
        """无人引用时普通删除照旧（零回归）"""
        response = self.client.delete(f'/api/v1/ui/cases/{self.c1.id}/')
        # c1 引用了 self.pre，但无人引用 c1 自身 → 直接成功
        self.assertEqual(response.status_code, 200)
        self.assertFalse(UiTestCase.objects.filter(id=self.c1.id).exists())
        # self.pre 的引用方少了一个，但其自身不受影响
        self.assertTrue(UiTestCase.objects.filter(id=self.pre.id).exists())

    def test_delete_non_member_403(self):
        """非项目成员删除（含 force）→ 403"""
        other = User.objects.create_user(username='other', password='12345')
        self.client.force_authenticate(user=other)
        self.assertEqual(self.client.delete(self.url).status_code, 403)
        self.assertEqual(self.client.delete(f'{self.url}?force=1').status_code, 403)
        self.assertTrue(UiTestCase.objects.filter(id=self.pre.id).exists())


class RunCaseOrchestrationTest(TestCase):
    """run_case 接编排（#39 异步口径）：绑前置即建 queued 主报告立即返回，
    编排移交后台线程；全链用例内联同步驱动 _run_orchestration（同事务可见，不起线程）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.pre = UiTestCase.objects.create(project=self.project, name='公共登录', created_by=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='本用例', created_by=self.user)
        self.url = f'/api/v1/ui/cases/{self.case.id}/run/'
        self.client.force_authenticate(user=self.user)

    @patch.object(executor, 'enqueue')
    def test_run_case_clears_stale_flag(self, mock_enqueue):
        """#126：单次执行确认即知情——run_case 成功后清软失效标记"""
        self.case.pre_case_stale = True
        self.case.save(update_fields=['pre_case_stale'])
        response = self.client.post(self.url, {'host': HOST}, format='json')
        self.assertEqual(response.status_code, 202, response.data)
        self.case.refresh_from_db()
        self.assertFalse(self.case.pre_case_stale)

    @patch.object(executor, 'enqueue_orchestration')
    @patch.object(executor, 'enqueue')
    def test_run_case_calls_orchestration(self, mock_enqueue, mock_orch):
        """绑前置 → 202「任务已提交」+ queued 主报告（trigger_type='manual'），
        编排移交后台线程（同来源打标透传），请求线程不入队"""
        self.case.pre_cases = [self.pre.id]
        self.case.save(update_fields=['pre_cases'])
        response = self.client.post(self.url, {'host': HOST}, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data['message'], '任务已提交')
        report = TestReport.objects.get(id=response.data['data']['run_id'])
        self.assertEqual(report.status, 'queued')
        self.assertEqual(report.case_id, self.case.id)
        self.assertEqual(report.trigger_type, 'manual')
        mock_orch.assert_called_once_with(report.id, self.case.id, HOST,
                                          user_id=self.user.id, trigger_type='manual')
        mock_enqueue.assert_not_called()

    def test_run_case_non_member_403(self):
        """非项目成员触发 → 403"""
        other = User.objects.create_user(username='other', password='12345')
        self.client.force_authenticate(user=other)
        response = self.client.post(self.url, {'host': HOST}, format='json')
        self.assertEqual(response.status_code, 403)

    def _enqueue_finishing(self, status):
        """enqueue 替身：被调即把该 run 置成指定终态（模拟执行器瞬时完成）。"""
        def fake_enqueue(run_id, case_id, host, **kwargs):
            TestReport.objects.filter(id=run_id).update(status=status, finished_at=timezone.now())
        return fake_enqueue

    def test_run_case_full_chain_pre_success(self):
        """真实全链：前置 success → 202「任务已提交」，主 run 落 pre_runs 留痕且已入队"""
        self.case.pre_cases = [self.pre.id]
        self.case.save(update_fields=['pre_cases'])
        with patch.object(executor, 'enqueue_orchestration',
                          side_effect=lambda *a, **kw: executor._run_orchestration(*a, **kw)), \
                patch.object(executor, 'enqueue',
                             side_effect=self._enqueue_finishing('success')) as mock_enqueue, \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            response = self.client.post(self.url, {'host': HOST}, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data['message'], '任务已提交')
        report = TestReport.objects.get(id=response.data['data']['run_id'])
        self.assertEqual(report.case_id, self.case.id)
        self.assertEqual(len(report.pre_runs), 1)
        entry = report.pre_runs[0]
        self.assertEqual(entry['case_id'], self.pre.id)
        self.assertEqual(entry['name'], '公共登录')
        self.assertEqual(entry['status'], 'success')
        self.assertTrue(entry['run_id'])
        self.assertEqual(mock_enqueue.call_count, 2)  # 前置 + 本用例

    def test_run_case_full_chain_pre_failed_blocked(self):
        """真实全链：前置 failed → 主报告 blocked 留痕且本用例未入队；
        报告详情接口呈现 pre_runs（TestReportSerializer）"""
        self.case.pre_cases = [self.pre.id]
        self.case.save(update_fields=['pre_cases'])
        with patch.object(executor, 'enqueue_orchestration',
                          side_effect=lambda *a, **kw: executor._run_orchestration(*a, **kw)), \
                patch.object(executor, 'enqueue',
                             side_effect=self._enqueue_finishing('failed')) as mock_enqueue, \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            response = self.client.post(self.url, {'host': HOST}, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data['message'], '任务已提交')
        self.assertEqual(mock_enqueue.call_count, 1)  # 仅前置入队，本用例未执行
        report = TestReport.objects.get(id=response.data['data']['run_id'])
        self.assertEqual(report.status, 'blocked')
        self.assertEqual(report.case_id, self.case.id)
        self.assertEqual(len(report.pre_runs), 1)
        self.assertEqual(report.pre_runs[0]['status'], 'failed')
        self.assertTrue(report.pre_runs[0]['error'])
        # 报告详情呈现 pre_runs
        detail = self.client.get(f'/api/v1/ui/reports/{report.id}/')
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.data['data']['status'], 'blocked')
        self.assertEqual(len(detail.data['data']['pre_runs']), 1)
        self.assertEqual(detail.data['data']['pre_runs'][0]['case_id'], self.pre.id)


class RunBatchOrchestrationTest(TestCase):
    """run_batch 接编排（#39 异步口径）：绑前置的并发用例各自即建报告并入后台编排。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.pre = UiTestCase.objects.create(project=self.project, name='公共登录', created_by=self.user)
        self.c1 = UiTestCase.objects.create(
            project=self.project, name='C1', join_concurrency=True,
            pre_cases=[self.pre.id], created_by=self.user)
        self.c2 = UiTestCase.objects.create(
            project=self.project, name='C2', join_concurrency=True,
            pre_cases=[self.pre.id], created_by=self.user)
        self.url = f'/api/v1/ui/projects/{self.project.id}/run-batch/'
        self.client.force_authenticate(user=self.user)

    @patch.object(executor, 'enqueue_orchestration')
    def test_run_batch_calls_orchestration_per_case(self, mock_orch):
        """每个绑前置的并发用例各入一次后台编排；即建 queued 报告（trigger_type='batch'），
        run_id 汇总进 run_ids，编排透传同来源打标"""
        response = self.client.post(self.url, {'host': HOST}, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data['data']['failed'], [])
        run_ids = response.data['data']['run_ids']
        self.assertEqual(len(run_ids), 2)
        self.assertEqual(mock_orch.call_count, 2)
        for call in mock_orch.call_args_list:
            run_id, case_id, host = call[0]
            self.assertIn(case_id, (self.c1.id, self.c2.id))
            self.assertEqual(host, HOST)
            self.assertEqual(call[1]['user_id'], self.user.id)
            self.assertEqual(call[1]['trigger_type'], 'batch')
            report = TestReport.objects.get(id=run_id)
            self.assertEqual(report.case_id, case_id)
            self.assertEqual(report.status, 'queued')
            self.assertEqual(report.trigger_type, 'batch')
        self.assertEqual(sorted(run_ids), sorted(call[0][0] for call in mock_orch.call_args_list))


class DryRunOrchestrationTest(TestCase):
    """record_session_dry_run 接编排：前置取绑定用例的绑定，本用例试跑照旧 is_temp。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=HOST, status='stopped',
            mode='manual', created_by=self.user)
        RecordStep.objects.create(session=self.session, seq=1, action='open', value=HOST)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/dry-run/'
        self.client.force_authenticate(user=self.user)
        self.client_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}'

    def tearDown(self):
        shutil.rmtree(self.client_dir, ignore_errors=True)

    @patch(f'{RUNNER}.run_with_pre_cases')
    def test_dry_run_calls_orchestration(self, mock_run):
        """未绑定用例的会话：编排被调且注入空前置（零回归），响应照旧「试跑已启动」"""
        mock_run.return_value = Mock(status='queued', id=21)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data['message'], '试跑已启动')
        self.assertEqual(response.data['data']['run_id'], 21)
        mock_run.assert_called_once()
        case_arg, host_arg, user_arg, run_fn = mock_run.call_args[0]
        self.assertTrue(case_arg.is_temp)  # 本用例照旧临时用例
        self.assertEqual(case_arg.pre_cases, [])
        self.assertEqual(host_arg, HOST)
        self.assertEqual(user_arg, self.user)
        self.assertTrue(callable(run_fn))

    @patch(f'{RUNNER}.run_with_pre_cases')
    def test_dry_run_inherits_bound_case_pre_cases(self, mock_run):
        """会话已保存为用例：编排注入绑定用例的前置列表（仅内存，不落临时用例库）"""
        pre = UiTestCase.objects.create(project=self.project, name='公共登录', created_by=self.user)
        bound = UiTestCase.objects.create(
            project=self.project, name='正式用例', pre_cases=[pre.id], created_by=self.user)
        self.session.bound_case = bound
        self.session.save(update_fields=['bound_case'])
        mock_run.return_value = Mock(status='blocked', id=22)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertIn('前置', response.data['message'])
        self.assertEqual(response.data['data']['run_id'], 22)
        case_arg = mock_run.call_args[0][0]
        self.assertTrue(case_arg.is_temp)
        self.assertEqual(case_arg.pre_cases, [pre.id])  # 内存注入绑定用例的前置
        case_arg.refresh_from_db()
        self.assertEqual(case_arg.pre_cases, [])  # DB 中临时用例不落前置


class MonitorOrchestrationTest(TestCase):
    """scheduler.monitor_task 接编排：监控派发走 run_with_pre_cases（user=None）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.config = ProjectConfig.objects.get(project=self.project)
        self.config.monitor_enabled = True
        self.config.monitor_host = HOST
        self.config.save(update_fields=['monitor_enabled', 'monitor_host'])
        self.case = UiTestCase.objects.create(
            project=self.project, name='监控用例', join_monitor=True, created_by=self.user)

    @patch(f'{RUNNER}.run_with_pre_cases')
    def test_monitor_task_calls_orchestration(self, mock_run):
        """监控执行体对每个 join_monitor 用例调编排（host=monitor_host，user=None，
        trigger_type='scheduler' 与告警状态机口径一致）"""
        mock_run.return_value = Mock(status='queued', id=31)
        monitor_task(self.project.id)
        mock_run.assert_called_once()
        case_arg, host_arg, user_arg, run_fn = mock_run.call_args[0]
        self.assertEqual(case_arg.id, self.case.id)
        self.assertEqual(host_arg, HOST)
        self.assertIsNone(user_arg)
        self.assertTrue(callable(run_fn))
        self.assertEqual(mock_run.call_args.kwargs['trigger_type'], 'scheduler')


class PreCaseItemsSerializerTest(TestCase):
    """#74/#41：pre_case_items 前置链路可视 + export_session_state 透出/可写。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.p1 = UiTestCase.objects.create(project=self.project, name='前置A', created_by=self.user)
        self.p2 = UiTestCase.objects.create(project=self.project, name='前置B', created_by=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='本用例',
            pre_cases=[self.p2.id, self.p1.id], created_by=self.user)
        self.url = f'/api/v1/ui/cases/{self.case.id}/'
        self.client.force_authenticate(user=self.user)

    def _report(self, case, status, started, finished):
        return TestReport.objects.create(
            project=self.project, case=case, host='https://example.com',
            status=status, started_at=started, finished_at=finished)

    def test_pre_case_items_order_and_duration(self):
        """按 pre_cases id 序返回；耗时=最近一次成功报告 finished-started（毫秒），
        取 finished_at 最新一条；失败/运行中报告不参与"""
        now = timezone.now()
        # p1：两条成功报告，应取 finished_at 较新的 8s 一条（旧 5s 不取）
        self._report(self.p1, 'success', now - timedelta(days=2, seconds=5), now - timedelta(days=2))
        self._report(self.p1, 'success', now - timedelta(seconds=8), now)
        # p1 的失败/排队报告不影响取值
        self._report(self.p1, 'failed', now - timedelta(seconds=3), now)
        # p2：仅失败报告 → 无成功记录 None
        self._report(self.p2, 'failed', now - timedelta(seconds=2), now)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        items = response.data['data']['pre_case_items']
        self.assertEqual([it['id'] for it in items], [self.p2.id, self.p1.id])
        self.assertEqual(items[0], {'id': self.p2.id, 'name': '前置B', 'last_duration_ms': None})
        self.assertEqual(items[1], {'id': self.p1.id, 'name': '前置A', 'last_duration_ms': 8000})

    def test_pre_case_items_empty_and_missing_case(self):
        """无前置 → []；前置已被删除（id 悬空）→ 名称降级 用例#id、耗时 None"""
        self.case.pre_cases = []
        self.case.save(update_fields=['pre_cases'])
        response = self.client.get(self.url)
        self.assertEqual(response.data['data']['pre_case_items'], [])
        self.case.pre_cases = [self.p1.id, 99999]
        self.case.save(update_fields=['pre_cases'])
        response = self.client.get(self.url)
        items = response.data['data']['pre_case_items']
        self.assertEqual([it['id'] for it in items], [self.p1.id, 99999])
        self.assertEqual(items[1], {'id': 99999, 'name': '用例#99999', 'last_duration_ms': None})

    def test_export_session_state_default_false(self):
        """未设置时透出 False（模型字段未入库前由 serializer default 兜底）"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.data['data']['export_session_state'], False)

    def test_export_session_state_patch_write(self):
        """PATCH 可写：true → 200，响应透出 true 且落库；不携带该字段的 PATCH 不改现值"""
        response = self.client.patch(self.url, {'export_session_state': True}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.data['data']['export_session_state'], True)
        self.case.refresh_from_db()
        self.assertTrue(self.case.export_session_state)
        # 其它字段 PATCH 不携带该字段 → 现值保持
        response = self.client.patch(self.url, {'name': '改名'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.case.refresh_from_db()
        self.assertTrue(self.case.export_session_state)


class PreCaseListPrefetchTest(TestCase):
    """P6/P7：列表端 pre_case_items/pre_case_names 批量预取（无逐行查询）
    + 行级 last_duration_ms（本用例最近成功耗时）透出。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.pre = UiTestCase.objects.create(
            project=self.project, name='公共登录', created_by=self.user)
        self.cases = [
            UiTestCase.objects.create(
                project=self.project, name=f'用例{i}', pre_cases=[self.pre.id],
                created_by=self.user)
            for i in range(3)
        ]
        self.list_url = f'/api/v1/ui/projects/{self.project.id}/cases/'
        self.client.force_authenticate(user=self.user)

    def _report(self, case, status, started, finished):
        return TestReport.objects.create(
            project=self.project, case=case, host='https://example.com',
            status=status, started_at=started, finished_at=finished)

    def test_list_pre_case_items_content_unchanged(self):
        """列表端（预取路径）pre_case_items 内容与详情端（逐 obj 兜底）同口径：
        按 pre_cases id 序、耗时=最近一次成功报告毫秒值、失败报告不参与"""
        now = timezone.now()
        self._report(self.pre, 'success', now - timedelta(days=1, seconds=5), now - timedelta(days=1))
        self._report(self.pre, 'success', now - timedelta(seconds=8), now)
        self._report(self.pre, 'failed', now - timedelta(seconds=3), now)
        expected = [{'id': self.pre.id, 'name': '公共登录', 'last_duration_ms': 8000}]
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        case_ids = {c.id for c in self.cases}
        for row in response.data['data']['results']:
            if row['id'] in case_ids:
                self.assertEqual(row['pre_case_items'], expected)
                self.assertEqual(row['pre_case_names'], ['公共登录'])
        # 详情端无预取 context 走兜底，内容一致
        detail = self.client.get(f'/api/v1/ui/cases/{self.cases[0].id}/')
        self.assertEqual(detail.data['data']['pre_case_items'], expected)

    def test_list_no_per_row_queries(self):
        """N+1 消除：固定 6 次查询（角色/项目/计数/分页行/名称预取/耗时 grouped 预取），
        行数翻倍查询数不变（旧实现每绑前置行 +2：名称 + 成功报告耗时）"""
        with CaptureQueriesContext(connection) as ctx_base:
            self.client.get(self.list_url)
        baseline = len(ctx_base)
        for i in range(3, 6):  # 行数 3 → 6，均绑前置
            UiTestCase.objects.create(
                project=self.project, name=f'用例{i}', pre_cases=[self.pre.id],
                created_by=self.user)
        now = timezone.now()
        self._report(self.pre, 'success', now - timedelta(seconds=8), now)
        with CaptureQueriesContext(connection) as ctx_more:
            self.client.get(self.list_url)
        self.assertEqual(baseline, 6)
        self.assertEqual(len(ctx_more), baseline)  # 旧实现此处为 6 + 2×3 = 12

    def test_list_last_duration_ms_three_branches(self):
        """行级 last_duration_ms 三分支：context 有记录→毫秒值；context 无记录→None；
        详情端无 context→行级兜底查询同值"""
        now = timezone.now()
        self._report(self.cases[0], 'success', now - timedelta(seconds=5), now)
        self._report(self.cases[0], 'failed', now - timedelta(seconds=2), now)  # 失败不参与
        response = self.client.get(self.list_url)
        rows = {r['id']: r for r in response.data['data']['results']}
        self.assertEqual(rows[self.cases[0].id]['last_duration_ms'], 5000)
        self.assertIsNone(rows[self.cases[1].id]['last_duration_ms'])
        self.assertIsNone(rows[self.pre.id]['last_duration_ms'])
        detail = self.client.get(f'/api/v1/ui/cases/{self.cases[0].id}/')
        self.assertEqual(detail.data['data']['last_duration_ms'], 5000)


class DataSheetHygieneAPITest(TestCase):
    """#87 收窄（审核 P1 放宽 + P2 创建通道）：data_sheet 卫生校验 POST/PATCH 同族。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='数据表用例', created_by=self.user)
        self.url = f'/api/v1/ui/cases/{self.case.id}/'
        self.client.force_authenticate(user=self.user)

    def _patch_sheet(self, sheet):
        return self.client.patch(self.url, {'data_sheet': sheet}, format='json')

    def test_valid_sheet_ok(self):
        """合法数据表照常保存；中文列名合法（审核 P1 放宽：与 executor [^}]+ 同口径）"""
        response = self._patch_sheet([{'username': 'a', '账号': 'b'}])
        self.assertEqual(response.status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.data_sheet, [{'username': 'a', '账号': 'b'}])

    def test_invalid_column_name_400(self):
        """列名含模板括号/空白/空名 → 400（数字开头等 ASCII 外观不拦，口径已放宽）"""
        for bad in ('{{user}}', 'user name', 'user}x', ''):
            response = self._patch_sheet([{bad: 'v'}])
            self.assertEqual(response.status_code, 400, bad)
            self.assertIn('不合法', response.data['message'])

    def test_cell_over_500_chars_400(self):
        response = self._patch_sheet([{'username': 'x' * 501}])
        self.assertEqual(response.status_code, 400)
        self.assertIn('500', response.data['message'])

    def test_cell_control_char_400(self):
        response = self._patch_sheet([{'username': 'a' + '\x07' + 'b'}])
        self.assertEqual(response.status_code, 400)
        self.assertIn('控制字符', response.data['message'])
        # tab/换行/回车属合法空白，不拦截
        response = self._patch_sheet([{'username': 'a' + '\\t' + 'b' + '\\n' + 'c' + '\\r'}])
        self.assertEqual(response.status_code, 200)

    def test_create_channel_same_validation(self):
        """审核 P2：POST 创建通道同族校验（此前无校验的存量缺口）"""
        url = f'/api/v1/ui/projects/{self.project.id}/cases/'
        # 非法列名 → 400
        response = self.client.post(url, {'name': '坏表', 'data_sheet': [{'{{x}}': 'v'}]}, format='json')
        self.assertEqual(response.status_code, 400)
        # 超 50 行 → 400
        response = self.client.post(
            url, {'name': '超行', 'data_sheet': [{'u': str(i)} for i in range(51)]}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('50', response.data['message'])
        # 合法（含中文列名）→ 201
        response = self.client.post(url, {'name': '好表', 'data_sheet': [{'账号': 'v'}]}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['data_sheet'], [{'账号': 'v'}])
