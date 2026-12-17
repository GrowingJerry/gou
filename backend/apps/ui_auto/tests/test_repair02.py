"""点选式元素拾取 re-pick 测试（US-REPAIR-02）。

覆盖：发起门禁族（录制中 400/同步骤互斥 409/并发预算 409/非成员 403/步骤不存在 404）；
confirm 双落点（未关联回填步骤 method/value/elem_index/frame_chain/locators 全落 /
已关联改库 Element 主定位+locators+审计 source='repick' confidence=1.0+影响摘要计数）；
幂等（同值 confirm 提示且不写审计）；元素已删 400 引导；cancel/timeout/关浏览器
状态机（worker 用 mock playwright，形态参考 test_verify03._mock_playwright）。
picker 脚本（selector_chain.js/repicker.js）属前端切片交付物，此处一律 patch 读盘。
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
from apps.ui_auto.models import (
    AuthProfile, Element, ElementChangeLog, RecordSession, RecordStep,
    TestCase as UiTestCase,
)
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


def mk_step(session, seq, action='click', **kw):
    return RecordStep.objects.create(session=session, seq=seq, action=action, **kw)


PICKED_PAYLOAD = {
    'method': 'css selector', 'value': '#new-btn', 'elem_index': 2,
    'locators': [{'method': 'xpath', 'value': '//button[1]'}],
    'tag_html': '<button id="new-btn">保存</button>', 'text': '保存',
    'frame_chain': [{'selector': '#frame-a', 'url': ''}],
    'page_url': 'http://x.com/form',
}


class _RepickServiceMixin:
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

    def _pick(self, payload):
        self.picked_handler(MagicMock(name='source'), json.dumps(payload))


class RepickGateEndpointTest(_RepickServiceMixin, TestCase):
    """发起门禁族 + 端点校验面（API 全链路；worker 跑在 mock playwright 上）。"""

    def setUp(self):
        make_fixtures(self)
        self.step = mk_step(self.session, 1, method='css selector', value='#old')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self._start_patching()
        # 端点走模块单例：换成干净实例 + 用例间收口残留 worker
        repick_views.repick_service = RepickService()
        self.addCleanup(self._teardown_all)

    def _teardown_all(self):
        svc = repick_views.repick_service
        for rid in list(svc._pickings):
            svc.cancel_repick(rid)

    def _repick_url(self, step_id):
        return f'/api/v1/ui/record-steps/{step_id}/repick/'

    def test_start_success_then_status_waiting(self):
        res = self.client.post(self._repick_url(self.step.id), {}, format='json')
        self.assertEqual(res.status_code, 200)
        repick_id = res.json()['data']['repick_id']
        res2 = self.client.get(f'/api/v1/ui/repick/{repick_id}/')
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.json()['data']['status'], 'waiting')
        self.assertEqual(res2.json()['data']['step_id'], self.step.id)
        # 干净浏览器：双 init script 注入 + 拾取 binding，进程标签带 repick id
        self.assertEqual(self.context.add_init_script.call_count, 2)
        self.assertEqual(self.context.expose_binding.call_args[0][0], '__repickPicked')
        launch_args = self.mock_pw.return_value.start.return_value.chromium.launch.call_args[1]['args']
        self.assertIn(f'--uitest-repick={repick_id}', launch_args)
        browser = self.mock_pw.return_value.start.return_value.chromium.launch.return_value
        self.assertIsNone(browser.new_context.call_args.kwargs['storage_state'])

    def test_start_injects_bound_case_auth_profile(self):
        storage_state = {
            'cookies': [{'name': 'sid', 'value': 'test-session', 'domain': 'x.com', 'path': '/'}],
            'origins': [],
        }
        profile = AuthProfile.objects.create(
            project=self.project, name='admin', host=self.session.host,
            storage_state=storage_state, last_refreshed_at=timezone.now())
        case = UiTestCase.objects.create(
            project=self.project, name='登录态用例', auth_profile=profile)
        self.session.bound_case = case
        self.session.save(update_fields=['bound_case'])

        res = self.client.post(self._repick_url(self.step.id), {}, format='json')

        self.assertEqual(res.status_code, 200)
        browser = self.mock_pw.return_value.start.return_value.chromium.launch.return_value
        self.assertEqual(browser.new_context.call_args.kwargs['storage_state'], storage_state)

    def test_recording_session_400(self):
        self.session.status = 'recording'
        self.session.save(update_fields=['status'])
        res = self.client.post(self._repick_url(self.step.id), {}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('录制中', res.json()['message'])

    def test_step_not_found_404(self):
        res = self.client.post(self._repick_url(999999), {}, format='json')
        self.assertEqual(res.status_code, 404)

    def test_non_member_403(self):
        other = User.objects.create_user(username='outsider', password='12345')
        c2 = APIClient()
        c2.force_authenticate(other)
        self.assertEqual(c2.post(self._repick_url(self.step.id), {}, format='json').status_code, 403)
        res = self.client.post(self._repick_url(self.step.id), {}, format='json')
        rid = res.json()['data']['repick_id']
        self.assertEqual(c2.get(f'/api/v1/ui/repick/{rid}/').status_code, 403)
        self.assertEqual(c2.post(f'/api/v1/ui/repick/{rid}/confirm/', {}, format='json').status_code, 403)
        self.assertEqual(c2.post(f'/api/v1/ui/repick/{rid}/cancel/', {}, format='json').status_code, 403)

    def test_same_step_mutex_409(self):
        res = self.client.post(self._repick_url(self.step.id), {}, format='json')
        self.assertEqual(res.status_code, 200)
        res2 = self.client.post(self._repick_url(self.step.id), {}, format='json')
        self.assertEqual(res2.status_code, 409)
        self.assertIn('进行中', res2.json()['message'])

    def test_project_budget_409(self):
        steps = [self.step] + [mk_step(self.session, seq) for seq in (2, 3, 4)]
        for s in steps[:3]:
            res = self.client.post(self._repick_url(s.id), {}, format='json')
            self.assertEqual(res.status_code, 200)
        res4 = self.client.post(self._repick_url(steps[3].id), {}, format='json')
        self.assertEqual(res4.status_code, 409)
        self.assertIn('最多同时', res4.json()['message'])
        # 取消一个后预算释放，可再发起
        rid1 = repick_views.repick_service._by_step[steps[0].id]
        self.client.post(f'/api/v1/ui/repick/{rid1}/cancel/', {}, format='json')
        res5 = self.client.post(self._repick_url(steps[3].id), {}, format='json')
        self.assertEqual(res5.status_code, 200)

    def test_status_unknown_404_and_cancel_idempotent(self):
        self.assertEqual(self.client.get('/api/v1/ui/repick/999999/').status_code, 404)
        res = self.client.post('/api/v1/ui/repick/999999/cancel/', {}, format='json')
        self.assertEqual(res.status_code, 200)  # 不存在也幂等


class RepickConfirmTest(_RepickServiceMixin, TestCase):
    """confirm 双落点回填 + 幂等 + 元素已删引导。"""

    def setUp(self):
        make_fixtures(self)
        self.step = mk_step(self.session, 1, method='css selector', value='#old')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self._start_patching()
        repick_views.repick_service = RepickService()
        self.addCleanup(self._teardown_all)

    def _teardown_all(self):
        svc = repick_views.repick_service
        for rid in list(svc._pickings):
            svc.cancel_repick(rid)

    def _start_and_pick(self, step, payload=PICKED_PAYLOAD):
        res = self.client.post(f'/api/v1/ui/record-steps/{step.id}/repick/', {}, format='json')
        self.assertEqual(res.status_code, 200)
        repick_id = res.json()['data']['repick_id']
        self._pick(payload)
        body = self.client.get(f'/api/v1/ui/repick/{repick_id}/').json()['data']
        self.assertEqual(body['status'], 'picked')
        self.assertEqual(body['picked']['value'], payload['value'])
        self.assertEqual(body['picked']['frame_chain'], payload['frame_chain'])
        return repick_id

    def _confirm(self, repick_id):
        return self.client.post(f'/api/v1/ui/repick/{repick_id}/confirm/', {}, format='json')

    def test_confirm_unlinked_backfills_step(self):
        rid = self._start_and_pick(self.step)
        res = self._confirm(rid)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['data']['updated'], 'step')
        self.step.refresh_from_db()
        self.assertEqual(self.step.method, 'css selector')
        self.assertEqual(self.step.value, '#new-btn')
        self.assertEqual(self.step.elem_index, 2)
        self.assertEqual(self.step.locators, [{'method': 'xpath', 'value': '//button[1]'}])
        self.assertEqual(self.step.extra['frame_chain'], [{'selector': '#frame-a', 'url': ''}])
        self.assertEqual(self.step.tag_html, '')  # 契约：tag_html 不回填步骤
        self.assertEqual(ElementChangeLog.objects.count(), 0)  # 步骤落点不写元素审计
        state = repick_views.repick_service.get_picking(rid)['state']
        self.assertEqual(state['status'], 'completed')  # 确认后浏览器收口

    def test_confirm_unlinked_clears_stale_frame_chain(self):
        self.step.extra = {'frame_chain': [{'selector': '#old-f'}]}
        self.step.save(update_fields=['extra'])
        payload = dict(PICKED_PAYLOAD, frame_chain=[])  # 重选为主文档元素
        rid = self._start_and_pick(self.step, payload)
        res = self._confirm(rid)
        self.assertEqual(res.status_code, 200)
        self.step.refresh_from_db()
        self.assertNotIn('frame_chain', self.step.extra)

    def test_confirm_linked_updates_element_with_audit(self):
        el = Element.objects.create(
            project=self.project, name='保存按钮', method='css selector', value='#old',
            locators=[{'method': 'xpath', 'value': '//old'}])
        self.step.element = el
        self.step.save(update_fields=['element'])
        step2 = mk_step(self.session, 2, method='css selector', value='#old', element=el)
        rid = self._start_and_pick(self.step)
        res = self._confirm(rid)
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body['data']['updated'], 'element')
        self.assertEqual(body['data']['affected_steps'], 2)
        self.assertIn('该元素被 2 个步骤引用', body['message'])
        el.refresh_from_db()
        self.assertEqual(el.method, 'css selector')
        self.assertEqual(el.value, '#new-btn')
        self.assertEqual(el.locators, [{'method': 'xpath', 'value': '//button[1]'}])
        self.assertEqual(el.extra['frame_chain'], [{'selector': '#frame-a', 'url': ''}])
        log = ElementChangeLog.objects.get(element=el)
        self.assertEqual((log.old_method, log.old_value), ('css selector', '#old'))
        self.assertEqual((log.new_method, log.new_value), ('css selector', '#new-btn'))
        self.assertEqual(log.confidence, 1.0)
        self.assertEqual(log.source, 'repick')
        step2.refresh_from_db()  # 引用步骤实时读库，无需改动
        self.assertEqual(step2.element_id, el.id)

    def test_confirm_idempotent_same_values_no_audit(self):
        el = Element.objects.create(
            project=self.project, name='保存按钮', method='css selector', value='#a')
        self.step.element = el
        self.step.save(update_fields=['element'])
        # #55：elem_index 纳入幂等比较——「完全相同」需索引同值（元素默认 0）
        payload = dict(PICKED_PAYLOAD, value='#a', elem_index=0, locators=[], frame_chain=[])
        rid = self._start_and_pick(self.step, payload)
        res = self._confirm(rid)
        self.assertEqual(res.status_code, 200)
        self.assertIn('已更新为相同定位', res.json()['message'])
        self.assertTrue(res.json()['data']['same'])
        self.assertEqual(ElementChangeLog.objects.count(), 0)  # 不写审计
        state = repick_views.repick_service.get_picking(rid)['state']
        self.assertEqual(state['status'], 'completed')
        # 同值二次 confirm：会话已收口，幂等拒绝且不新增审计
        res2 = self._confirm(rid)
        self.assertEqual(res2.status_code, 400)
        self.assertEqual(ElementChangeLog.objects.count(), 0)

    def test_confirm_idempotent_same_values_step_path(self):
        self.step.locators = []
        self.step.save(update_fields=['locators'])
        payload = dict(PICKED_PAYLOAD, value='#old', elem_index=0, locators=[], frame_chain=[])
        rid = self._start_and_pick(self.step, payload)
        res = self._confirm(rid)
        self.assertEqual(res.status_code, 200)
        self.assertIn('已更新为相同定位', res.json()['message'])

    def test_confirm_element_deleted_400(self):
        el = Element.objects.create(
            project=self.project, name='将被删', method='css selector', value='#old')
        self.step.element = el
        self.step.save(update_fields=['element'])
        rid = self._start_and_pick(self.step)
        el.delete()  # SET_NULL 置空 step.element；发起时快照仍能识别「已关联但被删」
        res = self._confirm(rid)
        self.assertEqual(res.status_code, 400)
        self.assertIn('已被删除', res.json()['message'])
        self.step.refresh_from_db()
        self.assertEqual(self.step.value, '#old')  # 未误回填

    def test_confirm_waiting_400(self):
        res = self.client.post(f'/api/v1/ui/record-steps/{self.step.id}/repick/', {}, format='json')
        rid = res.json()['data']['repick_id']
        res2 = self._confirm(rid)
        self.assertEqual(res2.status_code, 400)
        self.assertIn('尚未拾取', res2.json()['message'])

    def test_confirm_unknown_400(self):
        res = self._confirm(999999)
        self.assertEqual(res.status_code, 400)
        self.assertIn('不存在', res.json()['message'])


class RepickLifecycleTest(_RepickServiceMixin, TransactionTestCase):
    """拾取会话状态机（worker 线程跨线程运行，TransactionTestCase 对齐 auth 先例）。"""

    def setUp(self):
        make_fixtures(self)
        self.step = mk_step(self.session, 1, method='css selector', value='#old')
        self._start_patching()

    def _wait_status(self, svc, rid, expect, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = svc.get_picking(rid)['state']['status']
            if st == expect:
                return st
            time.sleep(0.2)
        return svc.get_picking(rid)['state']['status']

    def test_cancel_idempotent_and_step_mutex_released(self):
        svc = RepickService()
        rid = svc.start_repick(self.step)
        self.assertEqual(svc.get_picking(rid)['state']['status'], 'waiting')
        self.assertTrue(svc.cancel_repick(rid))
        self.assertEqual(svc.get_picking(rid)['state']['status'], 'cancelled')
        self.assertTrue(svc.cancel_repick(rid))          # 幂等
        self.assertTrue(svc.cancel_repick(999999))       # 不存在也幂等
        rid2 = svc.start_repick(self.step)               # 互斥已释放，可再拾取
        self.assertNotEqual(rid2, rid)
        svc.cancel_repick(rid2)

    @patch('apps.ui_auto.services.repick_service.REPICK_WAIT_SECONDS', 1)
    def test_timeout_auto_cancel(self):
        svc = RepickService()
        rid = svc.start_repick(self.step)
        self.assertEqual(self._wait_status(svc, rid, 'timeout'), 'timeout')
        self.assertNotIn(self.step.id, svc._by_step)  # 终态释放互斥

    def test_browser_closed_auto_cancel(self):
        self.page.is_closed.return_value = True  # 用户关掉页面
        svc = RepickService()
        rid = svc.start_repick(self.step)
        self.assertEqual(self._wait_status(svc, rid, 'cancelled'), 'cancelled')

    def test_browser_gone_exception_auto_cancel(self):
        self.page.wait_for_timeout.side_effect = Exception('Target closed')
        svc = RepickService()
        rid = svc.start_repick(self.step)
        self.assertEqual(self._wait_status(svc, rid, 'cancelled'), 'cancelled')

    def test_picked_binding_and_repick_overwrite(self):
        svc = RepickService()
        rid = svc.start_repick(self.step)
        self._pick(PICKED_PAYLOAD)
        state = svc.get_picking(rid)['state']
        self.assertEqual(state['status'], 'picked')
        self.assertEqual(state['picked']['value'], '#new-btn')
        self.assertEqual(state['picked']['locators'], PICKED_PAYLOAD['locators'])
        payload2 = dict(PICKED_PAYLOAD, value='#newer-btn')  # 重拾覆盖
        self._pick(payload2)
        self.assertEqual(svc.get_picking(rid)['state']['picked']['value'], '#newer-btn')
        svc.complete_repick(rid)
        self.assertEqual(svc.get_picking(rid)['state']['status'], 'completed')
        self.assertNotIn(self.step.id, svc._by_step)

    def test_invalid_payload_ignored(self):
        svc = RepickService()
        rid = svc.start_repick(self.step)
        self.picked_handler(MagicMock(), 'not-json')
        self.picked_handler(MagicMock(), json.dumps({'method': 'css selector'}))  # 缺 value
        self.assertEqual(svc.get_picking(rid)['state']['status'], 'waiting')
        svc.cancel_repick(rid)

    def test_start_navigation_failure_raises(self):
        self.page.goto.side_effect = TimeoutError('导航超时')
        svc = RepickService()
        with self.assertRaises(RuntimeError) as ctx:
            svc.start_repick(self.step)
        self.assertIn('不可达', str(ctx.exception))
        self.assertIsNone(svc.get_picking(1))      # 启动失败整条移除
        self.assertNotIn(self.step.id, svc._by_step)

    def test_start_recording_session_rejected(self):
        self.session.status = 'recording'
        self.session.save(update_fields=['status'])
        svc = RepickService()
        with self.assertRaises(RuntimeError) as ctx:
            svc.start_repick(self.step)
        self.assertIn('录制中', str(ctx.exception))

    def test_picker_scripts_missing_raises(self):
        with patch('apps.ui_auto.services.repick_service._read_picker_scripts',
                   side_effect=RuntimeError('拾取脚本未部署（selector_chain.js/repicker.js）')):
            svc = RepickService()
            with self.assertRaises(RuntimeError) as ctx:
                svc.start_repick(self.step)
            self.assertIn('未部署', str(ctx.exception))

    def test_budget_conflict_error(self):
        svc = RepickService()
        rids = []
        for seq in (1, 2, 3):
            step = mk_step(self.session, seq + 10)
            rids.append(svc.start_repick(step))
        step4 = mk_step(self.session, 14)
        with self.assertRaises(RepickConflictError):
            svc.start_repick(step4)
        for rid in rids:
            svc.cancel_repick(rid)
