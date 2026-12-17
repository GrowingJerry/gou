"""SPA 托管视图测试（生产部署接线：dist 文件直服 + 前端路由回退 index.html + 白名单不吞 API）。"""
import shutil
import tempfile
from pathlib import Path

from django.test import TestCase


class SpaViewTest(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / 'assets').mkdir()
        (self.tmp / 'index.html').write_text('<html><body><div id="app"></div></body></html>',
                                             encoding='utf-8')
        (self.tmp / 'assets' / 'app.js').write_text('console.log(1)', encoding='utf-8')
        (self.tmp / 'favicon.svg').write_text('<svg/>', encoding='utf-8')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_missing_dist_returns_503(self):
        """dist 未构建 → 503 明确提示（不静默 404）"""
        with self.settings(FRONTEND_DIST=self.tmp / 'nonexistent-dist'):
            response = self.client.get('/ui-auto/projects')
        self.assertEqual(response.status_code, 503)

    def test_frontend_route_returns_index_html(self):
        """前端路由（非文件路径）→ 回退 index.html"""
        with self.settings(FRONTEND_DIST=self.tmp):
            response = self.client.get('/ui-auto/projects')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/html')
        self.assertIn(b'<div id="app">', b''.join(response.streaming_content))

    def test_dist_file_served_directly(self):
        """dist 内真实文件（assets/favicon）→ 直接返回文件内容与类型"""
        with self.settings(FRONTEND_DIST=self.tmp):
            resp_js = self.client.get('/assets/app.js')
            resp_icon = self.client.get('/favicon.svg')
        self.assertEqual(b''.join(resp_js.streaming_content), b'console.log(1)')
        self.assertIn('javascript', resp_js['Content-Type'])
        self.assertEqual(resp_icon['Content-Type'], 'image/svg+xml')

    def test_api_not_swallowed(self):
        """白名单：/api/ 不进 SPA（公开端点返回 JSON；不存在路径返回 API 404 而非 index.html）"""
        resp = self.client.get('/api/v1/portal/nodes/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/json')
        resp404 = self.client.get('/api/v1/nonexistent-path/')
        self.assertEqual(resp404.status_code, 404)

    def test_admin_not_swallowed(self):
        """白名单：/admin/ 进 Django admin 而非 SPA"""
        response = self.client.get('/admin/login/')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'django', response.content.lower())

    def test_path_traversal_blocked(self):
        """路径穿越（..）→ resolve 越界被拦，回退 index.html 不读 dist 外文件"""
        (self.tmp.parent / 'secret.txt').write_text('TOP SECRET', encoding='utf-8')
        try:
            with self.settings(FRONTEND_DIST=self.tmp):
                response = self.client.get('/assets/../../secret.txt')
            self.assertNotIn(b'TOP SECRET', b''.join(response.streaming_content))
        finally:
            (self.tmp.parent / 'secret.txt').unlink(missing_ok=True)
