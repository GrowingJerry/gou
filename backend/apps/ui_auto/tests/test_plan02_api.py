"""US-PLAN-02 计划执行闭环后端测试：启动 / 门禁推进 / 继续 / 进度数据 / 互斥。

路由用本模块局部 urlpatterns（与 apps/ui_auto/urls.py 挂载路径一致），
ROOT_URLCONF 指向本模块；项目创建信号的 clients 目录重定向到临时目录。
覆盖计划第 6 节 1-8 组：
1) 启动（非 active 409 / 首阶段 SuiteRun 落 plan_run_id+stage_no / 轮次自增）；
2) BR-2 互斥（应用层 409 + DB 部分唯一约束 IntegrityError）；
3) 门禁分支（strict 通过推进 / strict 失败终止 / manual 暂停与继续 / auto 失败继续 /
   最后一阶段 manual 继续后 passed 或 failed）；
4) 边界（空集阶段 / 阶段测试集被删 / 阶段不存在 / 环境缺失）；
5) 幂等（重复回推只推进一次、终态计划忽略迟到终态）；
6) 继续端点（非 paused 409 / 无权限 403 / 不存在或计划已删 404）；
7) A-2 进度（阶段状态映射 / gate_pending / 耗时 / error）；
8) 运行历史（duration_seconds 与 error 输出）。
派发一律 mock suite_service._dispatch（不连 Redis、不拉进程）；阶段终态用
TestReport.update + recompute_suite_run 真实构造，on_commit 用
captureOnCommitCallbacks(execute=True) 执行。
"""
import shutil
import tempfile
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import path
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import PlatformAccount, Project
from apps.ui_auto import plan_views
from apps.ui_auto.models import (
    PlanRun, PlanStage, SuiteCase, SuiteRun, TestPlan, TestReport, TestSuite,
)
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services import plan_service, suite_service

urlpatterns = [
    path('api/v1/ui/plans/<int:plan_id>/start/', plan_views.PlanStartView.as_view()),
    path('api/v1/ui/plans/<int:plan_id>/runs/', plan_views.PlanRunListView.as_view()),
    path('api/v1/ui/plan-runs/<int:plan_run_id>/', plan_views.PlanRunDetailView.as_view()),
    path('api/v1/ui/plan-runs/<int:plan_run_id>/continue/',
         plan_views.PlanRunContinueView.as_view()),
]

HOST = 'https://example.com'
DISPATCH = 'apps.ui_auto.services.suite_service._dispatch'

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_plan02_api_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT,
                   ROOT_URLCONF='apps.ui_auto.tests.test_plan02_api')
class Plan02Base(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='plan02_owner', password='12345')
        self.stranger = User.objects.create_user(username='plan02_stranger', password='12345')
        self.project = Project.objects.create(name='闭环项目', owner=self.user)
        self.other_project = Project.objects.create(name='外部闭环项目', owner=self.stranger)
        self.client.force_authenticate(user=self.user)

    def make_supervisor(self):
        PlatformAccount.objects.create(user=self.user, role=PlatformAccount.Role.SUPERVISOR)

    def _suite(self, name='阶段集', with_case=True, environment=HOST):
        suite = TestSuite.objects.create(
            project=self.project, name=name, environment=environment,
            created_by=self.user)
        if with_case:
            case = UiTestCase.objects.create(
                project=self.project, name=f'{name}用例', created_by=self.user)
            SuiteCase.objects.create(suite=suite, case=case)
        return suite

    def _plan(self, name='闭环计划', status='active'):
        return TestPlan.objects.create(
            project=self.project, name=name, status=status, created_by=self.user)

    def _stage(self, plan, suite, stage_no=1, name='', gate_rule='strict'):
        return PlanStage.objects.create(
            plan=plan, stage_no=stage_no, name=name, suite=suite,
            gate_rule=gate_rule, created_by=self.user)

    def _start_url(self, plan):
        return f'/api/v1/ui/plans/{plan.id}/start/'

    def _runs_url(self, plan):
        return f'/api/v1/ui/plans/{plan.id}/runs/'

    def _detail_url(self, plan_run):
        return f'/api/v1/ui/plan-runs/{plan_run.id}/'

    def _continue_url(self, plan_run):
        return f'/api/v1/ui/plan-runs/{plan_run.id}/continue/'

    def _stage_run(self, plan_run, stage_no):
        return SuiteRun.objects.filter(
            plan_run_id=plan_run.id, stage_no=stage_no).order_by('id').first()

    def _finish_stage(self, suite_run, status='success'):
        """构造阶段真实终态：报告置状态后走聚合（含事务提交后的计划推进）。"""
        TestReport.objects.filter(suite_run=suite_run).update(status=status)
        with self.captureOnCommitCallbacks(execute=True):
            suite_service.recompute_suite_run(suite_run.id)

    def _attach_stage_run(self, plan_run, suite, stage_no, status):
        """直接落一条阶段运行记录（构造进度页映射场景，不经派发）。"""
        total, passed = {
            'running': (0, 0), 'success': (2, 2),
            'partial': (2, 1), 'failed': (2, 0),
        }[status]
        now = timezone.now()
        return SuiteRun.objects.create(
            suite=suite, run_no=1, status=status, total=total,
            pass_count=passed, fail_count=total - passed,
            pass_rate=round(passed / total * 100, 2) if total else 0.0,
            trigger_source='plan', plan_run_id=plan_run.id, stage_no=stage_no,
            started_at=now,
            finished_at=None if status == 'running' else now)


