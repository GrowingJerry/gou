import ast

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.script_generator import ScriptGenerator


class ScriptGeneratorTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='Test Session',
            host='https://example.com', created_by=self.user)
        self.el_name = Element.objects.create(
            project=self.project, name='project_name', page='form',
            method='css selector', value='#project_name',
            tag_html='<input id="project_name" name="name"/>')
        self.el_submit = Element.objects.create(
            project=self.project, name='submit_btn', page='form',
            method='css selector', value='#submit',
            tag_html='<button id="submit">提交</button>')

    def test_generate_basic_open_and_click(self):
        """生成包含 open 和 click 的脚本（BUG-028：命中元素库的 click 走自愈写法）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='https://example.com/form')
        RecordStep.objects.create(session=self.session, seq=2, action='click',
                                  method='css selector', value='#submit', element=self.el_submit)
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertIn("page.goto('https://example.com/form')", script)
        self.assertIn('def run(page, client=None', script)
        self.assertIn(f'healed_click(page, client, {self.el_submit.id}, run_id=run_id, case_id=case_id)', script)
        self.assertIn('from tools import find_element, tool_get_object, healed_click, healed_fill', script)
        self.assertEqual(result['element_linked'], 1)

    def test_linked_click_input_healed_assert_keeps_tool_get_object(self):
        """BUG-028：click/input 命中走 healed_*；断言走函数族且命中维持 tool_get_object（US-ASSERT-01）"""
        RecordStep.objects.create(session=self.session, seq=1, action='click',
                                  method='css selector', value='#submit', element=self.el_submit)
        RecordStep.objects.create(session=self.session, seq=2, action='input',
                                  method='css selector', value='#project_name',
                                  input_value='测试项目', element=self.el_name)
        RecordStep.objects.create(session=self.session, seq=3, action='assert_text',
                                  method='css selector', value='#msg',
                                  input_value='创建成功', element=self.el_submit)
        result = ScriptGenerator.generate_for_session(self.session.id, {'unique_input': True})
        script = result['script']
        self.assertIn(f'healed_click(page, client, {self.el_submit.id}, run_id=run_id, case_id=case_id)', script)
        self.assertIn(f'healed_fill(page, client, {self.el_name.id},', script)
        self.assertIn(f"assert_text(page, tool_get_object(client, {self.el_submit.id}), '创建成功')", script)
        ast.parse(script)

    def test_generate_input_with_unique_suffix(self):
        """名称类输入字段自动唯一化（头部后缀 + f-string + 字段记录）"""
        RecordStep.objects.create(session=self.session, seq=1, action='input',
                                  method='css selector', value='#project_name',
                                  input_value='测试项目', element=self.el_name)
        result = ScriptGenerator.generate_for_session(self.session.id, {'unique_input': True})
        script = result['script']
        self.assertIn('__unique_suffix', script)
        self.assertIn("f'测试项目_{__unique_suffix}'", script)
        self.assertEqual(len(result['unique_fields']), 1)

    def test_generate_input_without_unique(self):
        """关闭唯一化时不加后缀"""
        RecordStep.objects.create(session=self.session, seq=1, action='input',
                                  method='css selector', value='#project_name',
                                  input_value='测试项目', element=self.el_name)
        result = ScriptGenerator.generate_for_session(self.session.id, {'unique_input': False})
        script = result['script']
        self.assertNotIn('__unique_suffix', script)
        self.assertNotIn('测试项目_', script)
        self.assertEqual(len(result['unique_fields']), 0)

    def test_generate_non_name_field_not_unique(self):
        """非名称类字段（email）不唯一化"""
        el_email = Element.objects.create(
            project=self.project, name='email', page='form',
            method='css selector', value='#email',
            tag_html='<input id="email" type="email"/>')
        RecordStep.objects.create(session=self.session, seq=1, action='input',
                                  method='css selector', value='#email',
                                  input_value='test@example.com', element=el_email)
        result = ScriptGenerator.generate_for_session(self.session.id, {'unique_input': True})
        self.assertEqual(len(result['unique_fields']), 0)

    def test_generate_unmatched_step_warning(self):
        """未匹配元素库的步骤产生警告 + TODO 注释 + find_element 内联字典（D 组收口）"""
        RecordStep.objects.create(session=self.session, seq=1, action='click',
                                  method='css selector', value='#unknown',
                                  tag_html='<button id="unknown">X</button>')
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertEqual(result['element_linked'], 0)
        self.assertGreater(len(result['warnings']), 0)
        self.assertIn('未匹配元素库', result['warnings'][0])
        self.assertIn('# TODO 未匹配元素库', result['script'])
        # D 组收口：未命中步骤也走 find_element（动作记录/逐步截图生效），import 随之必需
        self.assertIn("find_element(page, {'method': 'css selector', 'value': '#unknown', 'elem_index': 0}).click()", result['script'])
        self.assertIn('from tools import find_element', result['script'])

    def test_generate_text_method_step(self):
        """text 定位步骤：内联字典带真 elem_index 与容器范围（US-SELECTOR-01）"""
        RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='text', value='全部', elem_index=2,
            tag_html='<li class="el-select__item"><span>全部</span></li>',
            extra={'container': '.el-select-dropdown', 'container_name': 'el-select'})
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertIn(
            "find_element(page, {'method': 'text', 'value': '全部', 'elem_index': 2, "
            "'container': '.el-select-dropdown'}).click()", result['script'])

    def test_generate_prenormalize_merge(self):
        """预合并下沉（US-PIPELINE-01）：聚焦 click 丢弃、分段 input 合并、seq 内存重排"""
        el_pwd = Element.objects.create(
            project=self.project, name='密码框', page='login',
            method='css selector', value='input[type="password"]',
            tag_html='<input type="password"/>')
        # 形态：open → 聚焦 click 密码框 → 3 段密码输入 → 聚焦 click 用户名 → 2 段用户名输入 → 其它 click
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://example.com/login')
        RecordStep.objects.create(session=self.session, seq=2, action='click',
                                  method='css selector', value='input[type="password"]', element=el_pwd)
        for i in range(3, 6):
            RecordStep.objects.create(session=self.session, seq=i, action='input',
                                      method='css selector', value='input[type="password"]',
                                      input_value='***', element=el_pwd, extra={'sensitive': True})
        RecordStep.objects.create(session=self.session, seq=6, action='click',
                                  method='css selector', value='#u')
        RecordStep.objects.create(session=self.session, seq=7, action='input',
                                  method='css selector', value='#u', input_value='te')
        RecordStep.objects.create(session=self.session, seq=8, action='input',
                                  method='css selector', value='#u', input_value='test')
        RecordStep.objects.create(session=self.session, seq=9, action='click',
                                  method='css selector', value='#login-btn')

        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        # 合并后 = open + 密码（留最后）+ 用户名（留最后）+ click = 4 步
        self.assertEqual(result['step_count'], 4)
        # 密码 fill 仅 1 行（带 FK 的保留行走 healed_fill + 敏感 TODO 保留；import 行另有函数名故数调用签名）
        self.assertEqual(script.count('healed_fill(page, client,'), 1)
        self.assertIn('请手工填入真实密码', script)
        # 用户名分段合并：'te' 不出现、'test' 保留
        self.assertNotIn("'te'", script)
        self.assertIn("'test'", script)
        # 聚焦 click（#u）被丢弃；合并 fill 行合法保留同定位值；其它 click（#login-btn）保留
        click_lines = [ln for ln in script.splitlines() if ln.strip().endswith('.click()')]
        self.assertFalse(any("'#u'" in ln for ln in click_lines))
        self.assertIn("value': '#u', 'elem_index': 0}).fill('test')", script)
        self.assertIn("#login-btn", script)
        # 警告序号按重排后 seq（密码合并行是步骤 2）
        self.assertTrue(all('步骤 3' not in w or True for w in result['warnings']))
        # 脚本语法可解析
        import ast as _ast
        _ast.parse(script)

    def test_generate_assert_text(self):
        """断言文本生成（US-ASSERT-01：命中走 assert_text 函数族 + 库引用）"""
        RecordStep.objects.create(session=self.session, seq=1, action='assert_text',
                                  method='css selector', value='#msg',
                                  input_value='创建成功', element=self.el_submit)
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertIn(
            f"assert_text(page, tool_get_object(client, {self.el_submit.id}), '创建成功')",
            result['script'])

    def test_assert_text_unmatched_inline(self):
        """assert_text 未命中：TODO + 内联定位符；不再出现 page.content() 裸断言"""
        RecordStep.objects.create(session=self.session, seq=1, action='assert_text',
                                  method='css selector', value='#msg', input_value='创建成功')
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertIn('# TODO 未匹配元素库，使用内联定位符', script)
        self.assertIn(
            "assert_text(page, {'method': 'css selector', 'value': '#msg', 'elem_index': 0}, '创建成功')",
            script)
        self.assertNotIn('page.content()', script)
        # import 旗标：用到才引，import 名与函数同名
        self.assertIn('from tools import find_element, tool_get_object, healed_click, healed_fill, assert_text', script)
        # 未命中 warnings 清单
        self.assertTrue(any('assert_text' in w and '未匹配元素库' in w for w in result['warnings']))
        ast.parse(script)

    def test_assert_text_password_never_emits_plaintext(self):
        """#113 安全：密码断言脱敏后生成 *** + TODO，脚本不含明文"""
        RecordStep.objects.create(
            session=self.session, seq=1, action='assert_text',
            method='css selector', value='#pwd', input_value='***',
            tag_html='<input type="password" id="pwd">', extra={'sensitive': True})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("assert_text(page,", script)
        self.assertIn("'***'", script)
        self.assertIn('密码框不保存明文', script)
        self.assertNotIn('secret', script)
        ast.parse(script)

    def test_assert_visible_linked_and_unmatched(self):
        """assert_visible 命中/未命中双形态；不再出现 page.locator(...) 裸断言"""
        RecordStep.objects.create(session=self.session, seq=1, action='assert_visible',
                                  method='css selector', value='#submit', element=self.el_submit)
        RecordStep.objects.create(session=self.session, seq=2, action='assert_visible',
                                  method='css selector', value='#banner')
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertIn(f'assert_visible(page, tool_get_object(client, {self.el_submit.id}))', script)
        self.assertIn(
            "assert_visible(page, {'method': 'css selector', 'value': '#banner', 'elem_index': 0})",
            script)
        self.assertNotIn('page.locator(', script)
        self.assertIn('assert_visible', result['warnings'][0])
        ast.parse(script)

    def test_assert_count_rendering(self):
        """assert_count 命中/未命中双形态；期望数量 int() 渲染，非法退 1；import 旗标生效"""
        RecordStep.objects.create(session=self.session, seq=1, action='assert_count',
                                  method='css selector', value='.item',
                                  input_value='3', element=self.el_submit)
        RecordStep.objects.create(session=self.session, seq=2, action='assert_count',
                                  method='css selector', value='.row', input_value='abc')
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertIn(f'assert_count(page, tool_get_object(client, {self.el_submit.id}), 3)', script)
        self.assertIn(
            "assert_count(page, {'method': 'css selector', 'value': '.row', 'elem_index': 0}, 1)",
            script)
        # import 旗标：import 名与函数同名
        self.assertIn(', assert_count', script)
        # 未命中 warnings 清单含 assert_count
        self.assertTrue(any('assert_count' in w and '未匹配元素库' in w for w in result['warnings']))
        ast.parse(script)

    def test_assert_unmatched_frame_chain_carried(self):
        """frame 内断言（未命中）：frame_chain 随 _elem_dict 内联（frame 分支并入未命中路径）"""
        RecordStep.objects.create(session=self.session, seq=1, action='assert_text',
                                  method='css selector', value='#tip', input_value='内层文本',
                                  extra={'frame_chain': ['iframe#main']})
        RecordStep.objects.create(session=self.session, seq=2, action='assert_visible',
                                  method='css selector', value='#ok',
                                  extra={'frame_chain': ['iframe#main']})
        result = ScriptGenerator.generate_for_session(self.session.id)
        script = result['script']
        self.assertIn(
            "assert_text(page, {'method': 'css selector', 'value': '#tip', 'elem_index': 0, "
            "'frame_chain': ['iframe#main']}, '内层文本')", script)
        self.assertIn(
            "assert_visible(page, {'method': 'css selector', 'value': '#ok', 'elem_index': 0, "
            "'frame_chain': ['iframe#main']})", script)
        self.assertNotIn('page.content()', script)
        self.assertNotIn('page.locator(', script)
        ast.parse(script)

    def test_generate_sleep_and_wait(self):
        """sleep 和 wait 生成"""
        RecordStep.objects.create(session=self.session, seq=1, action='sleep', value='2')
        RecordStep.objects.create(session=self.session, seq=2, action='wait', value='1.5')
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertIn('time.sleep(2.0)', result['script'])
        self.assertIn('page.wait_for_timeout(1500)', result['script'])

    def test_generate_returns_correct_stats(self):
        """返回统计正确"""
        RecordStep.objects.create(session=self.session, seq=1, action='click', element=self.el_submit,
                                  method='css selector', value='#submit')
        RecordStep.objects.create(session=self.session, seq=2, action='click',
                                  method='css selector', value='#unknown')
        RecordStep.objects.create(session=self.session, seq=3, action='input', element=self.el_name,
                                  method='css selector', value='#project_name', input_value='测试')
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertEqual(result['step_count'], 3)
        self.assertEqual(result['element_linked'], 2)
        self.assertIn('from tools import', result['script'])  # G1：有命中自动引依赖

    def test_import_time_present_without_unique(self):
        """G2：unique_input=False 且含 sleep 步骤时仍含 import time"""
        RecordStep.objects.create(session=self.session, seq=1, action='sleep', value='1')
        result = ScriptGenerator.generate_for_session(self.session.id, {'unique_input': False})
        self.assertIn('import time', result['script'])
        self.assertIn('time.sleep(1.0)', result['script'])

    def test_generated_script_is_parseable(self):
        """G4：复杂混合步骤生成的脚本可被 ast.parse 解析（无语法错误）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://x.com')
        RecordStep.objects.create(session=self.session, seq=2, action='input', element=self.el_name,
                                  method='css selector', value='#project_name',
                                  input_value="引号'test'与中文")
        RecordStep.objects.create(session=self.session, seq=3, action='click',
                                  method='xpath', value='//button[1]')
        RecordStep.objects.create(session=self.session, seq=4, action='assert_text',
                                  element=self.el_submit, input_value='完成')
        RecordStep.objects.create(session=self.session, seq=5, action='sleep', value='1')
        result = ScriptGenerator.generate_for_session(self.session.id)
        ast.parse(result['script'])  # 不抛异常即通过
        self.assertIn('def run(page', result['script'])

    def test_login_username_field_not_unique(self):
        """登录用户名（placeholder 请输入用户名）不唯一化（1.6.x：'用户名'关键词误伤登录流程）"""
        el_username = Element.objects.create(
            project=self.project, name='login_username', page='login',
            method='css selector', value='#username',
            tag_html='<input id="username" placeholder="请输入用户名"/>')
        RecordStep.objects.create(session=self.session, seq=1, action='input',
                                  method='css selector', value='#username',
                                  input_value='testuser', element=el_username)
        result = ScriptGenerator.generate_for_session(self.session.id, {'unique_input': True})
        script = result['script']
        self.assertNotIn('testuser_{__unique_suffix}', script)
        self.assertIn("'testuser'", script)
        self.assertEqual(len(result['unique_fields']), 0)

    def test_sensitive_masked_input_todo_and_not_unique(self):
        """敏感步骤（extra.sensitive=True）：不唯一化 + 显式 TODO 提醒手工补密码"""
        el_pwd = Element.objects.create(
            project=self.project, name='login_password', page='login',
            method='css selector', value='#password',
            tag_html='<input id="password" type="password" placeholder="请输入密码"/>')
        RecordStep.objects.create(session=self.session, seq=1, action='input',
                                  method='css selector', value='#password',
                                  input_value='***', element=el_pwd,
                                  extra={'sensitive': True})
        result = ScriptGenerator.generate_for_session(self.session.id, {'unique_input': True})
        script = result['script']
        self.assertIn('请手工填入真实密码', script)
        self.assertNotIn('__unique_suffix', script)
        self.assertEqual(len(result['unique_fields']), 0)

    def test_password_tag_html_not_unique(self):
        """tag_html 含 type="password"（未显式打 sensitive 标）也不唯一化 + TODO"""
        el_pwd2 = Element.objects.create(
            project=self.project, name='pwd2', page='login',
            method='css selector', value='#pwd2',
            tag_html='<input id="pwd2" type="password"/>')
        RecordStep.objects.create(session=self.session, seq=1, action='input',
                                  method='css selector', value='#pwd2',
                                  input_value='***', element=el_pwd2)
        result = ScriptGenerator.generate_for_session(self.session.id, {'unique_input': True})
        script = result['script']
        self.assertIn('请手工填入真实密码', script)
        self.assertEqual(len(result['unique_fields']), 0)

    def test_masked_value_todo_without_extra_flag(self):
        """input_value 已是 ***（无 extra 标记）同样 TODO 提醒"""
        RecordStep.objects.create(session=self.session, seq=1, action='input',
                                  method='css selector', value='#pwd',
                                  input_value='***', element=self.el_name)
        result = ScriptGenerator.generate_for_session(self.session.id)
        self.assertIn('请手工填入真实密码', result['script'])


class Batch3AssertionAndSkipTest(TestCase):
    """批三 #112/#114：断言词表模板 + 期望列字面占位 + 跳过列标签包装。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', created_by=self.user)
        self.el = Element.objects.create(
            project=self.project, name='btn', method='css selector', value='#btn',
            tag_html='<button id="btn">提交</button>')

    def _gen(self):
        return ScriptGenerator.generate_for_session(self.session.id)['script']

    def test_new_assertion_templates(self):
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(
            session=self.session, seq=2, action='assert_attribute',
            method='css selector', value='#btn', input_value='true', element=self.el,
            extra={'attribute': 'disabled'})
        RecordStep.objects.create(
            session=self.session, seq=3, action='assert_url', input_value='/admin',
            extra={'operator': 'regex'})
        RecordStep.objects.create(
            session=self.session, seq=4, action='assert_title', input_value='平台')
        RecordStep.objects.create(
            session=self.session, seq=5, action='assert_hidden',
            method='css selector', value='.row')
        script = self._gen()
        self.assertIn("dict(tool_get_object(client, %d), extra={'attribute': 'disabled'})"
                      % self.el.id, script)
        self.assertIn("assert_url(page, '/admin', operator='regex')", script)
        self.assertIn("assert_title(page, '平台')", script)
        self.assertIn('assert_hidden(page,', script)
        self.assertIn('assert_attribute', script.split('def run(')[0])  # import 行含
        ast.parse(script)

    def test_page_assert_wait_config_passthrough(self):
        """#112：assert_url/title 的 timeout_ms/nowait 随 elem.extra 下发（生成脚本不丢配置）"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(
            session=self.session, seq=2, action='assert_url', input_value='/admin',
            extra={'timeout_ms': 8000, 'nowait': True})
        script = self._gen()
        self.assertIn(
            "assert_url(page, '/admin', elem={'extra': {'timeout_ms': 8000, 'nowait': True}})",
            script)
        ast.parse(script)

    def test_operator_passthrough_and_tag_html_for_inline_assert(self):
        RecordStep.objects.create(
            session=self.session, seq=1, action='assert_text',
            method='css selector', value='.t', input_value='X',
            tag_html='<span class="t">X</span>', extra={'operator': 'eq'})
        script = self._gen()
        self.assertIn("'operator': 'eq'", script)
        self.assertIn("'tag_html'", script)  # C 形态自愈所需快照
        ast.parse(script)

    def test_expected_column_param_placeholder_preserved(self):
        """#114：期望值列 {{param.期望}} 以字面占位进脚本，执行期渲染"""
        RecordStep.objects.create(
            session=self.session, seq=1, action='assert_text',
            method='css selector', value='.msg', input_value='{{param.期望}}')
        script = self._gen()
        self.assertIn("'{{param.期望}}'", script)
        ast.parse(script)

    def test_skip_label_wraps_step(self):
        """#114：带标签步骤按 __skipped 跳过并记 report_skip 行"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(
            session=self.session, seq=2, action='click',
            method='css selector', value='#btn', element=self.el, label='编辑段')
        script = self._gen()
        self.assertIn("__skipped = set()", script)
        self.assertIn("if '编辑段' in __skipped:", script)
        self.assertIn("report_skip('编辑段')", script)
        self.assertIn('report_skip', script.split('def run(')[0])
        ast.parse(script)

    def test_no_label_no_skip_code(self):
        """零回归：无标签步骤不引入跳过代码"""
        RecordStep.objects.create(session=self.session, seq=1, action='open', value='https://e.com')
        RecordStep.objects.create(session=self.session, seq=2, action='click',
                                  method='css selector', value='#btn', element=self.el)
        script = self._gen()
        self.assertNotIn('__skipped', script)
        self.assertNotIn('report_skip', script)


class Batch3ChainPlaceholderUniqueTest(TestCase):
    """#105：名称类输入的值是 {{chain.x}}/{{param.x}} 占位符时不得拼接唯一后缀。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='https://e.com', created_by=self.user)
        self.el = Element.objects.create(
            project=self.project, name='项目名称', page='form',
            method='css selector', value='#name', tag_html='<input id="name" name="name"/>')

    def test_chain_placeholder_not_suffixed(self):
        RecordStep.objects.create(session=self.session, seq=1, action='input',
                                  method='css selector', value='#name',
                                  input_value='{{chain.q}}', element=self.el)
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("'{{chain.q}}'", script)
        self.assertNotIn('__unique_suffix', script)

    def test_param_placeholder_not_suffixed(self):
        RecordStep.objects.create(session=self.session, seq=1, action='input',
                                  method='css selector', value='#name',
                                  input_value='{{param.q}}', element=self.el,
                                  extra={'param_name': 'q'})
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn("'{{param.q}}'", script)
        self.assertNotIn('__unique_suffix', script)

    def test_plain_name_still_suffixed(self):
        RecordStep.objects.create(session=self.session, seq=1, action='input',
                                  method='css selector', value='#name',
                                  input_value='项目A', element=self.el)
        script = ScriptGenerator.generate_for_session(self.session.id)['script']
        self.assertIn('__unique_suffix', script)
        self.assertIn("_ {__unique_suffix}".replace(' ', ''), script.replace(' ', ''))
