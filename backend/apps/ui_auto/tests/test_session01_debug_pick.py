"""US-SESSION-01 PBI-01：debug 拾取模式（picking 状态机 + 双落点回写）。

T1  enter_pick：ready 于失败步 → status=picking、picker 注入（门控 init script + 当前页
    evaluate 立旗）、游标冻结（快照断言）
T2  enter_pick：非失败步 / 连续执行中 → 拒绝（互斥口径；端点 400「当前状态不可拾取」）
T3  点选-已绑路径：apply_locator(source='debug_pick') 版本自增 + 审计 + affected_steps 入 pick_result
T4  点选-未绑路径：步骤四字段回填 + ElementMatcher 精确匹配顺手绑（含无命中分支）
T5  409 冲突（真实版本快照）：拾取窗口内他人改库 → 回写触发 LocatorConflict，
    pick_result.conflict=true + 最新定位快照回传（不 mock apply_locator——此前验证的是死代码）
T6  cancel_pick：回 ready 于失败步、摘旗+picker 卸载、幂等；门控 init script 全程只挂一次
T7  picking 中浏览器被关：既有崩溃口径收口 ended、会话映射清
T8  载荷非法（缺 method/value）：忽略且 picking 保持可重点
T9  picking 期间 step/rerun/run 命令：拒绝（游标冻结口径）
T10 拾取后重跑该步：拉库取新值（已绑路径回归锚）
T11 worker 侧二次校验：picking/running_continuous 生效后尾随命令拒掉（竞态收口）
T12 pick_shot/pick_at 门控：停驻/拾取可取帧，pick_at 仅 picking；连续执行拒取帧

延迟处理口径：binding 回调只记 pick_pending，worker 泵循环取出后回写——喂 handler 后
必须 _pump_pick 等消化（回调内嵌套 page.evaluate 有死锁风险，不得回到同步回写）。
mock 口径同 test_verify03/test_repair02：sync_playwright 全 mock 不真起浏览器；
picker 脚本读盘 patch（前端切片交付物不耦合文件内容）；TransactionTestCase 因
worker 线程跨线程读写 SQLite（同 DebugServiceLifecycleTest 理由）。
"""
import json
import time
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Element, ElementChangeLog, RecordSession, RecordStep
from apps.ui_auto.services.debug_service import (
    DebugSessionService, _ARM_PICKER_JS, _DISARM_PICKER_JS, _armed_gate_js,
)
from apps.ui_auto.services.element_repair import apply_locator


def _mock_playwright():
    page = MagicMock(name='page')
    page.url = 'http://x.com/'
    page.is_closed.return_value = False
    context = MagicMock(name='context')
    context.new_page.return_value = page
    browser = MagicMock(name='browser')
    browser.new_context.return_value = context
    pw = MagicMock(name='playwright')
    pw.chromium.launch.return_value = browser
    cm = MagicMock(name='sync_playwright_cm')
    cm.start.return_value = pw
    return page, cm


