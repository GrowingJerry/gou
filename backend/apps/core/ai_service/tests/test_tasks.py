"""AI 异步任务单测（mock Provider + mock async_task）。"""
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.ai_service.models import AIGenerationTask, AIProviderConfig
from apps.core.ai_service.providers.base import (
    AIProviderNotAvailable, AIProviderResponseError, AIProviderTimeout,
)
from apps.core.ai_service.tasks import (
    _transition, run_generation_task, submit_generation_task,
)
from apps.core.models import Project

# 可通过 AST 校验的合法脚本（供各用例复用）
VALID_SCRIPT = (
    'def run(page, client=None, run_id=None, case_id=None):\n'
    '    page.goto("https://example.com")\n'
    '    return True\n'
)


class TransitionTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.task = AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama', model_name='qwen3:28b')

    def test_transition_queued_to_running(self):
        """queued → running 正常流转"""
        ok = _transition(self.task, 'running')
        self.assertTrue(ok)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'running')
        self.assertIsNotNone(self.task.started_at)

    def test_transition_terminal_rejected(self):
        """终态拒绝流转（不可逆）"""
        _transition(self.task, 'running')
        _transition(self.task, 'success', output_script='x')
        ok = _transition(self.task, 'failed')
        self.assertFalse(ok)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'success')

    def test_transition_sets_finished_at(self):
        """终态自动设置 finished_at"""
        _transition(self.task, 'running')
        _transition(self.task, 'failed', error='x')
        self.task.refresh_from_db()
        self.assertIsNotNone(self.task.finished_at)


class SubmitGenerationTaskTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)

    @patch('django_q.tasks.async_task')
    def test_submit_creates_task(self, mock_async):
        """提交创建 queued 任务并调用 async_task"""
        task = submit_generation_task(
            project=self.project, user=self.user,
            input_payload={'steps': [{'action': 'click'}]},
        )
        self.assertIsNotNone(task.id)
        self.assertEqual(task.status, 'queued')
        self.assertEqual(task.provider, 'ollama')
        mock_async.assert_called_once()

    @patch('django_q.tasks.async_task')
    def test_submit_snapshots_provider(self, mock_async):
        """提交时快照当前 Provider 和模型名"""
        conf = AIProviderConfig.get_solo()
        conf.current_provider = 'openai_compat'
        conf.model = 'deepseek-chat'
        conf.save()

        task = submit_generation_task(project=self.project, user=self.user, input_payload={})
        self.assertEqual(task.provider, 'openai_compat')
        self.assertEqual(task.model_name, 'deepseek-chat')

        conf.current_provider = 'ollama'
        conf.model = ''
        conf.save()

    @patch('django_q.tasks.async_task')
    def test_submit_explicit_provider(self, mock_async):
        """显式指定 Provider 覆盖默认"""
        task = submit_generation_task(
            project=self.project, user=self.user,
            input_payload={}, provider_name='openai_compat',
        )
        self.assertEqual(task.provider, 'openai_compat')

    @patch('django_q.tasks.async_task')
    def test_submit_enriches_element_id_from_db(self, mock_async):
        """payload element_id 为空 → 按 (session_id, seq) 从 RecordStep 补齐（前端内存快照兜底）"""
        from apps.ui_auto.models import Element, RecordSession, RecordStep
        session = RecordSession.objects.create(
            project=self.project, name='S', status='stopped', created_by=self.user)
        el = Element.objects.create(
            project=self.project, name='用户名', method='css selector', value='#u')
        RecordStep.objects.create(
            session=session, seq=1, action='input', method='css selector', value='#u', element=el)
        RecordStep.objects.create(
            session=session, seq=2, action='click', method='css selector', value='#b')

        task = submit_generation_task(
            project=self.project, user=self.user,
            input_payload={'session_id': session.id, 'steps': [
                {'seq': 1, 'action': 'input', 'element_id': None},
                {'seq': 2, 'action': 'click'},          # DB 无 FK → 不补
                {'seq': 99, 'action': 'click'},          # 无此步骤 → 不补
            ]})
        steps = task.input_payload['steps']
        self.assertEqual(steps[0]['element_id'], el.id)
        self.assertNotIn('element_id', steps[1])
        self.assertNotIn('element_id', steps[2])

    @patch('django_q.tasks.async_task')
    def test_submit_keeps_explicit_element_id(self, mock_async):
        """payload 显式带的 element_id 不被覆盖"""
        from apps.ui_auto.models import Element, RecordSession, RecordStep
        session = RecordSession.objects.create(
            project=self.project, name='S', status='stopped', created_by=self.user)
        el = Element.objects.create(
            project=self.project, name='用户名', method='css selector', value='#u')
        RecordStep.objects.create(
            session=session, seq=1, action='input', method='css selector', value='#u', element=el)

        task = submit_generation_task(
            project=self.project, user=self.user,
            input_payload={'session_id': session.id,
                           'steps': [{'seq': 1, 'action': 'input', 'element_id': 777}]})
        self.assertEqual(task.input_payload['steps'][0]['element_id'], 777)


class RunGenerationTaskTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.task = AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama',
            model_name='qwen3:28b',
            input_payload={'steps': [{'action': 'click', 'value': '#btn'}]},
        )

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_success(self, mock_get_provider):
        """成功执行：Provider → 清洗 → AST 校验 → success"""
        mock_provider = MagicMock()
        mock_provider.generate.return_value = VALID_SCRIPT
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['attempts'], 1)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'success')
        self.assertIn('def run', self.task.output_script)
        self.assertIsNotNone(self.task.finished_at)
        mock_provider.generate.assert_called_once()

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_not_available(self, mock_get_provider):
        """Provider 不可用 → failed"""
        mock_provider = MagicMock()
        mock_provider.generate.side_effect = AIProviderNotAvailable('no ollama')
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'failed')
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'failed')
        self.assertIn('不可用', self.task.error)

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_timeout(self, mock_get_provider):
        """Provider 超时 → timeout"""
        mock_provider = MagicMock()
        mock_provider.generate.side_effect = AIProviderTimeout('timeout')
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'timeout')
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'timeout')

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_response_error(self, mock_get_provider):
        """Provider 响应异常 → failed"""
        mock_provider = MagicMock()
        mock_provider.generate.side_effect = AIProviderResponseError('bad response')
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'failed')
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'failed')

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_unexpected_exception(self, mock_get_provider):
        """未预期异常 → failed（兜底）"""
        mock_provider = MagicMock()
        mock_provider.generate.side_effect = RuntimeError('boom')
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'failed')
        self.task.refresh_from_db()
        self.assertIn('未预期异常', self.task.error)

    def test_run_terminal_task_skipped(self):
        """已是终态的任务不重复执行"""
        _transition(self.task, 'running')
        _transition(self.task, 'success', output_script='done')
        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'success')

    def test_run_nonexistent_task(self):
        """任务不存在返回 not_found"""
        result = run_generation_task(99999)
        self.assertEqual(result['status'], 'not_found')

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_cleans_fence(self, mock_get_provider):
        """模型输出带围栏时自动剥离（合法脚本 → 剥离后写入成功）"""
        mock_provider = MagicMock()
        mock_provider.generate.return_value = f'```python\n{VALID_SCRIPT}```'
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'success')
        self.task.refresh_from_db()
        self.assertNotIn('```', self.task.output_script)
        self.assertIn('def run', self.task.output_script)

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_empty_after_clean(self, mock_get_provider):
        """清洗后为空 → failed（重试 1 次后仍失败）"""
        mock_provider = MagicMock()
        mock_provider.generate.return_value = '```python\n\n```'
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'failed')

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_retry_on_validation_failure(self, mock_get_provider):
        """第 1 次校验失败，第 2 次成功"""
        mock_provider = MagicMock()
        # 第 1 次返回缺 run 函数的脚本（校验失败），第 2 次返回合法脚本
        mock_provider.generate.side_effect = [
            'def wrong():\n    pass\n',
            VALID_SCRIPT,
        ]
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['attempts'], 2)
        self.assertEqual(mock_provider.generate.call_count, 2)

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_fail_after_two_attempts(self, mock_get_provider):
        """2 次都校验失败 → failed"""
        mock_provider = MagicMock()
        mock_provider.generate.return_value = 'import os\ndef run(page):\n    return True\n'
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['reason'], 'validation_failed')
        self.assertEqual(result['attempts'], 2)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'failed')
        self.assertIn('校验失败', self.task.error)

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_retry_hint_appended(self, mock_get_provider):
        """重试时提示词含错误回注"""
        mock_provider = MagicMock()
        mock_provider.generate.side_effect = [
            'def wrong():\n    pass\n',
            VALID_SCRIPT,
        ]
        mock_get_provider.return_value = mock_provider

        run_generation_task(self.task.id)
        # 第 2 次调用的 prompt 应含错误提示
        second_call_prompt = mock_provider.generate.call_args_list[1][0][0]
        self.assertIn('未通过校验', second_call_prompt)


VALID_STEPS_JSON = (
    '{"steps": ['
    '{"action": "open", "value": "https://example.com/login", "target_desc": "登录页"},'
    '{"action": "click", "value": "登录", "target_desc": "登录按钮"}'
    '], "confidence": 0.8, "notes": ""}'
)


