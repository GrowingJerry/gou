"""US-PLAN-03 人工门禁动作与验收报告导出后端测试。

路由用本模块局部 urlpatterns（与 apps/ui_auto/urls.py 挂载路径一致），ROOT_URLCONF
指向本模块；项目创建信号的 clients 目录重定向到临时目录。覆盖计划第 6 节 1-9 组：
1) 重跑失败项（仅 paused / 无失败 400 / 进行中 409 / 子集与冻结 / 二次重跑）；
2) 合并计算（按用例取最新、blocked/timeout 计数、仍失败为 partial）；
3) 门禁重放（strict 非全过 failed / auto 推进 / manual 保持 paused）；
4) 带条件继续（空/缺项/多项 400、推进、最后阶段 conditional、known_issues 留痕）；
5) 终止（running/paused → aborted、终态 409、abort 后迟到回传不推进）；
6) 验收报告（合并概览、用例矩阵、已知问题标记、分页、非终态 incomplete、403/404）；
7) 导出（word 头 PK、pdf patch _render_pdf、非终态 409、非法 format 400、403/404）；
8) BR-7 重跑轮 diff（attach_diffs 的 fixed/persist_fail）。
派发一律 mock suite_service._dispatch（不连 Redis、不拉进程）；阶段终态用
TestReport.update + recompute_suite_run 真实构造，on_commit 用
captureOnCommitCallbacks(execute=True) 执行。
"""
import shutil
import tempfile
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import path
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import PlatformAccount, Project
from apps.ui_auto import plan_views
from apps.ui_auto.models import (
    PlanRun, PlanStage, SuiteCase, SuiteRun, TestPlan, TestReport, TestSuite,
)
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services import plan_report, plan_service, suite_report, suite_service

urlpatterns = [
    path('api/v1/ui/plans/<int:plan_id>/start/', plan_views.PlanStartView.as_view()),
    path('api/v1/ui/plan-runs/<int:plan_run_id>/', plan_views.PlanRunDetailView.as_view()),
    path('api/v1/ui/plan-runs/<int:plan_run_id>/continue/',
         plan_views.PlanRunContinueView.as_view()),
    path('api/v1/ui/plan-runs/<int:plan_run_id>/retry-failed/',
         plan_views.PlanRunRetryFailedView.as_view()),
    path('api/v1/ui/plan-runs/<int:plan_run_id>/continue-conditional/',
         plan_views.PlanRunContinueConditionalView.as_view()),
    path('api/v1/ui/plan-runs/<int:plan_run_id>/abort/',
         plan_views.PlanRunAbortView.as_view()),
    path('api/v1/ui/plan-runs/<int:plan_run_id>/report/',
         plan_views.PlanRunReportView.as_view()),
    path('api/v1/ui/plan-runs/<int:plan_run_id>/export/',
         plan_views.PlanRunExportView.as_view()),
]

HOST = 'https://example.com'
DISPATCH = 'apps.ui_auto.services.suite_service._dispatch'
RENDER_PDF = 'apps.ui_auto.services.plan_report._render_pdf'

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_plan03_api_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT,
                   ROOT_URLCONF='apps.ui_auto.tests.test_plan03_api')
class Plan03Base(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='plan03_owner', password='12345')
        self.stranger = User.objects.create_user(username='plan03_stranger', password='12345')
        self.project = Project.objects.create(name='门禁项目', owner=self.user)
        self.other_project = Project.objects.create(name='外部门禁项目', owner=self.stranger)
        self.client.force_authenticate(user=self.user)

    def make_supervisor(self):
        PlatformAccount.objects.create(user=self.user, role=PlatformAccount.Role.SUPERVISOR)

    # ---- 夹具 ----

    def _suite(self, name='阶段集', case_names=('用例甲',), environment=HOST):
        suite = TestSuite.objects.create(
            project=self.project, name=name, environment=environment, created_by=self.user)
        cases = [UiTestCase.objects.create(
            project=self.project, name=case_name, created_by=self.user)
            for case_name in case_names]
        for case in cases:
            SuiteCase.objects.create(suite=suite, case=case)
        return suite, cases

    def _plan(self, name='门禁计划', status='active'):
        return TestPlan.objects.create(
            project=self.project, name=name, status=status, created_by=self.user)

    def _stage(self, plan, suite, stage_no=1, name='', gate_rule='manual'):
        return PlanStage.objects.create(
            plan=plan, stage_no=stage_no, name=name, suite=suite,
            gate_rule=gate_rule, created_by=self.user)

    def _start(self, plan):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f'/api/v1/ui/plans/{plan.id}/start/')
        return response, PlanRun.objects.get(id=response.data['data']['plan_run']['id'])

    def _stage_run(self, plan_run, stage_no, trigger_source='plan'):
        return (SuiteRun.objects
                .filter(plan_run_id=plan_run.id, stage_no=stage_no,
                        trigger_source=trigger_source)
                .order_by('id').first())

    def _finish_stage(self, suite_run, statuses=None, default='success'):
        """构造阶段真实终态：按 case_id 改报告状态后走聚合（含事务提交后推进）。"""
        statuses = statuses or {}
        for report in TestReport.objects.filter(suite_run=suite_run):
            TestReport.objects.filter(id=report.id).update(
                status=statuses.get(report.case_id, default))
        with self.captureOnCommitCallbacks(execute=True):
            suite_service.recompute_suite_run(suite_run.id)
        suite_run.refresh_from_db()
        return suite_run

    def _make_run(self, suite, run_no, cases, statuses, trigger_source='plan',
                  plan_run_id=None, stage_no=None):
        """直接落一轮已收口集运行（绕过派发，构造合并/重放场景）。"""
        run = SuiteRun.objects.create(
            suite=suite, run_no=run_no, status='running', total=len(cases),
            trigger_source=trigger_source, plan_run_id=plan_run_id, stage_no=stage_no,
            started_at=timezone.now())
        for case in cases:
            TestReport.objects.create(
                project=self.project, case=case, suite_run=run, host=HOST,
                status=statuses.get(case.id, 'success'), trigger_type='batch')
        suite_service.recompute_suite_run(run.id)
        run.refresh_from_db()
        return run

    def _paused_plan_run(self, plan, stage_no=1):
        return PlanRun.objects.create(
            plan=plan, run_no=1, status='paused', current_stage_no=stage_no,
            started_at=timezone.now(), trigger_by=self.user, created_by=self.user)

    # ---- URL ----

    def _detail_url(self, plan_run):
        return f'/api/v1/ui/plan-runs/{plan_run.id}/'

    def _url(self, plan_run, action):
        return f'{self._detail_url(plan_run)}{action.strip("/")}/'


