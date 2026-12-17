from django.test import TestCase

from apps.core.tests.factories import create_supervisor
from apps.core.models import Project
from .models import KnowledgeArticle


class KnowledgeArticleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_supervisor('article-owner')
        cls.project = Project.objects.create(owner=cls.owner, name='知识测试')

    def setUp(self):
        self.client.force_login(self.owner)
        self.url = f'/api/v1/mgmt/{self.project.pk}/knowledge/'

    def test_names_and_tags_persist_on_create_and_edit_and_are_returned_by_both_reads(self):
        tags = ['回归', '接口,边界']
        response = self.client.post(self.url, {
            'title': '验收知识', 'tags': tags, 'expert_name': '林工', 'client_name': '北辰公司',
        }, content_type='application/json')
        self.assertEqual(response.status_code, 201, response.content)
        pk = response.json()['data']['id']
        detail = f'{self.url}{pk}/'
        article = KnowledgeArticle.objects.get(pk=pk)
        self.assertEqual((article.expert_name, article.client_name, article.tags), ('林工', '北辰公司', tags))

        response = self.client.patch(detail, {'expert_name': '陈工', 'tags': []}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        article.refresh_from_db()
        self.assertEqual((article.expert_name, article.client_name, article.tags), ('陈工', '北辰公司', []))
        for row in (response.json()['data'], self.client.get(detail).json()['data'],
                    self.client.get(self.url).json()['data']['results'][0]):
            self.assertEqual((row['expert_name'], row['client_name'], row['tags']), ('陈工', '北辰公司', []))

        response = self.client.patch(detail, {'client_name': ''}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        article.refresh_from_db()
        self.assertEqual((article.expert_name, article.client_name), ('陈工', ''))

    def test_names_and_tags_are_optional(self):
        response = self.client.post(self.url, {'title': '旧客户端'}, content_type='application/json')
        self.assertEqual(response.status_code, 201, response.content)
        row = response.json()['data']
        self.assertEqual((row['expert_name'], row['client_name'], row['tags']), ('', '', []))

    def test_invalid_tags_cannot_create_or_overwrite_an_article(self):
        article = KnowledgeArticle.objects.create(project=self.project, title='已有知识', tags=['原标签'])
        for tags in ('文本', None, {}, 1, ['有效', False], [1], [{}], [['嵌套']], ['  ']):
            with self.subTest(tags=tags):
                response = self.client.post(self.url, {'title': '无效', 'tags': tags}, content_type='application/json')
                self.assertEqual(response.status_code, 400, response.content)
                response = self.client.patch(f'{self.url}{article.pk}/', {'tags': tags}, content_type='application/json')
                self.assertEqual(response.status_code, 400, response.content)
        article.refresh_from_db()
        self.assertEqual(article.tags, ['原标签'])
        self.assertEqual(KnowledgeArticle.objects.count(), 1)

    def test_names_must_be_text(self):
        for field in ('expert_name', 'client_name'):
            for value in (42, None, ['姓名'], {'name': '姓名'}):
                with self.subTest(field=field, value=value):
                    response = self.client.post(self.url, {'title': '无效', field: value}, content_type='application/json')
                    self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(KnowledgeArticle.objects.exists())
