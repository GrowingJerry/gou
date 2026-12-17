"""#40/#41 前置上下文跨进程传递（变量 + 登录态会话）后端测试。

覆盖：report_result 收 extracted_vars/session_state 落库与终态守卫不冲突；
编排全链（前置 run 带变量+会话导出 → 主用例任务 dict 含注入 → 派发后前置导出即焚）；
同名变量按 pre_cases 顺序后者覆盖；前置失败不带出；无导出零回归（任务 dict 不带）；
_execute_task 临时文件下发（pre_context.json + --pre-context-file，Popen 不带 env）；
pre_context.json 随终态删除（transition_status 钩子 + cleanup_stale_runs 旁路清导出）；
blocked/abort/异常三出口的导出即焚；P5 空壳导出不采用（不挤 AuthProfile）；
同步路径 run_with_pre_cases 透传注入参数并即焚；
TestCaseSerializer 的 export_session_state 读写（#41 用例开关）。
"""
import hashlib
import json
import shutil
from pathlib import Path
from queue import Queue
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.models import TestReport
from apps.ui_auto.serializers import TestCaseSerializer
from apps.ui_auto.services import pre_case_runner
from apps.ui_auto.services.execution import ExecutionService
from apps.ui_auto.services.execution_queue import ExecutionQueue, executor

HOST = 'https://example.com'
RUNNER = 'apps.ui_auto.services.pre_case_runner'
REPORTS_DIR = Path(settings.BASE_DIR) / 'client_runtime' / 'reports'


def _new_queue():
    """独立队列实例（不触碰全局单例线程），与 test_execution_queue 同形。"""
    q = object.__new__(ExecutionQueue)
    q._initialized = False
    q.__init__()
    q.max_concurrent = 2
    return q


def _write_pre_context(run_id, content=None):
    """在真实 reports 目录落一份 pre_context.json（测试结束由调用方清理）。"""
    ctx = REPORTS_DIR / f'run_{run_id}' / 'pre_context.json'
    ctx.parent.mkdir(parents=True, exist_ok=True)
    ctx.write_text(json.dumps(content or {'injected_vars': {'k': 'v'}}, ensure_ascii=False),
                   encoding='utf-8')
    return ctx


class ReportResultPreContextTest(TestCase):
    """report_result：extracted_vars / session_state 随结果落库；终态守卫不覆盖。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='前置登录', created_by=self.user)
        self.raw_token = 'test-token-123'
        ApiToken.objects.create(
            token_hash=hashlib.sha256(self.raw_token.encode()).hexdigest(),
            project=self.project, subsystem='ui', is_active=True,
            expired_at=timezone.now() + timezone.timedelta(days=90),
        )
        self.client = APIClient()
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = self.raw_token

    def _post_result(self, run_id, **extra):
        payload = {'total': 1, 'passed': 1, 'failed': 0, **extra}
        return self.client.post(f'/api/v1/ui/client/runs/{run_id}/result/',
                                payload, format='json')

    def test_report_result_stores_extracted_vars_and_session_state(self):
        """回传带 extracted_vars/session_state → 落库 TestReport 对应字段"""
        report = ExecutionService.create_run(self.case.id, HOST)
        response = self._post_result(
            report.id,
            extracted_vars={'order_no': 'A-1001'},
            session_state={'cookies': [{'name': 'sid', 'value': 'x'}], 'origins': []},
        )
        self.assertEqual(response.status_code, 200)
        report.refresh_from_db()
        self.assertEqual(report.status, 'success')
        self.assertEqual(report.extracted_vars, {'order_no': 'A-1001'})
        self.assertEqual(report.session_state_export,
                         {'cookies': [{'name': 'sid', 'value': 'x'}], 'origins': []})

    def test_report_result_stores_chain_vars_under_reserved_key(self):
        """#105：回传 chain_vars → extracted_vars.__chain__（不污染 {{var.x}} 命名空间）"""
        report = ExecutionService.create_run(self.case.id, HOST)
        response = self._post_result(
            report.id,
            extracted_vars={'order_no': 'A-1'},
            chain_vars={'uname': 'u_123'},
        )
        self.assertEqual(response.status_code, 200)
        report.refresh_from_db()
        self.assertEqual(report.extracted_vars,
                         {'order_no': 'A-1', '__chain__': {'uname': 'u_123'}})

    def test_report_result_without_new_fields_zero_regression(self):
        """零回归：不带新字段的回传 → 两字段保持 NULL"""
        report = ExecutionService.create_run(self.case.id, HOST)
        response = self._post_result(report.id)
        self.assertEqual(response.status_code, 200)
        report.refresh_from_db()
        self.assertEqual(report.status, 'success')
        self.assertIsNone(report.extracted_vars)
        self.assertIsNone(report.session_state_export)

    def test_report_result_ignores_non_dict_payload(self):
        """畸形形态（非 JSON 对象）忽略不报错，结果照常落库"""
        report = ExecutionService.create_run(self.case.id, HOST)
        response = self._post_result(report.id, extracted_vars='oops',
                                     session_state=[1, 2])
        self.assertEqual(response.status_code, 200)
        report.refresh_from_db()
        self.assertEqual(report.status, 'success')
        self.assertIsNone(report.extracted_vars)
        self.assertIsNone(report.session_state_export)

    def test_terminal_report_not_overwritten(self):
        """终态守卫不动：已终态报告的迟到回传只收数据不改状态，新字段也不落"""
        report = ExecutionService.create_run(self.case.id, HOST)
        ExecutionService.transition_status(report.id, 'running')
        ExecutionService.transition_status(report.id, 'failed')
        response = self._post_result(
            report.id, extracted_vars={'order_no': 'A-1001'},
            session_state={'cookies': []})
        self.assertEqual(response.status_code, 200)
        self.assertIn('已终态', response.data['message'])
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')  # 未被复活覆盖
        self.assertIsNone(report.extracted_vars)
        self.assertIsNone(report.session_state_export)


