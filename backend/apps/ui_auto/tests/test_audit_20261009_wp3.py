"""2026-10-09 审计批次 WP3 自愈族回归（issue #42 / #43 / #44 / #55 / #33）。

#42 自愈回写漏 tag_html：self-heal 接口随行更新 Element.tag_html（500 截断，缺省不动）；
#43 留痕卡片堆叠：同 (run, element) update_or_create 幂等收敛（保留最新候选与截图）、
    部分唯一约束（element NULL 不参与）、0023 迁移 RunPython 历史去重（每组留最新一条）；
#44 改库留痕不持久：apply_heal_candidate 事务内标记 applied_at/applied_by（幂等同值分支
    同样标记），列表透出采纳状态，新一轮上报（update_or_create）复位采纳标记；
#55 repick 回填遗漏：确认改库补齐 element.tag_html/elem_index，elem_index 纳入幂等比较；
#33 用例列表口径：来源会话仅取 status='generated'（中途放弃的空重录会话不污染来源列）。
"""
import hashlib
import json
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto import repick_views
from apps.ui_auto.models import (
    Element, ElementChangeLog, HealCandidate, RecordSession, RecordStep, TestReport,
)
from apps.ui_auto.models import TestCase as UiTestCase
from apps.ui_auto.services.repick_service import RepickService

CANDIDATES = [
    {'method': 'css selector', 'value': '#new', 'similarity': 0.9},
    {'method': 'xpath', 'value': '//b', 'similarity': 0.8},
]


def _make_token(project, raw='tok-wp3'):
    ApiToken.objects.create(
        token_hash=hashlib.sha256(raw.encode()).hexdigest(), project=project,
        subsystem='ui', is_active=True,
        expired_at=timezone.now() + timezone.timedelta(days=90))
    client = APIClient()
    client.defaults['HTTP_X_CLIENT_TOKEN'] = raw
    return client


class SelfHealTagHtmlTest(TestCase):
    """#42：自愈回写随行刷新 Element.tag_html（自愈相似度比对基准代际延续）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='登录按钮', method='xpath',
            value='//button[@id="login"]', tag_html='<button id="login">登录</button>',
            created_by=self.user)
        self.client = _make_token(self.project)
        self.url = f'/api/v1/ui/client/elements/{self.element.id}/self-heal/'

    def test_self_heal_updates_tag_html(self):
        """携带 tag_html → method/value/tag_html 同步落库，审计照旧"""
        response = self.client.post(self.url, {
            'method': 'css selector', 'value': '#login-v2', 'confidence': 0.91,
            'tag_html': '<button id="login-v2" class="btn">登录</button>',
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.element.refresh_from_db()
        self.assertEqual(self.element.method, 'css selector')
        self.assertEqual(self.element.value, '#login-v2')
        self.assertEqual(self.element.tag_html, '<button id="login-v2" class="btn">登录</button>')
        log = ElementChangeLog.objects.get(element=self.element)
        self.assertEqual(log.new_value, '#login-v2')

    def test_self_heal_without_tag_html_keeps_snapshot(self):
        """旧客户端不带 tag_html → 既有快照保持不变（向后兼容）"""
        response = self.client.post(self.url, {
            'method': 'css selector', 'value': '#login-v2', 'confidence': 0.91,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.element.refresh_from_db()
        self.assertEqual(self.element.value, '#login-v2')
        self.assertEqual(self.element.tag_html, '<button id="login">登录</button>')

    def test_self_heal_tag_html_truncated_to_500(self):
        """tag_html 超 500 截断（与 Element.tag_html 上限一致，防 500 越界报错）"""
        long_html = '<div>' + 'x' * 600 + '</div>'
        response = self.client.post(self.url, {
            'method': 'css selector', 'value': '#login-v2', 'tag_html': long_html,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.element.refresh_from_db()
        self.assertEqual(len(self.element.tag_html), 500)
        self.assertEqual(self.element.tag_html, long_html[:500])


class HealCandidateDedupeAPITest(TestCase):
    """#43：同 (run, element) 重复上报幂等收敛（保留最新候选与截图）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='登录按钮', method='xpath',
            value='//button[@id="login"]', created_by=self.user)
        self.report = TestReport.objects.create(project=self.project, host='https://e.com')
        self.client = _make_token(self.project)
        self.url = '/api/v1/ui/client/heal-candidates/'
        self.payload = {
            'run_id': self.report.id,
            'element_id': self.element.id,
            'old_method': 'xpath',
            'old_value': '//button[@id="login"]',
            'candidates': CANDIDATES,
            'screenshot_path': 'shots/first.png',
        }

    def test_duplicate_report_updates_in_place(self):
        """同 run 同 element 二次上报 → 不产生重复卡片，候选/截图/confidence 取最新"""
        r1 = self.client.post(self.url, self.payload, format='json')
        self.assertEqual(r1.status_code, 201)
        payload2 = dict(self.payload, candidates=[CANDIDATES[1]],
                        screenshot_path='shots/second.png')
        r2 = self.client.post(self.url, payload2, format='json')
        self.assertEqual(r2.status_code, 201)
        self.assertEqual(r2.data['data']['id'], r1.data['data']['id'])  # 同一行原地更新
        self.assertEqual(HealCandidate.objects.count(), 1)
        heal = HealCandidate.objects.get()
        self.assertEqual(heal.candidates, [CANDIDATES[1]])
        self.assertEqual(heal.confidence, 0.8)
        self.assertEqual(heal.screenshot_path, 'shots/second.png')

    def test_rereport_resets_applied_marks(self):
        """已采纳留痕被新一轮失败上报 → 采纳标记复位（卡片恢复待处理）"""
        heal = HealCandidate.objects.create(
            run=self.report, element=self.element, old_method='xpath',
            old_value='//button[@id="login"]', candidates=CANDIDATES, confidence=0.9,
            applied_at=timezone.now(), applied_by=self.user)
        response = self.client.post(self.url, self.payload, format='json')
        self.assertEqual(response.status_code, 201)
        heal.refresh_from_db()
        self.assertIsNone(heal.applied_at)
        self.assertIsNone(heal.applied_by)

    def test_unique_constraint_run_element(self):
        """模型层兜底：绕过接口直插同 (run, element) 第二条 → IntegrityError"""
        HealCandidate.objects.create(
            run=self.report, element=self.element, old_method='xpath', old_value='//a')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                HealCandidate.objects.create(
                    run=self.report, element=self.element, old_method='xpath', old_value='//a')
        # element 为 NULL（元素删除 SET_NULL）的行不参与唯一约束
        HealCandidate.objects.create(run=self.report, element=None, old_method='xpath')
        HealCandidate.objects.create(run=self.report, element=None, old_method='xpath')
        self.assertEqual(
            HealCandidate.objects.filter(run=self.report, element__isnull=True).count(), 2)