class PlanRetryApiTest(Plan03Base):
    """第 1 组：重跑失败项（状态闸门 / 子集 / 冻结原轮计数 / 二次重跑）。"""

    def _paused_failed_plan(self):
        plan = self._plan()
        suite, cases = self._suite('重跑集', ('通过项', '失败项'))
        self._stage(plan, suite, 1, '阶段一', 'manual')
        response, plan_run = self._start(plan)
        self.assertEqual(response.status_code, 202)
        suite_run = self._stage_run(plan_run, 1)
        self._finish_stage(suite_run, {cases[1].id: 'failed'})
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')
        return plan, suite, cases, plan_run, suite_run

    def test_retry_requires_paused(self):
        plan = self._plan()
        suite, _cases = self._suite('闸门重跑集')
        self._stage(plan, suite, 1, '阶段一', 'manual')
        _response, plan_run = self._start(plan)
        self.assertEqual(plan_run.status, 'running')

        response = self.client.post(self._url(plan_run, 'retry-failed'))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['message'], '当前状态不可重跑')
        self.assertEqual(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, trigger_source='retry').count(), 0)

    def test_retry_terminal_plan_run_409(self):
        plan = self._plan()
        plan_run = PlanRun.objects.create(plan=plan, run_no=1, status='passed')
        response = self.client.post(self._url(plan_run, 'retry-failed'))
        self.assertEqual(response.status_code, 409)

    @patch(DISPATCH)
    def test_retry_without_failed_cases_400(self, mock_dispatch):
        plan = self._plan()
        suite, _cases = self._suite('全过重跑集')
        self._stage(plan, suite, 1, '阶段一', 'manual')
        _response, plan_run = self._start(plan)
        self._finish_stage(self._stage_run(plan_run, 1))

        response = self.client.post(self._url(plan_run, 'retry-failed'))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '当前阶段没有需要重跑的失败用例')

    def test_retry_in_progress_409(self):
        plan, suite, _cases, plan_run, _suite_run = self._paused_failed_plan()
        SuiteRun.objects.create(
            suite=suite, run_no=9, status='running', total=1, trigger_source='retry',
            plan_run_id=plan_run.id, stage_no=1, started_at=timezone.now())

        response = self.client.post(self._url(plan_run, 'retry-failed'))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['message'], '有进行中的重跑')

    def test_db_constraint_blocks_second_active_retry(self):
        plan, suite, _cases, plan_run, _suite_run = self._paused_failed_plan()
        SuiteRun.objects.create(
            suite=suite, run_no=9, status='queued', trigger_source='retry',
            plan_run_id=plan_run.id, stage_no=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SuiteRun.objects.create(
                suite=suite, run_no=10, status='running', trigger_source='retry',
                plan_run_id=plan_run.id, stage_no=1)

    @patch(DISPATCH)
    def test_retry_creates_failed_subset_and_freezes_original(self, mock_dispatch):
        plan, suite, cases, plan_run, suite_run = self._paused_failed_plan()
        before = SuiteRun.objects.get(id=suite_run.id)

        response = self.client.post(self._url(plan_run, 'retry-failed'))

        self.assertEqual(response.status_code, 202)
        data = response.data['data']
        retry_run = SuiteRun.objects.get(id=data['suite_run_id'])
        self.assertEqual(data['run_no'], retry_run.run_no)
        self.assertEqual(data['total'], 1)
        self.assertEqual(retry_run.trigger_source, 'retry')
        self.assertEqual(retry_run.plan_run_id, plan_run.id)
        self.assertEqual(retry_run.stage_no, 1)
        self.assertEqual(retry_run.suite_id, suite.id)
        retried = list(TestReport.objects.filter(suite_run=retry_run)
                       .values_list('case_id', flat=True))
        self.assertEqual(retried, [cases[1].id])
        self.assertEqual(mock_dispatch.call_count, 3)  # 首轮 2 条 + 重跑 1 条

        after = SuiteRun.objects.get(id=suite_run.id)
        for field in ('status', 'total', 'pass_count', 'fail_count', 'blocked_count',
                      'pass_rate', 'duration', 'trigger_source', 'plan_run_id', 'stage_no'):
            self.assertEqual(getattr(after, field), getattr(before, field), field)

    @patch(DISPATCH)
    def test_retry_completion_keeps_manual_paused_and_merges(self, mock_dispatch):
        plan, _suite, cases, plan_run, _suite_run = self._paused_failed_plan()

        response = self.client.post(self._url(plan_run, 'retry-failed'))
        retry_run = SuiteRun.objects.get(id=response.data['data']['suite_run_id'])
        payload_running = self.client.get(self._detail_url(plan_run)).data['data']
        self.assertEqual(payload_running['retry_active']['suite_run_id'], retry_run.id)
        self.assertEqual(payload_running['retry_active']['status'], 'running')

        self._finish_stage(retry_run)

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')
        self.assertIsNone(plan_run.finished_at)
        result = plan_service.stage_result(plan_run.id, 1)
        self.assertEqual(result['total'], 2)
        self.assertEqual(result['pass_count'], 2)
        self.assertEqual(result['fail_count'], 0)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['retry_rounds'], 1)
        self.assertEqual(result['cases'][cases[1].id]['suite_run_id'], retry_run.id)

        payload = self.client.get(self._detail_url(plan_run)).data['data']
        row = payload['stages'][0]
        self.assertEqual(row['total'], 2)
        self.assertEqual(row['pass_count'], 2)
        self.assertEqual(row['status'], 'passed')
        self.assertEqual(row['retry_rounds'], 1)
        self.assertEqual(row['suite_run_id'], retry_run.id)
        self.assertIsNone(payload['retry_active'])
        self.assertEqual(payload['gate_pending']['failed_cases'], [])

    @patch(DISPATCH)
    def test_second_retry_allowed_after_first_terminal(self, mock_dispatch):
        plan, _suite, _cases, plan_run, _suite_run = self._paused_failed_plan()
        first = self.client.post(self._url(plan_run, 'retry-failed'))
        first_run = SuiteRun.objects.get(id=first.data['data']['suite_run_id'])
        self._finish_stage(first_run, default='failed')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')

        second = self.client.post(self._url(plan_run, 'retry-failed'))

        self.assertEqual(second.status_code, 202)
        second_run = SuiteRun.objects.get(id=second.data['data']['suite_run_id'])
        self.assertGreater(second_run.id, first_run.id)
        self.assertNotEqual(second_run.run_no, first_run.run_no)

    def test_retry_missing_plan_run_404_and_forbidden_403(self):
        response = self.client.post('/api/v1/ui/plan-runs/999999/retry-failed/')
        self.assertEqual(response.status_code, 404)

        other_plan = TestPlan.objects.create(
            project=self.other_project, name='外部计划', status='active',
            created_by=self.stranger)
        plan_run = PlanRun.objects.create(
            plan=other_plan, run_no=1, status='paused', current_stage_no=1)
        response = self.client.post(self._url(plan_run, 'retry-failed'))
        self.assertEqual(response.status_code, 403)