class PlanStartApiTest(Plan02Base):
    """第 1 组：启动端点（状态闸门 / 首阶段触发 / 轮次自增）。"""

    def test_start_rejects_non_active_plan(self):
        suite = self._suite('闸门集')
        for plan_status in ('draft', 'archived'):
            plan = self._plan(name=f'{plan_status}计划', status=plan_status)
            self._stage(plan, suite, 1, '阶段一')
            response = self.client.post(self._start_url(plan))
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.data['message'], '仅进行中的计划可启动')
        self.assertEqual(PlanRun.objects.count(), 0)
        self.assertEqual(SuiteRun.objects.count(), 0)

    @patch(DISPATCH)
    def test_start_creates_plan_run_and_first_stage_run(self, mock_dispatch):
        plan = self._plan()
        first = self._suite('启动集一')
        second = self._suite('启动集二')
        self._stage(plan, first, 1, '阶段一', 'strict')
        self._stage(plan, second, 2, '阶段二', 'manual')

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))

        self.assertEqual(response.status_code, 202)
        data = response.data['data']
        plan_run = PlanRun.objects.get(id=data['plan_run']['id'])
        self.assertEqual(plan_run.status, 'running')
        self.assertEqual(plan_run.run_no, 1)
        self.assertEqual(plan_run.current_stage_no, 1)
        self.assertEqual(plan_run.trigger_by_id, self.user.id)
        self.assertIsNotNone(plan_run.started_at)
        self.assertEqual(data['status'], 'running')
        self.assertEqual(data['plan_run']['status_display'], '执行中')

        stage_run = self._stage_run(plan_run, 1)
        self.assertEqual(stage_run.suite_id, first.id)
        self.assertEqual(stage_run.trigger_source, 'plan')
        self.assertEqual(stage_run.stage_no, 1)
        self.assertEqual(stage_run.total, 1)
        self.assertEqual(data['suite_run_id'], stage_run.id)
        self.assertEqual(mock_dispatch.call_count, 1)
        self.assertFalse(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, stage_no=2).exists())

    @patch(DISPATCH)
    def test_start_increments_run_no(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('轮次集'), 1, '阶段一', 'strict')

        with self.captureOnCommitCallbacks(execute=True):
            first = self.client.post(self._start_url(plan))
        self.assertEqual(first.status_code, 202)
        self.assertEqual(first.data['data']['plan_run']['run_no'], 1)

        PlanRun.objects.filter(id=first.data['data']['plan_run']['id']).update(
            status='passed', finished_at=timezone.now())
        with self.captureOnCommitCallbacks(execute=True):
            second = self.client.post(self._start_url(plan))

        self.assertEqual(second.status_code, 202)
        self.assertEqual(second.data['data']['plan_run']['run_no'], 2)
        self.assertEqual(plan.runs.count(), 2)