class HealCandidateDedupeMigrationTest(TransactionTestCase):
    """#43：0023 迁移 RunPython 去重——同 (run, element) 组保留 id 最大的最新一条。"""

    migrate_from = [('ui_auto', '0022_testcase_data_sheet'),
                    # core 同步回滚到 0022 同期的状态：core 0004 起 Project 新增 env_vars，
                    # 只回滚 ui_auto 会让历史模型缺该字段而撞 NOT NULL
                    ('core', '0003_apitoken_run_id')]
    migrate_to = [('ui_auto', '0023_healcandidate_applied_at_applied_by_and_more'),
                  ('core', '0003_apitoken_run_id')]

    def tearDown(self):
        # 迁移测试把共享库 schema 拨回历史版本，结束必须前滚回最新叶子，
        # 否则后续用例按当前模型读写会缺列（0024 起 ui_testcase/ui_testreport 有新列）
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_dedupe_keeps_latest_and_applies_constraint(self):
        # 回滚到 0022（无约束旧schema）造历史堆叠数据
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps
        OldUser = old_apps.get_model('auth', 'User')
        OldProject = old_apps.get_model('core', 'Project')
        OldElement = old_apps.get_model('ui_auto', 'Element')
        OldReport = old_apps.get_model('ui_auto', 'TestReport')
        OldHeal = old_apps.get_model('ui_auto', 'HealCandidate')

        user = OldUser.objects.create_user(username='mig', password='x')
        project = OldProject.objects.create(name='MP', owner=user)
        element = OldElement.objects.create(
            project=project, name='E', method='xpath', value='//a')
        element2 = OldElement.objects.create(
            project=project, name='E2', method='id', value='b')
        run = OldReport.objects.create(project=project, host='https://e.com')

        # (run, element) 堆叠 3 条（应只留最新的 h3）；element2 单条；NULL 元素 2 条（不动）
        OldHeal.objects.create(run=run, element=element, confidence=0.1)
        OldHeal.objects.create(run=run, element=element, confidence=0.2)
        h3 = OldHeal.objects.create(run=run, element=element, confidence=0.3)
        other = OldHeal.objects.create(run=run, element=element2, confidence=0.5)
        null1 = OldHeal.objects.create(run=run, element=None, confidence=0.6)
        null2 = OldHeal.objects.create(run=run, element=None, confidence=0.7)

        # 前滚到 0023：RunPython 去重 + 加字段 + 加约束
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(self.migrate_to)

        new_apps = executor.loader.project_state(self.migrate_to).apps
        NewHeal = new_apps.get_model('ui_auto', 'HealCandidate')
        remaining = set(NewHeal.objects.values_list('id', flat=True))
        self.assertEqual(remaining, {h3.id, other.id, null1.id, null2.id})
        kept = NewHeal.objects.get(id=h3.id)
        self.assertIsNone(kept.applied_at)  # 新字段落位
        with self.assertRaises(IntegrityError):  # 唯一约束生效
            NewHeal.objects.create(run_id=run.id, element_id=element.id)


