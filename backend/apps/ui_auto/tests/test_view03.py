"""US-VIEW-03 元素查看器（命中详情：属性树/祖先链/稳定特征标注）测试。

覆盖：停录路径真实 headless 集成（data: URL fixture 页）——命中详情结构
（tag/id/classes/attrs/text）、祖先链稳定特征标注（非动态 id→id / 容器清单
class→container_class / 语义 role→role / 动态 id 与无特征→None）、多命中逐个
列出、>10 截断、红态 detail=None、采集器注入失败降级 None 不炸端点、端点透传；
录制路径 _count_hits detail 扩展（MagicMock 泵内单测）。
"""
import urllib.parse
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import RecordSession, RecordStep
from apps.ui_auto.services.locator_probe import probe_steps
from apps.ui_auto.services.recorder_service import RecordSessionService

# fixture 页：稳定 id 容器（#app）/ 语义 role（div[role=dialog]）/ 动态 id（el-id-*）/
# 容器清单 class（el-select）四层祖先链 + 多命中按钮 ×2
# host 是 varchar(500)（SQLite 不校验长度、PG 报 DataError）：属性值不加引号压长度，
# 截断验证的 12 个命中另立一页（塞进主夹具必超 500）
_DETAIL_HTML = (
    '<html><body>'
    '<div id=app><div role=dialog><div id=el-id-123-4567><div class=el-select>'
    '<button id=del-btn class=danger name=del title=删除按钮>删除记录</button>'
    '</div></div></div></div>'
    '<button class=item>甲</button><button class=item>乙</button>'
    '</body></html>'
)
DETAIL_PAGE = 'data:text/html;charset=utf-8,' + urllib.parse.quote(_DETAIL_HTML)
# 截断页：12 个同名命中（最短标签，data: URL 221 ≤ 500）
_MULTI_HTML = '<b>m</b>' * 12
MULTI_PAGE = 'data:text/html;charset=utf-8,' + urllib.parse.quote(_MULTI_HTML)


class HitDetailTempBrowserTest(TestCase):
    """停录形态命中详情（真实 headless；与 probe_steps 同通道）。"""

    def setUp(self):
        self.user = User.objects.create_user(username='u', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=DETAIL_PAGE, status='stopped',
            created_by=self.user)

    def _mk(self, seq, value, action='click'):
        return RecordStep.objects.create(session=self.session, seq=seq, action=action,
                                         method='css selector', value=value)

    def test_detail_structure_and_ancestor_annotation(self):
        """绿态：属性树齐全 + 祖先链 5 层 + 稳定特征标注（容器 class/动态 id 不标/稳定 id/role）"""
        s1 = self._mk(1, '#del-btn')
        s2 = self._mk(2, '.item')
        s3 = self._mk(3, '#missing')
        out = probe_steps(self.session, [s1, s2, s3])
        by_step = {r['step_id']: r for r in out['results']}

        r1 = by_step[s1.id]
        self.assertEqual(r1['hit_count'], 1)
        detail = r1['detail']
        self.assertIsNotNone(detail)
        self.assertEqual(detail['total'], 1)
        self.assertFalse(detail['truncated'])
        hit = detail['hits'][0]
        self.assertEqual(hit['tag'], 'button')
        self.assertEqual(hit['id'], 'del-btn')
        self.assertEqual(hit['classes'], ['danger'])
        self.assertEqual(hit['text'], '删除记录')
        self.assertEqual(hit['attrs'].get('name'), 'del')
        self.assertEqual(hit['attrs'].get('title'), '删除按钮')
        self.assertNotIn('value', hit['attrs'])  # 敏感边界：不碰值
        anc = hit['ancestors']
        self.assertEqual(len(anc), 5)  # 上限 5 层（body 为止）
        self.assertEqual(anc[0]['stable_kind'], 'container_class')  # el-select 容器清单 class
        self.assertEqual(anc[1]['id'], 'el-id-123-4567')
        self.assertIsNone(anc[1]['stable_kind'])  # 动态 id 不标
        self.assertEqual(anc[2]['stable_kind'], 'role')  # div[role=dialog]
        self.assertEqual(anc[3]['id'], 'app')
        self.assertEqual(anc[3]['stable_kind'], 'id')  # 非动态 id
        self.assertIsNone(anc[4]['stable_kind'])  # body 无特征

        # 黄态多命中：逐个列出
        r2 = by_step[s2.id]
        self.assertEqual(r2['hit_count'], 2)
        self.assertEqual(len(r2['detail']['hits']), 2)
        self.assertEqual([h['text'] for h in r2['detail']['hits']], ['甲', '乙'])
        self.assertFalse(r2['detail']['truncated'])

        # 红态：无详情
        r3 = by_step[s3.id]
        self.assertEqual(r3['hit_count'], 0)
        self.assertIsNone(r3['detail'])

    def test_detail_hits_capped_at_10(self):
        """>10 命中：hits 仅前 10 个，total 记真实数，truncated=True"""
        self.session.host = MULTI_PAGE  # 截断夹具单独一页（12 个 <b>）
        self.session.save(update_fields=['host'])
        s = self._mk(1, 'b')
        out = probe_steps(self.session, [s])
        detail = out['results'][0]['detail']
        self.assertEqual(detail['total'], 12)
        self.assertEqual(len(detail['hits']), 10)
        self.assertTrue(detail['truncated'])

    def test_injection_failure_degrades_to_none(self):
        """采集器注入/evaluate 失败 → detail=None 降级，命中数不受影响、端点不炸"""
        s = self._mk(1, '#del-btn')
        with patch('apps.ui_auto.services.locator_probe._selector_chain_js',
                   return_value='throw new Error("boom")'):
            out = probe_steps(self.session, [s])
        r = out['results'][0]
        self.assertEqual(r['hit_count'], 1)
        self.assertIsNone(r['detail'])


