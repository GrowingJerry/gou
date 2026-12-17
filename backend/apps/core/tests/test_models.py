from datetime import timedelta

from django.contrib.auth.models import User
from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

from apps.core.models import ApiToken, Project


class ProjectModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')

    def test_create_project(self):
        """测试创建项目"""
        project = Project.objects.create(
            name='Test Project',
            owner=self.user,
            created_by=self.user
        )
        self.assertEqual(project.name, 'Test Project')
        self.assertEqual(project.owner, self.user)
        self.assertEqual(project.environments, [])

    def test_project_unique_together(self):
        """测试同一 owner 下项目名唯一约束"""
        Project.objects.create(name='Unique Project', owner=self.user, created_by=self.user)
        with self.assertRaises(IntegrityError):
            Project.objects.create(name='Unique Project', owner=self.user, created_by=self.user)


class ApiTokenModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(
            name='Test Project',
            owner=self.user,
            created_by=self.user
        )

    def test_api_token_hash_storage(self):
        """测试 Token 存储的是 SHA-256 哈希（不存明文）"""
        token = ApiToken.objects.create(
            token_hash='e5e9fa1ba31ecd1ae84f75caaa474f3a663f05f4c4f7e2c6f2a9c4d7e6c8f9a0',  # 64位十六进制
            project=self.project,
            subsystem='ui',
            created_by=self.user
        )
        self.assertEqual(len(token.token_hash), 64)  # SHA-256 是 64 位十六进制
        self.assertTrue(token.is_active)
        self.assertIsNotNone(token.expired_at)

    def test_api_token_default_expiry(self):
        """测试 Token 默认 90 天后过期"""
        token = ApiToken.objects.create(
            token_hash='a' * 64,
            project=self.project,
            subsystem='ui',
            created_by=self.user
        )
        now = timezone.now()
        self.assertGreaterEqual(token.expired_at, now + timedelta(days=89))
        self.assertLessEqual(token.expired_at, now + timedelta(days=91))

    def test_api_token_project_cascade(self):
        """测试项目删除时 Token 级联删除（含建项目时自动签发的 1 枚）"""
        self.assertEqual(ApiToken.objects.count(), 1)  # 自动签发
        ApiToken.objects.create(
            token_hash='b' * 64,
            project=self.project,
            subsystem='ui',
            created_by=self.user
        )
        self.assertEqual(ApiToken.objects.count(), 2)
        self.project.delete()
        self.assertEqual(ApiToken.objects.count(), 0)