class HealCandidateAppliedTest(TestCase):
    """#44：一键改库事务内标记留痕已采纳；列表透出 applied_at/applied_by。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.element = Element.objects.create(
            project=self.project, name='登录按钮', method='xpath', value='//old',
            created_by=self.user)
        self.report = TestReport.objects.create(project=self.project, host='https://e.com')
        self.heal = HealCandidate.objects.create(
            run=self.report, element=self.element, old_method='xpath', old_value='//old',
            candidates=CANDIDATES, confidence=0.9)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.apply_url = f'/api/v1/ui/elements/{self.element.id}/apply-heal-candidate/'
        self.list_url = f'/api/v1/ui/reports/{self.report.id}/heal-candidates/'

    def test_apply_marks_heal_applied_and_list_exposes(self):
        """采纳成功：留痕 applied_at/applied_by 落库；列表接口透出（刷新状态持久）"""
        response = self.client.post(self.apply_url, {
            'new_method': 'css selector', 'new_value': '#new',
            'confidence': 0.9, 'run_id': self.report.id,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.heal.refresh_from_db()
        self.assertIsNotNone(self.heal.applied_at)
        self.assertEqual(self.heal.applied_by, self.user)

        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        row = response.data['data']['results'][0]
        self.assertEqual(row['applied_at'], self.heal.applied_at)
        self.assertEqual(row['applied_by'], 'testuser')

    def test_apply_idempotent_same_values_also_marks_applied(self):
        """幂等同值分支（新值=现状）：不写审计但留痕仍标记已采纳（用户意图=接受现状）"""
        payload = {'new_method': 'xpath', 'new_value': '//old',
                   'confidence': 0.9, 'run_id': self.report.id}
        response = self.client.post(self.apply_url, payload, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['data']['same'])
        self.assertEqual(ElementChangeLog.objects.count(), 0)
        self.heal.refresh_from_db()
        self.assertIsNotNone(self.heal.applied_at)
        self.assertEqual(self.heal.applied_by, self.user)

    def test_apply_without_run_id_no_mark(self):
        """无 run_id：无留痕可标记，改库本身不受影响"""
        response = self.client.post(self.apply_url, {
            'new_method': 'css selector', 'new_value': '#new', 'confidence': 0.9,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.heal.refresh_from_db()
        self.assertIsNone(self.heal.applied_at)

    def test_list_default_applied_fields_empty(self):
        """未采纳留痕：列表透出 applied_at=None / applied_by=''（前端按未采纳渲染）"""
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        row = response.data['data']['results'][0]
        self.assertIsNone(row['applied_at'])
        self.assertEqual(row['applied_by'], '')


class RepickConfirmElementBackfillTest(TestCase):
    """#55：repick 确认改库补齐 tag_html/elem_index；elem_index 纳入幂等比较。"""

    PICKED = {
        'method': 'css selector', 'value': '#new-btn', 'elem_index': 2,
        'locators': [{'method': 'xpath', 'value': '//button[1]'}],
        'tag_html': '<button id="new-btn">保存</button>', 'text': '保存',
        'frame_chain': [{'selector': '#frame-a', 'url': ''}],
        'page_url': 'http://x.com/form',
    }

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(
            name='P', owner=self.user, environments=['http://x.com'])
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='http://x.com/', status='stopped',
            created_by=self.user)
        self.step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#old')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        # worker 用 mock playwright（形态同 test_repair02）
        p1 = patch('apps.ui_auto.services.repick_service.sync_playwright')
        self.mock_pw = p1.start()
        self.addCleanup(p1.stop)
        p2 = patch('apps.ui_auto.services.repick_service._read_picker_scripts',
                   return_value=('CHAIN_JS', 'PICKER_JS'))
        p2.start()
        self.addCleanup(p2.stop)
        page = MagicMock(name='page')
        page.url = 'http://x.com/'
        page.is_closed.return_value = False
        self.context = MagicMock(name='context')
        self.context.new_page.return_value = page
        browser = MagicMock(name='browser')
        browser.new_context.return_value = self.context
        self.mock_pw.return_value.start.return_value.chromium.launch.return_value = browser
        # 端点走模块单例：换成干净实例 + 用例间收口残留 worker
        repick_views.repick_service = RepickService()
        self.addCleanup(self._teardown_all)

    def _teardown_all(self):
        svc = repick_views.repick_service
        for rid in list(svc._pickings):
            svc.cancel_repick(rid)

    def _confirm(self, payload):
        res = self.client.post(
            f'/api/v1/ui/record-steps/{self.step.id}/repick/', {}, format='json')
        self.assertEqual(res.status_code, 200)
        rid = res.json()['data']['repick_id']
        handler = self.context.expose_binding.call_args[0][1]
        handler(MagicMock(name='source'), json.dumps(payload))
        return self.client.post(f'/api/v1/ui/repick/{rid}/confirm/', {}, format='json')

    def _link_element(self, **kwargs):
        element = Element.objects.create(project=self.project, name='保存按钮', **kwargs)
        self.step.element = element
        self.step.save(update_fields=['element'])
        return element

    def test_confirm_backfills_tag_html_and_elem_index(self):
        """确认改库：tag_html/elem_index 与主定位一并落库（多同名节点不再恒取第 0 个）"""
        element = self._link_element(
            method='css selector', value='#old', elem_index=0,
            tag_html='<button id="old">保存</button>')
        response = self._confirm(self.PICKED)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['data']['updated'], 'element')
        element.refresh_from_db()
        self.assertEqual(element.value, '#new-btn')
        self.assertEqual(element.elem_index, 2)
        self.assertEqual(element.tag_html, '<button id="new-btn">保存</button>')
        log = ElementChangeLog.objects.get(element=element)
        self.assertEqual(log.source, 'repick')

    def test_elem_index_change_alone_triggers_update(self):
        """主定位值未变仅索引变化（同位多节点重选第 N 个）→ 仍触发落库 + 审计"""
        element = self._link_element(
            method='css selector', value='#new-btn', elem_index=0)
        payload = dict(self.PICKED, locators=[], frame_chain=[])
        response = self._confirm(payload)
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.json()['data'].get('same'), True)
        element.refresh_from_db()
        self.assertEqual(element.elem_index, 2)
        self.assertEqual(element.tag_html, '<button id="new-btn">保存</button>')
        self.assertEqual(ElementChangeLog.objects.filter(element=element).count(), 1)

    def test_confirm_backfill_truncates_tag_html_to_500(self):
        """tag_html 超 500 截断落库（repicker.js 端 + 服务端双保险中的服务端侧）"""
        element = self._link_element(method='css selector', value='#old')
        payload = dict(self.PICKED, tag_html='<button>' + 'x' * 600 + '</button>')
        response = self._confirm(payload)
        self.assertEqual(response.status_code, 200)
        element.refresh_from_db()
        self.assertEqual(len(element.tag_html), 500)


