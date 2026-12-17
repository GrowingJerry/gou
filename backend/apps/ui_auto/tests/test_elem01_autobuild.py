"""US-ELEM-01：录制自动建库（Element M3 扩展 + 步骤落库后精确匹配绑定）。

覆盖：M3 字段默认值、命中已有元素绑定、未命中新建与自动命名/降级、同定位复用、
同角色不同定位各自建库（严格口径不合并）、非元素动作跳过、已绑定不覆盖、
frame_chain 透传、部分唯一约束并发幂等、_save_step 与断言插入端点两个挂点、
序列化器透出 source/source_display/auto_created。
"""
import shutil
import tempfile
from unittest import mock

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import Element, RecordSession, RecordStep
from apps.ui_auto.serializers import ElementSerializer
from apps.ui_auto.services.element_autobuild import auto_bind_record_step
from apps.ui_auto.services.recorder_service import RecordSessionService

BUTTON_HTML = '<button id="submit">提交</button>'

# 项目创建信号会预建 clients/client_<id>/，重定向临时目录避免污染仓库运行目录
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_elem01_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT)
class Elem01Base(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='elem01_owner', password='12345')
        self.project = Project.objects.create(name='元素项目', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='录制会话', status='recording', created_by=self.user)

    def _step(self, seq=1, action='click', method='css selector', value='#submit',
              tag_html=BUTTON_HTML, locators=None, extra=None, element=None):
        return RecordStep.objects.create(
            session=self.session, seq=seq, action=action, method=method, value=value,
            tag_html=tag_html, locators=locators or [], extra=extra or {}, element=element)


class ElementM3ModelTest(Elem01Base):
    """M3 扩展列默认值与部分唯一约束（并发幂等兜底）。"""

    def test_manual_element_defaults(self):
        """手工创建元素默认 source=manual / auto_created=False（存量语义）"""
        element = Element.objects.create(project=self.project, name='手工元素')
        self.assertFalse(element.auto_created)
        self.assertEqual(element.source, 'manual')

    def test_locator_unique_constraint_blocks_duplicate(self):
        """同项目同 (method, value) 第二次创建撞部分唯一约束"""
        Element.objects.create(project=self.project, name='E1',
                               method='css selector', value='#a')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Element.objects.create(project=self.project, name='E2',
                                       method='css selector', value='#a')

    def test_empty_locator_not_constrained(self):
        """空定位不参与约束：手工空元素可共存（避免互撞）"""
        Element.objects.create(project=self.project, name='空1', method='', value='')
        Element.objects.create(project=self.project, name='空2', method='', value='')
        self.assertEqual(Element.objects.filter(value='').count(), 2)


