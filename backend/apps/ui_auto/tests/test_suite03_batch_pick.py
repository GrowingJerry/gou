"""US-SUITE-03 D 组：批量拾取（服务 + WS 分流 + 端点）测试。

隔离口径：Agent 通道（send_command/acquire_session_map/occupied_session_id/
read_dispatch_pending/clear_dispatch_pending/release_session_map/broadcast）全部 mock，
派发线程用 `_start_worker` 替换为空实现——不起真实线程、不连 Redis/Channel layer；
定位写入口经 `_apply_locator` 接缝 mock（元素服务由并行任务提供）。
路由用本模块局部 urlpatterns（挂载点由集成方写入 urls.py，路径口径与此处一致）。
"""
import shutil
import sys
import tempfile
import threading
import types
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from channels import db as channels_db
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import path
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto import batch_pick_views
from apps.ui_auto.consumers import AgentConsumer
from apps.ui_auto.models import (
    Agent, AuthProfile, BatchPickItem, BatchPickTask, Element, RecordSession, RecordStep,
    SuiteRun, TestReport, TestSuite,
)
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services import agent_channel, agent_service, batch_pick_service
from apps.ui_auto.services.auth_service import AuthCaptureService
from apps.ui_auto.services.repick_service import RepickService

HOST = 'https://example.com'
START_WORKER = 'apps.ui_auto.services.batch_pick_service._start_worker'
APPLY_LOCATOR = 'apps.ui_auto.services.batch_pick_service._apply_locator'

urlpatterns = [
    path('api/v1/ui/suite-runs/<int:suite_run_id>/batch-pick/',
         batch_pick_views.batch_pick_create),
    path('api/v1/ui/batch-pick/<int:task_id>/', batch_pick_views.batch_pick_detail),
    path('api/v1/ui/batch-pick/<int:task_id>/confirm/', batch_pick_views.batch_pick_confirm),
    path('api/v1/ui/batch-pick/<int:task_id>/resume/', batch_pick_views.batch_pick_resume),
    path('api/v1/ui/batch-pick/<int:task_id>/cancel/', batch_pick_views.batch_pick_cancel),
]

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_suite03_pick_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT,
                   ROOT_URLCONF='apps.ui_auto.tests.test_suite03_batch_pick')
class BatchPickTestBase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='pick_owner', password='12345')
        self.project = Project.objects.create(name='拾取项目', owner=self.user)
        self.client.force_authenticate(user=self.user)
        self.suite = TestSuite.objects.create(
            project=self.project, name='修复集', created_by=self.user)
        self.suite_run = SuiteRun.objects.create(
            suite=self.suite, run_no=1, status='failed', total=1, created_by=self.user)
        self.case = self._case('登录用例')
        self.report = self._report(self.case, self.suite_run)
        self.agent = Agent.objects.create(
            project=self.project, user=self.user, name='Agent-1', status='online',
            last_heartbeat_at=timezone.now(), token_hash='hash-1',
            token_expires_at=timezone.now() + timedelta(days=90))
        self._patches = [
            patch.object(agent_channel, 'send_command', return_value=1),
            patch.object(agent_channel, 'acquire_session_map', return_value=True),
            patch.object(agent_channel, 'occupied_session_id', return_value=None),
            patch.object(agent_channel, 'read_dispatch_pending', return_value=None),
            patch.object(agent_channel, 'clear_dispatch_pending'),
            patch.object(agent_channel, 'release_session_map'),
            patch.object(agent_channel, 'broadcast', return_value=True),
            patch(START_WORKER),
        ]
        self.mocks = {}
        for item in self._patches:
            mocked = item.start()
            self.mocks[item.attribute] = mocked

    def tearDown(self):
        for item in self._patches:
            item.stop()
        batch_pick_service._workers.clear()
        batch_pick_service._stops.clear()
        batch_pick_service._active_sessions.clear()

    # ---- 夹具 ----

    def _case(self, name, **kwargs):
        return UiTestCase.objects.create(
            project=self.project, name=name, created_by=self.user, **kwargs)

    def _report(self, case, suite_run=None, host=HOST):
        return TestReport.objects.create(
            project=self.project, case=case, host=host, status='failed',
            suite_run=suite_run or self.suite_run, created_by=self.user)

    def _suite_run(self, name, auth_profile=None):
        suite = TestSuite.objects.create(
            project=self.project, name=name, auth_profile=auth_profile, created_by=self.user)
        return SuiteRun.objects.create(
            suite=suite, run_no=1, status='failed', total=1, created_by=self.user)

    def _profile(self, name):
        return AuthProfile.objects.create(
            project=self.project, name=name, host=HOST, storage_state={},
            last_refreshed_at=timezone.now())

    def _item(self, case=None, report=None, **kwargs):
        case = case or self.case
        report = report or self.report
        payload = {'run_id': report.id, 'case_id': case.id,
                   'action': 'click', 'target': '#login'}
        payload.update(kwargs)
        return payload

    def _make_task(self, status='running', total=0, **kwargs):
        return BatchPickTask.objects.create(
            project=self.project, suite_run=self.suite_run, agent=self.agent,
            status=status, total=total, created_by=self.user, **kwargs)

    def _make_item(self, task, status='pending', **kwargs):
        payload = {'task': task, 'run': self.report, 'case': self.case, 'status': status,
                   'action': 'click', 'target': '#login', 'element_name': '登录按钮'}
        payload.update(kwargs)
        return BatchPickItem.objects.create(**payload)

    def _create_task(self, items, suite_run=None, **extra):
        return batch_pick_service.create_task(
            suite_run or self.suite_run, items, self.user, **extra)

    def _post_create(self, body, suite_run=None):
        url = f'/api/v1/ui/suite-runs/{(suite_run or self.suite_run).id}/batch-pick/'
        return self.client.post(url, body, format='json')