class PlanRunConflictTest(Plan02Base):
    """第 2 组 BR-2：应用层 409 + PlanRun 部分唯一约束兜底。"""

    def test_start_conflicts_with_active_run(self):
        plan = self._plan()
        self._stage(plan, self._suite('互斥集'), 1, '阶段一')
        for run_status in ('running', 'paused'):
            PlanRun.objects.all().delete()
            PlanRun.objects.create(plan=plan, run_no=1, status=run_status,
                                   trigger_by=self.user)
            response = self.client.post(self._start_url(plan))
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.data['message'], '该计划有进行中的运行')
            self.assertEqual(plan.runs.count(), 1)

    def test_db_partial_unique_constraint_blocks_second_active_run(self):
        plan = self._plan()
        PlanRun.objects.create(plan=plan, run_no=1, status='running')
        with self.assertRaises(IntegrityError), transaction.atomic():
            PlanRun.objects.create(plan=plan, run_no=2, status='running')
        with self.assertRaises(IntegrityError), transaction.atomic():
            PlanRun.objects.create(plan=plan, run_no=2, status='paused')

    def test_terminal_run_and_other_plan_do_not_conflict(self):
        plan = self._plan('约束甲')
        other = self._plan('约束乙')
        PlanRun.objects.create(plan=plan, run_no=1, status='passed')
        PlanRun.objects.create(plan=plan, run_no=2, status='running')
        PlanRun.objects.create(plan=other, run_no=1, status='paused')
        self.assertEqual(plan.runs.filter(status='running').count(), 1)
        self.assertEqual(other.runs.filter(status='paused').count(), 1)