class StageMergeTest(Plan03Base):
    """第 2 组：合并计算（按用例取最新 / 失败状态计数 / 报告明细取最新轮次）。"""

    @patch(DISPATCH)
    def test_merge_takes_latest_result_per_case(self, mock_dispatch):
        plan = self._plan()
        suite, cases = self._suite('合并集', ('甲', '乙'))
        self._stage(plan, suite, 1, '阶段一', 'manual')
        _response, plan_run = self._start(plan)
        original = self._stage_run(plan_run, 1)
        self._finish_stage(original, {cases[1].id: 'failed'})
        retry = SuiteRun.objects.create(
            suite=suite, run_no=2, status='queued', total=1, trigger_source='retry',
            plan_run_id=plan_run.id, stage_no=1, started_at=timezone.now())
        report = TestReport.objects.create(
            project=self.project, case=cases[1], suite_run=retry, host=HOST,
            status='success', trigger_type='batch')
        with self.captureOnCommitCallbacks(execute=True):
            suite_service.recompute_suite_run(retry.id)

        result = plan_service.stage_result(plan_run.id, 1)

        self.assertEqual(result['total'], 2)
        self.assertEqual(result['pass_count'], 2)
        self.assertEqual(result['fail_count'], 0)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['last_run_id'], retry.id)
        self.assertEqual(result['cases'][cases[1].id]['report_id'], report.id)
        self.assertEqual(result['cases'][cases[1].id]['trigger_source'], 'retry')

    @patch(DISPATCH)
    def test_merge_counts_blocked_and_timeout(self, mock_dispatch):
        plan = self._plan()
        suite, cases = self._suite('计数集', ('阻断项', '超时项', '通过项'))
        self._stage(plan, suite, 1, '阶段一', 'manual')
        _response, plan_run = self._start(plan)
        original = self._stage_run(plan_run, 1)
        self._finish_stage(original, {cases[0].id: 'blocked', cases[1].id: 'timeout'})

        result = plan_service.stage_result(plan_run.id, 1)
        self.assertEqual(result['blocked_count'], 1)
        self.assertEqual(result['fail_count'], 1)
        self.assertEqual(result['pass_count'], 1)
        self.assertEqual(result['status'], 'partial')

        payload = self.client.get(self._detail_url(plan_run)).data['data']
        failed_cases = payload['gate_pending']['failed_cases']
        self.assertEqual({row['case_id'] for row in failed_cases},
                         {cases[0].id, cases[1].id})
        self.assertEqual(
            {row['case_id']: row['status_display'] for row in failed_cases},
            {cases[0].id: '前置失败', cases[1].id: '超时'})

    @patch(DISPATCH)
    def test_retry_still_failing_keeps_partial(self, mock_dispatch):
        plan = self._plan()
        suite, cases = self._suite('仍败集', ('甲', '乙'))
        self._stage(plan, suite, 1, '阶段一', 'manual')
        _response, plan_run = self._start(plan)
        self._finish_stage(self._stage_run(plan_run, 1), {cases[1].id: 'failed'})
        retry = SuiteRun.objects.create(
            suite=suite, run_no=2, status='queued', total=1, trigger_source='retry',
            plan_run_id=plan_run.id, stage_no=1, started_at=timezone.now())
        TestReport.objects.create(
            project=self.project, case=cases[1], suite_run=retry, host=HOST,
            status='failed', trigger_type='batch',
            error_info={'reason': 'assert', 'message': '断言失败：金额不符'})
        with self.captureOnCommitCallbacks(execute=True):
            suite_service.recompute_suite_run(retry.id)

        result = plan_service.stage_result(plan_run.id, 1)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['fail_count'], 1)
        self.assertEqual(result['cases'][cases[1].id]['error_message'], '断言失败：金额不符')

        report = self.client.get(self._url(plan_run, 'report/'), {'page_size': 10}).data['data']
        row = next(item for item in report['cases']['results']
                   if item['case_id'] == cases[1].id)
        self.assertEqual(row['last_suite_run_id'], retry.id)
        self.assertEqual(row['trigger_source'], 'retry')
        self.assertEqual(row['trigger_source_display'], '失败重试')
        self.assertEqual(row['status_display'], '失败')