class BatchPickCreateTest(BatchPickTestBase):
    """发起任务：空勾选、拆批、URL 三档、步骤启发式、Agent 忙。"""

    def test_empty_items_returns_400(self):
        for body in ({}, {'items': []}, {'items': 'x'}):
            response = self._post_create(body)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.data['code'], 400)
        self.assertFalse(BatchPickTask.objects.exists())

    def test_split_batches_by_auth_profile(self):
        profile_case = self._profile('用例登录态')
        profile_suite = self._profile('集登录态')
        suite_run = self._suite_run('带登录态集', auth_profile=profile_suite)
        case_a = self._case('覆盖用例', auth_profile=profile_case)
        case_b = self._case('继承用例')
        task = self._create_task([
            self._item(case_a, self._report(case_a, suite_run)),
            self._item(case_b, self._report(case_b, suite_run)),
        ], suite_run=suite_run)

        batches = {(item.batch_key, item.batch_label) for item in task.items.all()}
        self.assertEqual(batches, {(profile_case.id, '用例登录态'),
                                   (profile_suite.id, '集登录态')})

        anon_run = self._suite_run('匿名集')
        case_c = self._case('匿名用例')
        task_c = self._create_task(
            [self._item(case_c, self._report(case_c, anon_run))], suite_run=anon_run)
        item = task_c.items.get()
        self.assertEqual((item.batch_key, item.batch_label), (0, '无登录态'))

    def test_url_priority(self):
        task = self._create_task([
            self._item(url='https://item.example.com'),
            self._item(),
        ], url='https://param.example.com')
        urls = [item.url for item in task.items.order_by('id')]
        self.assertEqual(urls, ['https://item.example.com', 'https://param.example.com'])

        report_host = self._create_task([self._item()])
        self.assertEqual(report_host.items.get().url, HOST)

    def test_missing_url_item_is_skipped(self):
        empty_report = self._report(self.case, host='')
        task = self._create_task([self._item(report=empty_report), self._item()])
        skipped = task.items.get(run=empty_report)
        self.assertEqual(skipped.status, 'skipped')
        self.assertIn('缺少执行环境地址', skipped.error)
        self.assertIsNotNone(skipped.finished_at)
        self.assertEqual(task.skipped, 1)
        self.assertEqual(task.items.get(run=self.report).status, 'pending')

    def test_record_step_heuristic(self):
        session = RecordSession.objects.create(
            project=self.project, name='来源会话', status='stopped',
            bound_case=self.case, created_by=self.user)
        hit = RecordStep.objects.create(
            session=session, seq=1, action='click', value='#login-btn')
        RecordStep.objects.create(session=session, seq=2, action='click', value='#other')

        unique_case = self._case('唯一步骤用例')
        unique_session = RecordSession.objects.create(
            project=self.project, name='唯一会话', status='stopped',
            bound_case=unique_case, created_by=self.user)
        unique_step = RecordStep.objects.create(
            session=unique_session, seq=1, action='input', value='#unrelated')

        miss_case = self._case('多步骤用例')
        miss_session = RecordSession.objects.create(
            project=self.project, name='多步骤会话', status='stopped',
            bound_case=miss_case, created_by=self.user)
        RecordStep.objects.create(
            session=miss_session, seq=1, action='click', value='#a')
        RecordStep.objects.create(
            session=miss_session, seq=2, action='click', value='#b')

        task = self._create_task([
            self._item(target='#login-btn > span'),
            self._item(case=unique_case, report=self._report(unique_case),
                       action='input', target='#totally-different'),
            self._item(case=miss_case, report=self._report(miss_case),
                       action='click', target='#nowhere'),
        ])
        rows = list(task.items.order_by('id'))
        self.assertEqual(rows[0].record_step_id, hit.id)
        self.assertEqual(rows[1].record_step_id, unique_step.id)
        self.assertIsNone(rows[2].record_step_id)
        self.assertEqual(rows[2].element_name, '#nowhere')

    def test_bound_element_item_skips_step_lookup(self):
        element = Element.objects.create(
            project=self.project, name='登录按钮', method='xpath', value='//old')
        session = RecordSession.objects.create(
            project=self.project, name='来源会话', status='stopped',
            bound_case=self.case, created_by=self.user)
        RecordStep.objects.create(
            session=session, seq=1, action='click', value='//old')
        task = self._create_task([self._item(element_id=element.id, target='#login')])
        item = task.items.get()
        self.assertEqual(item.element_id, element.id)
        self.assertIsNone(item.record_step_id)
        self.assertEqual(item.element_name, '登录按钮')

    def test_manual_agent_id_busy_returns_409(self):
        self.mocks['occupied_session_id'].return_value = 42
        response = self._post_create({'items': [self._item()], 'agent_id': self.agent.id})
        self.assertEqual(response.status_code, 409)
        self.assertIn('占用', response.data['message'])
        self.assertFalse(BatchPickTask.objects.exists())

    def test_offline_or_missing_agent_returns_409(self):
        Agent.objects.filter(pk=self.agent.pk).update(status='offline')
        response = self._post_create({'items': [self._item()]})
        self.assertEqual(response.status_code, 409)

        Agent.objects.filter(pk=self.agent.pk).update(status='online')
        response = self._post_create({'items': [self._item()], 'agent_id': 999999})
        self.assertEqual(response.status_code, 409)

    def test_invalid_items_return_400(self):
        other_suite_run = self._suite_run('其它集')
        response = self._post_create({'items': [self._item()]}, suite_run=other_suite_run)
        self.assertEqual(response.status_code, 400)
        self.assertIn('不属于该测试集运行', response.data['message'])

        other_user = User.objects.create_user(username='pick_other', password='12345')
        other_project = Project.objects.create(name='他人项目', owner=other_user)
        foreign_case = UiTestCase.objects.create(
            project=other_project, name='外部用例', created_by=other_user)
        response = self._post_create(
            {'items': [self._item(case=foreign_case)]})
        self.assertEqual(response.status_code, 400)
        self.assertIn('不属于本项目', response.data['message'])

    def test_auto_agent_and_response_shape(self):
        response = self._post_create({'items': [self._item()]})
        self.assertEqual(response.status_code, 202)
        data = response.data['data']
        self.assertEqual(data['agent_id'], self.agent.id)
        self.assertEqual(data['status'], 'queued')
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['items'][0]['status'], 'pending')
        self.assertEqual(self.mocks['_start_worker'].call_args.args[0], data['id'])

    def test_detail_permissions(self):
        task = self._create_task([self._item()])
        stranger = User.objects.create_user(username='pick_stranger', password='12345')
        self.client.force_authenticate(user=stranger)
        self.assertEqual(
            self.client.get(f'/api/v1/ui/batch-pick/{task.id}/').status_code, 403)
        self.assertEqual(
            self.client.get('/api/v1/ui/batch-pick/999999/').status_code, 404)