class DebugPickTest(TransactionTestCase):
    """T1-T12：mock 浏览器全链路的 picking 状态机与双落点回写。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='http://x.com/', status='stopped',
            created_by=self.user)
        self.step1 = RecordStep.objects.create(session=self.session, seq=1, action='open',
                                               value='http://x.com/')
        self.step2 = RecordStep.objects.create(session=self.session, seq=2, action='click',
                                               method='css selector', value='#a')
        self._pw_patch = patch('apps.ui_auto.services.debug_service.sync_playwright')
        self.page, _cm = _mock_playwright()
        self._pw_patch.start().return_value = _cm
        # picker 脚本读盘 patch（test_repair02 同口径：注入内容不属本测试面）
        self._scripts_patch = patch(
            'apps.ui_auto.services.repick_service._read_picker_scripts',
            return_value=('CHAIN_JS', 'PICKER_JS'))
        self._scripts_patch.start()
        self.svc = DebugSessionService()
        self._dids = []

    def tearDown(self):
        for did in self._dids:
            try:
                self.svc.stop(did)
            except Exception:
                pass
            entry = self.svc._sessions.get(did)
            thread = entry.get('thread') if entry else None
            if thread:
                thread.join(timeout=10)
        self._scripts_patch.stop()
        self._pw_patch.stop()

    # ---------- 公共驱动 ----------

    def _create_debug(self):
        did = self.svc.create(self.session, None)
        self._dids.append(did)
        return did

    def _drive_to_failure(self, did):
        """step1(open) 成功 → step2(click) 定位失败：游标停在失败步（BR-3 失败闭环入口）。"""
        r1 = self.svc.command(did, 'step')
        self.assertTrue(r1['ok'])
        with patch('client_runtime.public.tools.find_element') as mock_fe:
            mock_fe.return_value.click.side_effect = TimeoutError('定位超时')
            r2 = self.svc.command(did, 'step')
        self.assertFalse(r2['ok'])
        state = self.svc.get(did)['state']
        self.assertEqual(state['cursor'], 1)  # 失败不推进
        self.assertFalse(state['step_results'][self.step2.id]['ok'])

    def _enter_pick(self, did):
        r = self.svc.command(did, 'enter_pick', {'step_id': self.step2.id})
        self.assertTrue(r['picking'])
        self.assertEqual(r['step_id'], self.step2.id)
        # 最近一次 expose_binding 注册的 __repickPicked 回调（test_repair02 同口径）
        self.assertEqual(self.page.context.expose_binding.call_args[0][0], '__repickPicked')
        return self.page.context.expose_binding.call_args[0][1]

    def _pump_pick(self, did, timeout=10):
        """喂完 handler 后等 worker 泵循环消化 pick_pending 且回写收尾
        （binding 回调只记账不处理；置 None 与回写完成之间仍有窗口，须双条件）。"""
        state = self.svc.get(did)['state']
        deadline = time.time() + timeout
        while time.time() < deadline:
            if state.get('pick_pending') is None and not state.get('pick_processing'):
                return
            time.sleep(0.05)
        self.fail('worker 泵循环未消化 pick_pending')

    def _bind_element(self, value='#old'):
        """失败（未绑）后补绑元素：apply_pick 回写时以当前 step.element 为准判双落点。"""
        el = Element.objects.create(project=self.project, name='按钮',
                                    method='css selector', value=value)
        self.step2.element = el
        self.step2.save(update_fields=['element'])
        return el

    @staticmethod
    def _payload(**kw):
        data = {'method': 'css selector', 'value': '#new', 'elem_index': 0,
                'locators': [{'method': 'css selector', 'value': '#new', 'elem_index': 0}],
                'tag_html': '<button id="new">N</button>', 'frame_chain': None}
        data.update(kw)
        return data

    # ---------- T1 ----------

    def test_t1_enter_pick_at_failed_step(self):
        did = self._create_debug()
        self._drive_to_failure(did)
        self._enter_pick(did)
        state = self.svc.get(did)['state']
        self.assertEqual(state['status'], 'picking')
        # picker 注入：context 级 init script 走 localStorage 武装门控（只挂一次），
        # 当前页 evaluate 立旗 + 本体立即生效
        self.page.context.add_init_script.assert_any_call(_armed_gate_js('CHAIN_JS'))
        self.page.context.add_init_script.assert_any_call(_armed_gate_js('PICKER_JS'))
        self.page.evaluate.assert_any_call(_ARM_PICKER_JS)
        self.page.evaluate.assert_any_call('CHAIN_JS')
        self.page.evaluate.assert_any_call('PICKER_JS')
        # 快照：picking + picking_step + 游标冻结
        snap = self.svc.snapshot(did)
        self.assertEqual(snap['status'], 'picking')
        self.assertEqual(snap['picking_step'], self.step2.id)
        self.assertEqual(snap['cursor'], 1)
        self.assertIsNone(snap['pick_result'])

    # ---------- T2 ----------

    def test_t2_enter_pick_rejected_when_not_at_failed_step(self):
        did = self._create_debug()  # ready 但无失败步（游标在 step1，未执行过）
        with self.assertRaisesRegex(RuntimeError, '当前状态不可拾取'):
            self.svc.command(did, 'enter_pick', {'step_id': self.step2.id})
        self.assertEqual(self.svc.get(did)['state']['status'], 'ready')

    def test_t2b_enter_pick_rejected_during_continuous_run(self):
        did = self._create_debug()
        self.svc.get(did)['state']['running_continuous'] = True  # 连续执行中（互斥）
        with self.assertRaisesRegex(RuntimeError, '当前状态不可拾取'):
            self.svc.command(did, 'enter_pick', {'step_id': self.step2.id})

    def test_t2c_enter_pick_endpoint_400(self):
        """统一命令端点：非失败步 enter_pick → 400「当前状态不可拾取」（走全局服务单例）。"""
        from apps.ui_auto.debug_views import debug_service as global_service
        api = APIClient()
        api.force_authenticate(self.user)
        res = api.post(f'/api/v1/ui/record-sessions/{self.session.id}/debug/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        did = res.json()['data']['debug_id']
        try:
            res = api.post(f'/api/v1/ui/debug-sessions/{did}/command/',
                           {'action': 'enter_pick', 'step_id': self.step2.id}, format='json')
            self.assertEqual(res.status_code, 400)
            self.assertEqual(res.json()['message'], '当前状态不可拾取')
            # 缺 action → 400
            res = api.post(f'/api/v1/ui/debug-sessions/{did}/command/', {}, format='json')
            self.assertEqual(res.status_code, 400)
            # 既有命令经统一入口同队列同语义（BR-3 锚）：pause 为幂等 no-op
            res = api.post(f'/api/v1/ui/debug-sessions/{did}/command/',
                           {'action': 'pause'}, format='json')
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.json()['data']['paused'])
        finally:
            api.post(f'/api/v1/ui/debug-sessions/{did}/stop/', {}, format='json')
            entry = global_service._sessions.get(did)
            if entry and entry.get('thread'):
                entry['thread'].join(timeout=10)

    # ---------- T3 ----------

    def test_t3_pick_bound_element_applies_to_library(self):
        did = self._create_debug()
        self._drive_to_failure(did)
        el = self._bind_element('#old')
        handler = self._enter_pick(did)
        handler({'page': self.page}, json.dumps(self._payload(frame_chain=['iframe#f'])))
        self._pump_pick(did)
        el.refresh_from_db()
        self.assertEqual(el.value, '#new')
        self.assertEqual(el.elem_index, 0)
        self.assertEqual(el.locators_version, 1)          # 版本自增
        self.assertEqual(el.tag_html, '<button id="new">N</button>')
        self.assertEqual(el.extra.get('frame_chain'), ['iframe#f'])
        log = ElementChangeLog.objects.get(element=el)
        self.assertEqual(log.source, 'debug_pick')        # 审计随行
        self.assertEqual(log.old_value, '#old')
        self.assertEqual(log.new_value, '#new')
        state = self.svc.get(did)['state']
        self.assertEqual(state['status'], 'ready')        # 回失败步待命
        self.assertEqual(state['cursor'], 1)              # 游标不动
        pr = state['pick_result']
        self.assertEqual(pr['updated'], 'element')
        self.assertEqual(pr['element_id'], el.id)
        self.assertEqual(pr['affected_steps'], 1)
        self.assertFalse(pr['conflict'])
        self.assertFalse(pr['same'])
        # 拾取出口：先摘武装旗（后续导航不再复活 picker）再卸载当前页 picker
        self.page.evaluate.assert_any_call(_DISARM_PICKER_JS)
        self.page.evaluate.assert_any_call('window.__repickTeardown && window.__repickTeardown()')

    # ---------- T4 ----------

    def test_t4_pick_unbound_step_refill_and_exact_bind(self):
        did = self._create_debug()
        self._drive_to_failure(did)
        # 库中已有同定位元素 → 回填后精确匹配顺手绑
        existing = Element.objects.create(project=self.project, name='已有元素',
                                          method='css selector', value='#new')
        handler = self._enter_pick(did)
        handler({'page': self.page}, json.dumps(
            self._payload(elem_index=2, frame_chain=['iframe#f'])))
        self._pump_pick(did)
        self.step2.refresh_from_db()
        self.assertEqual(self.step2.method, 'css selector')
        self.assertEqual(self.step2.value, '#new')
        self.assertEqual(self.step2.elem_index, 2)                    # 四字段回填
        self.assertEqual(self.step2.extra.get('frame_chain'), ['iframe#f'])
        self.assertEqual(self.step2.locators,
                         [{'method': 'css selector', 'value': '#new', 'elem_index': 0}])
        self.assertEqual(self.step2.element_id, existing.id)          # 顺手绑
        pr = self.svc.get(did)['state']['pick_result']
        self.assertEqual(pr['updated'], 'step')
        self.assertEqual(pr['step_id'], self.step2.id)
        self.assertTrue(pr['bound'])
        self.assertEqual(pr['element_id'], existing.id)
        self.assertEqual(self.svc.get(did)['state']['status'], 'ready')

    def test_t4b_pick_unbound_step_no_exact_match_stays_unbound(self):
        did = self._create_debug()
        self._drive_to_failure(did)
        handler = self._enter_pick(did)
        handler({'page': self.page}, json.dumps(self._payload()))
        self._pump_pick(did)
        self.step2.refresh_from_db()
        self.assertEqual(self.step2.value, '#new')
        self.assertIsNone(self.step2.element_id)                      # 无命中不误绑
        pr = self.svc.get(did)['state']['pick_result']
        self.assertEqual(pr['updated'], 'step')
        self.assertFalse(pr['bound'])
        self.assertIsNone(pr['element_id'])

    # ---------- T5 ----------

    def test_t5_pick_conflict_returns_latest_locator_snapshot(self):
        did = self._create_debug()
        self._drive_to_failure(did)
        el = self._bind_element('#old')
        handler = self._enter_pick(did)  # enter_pick 快照 locators_version=0
        # 拾取窗口内他人改库（真实 apply_locator，版本自增）→ 回写携带旧版本快照触发 409
        apply_locator(el, method='css selector', value='#other', elem_index=0,
                      locators=[], tag_html='', extra=dict(el.extra or {}),
                      expected_version=None, source='manual', run_id=None)
        handler({'page': self.page}, json.dumps(self._payload()))
        self._pump_pick(did)
        el.refresh_from_db()
        self.assertEqual(el.value, '#other')              # 冲突不覆盖他人新值
        self.assertEqual(el.locators_version, 1)
        self.assertEqual(ElementChangeLog.objects.filter(element=el).count(), 1)  # 仅他人那笔
        state = self.svc.get(did)['state']
        self.assertEqual(state['status'], 'ready')
        pr = state['pick_result']
        self.assertTrue(pr['conflict'])
        self.assertEqual(pr['element_id'], el.id)
        self.assertEqual(pr['locator']['value'], '#other')  # 最新定位快照回传
        self.assertEqual(pr['locator']['locators_version'], 1)

    # ---------- T6 ----------

    def test_t6_cancel_pick_returns_ready_and_is_idempotent(self):
        did = self._create_debug()
        self._drive_to_failure(did)
        self._enter_pick(did)
        r = self.svc.command(did, 'cancel_pick')
        self.assertTrue(r['cancelled'])
        state = self.svc.get(did)['state']
        self.assertEqual(state['status'], 'ready')        # 回失败步待命
        self.assertIsNone(state['picking_target'])
        self.assertEqual(state['cursor'], 1)              # 游标不动
        self.page.evaluate.assert_any_call(_DISARM_PICKER_JS)
        self.page.evaluate.assert_any_call('window.__repickTeardown && window.__repickTeardown()')
        r2 = self.svc.command(did, 'cancel_pick')         # 幂等 no-op
        self.assertTrue(r2['cancelled'])
        self.assertTrue(r2['already'])
        # 再进拾取：门控 init script 全程只挂一次（无移除 API，复挂会叠加脚本）
        calls_before = self.page.context.add_init_script.call_count
        self._enter_pick(did)
        self.assertEqual(self.page.context.add_init_script.call_count, calls_before)

    # ---------- T7 ----------

    def test_t7_browser_closed_during_picking_ends_session(self):
        did = self._create_debug()
        self._drive_to_failure(did)
        self._enter_pick(did)
        # 用户关掉 debug 浏览器：worker 拾取泵探活失败 → 既有崩溃口径收口 ended
        self.page.wait_for_timeout.side_effect = Exception('Target closed')
        deadline = time.time() + 10
        status = None
        while time.time() < deadline:
            entry = self.svc.get(did)
            status = entry['state']['status'] if entry else None
            if status == 'ended':
                break
            time.sleep(0.1)
        self.assertEqual(status, 'ended')
        self.assertIsNone(self.svc.get_by_record(self.session.id))  # 会话映射清

    # ---------- T8 ----------

    def test_t8_invalid_payload_keeps_picking(self):
        did = self._create_debug()
        self._drive_to_failure(did)
        handler = self._enter_pick(did)
        state = self.svc.get(did)['state']
        handler({'page': self.page}, json.dumps({'method': '', 'value': ''}))   # 缺定位
        self._pump_pick(did)
        self.assertEqual(state['status'], 'picking')
        self.assertIsNone(state['pick_result'])
        handler({'page': self.page}, '{bad-json')                               # 非 JSON
        self._pump_pick(did)
        self.assertEqual(state['status'], 'picking')
        handler({'page': self.page}, json.dumps(['not-a-dict']))                # 非对象
        self._pump_pick(did)
        self.assertEqual(state['status'], 'picking')
        # 保持可重点：合法载荷照常完成回写
        handler({'page': self.page}, json.dumps(self._payload()))
        self._pump_pick(did)
        self.assertEqual(state['status'], 'ready')
        self.step2.refresh_from_db()
        self.assertEqual(self.step2.value, '#new')

    # ---------- T9 ----------

    def test_t9_execution_commands_rejected_during_picking(self):
        did = self._create_debug()
        self._drive_to_failure(did)
        self._enter_pick(did)
        with self.assertRaisesRegex(RuntimeError, '拾取中'):
            self.svc.command(did, 'step')
        with self.assertRaisesRegex(RuntimeError, '拾取中'):
            self.svc.command(did, 'rerun', {'step_id': self.step2.id})
        with self.assertRaisesRegex(RuntimeError, '拾取中'):
            self.svc.command(did, 'run')
        state = self.svc.get(did)['state']
        self.assertEqual(state['status'], 'picking')      # 拒绝不影响拾取态
        self.assertEqual(state['cursor'], 1)              # 游标冻结
        self.svc.command(did, 'cancel_pick')              # 收口回 ready

    # ---------- T10 ----------

    def test_t10_rerun_after_pick_pulls_fresh_library_locator(self):
        did = self._create_debug()
        self._drive_to_failure(did)
        el = self._bind_element('#old')
        handler = self._enter_pick(did)
        handler({'page': self.page}, json.dumps(self._payload()))   # 改库 '#new'
        self._pump_pick(did)
        # 重跑该步：真实 healed_click 链（DebugPlatformClient 直读 ORM）拉库取新值
        with patch('client_runtime.public.tools.find_element') as mock_fe:
            r = self.svc.command(did, 'rerun', {'step_id': self.step2.id})
        self.assertTrue(r['ok'], r.get('error'))
        elem_dict = mock_fe.call_args[0][1]
        self.assertEqual(elem_dict['value'], '#new')      # 拉库取新值（非步骤内联旧值 '#a'）
        self.assertEqual(el.id, self.step2.element_id)

    # ---------- T11 ----------

    def test_t11_worker_side_guard_rejects_straggler_commands(self):
        """竞态收口：enter_pick 已入队未执行时 step/run 尾随入队——picking 生效后
        由 worker 侧二次校验拒掉（请求侧此刻看到的仍是 ready，拦不住）。"""
        did = self._create_debug()
        self._drive_to_failure(did)
        entry = self.svc.get(did)
        state = entry['state']
        ctx = MagicMock()
        state['status'] = 'picking'  # enter_pick 已生效、尾随命令刚到 worker
        with self.assertRaisesRegex(RuntimeError, '拾取中'):
            self.svc._dispatch({'action': 'step', 'payload': {}}, did, self.session, state, entry, ctx)
        with self.assertRaisesRegex(RuntimeError, '拾取中'):
            self.svc._dispatch({'action': 'run', 'payload': {}}, did, self.session, state, entry, ctx)
        # running_continuous 中 step/rerun/resume_from 二次校验（同竞态另一侧）
        state['status'] = 'ready'
        state['running_continuous'] = True
        for action in ('step', 'rerun', 'resume_from'):
            with self.assertRaisesRegex(RuntimeError, '连续执行中'):
                self.svc._dispatch({'action': action, 'payload': {'step_id': self.step2.id}},
                                   did, self.session, state, entry, ctx)

    # ---------- T12 ----------

    def test_t12_pick_shot_and_pick_at_gating(self):
        """pick_shot 停驻/拾取均可取帧；pick_at 仅 picking；连续执行拒绝取帧。"""
        did = self._create_debug()
        self._drive_to_failure(did)
        self.page.screenshot.return_value = b'jpeg-bytes'
        r = self.svc.command(did, 'pick_shot')
        self.assertTrue(r['screenshot'].startswith('data:image/jpeg;base64,'))
        with self.assertRaisesRegex(RuntimeError, '未处于拾取模式'):
            self.svc.command(did, 'pick_at', {'x': 10, 'y': 20})

        state = self.svc.get(did)['state']
        state['running_continuous'] = True
        with self.assertRaisesRegex(RuntimeError, '暂停后获取实时画面'):
            self.svc.command(did, 'pick_shot')
        with self.assertRaisesRegex(RuntimeError, '暂停后获取实时画面'):
            self.svc._dispatch(
                {'action': 'pick_shot', 'payload': {}}, did, self.session,
                state, self.svc.get(did), MagicMock())
        state['running_continuous'] = False

        self._enter_pick(did)
        r = self.svc.command(did, 'pick_shot')
        self.assertTrue(r['screenshot'].startswith('data:image/jpeg;base64,'))
        r = self.svc.command(did, 'pick_at', {'x': 10, 'y': 20})
        self.assertTrue(r['clicked'])
        self.page.mouse.click.assert_called_once_with(10.0, 20.0)
        # 缺坐标 → 报错
        with self.assertRaisesRegex(RuntimeError, '缺少点选坐标'):
            self.svc.command(did, 'pick_at', {'x': 10})
        self.svc.command(did, 'cancel_pick')
