"""步骤归一化公共服务测试（US-PIPELINE-01）。

迁移自 ai_service TestNormalizeSteps 5 例（dict 入参）+ 新增 ORM 双态入参、
element FK 随保留行、敏感 input 合并后保留——覆盖 BR-1/BR-4/边界 3。
"""
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.step_normalize import normalize_steps


class NormalizeStepsDictTest(TestCase):
    """dict 入参（AI 链路 payload 形态，迁移自 prompt_builder 时代 5 例）。"""

    def test_merge_input_chain(self):
        """同目标连续 input 只留最后一条（保留最终值）"""
        steps = [
            {'seq': 1, 'action': 'input', 'value': '#u', 'input_value': 'TES'},
            {'seq': 2, 'action': 'input', 'value': '#u', 'input_value': 'test'},
            {'seq': 3, 'action': 'input', 'value': '#u', 'input_value': 'testuser'},
        ]
        out = normalize_steps(steps)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['input_value'], 'testuser')

    def test_drop_focus_click(self):
        """聚焦 click（后紧跟同 value input）丢弃"""
        steps = [
            {'seq': 1, 'action': 'click', 'value': '#u'},
            {'seq': 2, 'action': 'input', 'value': '#u', 'input_value': 'a'},
            {'seq': 3, 'action': 'click', 'value': '#btn'},
        ]
        out = normalize_steps(steps)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]['action'], 'input')
        self.assertEqual(out[1]['value'], '#btn')

    def test_focus_click_plus_input_chain(self):
        """聚焦 click + 密码分段 → click 丢 + 分段合并（真实录制形态）"""
        steps = [
            {'seq': 1, 'action': 'click', 'value': '#pwd'},
            {'seq': 2, 'action': 'input', 'value': '#pwd', 'input_value': '***'},
            {'seq': 3, 'action': 'input', 'value': '#pwd', 'input_value': '***'},
            {'seq': 4, 'action': 'input', 'value': '#pwd', 'input_value': '***'},
        ]
        out = normalize_steps(steps)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['action'], 'input')

    def test_non_consecutive_and_others_preserved(self):
        """隔 click 的同目标 input 折叠留最后（US-PIPELINE-02 重试折叠接管该形态；
        PIPELINE-01 边界 1"隔 click 不合并"口径由此废止），断言/open 屏障原样保留"""
        steps = [
            {'seq': 1, 'action': 'open', 'value': 'https://x.com'},
            {'seq': 2, 'action': 'input', 'value': '#a', 'input_value': '1'},
            {'seq': 3, 'action': 'click', 'value': '#b'},
            {'seq': 4, 'action': 'input', 'value': '#a', 'input_value': '2'},
            {'seq': 5, 'action': 'assert_text', 'value': '#m', 'input_value': 'ok'},
        ]
        out = normalize_steps(steps)
        self.assertEqual(len(out), 4)
        self.assertEqual([s['seq'] for s in out], [1, 4, 3, 5])  # fill 值前置到组首次位置（issue #21）
        self.assertEqual(out[1]['input_value'], '2')             # 最终值=最后一次

    def test_empty(self):
        self.assertEqual(normalize_steps([]), [])


class NormalizeStepsOrmTest(TestCase):
    """ORM 实例入参（人工链路 duck-typing 直通）。"""

    def setUp(self):
        from django.contrib.auth.models import User
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://x.com', created_by=self.user)

    def test_orm_instances_passthrough(self):
        """RecordStep 实例直接传入，合并后返回原实例（FK/extra 随实例保留）"""
        el_pwd = Element.objects.create(
            project=self.project, name='密码框', method='css selector', value='#pwd')
        s1 = RecordStep.objects.create(session=self.session, seq=1, action='click', value='#pwd')
        s2 = RecordStep.objects.create(
            session=self.session, seq=2, action='input', value='#pwd', input_value='***',
            element=el_pwd, extra={'sensitive': True})
        s3 = RecordStep.objects.create(
            session=self.session, seq=3, action='input', value='#pwd', input_value='***',
            element=el_pwd, extra={'sensitive': True})

        out = normalize_steps([s1, s2, s3])
        # 聚焦 click 丢弃 + 分段合并 → 只留 s3，且是原 ORM 实例
        self.assertEqual(len(out), 1)
        self.assertIs(out[0], s3)
        self.assertEqual(out[0].element_id, el_pwd.id)          # element FK 随保留行（AC-3/BR-4）
        self.assertTrue(out[0].extra['sensitive'])              # 敏感打标不丢（边界 3）
        self.assertEqual(out[0].input_value, '***')             # 掩码值原样（合并不碰敏感口径）

    def test_focus_click_different_value_kept(self):
        """边界 2：click 后紧跟的 input 目标不同（点了 A 框输入到 B 框）→ click 保留"""
        s1 = RecordStep.objects.create(session=self.session, seq=1, action='click', value='#a')
        s2 = RecordStep.objects.create(session=self.session, seq=2, action='input', value='#b', input_value='x')
        out = normalize_steps([s1, s2])
        self.assertEqual(len(out), 2)