class GateReplayTest(Plan03Base):
    """第 3 组：重跑收口后重放门禁（strict / auto / manual）。"""

    def _paused_with_retry(self, gate_rule, retry_status):
        plan = self._plan()
        suite, cases = self._suite('重放集', ('甲',))
        suite2, _cases2 = self._suite('重放集二', ('乙',))
        self._stage(plan, suite, 1, '阶段一', gate_rule)
        self._stage(plan, suite2, 2, '阶段二', 'strict')
        plan_run = self._paused_plan_run(plan)
        self._make_run(suite, 1, cases, {cases[0].id: 'failed'},
                       plan_run_id=plan_run.id, stage_no=1)
        retry = self._make_run(
            suite, 2, cases, {cases[0].id: retry_status},
            trigger_source='retry', plan_run_id=plan_run.id, stage_no=1)
        return plan, plan_run, retry, _cases2

    @patch(DISPATCH)
    def test_strict_replay_fails_when_merged_still_failed(self, mock_dispatch):
        _plan, plan_run, retry, _cases = self._paused_with_retry('strict', 'failed')

        plan_service.handle_stage_finished(retry.id)

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'failed')
        self.assertIn('阶段 1', plan_run.error)
        self.assertIn('严格阻断', plan_run.error)
        self.assertIsNotNone(plan_run.finished_at)
        self.assertFalse(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, stage_no=2).exists())

    @patch(DISPATCH)
    def test_auto_replay_advances_to_next_stage(self, mock_dispatch):
        _plan, plan_run, retry, _cases = self._paused_with_retry('auto', 'success')

        plan_service.handle_stage_finished(retry.id)

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'running')
        self.assertEqual(plan_run.current_stage_no, 2)
        self.assertTrue(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, stage_no=2).exists())
        self.assertEqual(mock_dispatch.call_count, 1)

    @patch(DISPATCH)
    def test_manual_replay_keeps_paused_with_merged_counts(self, mock_dispatch):
        _plan, plan_run, retry, _cases = self._paused_with_retry('manual', 'success')

        plan_service.handle_stage_finished(retry.id)

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')
        self.assertEqual(plan_run.current_stage_no, 1)
        self.assertIsNone(plan_run.finished_at)
        payload = self.client.get(self._detail_url(plan_run)).data['data']
        self.assertTrue(payload['gate_pending']['passed'])
        self.assertEqual(payload['stages'][0]['retry_rounds'], 1)
        self.assertFalse(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, stage_no=2).exists())

    @patch(DISPATCH)
    def test_late_retry_after_continue_is_ignored(self, mock_dispatch):
        plan, plan_run, retry, _cases = self._paused_with_retry('manual', 'failed')
        plan_run.status = 'running'
        plan_run.current_stage_no = 2
        plan_run.save(update_fields=['status', 'current_stage_no'])

        plan_service.handle_stage_finished(retry.id)

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'running')
        self.assertEqual(plan_run.current_stage_no, 2)


