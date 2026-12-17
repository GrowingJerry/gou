"""提示词构建器单测。"""
from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.ui_auto.models import Element
from apps.core.ai_service.models import AIGenerationTask
from apps.core.ai_service.prompt_builder import (
    MAX_ELEMENT_SAMPLES, PLATFORM_CONTRACT, FEW_SHOT_EXAMPLE,
    _infer_pages, _sample_elements, build_prompt,
)


class PromptBuilderTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.task = AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama',
            input_payload={
                'steps': [
                    {'seq': 1, 'action': 'open', 'value': 'https://example.com/login'},
                    {'seq': 2, 'action': 'input', 'value': '#username', 'input_value': 'test'},
                ]
            },
        )

    def test_build_prompt_contains_contract(self):
        """提示词包含平台契约"""
        prompt = build_prompt(self.task)
        self.assertIn('UITestPlatform', prompt)
        self.assertIn('def run(page, client=None', prompt)
        self.assertIn('tool_get_object', prompt)
        self.assertIn('禁止', prompt)

    def test_build_prompt_contains_steps(self):
        """提示词包含录制步骤 JSON"""
        prompt = build_prompt(self.task)
        self.assertIn('https://example.com/login', prompt)
        self.assertIn('#username', prompt)

    def test_build_prompt_contains_few_shot(self):
        """提示词包含 few-shot 示例"""
        prompt = build_prompt(self.task)
        self.assertIn('【示例】', prompt)
        self.assertIn('find_element(page, tool_get_object(client, 5))', prompt)

    def test_build_prompt_empty_steps_raises(self):
        """steps 为空抛 ValueError"""
        self.task.input_payload = {'steps': []}
        self.task.save()
        with self.assertRaises(ValueError):
            build_prompt(self.task)

    def test_build_prompt_no_elements(self):
        """元素库为空时提示友好信息"""
        prompt = build_prompt(self.task)
        self.assertIn('元素库为空', prompt)

    def test_build_prompt_with_elements(self):
        """元素库采样注入提示词"""
        Element.objects.create(
            project=self.project, name='login_btn', page='login',
            method='css selector', value='#login-btn',
        )
        prompt = build_prompt(self.task)
        self.assertIn('login_btn', prompt)
        self.assertIn('#login-btn', prompt)

    def test_build_prompt_referenced_element_priority(self):
        """步骤引用的元素优先注入"""
        el1 = Element.objects.create(
            project=self.project, name='referenced', page='login',
            method='css selector', value='#a',
        )
        # 创建 40 个其他元素（超过采样上限）
        for i in range(40):
            Element.objects.create(
                project=self.project, name=f'other_{i}', page='other',
                method='css selector', value=f'#{i}',
            )
        self.task.input_payload = {
            'steps': [{'seq': 1, 'action': 'click', 'element_id': el1.id, 'value': '#a'}]
        }
        self.task.save()

        prompt = build_prompt(self.task)
        # 引用元素必须出现
        self.assertIn('referenced', prompt)

    def test_sample_elements_limit(self):
        """采样上限生效"""
        for i in range(MAX_ELEMENT_SAMPLES + 10):
            Element.objects.create(
                project=self.project, name=f'e{i}', page='p',
                method='css selector', value=f'#{i}',
            )
        samples = _sample_elements(self.project, [{'action': 'open'}])
        self.assertLessEqual(len(samples), MAX_ELEMENT_SAMPLES)

    def test_infer_pages(self):
        """页面推断"""
        pages = _infer_pages([
            {'value': 'https://x.com/login'},
            {'value': '#order-submit'},
            {'value': '#random'},
        ])
        self.assertIn('login', pages)
        self.assertIn('order', pages)
        self.assertNotIn('random', pages)


class AssertContractTest(TestCase):
    """US-ASSERT-01 切片C：契约【断言方式】改写为 assert_* 函数族 + 裸 assert 禁项。"""

    def test_contract_assert_functions(self):
        """契约含【断言方式】三种 assert_* 写法"""
        self.assertIn('【断言方式】', PLATFORM_CONTRACT)
        self.assertIn('assert_text(page, <定位>, "期望文本")', PLATFORM_CONTRACT)
        self.assertIn('assert_visible(page, <定位>)', PLATFORM_CONTRACT)
        self.assertIn('assert_count(page, <定位>, 数量)', PLATFORM_CONTRACT)
        # 定位与动作步同形
        self.assertIn('tool_get_object(client, <元素ID>)', PLATFORM_CONTRACT)
        self.assertIn("'elem_index': 0", PLATFORM_CONTRACT)
        # 失败自动截图 + 禁 try/except 包裹
        self.assertIn('断言失败自动截图入报告', PLATFORM_CONTRACT)
        self.assertIn('try/except', PLATFORM_CONTRACT)

    def test_contract_forbids_bare_assert(self):
        """禁止清单含裸 assert 禁项"""
        self.assertIn('严禁使用裸 assert', PLATFORM_CONTRACT)
        self.assertIn('assert_text/assert_visible/assert_count', PLATFORM_CONTRACT)

    def test_contract_no_bare_assert_forms(self):
        """契约不再出现裸断言写法"""
        self.assertNotIn('in page.content()', PLATFORM_CONTRACT)
        self.assertNotIn('assert page.locator(', PLATFORM_CONTRACT)

    def test_few_shot_uses_assert_text(self):
        """few-shot 示例改走 assert_text 且 import 行带出，无裸 assert 写法"""
        self.assertIn('assert_text', FEW_SHOT_EXAMPLE)
        self.assertIn('from tools import find_element, tool_get_object, assert_text',
                      FEW_SHOT_EXAMPLE)
        self.assertIn(
            "assert_text(page, {'method': 'css selector', 'value': '#welcome', "
            "'elem_index': 0}, \"欢迎回来\")",
            FEW_SHOT_EXAMPLE,
        )
        self.assertNotIn('in page.content()', FEW_SHOT_EXAMPLE)
        self.assertNotIn('assert "', FEW_SHOT_EXAMPLE)