class OrchestrationPreContextTest(TestCase):
    """编排全链：成功前置的变量/会话注入主用例任务 dict，派发后导出即焚。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.pre1 = UiTestCase.objects.create(
            project=self.project, name='前置1', created_by=self.user)
        self.pre2 = UiTestCase.objects.create(
            project=self.project, name='前置2', created_by=self.user,
            export_session_state=True)
        self.case = UiTestCase.objects.create(
            project=self.project, name='本用例', created_by=self.user)

    def _new_main_report(self, pre_ids):
        self.case.pre_cases = pre_ids
        self.case.save(update_fields=['pre_cases'])
        return ExecutionService.create_run(self.case.id, HOST, created_by=self.user)

    def _run_orchestration(self, report, pre_outcomes):
        """同步驱动编排：fake_enqueue 把前置 run 置 success 并落变量/导出，
        主 run 不翻动（断言 enqueue kwargs）。pre_outcomes: {case_id: dict 更新值}"""
        enqueued = {}

        def fake_enqueue(run_id, case_id, host, **kwargs):
            enqueued[case_id] = {'run_id': run_id, 'kwargs': kwargs}
            if case_id in pre_outcomes:
                TestReport.objects.filter(id=run_id).update(
                    status='success', finished_at=timezone.now(), **pre_outcomes[case_id])

        with patch.object(executor, 'enqueue', side_effect=fake_enqueue), \
                patch(f'{RUNNER}.generate_token', return_value='pre-tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            executor._run_orchestration(report.id, self.case.id, HOST, user_id=self.user.id)
        return enqueued

    def test_vars_merged_in_order_and_session_injected_then_purged(self):
        """全链：两前置变量按序合并（同名后者覆盖）+ 会话导出注入 + 派发后前置导出清空"""
        report = self._new_main_report([self.pre1.id, self.pre2.id])
        pre2_state = {'cookies': [{'name': 'sid', 'value': 's2'}], 'origins': []}
        enqueued = self._run_orchestration(report, {
            self.pre1.id: {'extracted_vars': {'order_no': 'A-1', 'shared': 'p1'},
                           'session_state_export': {'cookies': [{'name': 'sid', 'value': 's1'}]}},
            self.pre2.id: {'extracted_vars': {'shared': 'p2', 'token_id': 7},
                           'session_state_export': pre2_state},
        })

        main = enqueued[self.case.id]
        # #40：按 pre_cases 顺序合并，同名后者覆盖
        self.assertEqual(main['kwargs']['injected_vars'],
                         {'order_no': 'A-1', 'shared': 'p2', 'token_id': 7})
        # #41：取顺序上最近一个成功且有导出的前置（pre2）
        self.assertEqual(main['kwargs']['pre_session_state'], pre2_state)
        # 派发后前置 run 的导出即焚（含未被消费的 pre1 导出，一并清空）
        for pre in (self.pre1, self.pre2):
            pre_report = TestReport.objects.get(
                case_id=pre.id, status='success')
            self.assertIsNone(pre_report.session_state_export)
            self.assertIsNotNone(pre_report.extracted_vars)  # 变量不清，供报告溯源

    def test_no_export_zero_regression(self):
        """前置无变量无导出 → 主用例任务 dict 不带注入（None，不写上下文文件）"""
        report = self._new_main_report([self.pre1.id])
        enqueued = self._run_orchestration(report, {self.pre1.id: {}})
        main = enqueued[self.case.id]
        self.assertIsNone(main['kwargs']['injected_vars'])
        self.assertIsNone(main['kwargs']['pre_session_state'])
        self.assertIsNone(TestReport.objects.get(case_id=self.pre1.id).extracted_vars)

    def test_pre_failed_blocks_main_without_context(self):
        """前置失败 → 主报告 blocked 留痕，本用例不入队（变量/会话不带出）"""
        report = self._new_main_report([self.pre1.id, self.pre2.id])

        def fake_enqueue(run_id, case_id, host, **kwargs):
            TestReport.objects.filter(id=run_id).update(
                status='failed', finished_at=timezone.now(),
                extracted_vars={'order_no': 'X'},  # 失败前置即便留了变量也不消费
                session_state_export={'cookies': []})

        with patch.object(executor, 'enqueue', side_effect=fake_enqueue) as mock_enqueue, \
                patch(f'{RUNNER}.generate_token', return_value='pre-tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            executor._run_orchestration(report.id, self.case.id, HOST, user_id=self.user.id)

        self.assertEqual(mock_enqueue.call_count, 1)  # 仅 pre1 入队，pre2 与本用例未跑
        report.refresh_from_db()
        self.assertEqual(report.status, 'blocked')
        self.assertEqual(report.pre_runs[0]['status'], 'failed')

    def test_collect_pre_context_skips_missing_runs(self):
        """防御：留痕缺 run_id / 行被删 → 跳过不炸（返回 None 零回归）"""
        injected, session, chain_vars = executor._collect_pre_context([
            {'run_id': None, 'case_id': 1, 'status': 'failed'},
            {'run_id': 999999, 'case_id': 2, 'status': 'success'},
        ])
        self.assertIsNone(injected)
        self.assertIsNone(session)
        self.assertIsNone(chain_vars)

    def test_chain_vars_split_from_extracted_vars(self):
        """#105：extracted_vars.__chain__ 拆为 chain_vars，不混入 injected_vars"""
        report = self._new_main_report([self.pre1.id, self.pre2.id])
        enqueued = self._run_orchestration(report, {
            self.pre1.id: {'extracted_vars': {
                'order_no': 'A-1', '__chain__': {'uname': 'u_1'}}},
            self.pre2.id: {'extracted_vars': {
                'token_id': 7, '__chain__': {'uname': 'u_2', 'other': 'x'}}},
        })
        main = enqueued[self.case.id]
        self.assertEqual(main['kwargs']['injected_vars'],
                         {'order_no': 'A-1', 'token_id': 7})
        self.assertEqual(main['kwargs']['chain_vars'], {'uname': 'u_2', 'other': 'x'})

    def test_chain_vars_empty_value_does_not_override(self):
        """2026-10-24 拍板：空值/纯空白不生成 key、不覆盖前序同名值。"""
        report = self._new_main_report([self.pre1.id, self.pre2.id])
        enqueued = self._run_orchestration(report, {
            self.pre1.id: {'extracted_vars': {
                '__chain__': {'uname': 'u_1', 'keep': 'k'}}},
            self.pre2.id: {'extracted_vars': {
                '__chain__': {'uname': '', 'blank': '   ', 'other': 'x'}}},
        })
        main = enqueued[self.case.id]
        self.assertEqual(main['kwargs']['chain_vars'],
                         {'uname': 'u_1', 'keep': 'k', 'other': 'x'})

    def test_chain_vars_same_key_later_non_empty_wins(self):
        """同名 key 后者覆盖前者（链内顺序即优先级），空值不覆盖。"""
        report = self._new_main_report([self.pre1.id, self.pre2.id])
        enqueued = self._run_orchestration(report, {
            self.pre1.id: {'extracted_vars': {'__chain__': {'uname': 'u_1'}}},
            self.pre2.id: {'extracted_vars': {'__chain__': {'uname': 'u_2'}}},
        })
        self.assertEqual(enqueued[self.case.id]['kwargs']['chain_vars'], {'uname': 'u_2'})

    def test_empty_shell_export_not_adopted(self):
        """审核 P5：空壳 {'cookies': [], 'origins': []} 不算登录态——不挤掉 AuthProfile；
        继续向前找最近的非空壳导出"""
        empty_shell = {'cookies': [], 'origins': []}
        # 仅空壳 → 不采用
        report = self._new_main_report([self.pre2.id])
        enqueued = self._run_orchestration(report, {
            self.pre2.id: {'session_state_export': empty_shell},
        })
        self.assertIsNone(enqueued[self.case.id]['kwargs']['pre_session_state'])
        # 空壳在前、真导出在后（顺序更近的是空壳）→ 跳过空壳取 pre1 真导出
        TestReport.objects.filter(id=report.id).update(status='failed')  # 释放 409 占位
        report2 = self._new_main_report([self.pre1.id, self.pre2.id])
        real_state = {'cookies': [{'name': 'sid', 'value': 's1'}], 'origins': []}
        enqueued2 = self._run_orchestration(report2, {
            self.pre1.id: {'session_state_export': real_state},
            self.pre2.id: {'session_state_export': empty_shell},
        })
        self.assertEqual(enqueued2[self.case.id]['kwargs']['pre_session_state'], real_state)

    def test_burn_on_blocked_exit(self):
        """P3 blocked 出口：pre1 成功带导出、pre2 失败 → 主报告 blocked，pre1 导出即焚"""
        report = self._new_main_report([self.pre1.id, self.pre2.id])

        def fake_enqueue(run_id, case_id, host, **kwargs):
            if case_id == self.pre1.id:
                TestReport.objects.filter(id=run_id).update(
                    status='success', finished_at=timezone.now(),
                    session_state_export={'cookies': [{'name': 'sid', 'value': 's1'}]})
            else:
                TestReport.objects.filter(id=run_id).update(
                    status='failed', finished_at=timezone.now())

        with patch.object(executor, 'enqueue', side_effect=fake_enqueue), \
                patch(f'{RUNNER}.generate_token', return_value='pre-tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            executor._run_orchestration(report.id, self.case.id, HOST, user_id=self.user.id)

        report.refresh_from_db()
        self.assertEqual(report.status, 'blocked')
        pre1_report = TestReport.objects.get(case_id=self.pre1.id)
        self.assertIsNone(pre1_report.session_state_export)  # 未遂即焚

    def test_burn_on_abort_window_exit(self):
        """P3 abort 撞窗出口：前置全过后主报告已非 queued → 不入队，前置导出即焚"""
        report = self._new_main_report([self.pre1.id])

        def fake_enqueue(run_id, case_id, host, **kwargs):
            TestReport.objects.filter(id=run_id).update(
                status='success', finished_at=timezone.now(),
                session_state_export={'cookies': [{'name': 'sid', 'value': 's1'}]})
            # 模拟 abort 撞窗：前置跑完时主报告已被中止
            TestReport.objects.filter(id=report.id).update(status='failed')

        with patch.object(executor, 'enqueue', side_effect=fake_enqueue) as mock_enqueue, \
                patch(f'{RUNNER}.generate_token', return_value='pre-tok'), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            executor._run_orchestration(report.id, self.case.id, HOST, user_id=self.user.id)

        self.assertEqual(mock_enqueue.call_count, 1)  # 仅前置入队，本用例未铸 Token 未入队
        pre1_report = TestReport.objects.get(case_id=self.pre1.id)
        self.assertIsNone(pre1_report.session_state_export)

    def test_burn_on_orchestration_exception(self):
        """P3 异常兜底出口：铸 Token 炸 → 主报告 failed，已成功前置的导出即焚"""
        report = self._new_main_report([self.pre1.id])

        def fake_enqueue(run_id, case_id, host, **kwargs):
            TestReport.objects.filter(id=run_id).update(
                status='success', finished_at=timezone.now(),
                session_state_export={'cookies': [{'name': 'sid', 'value': 's1'}]})

        with patch.object(executor, 'enqueue', side_effect=fake_enqueue), \
                patch(f'{RUNNER}.generate_token', return_value='pre-tok'), \
                patch('apps.core.token_service.generate_token',
                      side_effect=RuntimeError('token boom')), \
                patch(f'{RUNNER}.PRE_WAIT_INTERVAL', 0):
            executor._run_orchestration(report.id, self.case.id, HOST, user_id=self.user.id)

        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')
        pre1_report = TestReport.objects.get(case_id=self.pre1.id)
        self.assertIsNone(pre1_report.session_state_export)


class SyncRunWithPreCasesTest(TestCase):
    """P2 同步路径：run_with_pre_cases 收集注入上下文透传 run_fn，派发后即焚。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.pre = UiTestCase.objects.create(
            project=self.project, name='前置', created_by=self.user,
            export_session_state=True)
        self.case = UiTestCase.objects.create(
            project=self.project, name='本用例', created_by=self.user,
            pre_cases=[self.pre.id])

    def _make_pre_report(self, status='success', **fields):
        report = ExecutionService.create_run(self.pre.id, HOST, created_by=self.user)
        TestReport.objects.filter(id=report.id).update(
            status=status, finished_at=timezone.now(), **fields)
        return report

    def test_run_fn_receives_context_and_exports_burned(self):
        """前置全过 → run_fn 收到 injected_vars/pre_session_state；报告返回后导出即焚"""
        state = {'cookies': [{'name': 'sid', 'value': 'x'}], 'origins': []}
        pre_report = self._make_pre_report(
            extracted_vars={'order_no': 'A-1'}, session_state_export=state)
        entry = {'run_id': pre_report.id, 'case_id': self.pre.id,
                 'name': self.pre.name, 'status': 'success', 'error': ''}
        captured = {}

        def run_fn(injected_vars=None, pre_session_state=None, chain_vars=None):
            captured['injected_vars'] = injected_vars
            captured['pre_session_state'] = pre_session_state
            captured['chain_vars'] = chain_vars
            return ExecutionService.create_run(self.case.id, HOST, created_by=self.user)

        with patch(f'{RUNNER}._execute_pre_case', return_value=(entry, True)):
            report = pre_case_runner.run_with_pre_cases(self.case, HOST, self.user, run_fn)

        self.assertEqual(captured['injected_vars'], {'order_no': 'A-1'})
        self.assertEqual(captured['pre_session_state'], state)
        self.assertIsNone(captured['chain_vars'])
        self.assertEqual(report.pre_runs, [entry])
        pre_report.refresh_from_db()
        self.assertIsNone(pre_report.session_state_export)  # 派发后即焚
        self.assertEqual(pre_report.extracted_vars, {'order_no': 'A-1'})  # 变量保留溯源

    def test_anonymous_blocks_pre_session_state_but_keeps_business_vars(self):
        state = {'cookies': [{'name': 'sid', 'value': 'x'}], 'origins': []}
        pre_report = self._make_pre_report(
            extracted_vars={'order_no': 'A-1'}, session_state_export=state)
        entry = {'run_id': pre_report.id, 'case_id': self.pre.id,
                 'name': self.pre.name, 'status': 'success', 'error': ''}
        captured = {}
        self.case.auth_mode = 'anonymous'

        def run_fn(injected_vars=None, pre_session_state=None, chain_vars=None):
            captured['injected_vars'] = injected_vars
            captured['pre_session_state'] = pre_session_state
            return ExecutionService.create_run(self.case.id, HOST, created_by=self.user)

        with patch(f'{RUNNER}._execute_pre_case', return_value=(entry, True)):
            pre_case_runner.run_with_pre_cases(self.case, HOST, self.user, run_fn)

        self.assertEqual(captured['injected_vars'], {'order_no': 'A-1'})
        self.assertIsNone(captured['pre_session_state'])

    def test_blocked_exit_burns_prior_exports(self):
        """前置失败 → blocked 报告返回点即焚已成功前置的导出"""
        ok_report = self._make_pre_report(
            session_state_export={'cookies': [{'name': 'sid', 'value': 'x'}]})
        pre2 = UiTestCase.objects.create(
            project=self.project, name='前置2', created_by=self.user)
        self.case.pre_cases = [self.pre.id, pre2.id]
        entries = iter([
            ({'run_id': ok_report.id, 'case_id': self.pre.id, 'name': self.pre.name,
              'status': 'success', 'error': ''}, True),
            ({'run_id': None, 'case_id': pre2.id, 'name': pre2.name,
              'status': 'failed', 'error': '前置用例执行失败'}, False),
        ])

        with patch(f'{RUNNER}._execute_pre_case', side_effect=lambda *a, **k: next(entries)):
            report = pre_case_runner.run_with_pre_cases(
                self.case, HOST, self.user, lambda **kw: None)

        self.assertEqual(report.status, 'blocked')
        ok_report.refresh_from_db()
        self.assertIsNone(ok_report.session_state_export)


class ExecuteTaskPreContextFileTest(TestCase):
    """_execute_task：任务 dict 注入内容 → 写 pre_context.json + cmd 带 --pre-context-file；
    Popen 不带 env 参数；缺省不写文件（零回归）；写文件失败不拉起子进程收口 failed。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='用例', created_by=self.user)
        self.q = _new_queue()

    def _execute(self, popen_side_effect=None, **task_extra):
        report = ExecutionService.create_run(self.case.id, HOST)
        self.addCleanup(shutil.rmtree, REPORTS_DIR / f'run_{report.id}', ignore_errors=True)
        task = {'run_id': report.id, 'case_id': self.case.id, 'host': HOST,
                'retry_count': 1, 'token': 't', **task_extra}
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen') as mock_popen:
            mock_popen.return_value.pid = 12345
            mock_popen.return_value.poll.return_value = None
            self.q._execute_task(task)
        return report, mock_popen

    def test_context_file_written_and_cmd_carries_flag(self):
        """三注入内容齐备 → 文件三键齐全 + cmd 带 --pre-context-file 绝对路径 + Popen 无 env"""
        report, mock_popen = self._execute(
            injected_vars={'order_no': 'A-1', 'n': 3},
            pre_session_state={'cookies': [{'name': 'sid', 'value': 'x'}]},
            export_session_state=True,
        )
        ctx = REPORTS_DIR / f'run_{report.id}' / 'pre_context.json'
        self.assertTrue(ctx.exists())
        self.assertEqual(json.loads(ctx.read_text(encoding='utf-8')), {
            'injected_vars': {'order_no': 'A-1', 'n': 3},
            'pre_session_state': {'cookies': [{'name': 'sid', 'value': 'x'}]},
            'export_session_state': True,
        })
        cmd = mock_popen.call_args[0][0]
        self.assertIn('--pre-context-file', cmd)
        flag_at = cmd.index('--pre-context-file')
        self.assertTrue(Path(cmd[flag_at + 1]).is_absolute())
        self.assertEqual(Path(cmd[flag_at + 1]), ctx)
        self.assertNotIn('env', mock_popen.call_args[1])  # 环境变量通道已拆除

    def test_only_valued_keys_written(self):
        """部分注入 → 文件只放有值的键"""
        report, mock_popen = self._execute(injected_vars={'order_no': 'A-1'})
        ctx = REPORTS_DIR / f'run_{report.id}' / 'pre_context.json'
        self.assertEqual(json.loads(ctx.read_text(encoding='utf-8')),
                         {'injected_vars': {'order_no': 'A-1'}})

    def test_anonymous_does_not_write_pre_session_state_file(self):
        self.case.auth_mode = 'anonymous'
        self.case.save(update_fields=['auth_mode'])
        report, mock_popen = self._execute(
            pre_session_state={'cookies': [{'name': 'sid', 'value': 'x'}]})
        ctx = REPORTS_DIR / f'run_{report.id}' / 'pre_context.json'
        self.assertFalse(ctx.exists())
        self.assertNotIn('--pre-context-file', mock_popen.call_args[0][0])

    def test_export_flag_alone_also_writes_file(self):
        """仅导出标记（前置角色）也走文件通道（不再用 env UI_EXPORT_SESSION_STATE）"""
        report, mock_popen = self._execute(export_session_state=True)
        ctx = REPORTS_DIR / f'run_{report.id}' / 'pre_context.json'
        self.assertEqual(json.loads(ctx.read_text(encoding='utf-8')),
                         {'export_session_state': True})
        self.assertIn('--pre-context-file', mock_popen.call_args[0][0])

    def test_chain_vars_and_generate_written(self):
        """#105：链变量与生成标记同走 pre_context 文件通道"""
        report, mock_popen = self._execute(chain_vars={'uname': 'u_1'}, chain_generate=True)
        ctx = REPORTS_DIR / f'run_{report.id}' / 'pre_context.json'
        self.assertEqual(json.loads(ctx.read_text(encoding='utf-8')),
                         {'chain_vars': {'uname': 'u_1'}, 'chain_generate': True})
        self.assertIn('--pre-context-file', mock_popen.call_args[0][0])

    def test_project_env_vars_written_for_matching_host(self):
        """#114：项目环境键值按本次 host 下发（{{env.x}} 生产者）"""
        self.project.env_vars = {
            HOST: {'主机': 'http://192.168.1.10', '账号': 'admin'},
            'https://other.example.com': {'主机': 'http://10.0.0.9'},
        }
        self.project.save(update_fields=['env_vars'])
        report, mock_popen = self._execute()
        ctx = REPORTS_DIR / f'run_{report.id}' / 'pre_context.json'
        self.assertEqual(json.loads(ctx.read_text(encoding='utf-8')),
                         {'env_vars': {'主机': 'http://192.168.1.10', '账号': 'admin'}})
        self.assertIn('--pre-context-file', mock_popen.call_args[0][0])

    def test_project_env_vars_host_trailing_slash_tolerated(self):
        """环境键值按地址配置，run host 尾斜杠差异不应导致取不到"""
        self.project.env_vars = {f'{HOST}/': {'主机': 'http://10.0.0.2'}}
        self.project.save(update_fields=['env_vars'])
        report, _ = self._execute()
        ctx = REPORTS_DIR / f'run_{report.id}' / 'pre_context.json'
        self.assertEqual(json.loads(ctx.read_text(encoding='utf-8')),
                         {'env_vars': {'主机': 'http://10.0.0.2'}})

    def test_project_env_vars_absent_zero_regression(self):
        """未配置该环境键值 → 不写 env_vars 键、不产生 pre_context 文件"""
        self.project.env_vars = {'https://other.example.com': {'主机': 'http://10.0.0.9'}}
        self.project.save(update_fields=['env_vars'])
        report, mock_popen = self._execute()
        self.assertFalse((REPORTS_DIR / f'run_{report.id}' / 'pre_context.json').exists())
        self.assertNotIn('--pre-context-file', mock_popen.call_args[0][0])

    def test_project_env_vars_origin_fallback_for_path_host(self):
        """#114：监控/自定义 host 带路径时，同源唯一配置按 origin 兜底"""
        self.project.env_vars = {HOST: {'主机': 'http://10.0.0.1'}}
        self.project.save(update_fields=['env_vars'])
        report, _ = self._execute(host=f'{HOST}/app/login')
        ctx = REPORTS_DIR / f'run_{report.id}' / 'pre_context.json'
        self.assertEqual(json.loads(ctx.read_text(encoding='utf-8')),
                         {'env_vars': {'主机': 'http://10.0.0.1'}})

    def test_project_env_vars_origin_ambiguous_no_fallback(self):
        """同源存在多条路径配置 → 不做 origin 兜底（防张冠李戴）"""
        self.project.env_vars = {
            f'{HOST}/a': {'主机': 'http://10.0.0.1'},
            f'{HOST}/b': {'主机': 'http://10.0.0.2'},
        }
        self.project.save(update_fields=['env_vars'])
        report, mock_popen = self._execute(host=f'{HOST}/other')
        self.assertFalse((REPORTS_DIR / f'run_{report.id}' / 'pre_context.json').exists())
        self.assertNotIn('--pre-context-file', mock_popen.call_args[0][0])

    def test_no_context_zero_regression(self):
        """零回归：任务 dict 无注入内容 → 不写文件、cmd 不带 flag、Popen 无 env"""
        report, mock_popen = self._execute()
        self.assertFalse((REPORTS_DIR / f'run_{report.id}' / 'pre_context.json').exists())
        self.assertNotIn('--pre-context-file', mock_popen.call_args[0][0])
        self.assertNotIn('env', mock_popen.call_args[1])

    def test_write_failure_blocks_spawn_and_fails_run(self):
        """写文件 OSError → 不拉起子进程，run 收口 failed（不静默降级）"""
        report = ExecutionService.create_run(self.case.id, HOST)
        self.addCleanup(shutil.rmtree, REPORTS_DIR / f'run_{report.id}', ignore_errors=True)
        task = {'run_id': report.id, 'case_id': self.case.id, 'host': HOST,
                'retry_count': 1, 'token': 't', 'injected_vars': {'k': 'v'}}
        with patch('apps.ui_auto.services.execution_queue.subprocess.Popen') as mock_popen, \
                patch('apps.ui_auto.services.execution_queue.Path.write_text',
                      side_effect=OSError('disk full')):
            self.q._execute_task(task)
        mock_popen.assert_not_called()
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')


