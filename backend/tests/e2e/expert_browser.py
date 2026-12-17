"""Exercise the built knowledge workspace with separate project accounts on a disposable database."""
import os
import re
import secrets
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.test import LiveServerTestCase
from playwright.sync_api import expect, sync_playwright

from apps.core.models import Project
from apps.core.tests.factories import create_supervisor
from apps.test_mgmt.expert_models import ExpertAssetVersion, ExpertImpact, ExpertOpinion, ExpertReview
from apps.test_mgmt.models import KnowledgeArticle, ManagedTestCase


@skipUnless(os.environ.get('QUALITY_BROWSER_TEST') == '1', 'requires built frontend and Chromium')
class ExpertReviewBrowserTest(LiveServerTestCase):
    host = '127.0.0.1'

    def test_article_review_versioned_action_and_impact(self):
        password = secrets.token_urlsafe(20)
        owner = create_supervisor('expert-browser-owner', password)
        reviewer = create_supervisor('expert-browser-reviewer', password)
        author = get_user_model().objects.create_user('expert-browser-author', password=password)
        project = Project.objects.create(name='退款验收', owner=owner)
        project.members.add(author, reviewer)
        KnowledgeArticle.objects.create(project=project, title='退款规则', category='专家意见',
                                        content='重复提交只退款一次', status='published', created_by=owner)
        case = ManagedTestCase.objects.create(project=project, case_id='TC-REFUND', name='退款重试', created_by=author)
        directory = f'{self.live_server_url}/knowledge?project={project.pk}&expert=opinions'
        title = '重复退款核对'

        def sign_in(browser, user, url, width=1366):
            page = browser.new_page(viewport={'width': width, 'height': 860})
            page.goto(url)
            page.get_by_placeholder('请输入用户名').fill(user.username)
            page.get_by_placeholder('请输入密码').fill(password)
            page.locator('button[type=submit]').click()
            expect(page.get_by_role('button', name='资料与评审', exact=True)).to_be_visible()
            return page

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = sign_in(browser, author, directory)
            expect(page.get_by_text('1 份来源资料', exact=True)).to_be_visible()
            expect(page.get_by_role('button', name=re.compile('专家意见.*1 篇'))).to_be_visible()
            page.get_by_role('button', name='从此资料发起评审').click()
            form = page.get_by_role('form', name='专家意见表单')
            for field, value in [('意见标题', title), ('专家角色', '财务'), ('关联需求', 'REQ-123'),
                                 ('适用产品', '退款'), ('适用版本', '2'), ('会议议题 / 文档章节', '重试规则')]:
                form.get_by_label(field, exact=True).fill(value)
            form.get_by_role('button', name='保存意见版本').click()
            details = page.get_by_label('意见版本详情')
            expect(details.get_by_role('heading', name=title)).to_be_visible()
            expect(details.get_by_role('button', name='填写评审决定')).to_have_count(0)
            item = ExpertOpinion.objects.get(project=project)
            opinion_url = f'{directory}&opinion={item.pk}'
            supervisor = sign_in(browser, reviewer, opinion_url, width=390)
            supervisor.get_by_role('button', name='填写评审决定').click()
            supervisor.get_by_label('评审决定', exact=True).select_option('partial')
            supervisor.get_by_label('处理结论', exact=True).fill('采纳整笔退款，暂缓部分退款')
            supervisor.get_by_label('评审理由', exact=True).fill('当前版本仅支持整笔退款')
            supervisor.get_by_role('button', name='保存评审', exact=True).click()
            expect(supervisor.get_by_text(re.compile('签署人.*expert-browser-reviewer.*测试主管'))).to_be_visible()
            self.assertEqual(ExpertReview.objects.get(revision__opinion=item).created_by_id, reviewer.pk)
            supervisor.get_by_role('button', name='关联测试行动', exact=True).click()
            supervisor.get_by_label('测试行动', exact=True).select_option(str(case.pk))
            supervisor.get_by_role('button', name='保存版本关联').click()
            expect(supervisor.get_by_role('heading', name='已关联的测试行动')).to_be_visible()
            supervisor.get_by_role('button', name='提炼项目检查清单', exact=True).click()
            supervisor.get_by_label('资产标题').fill('整笔退款清单')
            supervisor.get_by_label('整理后的摘要').fill('核对退款流水与账务状态')
            supervisor.get_by_label('检查项与通过标准').fill('同一申请仅一笔退款流水')
            supervisor.get_by_role('button', name='保存资产版本').click()
            expect(supervisor.get_by_role('heading', name='整笔退款清单')).to_be_visible()
            basis = supervisor.get_by_role('button', name=re.compile('查看依据意见'))
            expect(basis).to_contain_text('v1')
            self.assertEqual(ExpertAssetVersion.objects.get(asset__project=project).origin.revision.opinion_id, item.pk)
            page.goto(opinion_url)
            page.get_by_role('button', name='登记新版意见').click()
            page.get_by_label('修订说明').fill('新增部分退款回归范围')
            page.get_by_role('button', name='保存意见版本').click()
            expect(details.get_by_label('查看意见版本')).to_have_value('2')
            impact = ExpertImpact.objects.select_related('todo').get(link__review__revision__opinion=item)
            page.goto(self.live_server_url + impact.todo.payload['path'])
            expect(page.get_by_text(re.compile('变化说明.*新增部分退款回归范围'))).to_be_visible()
            page.get_by_role('button', name='处理复核', exact=True).click()
            page.get_by_label('复核结果与行动').fill('补充用例并核对退款记录')
            page.get_by_role('button', name='完成复核', exact=True).click()
            expect(page.get_by_text('补充用例并核对退款记录', exact=True)).to_be_visible()
            page.reload()
            expect(page.get_by_text('补充用例并核对退款记录', exact=True)).to_be_visible()
            impact.refresh_from_db()
            self.assertEqual(impact.todo.status, 'done')
            self.assertEqual(impact.resolved_by_id, author.pk)
            page.get_by_role('button', name=re.compile('当时依据')).click()
            expect(details.get_by_label('查看意见版本')).to_have_value('1')
            expect(details.get_by_text(re.compile('签署人.*expert-browser-reviewer'))).to_be_visible()
            browser.close()