class PlanStageGateTest(Plan02Base):
    """第 3 组：strict / manual / auto 门禁分支。"""

    @patch(DISPATCH)
    def test_strict_pass_advances_to_next_stage(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('严格一'), 1, '阶段一', 'strict')
        self._stage(plan, self._suite('严格二'), 2, '阶段二', 'strict')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])

        self._finish_stage(self._stage_run(plan_run, 1), 'success')

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'running')
        self.assertEqual(plan_run.current_stage_no, 2)
        self.assertIsNone(plan_run.finished_at)
        stage2 = self._stage_run(plan_run, 2)
        self.assertIsNotNone(stage2)
        self.assertEqual(stage2.status, 'running')
        self.assertEqual(mock_dispatch.call_count, 2)

    @patch(DISPATCH)
    def test_strict_fail_finishes_plan_with_stage_error(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('阻断一'), 1, '阶段一', 'strict')
        self._stage(plan, self._suite('阻断二'), 2, '阶段二', 'strict')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])

        self._finish_stage(self._stage_run(plan_run, 1), 'failed')

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'failed')
        self.assertIn('阶段 1', plan_run.error)
        self.assertIn('严格阻断', plan_run.error)
        self.assertIsNotNone(plan_run.finished_at)
        self.assertEqual(plan_run.current_stage_no, 1)
        self.assertFalse(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, stage_no=2).exists())
        self.assertEqual(mock_dispatch.call_count, 1)

    @patch(DISPATCH)
    def test_manual_gate_pauses_then_continue_advances(self, mock_dispatch):
        self.make_supervisor()
        plan = self._plan()
        self._stage(plan, self._suite('人工一'), 1, '阶段一', 'manual')
        self._stage(plan, self._suite('人工二'), 2, '阶段二', 'strict')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])

        self._finish_stage(self._stage_run(plan_run, 1), 'success')

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')
        self.assertEqual(plan_run.current_stage_no, 1)
        self.assertIsNone(plan_run.finished_at)

        detail = self.client.get(self._detail_url(plan_run)).data['data']
        self.assertEqual(detail['plan_run']['status'], 'paused')
        self.assertIsNone(detail['plan_run']['duration_seconds'])
        self.assertEqual(detail['gate_pending']['stage_no'], 1)
        self.assertEqual(detail['gate_pending']['name'], '阶段一')
        self.assertTrue(detail['gate_pending']['passed'])
        self.assertEqual(detail['gate_pending']['pass_count'], 1)

        with self.captureOnCommitCallbacks(execute=True):
            continued = self.client.post(self._continue_url(plan_run))

        self.assertEqual(continued.status_code, 200)
        data = continued.data['data']
        self.assertEqual(data['plan_run']['status'], 'running')
        self.assertEqual(data['plan_run']['current_stage_no'], 2)
        self.assertIsNone(data['gate_pending'])
        self.assertEqual(data['stages'][1]['status'], 'running')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'running')
        self.assertEqual(mock_dispatch.call_count, 2)

    @patch(DISPATCH)
    def test_manual_gate_pauses_on_stage_failure(self, mock_dispatch):
        self.make_supervisor()
        plan = self._plan()
        self._stage(plan, self._suite('人工三'), 1, '唯一阶段', 'manual')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])

        self._finish_stage(self._stage_run(plan_run, 1), 'failed')

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')
        gate = self.client.get(self._detail_url(plan_run)).data['data']['gate_pending']
        self.assertFalse(gate['passed'])
        self.assertEqual(gate['fail_count'], 1)

        # 最后一阶段人工确认后无下一阶段：存在未通过阶段 → failed
        with self.captureOnCommitCallbacks(execute=True):
            continued = self.client.post(self._continue_url(plan_run))
        self.assertEqual(continued.status_code, 200)
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'failed')
        self.assertEqual(plan_run.error, '存在未通过阶段')
        self.assertIsNotNone(plan_run.finished_at)

    @patch(DISPATCH)
    def test_last_stage_manual_continue_passes(self, mock_dispatch):
        self.make_supervisor()
        plan = self._plan()
        self._stage(plan, self._suite('人工四'), 1, '唯一阶段', 'manual')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])

        self._finish_stage(self._stage_run(plan_run, 1), 'success')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')

        with self.captureOnCommitCallbacks(execute=True):
            continued = self.client.post(self._continue_url(plan_run))

        self.assertEqual(continued.status_code, 200)
        self.assertEqual(continued.data['data']['plan_run']['status'], 'passed')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'passed')
        self.assertEqual(plan_run.error, '')
        self.assertIsNotNone(plan_run.finished_at)
        self.assertGreaterEqual(plan_run.finished_at, plan_run.started_at)

    @patch(DISPATCH)
    def test_auto_gate_advances_even_when_stage_failed(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('自动一'), 1, '阶段一', 'auto')
        self._stage(plan, self._suite('自动二'), 2, '阶段二', 'auto')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])

        self._finish_stage(self._stage_run(plan_run, 1), 'failed')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'running')
        self.assertEqual(plan_run.current_stage_no, 2)

        stage2 = self._stage_run(plan_run, 2)
        self.assertIsNotNone(stage2)
        self._finish_stage(stage2, 'failed')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'failed')
        self.assertEqual(plan_run.error, '存在未通过阶段')
        self.assertIsNotNone(plan_run.finished_at)