class BatchPickPickResultTest(BatchPickTestBase):
    """WS 回传落库、断线暂停/续跑、取消、会话判定与序列化。"""

    def _waiting_task(self, sid=None):
        task = self._make_task(total=1)
        sid = sid or batch_pick_service.pick_session_id(task.id, 1)
        item = self._make_item(task, status='waiting', session_id=sid)
        return task, item, sid

    def test_pick_result_writes_item_and_counts(self):
        task, item, sid = self._waiting_task()
        picked = {'method': 'css selector', 'value': '#login-btn', 'elem_index': '2',
                  'locators': [{'method': 'xpath', 'value': '//button'}],
                  'storage_state': {'cookies': []}}

        self.assertTrue(batch_pick_service.on_pick_result(self.agent, sid, picked))

        item.refresh_from_db()
        self.assertEqual(item.status, 'picked')
        self.assertEqual(item.picked['method'], 'css selector')
        self.assertEqual(item.picked['elem_index'], 2)
        self.assertNotIn('storage_state', item.picked)
        self.assertIsNotNone(item.finished_at)
        task.refresh_from_db()
        self.assertEqual(task.picked, 1)

    def test_pick_result_rejects_missing_locator_and_foreign_session(self):
        task, item, sid = self._waiting_task()
        self.assertFalse(batch_pick_service.on_pick_result(
            self.agent, sid, {'method': '', 'value': '#a'}))
        self.assertFalse(batch_pick_service.on_pick_result(
            self.agent, batch_pick_service.pick_session_id(task.id, 9),
            {'method': 'css selector', 'value': '#a'}))
        item.refresh_from_db()
        self.assertEqual(item.status, 'waiting')

    def test_session_ready_only_handles_pick_sessions(self):
        task, item, sid = self._waiting_task()
        self.assertTrue(batch_pick_service.on_session_ready(self.agent, sid))
        self.mocks['clear_dispatch_pending'].assert_called_with(sid)
        self.assertFalse(batch_pick_service.on_session_ready(self.agent, 1234))

    def test_session_closed_pauses_and_resume_requeues(self):
        task, item, sid = self._waiting_task()
        self.assertTrue(batch_pick_service.on_session_closed(
            self.agent, sid, 'agent_offline'))

        item.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual(item.status, 'pending')
        self.assertIn('agent_offline', item.error)
        self.assertEqual(task.status, 'paused')
        self.mocks['release_session_map'].assert_called_with(self.agent.id, sid)
        self.assertFalse(batch_pick_service.on_session_closed(self.agent, 1234, 'x'))

        failed = self._make_item(task, status='failed', error='指令下发失败')
        self._make_item(task, status='timeout', error='等待点选超时')
        picked = self._make_item(task, status='picked', picked={'method': 'css selector',
                                                                'value': '#a'})
        self.mocks['_start_worker'].reset_mock()
        batch_pick_service.resume_task(task)

        task.refresh_from_db()
        self.assertEqual(task.status, 'queued')
        self.assertEqual(task.error, '')
        self.assertEqual(BatchPickItem.objects.get(pk=failed.pk).status, 'pending')
        self.assertEqual(BatchPickItem.objects.get(pk=picked.pk).status, 'picked')
        self.mocks['_start_worker'].assert_called_once_with(task.id)

    def test_resume_rejects_terminal_status(self):
        for status in ('cancelled', 'completed', 'running'):
            task = self._make_task(status=status, total=1)
            with self.assertRaises(batch_pick_service.BatchPickConflict):
                batch_pick_service.resume_task(task)

    def test_cancel_marks_task_and_stops_session(self):
        task, item, sid = self._waiting_task()
        with patch.object(agent_service, 'finish_pick_session') as mock_finish:
            batch_pick_service.cancel_task(task)

        task.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(task.status, 'cancelled')
        self.assertEqual(item.status, 'skipped')
        self.assertIn('已取消', item.error)
        self.assertEqual(task.skipped, 1)
        mock_finish.assert_called_once_with(self.agent, sid)

        batch_pick_service.cancel_task(task)  # 幂等
        self.assertEqual(BatchPickTask.objects.get(pk=task.pk).status, 'cancelled')

    def test_is_pick_session_boundaries(self):
        task = self._make_task(total=1)
        sid = batch_pick_service.pick_session_id(task.id, 3)
        self.assertTrue(batch_pick_service.is_pick_session(sid))
        self.assertTrue(batch_pick_service.is_pick_session(str(sid)))
        self.assertFalse(batch_pick_service.is_pick_session(1))
        self.assertFalse(batch_pick_service.is_pick_session(-999999))
        self.assertFalse(batch_pick_service.is_pick_session(None))
        self.assertFalse(batch_pick_service.is_pick_session('abc'))

    def test_is_pick_session_reserved_manual_namespace(self):
        # 人工会话保留段（repick 800M / capture 900M）即使能反解出任务 id 也不认领，
        # 否则同项目存在 task 80000/90000 时批量分流会抢占人工会话回执
        repick_sid = RepickService.repick_agent_session_id(1)
        capture_sid = AuthCaptureService.capture_session_id(1)
        self.assertGreaterEqual(-repick_sid, 800_000_000)
        self.assertGreaterEqual(-capture_sid, 900_000_000)
        self.assertFalse(batch_pick_service.is_pick_session(repick_sid))
        self.assertFalse(batch_pick_service.is_pick_session(capture_sid))

    def test_serialize_task_batches_and_whitelist(self):
        task = self._make_task(total=3)
        self._make_item(task, batch_key=0, batch_label='无登录态')
        self._make_item(task, batch_key=0, batch_label='无登录态', status='picked',
                        picked={'method': 'css selector', 'value': '#a',
                                'storage_state': {'cookies': []}})
        task2_item = self._make_item(task, batch_key=7, batch_label='登录态A')
        data = batch_pick_service.serialize_task(task)

        self.assertEqual(data['id'], task.id)
        self.assertEqual(data['agent_name'], 'Agent-1')
        self.assertEqual({b['key']: b['total'] for b in data['batches']},
                         {0: 2, 7: 1})
        batch0 = next(b for b in data['batches'] if b['key'] == 0)
        self.assertEqual((batch0['picked'], batch0['pending']), (1, 1))
        picked_item = next(i for i in data['items'] if i['status'] == 'picked')
        self.assertEqual(picked_item['picked'], {'method': 'css selector', 'value': '#a'})
        self.assertFalse(picked_item['confirmed'])
        self.assertNotIn('storage_state', picked_item['picked'])
        self.assertEqual(data['items'][2]['id'], task2_item.id)

    def test_wait_pick_ready_honours_stop(self):
        stop = threading.Event()
        stop.set()
        self.assertFalse(batch_pick_service._wait_pick_ready(-1, stop))
        self.assertTrue(batch_pick_service._wait_pick_ready(-1, threading.Event()))


