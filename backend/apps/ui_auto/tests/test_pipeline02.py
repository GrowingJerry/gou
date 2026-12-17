"""重试折叠规则测试（US-PIPELINE-02）。

覆盖 BR-1/BR-2/BR-7/BR-8/BR-9/BR-10：会话 97 形态样本（29 步 → ≤8 有效步）、
屏障清单阻断、复合键（elem_index/frame_chain/tab_id）、掩码穿透与值无关、
穿插保守放弃、与既有规则叠加确定性、ORM 双态 element FK 随保留行、DB 原样。
"""
from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.step_normalize import normalize_steps

USER = 'input[placeholder="请输入用户名"]'
PWD = 'input[placeholder="请输入密码"]'
LOGIN = '.el-button.el-button--primary.el-button--large.login-btn'
FORM_DIV = '//*[@id="app"]/div[1]/div[4]/form[1]/div[2]/div[1]/div'


def _s97_steps():
    """会话 97 真实形态样本（29 步重试登录，密码已掩码）。"""
    rows = [
        ('open', None, 'http://192.168.3.34:5173/', ''),
        ('open', None, 'http://192.168.3.34:5173/login', ''),
        ('click', 'css selector', USER, ''),
        ('input', 'css selector', USER, 'admin'),
        ('click', 'css selector', PWD, ''),
        ('input', 'css selector', PWD, '***'),
        ('input', 'css selector', PWD, '***'),
        ('input', 'css selector', PWD, '***'),
        ('click', 'xpath', FORM_DIV, ''),
        ('click', 'css selector', PWD, ''),
        ('input', 'css selector', PWD, '***'),
        ('click', 'css selector', LOGIN, ''),
        ('click', 'css selector', PWD, ''),
        ('input', 'css selector', PWD, '***'),
        ('input', 'css selector', PWD, '***'),
        ('input', 'css selector', PWD, '***'),
        ('input', 'css selector', PWD, '***'),
        ('input', 'css selector', PWD, '***'),
        ('click', 'css selector', PWD, ''),
        ('input', 'css selector', PWD, '***'),
        ('click', 'css selector', LOGIN, ''),
        ('input', 'css selector', PWD, '***'),
        ('input', 'css selector', PWD, '***'),
        ('input', 'css selector', PWD, '***'),
        ('input', 'css selector', PWD, '***'),
        ('input', 'css selector', PWD, '***'),
        ('input', 'css selector', PWD, '***'),
        ('click', 'css selector', LOGIN, ''),
        ('open', None, 'http://192.168.3.34:5173/portal', ''),
    ]
    return [
        {'seq': i + 1, 'action': a, 'method': m, 'value': v, 'input_value': iv,
         'extra': {'sensitive': True} if iv == '***' else {}}
        for i, (a, m, v, iv) in enumerate(rows)
    ]


class RetryCollapseSession97Test(TestCase):
    """AC-1/BR-1/BR-2：会话 97 口径 29 步 → ≤8 有效步，留最后 fill + 最后 click。"""

    def test_session97_collapses_to_7(self):
        steps = _s97_steps()
        out = normalize_steps([dict(s) for s in steps])
        # 折叠后视图：[open, open, input#user, input#pwd(值前置), click-xpath, click#login, open]
        self.assertEqual(len(out), 7)
        self.assertEqual(
            [(s['action'], s['value']) for s in out],
            [('open', 'http://192.168.3.34:5173/'),
             ('open', 'http://192.168.3.34:5173/login'),
             ('input', USER),
             ('input', PWD),               # 最后一次 fill 的值前置到组首次位置（issue #21）
             ('click', FORM_DIV),          # 单次 click 保守保留（非重复不删）
             ('click', LOGIN),             # 最后一次 click（seq 28）
             ('open', 'http://192.168.3.34:5173/portal')])
        kept_pwd = out[3]
        self.assertEqual(kept_pwd['seq'], 27)            # 值=最后一次（覆盖语义 BR-1）
        self.assertEqual(kept_pwd['input_value'], '***')  # 掩码穿透（BR-2 与值无关）
        self.assertTrue(kept_pwd['extra']['sensitive'])   # 敏感打标随保留行

    def test_deterministic_same_output(self):
        """BR-7：同输入必同输出"""
        a = normalize_steps(_s97_steps())
        b = normalize_steps(_s97_steps())
        self.assertEqual([(s['seq'], s['action']) for s in a],
                         [(s['seq'], s['action']) for s in b])