class AutoBindTest(Elem01Base):
    """auto_bind_record_step：命中绑定 / 未命中新建、命名与边界。"""

    def test_exact_match_binds_existing_without_create(self):
        """命中已有元素：只绑定，不新建也不改来源标记"""
        existing = Element.objects.create(
            project=self.project, name='库按钮', method='css selector', value='#submit')
        step = self._step()
        element = auto_bind_record_step(step, '登录页')
        self.assertEqual(element.id, existing.id)
        step.refresh_from_db()
        self.assertEqual(step.element_id, existing.id)
        self.assertEqual(Element.objects.count(), 1)
        existing.refresh_from_db()
        self.assertFalse(existing.auto_created)
        self.assertEqual(existing.source, 'manual')

    def test_miss_creates_named_element_and_binds(self):
        """未命中：新建「页面标题-元素角色」并绑定，字段沿用步骤"""
        step = self._step(locators=[{'method': 'xpath', 'value': '//button'}],
                          extra={'tab_id': 'tab_1'})
        element = auto_bind_record_step(step, '登录页')
        self.assertIsNotNone(element)
        self.assertEqual(element.name, '登录页-按钮')
        self.assertEqual(element.page, '登录页')
        self.assertEqual(element.method, 'css selector')
        self.assertEqual(element.value, '#submit')
        self.assertEqual(element.locators, [{'method': 'xpath', 'value': '//button'}])
        self.assertEqual(element.tag_html, BUTTON_HTML)
        self.assertEqual(element.source, 'record')
        self.assertTrue(element.auto_created)
        self.assertEqual(element.created_by_id, self.user.id)
        self.assertEqual(element.extra, {})
        step.refresh_from_db()
        self.assertEqual(step.element_id, element.id)

    def test_same_locator_reuses_element(self):
        """同定位重复步骤复用同一元素，不重复新建"""
        first = auto_bind_record_step(self._step(seq=1), '登录页')
        second = auto_bind_record_step(self._step(seq=2), '登录页')
        self.assertEqual(first.id, second.id)
        self.assertEqual(Element.objects.count(), 1)

    def test_same_role_different_locator_creates_two(self):
        """同页同角色不同 locator：各自建库（严格口径不合并），同名后缀去重"""
        first = auto_bind_record_step(self._step(seq=1, value='#a'), '列表页')
        second = auto_bind_record_step(self._step(seq=2, value='#b'), '列表页')
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(first.name, '列表页-按钮')
        self.assertEqual(second.name, '列表页-按钮-2')

    def test_name_suffix_when_existing_manual_name(self):
        """库内已有同名元素时追加 -2"""
        Element.objects.create(project=self.project, name='登录页-按钮',
                               method='xpath', value='//x')
        element = auto_bind_record_step(self._step(), '登录页')
        self.assertEqual(element.name, '登录页-按钮-2')

    def test_missing_title_fallback_naming(self):
        """标题缺失：降级「未命名元素-{步骤序号}」，page 回落 recorded"""
        step = self._step()
        element = auto_bind_record_step(step)
        self.assertEqual(element.name, f'未命名元素-{step.id}')
        self.assertEqual(element.page, 'recorded')

    def test_title_whitespace_collapsed(self):
        """标题空白坍缩 + strip 后参与命名"""
        element = auto_bind_record_step(self._step(), '  登录\n\n 页面  ')
        self.assertEqual(element.name, '登录 页面-按钮')
        self.assertEqual(element.page, '登录 页面')

    def test_role_from_tag_html(self):
        """角色映射：标签名优先，未收录用标签名，解析不出用「元素」"""
        cases = [
            ('<button>x</button>', '按钮'),
            ('<a href="#">x</a>', '链接'),
            ('<input type="text">', '输入框'),
            ('<textarea></textarea>', '文本域'),
            ('<select></select>', '下拉框'),
            ('<img src="a.png">', '图片'),
            ('<li>x</li>', '列表项'),
            ('<div>x</div>', 'div'),
            ('', '元素'),
        ]
        for seq, (tag_html, role) in enumerate(cases, start=1):
            step = self._step(seq=seq, value=f'#role{seq}', tag_html=tag_html)
            self.assertEqual(auto_bind_record_step(step, '页面').name, f'页面-{role}', tag_html)

    def test_non_element_actions_skipped(self):
        """非元素动作（open/sleep 等）不参与建库"""
        for seq, action in enumerate(('open', 'sleep', 'wait'), start=1):
            step = self._step(seq=seq, action=action, value='https://example.com')
            self.assertIsNone(auto_bind_record_step(step, '页面'))
        self.assertEqual(Element.objects.count(), 0)

    def test_existing_binding_not_overridden(self):
        """已有 element 的步骤不覆盖（手工确认优先）"""
        bound = Element.objects.create(project=self.project, name='手工按钮',
                                       method='css selector', value='#manual')
        step = self._step(element=bound)
        self.assertIsNone(auto_bind_record_step(step, '登录页'))
        step.refresh_from_db()
        self.assertEqual(step.element_id, bound.id)
        self.assertEqual(Element.objects.count(), 1)

    def test_missing_locator_skipped(self):
        """主定位缺失且无可用候选：不建库"""
        step = self._step(method='', value='', locators=[{'method': '', 'value': ''}])
        self.assertIsNone(auto_bind_record_step(step, '登录页'))
        self.assertEqual(Element.objects.count(), 0)

    def test_fallback_to_first_locator(self):
        """主定位为空时回退 locators 首候选"""
        step = self._step(method='', value='',
                          locators=[{'method': 'xpath', 'value': '//button[@id="ok"]'}])
        element = auto_bind_record_step(step, '登录页')
        self.assertEqual((element.method, element.value),
                         ('xpath', '//button[@id="ok"]'))

    def test_frame_chain_copied_to_extra(self):
        """frame_chain 透传到元素 extra；无 frame 链时 extra 为空 dict"""
        step = self._step(extra={'frame_chain': ['iframe#a', 'iframe#b']})
        element = auto_bind_record_step(step, '登录页')
        self.assertEqual(element.extra, {'frame_chain': ['iframe#a', 'iframe#b']})
        self.assertEqual(element.name, '登录页-按钮')
        other = self._step(seq=2, value='#plain')
        self.assertEqual(auto_bind_record_step(other, '登录页').extra, {})

    def test_iframe_step_named_from_outer_page_title(self):
        """用既有 iframe 演示页的真实标题/定位：命名取外层标题，frame 链随元素沉淀"""
        step = self._step(
            value='#inner-login',
            tag_html='<button id="inner-login">iframe 内登录按钮</button>',
            extra={'frame_chain': ['iframe#inner-frame']})
        element = auto_bind_record_step(step, 'iframe 录制演示页（外层）')
        self.assertEqual(element.name, 'iframe 录制演示页（外层）-按钮')
        self.assertEqual(element.page, 'iframe 录制演示页（外层）')
        self.assertEqual(element.extra, {'frame_chain': ['iframe#inner-frame']})
        self.assertEqual(element.source, 'record')
        self.assertTrue(element.auto_created)

    def test_failure_isolated_returns_none(self):
        """建库异常只降级为未绑定，不向调用方抛出"""
        step = self._step()
        with mock.patch('apps.ui_auto.services.element_autobuild.Element.objects.create',
                        side_effect=RuntimeError('boom')):
            self.assertIsNone(auto_bind_record_step(step, '登录页'))
        step.refresh_from_db()
        self.assertIsNone(step.element_id)

    def test_create_race_rebinds_concurrent_element(self):
        """并发竞态：本次 create 撞唯一约束时，按定位重查已落库元素并转绑定"""
        step = self._step()
        concurrent = Element.objects.create(
            project=self.project, name='并发元素', method='css selector', value='#submit',
            source='record', auto_created=True)
        with mock.patch(
                'apps.ui_auto.services.element_autobuild.ElementMatcher.exact_match',
                side_effect=[None, concurrent]), \
                mock.patch('apps.ui_auto.services.element_autobuild.Element.objects.create',
                           side_effect=IntegrityError('duplicate key')):
            element = auto_bind_record_step(step, '登录页')
        self.assertEqual(element.id, concurrent.id)
        self.assertEqual(
            Element.objects.filter(method='css selector', value='#submit').count(), 1)
        step.refresh_from_db()
        self.assertEqual(step.element_id, concurrent.id)

    def test_long_tag_html_clamped_to_column_width(self):
        """tag_html 快照对齐列宽（PG 的 varchar(500) 严格校验，超长会让建库永久失败）"""
        element = auto_bind_record_step(self._step(tag_html='<div>' + 'x' * 600), '登录页')
        self.assertEqual(len(element.tag_html), 500)