class BatchPickConfirmTest(BatchPickTestBase):
    """确认回填：已绑元素改库、未绑建库绑步骤、幂等。"""

    def _setup_items(self):
        task = self._make_task(total=3)
        session = RecordSession.objects.create(
            project=self.project, name='来源会话', status='stopped',
            bound_case=self.case, created_by=self.user)
        element = Element.objects.create(
            project=self.project, name='已有按钮', method='xpath', value='//old',
            created_by=self.user)
        step_bound = RecordStep.objects.create(
            session=session, seq=1, action='click', value='//old')
        step_new = RecordStep.objects.create(
            session=session, seq=2, action='click', value='//new')
        item_bound = self._make_item(
            task, status='picked', element=element, record_step=step_bound,
            element_name='已有按钮', picked={'method': 'css selector', 'value': '#bound'})
        item_new = self._make_item(
            task, status='picked', record_step=step_new, element_name='新按钮',
            picked={'method': 'css selector', 'value': '#new',
                    'frame_chain': [{'index': 0}]})
        item_unbound = self._make_item(
            task, status='picked', element_name='无步骤按钮',
            picked={'method': 'css selector', 'value': '#loose'})
        return task, element, step_bound, step_new, item_bound, item_new, item_unbound

    def test_confirm_binds_elements_and_is_idempotent(self):
        (task, element, step_bound, step_new, item_bound, item_new,
         item_unbound) = self._setup_items()
        applied = {'same': False, 'affected_steps': 1, 'locators_version': 1}
        with patch(APPLY_LOCATOR, return_value=applied) as mock_apply:
            stats = batch_pick_service.confirm_task(task, self.user)

            self.assertEqual(stats, {'updated_elements': 3, 'bound_steps': 2,
                                     'unbound_steps': 1, 'skipped': 0})
            self.assertEqual(mock_apply.call_count, 3)
            first_args = mock_apply.call_args_list[0].args
            self.assertEqual(first_args[0].id, element.id)
            self.assertEqual(first_args[2], 'css selector')
            self.assertEqual(first_args[3], '#bound')
            self.assertEqual(first_args[4], self.user)

            step_bound.refresh_from_db()
            step_new.refresh_from_db()
            new_element = Element.objects.get(name='新按钮')
            self.assertEqual(step_bound.element_id, element.id)
            self.assertEqual(step_new.element_id, new_element.id)

            item_bound.refresh_from_db()
            item_new.refresh_from_db()
            item_unbound.refresh_from_db()
            self.assertEqual(item_bound.element_id, element.id)
            self.assertEqual(item_new.element_id, new_element.id)
            self.assertIsNotNone(item_unbound.element_id)
            self.assertTrue(item_bound.picked[batch_pick_service.CONFIRMED_KEY])

            second = batch_pick_service.confirm_task(task, self.user)
            self.assertEqual(second, {'updated_elements': 0, 'bound_steps': 0,
                                      'unbound_steps': 0, 'skipped': 3})
            self.assertEqual(mock_apply.call_count, 3)

    def test_confirm_reuses_same_named_element(self):
        task = self._make_task(total=1)
        existing = Element.objects.create(
            project=self.project, name='复用按钮', method='xpath', value='//same')
        self._make_item(task, status='picked', element_name='复用按钮',
                        picked={'method': 'css selector', 'value': '#same'})
        with patch(APPLY_LOCATOR, return_value={
                'same': True, 'affected_steps': 0, 'locators_version': 0}) as mock_apply:
            stats = batch_pick_service.confirm_task(task, self.user)
        self.assertEqual(Element.objects.filter(name='复用按钮').count(), 1)
        self.assertEqual(mock_apply.call_args.args[0].id, existing.id)
        self.assertEqual(stats['skipped'], 1)
        self.assertEqual(stats['updated_elements'], 0)

    def test_confirm_via_api(self):
        task = self._make_task(total=1)
        item = self._make_item(task, status='picked', element_name='接口按钮',
                               picked={'method': 'css selector', 'value': '#api'})
        with patch(APPLY_LOCATOR, return_value={
                'same': False, 'affected_steps': 0, 'locators_version': 1}):
            response = self.client.post(f'/api/v1/ui/batch-pick/{task.id}/confirm/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['updated_elements'], 1)
        item.refresh_from_db()
        self.assertIsNotNone(item.element_id)

        resume = self.client.post(f'/api/v1/ui/batch-pick/{task.id}/resume/')
        self.assertEqual(resume.status_code, 409)  # running 状态不可续跑

    def test_apply_locator_contract(self):
        """_apply_locator → element_repair.apply_locator 的关键字口径（跨模块契约）。"""
        import apps.ui_auto.services as services_pkg

        element = Element.objects.create(
            project=self.project, name='契约按钮', method='xpath', value='//old')
        fake = types.ModuleType('apps.ui_auto.services.element_repair')
        fake.apply_locator = lambda target, **kwargs: kwargs
        with patch.dict(sys.modules, {'apps.ui_auto.services.element_repair': fake}), \
                patch.object(services_pkg, 'element_repair', fake, create=True):
            result = batch_pick_service._apply_locator(
                element, {'method': 'css selector', 'value': '#a', 'elem_index': '3',
                          'locators': [{'method': 'xpath', 'value': '//a'}],
                          'tag_html': '<a/>', 'frame_chain': [{'index': 1}]},
                'css selector', '#a', self.user, 88)

        self.assertEqual(result['method'], 'css selector')
        self.assertEqual(result['value'], '#a')
        self.assertEqual(result['elem_index'], 3)
        self.assertEqual(result['tag_html'], '<a/>')
        self.assertEqual(result['source'], 'repick')
        self.assertIsNone(result['expected_version'])
        self.assertEqual(result['run_id'], 88)
        self.assertEqual(result['user'], self.user)
        self.assertEqual(result['extra'], {'frame_chain': [{'index': 1}]})


class BatchPickDispatchLoopTest(BatchPickTestBase):
    """派发主体（同步直调，不起线程）：分批串行、完成态、超时与未就绪暂停。"""

    def test_loop_runs_batches_serially_and_completes(self):
        task = self._make_task(status='queued', total=2)
        item_a = self._make_item(task, batch_key=0, batch_label='无登录态', url=HOST)
        item_b = self._make_item(task, batch_key=7, batch_label='登录态A', url=HOST)
        sessions = []

        def fake_start(agent, session_id, config):
            sessions.append(('start', session_id, config))

        def fake_finish(agent, session_id):
            sessions.append(('finish', session_id))

        def fake_dispatch(task_obj, agent_obj, session_id, item_obj):
            BatchPickItem.objects.filter(pk=item_obj.pk).update(
                status='picked', picked={'method': 'css selector', 'value': '#x'},
                finished_at=timezone.now())

        with patch.object(agent_service, 'start_pick_session', side_effect=fake_start), \
                patch.object(agent_service, 'finish_pick_session', side_effect=fake_finish), \
                patch.object(batch_pick_service, '_dispatch_item',
                             side_effect=fake_dispatch), \
                patch.object(batch_pick_service, 'PICK_BATCH_GAP_SECONDS', 0):
            batch_pick_service._dispatch_loop(task.id)

        task.refresh_from_db()
        self.assertEqual(task.status, 'completed')
        self.assertEqual((task.picked, task.failed, task.skipped), (2, 0, 0))
        self.assertEqual([row[0] for row in sessions],
                         ['start', 'finish', 'start', 'finish'])
        self.assertEqual(sessions[0][1], batch_pick_service.pick_session_id(task.id, 1))
        self.assertEqual(sessions[2][1], batch_pick_service.pick_session_id(task.id, 2))
        # pick 会话不预置 host：导航由逐项 execute_action(goto) 承担，避免 networkidle 拖慢 ready
        self.assertEqual(sessions[0][2]['host'], '')
        self.assertEqual(BatchPickItem.objects.get(pk=item_a.pk).session_id,
                         batch_pick_service.pick_session_id(task.id, 1))
        self.assertEqual(BatchPickItem.objects.get(pk=item_b.pk).session_id,
                         batch_pick_service.pick_session_id(task.id, 2))

    def test_item_timeout_marks_failed_and_keeps_going(self):
        task = self._make_task(status='queued', total=1)
        item = self._make_item(task, batch_key=0, url=HOST)
        with patch.object(batch_pick_service, 'PICK_ITEM_TIMEOUT', 0), \
                patch.object(batch_pick_service, 'PICK_BATCH_GAP_SECONDS', 0), \
                patch.object(agent_service, 'start_pick_session'), \
                patch.object(agent_service, 'finish_pick_session'):
            batch_pick_service._dispatch_loop(task.id)

        task.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(item.status, 'timeout')
        self.assertIn('超时', item.error)
        self.assertEqual(task.status, 'failed')
        self.assertEqual((task.picked, task.failed), (0, 1))

    def test_ready_timeout_pauses_task(self):
        task = self._make_task(status='queued', total=1)
        item = self._make_item(task, batch_key=0, url=HOST)
        with patch.object(agent_channel, 'read_dispatch_pending', return_value=123), \
                patch.object(batch_pick_service, 'PICK_POLL_INTERVAL', 0), \
                patch.object(agent_service, 'start_pick_session'), \
                patch.object(agent_service, 'finish_pick_session'), \
                override_settings(AGENT_READY_TIMEOUT=0):
            batch_pick_service._dispatch_loop(task.id)

        task.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(task.status, 'paused')
        self.assertIn('未就绪', task.error)
        self.assertEqual(item.status, 'pending')


class PickSessionChannelTest(BatchPickTestBase):
    """agent_service pick 会话下发与收口（通道全程 mock）。"""

    def test_start_pick_session_sends_kind_pick(self):
        agent_service.start_pick_session(
            self.agent, -10001, {'host': HOST, 'viewport': {'width': 1280, 'height': 720}})

        self.mocks['acquire_session_map'].assert_called_once_with(self.agent.id, -10001)
        self.mocks['send_command'].assert_called_once()
        args = self.mocks['send_command'].call_args.args
        self.assertEqual(args[0], self.agent.id)
        self.assertEqual(args[1], 'start_session')
        self.assertEqual(args[2]['session_id'], -10001)
        self.assertEqual(args[2]['config']['kind'], 'pick')
        self.assertEqual(args[2]['config']['host'], HOST)
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 'busy')

    def test_start_pick_session_failure_types(self):
        self.mocks['acquire_session_map'].return_value = False
        with self.assertRaises(agent_service.AgentSessionBusy):
            agent_service.start_pick_session(self.agent, -10002, {})

        self.mocks['acquire_session_map'].return_value = None
        with self.assertRaises(agent_service.AgentChannelUnavailable):
            agent_service.start_pick_session(self.agent, -10003, {})

        Agent.objects.filter(pk=self.agent.pk).update(status='offline')
        self.agent.refresh_from_db()
        with self.assertRaises(agent_service.AgentOffline):
            agent_service.start_pick_session(self.agent, -10004, {})

    def test_finish_pick_session_releases_even_on_channel_error(self):
        self.mocks['send_command'].side_effect = agent_channel.ChannelUnavailable('down')
        agent_service.finish_pick_session(self.agent, -10005)

        self.mocks['release_session_map'].assert_called_once_with(self.agent.id, -10005)
        self.mocks['clear_dispatch_pending'].assert_called_once_with(-10005)
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 'online')