class CaseListSourceSessionFilterTest(TestCase):
    """#33：用例列表来源会话仅取 status='generated'（有效来源口径）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='登录流程', created_by=self.user)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/v1/ui/projects/{self.project.id}/cases/'

    def _bind_session(self, name, status):
        return RecordSession.objects.create(
            project=self.project, name=name, host='https://e.com', status=status,
            bound_case=self.case, created_by=self.user)

    def _list_row(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return [r for r in response.data['data']['results'] if r['id'] == self.case.id][0]

    def test_stopped_rerecord_session_not_taken_as_source(self):
        """最新的绑定会话是中途放弃的 stopped 空重录 → 来源仍取更早的 generated 会话"""
        generated = self._bind_session('原始录制', 'generated')
        self._bind_session('放弃的重录', 'stopped')
        row = self._list_row()
        self.assertEqual(row['source_session_id'], generated.id)
        self.assertEqual(row['source_session_name'], '原始录制')

    def test_recording_session_not_taken_as_source(self):
        """recording 进行中会话同样不算有效来源"""
        generated = self._bind_session('原始录制', 'generated')
        self._bind_session('录制中会话', 'recording')
        row = self._list_row()
        self.assertEqual(row['source_session_id'], generated.id)

    def test_no_generated_session_source_empty(self):
        """只有 stopped 绑定会话 → 来源为空（不再被污染成空重录会话）"""
        self._bind_session('放弃的重录', 'stopped')
        row = self._list_row()
        self.assertIsNone(row['source_session_id'])
        self.assertIsNone(row['source_session_name'])

    def test_latest_generated_wins(self):
        """多条 generated 取最新一条（重录成功后来源正确翻页）"""
        self._bind_session('首次录制', 'generated')
        latest = self._bind_session('重录生成', 'generated')
        row = self._list_row()
        self.assertEqual(row['source_session_id'], latest.id)
