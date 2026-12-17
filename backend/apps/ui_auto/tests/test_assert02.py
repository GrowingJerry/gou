"""US-ASSERT-02 A1：POST /ui/record-sessions/{id}/steps/ 插入断言步骤。

口径：停录后操作（录制中 400）；method+value 必填；assert_text 期望文本必填；
assert_count 期望数量必填且为正整数；element 须属同项目；after_seq 缺省追加末尾、
给定则插到该 seq 之后且后续 seq 顺延保持连续（两阶段偏移避开 unique_together）。
"""
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep


class AssertStepInsertAPITest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', status='stopped', created_by=self.user)
        self.step1 = RecordStep.objects.create(session=self.session, seq=1, action='click',
                                               method='css selector', value='#a')
        self.step2 = RecordStep.objects.create(session=self.session, seq=2, action='input',
                                               method='css selector', value='#b', input_value='hi')
        self.list_url = f'/api/v1/ui/record-sessions/{self.session.id}/steps/'
        self.payload = {'action': 'assert_text', 'method': 'css selector',
                        'value': '.title', 'input_value': '欢迎'}

    def _post(self, payload):
        return self.client.post(self.list_url, payload, format='json')

    def test_append_to_end_by_default(self):
        """after_seq 缺省：追加到末尾（max_seq+1），201 返回创建步骤"""
        self.client.force_authenticate(user=self.user)
        response = self._post(self.payload)
        self.assertEqual(response.status_code, 201)
        data = response.data['data']
        self.assertEqual(data['seq'], 3)
        self.assertEqual(data['action'], 'assert_text')
        self.assertEqual(data['input_value'], '欢迎')

    def test_insert_after_seq_shifts_following(self):
        """after_seq=1 插入：后续步骤 seq 顺延且保持连续（两阶段偏移）"""
        self.client.force_authenticate(user=self.user)
        response = self._post({**self.payload, 'after_seq': 1})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['seq'], 2)
        seqs = list(self.session.steps.order_by('seq').values_list('seq', flat=True))
        self.assertEqual(seqs, [1, 2, 3])
        self.step2.refresh_from_db()
        self.assertEqual(self.step2.seq, 3)  # 原 seq=2 顺延为 3

    def test_three_assert_types_created(self):
        """三种断言类型各自成功创建"""
        self.client.force_authenticate(user=self.user)
        cases = [
            {'action': 'assert_text', 'method': 'css selector', 'value': '.t', 'input_value': 'X'},
            {'action': 'assert_visible', 'method': 'xpath', 'value': '//img'},
            {'action': 'assert_count', 'method': 'css selector', 'value': '.item', 'input_value': '3'},
        ]
        for payload in cases:
            response = self._post(payload)
            self.assertEqual(response.status_code, 201, payload)
            self.assertEqual(response.data['data']['action'], payload['action'])
        self.assertEqual(self.session.steps.count(), 5)

    def test_missing_method_or_value_400(self):
        """缺 method 或 value 返回 400"""
        self.client.force_authenticate(user=self.user)
        for payload in ({'action': 'assert_visible', 'value': '#a'},
                        {'action': 'assert_visible', 'method': 'css selector'}):
            response = self._post(payload)
            self.assertEqual(response.status_code, 400, payload)

    def test_assert_text_missing_expectation_400(self):
        """assert_text 缺期望文本（input_value）返回 400"""
        self.client.force_authenticate(user=self.user)
        response = self._post({'action': 'assert_text', 'method': 'css selector', 'value': '.t'})
        self.assertEqual(response.status_code, 400)

    def test_assert_count_invalid_expectation_400(self):
        """#112：数量期望允许 0（等待消失/≤0 场景）；负数与非法值 400"""
        self.client.force_authenticate(user=self.user)
        ok = self._post({'action': 'assert_count', 'method': 'css selector',
                         'value': '.item', 'input_value': '0'})
        self.assertEqual(ok.status_code, 201)
        for bad in ('-1', 'abc'):
            response = self._post({'action': 'assert_count', 'method': 'css selector',
                                   'value': '.item', 'input_value': bad})
            self.assertEqual(response.status_code, 400, bad)

    def test_new_assert_types_created(self):
        """#112：属性/不可见/URL/标题断言创建（页面级不需要定位）"""
        self.client.force_authenticate(user=self.user)
        cases = [
            {'action': 'assert_attribute', 'method': 'css selector', 'value': '#btn',
             'input_value': 'true', 'extra': {'attribute': 'disabled'}},
            {'action': 'assert_hidden', 'method': 'css selector', 'value': '.row'},
            {'action': 'assert_url', 'input_value': '/admin'},
            {'action': 'assert_title', 'input_value': '平台'},
        ]
        for payload in cases:
            response = self._post(payload)
            self.assertEqual(response.status_code, 201, payload)
        step = RecordStep.objects.filter(session=self.session, action='assert_attribute').first()
        self.assertEqual(step.extra.get('attribute'), 'disabled')

    def test_assert_attribute_requires_attribute_name_400(self):
        self.client.force_authenticate(user=self.user)
        response = self._post({'action': 'assert_attribute', 'method': 'css selector',
                               'value': '#btn', 'input_value': 'true'})
        self.assertEqual(response.status_code, 400)

    def test_assert_operator_invalid_rejected_400(self):
        self.client.force_authenticate(user=self.user)
        bad = [
            {'action': 'assert_text', 'method': 'css selector', 'value': '.t',
             'input_value': 'x', 'extra': {'operator': 'startswith'}},
            {'action': 'assert_count', 'method': 'css selector', 'value': '.i',
             'input_value': '1', 'extra': {'operator': 'regex'}},
        ]
        for payload in bad:
            self.assertEqual(self._post(payload).status_code, 400, payload)

    def test_recording_session_rejected_400(self):
        """录制中的会话不允许插入断言（停录后操作口径）"""
        self.session.status = 'recording'
        self.session.save(update_fields=['status'])
        self.client.force_authenticate(user=self.user)
        response = self._post(self.payload)
        self.assertEqual(response.status_code, 400)

    def test_element_cross_project_400(self):
        """element 指向其他项目元素返回 400（同 PATCH 口径，1.7.3-Y4）"""
        other_project = Project.objects.create(name='Other', owner=self.user)
        foreign_el = Element.objects.create(project=other_project, name='foreign',
                                            method='css selector', value='#f')
        self.client.force_authenticate(user=self.user)
        response = self._post({**self.payload, 'element': foreign_el.id})
        self.assertEqual(response.status_code, 400)
        # 同项目元素允许
        local_el = Element.objects.create(project=self.project, name='local',
                                          method='css selector', value='#l')
        response2 = self._post({**self.payload, 'element': local_el.id})
        self.assertEqual(response2.status_code, 201)
        self.assertEqual(response2.data['data']['element'], local_el.id)

    def test_unauthenticated_403(self):
        """未登录返回 403"""
        response = self._post(self.payload)
        self.assertEqual(response.status_code, 403)

    def test_inserted_assert_listed_in_get(self):
        """创建后 GET 列表可见断言行（seq 升序）"""
        self.client.force_authenticate(user=self.user)
        self._post({**self.payload, 'after_seq': 1})
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        results = response.data['data']['results']
        self.assertEqual([s['seq'] for s in results], [1, 2, 3])
        assert_rows = [s for s in results if s['action'] == 'assert_text']
        self.assertEqual(len(assert_rows), 1)
        self.assertEqual(assert_rows[0]['seq'], 2)
        self.assertEqual(assert_rows[0]['value'], '.title')