class ConditionalContinueTest(Plan03Base):
    """第 4 组：带条件继续（集合校验 / 推进 / conditional 终态 / 留痕 / 重跑中 409）。"""

    def setUp(self):
        super().setUp()
        self.make_supervisor()

    def _paused_with_failures(self, failing=('甲', '乙'), passing=('丙',)):
        plan = self._plan()
        suite, cases = self._suite('条件集', tuple(failing) + tuple(passing))
        self._stage(plan, suite, 1, '阶段一', 'manual')
        _response, plan_run = self._start(plan)
        statuses = {case.id: 'failed' for case in cases[:len(failing)]}
        self._finish_stage(self._stage_run(plan_run, 1), statuses)
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')
        return plan, cases, plan_run

    def _submit(self, plan_run, case_ids):
        return self.client.post(
            self._url(plan_run, 'continue-conditional'),
            {'known_issue_case_ids': case_ids}, format='json')

    @patch(DISPATCH)
    def test_project_member_cannot_approve_conditional_gate(self, mock_dispatch):
        _plan, cases, plan_run = self._paused_with_failures(failing=('甲',), passing=())
        member = User.objects.create_user(username='plan03_member', password='12345')
        self.project.members.add(member)

        self.client.force_authenticate(user=member)
        denied = self._submit(plan_run, [cases[0].id])

        self.assertEqual(denied.status_code, 403)
        plan_run.refresh_from_db()
        self.assertEqual((plan_run.status, plan_run.known_issues), ('paused', []))

    @patch(DISPATCH)
    def test_conditional_requires_full_failed_set(self, mock_dispatch):
        _plan, cases, plan_run = self._paused_with_failures()
        failed_ids = [cases[0].id, cases[1].id]

        empty = self._submit(plan_run, [])
        missing = self._submit(plan_run, [failed_ids[0]])
        extra = self._submit(plan_run, failed_ids + [cases[2].id])

        self.assertEqual(empty.status_code, 400)
        self.assertEqual(empty.data['message'], '请选择需要标记为已知问题的用例')
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(missing.data['message'], '已知问题必须覆盖当前阶段全部失败项')
        self.assertEqual(extra.status_code, 400)
        self.assertEqual(extra.data['message'], '已知问题必须覆盖当前阶段全部失败项')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')
        self.assertEqual(plan_run.known_issues, [])

    def test_conditional_bad_payload_400(self):
        _plan, _cases, plan_run = self._paused_with_failures(failing=('甲',), passing=())
        response = self.client.post(
            self._url(plan_run, 'continue-conditional'),
            {'known_issue_case_ids': 'not-a-list'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], '参数错误')

    @patch(DISPATCH)
    def test_conditional_rejects_deleted_case_failure(self, mock_dispatch):
        """用例已删除（case_id=NULL）的失败项无法登记已知问题：明确 400 而非参数错误。"""
        _plan, cases, plan_run = self._paused_with_failures(failing=('甲', '乙'))
        TestReport.objects.filter(
            case_id=cases[1].id, suite_run__plan_run_id=plan_run.id).update(case=None)

        response = self._submit(plan_run, [cases[0].id])

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data['message'],
            '存在已删除用例的失败项，无法登记已知问题，请重跑或终止')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')
        self.assertEqual(plan_run.known_issues, [])

    @patch(DISPATCH)
    def test_conditional_advances_and_records_known_issues(self, mock_dispatch):
        plan, cases, plan_run = self._paused_with_failures()
        suite2, _cases2 = self._suite('条件集二', ('后续',))
        self._stage(plan, suite2, 2, '阶段二', 'auto')

        response = self._submit(plan_run, [cases[0].id, cases[1].id])

        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['plan_run']['status'], 'running')
        self.assertEqual(data['plan_run']['current_stage_no'], 2)
        self.assertEqual(data['known_issues_total'], 2)
        self.assertEqual([row['known_issue_count'] for row in data['stages']], [2, 0])
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'running')
        self.assertEqual(len(plan_run.known_issues), 2)
        entry = plan_run.known_issues[0]
        self.assertEqual(entry['stage_no'], 1)
        self.assertEqual(entry['case_id'], cases[0].id)
        self.assertEqual(entry['case_name'], cases[0].name)
        self.assertEqual(entry['status'], 'failed')
        self.assertEqual(entry['marked_by'], 'plan03_owner')
        self.assertTrue(entry['marked_at'])
        self.assertTrue(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, stage_no=2).exists())

    @patch(DISPATCH)
    def test_conditional_on_last_stage_finishes_conditional(self, mock_dispatch):
        _plan, cases, plan_run = self._paused_with_failures(failing=('甲',), passing=('乙',))

        response = self._submit(plan_run, [cases[0].id])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['plan_run']['status'], 'conditional')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'conditional')
        self.assertEqual(plan_run.error, '')
        self.assertIsNotNone(plan_run.finished_at)

    @patch(DISPATCH)
    def test_known_issue_then_later_strict_failure_is_failed(self, mock_dispatch):
        plan, cases, plan_run = self._paused_with_failures(failing=('甲',), passing=('乙',))
        suite2, cases2 = self._suite('条件集二', ('后续',))
        self._stage(plan, suite2, 2, '阶段二', 'strict')

        self._submit(plan_run, [cases[0].id])
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'running')

        self._finish_stage(self._stage_run(plan_run, 2), {cases2[0].id: 'failed'})

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'failed')
        self.assertIn('严格阻断', plan_run.error)

    def test_conditional_blocked_by_active_retry(self):
        _plan, cases, plan_run = self._paused_with_failures(failing=('甲',), passing=())
        suite = SuiteRun.objects.get(plan_run_id=plan_run.id, stage_no=1).suite
        SuiteRun.objects.create(
            suite=suite, run_no=5, status='running', total=1, trigger_source='retry',
            plan_run_id=plan_run.id, stage_no=1, started_at=timezone.now())

        response = self._submit(plan_run, [cases[0].id])

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['message'], '有进行中的重跑')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')

    def test_continue_is_blocked_by_active_retry(self):
        _plan, _cases, plan_run = self._paused_with_failures(failing=('甲',), passing=())
        suite = SuiteRun.objects.get(plan_run_id=plan_run.id, stage_no=1).suite
        SuiteRun.objects.create(
            suite=suite, run_no=5, status='queued', total=1, trigger_source='retry',
            plan_run_id=plan_run.id, stage_no=1)

        response = self.client.post(self._url(plan_run, 'continue/'))

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['message'], '有进行中的重跑')


