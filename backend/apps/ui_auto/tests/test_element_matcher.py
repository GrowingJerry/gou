from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.element_matcher import ElementMatcher


class ElementMatcherTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='Session', status='recording', created_by=self.user)
        self.el_login = Element.objects.create(
            project=self.project, name='login_button', page='login',
            method='css selector', value='#login',
            tag_html='<button id="login" class="btn-primary">Login</button>')
        self.el_input = Element.objects.create(
            project=self.project, name='username_input', page='login',
            method='css selector', value='#username',
            tag_html='<input id="username" type="text" name="user"/>')

    def test_exact_match_found(self):
        """精确匹配命中"""
        result = ElementMatcher.exact_match(self.project.id, 'css selector', '#login')
        self.assertIsNotNone(result)
        self.assertEqual(result.id, self.el_login.id)

    def test_exact_match_not_found(self):
        """精确匹配未命中"""
        self.assertIsNone(ElementMatcher.exact_match(self.project.id, 'css selector', '#nonexistent'))

    def test_exact_match_empty_inputs(self):
        """空 method 或 value 返回 None"""
        self.assertIsNone(ElementMatcher.exact_match(self.project.id, '', '#login'))
        self.assertIsNone(ElementMatcher.exact_match(self.project.id, 'css selector', ''))

    def test_suggest_candidates_high_similarity(self):
        """相似度建议返回最匹配候选（相同快照 → 1.0）"""
        suggestions = ElementMatcher.suggest_candidates(
            self.project.id, '<button id="login" class="btn-primary">Login</button>')
        self.assertGreater(len(suggestions), 0)
        self.assertEqual(suggestions[0]['element'].id, self.el_login.id)
        self.assertGreaterEqual(suggestions[0]['similarity'], 0.9)

    def test_suggest_candidates_below_threshold(self):
        """低于阈值的候选不返回"""
        suggestions = ElementMatcher.suggest_candidates(self.project.id, '<div>完全不同的内容</div>')
        self.assertEqual(len(suggestions), 0)

    def test_suggest_candidates_empty_tag(self):
        """空 tag_html 返回空列表"""
        self.assertEqual(ElementMatcher.suggest_candidates(self.project.id, ''), [])

    def test_match_step_exact(self):
        """步骤精确匹配"""
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#login',
            tag_html='<button id="login">Login</button>')
        result = ElementMatcher.match_step(step)
        self.assertTrue(result['matched'])
        self.assertEqual(result['element_id'], self.el_login.id)
        self.assertEqual(result['suggestions'], [])

    def test_match_step_with_suggestion(self):
        """步骤未精确匹配但有相似建议（定位变了、快照一致）"""
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#login-btn',
            tag_html='<button id="login" class="btn-primary">Login</button>')
        result = ElementMatcher.match_step(step)
        self.assertFalse(result['matched'])
        self.assertGreater(len(result['suggestions']), 0)
        self.assertEqual(result['suggestions'][0]['element_id'], self.el_login.id)

    def test_match_step_unmatched(self):
        """步骤完全无匹配"""
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#unknown', tag_html='<div>unknowable</div>')
        result = ElementMatcher.match_step(step)
        self.assertFalse(result['matched'])
        self.assertEqual(result['suggestions'], [])

    def test_match_step_non_matchable_action(self):
        """非匹配类 action（sleep/open）直接跳过"""
        step = RecordStep.objects.create(session=self.session, seq=1, action='sleep', value='2')
        result = ElementMatcher.match_step(step)
        self.assertFalse(result['matched'])
        self.assertEqual(result['suggestions'], [])

    def test_match_session_steps_auto_apply(self):
        """批量匹配：精确命中自动回填 element"""
        step1 = RecordStep.objects.create(
            session=self.session, seq=1, action='click', method='css selector', value='#login')
        step2 = RecordStep.objects.create(
            session=self.session, seq=2, action='input', method='css selector', value='#username')
        result = ElementMatcher.match_session_steps(self.session.id, auto_apply_exact=True)
        self.assertEqual(result['total'], 2)
        self.assertEqual(result['exact_matched'], 2)
        step1.refresh_from_db()
        step2.refresh_from_db()
        self.assertEqual(step1.element_id, self.el_login.id)
        self.assertEqual(step2.element_id, self.el_input.id)

    def test_match_session_steps_no_auto_apply(self):
        """auto_apply_exact=False 时不回填"""
        step = RecordStep.objects.create(
            session=self.session, seq=1, action='click', method='css selector', value='#login')
        result = ElementMatcher.match_session_steps(self.session.id, auto_apply_exact=False)
        self.assertEqual(result['exact_matched'], 1)
        step.refresh_from_db()
        self.assertIsNone(step.element_id)

    def test_project_isolation(self):
        """不同项目的元素不互相匹配"""
        other_project = Project.objects.create(name='Other', owner=self.user)
        other_session = RecordSession.objects.create(
            project=other_project, name='Other', created_by=self.user)
        step = RecordStep.objects.create(
            session=other_session, seq=1, action='click', method='css selector', value='#login')
        result = ElementMatcher.match_step(step)
        self.assertFalse(result['matched'])  # el_login 属于另一个项目