class PlanStageBoundaryTest(Plan02Base):
    """第 4 组：空集阶段 / 阶段测试集被删 / 阶段不存在 / 环境缺失。"""

    @patch(DISPATCH)
    def test_empty_stage_fails_then_strict_blocks(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('空集', with_case=False), 1, '阶段一', 'strict')
        self._stage(plan, self._suite('空集后续'), 2, '阶段二', 'strict')

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))

        self.assertEqual(response.status_code, 202)
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])
        stage_run = self._stage_run(plan_run, 1)
        self.assertEqual(stage_run.total, 0)
        self.assertEqual(stage_run.status, 'failed')
        self.assertEqual(stage_run.pass_rate, 0.0)
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'failed')
        self.assertIn('阶段 1', plan_run.error)
        self.assertFalse(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, stage_no=2).exists())
        mock_dispatch.assert_not_called()

    @patch(DISPATCH)
    def test_empty_stage_with_auto_gate_advances(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('空集自动', with_case=False), 1, '阶段一', 'auto')
        self._stage(plan, self._suite('空集自动后续'), 2, '阶段二', 'strict')

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))

        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])
        self.assertEqual(self._stage_run(plan_run, 1).status, 'failed')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'running')
        self.assertEqual(plan_run.current_stage_no, 2)
        self.assertIsNotNone(self._stage_run(plan_run, 2))
        # 空集阶段不派发，只有第二阶段的 1 条用例入队
        self.assertEqual(mock_dispatch.call_count, 1)

    @patch(DISPATCH)
    def test_missing_stage_suite_fails_plan(self, mock_dispatch):
        plan = self._plan()
        PlanStage.objects.create(plan=plan, stage_no=1, name='已删集阶段', suite=None,
                                 gate_rule='strict', created_by=self.user)

        response = self.client.post(self._start_url(plan))

        self.assertEqual(response.status_code, 202)
        self.assertIsNone(response.data['data']['suite_run_id'])
        self.assertEqual(response.data['data']['status'], 'failed')
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])
        self.assertEqual(plan_run.status, 'failed')
        self.assertIn('阶段 1', plan_run.error)
        self.assertIn('测试集已删除', plan_run.error)
        self.assertEqual(SuiteRun.objects.count(), 0)
        mock_dispatch.assert_not_called()

    @patch(DISPATCH)
    def test_missing_stage_no_fails_plan(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('错位集'), 3, '错位阶段', 'strict')

        response = self.client.post(self._start_url(plan))

        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])
        self.assertEqual(plan_run.status, 'failed')
        self.assertIn('阶段 1 不存在', plan_run.error)
        self.assertEqual(SuiteRun.objects.count(), 0)

    @patch(DISPATCH)
    def test_missing_environment_fails_without_dispatch(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('缺环境集', environment=''), 1, '阶段一')

        response = self.client.post(self._start_url(plan))

        self.assertEqual(response.status_code, 202)
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])
        self.assertEqual(plan_run.status, 'failed')
        self.assertIn('阶段 1 启动失败', plan_run.error)
        self.assertIn('缺少执行环境', plan_run.error)
        self.assertFalse(SuiteRun.objects.filter(plan_run_id=plan_run.id).exists())
        mock_dispatch.assert_not_called()

    def test_error_truncated_to_column_width(self):
        plan = self._plan()
        plan_run = PlanRun.objects.create(plan=plan, run_no=1, status='running')
        plan_service._fail(plan_run, 'x' * 700)
        plan_run.refresh_from_db()
        self.assertEqual(len(plan_run.error), 500)
        self.assertEqual(plan_run.status, 'failed')


class PlanStageIdempotencyTest(Plan02Base):
    """第 5 组：重复回推只推进一次，终态计划忽略迟到终态。"""

    @patch(DISPATCH)
    def test_duplicate_notification_advances_once(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('幂等一'), 1, '阶段一', 'auto')
        self._stage(plan, self._suite('幂等二'), 2, '阶段二', 'auto')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])

        stage1 = self._stage_run(plan_run, 1)
        self._finish_stage(stage1, 'success')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.current_stage_no, 2)
        dispatch_calls = mock_dispatch.call_count

        plan_service.handle_stage_finished(stage1.id)
        with self.captureOnCommitCallbacks(execute=True):
            suite_service.recompute_suite_run(stage1.id)

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.current_stage_no, 2)
        self.assertEqual(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, stage_no=2).count(), 1)
        self.assertEqual(mock_dispatch.call_count, dispatch_calls)

    @patch(DISPATCH)
    def test_terminal_plan_ignores_late_stage_finish(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('迟到一'), 1, '阶段一', 'strict')
        suite2 = self._suite('迟到二')
        self._stage(plan, suite2, 2, '阶段二', 'auto')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])

        self._finish_stage(self._stage_run(plan_run, 1), 'failed')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'failed')

        late = SuiteRun.objects.create(
            suite=suite2, run_no=1, status='success', total=1, pass_count=1,
            pass_rate=100.0, trigger_source='plan', plan_run_id=plan_run.id,
            stage_no=2, started_at=timezone.now(), finished_at=timezone.now())
        plan_service.handle_stage_finished(late.id)

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'failed')
        self.assertEqual(plan_run.current_stage_no, 1)


