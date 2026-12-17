import uuid
import ast
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep, TestCase as UiTestCase

def _op() -> str:
    """#128 D1 批二：每个创建/重录请求携带唯一 operation_id（D-3 无 id 400）。"""
    return str(uuid.uuid4())



class RecordSessionAPITest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.list_url = f'/api/v1/ui/projects/{self.project.id}/record-sessions/'

    def test_unauthenticated_returns_403(self):
        """未登录访问返回 403（DRF 口径）"""
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 403)

    def test_list_empty(self):
        """项目下无会话时列表为空"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['total'], 0)

    def test_list_keyword_filter(self):
        """列表支持 keyword 过滤（对齐用例列表惯例）"""
        self.client.force_authenticate(user=self.user)
        RecordSession.objects.create(project=self.project, name='登录录制', created_by=self.user)
        RecordSession.objects.create(project=self.project, name='下单录制', created_by=self.user)
        response = self.client.get(self.list_url, {'keyword': '登录'})
        self.assertEqual(response.data['data']['total'], 1)
        self.assertEqual(response.data['data']['results'][0]['name'], '登录录制')

    def test_non_member_403(self):
        """非项目成员访问返回 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 403)

    def test_not_found_project_404(self):
        """项目不存在返回 404 业务包"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get('/api/v1/ui/projects/99999/record-sessions/')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['code'], 404)

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_session_success(self, mock_start):
        """创建会话并成功启动（201 + recording）"""
        mock_start.return_value = True
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.list_url, {'operation_id': _op(),
            'name': 'Test Session', 'host': 'https://example.com',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['name'], 'Test Session')
        self.assertEqual(response.data['data']['status'], 'recording')
        self.assertEqual(response.data['data']['mode'], 'manual')  # 不传默认 manual
        self.assertEqual(response.data['data']['step_count'], 0)
        mock_start.assert_called_once()

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_session_with_ai_mode(self, mock_start):
        """创建 AI 录制会话：mode=ai 落库并在列表/详情返回（修复 ?mode=ai 丢失）"""
        mock_start.return_value = True
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.list_url, {'operation_id': _op(),
            'name': 'AI Session', 'host': 'https://example.com', 'mode': 'ai',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['data']['mode'], 'ai')
        # 列表返回 mode
        resp_list = self.client.get(self.list_url)
        self.assertEqual(resp_list.data['data']['results'][0]['mode'], 'ai')

    def test_create_session_invalid_mode_400(self):
        """非法 mode 返回 400"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.list_url, {'operation_id': _op(),
            'name': 'X', 'host': 'https://example.com', 'mode': 'robot',
        }, format='json')
        self.assertEqual(response.status_code, 400)

    @patch('apps.ui_auto.recorder_views.recorder_service.start_session')
    def test_create_session_start_fails(self, mock_start):
        """启动失败返回 500，会话保留 recording 供重试（1.2 设计 + 联合审查结论）"""
        mock_start.return_value = False
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.list_url, {'operation_id': _op(),
            'name': 'Test Session', 'host': 'https://example.com',
        }, format='json')
        self.assertEqual(response.status_code, 500)
        session = RecordSession.objects.first()
        self.assertEqual(session.status, 'recording')  # 可重试；recycle 兜底

    def test_create_session_missing_name(self):
        """缺少 name 返回 400"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.list_url, {'operation_id': _op(), 'host': 'https://x.com'}, format='json')
        self.assertEqual(response.status_code, 400)

    @patch('apps.ui_auto.recorder_views.recorder_service.stop_session')
    def test_stop_session_success(self, mock_stop):
        """停止会话（200 + 服务被调）"""
        mock_stop.return_value = True
        session = RecordSession.objects.create(
            project=self.project, name='S', status='recording', created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.post(f'/api/v1/ui/record-sessions/{session.id}/stop/')
        self.assertEqual(response.status_code, 200)
        mock_stop.assert_called_once_with(session.id)

    @patch('apps.ui_auto.recorder_views.recorder_service.stop_session')
    def test_stop_ai_session_auto_exact_match(self, mock_stop):
        """AI 会话停录自动精确匹配（元素库优先写法的源头：AI 任务随停录自动提交，匹配必须先跑）"""
        mock_stop.return_value = True
        session = RecordSession.objects.create(
            project=self.project, name='AI-S', status='recording', mode='ai', created_by=self.user)
        element = Element.objects.create(
            project=self.project, name='login_btn', method='css selector', value='#login')
        step = RecordStep.objects.create(
            session=session, seq=1, action='click', method='css selector', value='#login')
        self.client.force_authenticate(user=self.user)
        response = self.client.post(f'/api/v1/ui/record-sessions/{session.id}/stop/')
        self.assertEqual(response.status_code, 200)
        step.refresh_from_db()
        self.assertEqual(step.element_id, element.id)

    @patch('apps.ui_auto.recorder_views.recorder_service.stop_session')
    def test_stop_manual_session_no_auto_match(self, mock_stop):
        """人工会话停录不自动匹配（手动「批量匹配元素」交互不变）"""
        mock_stop.return_value = True
        session = RecordSession.objects.create(
            project=self.project, name='M-S', status='recording', mode='manual', created_by=self.user)
        Element.objects.create(
            project=self.project, name='login_btn', method='css selector', value='#login')
        step = RecordStep.objects.create(
            session=session, seq=1, action='click', method='css selector', value='#login')
        self.client.force_authenticate(user=self.user)
        response = self.client.post(f'/api/v1/ui/record-sessions/{session.id}/stop/')
        self.assertEqual(response.status_code, 200)
        step.refresh_from_db()
        self.assertIsNone(step.element_id)

    def test_stop_session_already_stopped(self):
        """停止已停止的会话返回 400"""
        session = RecordSession.objects.create(
            project=self.project, name='S', status='stopped', created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.post(f'/api/v1/ui/record-sessions/{session.id}/stop/')
        self.assertEqual(response.status_code, 400)

    @patch('apps.ui_auto.recorder_views.recorder_service.stop_session')
    def test_delete_session_stops_first(self, mock_stop):
        """删除录制中的会话：先停止再删除，返回 200（既定口径，非 204）"""
        mock_stop.return_value = True
        session = RecordSession.objects.create(
            project=self.project, name='S', status='recording', created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.delete(f'/api/v1/ui/record-sessions/{session.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['message'], '删除成功')
        mock_stop.assert_called_once_with(session.id)
        self.assertFalse(RecordSession.objects.filter(id=session.id).exists())


class RecordStepAPITest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', status='recording', created_by=self.user)
        self.step1 = RecordStep.objects.create(session=self.session, seq=1, action='click', value='#a')
        self.step2 = RecordStep.objects.create(session=self.session, seq=2, action='input',
                                               value='#b', input_value='hello')
        self.step3 = RecordStep.objects.create(session=self.session, seq=3, action='click', value='#c')
        self.list_url = f'/api/v1/ui/record-sessions/{self.session.id}/steps/'

    def test_list_steps_ordered(self):
        """步骤列表按 seq 升序"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        results = response.data['data']['results']
        self.assertEqual(len(results), 3)
        self.assertEqual([s['seq'] for s in results], [1, 2, 3])
        self.assertEqual(response.data['data']['total'], 3)

    def test_list_steps_non_member(self):
        """非成员访问返回 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 403)

    def test_step_not_found_404(self):
        """步骤不存在返回 404 业务包"""
        self.client.force_authenticate(user=self.user)
        response = self.client.patch('/api/v1/ui/record-steps/99999/', {'value': '#x'}, format='json')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['code'], 404)

    def test_update_step_element_cross_project_rejected(self):
        """PATCH element 指向其他项目元素返回 400（1.7.3-Y4）"""
        other_project = Project.objects.create(name='Other', owner=self.user)
        foreign_el = Element.objects.create(project=other_project, name='foreign',
                                            method='css selector', value='#f')
        self.client.force_authenticate(user=self.user)
        response = self.client.patch(f'/api/v1/ui/record-steps/{self.step1.id}/',
                                     {'element': foreign_el.id}, format='json')
        self.assertEqual(response.status_code, 400)
        # 同项目元素允许
        local_el = Element.objects.create(project=self.project, name='local',
                                          method='css selector', value='#l')
        response2 = self.client.patch(f'/api/v1/ui/record-steps/{self.step1.id}/',
                                      {'element': local_el.id}, format='json')
        self.assertEqual(response2.status_code, 200)

    def test_update_step(self):
        """更新步骤字段"""
        self.client.force_authenticate(user=self.user)
        response = self.client.patch(f'/api/v1/ui/record-steps/{self.step1.id}/',
                                     {'value': '#new-selector'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.step1.refresh_from_db()
        self.assertEqual(self.step1.value, '#new-selector')

    def test_update_step_seq_readonly(self):
        """seq 只读：PATCH 不改 seq（重排序走 reorder 端点）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.patch(f'/api/v1/ui/record-steps/{self.step1.id}/',
                                     {'seq': 3, 'value': '#b2'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.step1.refresh_from_db()
        self.assertEqual(self.step1.seq, 1)  # seq 未被 PATCH 修改
        self.assertEqual(self.step1.value, '#b2')

    def test_delete_step_and_renumber(self):
        """删除中间步骤后，后续步骤 seq 自动前移（200 口径）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.delete(f'/api/v1/ui/record-steps/{self.step2.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['message'], '删除成功')
        self.step3.refresh_from_db()
        self.assertEqual(self.step3.seq, 2)  # 3 → 2
        self.assertEqual(self.session.steps.count(), 2)

    def test_reorder_steps(self):
        """重排序：两阶段提交避开 unique_together，返回重排后列表"""
        self.client.force_authenticate(user=self.user)
        url = f'/api/v1/ui/record-sessions/{self.session.id}/steps/reorder/'
        payload = {'step_ids': [self.step3.id, self.step1.id, self.step2.id]}
        response = self.client.put(url, payload, format='json')
        self.assertEqual(response.status_code, 200)
        results = response.data['data']['results']
        self.assertEqual([s['id'] for s in results], [self.step3.id, self.step1.id, self.step2.id])
        self.assertEqual([s['seq'] for s in results], [1, 2, 3])

    def test_reorder_missing_step_ids(self):
        """step_ids 缺失返回 400"""
        self.client.force_authenticate(user=self.user)
        url = f'/api/v1/ui/record-sessions/{self.session.id}/steps/reorder/'
        response = self.client.put(url, {}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_reorder_mismatched_ids(self):
        """step_ids 与会话步骤不一致返回 400"""
        self.client.force_authenticate(user=self.user)
        url = f'/api/v1/ui/record-sessions/{self.session.id}/steps/reorder/'
        response = self.client.put(url, {'step_ids': [self.step1.id]}, format='json')
        self.assertEqual(response.status_code, 400)


class RecordMatchAndSaveTest(TestCase):
    """1.5.2 批量匹配 + 一键入库。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', status='recording', created_by=self.user)
        self.existing_el = Element.objects.create(
            project=self.project, name='login_btn', page='login',
            method='css selector', value='#login',
            tag_html='<button id="login">Login</button>')
        self.step_matched = RecordStep.objects.create(
            session=self.session, seq=1, action='click',
            method='css selector', value='#login',
            tag_html='<button id="login">Login</button>')
        # 注意：快照必须与库中元素真正不相似（<button id="submit"> 与 login 按钮加权相似度≈0.62 会越过 0.5 阈值）
        self.step_unmatched = RecordStep.objects.create(
            session=self.session, seq=2, action='click',
            method='css selector', value='#submit',
            tag_html='<table><tr><td>x</td></tr></table>')

    def test_match_elements_success(self):
        """批量匹配：精确命中回填 element，统计正确"""
        self.client.force_authenticate(user=self.user)
        url = f'/api/v1/ui/record-sessions/{self.session.id}/match-elements/'
        response = self.client.post(url, {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['exact_matched'], 1)
        self.assertEqual(response.data['data']['has_suggestions'], 0)
        self.assertEqual(response.data['data']['unmatched'], 1)
        self.step_matched.refresh_from_db()
        self.assertEqual(self.step_matched.element_id, self.existing_el.id)
        self.step_unmatched.refresh_from_db()
        self.assertIsNone(self.step_unmatched.element_id)

    def test_match_elements_details_structure(self):
        """details 结构含 suggestions 字段（前端建议列渲染要用）"""
        self.client.force_authenticate(user=self.user)
        url = f'/api/v1/ui/record-sessions/{self.session.id}/match-elements/'
        response = self.client.post(url, {}, format='json')
        details = response.data['data']['details']
        self.assertEqual(len(details), 2)
        self.assertIn('suggestions', details[0])
        self.assertIn('step_id', details[0])

    def test_match_elements_no_auto_apply(self):
        """auto_apply=False 时不回填"""
        self.client.force_authenticate(user=self.user)
        url = f'/api/v1/ui/record-sessions/{self.session.id}/match-elements/'
        response = self.client.post(url, {'auto_apply': False}, format='json')
        self.assertEqual(response.status_code, 200)
        self.step_matched.refresh_from_db()
        self.assertIsNone(self.step_matched.element_id)

    def test_match_elements_non_member(self):
        """非成员访问返回 403"""
        self.client.force_authenticate(user=self.other)
        url = f'/api/v1/ui/record-sessions/{self.session.id}/match-elements/'
        response = self.client.post(url, {}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_save_as_element_creates_new(self):
        """未匹配步骤入库为新元素（201 + 回填 + 字段正确）"""
        self.client.force_authenticate(user=self.user)
        url = f'/api/v1/ui/record-steps/{self.step_unmatched.id}/save-as-element/'
        response = self.client.post(url, {'name': 'submit_btn', 'page': 'form'}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data['data']['created'])
        new_id = response.data['data']['element_id']
        new_el = Element.objects.get(id=new_id)
        self.assertEqual(new_el.name, 'submit_btn')
        self.assertEqual(new_el.method, 'css selector')
        self.assertEqual(new_el.value, '#submit')
        self.step_unmatched.refresh_from_db()
        self.assertEqual(self.step_unmatched.element_id, new_id)

    def test_save_as_element_existing_linked(self):
        """已存在相同定位时自动关联，不重复创建（200 created=false）"""
        self.client.force_authenticate(user=self.user)
        url = f'/api/v1/ui/record-steps/{self.step_matched.id}/save-as-element/'
        response = self.client.post(url, {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['data']['created'])
        self.assertEqual(response.data['data']['element_id'], self.existing_el.id)
        self.assertEqual(Element.objects.filter(project=self.project, value='#login').count(), 1)

    def test_save_as_element_no_position_info(self):
        """步骤无定位信息返回 400"""
        step_no_pos = RecordStep.objects.create(session=self.session, seq=3, action='sleep', value='2')
        self.client.force_authenticate(user=self.user)
        url = f'/api/v1/ui/record-steps/{step_no_pos.id}/save-as-element/'
        response = self.client.post(url, {}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_save_as_element_non_member(self):
        """非成员访问返回 403"""
        self.client.force_authenticate(user=self.other)
        url = f'/api/v1/ui/record-steps/{self.step_unmatched.id}/save-as-element/'
        response = self.client.post(url, {}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_save_as_element_default_name(self):
        """未提供 name 时自动生成（step_<id>_<action>）"""
        self.client.force_authenticate(user=self.user)
        url = f'/api/v1/ui/record-steps/{self.step_unmatched.id}/save-as-element/'
        response = self.client.post(url, {}, format='json')
        self.assertEqual(response.status_code, 201)
        new_el = Element.objects.get(id=response.data['data']['element_id'])
        self.assertIn('step_', new_el.name)

    def test_save_as_element_dedup_across_steps(self):
        """两个同定位步骤分别入库：第一个创建、第二个关联同元素，库中仅 1 条（1.5 审查 U1）"""
        step_dup = RecordStep.objects.create(
            session=self.session, seq=4, action='click',
            method='css selector', value='#submit',
            tag_html='<table><tr><td>x</td></tr></table>')
        self.client.force_authenticate(user=self.user)

        r1 = self.client.post(f'/api/v1/ui/record-steps/{self.step_unmatched.id}/save-as-element/', {'operation_id': _op(), },
                              format='json')
        self.assertEqual(r1.status_code, 201)
        created_id = r1.data['data']['element_id']

        r2 = self.client.post(f'/api/v1/ui/record-steps/{step_dup.id}/save-as-element/', {'operation_id': _op(), },
                              format='json')
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(r2.data['data']['created'])
        self.assertEqual(r2.data['data']['element_id'], created_id)

        self.assertEqual(
            Element.objects.filter(project=self.project, method='css selector', value='#submit').count(), 1)
        step_dup.refresh_from_db()
        self.assertEqual(step_dup.element_id, created_id)


class RecordGenerateApplyTest(TestCase):
    """1.6.2 生成 / 回填。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='Test Project', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', status='stopped', created_by=self.user)
        self.case = UiTestCase.objects.create(project=self.project, name='Target Case',
                                              created_by=self.user)
        self.step_open = RecordStep.objects.create(
            session=self.session, seq=1, action='open', value='https://example.com')
        self.step_click = RecordStep.objects.create(
            session=self.session, seq=2, action='click',
            method='css selector', value='#submit', tag_html='<button id="submit">提交</button>')
        self.generate_url = f'/api/v1/ui/record-sessions/{self.session.id}/generate/'
        self.apply_url = f'/api/v1/ui/record-sessions/{self.session.id}/apply/'

    def tearDown(self):
        # 清理 apply 落盘的生成脚本（P4-C 教训：测试必须清理磁盘文件）
        case_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}' / 'cases'
        for f in case_dir.glob('recorded_*.py'):
            f.unlink(missing_ok=True)

    def test_generate_success(self):
        """生成脚本成功（不落盘），会话状态置 generated"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.generate_url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertIn('def run(page, client=None', data['script'])
        self.assertEqual(data['step_count'], 2)
        # US-VIEW-02：响应含步骤→源码行区间映射，条目数 = 生成步骤数
        self.assertIn('step_map', data)
        self.assertEqual(len(data['step_map']), data['step_count'])
        self.assertEqual(data['session_status'], 'generated')
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'generated')

    def test_generate_with_unique_input(self):
        """唯一化选项生效"""
        RecordStep.objects.create(session=self.session, seq=3, action='input',
                                  method='css selector', value='#name',
                                  input_value='测试项目', tag_html='<input id="name"/>')
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.generate_url, {'operation_id': _op(), 'unique_input': True}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('__unique_suffix', response.data['data']['script'])

    def test_generate_recording_session_rejected(self):
        """录制中的会话不允许生成"""
        self.session.status = 'recording'
        self.session.save()
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.generate_url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_generate_empty_session_rejected(self):
        """空会话不允许生成"""
        empty_session = RecordSession.objects.create(
            project=self.project, name='Empty', status='stopped', created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.post(f'/api/v1/ui/record-sessions/{empty_session.id}/generate/', {'operation_id': _op(), },
                                    format='json')
        self.assertEqual(response.status_code, 400)

    def test_generate_non_member(self):
        """非成员生成返回 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.post(self.generate_url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 403)

    def test_apply_with_generated_script(self):
        """回填用例（自动生成脚本）：落盘 + script_name 更新"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.apply_url, {'operation_id': _op(), 'case_id': self.case.id}, format='json')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['case_id'], self.case.id)
        self.assertTrue(data['script_name'].startswith('recorded_'))
        self.case.refresh_from_db()
        self.assertEqual(self.case.script_name, data['script_name'])

    def test_apply_with_custom_script(self):
        """回填用例（前端编辑后的脚本）：落盘内容为自定义脚本"""
        self.client.force_authenticate(user=self.user)
        custom_script = 'def run(page, client=None):\n    return True\n'
        response = self.client.post(self.apply_url, {'operation_id': _op(),
            'case_id': self.case.id, 'script': custom_script,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        case_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}' / 'cases'
        script_path = case_dir / response.data['data']['script_name']
        self.assertTrue(script_path.exists())
        self.assertIn('return True', script_path.read_text(encoding='utf-8'))

    def test_apply_custom_script_bad_syntax(self):
        """坏语法脚本返回 400（不落盘）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.apply_url, {'operation_id': _op(),
            'case_id': self.case.id, 'script': 'def run(: 不是python',
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_apply_custom_script_oversize(self):
        """超过 10MB 的脚本返回 400"""
        self.client.force_authenticate(user=self.user)
        big = '# ' + 'x' * (10 * 1024 * 1024 + 1)
        response = self.client.post(self.apply_url, {'operation_id': _op(),
            'case_id': self.case.id, 'script': big,
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_apply_missing_case_id(self):
        """缺少 case_id 返回 400"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.apply_url, {'operation_id': _op(), }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_apply_case_not_in_project(self):
        """用例不属于同一项目返回 400"""
        other_project = Project.objects.create(name='Other', owner=self.user)
        other_case = UiTestCase.objects.create(project=other_project, name='Other Case',
                                               created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.apply_url, {'operation_id': _op(), 'case_id': other_case.id}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_apply_non_member(self):
        """非成员回填返回 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.post(self.apply_url, {'operation_id': _op(), 'case_id': self.case.id}, format='json')
        self.assertEqual(response.status_code, 403)

    @patch('apps.ui_auto.models.TestCase.save')
    def test_apply_save_failure_cleans_file(self, mock_save):
        """DB 保存失败：返回 500 且落盘文件被清理（1.6 审查 V1）"""
        mock_save.side_effect = Exception('db down')
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.apply_url, {'operation_id': _op(), 'case_id': self.case.id}, format='json')
        self.assertEqual(response.status_code, 500)
        case_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}' / 'cases'
        self.assertEqual(list(case_dir.glob('recorded_*.py')), [])  # 无孤儿文件


class SaveAsCaseTest(TestCase):
    """录制后建用例 save-as-case（US-ENTRY-01）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='12345')
        self.other = User.objects.create_user(username='other', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='登录录制', host='https://example.com',
            status='stopped', mode='manual', created_by=self.user,
            screenshot_all=False, retry_count=3)
        RecordStep.objects.create(
            session=self.session, seq=1, action='open', value='https://example.com')
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/save-as-case/'
        # 清场：用例间落盘互不影响（recorded_*.py 清掉）
        case_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}' / 'cases'
        if case_dir.exists():
            for f in case_dir.glob('recorded_*.py'):
                f.unlink()

    def test_save_as_case_creates_with_attrs(self):
        """创建用例 + 属性透传（retry_counts/screenshot_all 取会话要素）+ bound_case 绑定 + 落盘"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'operation_id': _op(), 'name': '登录流程'}, format='json')
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        case = UiTestCase.objects.get(id=data['case_id'])
        self.assertEqual(case.name, '登录流程')
        self.assertEqual(case.retry_counts, 3)          # 透传 retry_count
        self.assertEqual(case.screenshot_all, False)    # 透传 screenshot_all
        self.assertEqual(case.script_name, f'recorded_{self.session.id}_{case.id}.py')
        # bound_case 绑定（双向溯源）
        self.session.refresh_from_db()
        self.assertEqual(self.session.bound_case_id, case.id)
        # 文件落盘
        case_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}' / 'cases'
        self.assertTrue((case_dir / case.script_name).exists())

    def test_save_as_case_name_collision_400(self):
        """撞名阻断（D5）：400 提示改名，且不创建用例、不落文件"""
        UiTestCase.objects.create(project=self.project, name='登录流程', created_by=self.user)
        self.client.force_authenticate(user=self.user)
        before = UiTestCase.objects.count()
        response = self.client.post(self.url, {'operation_id': _op(), 'name': '登录流程'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('已存在同名用例', response.data['message'])
        self.assertEqual(UiTestCase.objects.count(), before)  # 无残留
        case_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}' / 'cases'
        self.assertEqual(list(case_dir.glob('recorded_*.py')), [])

    def test_save_as_case_recording_status_400(self):
        """录制中不可保存（边界 3）"""
        self.session.status = 'recording'
        self.session.save(update_fields=['status'])
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'operation_id': _op(), 'name': 'x'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_save_as_case_edited_script_ast_400(self):
        """编辑稿语法错误 → 400（与 apply 同款校验）"""
        self.client.force_authenticate(user=self.user)
        response = self.client.post(self.url, {'operation_id': _op(), 'name': 'x', 'script': 'def broken(:'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_save_as_case_rollback_cleans_orphans(self):
        """DB 失败回滚：用例删除（事务）+ 落盘文件清理（无孤儿，BR-5）"""
        self.client.force_authenticate(user=self.user)
        with patch('apps.ui_auto.models.RecordSession.save',
                   side_effect=Exception('db down')):
            response = self.client.post(self.url, {'operation_id': _op(), 'name': '登录流程'}, format='json')
        self.assertEqual(response.status_code, 500)
        self.assertFalse(UiTestCase.objects.filter(name='登录流程').exists())
        case_dir = Path(settings.CLIENT_ROOT) / f'client_{self.project.id}' / 'cases'
        self.assertEqual(list(case_dir.glob('recorded_*.py')), [])

    def test_save_as_case_non_member_403(self):
        """非项目成员 403"""
        self.client.force_authenticate(user=self.other)
        response = self.client.post(self.url, {'operation_id': _op(), 'name': 'x'}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_list_create_writes_record_elements(self):
        """会话创建写入录制要素（BR-10）：screenshot_all/retry_count 落库"""
        self.client.force_authenticate(user=self.user)
        with patch('apps.ui_auto.recorder_views.recorder_service.start_session', return_value=True):
            response = self.client.post(
                f'/api/v1/ui/projects/{self.project.id}/record-sessions/',
                {'operation_id': _op(), 'name': 'S', 'host': 'https://x.com',
                 'screenshot_all': False, 'retry_count': 4},
                format='json')
        self.assertEqual(response.status_code, 201)
        s = RecordSession.objects.get(id=response.data['data']['id'])
        self.assertEqual(s.screenshot_all, False)
        self.assertEqual(s.retry_count, 4)
        # serializer 暴露新字段
        self.assertIn('screenshot_all', response.data['data'])
        self.assertIn('retry_count', response.data['data'])
        self.assertIn('bound_case', response.data['data'])

    def test_case_list_source_session_annotation(self):
        """用例列表附来源会话（AC-4 双向溯源；#33 起仅 generated 为有效来源口径）"""
        case = UiTestCase.objects.create(project=self.project, name='登录流程', created_by=self.user)
        self.session.status = 'generated'
        self.session.bound_case = case
        self.session.save(update_fields=['status', 'bound_case'])
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f'/api/v1/ui/projects/{self.project.id}/cases/')
        self.assertEqual(response.status_code, 200)
        row = [r for r in response.data['data']['results'] if r['id'] == case.id][0]
        self.assertEqual(row['source_session_id'], self.session.id)
        self.assertEqual(row['source_session_name'], self.session.name)

    def test_apply_also_binds_source_session(self):
        """高级回填（apply 到已有用例）同样写 bound_case 绑定（AC-4 溯源一致性）"""
        case = UiTestCase.objects.create(project=self.project, name='已有用例', created_by=self.user)
        self.client.force_authenticate(user=self.user)
        response = self.client.post(
            f'/api/v1/ui/record-sessions/{self.session.id}/apply/',
            {'case_id': case.id}, format='json')
        self.assertEqual(response.status_code, 200)
        self.session.refresh_from_db()
        self.assertEqual(self.session.bound_case_id, case.id)