class SaveStepHookTest(Elem01Base):
    """_save_step 真实落库路径触发自动建库（Redis 不可用降级）。"""

    def test_save_step_triggers_autobuild(self):
        service = RecordSessionService()
        data = {
            'action': 'click', 'method': 'css selector', 'value': '#submit',
            'tag_html': BUTTON_HTML,
            'locators': [{'method': 'xpath', 'value': '//button'}],
            'extra': {'page_title': '登录页', 'tab_id': 'tab_1'},
        }
        with mock.patch('apps.ui_auto.services.redis_runtime.is_available',
                        return_value=False):
            step = service._save_step(self.session.id, data)
        self.assertIsNotNone(step)
        element = Element.objects.get(project=self.project)
        self.assertEqual(element.name, '登录页-按钮')
        self.assertTrue(element.auto_created)
        self.assertEqual(element.source, 'record')
        step.refresh_from_db()
        self.assertEqual(step.element_id, element.id)

    def test_save_step_without_title_falls_back(self):
        service = RecordSessionService()
        data = {'action': 'input', 'method': 'css selector', 'value': '#name',
                'tag_html': '<input id="name">', 'input_value': '张三', 'extra': {}}
        with mock.patch('apps.ui_auto.services.redis_runtime.is_available',
                        return_value=False):
            step = service._save_step(self.session.id, data)
        element = Element.objects.get(project=self.project)
        self.assertEqual(element.name, f'未命名元素-{step.id}')