class PlanNotifyFailureTest(Plan02Base):
    """派生链路兜底：计划推进异常只记日志 + PlanRun 置 failed，不反噬集运行/回传。"""

    @patch(DISPATCH)
    def test_notify_exception_marks_plan_failed(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('兜底一'), 1, '阶段一', 'strict')
        self._stage(plan, self._suite('兜底二'), 2, '阶段二', 'strict')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])
        stage1 = self._stage_run(plan_run, 1)
        TestReport.objects.filter(suite_run=stage1).update(status='success')

        with patch('apps.ui_auto.services.plan_service.handle_stage_finished',
                   side_effect=RuntimeError('boom')):
            with self.captureOnCommitCallbacks(execute=True):
                recomputed = suite_service.recompute_suite_run(stage1.id)

        self.assertEqual(recomputed.status, 'success')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'failed')
        self.assertEqual(plan_run.error, '阶段推进异常')
        self.assertFalse(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, stage_no=2).exists())


class PlanRunContinueApiTest(Plan02Base):
    """第 6 组：继续端点（非 paused 409 / 无权限 403 / 不存在 404）。"""

    def test_continue_rejects_non_paused(self):
        self.make_supervisor()
        plan = self._plan()
        for run_status in ('running', 'passed'):
            PlanRun.objects.all().delete()
            plan_run = PlanRun.objects.create(
                plan=plan, run_no=1, status=run_status, current_stage_no=1,
                started_at=timezone.now(),
                finished_at=timezone.now() if run_status == 'passed' else None)
            response = self.client.post(self._continue_url(plan_run))
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.data['message'], '当前状态不可继续')

    @patch(DISPATCH)
    def test_project_member_cannot_approve_manual_gate(self, mock_dispatch):
        plan = self._plan()
        self._stage(plan, self._suite('成员门禁集'), 1, '成员门禁', 'manual')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self._start_url(plan))
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])
        self._finish_stage(self._stage_run(plan_run, 1), 'success')

        denied = self.client.post(self._continue_url(plan_run))

        self.assertEqual(denied.status_code, 403)
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')

    def test_continue_missing_plan_run_404(self):
        response = self.client.post('/api/v1/ui/plan-runs/999999/continue/')
        self.assertEqual(response.status_code, 404)

    def test_continue_deleted_plan_404(self):
        orphan = PlanRun.objects.create(plan=None, run_no=1, status='paused',
                                        current_stage_no=1)
        response = self.client.post(self._continue_url(orphan))
        self.assertEqual(response.status_code, 404)

    def test_continue_other_project_403(self):
        other_plan = TestPlan.objects.create(
            project=self.other_project, name='外部计划', status='active',
            created_by=self.stranger)
        plan_run = PlanRun.objects.create(plan=other_plan, run_no=1, status='paused',
                                          current_stage_no=1)
        response = self.client.post(self._continue_url(plan_run))
        self.assertEqual(response.status_code, 403)

    def test_detail_other_project_403(self):
        other_plan = TestPlan.objects.create(
            project=self.other_project, name='外部计划二', status='active',
            created_by=self.stranger)
        plan_run = PlanRun.objects.create(plan=other_plan, run_no=1, status='running',
                                          current_stage_no=1)
        response = self.client.get(self._detail_url(plan_run))
        self.assertEqual(response.status_code, 403)