class AgentConsumerPickRoutingTest(BatchPickTestBase):
    """Consumer 上行分流：pick_result 入白名单，pick 会话不走 RecordSession 链路。"""

    def setUp(self):
        super().setUp()
        # consumer 各 _on_* 走 channels.db.database_sync_to_async，其 thread_handler 进出都会
        # 调 close_old_connections()：TestCase 事务内 autocommit 已关，这会真关掉 psycopg 连接
        # 而 wrapper 仍持旧对象（SQLite 内存库 no-op），后续 SQL 全报 “connection is closed”。
        # 本类只验路由分流，连接保洁与断言无关，按测试边界置空。
        self._patches.append(patch.object(channels_db, 'close_old_connections'))
        self._patches[-1].start()
        self.consumer = AgentConsumer()
        self.consumer.agent = SimpleNamespace(id=self.agent.id,
                                              project_id=self.project.id)
        self.consumer.agent_id = self.agent.id
        self.session_id = -10001

    async def test_pick_result_routes_to_service_with_dedupe(self):
        payload = {'session_id': self.session_id, 'request_seq': 5,
                   'picked': {'method': 'css selector', 'value': '#a'}}
        with patch.object(batch_pick_service, 'on_pick_result',
                          return_value=True) as mock_pick:
            await self.consumer._on_pick_result(payload, {'seq': 9})
            await self.consumer._on_pick_result(payload, {'seq': 9})
        mock_pick.assert_called_once()
        self.assertEqual(mock_pick.call_args.args[1], self.session_id)
        self.assertEqual(mock_pick.call_args.args[2]['value'], '#a')

    async def test_session_ready_short_circuits_for_pick(self):
        payload = {'session_id': self.session_id, 'request_seq': 1}
        with patch.object(batch_pick_service, 'on_session_ready',
                          return_value=True) as mock_ready, \
                patch.object(agent_service, 'mark_session_ready') as mock_mark:
            await self.consumer._on_session_ready(payload, {'seq': 1})
        mock_ready.assert_called_once()
        mock_mark.assert_not_called()

    async def test_session_closed_short_circuits_for_pick(self):
        payload = {'session_id': self.session_id, 'request_seq': 2, 'reason': 'x'}
        with patch.object(batch_pick_service, 'on_session_closed',
                          return_value=True) as mock_closed, \
                patch.object(agent_service, 'finish_agent_session') as mock_finish:
            await self.consumer._on_session_closed(payload, {'seq': 2}, 'session_closed')
        mock_closed.assert_called_once()
        mock_finish.assert_not_called()

    async def test_session_step_for_pick_session_is_dropped(self):
        with patch.object(batch_pick_service, 'is_pick_session',
                          return_value=True) as mock_pick:
            await self.consumer._on_session_step({
                'session_id': self.session_id, 'step': {'action': 'click'}})
        mock_pick.assert_called_once_with(self.session_id)
        self.assertEqual(self.consumer._step_buffers, {})

    async def test_session_step_for_record_session_is_buffered(self):
        with patch.object(batch_pick_service, 'is_pick_session',
                          return_value=False) as mock_pick:
            await self.consumer._on_session_step({
                'session_id': 12, 'step': {'action': 'click'}})
        mock_pick.assert_not_called()
        self.assertIn(12, self.consumer._step_buffers)


