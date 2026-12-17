"""US-AI-01 AI 步骤草稿「确认转正」端点测试。

覆盖：正常转正（元素库精确匹配回填 / seq 连续 / extra.target_desc 溯源 / 管线生成可解析）、
幂等 409、非 success 400、task_type 不符 400、跨项目 404（不泄露存在性）、非成员 403、
请求体 steps 覆盖、非法 action 丢弃+警告、空 steps 400、css=/xpath= 前缀剥离、
wait/sleep 与 script_generator 消费字段对齐（秒数存 value）。
"""
import ast

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.ai_service.models import AIGenerationTask
from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.services.script_generator import ScriptGenerator

DEFAULT_PAYLOAD = {
    'intent': '打开登录页输入账号密码登录并断言欢迎语',
    'host': 'https://example.com',
    'name': '登录流程',
}
DEFAULT_OUTPUT = {
    'steps': [
        {'action': 'open', 'value': 'https://example.com/login', 'target_desc': '打开登录页'},
        {'action': 'input', 'value': '用户名', 'input_value': 'admin', 'target_desc': '输入用户名'},
        {'action': 'click', 'value': '登录', 'target_desc': '点击登录按钮'},
        {'action': 'key_press', 'value': 'Enter', 'target_desc': '回车提交'},
        {'action': 'sleep', 'input_value': '2', 'target_desc': '固定等待 2 秒'},
        {'action': 'assert_text', 'value': '欢迎', 'input_value': '欢迎，admin',
         'target_desc': '断言欢迎语'},
    ],
    'confidence': 0.9,
    'notes': '',
    'warnings': [],
}