class PlanRunDetailApiTest(Plan02Base):
    """第 7 组：A-2 进度数据（阶段状态映射 / gate_pending / 耗时 / error）。"""

    def _plan_with_stages(self, count=4, gates=None):
        plan = self._plan(name='映射计划')
        suites = []
        for index in range(1, count + 1):
            suite = self._suite(f'映射集{index}')
            suites.append(suite)
            gate_rule = (gates or {}).get(index, 'strict')
            self._stage(plan, suite, index, f'阶段{index}', gate_rule)
        return plan, suites

    def test_detail_maps_terminal_stage_statuses(self):
        plan, suites = self._plan_with_stages(5, gates={2: 'manual'})
        started = timezone.now() - timedelta(seconds=30)
        plan_run = PlanRun.objects.create(
            plan=plan, run_no=1, status='failed', current_stage_no=3,
            started_at=started, finished_at=started + timedelta(seconds=30),
            error='阶段 3 未通过（严格阻断）', trigger_by=self.user)
        self._attach_stage_run(plan_run, suites[0], 1, 'success')
        self._attach_stage_run(plan_run, suites[1], 2, 'partial')
        self._attach_stage_run(plan_run, suites[2], 3, 'failed')

        response = self.client.get(self._detail_url(plan_run))

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['plan_run']['id'], plan_run.id)
        self.assertEqual(data['plan_run']['duration_seconds'], 30)
        self.assertEqual(data['plan_run']['error'], '阶段 3 未通过（严格阻断）')
        self.assertEqual(data['plan']['id'], plan.id)
        self.assertEqual(data['plan']['stage_count'], 5)
        self.assertEqual(data['plan']['status_display'], '进行中')
        self.assertEqual([row['status'] for row in data['stages']],
                         ['passed', 'partial', 'failed', 'skipped', 'skipped'])
        self.assertEqual(data['stages'][1]['gate_rule'], 'manual')
        self.assertEqual(data['stages'][1]['gate_rule_display'], '人工确认')
        self.assertEqual(data['stages'][1]['total'], 2)
        self.assertEqual(data['stages'][1]['pass_count'], 1)
        self.assertEqual(data['stages'][1]['suite_name'], '映射集2')
        self.assertIsNone(data['stages'][3]['suite_run_id'])
        self.assertIsNone(data['gate_pending'])

    def test_detail_shows_pending_and_running(self):
        plan, suites = self._plan_with_stages(3)
        plan_run = PlanRun.objects.create(
            plan=plan, run_no=1, status='running', current_stage_no=2,
            started_at=timezone.now() - timedelta(seconds=10), trigger_by=self.user)
        self._attach_stage_run(plan_run, suites[0], 1, 'success')
        self._attach_stage_run(plan_run, suites[1], 2, 'running')

        data = self.client.get(self._detail_url(plan_run)).data['data']

        self.assertEqual([row['status'] for row in data['stages']],
                         ['passed', 'running', 'pending'])
        self.assertGreaterEqual(data['plan_run']['duration_seconds'], 10)
        self.assertIsNone(data['gate_pending'])

    def test_detail_gate_pending_when_paused(self):
        plan, suites = self._plan_with_stages(3, gates={2: 'manual'})
        started = timezone.now() - timedelta(seconds=5)
        plan_run = PlanRun.objects.create(
            plan=plan, run_no=1, status='paused', current_stage_no=2,
            started_at=started, trigger_by=self.user)
        self._attach_stage_run(plan_run, suites[0], 1, 'success')
        self._attach_stage_run(plan_run, suites[1], 2, 'failed')

        data = self.client.get(self._detail_url(plan_run)).data['data']

        self.assertIsNone(data['plan_run']['duration_seconds'])
        self.assertEqual(data['stages'][2]['status'], 'pending')
        gate = data['gate_pending']
        self.assertEqual(gate['stage_no'], 2)
        self.assertEqual(gate['name'], '阶段2')
        self.assertFalse(gate['passed'])
        self.assertEqual(gate['suite_run_id'], data['stages'][1]['suite_run_id'])

    def test_detail_missing_plan_run_404(self):
        response = self.client.get('/api/v1/ui/plan-runs/999999/')
        self.assertEqual(response.status_code, 404)


class PlanRunHistoryApiTest(Plan02Base):
    """第 8 组：运行历史的耗时与错误原因输出。"""

    def test_runs_list_includes_duration_and_error(self):
        plan = self._plan()
        started = timezone.now() - timedelta(seconds=75)
        PlanRun.objects.create(
            plan=plan, run_no=1, status='failed', started_at=started,
            finished_at=started + timedelta(seconds=75),
            error='阶段 2 未通过（严格阻断）', trigger_by=self.user)
        PlanRun.objects.create(
            plan=plan, run_no=2, status='paused', started_at=timezone.now(),
            current_stage_no=2, trigger_by=self.user)

        response = self.client.get(self._runs_url(plan))

        self.assertEqual(response.status_code, 200)
        rows = response.data['data']['results']
        self.assertEqual([row['run_no'] for row in rows], [2, 1])
        self.assertIsNone(rows[0]['duration_seconds'])
        self.assertEqual(rows[0]['error'], '')
        self.assertEqual(rows[1]['duration_seconds'], 75)
        self.assertEqual(rows[1]['error'], '阶段 2 未通过（严格阻断）')

    def test_running_duration_uses_now(self):
        plan = self._plan()
        PlanRun.objects.create(
            plan=plan, run_no=1, status='running', current_stage_no=1,
            started_at=timezone.now() - timedelta(seconds=20))
        row = self.client.get(self._runs_url(plan)).data['data']['results'][0]
        self.assertGreaterEqual(row['duration_seconds'], 20)


