from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.ai_service.models import AIGenerationTask, AIProviderConfig
from apps.core.ai_service.providers import (
    _REGISTRY, get_current, get_provider_class, list_providers, register,
)
from apps.core.models import Project


class AIProviderConfigTest(TestCase):
    def test_get_solo_creates_default(self):
        """get_solo 首次调用创建默认配置"""
        AIProviderConfig.objects.all().delete()
        conf = AIProviderConfig.get_solo()
        self.assertEqual(conf.current_provider, 'ollama')
        self.assertEqual(AIProviderConfig.objects.count(), 1)

    def test_get_solo_returns_existing(self):
        """get_solo 已存在时返回同一行"""
        AIProviderConfig.objects.all().delete()
        c1 = AIProviderConfig.get_solo()
        c2 = AIProviderConfig.get_solo()
        self.assertEqual(c1.id, c2.id)

    def test_save_forces_single_row(self):
        """保存时强制单行（pk 固定为 1）"""
        conf = AIProviderConfig.get_solo()
        conf.current_provider = 'openai_compat'
        conf.save()
        self.assertEqual(AIProviderConfig.objects.count(), 1)
        self.assertEqual(AIProviderConfig.objects.first().current_provider, 'openai_compat')


class AIGenerationTaskTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='AI Test', owner=self.user)

    def test_create_task_default_status(self):
        """创建任务默认 queued"""
        task = AIGenerationTask.objects.create(
            project=self.project, user=self.user,
            provider='ollama', model_name='qwen2.5-coder:7b',
        )
        self.assertEqual(task.status, 'queued')
        self.assertEqual(task.task_type, 'record_to_script')
        self.assertEqual(task.input_payload, {})
        self.assertEqual(task.output_script, '')
        self.assertIsNotNone(task.created_at)

    def test_task_project_cascade(self):
        """删除项目时任务级联删除（红线 R2）"""
        AIGenerationTask.objects.create(project=self.project, user=self.user, provider='ollama')
        self.assertEqual(AIGenerationTask.objects.count(), 1)
        self.project.delete()
        self.assertEqual(AIGenerationTask.objects.count(), 0)

    def test_task_user_set_null(self):
        """删除用户时任务保留（user 置 NULL；项目须归属其他用户，避免 owner 级联连带）"""
        other_owner = User.objects.create_user(username='owner2', password='12345')
        project2 = Project.objects.create(name='P2', owner=other_owner)
        task_user = User.objects.create_user(username='taskuser', password='12345')
        task = AIGenerationTask.objects.create(
            project=project2, user=task_user, provider='ollama')
        task_user.delete()
        task.refresh_from_db()
        self.assertIsNone(task.user)
        self.assertEqual(AIGenerationTask.objects.count(), 1)


class ProviderRegistryTest(TestCase):
    def test_builtin_providers_registered(self):
        """内置 Provider 已注册"""
        self.assertIn('ollama', _REGISTRY)
        self.assertIn('openai_compat', _REGISTRY)

    def test_list_providers_structure(self):
        """list_providers 返回结构正确"""
        result = list_providers()
        self.assertIsInstance(result, list)
        names = [p['name'] for p in result]
        self.assertIn('ollama', names)
        self.assertIn('openai_compat', names)
        for p in result:
            self.assertIn('name', p)
            self.assertIn('available', p)
            self.assertIn('reason', p)

    def test_get_provider_class_unknown(self):
        """未知 Provider 抛 KeyError"""
        with self.assertRaises(KeyError):
            get_provider_class('nonexistent_provider')

    def test_register_duplicate_raises(self):
        """重复注册抛 ValueError"""
        with self.assertRaises(ValueError):
            register('ollama', object)

    def test_get_current_returns_instance(self):
        """get_current 返回 Provider 实例（配置快照生效）"""
        AIProviderConfig.objects.all().delete()
        conf = AIProviderConfig.get_solo()
        conf.current_provider = 'ollama'
        conf.model = 'qwen2.5-coder:7b'
        conf.save()
        provider = get_current()
        self.assertEqual(provider.name, 'ollama')
        self.assertEqual(provider.model, 'qwen2.5-coder:7b')