class AIStepTaskConfirmTest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.other_project = Project.objects.create(name='Other Project', owner=self.other)
        self.client.force_authenticate(user=self.user)

    def _make_task(self, project=None, task_status='success', task_type='intent_to_steps',
                   output_json=None, payload=None):
        return AIGenerationTask.objects.create(
            project=project or self.project, user=self.user, task_type=task_type,
            provider='ollama', status=task_status,
            input_payload=dict(payload if payload is not None else DEFAULT_PAYLOAD),
            output_json=dict(output_json if output_json is not None else DEFAULT_OUTPUT),
        )

    def _url(self, project_id, task_id):
        return f'/api/v1/ui/projects/{project_id}/ai-step-tasks/{task_id}/confirm/'

    def test_confirm_success_with_element_match(self):
        """正常转正：会话/步骤落库 + seq 连续 + extra.target_desc + 元素精确命中回填"""
        element = Element.objects.create(
            project=self.project, name='登录按钮', method='text', value='登录',
            created_by=self.user)
        task = self._make_task()
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        self.assertEqual(data['session_name'], '登录流程')
        self.assertEqual(data['step_count'], 6)
        self.assertEqual(data['matched'], 1)  # click 登录 精确命中元素库
        # unmatched 口径（审核修复）：仅统计有定位语义的步骤（input/click/assert_text=3），
        # open/key_press/sleep 无定位不计入——3-1=2
        self.assertEqual(data['unmatched'], 2)
        self.assertEqual(data['warnings'], [])

        session = RecordSession.objects.get(id=data['session_id'])
        self.assertEqual(session.project_id, self.project.id)
        self.assertEqual(session.status, 'stopped')
        self.assertEqual(session.mode, 'manual')  # 不走 AI 录制链
        self.assertEqual(session.host, 'https://example.com')
        self.assertEqual(session.auth_mode, 'anonymous')
        self.assertEqual(session.created_by_id, self.user.id)

        steps = list(session.steps.all().order_by('seq'))
        self.assertEqual([s.seq for s in steps], [1, 2, 3, 4, 5, 6])  # seq 从 1 连续
        open_step, input_step, click_step, key_step, sleep_step, assert_step = steps
        self.assertEqual((open_step.action, open_step.value),
                         ('open', 'https://example.com/login'))
        self.assertEqual((input_step.method, input_step.value, input_step.input_value),
                         ('placeholder', '用户名', 'admin'))
        self.assertEqual([item['method'] for item in input_step.locators],
                         ['label', 'name', 'id'])
        # 元素库精确匹配自动回填 element FK
        self.assertEqual(click_step.element_id, element.id)
        self.assertEqual((click_step.method, click_step.value), ('text', '登录'))
        # key_press 对齐录制链口径：键名存 extra.key，value 空=无焦点
        self.assertEqual((key_step.method, key_step.value), ('', ''))
        self.assertEqual(key_step.extra['key'], 'Enter')
        # sleep 对齐 script_generator 消费口径：秒数存 value（input_value 镜像）
        self.assertEqual((sleep_step.value, sleep_step.input_value), ('2.0', '2.0'))
        self.assertEqual(assert_step.input_value, '欢迎，admin')
        # target_desc 存 extra 溯源
        self.assertEqual(click_step.extra['target_desc'], '点击登录按钮')

        # 任务写回转正凭据
        task.refresh_from_db()
        self.assertEqual(task.output_json['confirmed_session_id'], session.id)
        self.assertTrue(task.output_json['confirmed_at'])

        # 走既有管线：生成脚本语法可解析（含命中元素库的自愈写法）
        result = ScriptGenerator.generate_for_session(session.id)
        ast.parse(result['script'])
        self.assertIn(f'healed_click(page, client, {element.id}', result['script'])
        self.assertIn("press_key(page, 'Enter', 'Enter', focus=None)", result['script'])
        self.assertIn('time.sleep(2.0)', result['script'])
        self.assertIn("'method': 'placeholder'", result['script'])
        self.assertIn("'method': 'label'", result['script'])

    def test_input_binds_unique_real_element_attribute(self):
        element = Element.objects.create(
            project=self.project, name='用户名输入框', method='css selector',
            value='#login-user', tag_html='<input id="login-user" placeholder="用户名">',
            created_by=self.user)
        output = {'steps': [
            {'action': 'input', 'value': '用户名', 'input_value': 'admin'},
        ]}
        task = self._make_task(output_json=output)
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['matched'], 1)
        step = RecordStep.objects.get(session_id=response.data['data']['session_id'])
        self.assertEqual(step.element_id, element.id)
        self.assertEqual((step.method, step.value), ('css selector', '#login-user'))
        result = ScriptGenerator.generate_for_session(step.session_id)
        self.assertIn(f'healed_fill(page, client, {element.id}', result['script'])

    def test_input_does_not_bind_ambiguous_real_attributes(self):
        for suffix in ('one', 'two'):
            Element.objects.create(
                project=self.project, name=f'用户名输入框-{suffix}', method='css selector',
                value=f'#user-{suffix}',
                tag_html=f'<input id="user-{suffix}" placeholder="用户名">',
                created_by=self.user)
        output = {'steps': [
            {'action': 'input', 'value': '用户名', 'input_value': 'admin'},
        ]}
        task = self._make_task(output_json=output)
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['matched'], 0)
        step = RecordStep.objects.get(session_id=response.data['data']['session_id'])
        self.assertIsNone(step.element_id)
        self.assertEqual((step.method, step.value), ('placeholder', '用户名'))
        self.assertEqual([item['method'] for item in step.locators],
                         ['label', 'name', 'id'])

    def test_confirm_idempotent_409(self):
        """幂等：第二次 confirm 返回 409 + 已有 session_id，不重复建会话"""
        task = self._make_task()
        first = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(first.status_code, 201)
        session_id = first.data['data']['session_id']

        second = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.data['code'], 409)
        self.assertEqual(second.data['data']['session_id'], session_id)
        self.assertIn('已转正', second.data['message'])
        self.assertEqual(RecordSession.objects.count(), 1)

    def test_non_success_task_400(self):
        """非 success 状态任务返回 400（任务未完成或已失败）"""
        for s in ('queued', 'running', 'failed', 'timeout'):
            task = self._make_task(task_status=s)
            response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
            self.assertEqual(response.status_code, 400, f'status={s}')
            self.assertIn('任务未完成或已失败', response.data['message'])
            self.assertEqual(RecordSession.objects.count(), 0)

    def test_wrong_task_type_400(self):
        """task_type=record_to_script 不支持转正"""
        task = self._make_task(task_type='record_to_script')
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('intent_to_steps', response.data['message'])

    def test_task_not_found_404(self):
        """任务不存在返回 404"""
        response = self.client.post(self._url(self.project.id, 99999), {}, format='json')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['code'], 404)

    def test_task_of_other_project_404(self):
        """任务属别的项目返回 404（不泄露存在性）"""
        task = self._make_task(project=self.other_project)
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['code'], 404)
        self.assertEqual(RecordSession.objects.count(), 0)

    def test_non_member_403(self):
        """非项目成员返回 403"""
        task = self._make_task()
        self.client.force_authenticate(user=self.other)
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_body_steps_override(self):
        """请求体 steps 传入则以审阅编辑后版本为准；name/host 同步覆盖"""
        task = self._make_task()
        response = self.client.post(self._url(self.project.id, task.id), {
            'name': '审阅后的流程', 'host': 'https://staging.example.com',
            'steps': [
                {'action': 'open', 'value': 'https://staging.example.com/', 'target_desc': '打开首页'},
                {'action': 'click', 'value': 'css=#submit', 'target_desc': '提交'},
                {'action': 'click', 'value': 'xpath=//button[1]', 'target_desc': '第一个按钮'},
            ],
        }, format='json')
        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        self.assertEqual(data['step_count'], 3)  # 产出 6 步被请求体覆盖
        session = RecordSession.objects.get(id=data['session_id'])
        self.assertEqual(session.name, '审阅后的流程')
        self.assertEqual(session.host, 'https://staging.example.com')
        steps = list(session.steps.all().order_by('seq'))
        # css=/xpath= 前缀剥离为对应方法（容错）
        self.assertEqual((steps[1].method, steps[1].value), ('css selector', '#submit'))
        self.assertEqual((steps[2].method, steps[2].value), ('xpath', '//button[1]'))

    def test_invalid_action_dropped_with_warning(self):
        """非法 action 丢弃并入 warnings，剩余步骤 seq 保持连续"""
        output = dict(DEFAULT_OUTPUT)
        output['steps'] = [
            {'action': 'open', 'value': 'https://example.com', 'target_desc': '打开'},
            {'action': 'hover', 'value': '菜单', 'target_desc': '悬停（非法动作）'},
            'not-a-dict',
            {'action': 'click', 'value': '确定', 'target_desc': '确定'},
        ]
        task = self._make_task(output_json=output)
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        self.assertEqual(data['step_count'], 2)
        self.assertEqual(len(data['warnings']), 2)  # hover + 非 dict 各一条
        steps = list(RecordSession.objects.get(id=data['session_id']).steps.all().order_by('seq'))
        self.assertEqual([s.seq for s in steps], [1, 2])
        self.assertEqual([s.action for s in steps], ['open', 'click'])

    def test_empty_steps_400(self):
        """草稿产出 steps 为空数组 / 请求体 steps 空数组均 400"""
        task = self._make_task(output_json={'steps': [], 'confidence': 0.5})
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('步骤为空', response.data['message'])

        task2 = self._make_task()
        response2 = self.client.post(
            self._url(self.project.id, task2.id), {'steps': []}, format='json')
        self.assertEqual(response2.status_code, 400)
        self.assertIn('非空数组', response2.data['message'])
        self.assertEqual(RecordSession.objects.count(), 0)

    def test_all_steps_invalid_400(self):
        """全部步骤被丢弃时按空 steps 400（附 warnings），不落会话"""
        task = self._make_task(output_json={'steps': [{'action': 'hover', 'value': 'x'}]})
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.data['data']['warnings'])
        self.assertEqual(RecordSession.objects.count(), 0)

    def test_wait_mapping_pipeline_aligned(self):
        """wait：数值秒数存 value（wait_for_timeout 口径）；等待文本降级为默认 1 秒
        + extra.wait_text 溯源 + 警告（既有管线不支持按文本等待）"""
        output = dict(DEFAULT_OUTPUT)
        output['steps'] = [
            {'action': 'open', 'value': 'https://example.com', 'target_desc': '打开'},
            {'action': 'wait', 'value': '1.5', 'target_desc': '等 1.5 秒'},
            {'action': 'wait', 'value': '加载完成', 'target_desc': '等加载完成文案'},
        ]
        task = self._make_task(output_json=output)
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.data['data']['warnings']), 1)
        steps = list(RecordSession.objects.get(
            id=response.data['data']['session_id']).steps.all().order_by('seq'))
        self.assertEqual(steps[1].value, '1.5')
        self.assertEqual(steps[2].value, '')  # 管线缺省 1 秒
        self.assertEqual(steps[2].extra['wait_text'], '加载完成')
        result = ScriptGenerator.generate_for_session(steps[0].session_id)
        ast.parse(result['script'])
        self.assertIn('page.wait_for_timeout(1500)', result['script'])
        self.assertIn('page.wait_for_timeout(1000)', result['script'])

    def test_wait_seconds_in_input_value_honored(self):
        """复核残留：wait 秒数写 input_value（契约双写位之一）也应生效，
        不得静默吞成默认 1 秒"""
        output = dict(DEFAULT_OUTPUT)
        output['steps'] = [
            {'action': 'open', 'value': 'https://example.com'},
            {'action': 'wait', 'input_value': '3'},  # 秒数在 input_value
        ]
        task = self._make_task(output_json=output)
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 201)
        steps = list(RecordSession.objects.get(
            id=response.data['data']['session_id']).steps.all().order_by('seq'))
        self.assertEqual(steps[1].value, '3.0')  # 3 秒不再被吞成 1 秒
        self.assertEqual(response.data['data']['warnings'], [])

    def test_name_fallback_to_intent_prefix(self):
        """name 缺省回退：payload.name 缺省时取意图前 20 字"""
        payload = {'intent': '这是一个相当长的测试意图描述文字超过二十个字', 'host': 'https://e.com'}
        task = self._make_task(payload=payload)
        response = self.client.post(self._url(self.project.id, task.id), {}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['session_name'], payload['intent'][:20])
