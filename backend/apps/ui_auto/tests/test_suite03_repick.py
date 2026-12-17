"""元素级手动拾取 repick 扩展测试（US-SUITE-03 C）。

覆盖：元素级发起三档入口地址（显式 url / 元素首个绑定步骤会话 host / 缺地址 400）；
元素不存在或已删除 400、非成员 403、元素级互斥 409 与终态释放；confirm 走元素落点
（写 Element 主定位 + locators_version 自增 + ElementChangeLog(source='repick')），
step_id=None 时跳过步骤查询且绑定步骤原样不动；同值幂等不涨版本。
worker/浏览器全 mock（形态参考 test_repair02；线程随 cancel 收口）。
"""
import json
import time
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto import repick_views
from apps.ui_auto.models import AuthProfile, Element, ElementChangeLog, RecordSession, RecordStep
from apps.ui_auto.services.repick_service import RepickConflictError, RepickService


def _mock_playwright():
    page = MagicMock(name='page')
    page.url = 'http://x.com/'
    page.is_closed.return_value = False  # 默认存活（MagicMock 真值会被判成已关闭）
    context = MagicMock(name='context')
    context.new_page.return_value = page
    browser = MagicMock(name='browser')
    browser.new_context.return_value = context
    pw = MagicMock(name='playwright')
    pw.chromium.launch.return_value = browser
    cm = MagicMock(name='sync_playwright_cm')
    cm.start.return_value = pw
    return page, context, cm


def make_fixtures(tc):
    tc.user = User.objects.create_user(username='testuser', password='12345')
    tc.project = Project.objects.create(
        name='P', owner=tc.user, environments=['http://x.com'])
    tc.session = RecordSession.objects.create(
        project=tc.project, name='S', host='http://x.com/', status='stopped',
        created_by=tc.user)


PICKED_PAYLOAD = {
    'method': 'css selector', 'value': '#new-btn', 'elem_index': 2,
    'locators': [{'method': 'xpath', 'value': '//button[1]'}],
    'tag_html': '<button id="new-btn">保存</button>', 'text': '保存',
    'frame_chain': [{'selector': '#frame-a', 'url': ''}],
    'page_url': 'http://x.com/form',
}


class _ElementRepickMixin:
    """patch playwright/读盘 + 用独立服务实例，避免模块单例跨用例串扰。"""

    def _start_patching(self):
        p1 = patch('apps.ui_auto.services.repick_service.sync_playwright')
        self.mock_pw = p1.start()
        self.addCleanup(p1.stop)
        p2 = patch('apps.ui_auto.services.repick_service._read_picker_scripts',
                   return_value=('CHAIN_JS', 'PICKER_JS'))
        p2.start()
        self.addCleanup(p2.stop)
        self.page, self.context, _cm = _mock_playwright()
        self.mock_pw.return_value = _cm

    @property
    def picked_handler(self):
        """最近一次 expose_binding 注册的 __repickPicked 回调。"""
        return self.context.expose_binding.call_args[0][1]

    def _pick(self, payload=None):
        self.picked_handler(MagicMock(name='source'), json.dumps(payload or PICKED_PAYLOAD))

    def _teardown_all(self):
        svc = repick_views.repick_service
        for rid in list(svc._pickings):
            svc.cancel_repick(rid)