class BatchPickActionFailureTest(BatchPickTestBase):
    """导航失败跳过（Story 边界 3）：goto 回执 ok=false → 当前项 failed，后续继续。"""

    def test_goto_failure_marks_item_failed(self):
        task = self._make_task(status='running', total=1)
        # pick 会话 id 由任务 id 反解（is_pick_session）：必须按真实 task.id 生成，
        # 硬编码 -10001 只在 SQLite 撞上回滚后的 pk=1 才成立（PG 序列不回滚）
        sid = batch_pick_service.pick_session_id(task.id, 1)
        item = self._make_item(task, status='waiting', session_id=sid)
        handled = batch_pick_service.on_action_result(
            self.agent, sid, {'ok': False, 'error': 'net::ERR_NAME_NOT_RESOLVED'})
        self.assertTrue(handled)
        item.refresh_from_db()
        self.assertEqual(item.status, 'failed')
        self.assertIn('ERR_NAME_NOT_RESOLVED', item.error)
        task.refresh_from_db()
        self.assertEqual(task.failed, 1)

    def test_goto_success_keeps_waiting(self):
        task = self._make_task(status='running', total=1)
        sid = batch_pick_service.pick_session_id(task.id, 2)
        item = self._make_item(task, status='waiting', session_id=sid)
        batch_pick_service.on_action_result(self.agent, sid, {'ok': True})
        item.refresh_from_db()
        self.assertEqual(item.status, 'waiting')

    def test_non_pick_session_returns_false(self):
        self.assertFalse(batch_pick_service.on_action_result(
            self.agent, 12, {'ok': False, 'error': 'x'}))