class RetryCollapseBarrierTest(TestCase):
    """BR-8 边界 1：屏障两侧的同目标 fill 不跨屏障折叠。"""

    def test_open_blocks_fold(self):
        steps = [
            {'seq': 1, 'action': 'input', 'method': 'css selector', 'value': '#a', 'input_value': '1'},
            {'seq': 2, 'action': 'open', 'value': 'https://x.com/other'},
            {'seq': 3, 'action': 'input', 'method': 'css selector', 'value': '#a', 'input_value': '2'},
        ]
        out = normalize_steps(steps)
        self.assertEqual(len(out), 3)

    def test_assert_blocks_fold(self):
        steps = [
            {'seq': 1, 'action': 'input', 'method': 'css selector', 'value': '#a', 'input_value': '1'},
            {'seq': 2, 'action': 'assert_text', 'method': 'css selector', 'value': '#m', 'input_value': 'ok'},
            {'seq': 3, 'action': 'input', 'method': 'css selector', 'value': '#a', 'input_value': '2'},
        ]
        self.assertEqual(len(normalize_steps(steps)), 3)

    def test_barrier_steps_never_deleted(self):
        """open/assert 等导航与断言动作原样保留（边界 5）"""
        steps = [
            {'seq': 1, 'action': 'input', 'method': 'css selector', 'value': '#a', 'input_value': '1'},
            {'seq': 2, 'action': 'click', 'method': 'css selector', 'value': '#b'},
            {'seq': 3, 'action': 'assert_visible', 'method': 'css selector', 'value': '#tip'},
            {'seq': 4, 'action': 'input', 'method': 'css selector', 'value': '#a', 'input_value': '2'},
            {'seq': 5, 'action': 'click', 'method': 'css selector', 'value': '#b'},
        ]
        out = normalize_steps(steps)
        self.assertEqual([s['seq'] for s in out], [1, 2, 3, 4, 5])  # 屏障切段，不折叠
        self.assertEqual(out[2]['action'], 'assert_visible')


class RetryCollapseCompositeKeyTest(TestCase):
    """BR-9 边界 2：复合键全等才算同一目标。"""

    def test_elem_index_distinguishes_instances(self):
        """同名多实例（elem_index 区分）不互相折叠"""
        steps = [
            {'seq': 1, 'action': 'input', 'method': 'css selector', 'value': '.row input',
             'elem_index': 0, 'input_value': '1'},
            {'seq': 2, 'action': 'click', 'method': 'css selector', 'value': '#ok'},
            {'seq': 3, 'action': 'input', 'method': 'css selector', 'value': '.row input',
             'elem_index': 1, 'input_value': '2'},
        ]
        self.assertEqual(len(normalize_steps(steps)), 3)

    def test_frame_chain_distinguishes(self):
        steps = [
            {'seq': 1, 'action': 'input', 'method': 'css selector', 'value': '#u',
             'input_value': '1', 'extra': {'frame_chain': ['frame-a']}},
            {'seq': 2, 'action': 'click', 'method': 'css selector', 'value': '#ok'},
            {'seq': 3, 'action': 'input', 'method': 'css selector', 'value': '#u',
             'input_value': '2', 'extra': {'frame_chain': ['frame-b']}},
        ]
        self.assertEqual(len(normalize_steps(steps)), 3)

    def test_tab_id_distinguishes(self):
        steps = [
            {'seq': 1, 'action': 'input', 'method': 'css selector', 'value': '#u',
             'input_value': '1', 'extra': {'tab_id': 'tab_1'}},
            {'seq': 2, 'action': 'click', 'method': 'css selector', 'value': '#ok'},
            {'seq': 3, 'action': 'input', 'method': 'css selector', 'value': '#u',
             'input_value': '2', 'extra': {'tab_id': 'tab_2'}},
        ]
        self.assertEqual(len(normalize_steps(steps)), 3)

    def test_same_key_folds(self):
        """复合键全等（含 elem_index/extra 一致）→ 折叠：值前置到首次位置（issue #21）"""
        steps = [
            {'seq': 1, 'action': 'input', 'method': 'css selector', 'value': '#u',
             'elem_index': 1, 'input_value': '1', 'extra': {'tab_id': 'tab_1'}},
            {'seq': 2, 'action': 'click', 'method': 'css selector', 'value': '#ok'},
            {'seq': 3, 'action': 'input', 'method': 'css selector', 'value': '#u',
             'elem_index': 1, 'input_value': '2', 'extra': {'tab_id': 'tab_1'}},
        ]
        out = normalize_steps(steps)
        self.assertEqual([s['seq'] for s in out], [3, 2])  # fill(seq3 的值) 前置，click 在后
        self.assertEqual(out[0]['input_value'], '2')