class AbortPlanRunTest(Plan03Base):
    """第 5 组：终止（状态校验 / 操作人留痕 / abort 后迟到回传不推进）。"""

    @patch(DISPATCH)
    def test_abort_running_plan_run(self, mock_dispatch):
        plan = self._plan()
        suite, _cases = self._suite('终止集')
        self._stage(plan, suite, 1, '阶段一', 'auto')
        _response, plan_run = self._start(plan)

        response = self.client.post(self._url(plan_run, 'abort'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['plan_run']['status'], 'aborted')
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'aborted')
        self.assertEqual(plan_run.aborted_by_id, self.user.id)
        self.assertIsNotNone(plan_run.finished_at)

    @patch(DISPATCH)
    def test_abort_paused_plan_run(self, mock_dispatch):
        plan = self._plan()
        suite, _cases = self._suite('终止集二')
        self._stage(plan, suite, 1, '阶段一', 'manual')
        _response, plan_run = self._start(plan)
        self._finish_stage(self._stage_run(plan_run, 1))
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'paused')

        response = self.client.post(self._url(plan_run, 'abort'))

        self.assertEqual(response.status_code, 200)
        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'aborted')
        self.assertEqual(plan_run.aborted_by_id, self.user.id)

    def test_abort_terminal_plan_run_409(self):
        plan = self._plan()
        for run_status in ('passed', 'conditional', 'aborted'):
            PlanRun.objects.filter(plan=plan).delete()
            plan_run = PlanRun.objects.create(
                plan=plan, run_no=1, status=run_status, finished_at=timezone.now())
            response = self.client.post(self._url(plan_run, 'abort'))
            self.assertEqual(response.status_code, 409, run_status)
            self.assertEqual(response.data['message'], '当前状态不可终止')

    @patch(DISPATCH)
    def test_abort_ignores_late_stage_finish(self, mock_dispatch):
        plan = self._plan()
        suite1, cases1 = self._suite('迟到集一')
        suite2, _cases2 = self._suite('迟到集二')
        self._stage(plan, suite1, 1, '阶段一', 'strict')
        self._stage(plan, suite2, 2, '阶段二', 'strict')
        _response, plan_run = self._start(plan)
        stage1 = self._stage_run(plan_run, 1)

        self.client.post(self._url(plan_run, 'abort'))
        self._finish_stage(stage1, {cases1[0].id: 'success'})

        plan_run.refresh_from_db()
        self.assertEqual(plan_run.status, 'aborted')
        self.assertEqual(plan_run.current_stage_no, 1)
        self.assertFalse(
            SuiteRun.objects.filter(plan_run_id=plan_run.id, stage_no=2).exists())