class BatchPickTerminalCloseTest(BatchPickTestBase):
    """批末正常 stop_session 回执不得把已完成任务翻回 paused（真实 E2E 发现）。"""

    def test_session_closed_after_completed_keeps_terminal_state(self):
        task = self._make_task(status='completed', total=1)
        sid = batch_pick_service.pick_session_id(task.id, 3)
        item = self._make_item(task, status='picked', session_id=sid,
                               finished_at=timezone.now())
        handled = batch_pick_service.on_session_closed(self.agent, sid, 'stopped')
        self.assertTrue(handled)
        task.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(task.status, 'completed')
        self.assertEqual(item.status, 'picked')


class BatchPickNormalCloseTest(BatchPickTestBase):
    """批末 stop_session 的正常断开：没有进行中项时不得把任务置 paused（真实 E2E 发现）。"""

    def test_close_without_active_item_does_not_pause(self):
        task = self._make_task(status='running', total=1)
        sid = batch_pick_service.pick_session_id(task.id, 4)
        self._make_item(task, status='picked', session_id=sid,
                        finished_at=timezone.now())
        handled = batch_pick_service.on_session_closed(self.agent, sid, 'stopped')
        self.assertTrue(handled)
        task.refresh_from_db()
        self.assertEqual(task.status, 'running')


