"""US-REUSE-02 数据驱动参数化——客户端数据表端点测试（Token 通道）。

覆盖：GET /api/v1/ui/client/cases/<id>/data-sheet/ 的 200 返回（有表/空表 []）、
未携带 Token 401、跨项目 Token 403、用例不存在 404。
执行端多组循环与 _render_params 见 client_runtime/public/tests/test_reuse02_executor.py。
"""
import hashlib

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project
from apps.ui_auto.models import TestCase as UiTestCase


class CaseDataSheetAPITest(TestCase):
    """客户端拉取用例数据表（US-REUSE-02：{{param.名}} 逐组渲染来源）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.case = UiTestCase.objects.create(
            project=self.project, name='Login Test', created_by=self.user,
            data_sheet=[{'账号': 'admin', '密码': 'a1'}, {'账号': 'guest', '密码': 'b2'}],
        )
        self.raw_token = 'test-token-123'
        token_hash = hashlib.sha256(self.raw_token.encode()).hexdigest()
        self.api_token = ApiToken.objects.create(
            token_hash=token_hash, project=self.project, subsystem='ui',
            is_active=True, expired_at=timezone.now() + timezone.timedelta(days=90),
        )
        self.client = APIClient()
        self.client.defaults['HTTP_X_CLIENT_TOKEN'] = self.raw_token
        self.url = f'/api/v1/ui/client/cases/{self.case.id}/data-sheet/'

    def test_get_data_sheet_success(self):
        """正常拉取：200 返回 data_sheet 行（按入库顺序原样下发）"""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['code'], 0)
        self.assertEqual(response.data['data']['data_sheet'],
                         [{'账号': 'admin', '密码': 'a1'}, {'账号': 'guest', '密码': 'b2'}])

    def test_get_data_sheet_empty_returns_empty_list(self):
        """未配置数据表 → 200 返回空 list（执行端走单跑路径）"""
        self.case.data_sheet = []
        self.case.save(update_fields=['data_sheet'])
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['data_sheet'], [])

    def test_get_data_sheet_no_token(self):
        """未提供 Token → 401"""
        client = APIClient()  # 无 Token 头
        response = client.get(self.url)
        self.assertEqual(response.status_code, 401)

    def test_get_data_sheet_wrong_project(self):
        """Token 与用例项目不匹配 → 403"""
        other_project = Project.objects.create(name='Other', owner=self.user)
        other_token = 'other-token'
        token_hash = hashlib.sha256(other_token.encode()).hexdigest()
        ApiToken.objects.create(
            token_hash=token_hash, project=other_project, subsystem='ui',
            is_active=True, expired_at=timezone.now() + timezone.timedelta(days=90),
        )
        client = APIClient()
        client.defaults['HTTP_X_CLIENT_TOKEN'] = other_token
        response = client.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertIn('无权访问此用例', response.data['message'])

    def test_get_data_sheet_case_not_found(self):
        """用例不存在 → 404"""
        response = self.client.get('/api/v1/ui/client/cases/99999/data-sheet/')
        self.assertEqual(response.status_code, 404)
        self.assertIn('用例不存在', response.data['message'])
