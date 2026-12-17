import json
import os
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from apps.core.models import Project
from apps.core.tests.factories import create_supervisor
from .expert_models import ExpertOpinion, ExpertOpinionRevision, ExpertReview
from .models import KnowledgeArticle, PmState


class ExpertMaterialsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = create_supervisor('materials-supervisor')
        cls.member = users.create_user('materials-member')
        cls.other = users.create_user('materials-operator')
        cls.project = Project.objects.create(owner=cls.owner, name='支付测试')
        cls.project.members.add(cls.member, cls.other)
        cls.foreign = Project.objects.create(owner=cls.other, name='其他项目')

    def setUp(self):
        self.client.force_login(self.member)
        self.base = f'/api/v1/mgmt/{self.project.pk}/expert/'

    def index(self, **params):
        response = self.client.get(self.base + 'materials/', params)
        self.assertEqual(response.status_code, 200, f'材料索引返回 HTTP {response.status_code}')
        return response.json()['data']

    def article(self, title, **options):
        fields = {'project': self.project, 'category': '专家意见', 'status': 'published'}
        return KnowledgeArticle.objects.create(title=title, **(fields | options))

    def source(self, article):
        response = self.client.get(self.base + 'sources/')
        return next(row for row in response.json()['data']['results']
                    if row['kind'] == 'article' and row['id'] == str(article.pk))

    def revision(self, title, source, *, author=None, decision=None, quote='意见原话', visibility='project'):
        author = author or self.member
        opinion = ExpertOpinion.objects.create(project=self.project, created_by=author)
        row = ExpertOpinionRevision.objects.create(
            opinion=opinion, version=1, title=title, original_text=quote, expert_role='财务专家',
            product='订单', requirement='退款', version_scope='2.1', source_section='处理条件',
            source_kind=source['kind'], source_id=source['id'], source_version=source.get('version', ''),
            visibility=visibility, created_by=author,
        )
        if decision:
            ExpertReview.objects.create(revision=row, decision=decision, reason='已核对', conclusion='留档',
                                       created_by=self.owner)
        return row

    def post_meeting(self, source, *, status=201, **extra):
        response = self.client.post(self.base + 'opinions/', {
            'title': '退款次数', 'expert_role': '财务专家', 'product': '订单', 'requirement': '退款',
            'version_scope': '2.1', 'original_text': '重复申请只退款一次', 'source': source, **extra,
        }, content_type='application/json')
        self.assertEqual(response.status_code, status, response.content[:400])
        return response.json()['data']

    def test_zero_opinions_lists_visible_expert_article_and_editable_source_details(self):
        self.assertEqual(self.index()['source_count'], 0)
        article = self.article('重复退款说明', content='第 1 段\n第 2 段', expert_name='陈老师', client_name='甲方')
        self.article('只在目录中', category='测试实践')
        self.article('同分类草稿', status='draft')
        self.article('其他项目付款', project=self.foreign)
        data = self.index()
        self.assertEqual((data['total'], data['source_count'], data['pending_count']), (2, 2, 0))
        self.assertTrue(data['can_write'])
        self.assertTrue(data['can_manage'])
        row = next(row for row in data['results'] if row['article_id'] == article.pk)
        self.assertEqual((row['kind'], row['article_id'], row['id']), ('article', article.pk, str(article.pk)))
        self.assertEqual((row['status'], row['opinions'], row['pending_count']), ('unstarted', [], 0))
        self.assertEqual((row['original_text'], row['expert_name'], row['client_name']), ('第 1 段\n第 2 段', '陈老师', '甲方'))
        self.assertEqual(row['version'], self.source(article)['version'])
        self.assertEqual([c['id'] for c in row['review_eligibility']['candidates']], [self.owner.pk])
        self.assertEqual(self.index(q='第 2 段')['total'], 1)
        self.assertEqual(self.index(status='pending')['total'], 0)
        self.client.force_login(self.owner)
        self.assertTrue(self.index(q='同分类草稿')['results'][0]['can_edit_article'])

    def test_mirror_can_open_article_but_cannot_be_an_opinion_source(self):
        mirror = self.article('外部导入', source_ref='tdsp:1:38', content='可见知识副本')
        self.client.force_login(self.owner)
        row, = self.index()['results']
        self.assertEqual((row['article_id'], row['original_text']), (mirror.pk, '可见知识副本'))
        self.assertFalse(row['can_edit_article'])
        self.assertFalse(row['review_eligibility']['candidates'])
        self.assertTrue(row['review_eligibility']['reason'])
        self.assertNotIn(mirror.source_ref, str(row))

    def test_group_other_categories_and_match_only_visible_latest_quotes_with_global_counts(self):
        approved = self.source(self.article('退款重试', category='验收规范', content='条款全文'))
        pending = self.revision('幂等条件', approved, quote='发票作废后再次提交')
        self.revision('第二项', approved, decision='clarify')
        self.revision('内部校核', approved, author=self.other, quote='秘密条件', visibility='restricted')
        self.article('待登记')
        another = self.source(self.article('积分规则', category='验收规范'))
        self.revision('积分处置', another, decision='adopted')
        clarify = self.source(self.article('待确认文档'))
        self.revision('澄清', clarify, decision='clarify')
        self.revision('旧词', clarify, quote='历史独占词')
        old = ExpertOpinionRevision.objects.get(title='旧词')
        old.pk = None
        old.version, old.title, old.original_text = 2, '二版', '当前依据'
        old.save()
        ExpertReview.objects.create(revision=old, decision='rejected', reason='重复', conclusion='关闭')
        data = self.index(q='发票作废', status='pending')
        self.assertEqual((data['total'], data['source_count'], data['pending_count']), (1, 4, 1))
        row, = data['results']
        self.assertEqual((row['title'], row['pending_count'], len(row['opinions'])), ('退款重试', 1, 2))
        op = next(r for r in row['opinions'] if r['id'] == pending.opinion_id)
        self.assertEqual([c['id'] for c in op['review_eligibility']['candidates']], [self.owner.pk])
        self.assertEqual(self.index(q='历史独占词')['total'], 0)
        self.assertEqual(self.index(q='秘密条件')['total'], 0)
        self.assertEqual([r['title'] for r in self.index(status='clarify')['results']], ['待确认文档'])
        self.assertEqual([r['title'] for r in self.index(status='decided')['results']], ['积分规则'])
        self.assertEqual([r['title'] for r in self.index(status='unstarted')['results']], ['待登记'])
        self.client.force_login(self.owner)
        management, = self.index(q='秘密条件')['results']
        self.assertEqual(management['pending_count'], 2)
        self.assertFalse(management['review_eligibility']['candidates'])

    def test_unconfirmed_meetings_do_not_merge_and_selected_meeting_accepts_more_opinions(self):
        source = {'kind': 'meeting', 'id': '每周例会', 'version': '2026-12-02', 'section': '费用'}
        first = self.post_meeting(source)
        second = self.post_meeting(source)
        third = self.post_meeting(source | {'opinion': first['id'], 'section': '重复支付'})
        self.post_meeting(source | {'version': '2026-12-03', 'opinion': first['id']}, status=409)
        self.post_meeting(source | {'opinion': first['id'], 'id': '冒名会议'}, status=409)
        rows = self.index()['results']
        self.assertEqual(len({r['key'] for r in rows}), 2)
        groups = {frozenset(o['id'] for o in row['opinions']) for row in rows}
        self.assertEqual(groups, {frozenset([first['id'], third['id']]), frozenset([second['id']])})
        target = next(row for row in rows if len(row['opinions']) == 2)
        self.assertIn(target['origin_opinion'], [first['id'], third['id']])
        self.assertEqual((target['id'], target['version'], target['original_text_kind']),
                         ('每周例会', '2026-12-02', 'opinion_excerpt'))

    def test_locate_paginates_consistently_and_rejects_hidden_and_foreign_references(self):
        for title in ('A', 'B', 'C'):
            self.article(title)
        pending = self.revision('周会', {'kind': 'meeting', 'id': '本期会议'})
        private = self.revision('秘密', {'kind': 'meeting', 'id': '秘密会议'}, author=self.other, visibility='restricted')
        foreign = ExpertOpinion.objects.create(project=self.foreign, created_by=self.other)
        first = self.index(page_size=1)
        self.assertEqual((first['source_count'], first['total'], len(first['results'])), (4, 4, 1))
        found = self.index(page_size=1, opinion=pending.opinion_id)
        self.assertEqual(found['results'][0]['opinions'][0]['id'], pending.opinion_id)
        self.assertEqual(found['results'], self.index(page=found['page'], page_size=1)['results'])
        for ref in (private.opinion_id, foreign.pk, 2**62):
            response = self.client.get(self.base + 'materials/', {'opinion': ref})
            self.assertEqual(response.status_code, 404)
            self.post_meeting({'kind': 'meeting', 'id': '秘密会议', 'opinion': ref}, status=404)
        for params in ({'page': '-1'}, {'status': 'unknown'}, {'opinion': '1e2'}):
            self.assertEqual(self.client.get(self.base + 'materials/', params).status_code, 400)

    def test_linked_meeting_loses_search_and_deep_link_access_when_original_becomes_restricted(self):
        source = {'kind': 'meeting', 'id': '共享会议', 'version': '2026-11-01'}
        anchor = self.post_meeting(source)
        self.client.force_login(self.other)
        linked = self.post_meeting(source | {'opinion': anchor['id']}, original_text='关联会议独有文字')
        self.client.force_login(self.member)
        response = self.client.post(self.base + f"opinions/{anchor['id']}/revisions/", {
            'revision': 1, 'visibility': 'restricted', 'change_note': '范围调整',
        }, content_type='application/json')
        self.assertEqual(response.status_code, 201, response.content[:400])
        self.client.force_login(self.other)
        self.assertEqual((self.index(q='关联会议独有文字')['total'], self.index()['pending_count']), (0, 0))
        self.assertEqual(self.client.get(self.base + f"opinions/{linked['id']}/", {'revision': 1}).status_code, 404)
        self.assertEqual(self.client.get(self.base + 'materials/', {'opinion': linked['id']}).status_code, 404)
        self.post_meeting(source | {'opinion': linked['id']}, status=404)

    def test_pm_document_uses_visible_quotes_and_disappears_when_remote_access_changes(self):
        self.enterContext(patch.dict(os.environ, {'QUALITY_TDSP_URL': 'https://docs.example.test',
            'QUALITY_SOURCE_MAP': json.dumps({str(self.project.pk): {'tdsp': 8}})}))
        doc = {'type': 'PLAN', 'version': 7, 'label': '核算计划', 'sourceRef': 'tdsp:8:17',
               'sourceRevisionId': 7, 'status': 'APPROVED', 'sourceLabel': '第七次修订',
               'linkedAt': '2026-12-02T08:20:00Z'}
        state = PmState.objects.create(project=self.project, revision=1, code='MATERIALS', state={'project': {
            'classification': 'INTERNAL', 'stages': [{'id': 'stage', 'docs': [doc]}]}})
        source, = self.client.get(self.base + 'sources/').json()['data']['results']
        empty, = self.index(status='unstarted')['results']
        self.assertEqual((empty['version_label'], empty['original_text'], empty['original_text_kind']),
                         ('第七次修订', '', 'source_reference'))
        self.assertEqual(empty['source_updated_at'], '2026-12-02T08:20:00+00:00')
        op = self.revision('核算意见', source, quote='第七节的核算下限')
        row, = self.index(q='核算下限')['results']
        self.assertEqual((row['kind'], row['id'], row['title']), ('pm_document', source['id'], '核算计划'))
        self.assertIsNone(row['article_id'])
        self.assertEqual((row['section'], row['original_text']), ('处理条件', '第七节的核算下限'))
        doc['visibility'] = 'RESTRICTED'
        state.save()
        self.assertEqual(self.index()['source_count'], 0)
        self.assertEqual(self.client.get(self.base + 'materials/', {'opinion': op.opinion_id}).status_code, 404)

    def test_archive_lists_the_originals_but_disables_registration_and_pending_reviews(self):
        article = self.article('历史资料')
        self.revision('留待处理', self.source(article))
        state = PmState.objects.create(project=self.project, revision=1, code='MATERIALS', state={'project': {'archived': True}})
        data = self.index()
        self.assertTrue(data['read_only'])
        row, = data['results']
        self.assertEqual(row['pending_count'], 1)
        for item in [row, *row['opinions']]:
            self.assertEqual(item['review_eligibility']['candidates'], [])
            self.assertIn('归档', item['review_eligibility']['reason'])
        state.state['project']['classification'] = 'CONTROLLED'
        state.save()
        self.assertEqual(self.client.get(self.base + 'materials/').status_code, 403)

    def test_materials_loads_a_page_with_one_batch_of_source_and_reviewer_queries(self):
        source = self.source(self.article('第一份材料'))
        self.revision('第一条意见', source)
        with CaptureQueriesContext(connection) as one:
            self.index()
        for i in range(16):
            self.revision(f'规则 {i}', self.source(self.article(f'材料 {i}')))
        with CaptureQueriesContext(connection) as many:
            data = self.index(page_size=12)
        self.assertEqual((data['total'], data['pending_count'], len(data['results'])), (17, 17, 12))
        self.assertLessEqual(len(many), len(one) + 1)

    def test_reference_preflight_and_subsequent_writes_apply_original_meeting_visibility(self):
        source = {'kind': 'meeting', 'id': '核价会', 'version': '第 4 次'}
        anchor = self.post_meeting(source, visibility='restricted')
        self.client.force_login(self.other)
        params = {'source_kind': 'meeting', 'source_id': source['id'], 'origin_opinion': anchor['id']}
        self.assertEqual(self.client.get(self.base + 'review-eligibility/', params).status_code, 404)
        self.post_meeting(source | {'opinion': anchor['id']}, status=404)
        self.client.force_login(self.member)
        response = self.client.get(self.base + 'review-eligibility/', params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([c['id'] for c in response.json()['data']['candidates']], [self.owner.pk])
        linked = self.post_meeting(source | {'opinion': anchor['id']}, visibility='project')
        self.assertEqual(linked['visibility'], 'restricted')
        response = self.client.post(self.base + f"opinions/{linked['id']}/revisions/", {
            'revision': 1, 'change_note': '补充说明', 'visibility': 'project',
        }, content_type='application/json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['data']['visibility'], 'restricted')
        group, = self.index()['results']
        self.assertEqual((group['origin_opinion'], group['pending_count']), (anchor['id'], 2))
