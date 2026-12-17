"""录制悬浮条增强·匹配侧测试（US-RECORDUX-01）。

覆盖 BR-5（since_seq 增量）、BR-6/BR-7（回填仅空位、手工确认不覆盖、只读轮询不写库）、
BR-9（MATCHABLE_ACTIONS 扩展纳入带定位新动作）、端点 since_seq 透传与兼容兜底。
"""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.element_matcher import MATCHABLE_ACTIONS, ElementMatcher


class MatchSessionSinceSeqTest(TestCase):
    """BR-5：增量匹配仅对 seq > 水位的步骤跑（统计与 details 均为子集口径）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', status='recording', created_by=self.user)
        self.el = Element.objects.create(
            project=self.project, name='login_btn', page='login',
            method='css selector', value='#login')
        for seq in (1, 2, 3):
            RecordStep.objects.create(
                session=self.session, seq=seq, action='click',
                method='css selector', value='#login')

    def test_since_seq_only_matches_newer_steps(self):
        result = ElementMatcher.match_session_steps(
            self.session.id, auto_apply_exact=False, since_seq=1)
        self.assertEqual(result['total'], 2)          # 仅 seq 2/3 参与
        self.assertEqual(result['exact_matched'], 2)
        seq1_step = self.session.steps.get(seq=1)
        self.assertNotIn(seq1_step.id, [d['step_id'] for d in result['details']])

    def test_since_seq_none_full_match(self):
        """since_seq=None 保持既有全量口径（手动批量匹配不变）"""
        result = ElementMatcher.match_session_steps(self.session.id, since_seq=None)
        self.assertEqual(result['total'], 3)

    def test_readonly_poll_writes_nothing(self):
        """BR-7：角标轮询（auto_apply=False + since_seq）纯只读"""
        ElementMatcher.match_session_steps(self.session.id, auto_apply_exact=False, since_seq=0)
        for s in self.session.steps.all():
            self.assertIsNone(s.element_id)


class MatchApplyOnlyEmptyTest(TestCase):
    """BR-6/BR-7：回填仅填空位，已确认（element 非空）不被覆盖。"""

    def test_existing_fk_not_overwritten(self):
        user = User.objects.create_user(username='u2', password='12345')
        project = Project.objects.create(name='P2', owner=user)
        session = RecordSession.objects.create(
            project=project, name='S2', status='stopped', created_by=user)
        el_old = Element.objects.create(
            project=project, name='旧关联', method='css selector', value='#old')
        Element.objects.create(
            project=project, name='新精确命中', method='css selector', value='#btn')
        step = RecordStep.objects.create(
            session=session, seq=1, action='click',
            method='css selector', value='#btn', element=el_old)

        result = ElementMatcher.match_session_steps(session.id, auto_apply_exact=True)
        self.assertEqual(result['exact_matched'], 1)
        step.refresh_from_db()
        self.assertEqual(step.element_id, el_old.id)    # 非空 FK 不被覆盖

    def test_empty_fk_filled(self):
        user = User.objects.create_user(username='u3', password='12345')
        project = Project.objects.create(name='P3', owner=user)
        session = RecordSession.objects.create(
            project=project, name='S3', status='stopped', created_by=user)
        el = Element.objects.create(
            project=project, name='btn', method='css selector', value='#btn')
        step = RecordStep.objects.create(
            session=session, seq=1, action='click',
            method='css selector', value='#btn')
        ElementMatcher.match_session_steps(session.id, auto_apply_exact=True)
        step.refresh_from_db()
        self.assertEqual(step.element_id, el.id)        # 空位正常回填


class MatchableActionsExtendedTest(TestCase):
    """BR-9：带定位新动作参与匹配；无定位动作不挂角标。"""

    def test_new_locatable_actions_included(self):
        for action in ('key_press', 'dblclick', 'contextmenu', 'drag', 'upload',
                       'select_option', 'hover', 'assert_attribute', 'assert_hidden'):
            self.assertIn(action, MATCHABLE_ACTIONS)

    def test_non_locatable_actions_excluded(self):
        for action in ('open', 'wait', 'sleep', 'dialog', 'switch_tab', 'scroll'):
            self.assertNotIn(action, MATCHABLE_ACTIONS)

    def test_drag_step_exact_matches(self):
        user = User.objects.create_user(username='u4', password='12345')
        project = Project.objects.create(name='P4', owner=user)
        session = RecordSession.objects.create(
            project=project, name='S4', status='recording', created_by=user)
        el = Element.objects.create(
            project=project, name='chip', method='css selector', value='#svg-chip')
        step = RecordStep.objects.create(
            session=session, seq=1, action='drag',
            method='css selector', value='#svg-chip')
        result = ElementMatcher.match_step(step)
        self.assertTrue(result['matched'])
        self.assertEqual(result['element_id'], el.id)

    def test_select_option_step_exact_matches(self):
        """#109：select 步骤参与元素匹配（healed_select_option 自动关联的前提）"""
        user = User.objects.create_user(username='u6', password='12345')
        project = Project.objects.create(name='P6', owner=user)
        session = RecordSession.objects.create(
            project=project, name='S6', status='recording', created_by=user)
        el = Element.objects.create(
            project=project, name='城市', method='css selector', value='#city')
        step = RecordStep.objects.create(
            session=session, seq=1, action='select_option',
            method='css selector', value='#city', input_value='北京',
            extra={'option_value': 'bj'})
        result = ElementMatcher.match_step(step)
        self.assertTrue(result['matched'])
        self.assertEqual(result['element_id'], el.id)


class MatchElementsEndpointSinceSeqTest(TestCase):
    """端点层：since_seq 透传 + 非法值兼容兜底 + 响应结构不变。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u5', password='12345')
        self.project = Project.objects.create(name='P5', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S5', status='recording', created_by=self.user)
        self.el = Element.objects.create(
            project=self.project, name='btn', method='css selector', value='#btn')
        for seq in (1, 2):
            RecordStep.objects.create(
                session=self.session, seq=seq, action='click',
                method='css selector', value='#btn')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/match-elements/'

    def test_since_seq_passed_through(self):
        res = self.client.post(self.url, {'auto_apply': False, 'since_seq': 1}, format='json')
        self.assertEqual(res.status_code, 200)
        data = res.json()['data']
        self.assertEqual(data['total'], 1)
        self.assertEqual(set(data.keys()),
                         {'total', 'exact_matched', 'has_suggestions', 'unmatched', 'details'})

    def test_invalid_since_seq_falls_back_to_full(self):
        for bad in ('abc', -1, 1.5, True):
            res = self.client.post(self.url, {'auto_apply': False, 'since_seq': bad}, format='json')
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()['data']['total'], 2)

    def test_readonly_poll_via_endpoint_writes_nothing(self):
        res = self.client.post(self.url, {'auto_apply': False, 'since_seq': 0}, format='json')
        self.assertEqual(res.status_code, 200)
        for s in self.session.steps.all():
            self.assertIsNone(s.element_id)