class HitDetailEndpointTest(TestCase):
    """端点透传：probe-locator 响应带 detail（逐步/批量同构）。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='u', password='12345')
        self.project = Project.objects.create(name='P', owner=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='S', host=DETAIL_PAGE, status='stopped',
            created_by=self.user)
        self.client.force_authenticate(user=self.user)

    def test_single_step_response_carries_detail(self):
        step = RecordStep.objects.create(session=self.session, seq=1, action='click',
                                         method='css selector', value='#del-btn')
        resp = self.client.post(f'/api/v1/ui/record-sessions/{self.session.id}/probe-locator/',
                                {'step_id': step.id}, format='json')
        self.assertEqual(resp.status_code, 200)
        data = resp.data['data']
        self.assertEqual(data['hit_count'], 1)
        self.assertIsNotNone(data['detail'])
        self.assertEqual(data['detail']['hits'][0]['id'], 'del-btn')

    def test_batch_response_carries_detail_per_result(self):
        RecordStep.objects.create(session=self.session, seq=1, action='click',
                                  method='css selector', value='.item')
        RecordStep.objects.create(session=self.session, seq=2, action='click',
                                  method='css selector', value='#missing')
        resp = self.client.post(f'/api/v1/ui/record-sessions/{self.session.id}/probe-locator/',
                                {}, format='json')
        self.assertEqual(resp.status_code, 200)
        results = resp.data['data']['results']
        self.assertEqual(len(results[0]['detail']['hits']), 2)  # 黄态两命中
        self.assertIsNone(results[1]['detail'])  # 红态 None


class HitDetailRecordingPathTest(TestCase):
    """录制路径 _count_hits：命中时 detail 经采集器扩展（泵内执行，MagicMock 验证接线）。"""

    def test_count_hits_carries_detail_when_hit(self):
        svc = RecordSessionService()
        page = MagicMock(name='page')
        page.url = 'http://x.com/'
        loc = page.locator.return_value
        loc.count.return_value = 1
        out = svc._count_hits(page, {'method': 'css selector', 'value': '#a',
                                     'elem_index': 0, 'frame_chain': []})
        self.assertEqual(out['hit_count'], 1)
        self.assertIn('detail', out)
        # 采集器注入 + nth(0) 采集各 evaluate 一次
        self.assertTrue(loc.page.evaluate.called)
        self.assertTrue(loc.nth.return_value.evaluate.called)

    def test_count_hits_no_detail_when_miss(self):
        svc = RecordSessionService()
        page = MagicMock(name='page')
        page.url = 'http://x.com/'
        page.locator.return_value.count.return_value = 0
        out = svc._count_hits(page, {'method': 'css selector', 'value': '#a',
                                     'elem_index': 0, 'frame_chain': []})
        self.assertEqual(out['hit_count'], 0)
        self.assertIsNone(out['detail'])