class SubmitConcurrencyLimitTest(TestCase):
    """US-AI-01：同用户同类型任务并发上限（queued + running >= 3 拒绝）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)

    @patch('django_q.tasks.async_task')
    def test_limit_reached_raises(self, mock_async):
        """已有 3 个排队任务，第 4 个抛 ConcurrencyLimitError"""
        from apps.core.ai_service.tasks import ConcurrencyLimitError
        for _ in range(3):
            submit_generation_task(
                project=self.project, user=self.user,
                input_payload={'intent': '登录'}, task_type='intent_to_steps')
        with self.assertRaises(ConcurrencyLimitError):
            submit_generation_task(
                project=self.project, user=self.user,
                input_payload={'intent': '下单'}, task_type='intent_to_steps')
        self.assertEqual(mock_async.call_count, 3)

    @patch('django_q.tasks.async_task')
    def test_different_type_not_limited(self, mock_async):
        """并发上限按 task_type 隔离"""
        for _ in range(3):
            submit_generation_task(
                project=self.project, user=self.user,
                input_payload={'intent': '登录'}, task_type='intent_to_steps')
        task = submit_generation_task(
            project=self.project, user=self.user,
            input_payload={'steps': [{'action': 'click'}]}, task_type='record_to_script')
        self.assertIsNotNone(task.id)

    @patch('django_q.tasks.async_task')
    def test_different_user_not_limited(self, mock_async):
        """并发上限按 user 隔离"""
        for _ in range(3):
            submit_generation_task(
                project=self.project, user=self.user,
                input_payload={'intent': '登录'}, task_type='intent_to_steps')
        task = submit_generation_task(
            project=self.project, user=self.other,
            input_payload={'intent': '登录'}, task_type='intent_to_steps')
        self.assertIsNotNone(task.id)

    @patch('django_q.tasks.async_task')
    def test_terminal_status_not_counted(self, mock_async):
        """终态任务不占并发额度"""
        for i in range(3):
            AIGenerationTask.objects.create(
                project=self.project, user=self.user, provider='ollama',
                task_type='intent_to_steps',
                status=('success', 'failed', 'timeout')[i])
        task = submit_generation_task(
            project=self.project, user=self.user,
            input_payload={'intent': '登录'}, task_type='intent_to_steps')
        self.assertIsNotNone(task.id)


class RunIntentToStepsTaskTest(TestCase):
    """US-AI-01：intent_to_steps 任务执行（JSON 校验 + output_json 写回）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.task = AIGenerationTask.objects.create(
            project=self.project, user=self.user, provider='ollama',
            model_name='qwen3:28b', task_type='intent_to_steps',
            input_payload={'intent': '打开登录页并点击登录'},
        )

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_success_writes_output_json(self, mock_get_provider):
        """合法 JSON → success + output_json 写好，output_script 保持空"""
        mock_provider = MagicMock()
        mock_provider.generate.return_value = VALID_STEPS_JSON
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'success')
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'success')
        self.assertEqual(len(self.task.output_json['steps']), 2)
        self.assertEqual(self.task.output_json['confidence'], 0.8)
        self.assertEqual(self.task.output_script, '')

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_invalid_json_retry_then_failed(self, mock_get_provider):
        """非法 JSON → 重试 1 次（错误回注）后 failed"""
        mock_provider = MagicMock()
        mock_provider.generate.return_value = '这不是 JSON'
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['attempts'], 2)
        self.assertEqual(mock_provider.generate.call_count, 2)
        # 第 2 次调用的 prompt 含 JSON 重试提示
        second_prompt = mock_provider.generate.call_args_list[1][0][0]
        self.assertIn('重新只输出 JSON', second_prompt)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'failed')
        self.assertIn('校验失败', self.task.error)

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_retry_recovers(self, mock_get_provider):
        """第 1 次非法 JSON，第 2 次合法 → success"""
        mock_provider = MagicMock()
        mock_provider.generate.side_effect = ['bad', VALID_STEPS_JSON]
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['attempts'], 2)

    @patch('apps.core.ai_service.tasks._get_provider_for_task')
    def test_run_all_invalid_steps_failed(self, mock_get_provider):
        """步骤全部不合规（无有效步骤）→ failed"""
        mock_provider = MagicMock()
        mock_provider.generate.return_value = '{"steps": [{"action": "drag"}]}'
        mock_get_provider.return_value = mock_provider

        result = run_generation_task(self.task.id)
        self.assertEqual(result['status'], 'failed')
        self.task.refresh_from_db()
        self.assertIn('无有效步骤', self.task.error)
