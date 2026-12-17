import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connections
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature

from apps.core.tests.factories import create_supervisor
from apps.core.models import PlatformAccount, Project
from .expert_models import ExpertOpinion, ExpertOpinionRevision, ExpertReview
from .factory_models import FactoryRecipe
from .models import KnowledgeArticle, ManagedTestCase, PmCommand, PmEvidence, PmState, TestPlan, TodoItem


class ExpertWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = create_supervisor('knowledge-owner')
        cls.member = users.create_user('tester')
        cls.other_member = users.create_user('other-tester')
        cls.outsider = users.create_user('outside')
        cls.staff = users.create_user('reviewer', is_staff=True)
        cls.supervisor = create_supervisor('project-supervisor')
        cls.project = Project.objects.create(owner=cls.owner, name='测试项目')
        cls.project.members.add(cls.member, cls.other_member, cls.supervisor)
        cls.other_project = Project.objects.create(owner=cls.outsider, name='其他项目')
        cls.case = ManagedTestCase.objects.create(
            project=cls.project, case_id='TC-EXPERT', name='取消订单', status='passed',
            steps=['重复取消'], expected='只退款一次', created_by=cls.member,
        )

    def setUp(self):
        self.client.force_login(self.member)
        self.base = f'/api/v1/mgmt/{self.project.pk}/expert/'

    def configure_pm_source(self, stage):
        return self.enterContext(patch.dict(os.environ, {
            'QUALITY_TDSP_URL': 'https://documents.example.test',
            'QUALITY_SOURCE_MAP': json.dumps({str(self.project.pk): {'tdsp': stage}}),
        }))

    def get(self, path='', *, status=200, **params):
        response = self.client.get(self.base + path, params)
        self.assertEqual(response.status_code, status, response.content)
        return response.json()['data']

    def post(self, path, data, status=201):
        response = self.client.post(self.base + path, data, content_type='application/json')
        self.assertEqual(response.status_code, status, response.content)
        return response.json()['data']

    def register(self, status=201, **extra):
        return self.post('opinions/', {
            'title': '订单取消与退款', 'original_text': '原话：重复取消可能重复退款',
            'expert_role': '支付评审专家', 'requirement': 'REQ-23', 'product': '商城',
            'version_scope': '2.3', 'module': '订单',
            'source': {'kind': 'meeting', 'id': '支付评审', 'section': '议题 3'},
            **extra,
        }, status)

    def review(self, opinion, status=201, **extra):
        return self.post(f"opinions/{opinion['id']}/reviews/", {
            'revision': opinion['revision'], 'decision': 'adopted', 'reason': '与计费规则一致',
            'conclusion': '应验证退款只执行一次', **extra,
        }, status)

    def targets(self, kind):
        return self.get('targets/', kind=kind)['results']

    def link(self, opinion, target, status=201):
        return self.post(f"opinions/{opinion['id']}/links/", {
            'revision': opinion['revision'], 'target': {key: target[key] for key in ('kind', 'id', 'version')},
        }, status)

    def asset(self, category, *, status=201, **extra):
        details = {
            'defect': {'trigger': '发送重复请求', 'reproduction': '最小测试订单', 'fix_version': '2.3', 'assertion': '单次退款'},
            'contract': {'compatibility': '保留老字段', 'permissions': '验证个人订单可见性', 'idempotency': '复用请求编号', 'errors': '确认错误结构'},
            'environment': {'symptom': '入口不可用', 'diagnosis': '核对实际运行版本', 'steps': '联系环境维护人'},
            'recipe': {'precondition': '已支付订单', 'environment': 'QA', 'inputs': '测试账号', 'outputs': '订单编号', 'cleanup': '按运行编号清理'},
            'risk': {'trigger': '发生重复取消', 'mitigation': '验证退款次数'},
            'checklist': {'checks': '检查退款流水与账务记录'},
        }
        return self.post('assets/', {
            'category': category, 'title': '已整理的测试经验', 'summary': '一段脱敏摘要',
            'module': '订单', 'product': '商城', 'version_scope': '2.3', 'details': details[category],
            **extra,
        }, status)

    def test_decisions_conflict_and_immutable_original_revisions(self):
        base = self.register()
        other = self.register(original_text='原话：按照状态跳过取消')
        self.review(base, status=403)
        self.link(base, self.targets('case')[0], status=409)
        self.client.force_login(self.owner)
        conflict = self.post('conflicts/', {
            'opinions': [base['id'], other['id']], 'rationale': '需要统一重复请求验收口径',
        })
        self.review(base, decision='partial', conclusion='保留退款次数断言')
        self.review(other, decision='rejected', conclusion='跳过会掩盖重复扣款')
        self.review(base, status=409)
        detail = self.get(f"opinions/{base['id']}/")
        self.assertEqual(detail['original_text'], '原话：重复取消可能重复退款')
        self.assertEqual(detail['review']['decision'], 'partial')
        self.assertEqual(detail['review']['conclusion'], '保留退款次数断言')
        self.assertEqual(detail['conflict']['id'], conflict['id'])
        opposing = next(p for p in detail['conflict']['opinions'] if p['id'] == other['id'])
        self.assertEqual(opposing['decision'], 'rejected')
        self.assertEqual(opposing['original_text'], other['original_text'])
        path = f"opinions/{base['id']}/revisions/"
        second = self.post(path, {'revision': 1, 'change_note': '专家澄清条件', 'original_text': '只讨论已支付订单'})
        self.assertEqual(second['revision'], 2)
        self.assertIsNone(second['review'])
        first = self.get(f"opinions/{base['id']}/", revision=1)
        self.assertEqual(first['original_text'], '原话：重复取消可能重复退款')
        self.assertEqual(first['review']['decision'], 'partial')
        self.post(path, {'revision': 1, 'change_note': '过期编辑'}, 409)

    def test_only_active_participating_business_supervisors_can_sign(self):
        PlatformAccount.objects.filter(user=self.owner).update(role=PlatformAccount.Role.TESTER)
        self.supervisor.first_name = '许宁'
        self.supervisor.save(update_fields=['first_name'])
        outsider_supervisor = create_supervisor('view-only-supervisor')
        inactive = create_supervisor('inactive-supervisor')
        get_user_model().objects.filter(pk=inactive.pk).update(is_active=False)
        staff_tester = get_user_model().objects.create_user('staff-tester', is_staff=True)
        PlatformAccount.objects.create(user=staff_tester, role=PlatformAccount.Role.TESTER)
        self.project.members.add(inactive, staff_tester)
        expected = [{'id': self.supervisor.pk, 'name': '许宁'}]
        eligibility = self.get('review-eligibility/', source_kind='meeting')
        self.assertEqual(eligibility, {'candidates': expected, 'reason': ''})
        opinion = self.register()
        self.assertEqual(opinion['review_eligibility'], eligibility)
        self.assertEqual(opinion['registrar'], {'id': self.member.pk, 'name': 'tester'})
        self.assertEqual(opinion['version_author'], opinion['registrar'])
        route = f"opinions/{opinion['id']}/"
        for user in (self.owner, staff_tester):
            self.client.force_login(user)
            self.assertFalse(self.get(route)['can_review'])
            self.review(opinion, status=403)
        self.client.force_login(self.staff)
        self.get(route, status=404)
        self.register(status=404)
        self.client.force_login(outsider_supervisor)
        # 主管可查看全部项目信息，但未参与本项目时不能签署。
        self.assertFalse(self.get(route)['can_review'])
        self.review(opinion, status=403)
        self.client.force_login(self.supervisor)
        self.assertTrue(self.get(route)['can_review'])
        signed = self.review(opinion)
        self.assertEqual(signed['review']['reviewer'], expected[0])
        self.assertEqual(signed['review']['reviewer_role'], 'supervisor')
        self.review(opinion, status=409)
        PlatformAccount.objects.filter(user=self.supervisor).update(role=PlatformAccount.Role.TESTER)
        self.assertEqual(self.get(route)['review']['reviewer_role'], 'supervisor')
        self.assertFalse(self.get(route)['can_review'])

    def test_create_and_review_recheck_after_project_membership_changes(self):
        self.client.force_login(self.owner)
        self.assertEqual([p['id'] for p in self.get('review-eligibility/', source_kind='meeting')['candidates']],
                         [self.supervisor.pk])
        self.project.members.remove(self.supervisor)
        blocked = self.get('review-eligibility/', source_kind='meeting')
        self.assertEqual(blocked['candidates'], [])
        self.assertIn('测试主管', blocked['reason'])
        self.register(status=409)
        self.assertFalse(ExpertOpinion.objects.filter(project=self.project).exists())
        self.project.members.add(self.supervisor)
        pending = self.register()
        PlatformAccount.objects.filter(user=self.supervisor).update(role=PlatformAccount.Role.TESTER)
        self.client.force_login(self.supervisor)
        route = f"opinions/{pending['id']}/"
        self.assertEqual(self.get(route)['review_eligibility']['candidates'], [])
        self.review(pending, status=403)
        self.assertFalse(ExpertReview.objects.exists())
        PlatformAccount.objects.filter(user=self.supervisor).update(role=PlatformAccount.Role.SUPERVISOR)
        self.assertTrue(self.get(route)['can_review'])
        self.review(pending)

    def test_revision_excludes_original_registrar_and_replacement_author(self):
        self.client.force_login(self.supervisor)
        first = self.register()
        self.client.force_login(self.owner)
        self.review(first, decision='clarify')
        path = f"opinions/{first['id']}/"
        query = {'source_kind': 'meeting', 'opinion': first['id']}
        self.assertEqual(self.get('review-eligibility/', **query)['candidates'], [])
        change = {'revision': 1, 'change_note': '补充退款边界'}
        self.post(path + 'revisions/', change, status=409)
        self.assertEqual(ExpertOpinionRevision.objects.filter(opinion_id=first['id']).count(), 1)
        alternate = create_supervisor('independent')
        self.project.members.add(alternate)
        second = self.post(path + 'revisions/', change)
        expected = [{'id': alternate.pk, 'name': alternate.username}]
        self.assertEqual(second['review_eligibility']['candidates'], expected)
        self.assertEqual(second['registrar']['id'], self.supervisor.pk)
        self.assertEqual(second['version_author']['id'], self.owner.pk)
        old = self.get(path, revision=1)
        self.assertEqual(old['version_author']['id'], self.supervisor.pk)
        self.assertEqual(old['review']['reviewer']['id'], self.owner.pk)
        for user in (self.supervisor, self.owner):
            self.client.force_login(user)
            self.review(second, status=403)
        self.client.force_login(alternate)
        self.review(first, status=409)
        self.review(second, decision='rejected')
        self.client.force_login(self.other_member)
        self.get('review-eligibility/', **query)
        self.review(second, status=403)

    def test_preflight_checks_source_version_visibility_and_project_archive(self):
        article = KnowledgeArticle.objects.create(project=self.project, title='依据', status='published')
        source, = self.get('sources/')['results']
        args = {'source_kind': 'article', 'source_id': source['id'], 'source_version': source['version']}
        restricted = self.get('review-eligibility/', visibility='restricted', **args)
        self.assertCountEqual([p['id'] for p in restricted['candidates']], [self.owner.pk, self.supervisor.pk])
        opinion = self.register(source={**source, 'section': '章节'})
        article.content = '依据已修订'
        article.save(update_fields=['content'])
        self.client.force_login(self.supervisor)
        self.get('review-eligibility/', **args, status=409)
        path = f"opinions/{opinion['id']}/"
        stale = self.get(path)
        self.assertFalse(stale['can_review'])
        self.assertEqual(stale['review_eligibility']['candidates'], [])
        self.review(opinion, status=409)
        article.status = 'draft'
        article.save(update_fields=['status'])
        self.get(path)
        self.get('review-eligibility/', **args, status=409)
        self.client.force_login(self.other_member)
        self.get(path, status=404)
        self.get('review-eligibility/', **args, status=404)
        self.client.force_login(self.owner)
        current, = self.get('sources/')['results']
        inherited = self.get('review-eligibility/', source_kind='article', source_id=current['id'])
        self.assertEqual([person['id'] for person in inherited['candidates']], [self.supervisor.pk])
        self.register(source={**current, 'section': '章节'}, visibility='project')
        PmState.objects.create(project=self.project, revision=1, code='POLICY-ARCHIVED',
                               state={'project': {'archived': True}})
        blocked = self.get('review-eligibility/', source_kind='meeting')
        self.assertIn('归档', blocked['reason'])
        self.assertEqual(blocked['candidates'], [])
        self.assertFalse(self.get(path)['can_revise'])
        self.register(status=409)

    def test_historical_reviews_preserve_the_original_signer_without_assigning_a_role(self):
        opinion = self.register()
        revision = ExpertOpinionRevision.objects.get(opinion_id=opinion['id'])
        ExpertReview.objects.create(revision=revision, created_by=self.other_member, decision='adopted',
                                    reason='当时的判断', conclusion='沿用原范围')
        detail = self.get(f"opinions/{opinion['id']}/")
        self.assertEqual(detail['review']['reviewer'], {'id': self.other_member.pk, 'name': self.other_member.username})
        self.assertIsNone(detail['review']['reviewer_role'])
        self.assertEqual(detail['review']['conclusion'], '沿用原范围')

    def test_lost_creation_response_can_be_confirmed_without_duplicate_or_disclosure(self):
        key = str(uuid4())
        data = {'title': '回执核对', 'original_text': '须保留原话', 'expert_role': '客户专家',
                'requirement': 'R1', 'product': '订单', 'version_scope': 'v1',
                'source': {'kind': 'meeting', 'id': '复核会'}}
        def send(body):
            return self.client.post(self.base + 'opinions/', body, content_type='application/json',
                                    headers={'Idempotency-Key': key})
        receipt = f'receipts/{key}/'
        self.assertEqual(self.get(receipt), {'confirmed': False})
        self.assertEqual(send(data).status_code, 201)
        self.assertEqual(self.get(receipt), {'confirmed': True})
        self.assertEqual(send(data).json()['data'], {'already_saved': True})
        self.assertEqual(send(data | {'title': '不同申请'}).status_code, 409)
        self.assertEqual(ExpertOpinion.objects.filter(project=self.project).count(), 1)
        self.client.force_login(self.other_member)
        self.assertEqual(self.get(receipt), {'confirmed': False})

    def test_signed_identity_survives_account_rename_and_removal(self):
        opinion = self.register()
        self.client.force_login(self.supervisor)
        signed = self.review(opinion)['review']
        self.supervisor.first_name = '新名称'
        self.supervisor.save(update_fields=['first_name'])
        self.client.force_login(self.member)
        path = f"opinions/{opinion['id']}/"
        self.assertEqual(self.get(path)['review'], signed)
        PlatformAccount.objects.filter(user=self.supervisor).delete()
        self.supervisor.delete()
        self.assertEqual(self.get(path)['review'], signed)

    def test_restricting_a_meeting_source_limits_existing_reviewers_to_actual_readers(self):
        another = create_supervisor('another-member-supervisor')
        self.project.members.add(another)
        self.client.force_login(self.supervisor)
        source = {'kind': 'meeting', 'id': '客户会议', 'version': '2026-12-02', 'section': '退款'}
        meeting = self.register(source=source)
        self.client.force_login(self.member)
        proposal = {'source_kind': 'meeting', 'source_id': source['id'], 'origin_opinion': meeting['id']}
        self.assertEqual(len(self.get('review-eligibility/', **proposal)['candidates']), 3)
        opinion = self.register(source={**source, 'opinion': meeting['id']})
        self.client.force_login(self.supervisor)
        self.post(f"opinions/{meeting['id']}/revisions/", {
            'revision': 1, 'change_note': '会议资料限指定办理人', 'visibility': 'restricted',
        })
        current = self.get(f"opinions/{opinion['id']}/")
        self.assertCountEqual([p['id'] for p in current['review_eligibility']['candidates']],
                              [self.owner.pk, self.supervisor.pk, another.pk])
        self.assertTrue(current['can_review'])
        self.client.force_login(another)
        self.get('review-eligibility/', **proposal)
        self.client.force_login(self.other_member)
        self.get('review-eligibility/', **proposal, status=404)
        self.review(opinion, status=404)
        self.client.force_login(self.supervisor)
        self.review(opinion)

    def test_meeting_version_change_identifies_linked_cases_and_supplies_the_new_source(self):
        source = {'kind': 'meeting', 'id': '退款会', 'version': '12月1日', 'section': '退款'}
        anchor = self.register(source=source)
        derived = self.register(source={**source, 'opinion': anchor['id']})
        self.client.force_login(self.owner)
        self.review(derived)
        self.link(derived, self.targets('case')[0])
        revised_source = {**source, 'id': '退款复议会', 'version': '12月3日'}
        updated = self.post(f"opinions/{anchor['id']}/revisions/", {
            'revision': 1, 'source': revised_source, 'change_note': '依据增加部分退款',
        })
        row, = self.get('impacts/')['results']
        self.assertEqual((row['cause'], row['opinion']['id'], row['trigger_opinion']['id'],
                          row['trigger_opinion']['revision']), ('source', derived['id'], anchor['id'], 2))
        self.client.force_login(self.member)
        path = f"opinions/{derived['id']}/"
        current = self.get(path)
        self.assertTrue(current['source_changed'])
        self.assertEqual(current['current_source']['id'], revised_source['id'])
        self.assertEqual(current['current_source']['version'], revised_source['version'])
        self.assertEqual(current['current_source']['opinion'], updated['id'])
        result = self.post(path + 'revisions/', {'revision': 1, 'change_note': '核对新版会议',
            'source': {**current['current_source'], 'section': '退款'}})
        self.assertFalse(result['source_changed'])
        self.assertEqual(len(self.get('impacts/')['results']), 1)

    def test_supervisor_can_extract_only_a_project_checklist_from_their_signed_opinion(self):
        mine = self.register()
        others = self.register()
        self.client.force_login(self.owner)
        self.review(others)
        self.client.force_login(self.supervisor)
        signed = self.review(mine)
        self.assertTrue(signed['can_derive_checklist'])
        origin = {'id': mine['id'], 'revision': 1}
        self.asset('checklist', origin=origin)
        self.asset('risk', origin=origin)
        self.asset('checklist')
        self.asset('checklist', origin={'id': others['id'], 'revision': 1})
        self.asset('checklist', origin=origin, visibility='public', status=400)
        self.project.members.add(self.staff)
        self.client.force_login(self.staff)
        privileges = self.get(f"opinions/{mine['id']}/")
        self.assertTrue(privileges['can_link'])
        self.assertTrue(privileges['can_derive_asset'])
        self.asset('contract', origin=origin)
        self.link(mine, self.targets('case')[0])
        self.client.force_login(self.supervisor)
        PlatformAccount.objects.filter(user=self.supervisor).update(role=PlatformAccount.Role.TESTER)
        self.assertTrue(self.get(f"opinions/{mine['id']}/")['can_derive_checklist'])
        self.asset('checklist', origin=origin)
        self.asset('checklist', origin=origin, visibility='public', status=403)

    def test_source_permissions_are_inherited_and_rechecked_on_historical_reads(self):
        self.project.members.add(self.staff)
        article = KnowledgeArticle.objects.create(project=self.project, title='客户会议', content='客户材料')
        foreign = KnowledgeArticle.objects.create(project=self.other_project, title='其他项目', status='published')
        self.assertEqual(self.get('sources/')['results'], [])
        self.register_missing_article(article.pk)
        self.register_missing_article(foreign.pk)
        self.client.force_login(self.owner)
        source = self.get('sources/')['results'][0]
        restricted = self.register(source={**source, 'section': '2.1'}, visibility='project')
        self.assertEqual(restricted['visibility'], 'restricted')
        self.client.force_login(self.member)
        self.assertEqual(self.get('opinions/')['results'], [])
        self.get(f"opinions/{restricted['id']}/", status=404, revision=1)
        article.status = 'published'
        article.save(update_fields=['status'])
        self.get(f"opinions/{restricted['id']}/", status=404)
        source = self.get('sources/')['results'][0]
        ordinary = self.register(source={**source, 'section': '2.1'})
        self.assertEqual(ordinary['visibility'], 'project')
        article.status = 'draft'
        article.save(update_fields=['status'])
        self.get(f"opinions/{ordinary['id']}/", status=404, revision=1)
        self.client.force_login(self.owner)
        self.assertTrue(self.get(f"opinions/{ordinary['id']}/")['source_changed'])
        self.post(f"opinions/{ordinary['id']}/revisions/", {
            'revision': 1, 'change_note': '试图改绑', 'source': {'kind': 'meeting', 'id': '新建会议'},
        }, 409)
        article.delete()
        self.get(f"opinions/{ordinary['id']}/", status=404)

    def register_missing_article(self, article_id):
        self.post('opinions/', {
            'title': '外部意见', 'original_text': '客户输入', 'expert_role': '专家',
            'requirement': 'REQ', 'product': '商城', 'version_scope': '2.3',
            'source': {'kind': 'article', 'id': str(article_id), 'version': 'unverified', 'section': '2'},
        }, 404)

    def test_link_stays_historical_and_rule_change_reopens_case_and_plan(self):
        from .expert_assets import evidence_for_case

        opinion = self.register()
        case = self.targets('case')[0]
        self.client.force_login(self.owner)
        self.review(opinion)
        risk = self.asset('risk')
        checklist = self.asset('checklist')
        self.link(opinion, {**case, 'version': 'stale'}, status=409)
        self.link(opinion, {**case, 'id': 999_999}, status=404)
        other_case = ManagedTestCase.objects.create(project=self.other_project, case_id='OTHER-CASE', name='他处用例')
        self.link(opinion, {**case, 'id': other_case.pk}, status=404)
        linked_case = self.link(opinion, case)
        self.link(opinion, next(t for t in self.targets('risk') if t['id'] == risk['id']))
        self.link(opinion, next(t for t in self.targets('checklist') if t['id'] == checklist['id']))
        self.link(opinion, case, status=409)
        expected = [opinion['version_ref'], risk['version_ref'], checklist['version_ref']]
        saved_report = evidence_for_case(self.project, self.case.case_id, self.owner)
        self.assertCountEqual(saved_report, expected)
        self.assertEqual(evidence_for_case(self.other_project, self.case.pk, self.outsider), [])
        self.assertEqual(evidence_for_case(self.project, self.case.pk, self.outsider), [])
        plan = TestPlan.objects.create(project=self.project, name='回归', status='passed', case_ids=[self.case.pk])
        self.post(f"opinions/{opinion['id']}/revisions/", {'revision': 1, 'change_note': '退款规则调整'})
        self.assertEqual(evidence_for_case(self.project, self.case.pk, self.owner), [])
        self.assertCountEqual(saved_report, expected)
        self.case.refresh_from_db()
        plan.refresh_from_db()
        self.assertEqual((self.case.status, plan.status), ('draft', 'draft'))
        self.assertEqual(self.get(f"opinions/{opinion['id']}/", revision=1)['links'][0]['id'], linked_case['id'])
        todo = TodoItem.objects.get(project=self.project, todo_type='expert_review')
        self.assertEqual(todo.owner, self.member)
        self.assertNotIn('重复取消', json.dumps(todo.payload, ensure_ascii=False))
        self.client.force_login(self.member)
        impact = self.get('impacts/')['results'][0]
        self.assertEqual(impact['cause'], 'rule')
        generic = f'/api/v1/mgmt/{self.project.pk}/'
        self.assertEqual(self.client.post(generic + 'actions/complete/', {'id': todo.pk, 'review_note': '已阅读'},
                                          content_type='application/json').status_code, 403)
        self.assertEqual(self.client.delete(generic + f'todos/{todo.pk}/').status_code, 409)
        todo.refresh_from_db()
        self.assertEqual(todo.status, 'pending')
        self.post(f"impacts/{impact['id']}/resolve/", {'resolution': '已更新用例和验收断言'}, 403)
        self.client.force_login(self.owner)
        self.post(f"impacts/{impact['id']}/resolve/", {'resolution': '已更新用例和验收断言'}, 200)
        todo.refresh_from_db()
        self.assertEqual(todo.status, 'done')

    @patch('apps.api_test.contract_runner.send', return_value=(200, {'state': 'OPEN'}, None))
    @patch('apps.test_mgmt.delivery.health')
    def test_failed_contract_report_keeps_signed_opinion_after_both_reviews(self, health, send):
        from apps.api_test.contracts import apply_preview, create_preview, save_scenario
        from apps.api_test.test_contract_schema import contract, response
        from .delivery_models import DeliveryEnvironment, TestSubmission

        root = f'/api/v1/mgmt/{self.project.pk}/'
        self.client.force_login(self.owner)
        opinion = self.register()
        self.review(opinion, status=403)  # 登记者即使是主管也不能自签
        self.client.force_login(self.supervisor)
        signed = self.review(opinion)
        self.assertEqual(signed['review']['reviewer']['id'], self.supervisor.pk)
        target, = self.targets('case')
        self.link(opinion, target)

        base = 'https://orders.example.test'
        sha = 'a' * 40
        env = DeliveryEnvironment.objects.create(project=self.project, name='订单 QA', target='qa', access_url=base)
        sub = TestSubmission.objects.create(project=self.project, environment=env, title='订单送测', status='ready',
                                            requested_sha=sha, actual_sha=sha, access_url=base)
        env.current_submission = sub
        env.save(update_fields=['current_submission'])
        self.enterContext(patch.dict(os.environ, {
            'QUALITY_DELIVERY_APPROVALS': json.dumps({str(self.project.pk): {'targets': {'qa': {
                'access_url': base, 'health_url': base + '/version'}}}}),
            'QUALITY_HTTP_TARGETS': json.dumps({str(self.project.pk): {base + '/orders': ['GET']}}),
        }))
        health.return_value = 'ready', sha
        raw = contract({'/orders': {'get': {'responses': {'200': response()}}}})
        preview = create_preview(self.project, self.member, sub, 'manual', raw, '')
        revision = apply_preview(self.project, self.member, preview.id, [])
        scenario = save_scenario(self.project, self.member, None, {'name': '订单状态', 'case_id': self.case.pk,
            'steps': [{'key': 'read', 'operation_id': revision.operation_ids['GET /orders'],
                       'assertions': [{'op': 'equals', 'pointer': '/state', 'value': 'CANCELLED'}]}]})
        self.client.force_login(self.member)
        run = self.client.post(root + f'contracts/scenarios/{scenario.pk}/runs/', {'submission_id': sub.pk},
                               content_type='application/json', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual(run.status_code, 201, run.content)
        data = run.json()['data']
        send.assert_called_once()
        report_id = data['report_id']
        def detail(path):
            result = self.client.get(root + path)
            self.assertEqual(result.status_code, 200, result.content)
            return result.json()['data']
        report = detail(f'reports/{report_id}/')
        self.assertEqual((report['status'], report['summary']['first_failure']['reason']), ('failed', 'business_assertion'))
        self.assertEqual(report['summary']['knowledge'], [opinion['version_ref']])
        self.assertEqual((report['summary']['run_id'], report['summary']['case']['id']), (data['id'], self.case.pk))
        todo = TodoItem.objects.get(project=self.project, todo_type='api-contract-review', payload__report_id=report_id)
        self.assertEqual(todo.payload['contract_run_id'], data['id'])
        complete = root + 'actions/complete/'
        body = {'id': todo.pk, 'review_note': '已核对订单状态与预期不符'}
        self.assertEqual(self.client.post(complete, body, content_type='application/json').status_code, 403)
        self.assertEqual(detail(f'todos/{todo.pk}/')['status'], 'pending')
        path = f"opinions/{opinion['id']}/"
        second = self.post(path + 'revisions/', {'revision': 1, 'change_note': '补充取消状态边界'})
        impact, = self.get('impacts/')['results']
        self.assertEqual((impact['opinion']['id'], impact['opinion']['revision'], impact['trigger_opinion']['revision'],
                          impact['case_version']), (opinion['id'], 1, second['revision'], target['version']))
        self.assertNotEqual(impact['todo_id'], todo.pk)
        self.client.force_login(self.supervisor)
        self.post(f"impacts/{impact['id']}/resolve/", {'resolution': '已核对旧版断言及新版影响'}, 200)
        self.assertEqual(detail(f"todos/{impact['todo_id']}/")['status'], 'done')
        blank = self.client.post(complete, {**body, 'review_note': ' \t '}, content_type='application/json')
        self.assertEqual(blank.status_code, 400, blank.content)
        pending = detail(f'todos/{todo.pk}/')
        self.assertEqual((pending['status'], pending['review_note']), ('pending', ''))
        self.assertEqual(self.client.post(complete, body, content_type='application/json').status_code, 200)
        self.client.force_login(self.member)
        closed = detail(f'todos/{todo.pk}/')
        self.assertEqual((closed['status'], closed['review_note'], closed['report_id']),
                         ('done', body['review_note'], report_id))
        original = detail(f"reports/{closed['report_id']}/")
        self.assertEqual(original, report)
        run_id = original['summary']['run_id']
        self.assertEqual(run_id, data['id'])
        self.assertEqual(detail(f'contracts/runs/{run_id}/')['report_id'], closed['report_id'])
        self.assertEqual(self.get(path, revision=1)['review'], signed['review'])

    def test_pm_document_changes_create_one_impact_and_forbid_stale_links(self):
        self.configure_pm_source(11)
        stage = f'{self.project.pk}-config'
        doc = {'type': 'PLAN', 'label': '计划', 'status': 'APPROVED', 'version': 3, 'sourceRevisionId': 3,
               'sourceRef': 'tdsp:11:12', 'history': []}
        project_data = {'classification': 'INTERNAL', 'stages': [{'id': stage, 'docs': [doc]}]}
        pm = PmState.objects.create(project=self.project, revision=1, code='EXPERT-PM', state={'project': project_data})
        source = next(row for row in self.get('sources/')['results'] if row['kind'] == 'pm_document')
        opinion = self.register(source={**source, 'section': '风险说明'})
        self.client.force_login(self.owner)
        self.review(opinion)
        case = self.targets('case')[0]
        self.link(opinion, case)
        old = {key: value for key, value in doc.items() if key != 'history'}
        doc.update(version=4, sourceRevisionId=4, history=[old])
        # PM changes its JSON through QuerySet.update, then writes its command receipt.
        PmState.objects.filter(pk=pm.pk).update(revision=2, state={'project': project_data})
        for _ in range(2):
            PmCommand.objects.create(project=self.project, actor=self.owner, request_id=uuid4(), fingerprint='a'*64, audit={})
        self.assertTrue(self.get(f"opinions/{opinion['id']}/")['source_changed'])
        self.assertEqual(TodoItem.objects.filter(project=self.project, todo_type='expert_review').count(), 1)
        self.assertEqual(self.get('impacts/')['results'][0]['cause'], 'source')
        self.link(opinion, case, status=409)
        self.post(f"opinions/{opinion['id']}/revisions/", {'revision': 1, 'change_note': '来源已换版'}, 409)
        current = self.get('sources/')['results'][0]
        revised = self.post(f"opinions/{opinion['id']}/revisions/", {
            'revision': 1, 'change_note': '核对新版来源', 'source': {**current, 'section': '风险说明'},
        })
        self.assertNotEqual(revised['source']['version'], opinion['source']['version'])

    def test_pm_slot_cannot_grant_access_to_an_opinion_from_a_replaced_document(self):
        from .expert_assets import evidence_for_case

        self.configure_pm_source(11)
        stage = {'id': f'{self.project.pk}-config', 'projectId': str(self.project.pk), 'docs': []}
        doc = {'type': 'PLAN', 'label': '项目计划', 'status': 'APPROVED', 'version': 3, 'sourceRevisionId': 3,
               'sourceRef': 'tdsp:11:12', 'history': []}
        stage['docs'].append(doc)
        pm = PmState.objects.create(project=self.project, code='EXPERT-REPLACE', revision=1,
                                    state={'project': {'classification': 'INTERNAL', 'stages': [stage]}})
        original, = self.get('sources/')['results']
        opinion = self.register(source={**original, 'section': '原文档章节'})
        self.client.force_login(self.owner)
        self.review(opinion)
        self.link(opinion, self.targets('case')[0])
        self.assertEqual(evidence_for_case(self.project, self.case.pk, self.member), [opinion['version_ref']])
        self.client.force_login(self.member)
        doc['visibility'] = 'RESTRICTED'
        pm.save(update_fields=['state'])
        path = f"opinions/{opinion['id']}/"
        self.get(path, revision=1, status=404)
        old = {key: value for key, value in doc.items() if key != 'history'}
        del doc['visibility']
        doc.update(sourceRef='tdsp:11:13', label='另一份计划', history=[old])
        pm.save(update_fields=['state'])
        self.get(path, revision=1, status=404)
        replacement, = self.get('sources/')['results']
        self.assertNotEqual(replacement['id'], original['id'])
        self.assertEqual(evidence_for_case(self.project, self.case.pk, self.member), [])

    def test_asset_origin_requires_both_frozen_and_current_opinion_access(self):
        opinion = self.register(title='来源意见')
        self.client.force_login(self.owner)
        self.review(opinion)
        origin = {'id': opinion['id'], 'revision': 1}
        card = self.asset('contract', origin=origin, visibility='public', confirm_public=True)
        path = f"assets/{card['id']}/"
        self.assertEqual(self.get(path)['origin'], origin | {'title': '来源意见'})
        self.assertEqual(self.get('assets/')['results'][0]['origin'], origin | {'title': '来源意见'})
        self.assertEqual(self.get('assets/', category='checklist')['asset_count'], 1)
        self.client.force_login(self.member)
        self.post(f"opinions/{opinion['id']}/revisions/", {
            'revision': 1, 'change_note': '收紧阅读范围', 'visibility': 'restricted',
        })
        self.client.force_login(self.other_member)
        self.assertNotIn('origin', self.get(path))
        self.assertNotIn('origin', self.get('assets/')['results'][0])
        self.client.force_login(self.outsider)
        public = self.client.get(f'/api/v1/mgmt/{self.other_project.pk}/expert/{path}').json()['data']
        self.assertEqual(public['title'], card['title'])
        self.assertNotIn('origin', public)

    def test_impact_keeps_its_trigger_version_case_and_handler_after_later_revisions(self):
        opinion = self.register()
        self.client.force_login(self.owner)
        self.review(opinion)
        case, = self.targets('case')
        self.link(opinion, case)
        revise = f"opinions/{opinion['id']}/revisions/"
        self.post(revise, {'revision': 1, 'change_note': '第一次调整'})
        self.post(revise, {'revision': 2, 'change_note': '第二次调整'})
        self.client.force_login(self.member)
        item, = self.get('impacts/')['results']
        self.assertEqual(item['case_version'], case['version'])
        self.assertEqual(item['opinion']['revision'], 1)
        self.assertEqual(item['trigger_opinion']['revision'], 2)
        self.assertEqual(item['current_opinion']['revision'], 3)
        self.assertEqual(item['change_note'], '第一次调整')
        self.assertEqual(item['owner']['id'], self.member.pk)
        self.assertIsNone(item['resolved_by'])
        self.assertFalse(item['can_resolve'])
        self.client.force_login(self.supervisor)
        resolved = self.post(f"impacts/{item['id']}/resolve/", {'resolution': '已补回归检查'}, 200)
        self.assertEqual(resolved['resolved_by']['id'], self.supervisor.pk)
        self.assertIsNotNone(resolved['resolved_at'])
        self.assertEqual(self.get('impacts/')['results'][0], resolved)
        self.assertEqual(TodoItem.objects.get(pk=resolved['todo_id']).status, 'done')

    def test_republishing_a_card_does_not_restore_withdrawn_public_versions(self):
        self.client.force_login(self.owner)
        card = self.asset('defect', visibility='public', confirm_public=True)
        path = f"assets/{card['id']}/"
        external = f'/api/v1/mgmt/{self.other_project.pk}/expert/{path}'
        other_client = Client()
        other_client.force_login(self.outsider)
        self.assertEqual(other_client.get(external, {'revision': 1}).status_code, 200)
        self.post(path + 'versions/', {'version': 1, 'visibility': 'project'})
        self.assertEqual(other_client.get(external, {'revision': 1}).status_code, 404)
        revised = self.post(path + 'versions/', {
            'version': 2, 'visibility': 'public', 'confirm_public': True, 'summary': '重新核对的公开摘要',
        })
        self.assertEqual(other_client.get(external).json()['data']['summary'], revised['summary'])
        self.assertEqual(other_client.get(external).json()['data']['versions'], [3])
        self.assertEqual(other_client.get(external, {'revision': 1}).status_code, 404)
        self.assertEqual(self.get(path, revision=1)['version_ref'], card['version_ref'])

    def test_curated_assets_never_include_restricted_material_or_source_identifiers(self):
        from .expert_assets import evidence_for_case, recommendations

        opinion = self.register(visibility='restricted')
        self.client.force_login(self.owner)
        self.review(opinion, reason='内部评审理由，勿对外')
        self.link(opinion, self.targets('case')[0])
        self.assertEqual(evidence_for_case(self.project, self.case.pk, self.owner), [])
        origin = {'id': opinion['id'], 'revision': 1}
        self.asset('defect', status=400, visibility='public', origin=origin)
        self.asset('defect', status=400, visibility='public', confirm_public=True,
                   summary=opinion['original_text'], origin=origin)
        defect = self.asset('defect', visibility='public', confirm_public=True, origin=origin)
        contract = self.asset('contract')
        environment = self.asset('environment')
        self.client.force_login(self.other_member)
        self.get(f"opinions/{opinion['id']}/", status=404)
        public = self.get('assets/', scope='public')['results']
        self.assertEqual(public, [defect])
        for marker in ('专家', '重复取消', '评审理由', 'origin', 'source', 'original_text'):
            self.assertNotIn(marker, json.dumps(public, ensure_ascii=False))
        for context, asset in [('submission', defect), ('contract', contract), ('deployment', environment)]:
            response = self.get('recommendations/', context=context)['results']
            self.assertEqual([result['version_ref'] for result in response], [asset['version_ref']])
            self.assertEqual(recommendations(self.project, context, self.other_member, module='账户'), [])
        self.assertEqual(recommendations(self.other_project, 'submission', self.outsider), [defect])
        self.assertEqual(recommendations(self.other_project, 'contract', self.outsider), [])
        self.get('recommendations/', status=400, context='invalid')

    def test_private_pm_source_and_attachment_identifiers_are_not_public_sources(self):
        self.project.members.add(self.staff)
        self.configure_pm_source(1)
        filename = '限制访问的客户附件'
        private = PmEvidence.objects.create(id=uuid4(), project=self.other_project, name=filename, content=b'private-attachment')
        KnowledgeArticle.objects.create(project=self.project, title=filename, source_ref='tdsp:1:5', status='published')
        PmState.objects.create(project=self.project, revision=1, code='EXPERT-PRIVATE', state={'project': {
            'classification': 'INTERNAL', 'stages': [{'id': 'private-stage', 'docs': [
                {'type': 'PLAN', 'version': 1, 'label': filename, 'visibility': 'RESTRICTED',
                 'sourceRef': 'tdsp:1:5', 'sourceRevisionId': 1},
            ]}],
        }})
        self.assertEqual(self.get('sources/')['results'], [])
        self.post('opinions/', {'title': '附带材料', 'original_text': '客户资料', 'expert_role': '专家',
                               'requirement': 'REQ', 'product': '商城', 'version_scope': '2.3',
                               'source': {'kind': 'attachment', 'id': str(private.pk)}}, 400)
        self.client.force_login(self.owner)
        self.assertEqual(len(self.get('sources/')['results']), 1)
        private_source = self.get('sources/')['results'][0]
        self.assertEqual(private_source['visibility'], 'restricted')
        private_opinion = self.register(source={**private_source, 'section': '计划一'})
        self.client.force_login(self.member)
        self.get(f"opinions/{private_opinion['id']}/", status=404, revision=1)

    def test_pm_catalog_excludes_unverified_slots_and_attachment_backed_sources(self):
        self.configure_pm_source(1)
        attachment = PmEvidence.objects.create(id=uuid4(), project=self.project, name='私有附件', content=b'private')
        PmState.objects.create(project=self.project, code='EXPERT-NON-DOCS', revision=1, state={'project': {
            'classification': 'INTERNAL', 'stages': [
                {'id': 'unverified', 'docs': [
                    {'type': 'PLAN', 'version': 1, 'label': '占位文档'},
                    {'type': 'SPEC', 'version': 2, 'label': '修订未匹配', 'sourceRef': 'tdsp:1:5', 'sourceRevisionId': 1},
                    {'type': 'REPORT', 'version': 2, 'label': '附件索引', 'sourceRef': 'tdsp:1:5',
                     'sourceRevisionId': 2, 'attachmentId': str(attachment.pk)},
                ]},
                {'id': 'foreign', 'projectId': str(self.other_project.pk), 'docs': [
                    {'type': 'PLAN', 'version': 1, 'label': '其他项目文档', 'sourceRef': 'tdsp:3:5', 'sourceRevisionId': 1},
                ]},
            ],
        }})
        self.client.force_login(self.owner)
        self.assertEqual(self.get('sources/')['results'], [])

    def test_visibility_tightening_hides_prior_revision_and_archived_project_cannot_mutate(self):
        opinion = self.register(original_text='  保留原始换行\n  ')
        self.assertEqual(opinion['original_text'], '  保留原始换行\n  ')
        self.post(f"opinions/{opinion['id']}/revisions/", {
            'revision': 1, 'visibility': 'restricted', 'change_note': '按客户资料范围收紧权限',
        })
        self.client.force_login(self.other_member)
        self.get(f"opinions/{opinion['id']}/", status=404, revision=1)
        PmState.objects.create(project=self.project, revision=1, code='EXPERT-ARCHIVE', state={'project': {
            'classification': 'INTERNAL', 'archived': {'id': 'archive'},
        }})
        self.client.force_login(self.owner)
        self.assertEqual(self.get(f"opinions/{opinion['id']}/", revision=1)['original_text'], opinion['original_text'])
        self.post(f"opinions/{opinion['id']}/revisions/", {'revision': 2, 'change_note': '修改归档资料'}, 409)
        self.post(f"opinions/{opinion['id']}/reviews/", {}, 409)
        self.post('assets/', {}, 409)

    def test_reuse_requires_a_real_recipe_and_asset_changes_invalidate_linked_cases(self):
        from .expert_assets import recommendations

        recipe = FactoryRecipe.objects.create(project=self.project, name='准备待支付的测试订单', steps=[])
        other = FactoryRecipe.objects.create(project=self.other_project, name='其他项目配方', steps=[])
        opinion = self.register()
        self.client.force_login(self.owner)
        self.review(opinion)
        self.link(opinion, self.targets('case')[0])
        target, = self.targets('recipe')
        self.link(opinion, {**target, 'id': other.pk}, status=404)
        self.link(opinion, {**target, 'version': 'stale'}, status=409)
        self.link(opinion, target)
        self.asset('recipe', status=404, target={**target, 'id': other.pk})
        card = self.asset('recipe', target=target)
        suggestion, = recommendations(self.project, 'recipe', self.owner, module='订单')
        self.assertEqual(suggestion, card | {'recipe_id': recipe.pk, 'recipe_version': target['version']})
        recipe.expected = '退款至多一次'
        recipe.save(update_fields=['expected'])
        self.assertEqual(recommendations(self.project, 'recipe', self.owner), [])
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, 'draft')
        self.assertEqual(self.get('impacts/')['results'][0]['cause'], 'asset')

    def test_existing_impact_does_not_disclose_resolution_after_source_permissions_tighten(self):
        ManagedTestCase.objects.filter(pk=self.case.pk).update(created_by=self.other_member)
        opinion = self.register()
        self.client.force_login(self.owner)
        self.review(opinion)
        self.link(opinion, self.targets('case')[0])
        self.client.force_login(self.member)
        revision_path = f"opinions/{opinion['id']}/revisions/"
        self.post(revision_path, {'revision': 1, 'change_note': '业务规则换版'})
        self.post(revision_path, {'revision': 2, 'change_note': '限制客户材料', 'visibility': 'restricted'})
        self.client.force_login(self.other_member)
        impact, = self.get('impacts/')['results']
        self.assertFalse(impact['can_resolve'])
        self.assertIsNone(impact['opinion'])
        path = f"impacts/{impact['id']}/resolve/"
        self.post(path, {'resolution': '无权读取依据'}, 403)
        self.client.force_login(self.owner)
        self.post(path, {'resolution': '含客户资料的复核说明'}, 200)
        self.client.force_login(self.other_member)
        restricted, = self.get('impacts/')['results']
        self.assertTrue(restricted['resolved'])
        self.assertEqual(restricted['resolution'], '')

    def test_anonymous_cross_project_controlled_and_archived_policies(self):
        self.client.logout()
        self.get('opinions/', status=403)
        self.client.force_login(self.outsider)
        self.get('opinions/', status=404)
        self.client.force_login(self.owner)
        state = PmState.objects.create(project=self.project, revision=1, code='PROTECTED', state={'project': {'classification': 'CONTROLLED'}})
        for path in ('opinions/', 'sources/', 'assets/', 'targets/', 'recommendations/', 'impacts/'):
            self.get(path, status=403)
        state.state = {'project': {'archived': {'id': 'archive'}}}
        state.save(update_fields=['state'])
        self.get('opinions/')
        self.post('opinions/', {}, 409)


class ExpertConcurrentTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_concurrent_reviews_accept_only_one_decision(self):
        users = get_user_model().objects
        owner = create_supervisor('concurrent-owner')
        expert = users.create_user('concurrent-expert')
        supervisor = create_supervisor('concurrent-supervisor')
        project = Project.objects.create(owner=owner, name='并发审核测试')
        project.members.add(expert, supervisor)
        base = f'/api/v1/mgmt/{project.pk}/expert/opinions/'
        client = Client()
        client.force_login(expert)
        registered = client.post(base, {
            'title': '论坛规则', 'original_text': '观察边界情况', 'expert_role': '专家',
            'requirement': 'REQ-93', 'product': '论坛', 'version_scope': '1',
            'source': {'kind': 'meeting', 'id': '需求评审'},
        }, content_type='application/json')
        self.assertEqual(registered.status_code, 201)
        opinion_id = registered.json()['data']['id']
        route = f'{base}{opinion_id}/reviews/'
        ready = Barrier(2, timeout=10)

        def submit(account):
            close_old_connections()
            try:
                request = Client()
                request.force_login(account)
                ready.wait()
                return request.post(route, {'revision': 1, 'decision': 'adopted', 'reason': '合理',
                                            'conclusion': account.username}, content_type='application/json').status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual(workers.map(submit, (owner, supervisor)), (201, 409))
        self.assertIn(client.get(f'{base}{opinion_id}/').json()['data']['review']['conclusion'],
                      (owner.username, supervisor.username))