class ElementRepickStartTest(_ElementRepickMixin, TestCase):
    """元素级发起门禁族（API 全链路；worker 跑在 mock playwright 上）。"""

    def setUp(self):
        make_fixtures(self)
        self.element = Element.objects.create(
            project=self.project, name='保存按钮', method='css selector', value='#old')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self._start_patching()
        repick_views.repick_service = RepickService()
        self.addCleanup(self._teardown_all)

    def _url(self, element_id=None):
        return f'/api/v1/ui/elements/{element_id or self.element.id}/repick/'

    def test_start_with_explicit_url(self):
        res = self.client.post(self._url(), {'url': 'http://x.com/form'}, format='json')
        self.assertEqual(res.status_code, 200)
        repick_id = res.json()['data']['repick_id']
        self.assertEqual(self.page.goto.call_args[0][0], 'http://x.com/form')
        state = repick_views.repick_service.get_picking(repick_id)['state']
        self.assertIsNone(state['step_id'])
        self.assertEqual(state['element_id'], self.element.id)
        self.assertEqual(state['host'], 'http://x.com/form')
        body = self.client.get(f'/api/v1/ui/repick/{repick_id}/').json()['data']
        self.assertEqual(body['status'], 'waiting')
        self.assertIsNone(body['step_id'])
        launch_args = self.mock_pw.return_value.start.return_value.chromium.launch.call_args[1]['args']
        self.assertIn(f'--uitest-repick={repick_id}', launch_args)

    def test_start_falls_back_to_bound_step_host(self):
        RecordStep.objects.create(session=self.session, seq=1, action='click',
                                  method='css selector', value='#old', element=self.element)
        res = self.client.post(self._url(), {}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.page.goto.call_args[0][0], 'http://x.com/')
        state = repick_views.repick_service.get_picking(
            res.json()['data']['repick_id'])['state']
        self.assertEqual(state['host'], 'http://x.com/')
        self.assertEqual(state['session_id'], self.session.id)

    def test_start_injects_environment_default_auth_profile(self):
        storage_state = {
            'cookies': [{'name': 'sid', 'value': 'test-session', 'domain': 'x.com', 'path': '/'}],
            'origins': [],
        }
        AuthProfile.objects.create(
            project=self.project, name='默认登录态', host=self.session.host,
            storage_state=storage_state, last_refreshed_at=timezone.now(), is_default=True)
        RecordStep.objects.create(session=self.session, seq=1, action='click',
                                  method='css selector', value='#old', element=self.element)

        res = self.client.post(self._url(), {}, format='json')

        self.assertEqual(res.status_code, 200)
        browser = self.mock_pw.return_value.start.return_value.chromium.launch.return_value
        self.assertEqual(browser.new_context.call_args.kwargs['storage_state'], storage_state)

    def test_start_missing_url_400(self):
        res = self.client.post(self._url(), {}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('缺少拾取入口地址', res.json()['message'])
        self.assertEqual(repick_views.repick_service._pickings, {})  # 未登记半成品

    def test_element_not_found_400(self):
        res = self.client.post(self._url(999999), {}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('元素不存在或已删除', res.json()['message'])

    def test_non_member_403(self):
        other = User.objects.create_user(username='outsider', password='12345')
        c2 = APIClient()
        c2.force_authenticate(other)
        res = c2.post(self._url(), {'url': 'http://x.com/'}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(repick_views.repick_service._pickings, {})

    def test_element_mutex_409_and_release(self):
        res = self.client.post(self._url(), {'url': 'http://x.com/'}, format='json')
        self.assertEqual(res.status_code, 200)
        rid = res.json()['data']['repick_id']
        res2 = self.client.post(self._url(), {'url': 'http://x.com/'}, format='json')
        self.assertEqual(res2.status_code, 409)
        self.assertIn('该元素已有进行中的拾取', res2.json()['message'])
        self.client.post(f'/api/v1/ui/repick/{rid}/cancel/', {}, format='json')
        res3 = self.client.post(self._url(), {'url': 'http://x.com/'}, format='json')
        self.assertEqual(res3.status_code, 200)


class ElementRepickConfirmTest(_ElementRepickMixin, TestCase):
    """元素级 confirm：step_id=None 直走元素落点 + 版本自增 + 审计。"""

    def setUp(self):
        make_fixtures(self)
        self.element = Element.objects.create(
            project=self.project, name='保存按钮', method='css selector', value='#old')
        self.bound_step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#old', element=self.element)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self._start_patching()
        repick_views.repick_service = RepickService()
        self.addCleanup(self._teardown_all)

    def _start_and_pick(self, element_id=None, payload=None, url='http://x.com/form'):
        res = self.client.post(f'/api/v1/ui/elements/{element_id or self.element.id}/repick/',
                               {'url': url}, format='json')
        self.assertEqual(res.status_code, 200)
        repick_id = res.json()['data']['repick_id']
        self._pick(payload)
        body = self.client.get(f'/api/v1/ui/repick/{repick_id}/').json()['data']
        self.assertEqual(body['status'], 'picked')
        self.assertIsNone(body['step_id'])
        return repick_id

    def _confirm(self, repick_id):
        return self.client.post(f'/api/v1/ui/repick/{repick_id}/confirm/', {}, format='json')

    def test_confirm_writes_element_bumps_version_and_audit(self):
        rid = self._start_and_pick()
        res = self._confirm(rid)
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body['data']['updated'], 'element')
        self.assertEqual(body['data']['affected_steps'], 1)
        self.element.refresh_from_db()
        self.assertEqual(self.element.method, 'css selector')
        self.assertEqual(self.element.value, '#new-btn')
        self.assertEqual(self.element.elem_index, 2)
        self.assertEqual(self.element.locators, PICKED_PAYLOAD['locators'])
        self.assertEqual(self.element.extra['frame_chain'], PICKED_PAYLOAD['frame_chain'])
        self.assertEqual(self.element.locators_version, 1)  # 改库确认版本自增
        log = ElementChangeLog.objects.get(element=self.element)
        self.assertEqual((log.old_method, log.old_value), ('css selector', '#old'))
        self.assertEqual((log.new_method, log.new_value), ('css selector', '#new-btn'))
        self.assertEqual(log.confidence, 1.0)
        self.assertEqual(log.source, 'repick')
        self.bound_step.refresh_from_db()  # 元素级拾取不回填绑定步骤
        self.assertEqual(self.bound_step.value, '#old')
        state = repick_views.repick_service.get_picking(rid)['state']
        self.assertEqual(state['status'], 'completed')

    def test_confirm_same_values_no_version_bump(self):
        el = Element.objects.create(
            project=self.project, name='幂等元素', method='css selector', value='#a')
        payload = dict(PICKED_PAYLOAD, value='#a', elem_index=0, locators=[], frame_chain=[])
        rid = self._start_and_pick(element_id=el.id, payload=payload)
        res = self._confirm(rid)
        self.assertEqual(res.status_code, 200)
        self.assertIn('已更新为相同定位', res.json()['message'])
        el.refresh_from_db()
        self.assertEqual(el.locators_version, 0)  # 同值幂等分支不涨版本
        self.assertEqual(ElementChangeLog.objects.count(), 0)

    def test_confirm_element_deleted_400(self):
        rid = self._start_and_pick()
        self.element.delete()  # state 内 element_id 快照仍能识别「已关联但被删」
        res = self._confirm(rid)
        self.assertEqual(res.status_code, 400)
        self.assertIn('已被删除', res.json()['message'])


class ElementRepickServiceTest(_ElementRepickMixin, TransactionTestCase):
    """服务层入口地址解析/互斥释放/已删元素（worker 线程跨线程，TransactionTestCase）。"""

    def setUp(self):
        make_fixtures(self)
        self.element = Element.objects.create(
            project=self.project, name='E', method='css selector', value='#old')
        self._start_patching()
        self.svc = RepickService()
        self.addCleanup(self._cancel_local)

    def _cancel_local(self):
        for rid in list(self.svc._pickings):
            self.svc.cancel_repick(rid)

    def _wait_status(self, svc, rid, expect, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = svc.get_picking(rid)['state']['status']
            if st == expect:
                return st
            time.sleep(0.2)
        return svc.get_picking(rid)['state']['status']

    def test_start_without_step_or_element_raises(self):
        with self.assertRaises(ValueError) as ctx:
            self.svc.start_repick()
        self.assertIn('二选一', str(ctx.exception))

    def test_deleted_element_start_raises(self):
        el = Element.objects.create(
            project=self.project, name='将被删', method='css selector', value='#x')
        el.delete()
        with self.assertRaises(ValueError) as ctx:
            self.svc.start_repick(element=el, url='http://x.com/')
        self.assertIn('元素不存在或已删除', str(ctx.exception))

    def test_element_start_requires_url_without_bound_step(self):
        with self.assertRaises(ValueError) as ctx:
            self.svc.start_repick(element=self.element)
        self.assertIn('缺少拾取入口地址', str(ctx.exception))
        self.assertEqual(self.svc._pickings, {})

    def test_explicit_url_wins_over_bound_host(self):
        RecordStep.objects.create(session=self.session, seq=1, action='click',
                                  method='css selector', value='#old', element=self.element)
        rid = self.svc.start_repick(element=self.element, url='http://other.example/form')
        self.assertEqual(self.page.goto.call_args[0][0], 'http://other.example/form')
        self.assertEqual(self.svc.get_picking(rid)['state']['host'], 'http://other.example/form')
        self.svc.cancel_repick(rid)

    def test_step_start_falls_back_to_element_bound_host(self):
        RecordStep.objects.create(session=self.session, seq=1, action='click',
                                  method='css selector', value='#old', element=self.element)
        no_host = RecordSession.objects.create(
            project=self.project, name='S2', host='', status='stopped',
            created_by=self.user)
        step = RecordStep.objects.create(
            session=no_host, seq=1, action='click',
            method='css selector', value='#old', element=self.element)
        rid = self.svc.start_repick(step)
        self.assertEqual(self.page.goto.call_args[0][0], 'http://x.com/')
        self.svc.cancel_repick(rid)

    def test_element_mutex_released_after_cancel(self):
        rid = self.svc.start_repick(element=self.element, url='http://x.com/')
        self.assertEqual(self.svc.get_picking(rid)['state']['status'], 'waiting')
        self.assertEqual(self.svc._by_element[self.element.id], rid)
        with self.assertRaises(RepickConflictError):
            self.svc.start_repick(element=self.element, url='http://x.com/')
        self.svc.cancel_repick(rid)
        # 终态释放互斥：可再发起（旧 worker 收口不会误删新条目）
        rid2 = self.svc.start_repick(element=self.element, url='http://x.com/')
        self.assertNotEqual(rid2, rid)
        self.assertEqual(self.svc._by_element[self.element.id], rid2)
        self.svc.cancel_repick(rid2)

    @patch('apps.ui_auto.services.repick_service.REPICK_WAIT_SECONDS', 1)
    def test_timeout_releases_element_mutex(self):
        rid = self.svc.start_repick(element=self.element, url='http://x.com/')
        self.assertEqual(self._wait_status(self.svc, rid, 'timeout'), 'timeout')
        self.assertFalse(self.svc._is_active_locked(rid))
        rid2 = self.svc.start_repick(element=self.element, url='http://x.com/')
        self.assertNotEqual(rid2, rid)
        self.svc.cancel_repick(rid2)
