"""US-SESSION-01 PBI-02（#117 后端半边）：保存出口（save-as-case / apply）收 pre_cases。

T11 save-as-case 带 pre_cases：校验族归一化（去重保序）落库、创建成功；
T12 apply 带 pre_cases：目标用例更新；未携带不动现值；
T13 校验族四错（同项目外/含自身/二层/反向锁死）→ 400 文案族逐字透出；
T14 权限：非项目成员 403（既有口径回归）。

隔离口径：CLIENT_ROOT 重定向临时目录（apply/save-as-case 落盘脚本），不触真实 clients/。
"""
import shutil
import tempfile

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, RecordStep
from apps.ui_auto.models import TestCase as UiTestCase

_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_session01_pre_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class SaveExitPreCasesTest(TestCase):
    """T11-T14：save-as-case / apply 两出口的 pre_cases 接收与校验族。"""

    def setUp(self):
        self.api = APIClient()
        self.user = User.objects.create_user(username='u1', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host='http://x.com/', status='stopped',
            created_by=self.user)
        RecordStep.objects.create(session=self.session, seq=1, action='open',
                                  value='http://x.com/')
        self.pre1 = UiTestCase.objects.create(project=self.project, name='前置A',
                                              created_by=self.user)
        self.pre2 = UiTestCase.objects.create(project=self.project, name='前置B',
                                              created_by=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='主用例',
                                              created_by=self.user)
        self.api.force_authenticate(self.user)
        self.save_url = f'/api/v1/ui/record-sessions/{self.session.id}/save-as-case/'
        self.apply_url = f'/api/v1/ui/record-sessions/{self.session.id}/apply/'

    # ---------- T11 ----------

    def test_t11_save_as_case_with_pre_cases_normalized(self):
        """save-as-case 携带 pre_cases（含重复、乱序）→ 归一化去重保序落库。"""
        res = self.api.post(self.save_url, {
            'name': '新用例', 'script': 'print(1)',
            'pre_cases': [self.pre2.id, self.pre1.id, self.pre2.id],
        }, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        case = UiTestCase.objects.get(name='新用例')
        self.assertEqual(case.pre_cases, [self.pre2.id, self.pre1.id])

    def test_t11b_save_as_case_without_pre_cases_default_empty(self):
        """未携带 pre_cases 且会话未声明前置 → 继承为空列表。"""
        res = self.api.post(self.save_url, {'name': '新用例2', 'script': 'print(1)'},
                            format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.assertEqual(UiTestCase.objects.get(name='新用例2').pre_cases, [])

    # ---------- T12 ----------

    def test_t12_apply_with_pre_cases_updates_target(self):
        """apply 携带 pre_cases → 目标用例更新为归一化值。"""
        res = self.api.post(self.apply_url, {
            'case_id': self.case.id, 'script': 'print(1)',
            'pre_cases': [self.pre1.id, self.pre1.id, self.pre2.id],
        }, format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.case.refresh_from_db()
        self.assertEqual(self.case.pre_cases, [self.pre1.id, self.pre2.id])

    def test_t12b_apply_without_pre_cases_keeps_existing(self):
        """apply 未携带 pre_cases → 目标用例现值不动。"""
        self.case.pre_cases = [self.pre1.id]
        self.case.save(update_fields=['pre_cases'])
        res = self.api.post(self.apply_url, {'case_id': self.case.id, 'script': 'print(1)'},
                            format='json')
        self.assertEqual(res.status_code, 200, res.json())
        self.case.refresh_from_db()
        self.assertEqual(self.case.pre_cases, [self.pre1.id])

    # ---------- T13（校验族四错，逐字文案） ----------

    def test_t13_pre_case_out_of_project_400(self):
        other = Project.objects.create(name='P2', owner=self.user)
        outsider = UiTestCase.objects.create(project=other, name='外项目用例',
                                             created_by=self.user)
        res = self.api.post(self.apply_url, {
            'case_id': self.case.id, 'script': 'print(1)',
            'pre_cases': [outsider.id],
        }, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['message'],
                         f'前置用例 {outsider.id} 不存在或不属于本项目')

    def test_t13_pre_case_contains_self_400(self):
        res = self.api.post(self.apply_url, {
            'case_id': self.case.id, 'script': 'print(1)',
            'pre_cases': [self.pre1.id, self.case.id],
        }, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['message'], '前置用例不能包含自身')

    def test_t13_pre_case_second_layer_400(self):
        self.pre1.pre_cases = [self.pre2.id]
        self.pre1.save(update_fields=['pre_cases'])
        res = self.api.post(self.apply_url, {
            'case_id': self.case.id, 'script': 'print(1)',
            'pre_cases': [self.pre1.id],
        }, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['message'],
                         '前置用例「前置A」自身已绑定前置，前置绑定仅支持一层')

    def test_t13_pre_case_reverse_lock_400(self):
        referrer = UiTestCase.objects.create(project=self.project, name='引用方',
                                             pre_cases=[self.case.id],
                                             created_by=self.user)
        res = self.api.post(self.apply_url, {
            'case_id': self.case.id, 'script': 'print(1)',
            'pre_cases': [self.pre1.id],
        }, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['message'],
                         f'该用例已被用例 「{referrer.name}」 绑定为前置，'
                         '不可再绑定前置（前置绑定仅支持一层）')

    def test_t13b_save_as_case_validation_family_400(self):
        """save-as-case 通道同族校验（不存在的前置 → 400，不落库不建用例）。"""
        res = self.api.post(self.save_url, {
            'name': '新用例3', 'script': 'print(1)', 'pre_cases': [999999],
        }, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()['message'], '前置用例 999999 不存在或不属于本项目')
        self.assertFalse(UiTestCase.objects.filter(name='新用例3').exists())

    # ---------- T14 ----------

    def test_t14_non_member_forbidden(self):
        outsider = User.objects.create_user(username='outsider', password='12345')
        api = APIClient()
        api.force_authenticate(outsider)
        res = api.post(self.save_url, {
            'name': '越权用例', 'script': 'print(1)', 'pre_cases': [self.pre1.id],
        }, format='json')
        self.assertEqual(res.status_code, 403)
        res = api.post(self.apply_url, {
            'case_id': self.case.id, 'script': 'print(1)', 'pre_cases': [self.pre1.id],
        }, format='json')
        self.assertEqual(res.status_code, 403)