class RetryCollapseStateDependentClickTest(TestCase):
    """issue #21 回归：穿插 click 依赖"已填充"状态（密码眼睛图标需框内有值才渲染）——
    折叠后存活 click 必须落在填充之后，否则回放定位必挂（会话 161 实证）。"""

    def test_eye_click_stays_after_fill(self):
        steps = [
            {'seq': 1, 'action': 'open', 'value': 'https://x.com/login'},
            {'seq': 2, 'action': 'input', 'method': 'css selector', 'value': '#user', 'input_value': 'admin'},
            {'seq': 3, 'action': 'input', 'method': 'css selector', 'value': '#pwd', 'input_value': '***', 'extra': {'sensitive': True}},
            {'seq': 4, 'action': 'click', 'method': 'xpath', 'value': '//svg[3]'},   # 眼睛：看
            {'seq': 5, 'action': 'click', 'method': 'xpath', 'value': '//svg[3]'},   # 眼睛：遮
            {'seq': 6, 'action': 'input', 'method': 'css selector', 'value': '#pwd', 'input_value': '***', 'extra': {'sensitive': True}},
            {'seq': 7, 'action': 'click', 'method': 'xpath', 'value': '//svg[3]'},   # 眼睛：再看
            {'seq': 8, 'action': 'input', 'method': 'css selector', 'value': '#pwd', 'input_value': '***', 'extra': {'sensitive': True}},
        ]
        out = normalize_steps(steps)
        actions = [(s['action'], s['value']) for s in out]
        self.assertEqual(actions, [
            ('open', 'https://x.com/login'),
            ('input', '#user'),
            ('input', '#pwd'),      # 最后一次 fill 的值前置——必须排在眼睛 click 之前
            ('click', '//svg[3]'),  # 眼睛只留最后一次
        ])
        self.assertEqual(out[2]['seq'], 8)   # 值=最后一次（seq 8）
        self.assertEqual(out[3]['seq'], 7)   # 眼睛留最后一次（seq 7）


class RetryCollapseInterleaveTest(TestCase):
    """BR-10 边界 3：窗口内穿插非 click 动作 → 放弃该组折叠。"""

    def test_interleaved_other_input_abandons(self):
        steps = [
            {'seq': 1, 'action': 'input', 'method': 'css selector', 'value': '#a', 'input_value': '1'},
            {'seq': 2, 'action': 'click', 'method': 'css selector', 'value': '#login'},
            {'seq': 3, 'action': 'input', 'method': 'css selector', 'value': '#b', 'input_value': 'x'},
            {'seq': 4, 'action': 'input', 'method': 'css selector', 'value': '#a', 'input_value': '2'},
            {'seq': 5, 'action': 'click', 'method': 'css selector', 'value': '#login'},
        ]
        out = normalize_steps(steps)
        self.assertEqual([s['seq'] for s in out], [1, 2, 3, 4, 5])  # 原样保留

    def test_repeated_clicks_kept_when_no_fold(self):
        """无 fill 重复时不产生 click 去重（折叠以重试组为前提，保守口径）"""
        steps = [
            {'seq': 1, 'action': 'input', 'method': 'css selector', 'value': '#a', 'input_value': '1'},
            {'seq': 2, 'action': 'click', 'method': 'css selector', 'value': '#b'},
            {'seq': 3, 'action': 'click', 'method': 'css selector', 'value': '#b'},
        ]
        self.assertEqual(len(normalize_steps(steps)), 3)

    def test_single_fill_no_fold(self):
        """边界 4：单次 fill 无重复，产物与现状一致"""
        steps = [
            {'seq': 1, 'action': 'open', 'value': 'https://x.com'},
            {'seq': 2, 'action': 'input', 'method': 'css selector', 'value': '#a', 'input_value': '1'},
            {'seq': 3, 'action': 'click', 'method': 'css selector', 'value': '#b'},
        ]
        self.assertEqual([s['seq'] for s in normalize_steps(steps)], [1, 2, 3])


class RetryCollapseOrmTest(TestCase):
    """ORM 双态入参：element FK 随保留行、DB 原样（BR-5/R-6）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://x.com', created_by=self.user)

    def test_orm_fold_keeps_last_with_fk(self):
        el_pwd = Element.objects.create(
            project=self.project, name='密码框', method='css selector', value='#pwd')
        el_btn = Element.objects.create(
            project=self.project, name='登录钮', method='css selector', value='#btn')
        s1 = RecordStep.objects.create(session=self.session, seq=1, action='open',
                                       value='https://x.com/login')
        s2 = RecordStep.objects.create(session=self.session, seq=2, action='input',
                                       method='css selector', value='#pwd', input_value='***',
                                       element=el_pwd, extra={'sensitive': True})
        RecordStep.objects.create(session=self.session, seq=3, action='click',
                                  method='css selector', value='#btn', element=el_btn)
        s4 = RecordStep.objects.create(session=self.session, seq=4, action='input',
                                       method='css selector', value='#pwd', input_value='***',
                                       element=el_pwd, extra={'sensitive': True})
        s5 = RecordStep.objects.create(session=self.session, seq=5, action='click',
                                       method='css selector', value='#btn', element=el_btn)

        out = normalize_steps([s1, s2, *self.session.steps.filter(seq=3), s4, s5])
        self.assertEqual(len(out), 3)
        self.assertIs(out[1], s4)                       # 留最后 fill，原 ORM 实例
        self.assertIs(out[2], s5)                       # 留最后 click
        self.assertEqual(out[1].element_id, el_pwd.id)  # FK 随保留行
        self.assertTrue(out[1].extra['sensitive'])
        # BR-5/R-6：DB 步骤原样保留（含被折叠删除的行与其 FK）
        self.assertEqual(self.session.steps.count(), 5)
        self.assertEqual(el_btn.record_steps.count(), 2)