class RetryCollapseContractTest(TestCase):
    """US-PIPELINE-02 BR-3/BR-4：契约补折叠指引 + AI 链路入参已是折叠视图。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)

    def test_contract_contains_retry_collapse_guidance(self):
        self.assertIn('重试折叠', PLATFORM_CONTRACT)
        self.assertIn('只保留最后一次 fill 和最后一次 click', PLATFORM_CONTRACT)

    def test_prompt_steps_are_collapsed(self):
        """AI 链路 dict 步骤经 normalize_steps 折叠（双端同一公共服务）"""
        task = AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama',
            input_payload={'steps': [
                {'seq': 1, 'action': 'open', 'value': 'https://x.com/login'},
                {'seq': 2, 'action': 'input', 'method': 'css selector',
                 'value': '#pwd', 'input_value': '***'},
                {'seq': 3, 'action': 'click', 'method': 'css selector', 'value': '#btn'},
                {'seq': 4, 'action': 'input', 'method': 'css selector',
                 'value': '#pwd', 'input_value': '***'},
                {'seq': 5, 'action': 'click', 'method': 'css selector', 'value': '#btn'},
            ]},
        )
        prompt = build_prompt(task)
        # 折叠后提示词只含一次 #pwd fill + 一次 #btn click（JSON 中各出现 1 次）
        self.assertEqual(prompt.count('"#pwd"'), 1)
        self.assertEqual(prompt.count('"#btn"'), 1)
        self.assertIn('"seq": 4', prompt)  # 留最后一次 fill


class IntentToStepsPromptTest(TestCase):
    """US-AI-01：意图 → 步骤提示词构建。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(
            name='P', owner=self.user, environments=['https://dev.example.com'])
        self.task = AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama',
            task_type='intent_to_steps',
            input_payload={'intent': '打开登录页并登录，应看到欢迎文案'},
        )

    def test_prompt_contains_contract(self):
        """提示词包含步骤契约（动作白名单 / 输出格式）"""
        prompt = build_prompt(self.task)
        self.assertIn('动作白名单', prompt)
        self.assertIn('assert_count', prompt)
        self.assertIn('key_press', prompt)
        self.assertIn('target_desc', prompt)
        self.assertIn('confidence', prompt)

    def test_prompt_contains_intent_and_host(self):
        """提示词包含意图原文与起始环境地址（host 缺省回落项目 environments[0]）"""
        prompt = build_prompt(self.task)
        self.assertIn('打开登录页并登录，应看到欢迎文案', prompt)
        self.assertIn('https://dev.example.com', prompt)

    def test_prompt_host_from_payload(self):
        """payload 显式 host 优先于项目环境"""
        self.task.input_payload = {
            'intent': '登录', 'host': 'https://staging.example.com'}
        prompt = build_prompt(self.task)
        self.assertIn('https://staging.example.com', prompt)
        self.assertNotIn('https://dev.example.com', prompt)

    def test_prompt_contains_element_samples(self):
        """元素库样例注入"""
        Element.objects.create(
            project=self.project, name='login_btn', page='login',
            method='css selector', value='#login-btn',
        )
        prompt = build_prompt(self.task)
        self.assertIn('login_btn', prompt)

    def test_prompt_contains_few_shot(self):
        """提示词包含 few-shot 示例"""
        prompt = build_prompt(self.task)
        self.assertIn('【示例】', prompt)

    def test_empty_intent_raises(self):
        """intent 为空抛 ValueError"""
        self.task.input_payload = {'intent': '  '}
        with self.assertRaises(ValueError):
            build_prompt(self.task)

    def test_record_to_script_not_regressed(self):
        """record_to_script 仍走脚本契约（不含步骤契约）"""
        task = AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama',
            input_payload={'steps': [{'seq': 1, 'action': 'open',
                                      'value': 'https://x.com/login'}]},
        )
        prompt = build_prompt(task)
        self.assertIn(PLATFORM_CONTRACT[:30], prompt)
        self.assertNotIn('动作白名单', prompt)
