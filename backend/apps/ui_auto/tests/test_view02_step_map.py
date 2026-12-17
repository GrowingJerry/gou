import ast
import re

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.script_generator import ScriptGenerator


class StepMapTest(TestCase):
    """US-VIEW-02：生成结果 step_map（步骤→源码行区间，1-based）契约测试。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://example.com',
            created_by=self.user)
        self.el_submit = Element.objects.create(
            project=self.project, name='submit_btn', page='form',
            method='css selector', value='#submit',
            tag_html='<button id="submit">提交</button>')
        self.el_email = Element.objects.create(
            project=self.project, name='email', page='form',
            method='css selector', value='#email',
            tag_html='<input id="email" type="email"/>')

    def _slice(self, script, entry):
        lines = script.split('\n')
        return lines[entry['start_line'] - 1:entry['end_line']]

    def _build_basic_session(self):
        """open + click(命中) + input(命中非名称字段) + assert_text(未命中两行)"""
        s1 = RecordStep.objects.create(session=self.session, seq=1, action='open',
                                       value='https://example.com/form')
        s2 = RecordStep.objects.create(session=self.session, seq=2, action='click',
                                       method='css selector', value='#submit',
                                       element=self.el_submit)
        s3 = RecordStep.objects.create(session=self.session, seq=3, action='input',
                                       method='css selector', value='#email',
                                       input_value='a@b.com', element=self.el_email)
        s4 = RecordStep.objects.create(session=self.session, seq=4, action='assert_text',
                                       method='css selector', value='#msg',
                                       input_value='创建成功')
        return s1, s2, s3, s4

    def test_step_map_slices_match_step_code(self):
        """每个 step_map 区间切出的脚本行正好是该步骤的代码行（不含别步的行）"""
        steps = self._build_basic_session()
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        step_map = result['step_map']
        self.assertEqual(len(step_map), result['step_count'])
        self.assertEqual([m['step_id'] for m in step_map], [s.id for s in steps])
        self.assertEqual([m['seq'] for m in step_map], [1, 2, 3, 4])
        self.assertEqual(self._slice(script, step_map[0]), [
            f'    with source_step({steps[0].id}, 1):',
            "        page.goto('https://example.com/form')",
        ])
        self.assertEqual(self._slice(script, step_map[1]), [
            f'    with source_step({steps[1].id}, 2):',
            f'        healed_click(page, client, {self.el_submit.id},'
            f' run_id=run_id, case_id=case_id)',
        ])
        self.assertEqual(self._slice(script, step_map[2]), [
            f'    with source_step({steps[2].id}, 3):',
            f"        healed_fill(page, client, {self.el_email.id},"
            f" 'a@b.com', run_id=run_id, case_id=case_id)",
        ])
        self.assertEqual(self._slice(script, step_map[3]), [
            f'    with source_step({steps[3].id}, 4):',
            '        # TODO 未匹配元素库，使用内联定位符',
            "        assert_text(page, {'method': 'css selector', 'value': '#msg',"
            " 'elem_index': 0}, '创建成功')",
        ])
        # 区间互不重叠、连续覆盖步骤区（不含 return True 等公共行）
        covered = set()
        for m in step_map:
            rng = set(range(m['start_line'], m['end_line'] + 1))
            self.assertTrue(covered.isdisjoint(rng))
            covered |= rng
        ast.parse(script)

    def test_step_map_offset_without_header(self):
        """include_header=False 时区间整体偏移 = 头部行数，切片内容一致"""
        self._build_basic_session()
        with_header = ScriptGenerator.generate_for_session(
            self.session.id, {'include_header': True})
        no_header = ScriptGenerator.generate_for_session(
            self.session.id, {'include_header': False})
        offset = (len(with_header['script'].split('\n'))
                  - len(no_header['script'].split('\n')))
        self.assertGreater(offset, 0)
        self.assertEqual(len(with_header['step_map']), len(no_header['step_map']))
        for m_true, m_false in zip(with_header['step_map'], no_header['step_map']):
            self.assertEqual(m_true['step_id'], m_false['step_id'])
            self.assertEqual(m_true['seq'], m_false['seq'])
            self.assertEqual(m_true['start_line'] - m_false['start_line'], offset)
            self.assertEqual(m_true['end_line'] - m_false['end_line'], offset)
            self.assertEqual(self._slice(with_header['script'], m_true),
                             self._slice(no_header['script'], m_false))

    def test_step_map_skips_merged_steps(self):
        """合并场景：聚焦 click 与前段 input 被丢弃后无 map 条目，留存 input 步区间正确"""
        click = RecordStep.objects.create(session=self.session, seq=1, action='click',
                                          method='css selector', value='#pwd')
        RecordStep.objects.create(session=self.session, seq=2, action='input',
                                  method='css selector', value='#pwd', input_value='te')
        last_input = RecordStep.objects.create(session=self.session, seq=3, action='input',
                                               method='css selector', value='#pwd',
                                               input_value='test')
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertEqual(result['step_count'], 1)
        step_map = result['step_map']
        self.assertEqual(len(step_map), 1)
        entry = step_map[0]
        # 丢弃的 click 无条目；留存的是最后一条 input（seq 内存重排为 1）
        self.assertNotEqual(entry['step_id'], click.id)
        self.assertEqual(entry['step_id'], last_input.id)
        self.assertEqual(entry['seq'], 1)
        sliced = self._slice(result['script'], entry)
        self.assertTrue(any(".fill('test')" in ln for ln in sliced))
        self.assertFalse(any('.click()' in ln for ln in sliced))

    def test_normalized_report_step_keeps_source_identity(self):
        for pair in range(4):
            seq = pair * 2 + 1
            RecordStep.objects.create(session=self.session, seq=seq, action='click',
                                      method='css selector', value=f'#field{pair}')
            RecordStep.objects.create(session=self.session, seq=seq + 1, action='input',
                                      method='css selector', value=f'#field{pair}', input_value='x')
        for seq in (9, 10, 11):
            RecordStep.objects.create(session=self.session, seq=seq, action='open',
                                      value=f'https://example.com/{seq}')
        assertion = RecordStep.objects.create(
            session=self.session, seq=12, action='assert_title', input_value='expected title')

        result = ScriptGenerator.generate_for_session(self.session.id)

        self.assertEqual(result['step_count'], 8)
        self.assertEqual(result['step_map'][-1]['step_id'], assertion.id)
        self.assertEqual(result['step_map'][-1]['seq'], 8)
        self.assertIn(f'with source_step({assertion.id}, 12):', result['script'])

    def test_warning_seq_matches_step_map(self):
        """warnings 文案里的「步骤 N」与 step_map 的 seq 同源（regex 提取验证）"""
        RecordStep.objects.create(session=self.session, seq=1, action='click',
                                  method='css selector', value='#a')
        RecordStep.objects.create(session=self.session, seq=2, action='input',
                                  method='css selector', value='#b', input_value='x')
        RecordStep.objects.create(session=self.session, seq=3, action='assert_text',
                                  method='css selector', value='#c', input_value='t')
        result = ScriptGenerator.generate_for_session(self.session.id)
        seqs = {m['seq'] for m in result['step_map']}
        warned = [int(m.group(1)) for w in result['warnings']
                  for m in [re.search(r'步骤 (\d+)', w)] if m]
        self.assertEqual(sorted(warned), [1, 2, 3])
        for n in warned:
            self.assertIn(n, seqs)

    def test_validation_error_branch_has_step_map_key(self):
        """校验失败提前返回的分支同样带 step_map 键（空列表，响应键一致）。
        触发器用 {{param.x}} 无标记步（维持 error）；{{var.x}} 无提取步自 #40 起
        降级为 warning，不再走错误分支。"""
        RecordStep.objects.create(session=self.session, seq=1, action='input',
                                  method='css selector', value='#x',
                                  input_value='{{param.missing}}')
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertIn('errors', result)
        self.assertIsNone(result['script'])
        self.assertEqual(result['step_map'], [])


class NewlineInjectionTest(TestCase):
    """US-VIEW-02 审核 P1：用户可控文本带换行时，脚本物理行数不漂移（step_map 不错位）
    且脚本仍可 ast.parse（注释行换行逸出会破坏语法的既有隐患随行修复）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)

    def test_newline_in_header_and_dialog_message(self):
        session = RecordSession.objects.create(
            project=self.project, name='带\n换行\r\n的会话名', host='https://example.com/\n evil',
            created_by=self.user)
        s1 = RecordStep.objects.create(session=session, seq=1, action='open',
                                       value='https://example.com/')
        s2 = RecordStep.objects.create(session=session, seq=2, action='dialog',
                                       extra={'type': 'confirm', 'action': 'accept',
                                              'message': '第一行\n第二行\r\n第三行'})
        s3 = RecordStep.objects.create(session=session, seq=3, action='click',
                                       method='css selector', value='#ok')
        result = ScriptGenerator.generate_for_session(session.id)
        script = result['script']
        step_map = result['step_map']
        # 语法不破（dialog 消息换行逸出注释的既有 bug 已修）
        ast.parse(script)
        # 物理行数不漂移：三条步骤区间切片精确落在各自代码行上
        self.assertEqual(len(step_map), 3)
        self.assertTrue(any('page.goto' in ln for ln in self._slice(script, step_map[0])))
        self.assertTrue(all('page.goto' not in ln for ln in self._slice(script, step_map[1])))
        self.assertTrue(any('# 对话框 confirm' in ln for ln in self._slice(script, step_map[1])))
        self.assertTrue(any('.click()' in ln for ln in self._slice(script, step_map[2])))
        # 换行被折叠为可见标记，脚本中无残留原始换行干扰
        self.assertIn('第一行 ⏎ 第二行 ⏎ 第三行', script)
        self.assertIn('带 ⏎ 换行 ⏎ 的会话名', script)
        self.assertNotIn('第一行\n第二行', script)
        # 全文行数 = 后端行数（等价于前端 split('\\n') 与 step_map 同尺）
        # （若能切片对上即已证明，此处显式锚定 header 区间在 step 区间之前）
        self.assertLess(5, step_map[0]['start_line'])  # 头注释 5 行仍在 step1 之前

    def _slice(self, script, entry):
        lines = script.split('\n')
        return lines[entry['start_line'] - 1:entry['end_line']]