class PlanReportApiTest(Plan03Base):
    """第 6 组：验收报告（合并概览 / 用例矩阵 / 已知问题 / 分页 / 非终态 / 403/404）。"""

    def _planned_run(self, status='conditional'):
        plan = self._plan()
        suite1, cases1 = self._suite('报告集一', ('甲', '乙'))
        suite2, cases2 = self._suite('报告集二', ('丙',))
        self._stage(plan, suite1, 1, '阶段一', 'manual')
        self._stage(plan, suite2, 2, '阶段二', 'strict')
        plan_run = PlanRun.objects.create(
            plan=plan, run_no=1, status=status, current_stage_no=2,
            started_at=timezone.now(), finished_at=timezone.now(),
            trigger_by=self.user, error='')
        first = self._make_run(suite1, 1, cases1, {cases1[1].id: 'failed'},
                               plan_run_id=plan_run.id, stage_no=1)
        retry = self._make_run(suite1, 2, cases1[:1], {},
                               trigger_source='retry', plan_run_id=plan_run.id, stage_no=1)
        self._make_run(suite2, 2, cases2, {}, plan_run_id=plan_run.id, stage_no=2)
        return plan, cases1, cases2, plan_run, first, retry

    @patch(DISPATCH)
    def test_report_merges_stages_and_flags_known_issues(self, mock_dispatch):
        _plan, cases1, cases2, plan_run, _first, retry = self._planned_run()
        plan_run.known_issues = [{
            'stage_no': 1, 'case_id': cases1[1].id, 'case_name': cases1[1].name,
            'status': 'failed', 'marked_by': 'plan03_owner',
            'marked_at': timezone.now().isoformat(),
        }]
        plan_run.save(update_fields=['known_issues'])

        data = self.client.get(self._url(plan_run, 'report/')).data['data']

        self.assertFalse(data['incomplete'])
        self.assertEqual(data['plan']['id'], plan_run.plan_id)
        self.assertEqual(data['plan_run']['known_issues_total'], 1)
        self.assertEqual([row['stage_no'] for row in data['stages']], [1, 2])
        first_stage = data['stages'][0]
        self.assertEqual(first_stage['total'], 2)
        self.assertEqual(first_stage['retry_rounds'], 1)
        self.assertEqual(first_stage['known_issue_count'], 1)
        self.assertEqual(first_stage['last_suite_run_id'], retry.id)
        self.assertEqual(first_stage['status_display'], '部分通过')
        self.assertEqual(data['stages'][1]['last_suite_run_id'],
                         SuiteRun.objects.get(plan_run_id=plan_run.id, stage_no=2).id)

        self.assertEqual(data['cases']['total'], 3)
        rows = {row['case_name']: row for row in data['cases']['results']}
        self.assertTrue(rows['乙']['known_issue'])
        self.assertFalse(rows['甲']['known_issue'])
        self.assertEqual(rows['乙']['status'], 'failed')
        self.assertEqual(rows['甲']['last_suite_run_id'], retry.id)
        self.assertEqual(len(data['known_issues']), 1)

    @patch(DISPATCH)
    def test_report_paginates_cases(self, mock_dispatch):
        _plan, _cases1, _cases2, plan_run, _first, _retry = self._planned_run()

        first_page = self.client.get(
            self._url(plan_run, 'report/'), {'page': 1, 'page_size': 2}).data['data']
        second_page = self.client.get(
            self._url(plan_run, 'report/'), {'page': 2, 'page_size': 2}).data['data']

        self.assertEqual(first_page['cases']['total'], 3)
        self.assertEqual(first_page['cases']['page'], 1)
        self.assertEqual(first_page['cases']['page_size'], 2)
        self.assertEqual(len(first_page['cases']['results']), 2)
        self.assertEqual(len(second_page['cases']['results']), 1)

    def test_report_incomplete_for_active_run(self):
        plan = self._plan()
        suite, _cases = self._suite('进行中集')
        self._stage(plan, suite, 1, '阶段一', 'auto')
        plan_run = PlanRun.objects.create(
            plan=plan, run_no=1, status='running', current_stage_no=1,
            started_at=timezone.now())

        data = self.client.get(self._url(plan_run, 'report/')).data['data']

        self.assertTrue(data['incomplete'])
        self.assertEqual(data['stages'][0]['status'], 'pending')
        self.assertEqual(data['stages'][0]['status_display'], '待执行')

    def test_report_forbidden_and_missing(self):
        other_plan = TestPlan.objects.create(
            project=self.other_project, name='外部报告计划', status='active',
            created_by=self.stranger)
        plan_run = PlanRun.objects.create(
            plan=other_plan, run_no=1, status='passed', finished_at=timezone.now())
        self.assertEqual(
            self.client.get(self._url(plan_run, 'report/')).status_code, 403)
        self.assertEqual(
            self.client.get('/api/v1/ui/plan-runs/999999/report/').status_code, 404)

    def test_build_report_without_paging_returns_all_cases(self):
        _plan, _cases1, _cases2, plan_run, _first, _retry = self._planned_run()
        report = plan_report.build_plan_report(plan_run)
        self.assertEqual(report['cases']['total'], 3)
        self.assertEqual(len(report['cases']['results']), 3)