class PreContextFileLifecycleTest(TestCase):
    """pre_context.json 即焚物理化：终态钩子删除 + cleanup_stale_runs 旁路（删文件+清导出）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='用例', created_by=self.user)

    def test_terminal_hook_deletes_file_all_four_statuses(self):
        """success/failed/timeout/blocked 四终态钩子均删 pre_context.json"""
        for status in ('success', 'failed', 'timeout', 'blocked'):
            with self.subTest(status=status):
                report = ExecutionService.create_run(self.case.id, HOST)
                self.addCleanup(shutil.rmtree, REPORTS_DIR / f'run_{report.id}',
                                ignore_errors=True)
                ctx = _write_pre_context(report.id)
                if status in ('success', 'timeout'):
                    ExecutionService.transition_status(report.id, 'running')
                ExecutionService.transition_status(report.id, status)
                self.assertFalse(ctx.exists())

    def test_terminal_hook_tolerates_missing_file(self):
        """无文件的 run 进终态不报错"""
        report = ExecutionService.create_run(self.case.id, HOST)
        ExecutionService.transition_status(report.id, 'failed')
        report.refresh_from_db()
        self.assertEqual(report.status, 'failed')

    def test_cleanup_stale_runs_burns_file_and_export(self):
        """滞留收割旁路：删 pre_context.json + 清空 session_state_export（不经钩子）"""
        report = ExecutionService.create_run(self.case.id, HOST)
        self.addCleanup(shutil.rmtree, REPORTS_DIR / f'run_{report.id}', ignore_errors=True)
        TestReport.objects.filter(id=report.id).update(
            created_at=timezone.now() - timezone.timedelta(minutes=60),
            session_state_export={'cookies': [{'name': 'sid', 'value': 'x'}]})
        ctx = _write_pre_context(report.id)

        count = ExecutionService.cleanup_stale_runs(30)

        self.assertEqual(count, 1)
        report.refresh_from_db()
        self.assertEqual(report.status, 'timeout')
        self.assertIsNone(report.session_state_export)
        self.assertFalse(ctx.exists())

    def test_cleanup_stale_runs_skips_fresh_runs(self):
        """未超时 run 不受收割影响（文件/导出保留）"""
        report = ExecutionService.create_run(self.case.id, HOST)
        self.addCleanup(shutil.rmtree, REPORTS_DIR / f'run_{report.id}', ignore_errors=True)
        TestReport.objects.filter(id=report.id).update(
            session_state_export={'cookies': [{'name': 'sid', 'value': 'x'}]})
        ctx = _write_pre_context(report.id)

        count = ExecutionService.cleanup_stale_runs(30)

        self.assertEqual(count, 0)
        report.refresh_from_db()
        self.assertEqual(report.status, 'queued')
        self.assertIsNotNone(report.session_state_export)
        self.assertTrue(ctx.exists())


class PreCaseEnqueueExportFlagTest(TestCase):
    """#41：前置入队按用例开关带 export_session_state 标记。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.main = UiTestCase.objects.create(
            project=self.project, name='主用例', created_by=self.user)

    def _run_pre(self, export_flag):
        pre = UiTestCase.objects.create(
            project=self.project, name=f'前置-{export_flag}',
            export_session_state=export_flag, created_by=self.user)
        with patch(f'{RUNNER}.executor.enqueue') as mock_enqueue, \
                patch(f'{RUNNER}.generate_token', return_value='pre-tok'), \
                patch(f'{RUNNER}._wait_terminal', return_value='success'):
            from apps.ui_auto.services import pre_case_runner
            entry, ok = pre_case_runner._execute_pre_case(
                self.main, pre, HOST, self.user)
        self.assertTrue(ok)
        self.assertEqual(entry['status'], 'success')
        return mock_enqueue

    def test_pre_with_export_flag_enqueues_with_marker(self):
        """前置开了导出开关 → 任务 dict export_session_state=True"""
        mock_enqueue = self._run_pre(True)
        self.assertTrue(mock_enqueue.call_args[1]['export_session_state'])

    def test_pre_without_export_flag_zero_regression(self):
        """前置未开导出开关 → 任务 dict export_session_state=False（env 不下发）"""
        mock_enqueue = self._run_pre(False)
        self.assertFalse(mock_enqueue.call_args[1]['export_session_state'])

    def test_pre_case_enqueued_with_chain_generate(self):
        """#105：前置角色入队带 chain_generate=True（允许 {{chain.x}} 首引用即生成）"""
        mock_enqueue = self._run_pre(False)
        self.assertTrue(mock_enqueue.call_args[1]['chain_generate'])
        # 无前序链变量时不下发 chain_vars（零回归：不写 pre_context.json）
        self.assertIsNone(mock_enqueue.call_args[1]['chain_vars'])

    def test_pre_case_receives_upstream_chain_vars(self):
        """#105：前序前置已生成的链变量注入本前置（多前置链共享同值）"""
        upstream = {'uname': 'u_1'}
        pre = UiTestCase.objects.create(
            project=self.project, name='前置-链下游', created_by=self.user)
        with patch(f'{RUNNER}.executor.enqueue') as mock_enqueue, \
                patch(f'{RUNNER}.generate_token', return_value='pre-tok'), \
                patch(f'{RUNNER}._wait_terminal', return_value='success'), \
                patch(f'{RUNNER}._chain_vars_of', return_value={}):
            from apps.ui_auto.services import pre_case_runner
            entry, ok = pre_case_runner._execute_pre_case(
                self.main, pre, HOST, self.user, chain_vars=upstream)
        self.assertTrue(ok)
        self.assertEqual(mock_enqueue.call_args[1]['chain_vars'], {'uname': 'u_1'})

    def test_pre_case_merges_generated_chain_vars(self):
        """#105：前置成功后把本前置新生成的链变量并入累积表，供后续前置/主用例复用"""
        upstream = {'uname': 'u_1'}
        pre = UiTestCase.objects.create(
            project=self.project, name='前置-链产出', created_by=self.user)
        with patch(f'{RUNNER}.executor.enqueue'), \
                patch(f'{RUNNER}.generate_token', return_value='pre-tok'), \
                patch(f'{RUNNER}._wait_terminal', return_value='success'), \
                patch(f'{RUNNER}._chain_vars_of',
                      return_value={'uname': 'u_1', 'orderno': 'o_9'}):
            from apps.ui_auto.services import pre_case_runner
            entry, ok = pre_case_runner._execute_pre_case(
                self.main, pre, HOST, self.user, chain_vars=upstream)
        self.assertTrue(ok)
        self.assertEqual(upstream, {'uname': 'u_1', 'orderno': 'o_9'})


class ExportSessionStateSerializerTest(TestCase):
    """#41 用例开关：TestCaseSerializer 透出 + 编辑可写。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='用例', created_by=self.user)

    def test_default_false_in_representation(self):
        """缺省读出 False（存量用例零回归）"""
        data = TestCaseSerializer(self.case).data
        self.assertIn('export_session_state', data)
        self.assertFalse(data['export_session_state'])

    def test_writable_via_serializer_update(self):
        """编辑写入 True → 落库；读出回显 True"""
        serializer = TestCaseSerializer(self.case, data={'export_session_state': True},
                                        partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()
        self.case.refresh_from_db()
        self.assertTrue(self.case.export_session_state)
        self.assertTrue(TestCaseSerializer(self.case).data['export_session_state'])

    def test_model_default_false(self):
        """模型字段默认 False"""
        self.assertFalse(UiTestCase.objects.get(id=self.case.id).export_session_state)