class SingleRunRegressionTest(Plan02Base):
    """回归：single 路径零变化（默认触发来源/阶段号、空集仍 400、收口不回推计划）。"""

    @patch(DISPATCH)
    def test_start_suite_run_defaults_unchanged(self, mock_dispatch):
        suite = self._suite('单跑集')
        suite_run, run_ids = suite_service.start_suite_run(suite, user=self.user)
        self.assertEqual(suite_run.trigger_source, 'single')
        self.assertIsNone(suite_run.plan_run_id)
        self.assertIsNone(suite_run.stage_no)
        self.assertEqual(len(run_ids), 1)
        self.assertEqual(mock_dispatch.call_count, 1)

    def test_start_suite_run_still_rejects_empty(self):
        suite = self._suite('单跑空集', with_case=False)
        with self.assertRaises(ValidationError):
            suite_service.start_suite_run(suite, user=self.user, host=HOST)

    @patch(DISPATCH)
    def test_single_run_terminal_does_not_touch_plan_run(self, mock_dispatch):
        suite = self._suite('单跑收口集')
        suite_run, _run_ids = suite_service.start_suite_run(suite, user=self.user)
        TestReport.objects.filter(suite_run=suite_run).update(status='success')
        with self.captureOnCommitCallbacks(execute=True):
            recomputed = suite_service.recompute_suite_run(suite_run.id)
        self.assertEqual(recomputed.status, 'success')
        self.assertEqual(PlanRun.objects.count(), 0)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT,
                   ROOT_URLCONF='apps.ui_auto.tests.test_plan02_api')
class PlanAdvanceAfterCommitTest(TransactionTestCase):
    """真实提交路径：自动提交下 on_commit 立即推进（不依赖测试捕获）。

    TestCase 包在事务里，on_commit 永不自然触发；这里用 TransactionTestCase 证明
    生产路径（请求结束即提交）同样能在阶段收口后推进到下一阶段。
    """

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='plan02_commit', password='12345')
        self.project = Project.objects.create(name='提交项目', owner=self.user)
        self.client.force_authenticate(user=self.user)
        self.first = self._suite('提交集一')
        self.second = self._suite('提交集二')
        self.plan = TestPlan.objects.create(
            project=self.project, name='提交计划', status='active', created_by=self.user)
        PlanStage.objects.create(plan=self.plan, stage_no=1, name='阶段一',
                                 suite=self.first, gate_rule='strict',
                                 created_by=self.user)
        PlanStage.objects.create(plan=self.plan, stage_no=2, name='阶段二',
                                 suite=self.second, gate_rule='strict',
                                 created_by=self.user)

    def _suite(self, name):
        suite = TestSuite.objects.create(
            project=self.project, name=name, environment=HOST, created_by=self.user)
        case = UiTestCase.objects.create(
            project=self.project, name=f'{name}用例', created_by=self.user)
        SuiteCase.objects.create(suite=suite, case=case)
        return suite

    @patch(DISPATCH)
    def test_stage_finish_advances_without_callback_capture(self, mock_dispatch):
        response = self.client.post(f'/api/v1/ui/plans/{self.plan.id}/start/')
        self.assertEqual(response.status_code, 202)
        plan_run = PlanRun.objects.get(id=response.data['data']['plan_run']['id'])
        self.assertEqual(plan_run.status, 'running')
        self.assertEqual(plan_run.current_stage_no, 1)

        stage1 = SuiteRun.objects.get(plan_run_id=plan_run.id, stage_no=1)
        TestReport.objects.filter(suite_run=stage1).update(status='success')
        suite_service.recompute_suite_run(stage1.id)

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'running')
        self.assertEqual(plan_run.current_stage_no, 2)
        self.assertTrue(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, stage_no=2).exists())
        self.assertEqual(mock_dispatch.call_count, 2)