class AssertStepEndpointHookTest(Elem01Base):
    """断言步骤插入端点（record_step_list POST）触发自动建库。"""

    def setUp(self):
        super().setUp()
        self.session.status = 'stopped'
        self.session.save(update_fields=['status'])
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.url = f'/api/v1/ui/record-sessions/{self.session.id}/steps/'

    def _post(self, payload):
        return self.client.post(
            self.url, {'action': 'assert_visible', 'method': 'css selector',
                       'value': '.title', **payload}, format='json')

    def test_assert_step_creates_element(self):
        """断言步骤按 page_title 命名建库并绑定（端点不采集 tag_html → 角色降级「元素」）"""
        response = self._post({'page_title': '详情页'})
        self.assertEqual(response.status_code, 201)
        step = RecordStep.objects.get(id=response.data['data']['id'])
        element = Element.objects.get(project=self.project)
        self.assertEqual(element.name, '详情页-元素')
        self.assertTrue(element.auto_created)
        self.assertEqual(step.element_id, element.id)

    def test_assert_step_without_title_falls_back(self):
        """page_title 缺省：降级「未命名元素-{序号}」"""
        response = self._post({})
        self.assertEqual(response.status_code, 201)
        step = RecordStep.objects.get(id=response.data['data']['id'])
        element = Element.objects.get(project=self.project)
        self.assertEqual(element.name, f'未命名元素-{step.id}')
        self.assertEqual(step.element_id, element.id)


class ElementSerializerTest(Elem01Base):
    """序列化器透出来源字段（只读）。"""

    def test_source_fields_exposed_and_read_only(self):
        element = Element.objects.create(
            project=self.project, name='自动按钮', method='css selector', value='#a',
            source='record', auto_created=True)
        data = ElementSerializer(element).data
        self.assertEqual(data['source'], 'record')
        self.assertEqual(data['source_display'], '录制')
        self.assertIs(data['auto_created'], True)

        serializer = ElementSerializer(data={'name': '手工', 'source': 'scan',
                                             'auto_created': False})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertNotIn('source', serializer.validated_data)
        self.assertNotIn('auto_created', serializer.validated_data)


class ElementConflictMessageTest(Elem01Base):
    """创建/编辑元素的名称与定位冲突提示可区分（US-ELEM-01 定位唯一约束引入）。"""

    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.list_url = f'/api/v1/ui/projects/{self.project.id}/elements/'

    def test_create_duplicate_locator_message(self):
        Element.objects.create(project=self.project, name='已有',
                               method='css selector', value='#dup')
        response = self.client.post(self.list_url, {
            'name': '新元素', 'page': 'p', 'method': 'css selector', 'value': '#dup',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data['message'],
            '该定位已存在对应元素（同一项目内 method+value 唯一）')

    def test_patch_to_duplicate_locator_message(self):
        Element.objects.create(project=self.project, name='甲',
                               method='css selector', value='#a')
        target = Element.objects.create(project=self.project, name='乙',
                                        method='css selector', value='#b')
        response = self.client.patch(
            f'/api/v1/ui/elements/{target.id}/', {'value': '#a'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data['message'],
            '该定位已存在对应元素（同一项目内 method+value 唯一）')

    def test_create_duplicate_name_message(self):
        Element.objects.create(project=self.project, name='同名',
                               method='css selector', value='#x')
        response = self.client.post(self.list_url, {
            'name': '同名', 'page': 'p', 'method': 'css selector', 'value': '#y',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data['message'],
            '同名元素已存在（同一项目内元素名称唯一）')