class PlanExportApiTest(Plan03Base):
    """第 7 组：导出（word 前缀 PK / pdf 渲染 patch / 非终态 409 / 非法 format 400）。"""

    def _terminal_run(self, status='passed'):
        plan = self._plan()
        suite, cases = self._suite('导出集', ('甲',))
        self._stage(plan, suite, 1, '阶段一', 'manual')
        plan_run = PlanRun.objects.create(
            plan=plan, run_no=1, status=status, current_stage_no=1,
            started_at=timezone.now(), finished_at=timezone.now(), trigger_by=self.user)
        self._make_run(suite, 1, cases, {}, plan_run_id=plan_run.id, stage_no=1)
        return plan_run, cases

    def test_export_word_returns_docx_stream(self):
        plan_run, _cases = self._terminal_run()

        response = self.client.get(self._url(plan_run, 'export/'), {'format': 'word'})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b'PK'))
        self.assertEqual(
            response['Content-Type'],
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document')
        self.assertIn('attachment;', response['Content-Disposition'])
        self.assertIn(f'plan_run_{plan_run.id}_', response['Content-Disposition'])
        self.assertIn('.docx', response['Content-Disposition'])

    @patch(RENDER_PDF)
    def test_export_pdf_uses_renderer(self, mock_render):
        mock_render.return_value = b'%PDF-1.4 mock'
        plan_run, _cases = self._terminal_run(status='conditional')

        response = self.client.get(self._url(plan_run, 'export/'), {'format': 'pdf'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(mock_render.call_count, 1)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))
        self.assertIn('.pdf', response['Content-Disposition'])

    def test_export_non_terminal_409(self):
        plan = self._plan()
        suite, _cases = self._suite('导出集二')
        self._stage(plan, suite, 1, '阶段一', 'auto')
        for run_status in ('running', 'paused'):
            PlanRun.objects.filter(plan=plan).delete()
            plan_run = PlanRun.objects.create(
                plan=plan, run_no=1, status=run_status, current_stage_no=1,
                started_at=timezone.now())
            for export_format in ('word', 'pdf'):
                response = self.client.get(
                    self._url(plan_run, 'export/'), {'format': export_format})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.data['message'], '计划尚未结束，暂不能导出')

    def test_export_invalid_format_400(self):
        plan_run, _cases = self._terminal_run()
        for value in ('', 'excel'):
            params = {'format': value} if value else {}
            response = self.client.get(self._url(plan_run, 'export/'), params)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.data['message'], '导出格式仅支持 word 或 pdf')

    def test_export_forbidden_and_missing(self):
        other_plan = TestPlan.objects.create(
            project=self.other_project, name='外部导出计划', status='active',
            created_by=self.stranger)
        plan_run = PlanRun.objects.create(
            plan=other_plan, run_no=1, status='passed', finished_at=timezone.now())
        self.assertEqual(self.client.get(
            self._url(plan_run, 'export/'), {'format': 'word'}).status_code, 403)
        self.assertEqual(self.client.get(
            '/api/v1/ui/plan-runs/999999/export/', {'format': 'word'}).status_code, 404)

    def test_report_html_escapes_user_content(self):
        plan_run, _cases = self._terminal_run()
        plan_run.plan.name = '<script>alert(1)</script>'
        plan_run.plan.save(update_fields=['name'])

        html = plan_report._render_html(plan_report.build_plan_report(plan_run))

        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)
        self.assertNotIn('<script>alert(1)</script>', html)


class RetryRoundDiffTest(Plan03Base):
    """第 8 组 BR-7：重跑轮次的 diff 相对原轮（fixed / persist_fail）。"""

    def test_retry_round_diff_against_original(self):
        suite, cases = self._suite('差异集', ('甲', '乙', '丙'))
        original = self._make_run(
            suite, 1, cases,
            {cases[1].id: 'failed', cases[2].id: 'blocked'})
        retry = self._make_run(
            suite, 2, cases[1:],
            {cases[1].id: 'success', cases[2].id: 'failed'},
            trigger_source='retry')

        suite_report.attach_diffs(suite, [original, retry])

        self.assertIsNone(original.diff)
        self.assertEqual(retry.diff, {'new_fail': 0, 'fixed': 1, 'persist_fail': 1})


class RetryServiceGuardTest(Plan03Base):
    """服务层补充：直接调用 retry/conditional 的状态守卫（端点之外的入口一致性）。"""

    @patch(DISPATCH)
    def test_retry_service_rejects_non_paused(self, mock_dispatch):
        plan = self._plan()
        suite, _cases = self._suite('服务守卫集')
        self._stage(plan, suite, 1, '阶段一', 'manual')
        _response, plan_run = self._start(plan)

        with self.assertRaises(plan_service.PlanRunStateError):
            plan_service.retry_failed_stage(plan_run, user=self.user)

    @patch(DISPATCH)
    def test_retry_service_rejects_empty_failed_set(self, mock_dispatch):
        plan = self._plan()
        suite, _cases = self._suite('服务守卫集二')
        self._stage(plan, suite, 1, '阶段一', 'manual')
        _response, plan_run = self._start(plan)
        self._finish_stage(self._stage_run(plan_run, 1))
        plan_run.refresh_from_db()

        with self.assertRaises(ValidationError):
            plan_service.retry_failed_stage(plan_run, user=self.user)

    @patch(DISPATCH)
    def test_conditional_service_rejects_non_paused(self, mock_dispatch):
        plan = self._plan()
        suite, _cases = self._suite('服务守卫集三')
        self._stage(plan, suite, 1, '阶段一', 'manual')
        _response, plan_run = self._start(plan)

        with self.assertRaises(plan_service.PlanRunStateError):
            plan_service.continue_conditional(plan_run, user=self.user, case_ids=[1])
