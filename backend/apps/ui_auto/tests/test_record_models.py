from django.contrib.auth.models import User
from django.db import IntegrityError
from django.test import TestCase, TransactionTestCase

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, RecordStep


class RecordSessionModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user, created_by=self.user)

    def test_session_defaults(self):
        """创建 RecordSession：status 默认 recording，session_type 默认 web，公共字段非空"""
        session = RecordSession.objects.create(
            project=self.project, name='登录录制', host='https://example.com'
        )
        self.assertEqual(session.status, 'recording')
        self.assertEqual(session.session_type, 'web')
        self.assertIsNotNone(session.created_at)
        self.assertIsNotNone(session.updated_at)

    def test_step_links_session(self):
        """创建 RecordStep 并关联 Session：反向 steps 可取，按 seq 排序"""
        session = RecordSession.objects.create(project=self.project, name='登录录制')
        RecordStep.objects.create(session=session, seq=2, action='input', method='id',
                                  value='username', input_value='admin')
        RecordStep.objects.create(session=session, seq=1, action='open', value='https://example.com')
        self.assertEqual(session.steps.count(), 2)
        self.assertEqual([s.seq for s in session.steps.all()], [1, 2])  # ordering=['seq']

    def test_cascade_delete_steps(self):
        """删除 Session 时级联删除 Steps"""
        session = RecordSession.objects.create(project=self.project, name='登录录制')
        for i in range(1, 4):
            RecordStep.objects.create(session=session, seq=i, action='click', method='id', value=f'btn{i}')
        session_id = session.id
        session.delete()
        self.assertEqual(RecordStep.objects.filter(session_id=session_id).count(), 0)

    def test_project_cascade(self):
        """删除 Project 级联删除 RecordSession（红线 R2 级联语义）"""
        session = RecordSession.objects.create(project=self.project, name='登录录制')
        session_id = session.id
        self.project.delete()
        self.assertEqual(RecordSession.objects.filter(id=session_id).count(), 0)


class RecordStepUniqueTest(TransactionTestCase):
    """唯一约束验证（IntegrityError 会回滚事务，需 TransactionTestCase）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user, created_by=self.user)

    def test_unique_seq_per_session(self):
        """同一 Session 下 seq 唯一；不同 Session 同 seq 可共存"""
        s1 = RecordSession.objects.create(project=self.project, name='录制A')
        s2 = RecordSession.objects.create(project=self.project, name='录制B')
        RecordStep.objects.create(session=s1, seq=1, action='click', method='id', value='btn')
        with self.assertRaises(IntegrityError):
            RecordStep.objects.create(session=s1, seq=1, action='input', method='id', value='x')
        # 不同 session 相同 seq 不冲突
        step = RecordStep.objects.create(session=s2, seq=1, action='click', method='id', value='btn')
        self.assertIsNotNone(step.id)
