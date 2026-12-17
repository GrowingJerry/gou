import shutil
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Element, TestCase as UiTestCase, TestReport


class CaseAPITest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user, created_by=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='Login Test', created_by=self.user)
        self.url_list = f'/api/v1/ui/projects/{self.project.id}/cases/'
        self.url_detail = f'/api/v1/ui/cases/{self.case.id}/'

    def test_unauthenticated_access(self):
        """未登录访问返回 403（DRF SessionAuth 惯例，P1.4 已确认口径）"""
        response = self.client.get(self.url_list)
        self.assertEqual(response.status_code, 403)

    def test_list_cases(self):
        """获取用例列表（分页 + 搜索）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url_list)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['total'], 1)
        # 搜索过滤
        resp_miss = self.client.get(self.url_list, {'keyword': '不存在'})
        self.assertEqual(resp_miss.data['data']['total'], 0)
        resp_hit = self.client.get(self.url_list, {'keyword': 'Login'})
        self.assertEqual(resp_hit.data['data']['total'], 1)

    def test_create_case(self):
        """创建用例（验证字段真正落库）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url_list, {
            'name': 'New Case', 'retry_counts': 3,
            'join_concurrency': True, 'join_monitor': True,
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(UiTestCase.objects.count(), 2)
        new_case = UiTestCase.objects.get(id=response.data['data']['id'])
        self.assertEqual(new_case.name, 'New Case')
        self.assertEqual(new_case.retry_counts, 3)
        self.assertTrue(new_case.join_concurrency)

    def test_update_case(self):
        """更新用例"""
        self.client.force_authenticate(user=self.user)
        response = self.client.patch(self.url_detail, {'name': 'Updated Name'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.name, 'Updated Name')

    def test_list_cases_includes_last_run(self):
        """列表注解最近一次执行（BUG-017：执行状态列持久化，刷新页面不丢）"""
        self.client.force_authenticate(user=self.user)
        TestReport.objects.create(project=self.project, case=self.case,
                                  host='https://x.com', status='success')
        latest = TestReport.objects.create(project=self.project, case=self.case,
                                           host='https://x.com', status='failed',
                                           finished_at=timezone.now())
        response = self.client.get(self.url_list)
        row = response.data['data']['results'][0]
        self.assertEqual(row['last_run_status'], 'failed')
        self.assertEqual(row['last_run_id'], latest.id)
        self.assertIsNotNone(row['last_run_at'])
        # 从未执行的用例 → 三字段 null
        other = UiTestCase.objects.create(project=self.project, name='No Run', created_by=self.user)
        rows = {r['id']: r for r in self.client.get(self.url_list).data['data']['results']}
        self.assertIsNone(rows[other.id]['last_run_status'])
        self.assertIsNone(rows[other.id]['last_run_id'])
        self.assertIsNone(rows[other.id]['last_run_at'])

    def test_delete_case(self):
        """删除用例"""
        self.client.force_authenticate(user=self.user)
        response = self.client.delete(self.url_detail)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(UiTestCase.objects.count(), 0)

    def test_non_member_access(self):
        """非项目成员无权访问"""
        other_user = User.objects.create_user(username='other', password='12345')
        self.client.force_authenticate(user=other_user)
        response = self.client.get(self.url_list)
        self.assertEqual(response.status_code, 403)

    def test_case_not_found(self):
        """用例不存在返回 404"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get('/api/v1/ui/cases/99999/')
        self.assertEqual(response.status_code, 404)

    def test_empty_list(self):
        """空列表：项目下零用例时返回 results=[]、total=0"""
        empty_project = Project.objects.create(name='Empty', owner=self.user, created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f'/api/v1/ui/projects/{empty_project.id}/cases/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['results'], [])
        self.assertEqual(response.data['data']['total'], 0)

    def test_invalid_page_params(self):
        """非法分页参数不报错（回退默认值，不抛 500）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url_list, {'page': 'abc', 'page_size': 'xyz'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['total'], 1)


class ScriptUploadTest(TestCase):
    """脚本上传接口（P4-C）。注意：会上传真实文件到磁盘，tearDown 负责清理。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user, created_by=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='Login Test', created_by=self.user)
        self.url = f'/api/v1/ui/cases/{self.case.id}/script/'
        self.project_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}'

    def tearDown(self):
        if self.project_dir.exists():
            shutil.rmtree(self.project_dir)

    def test_upload_py_file(self):
        """上传 .py 文件成功，script_name 落库，文件落盘"""
        self.client.force_authenticate(user=self.user)
        file = SimpleUploadedFile('test.py', b'print("hello")', content_type='text/x-python')
        response = self.client.post(self.url, {'file': file}, format='multipart')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['code'], 0)
        self.case.refresh_from_db()
        self.assertEqual(self.case.script_name, 'test.py')
        self.assertTrue((self.project_dir / 'cases' / 'test.py').exists())

    def test_upload_xlsx_file(self):
        """上传 .xlsx 文件成功"""
        self.client.force_authenticate(user=self.user)
        file = SimpleUploadedFile(
            'test.xlsx', b'PK\x03\x04 fake',
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response = self.client.post(self.url, {'file': file}, format='multipart')
        self.assertEqual(response.status_code, 200)

    def test_upload_invalid_extension(self):
        """上传非白名单文件返回 400"""
        self.client.force_authenticate(user=self.user)
        file = SimpleUploadedFile('test.exe', b'fake exe', content_type='application/x-msdownload')
        response = self.client.post(self.url, {'file': file}, format='multipart')
        self.assertEqual(response.status_code, 400)
        self.assertIn('不支持的文件类型', response.data['message'])

    def test_upload_file_too_large(self):
        """上传超限文件返回 400"""
        self.client.force_authenticate(user=self.user)
        large_file = SimpleUploadedFile('large.py', b'a' * (11 * 1024 * 1024), content_type='text/x-python')
        response = self.client.post(self.url, {'file': large_file}, format='multipart')
        self.assertEqual(response.status_code, 400)
        self.assertIn('10MB', response.data['message'])

    def test_upload_unauthenticated(self):
        """未登录上传返回 403（DRF 口径，P1.4 确认）"""
        file = SimpleUploadedFile('test.py', b'print("hello")', content_type='text/x-python')
        response = self.client.post(self.url, {'file': file}, format='multipart')
        self.assertEqual(response.status_code, 403)

    def test_upload_non_member(self):
        """非项目成员上传返回 403"""
        other = User.objects.create_user(username='other', password='12345')
        self.client.force_authenticate(user=other)
        file = SimpleUploadedFile('test.py', b'print("hello")', content_type='text/x-python')
        response = self.client.post(self.url, {'file': file}, format='multipart')
        self.assertEqual(response.status_code, 403)
        self.assertIn('无权限', response.data['message'])

    def test_upload_overwrite(self):
        """同名文件覆盖上传不报错，内容为最新"""
        self.client.force_authenticate(user=self.user)
        f1 = SimpleUploadedFile('same.py', b'version1', content_type='text/x-python')
        r1 = self.client.post(self.url, {'file': f1}, format='multipart')
        self.assertEqual(r1.status_code, 200)
        f2 = SimpleUploadedFile('same.py', b'version2-updated', content_type='text/x-python')
        r2 = self.client.post(self.url, {'file': f2}, format='multipart')
        self.assertEqual(r2.status_code, 200)
        content = (self.project_dir / 'cases' / 'same.py').read_bytes()
        self.assertEqual(content, b'version2-updated')
        self.case.refresh_from_db()
        self.assertEqual(self.case.script_name, 'same.py')


class ElementAPITest(TestCase):
    """元素库接口（P4-D）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user, created_by=self.user)
        self.element = Element.objects.create(
            project=self.project, name='Login Button', page='Login',
            method='xpath', value='//button', created_by=self.user,
        )
        self.url_list = f'/api/v1/ui/projects/{self.project.id}/elements/'
        self.url_detail = f'/api/v1/ui/elements/{self.element.id}/'

    def test_unauthenticated_access(self):
        """未登录访问返回 403（DRF 口径）"""
        response = self.client.get(self.url_list)
        self.assertEqual(response.status_code, 403)

    def test_list_elements(self):
        """列表 + page_keyword 过滤"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url_list)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['total'], 1)
        self.assertEqual(response.data['data']['results'][0]['name'], 'Login Button')
        # page_keyword 过滤
        resp_miss = self.client.get(self.url_list, {'page_keyword': '不存在'})
        self.assertEqual(resp_miss.data['data']['total'], 0)
        resp_hit = self.client.get(self.url_list, {'page_keyword': 'Login'})
        self.assertEqual(resp_hit.data['data']['total'], 1)

    def test_list_elements_keyword_filter(self):
        """BUG-019：keyword 按名称模糊搜索（与 page_keyword 可叠加）"""
        self.client.force_authenticate(user=self.user)
        Element.objects.create(project=self.project, name='home_title', page='home',
                               method='css selector', value='h1', created_by=self.user)
        resp_hit = self.client.get(self.url_list, {'keyword': 'home'})
        self.assertEqual(resp_hit.data['data']['total'], 1)
        self.assertEqual(resp_hit.data['data']['results'][0]['name'], 'home_title')
        resp_miss = self.client.get(self.url_list, {'keyword': '不存在'})
        self.assertEqual(resp_miss.data['data']['total'], 0)
        # 双参叠加
        resp_both = self.client.get(self.url_list, {'keyword': 'home', 'page_keyword': 'Login'})
        self.assertEqual(resp_both.data['data']['total'], 0)

    def test_create_duplicate_name_400(self):
        """BUG-018：同项目重名创建 → 400 友好提示（不 500）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url_list, {
            'name': 'Login Button', 'page': 'x', 'method': 'css selector', 'value': '#y',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('同名', response.data['message'])
        self.assertEqual(Element.objects.count(), 1)

    def test_update_duplicate_name_400(self):
        """BUG-018：编辑改成重名 → 400；不同项目同名不受影响"""
        self.client.force_authenticate(user=self.user)
        other = Element.objects.create(project=self.project, name='Other', page='p',
                                       method='css selector', value='#o', created_by=self.user)
        response = self.client.patch(f'/api/v1/ui/elements/{other.id}/',
                                     {'name': 'Login Button'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('同名', response.data['message'])
        # 不同项目允许同名
        other_project = Project.objects.create(name='P2', owner=self.user)
        response = self.client.post(f'/api/v1/ui/projects/{other_project.id}/elements/', {
            'name': 'Login Button', 'page': 'x', 'method': 'css selector', 'value': '#y',
        }, format='json')
        self.assertEqual(response.status_code, 201)

    def test_create_element(self):
        """创建元素"""
        self.client.force_authenticate(user=self.user)
        data = {
            'name': 'Submit Button',
            'page': 'Login',
            'method': 'css selector',
            'value': '#submit',
            'elem_index': 0,
        }
        response = self.client.post(self.url_list, data, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Element.objects.count(), 2)

    def test_update_element(self):
        """更新元素"""
        self.client.force_authenticate(user=self.user)
        response = self.client.patch(self.url_detail, {'name': 'Updated Name'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.element.refresh_from_db()
        self.assertEqual(self.element.name, 'Updated Name')

    def test_delete_element(self):
        """删除元素"""
        self.client.force_authenticate(user=self.user)
        response = self.client.delete(self.url_detail)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Element.objects.count(), 0)

    def test_non_member_access(self):
        """非项目成员无权访问"""
        other = User.objects.create_user(username='other', password='12345')
        self.client.force_authenticate(user=other)
        response = self.client.get(self.url_list)
        self.assertEqual(response.status_code, 403)

    def test_empty_list(self):
        """空列表：项目下零元素时返回 results=[]、total=0"""
        empty_project = Project.objects.create(name='Empty', owner=self.user, created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f'/api/v1/ui/projects/{empty_project.id}/elements/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['results'], [])
        self.assertEqual(response.data['data']['total'], 0)