class BatchPickAgentOfflineTest(BatchPickTestBase):
    """Agent 硬断线（进程被杀/网络断）不回 session_closed：离线扫描要暂停拾取任务。"""

    def test_agent_offline_pauses_running_task(self):
        task = self._make_task(status='running', total=1)
        item = self._make_item(task, status='waiting', session_id=-10005)
        paused = batch_pick_service.on_agent_offline(self.agent)
        self.assertEqual(paused, 1)
        task.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(task.status, 'paused')
        self.assertEqual(item.status, 'pending')
        self.assertIn('离线', item.error)

    def test_scan_offline_agents_pauses_pick_task(self):
        self.agent.status = 'online'
        self.agent.last_heartbeat_at = timezone.now() - timedelta(seconds=300)
        self.agent.save(update_fields=['status', 'last_heartbeat_at'])
        task = self._make_task(status='running', total=1)
        item = self._make_item(task, status='waiting', session_id=-10006)
        offline = agent_service.scan_offline_agents()
        self.assertIn(self.agent.id, offline)
        task.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(task.status, 'paused')
        self.assertEqual(item.status, 'pending')


class BatchPickFinishOfflineTest(BatchPickTestBase):
    """批末收口不得把已判离线的 Agent 翻回 online（离线扫描竞态）。"""

    def test_finish_pick_session_keeps_offline_agent(self):
        self.agent.status = 'offline'
        self.agent.save(update_fields=['status'])
        agent_service.finish_pick_session(self.agent, -10007)
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.status, 'offline')


class BatchPickStartupRecoveryTest(BatchPickTestBase):
    """P2：web 重启后 queued/running 任务无线程驱动 → 启动恢复置 paused 可续跑。"""

    def test_recover_pauses_running_and_queued(self):
        running = self._make_task(status='running', total=1)
        waiting = self._make_item(running, status='waiting', session_id=-10008)
        queued = self._make_task(status='queued', total=1)
        done = self._make_task(status='completed', total=1)
        recovered = batch_pick_service.recover_on_startup()
        self.assertEqual(recovered, 2)
        running.refresh_from_db()
        waiting.refresh_from_db()
        queued.refresh_from_db()
        done.refresh_from_db()
        self.assertEqual(running.status, 'paused')
        self.assertEqual(waiting.status, 'pending')
        self.assertIn('服务重启', waiting.error)
        self.assertEqual(queued.status, 'paused')
        self.assertEqual(done.status, 'completed')

    def test_resume_running_rejected(self):
        task = self._make_task(status='running', total=1)
        with self.assertRaises(batch_pick_service.BatchPickConflict):
            batch_pick_service.resume_task(task)
        task.refresh_from_db()
        self.assertEqual(task.status, 'running')


class BatchPickAllBusyMessageTest(BatchPickTestBase):
    """P3：自动选 Agent 时区分「没有在线」与「在线但全忙」。"""

    def test_all_online_agents_busy_message(self):
        with patch.object(agent_channel, 'occupied_session_id', return_value=-12345):
            with self.assertRaises(batch_pick_service.BatchPickConflict) as ctx:
                batch_pick_service._resolve_agent(self.project, None)
        self.assertIn('均被占用', str(ctx.exception))
