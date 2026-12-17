"""#96 PR-1：平台文件服务测试（素材区 / 一次性 URL / 产物回传 / 清理 / 日志）。

隔离口径：CLIENT_ROOT 重定向临时目录并逐用例清空；Redis 一律 fakeredis（不触真实
实例）；Channel layer 覆盖为 InMemory。内部 API 用登录态，外部端点用真实
``AgentTokenAuthentication``（不 force_authenticate，避免掩盖鉴权行为）。
"""
import hashlib
import os
import shutil
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse
from unittest.mock import patch

import fakeredis
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto import scheduler as scheduler_module
from apps.ui_auto.models import Agent, AgentFileArtifact, RecordSession
from apps.ui_auto.services import (
    agent_channel, agent_service, file_service, redis_runtime,
)

IN_MEMORY_LAYER = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}
_TEST_CLIENT_ROOT = tempfile.mkdtemp(prefix='uitest_agent_files_')


def tearDownModule():
    shutil.rmtree(_TEST_CLIENT_ROOT, ignore_errors=True)


class FilenameValidationTest(SimpleTestCase):
    """白名单：ASCII + 无路径分隔符 + 无 .. + ≤255。"""

    def test_rejects_traversal_and_non_ascii(self):
        for bad in ('../x', 'a/b', 'a\\b', '', None, '..', '.', '中文.txt',
                    '..%2f', 'a..b', 'x' * 256):
            with self.assertRaises(file_service.InvalidFilename):
                file_service.validate_filename(bad)

    def test_accepts_whitelisted_names(self):
        for good in ('a.txt', 'A_1-2.log', 'x' * 255, '2026-10-20.tar.gz'):
            self.assertEqual(file_service.validate_filename(good), good)

    def test_safe_join_rejects_escape(self):
        base = Path(_TEST_CLIENT_ROOT) / 'join_base'
        base.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(FileNotFoundError):
            file_service.safe_join(base, '../outside.txt')
        with self.assertRaises(FileNotFoundError):
            file_service.safe_join(base, '/etc/passwd')
        self.assertEqual(file_service.safe_join(base, 'a.txt').name, 'a.txt')

    def test_artifact_ref_falls_back_for_invalid_filename(self):
        ref = file_service.artifact_ref(1, 2, '中文报告.pdf')
        self.assertRegex(ref, r'^downloads/2/dl_[0-9a-f]{8}\.pdf$')
        self.assertEqual(file_service.artifact_ref(1, 2, 'report.pdf'),
                         'downloads/2/report.pdf')
        with self.assertRaises(ValueError):
            file_service.artifact_ref(1, 0, 'report.pdf')


@override_settings(CLIENT_ROOT=_TEST_CLIENT_ROOT, CHANNEL_LAYERS=IN_MEMORY_LAYER)
class FileApiTestBase(TestCase):
    def setUp(self):
        self._clear_client_root()
        self.redis = fakeredis.FakeStrictRedis(
            server=fakeredis.FakeServer(), decode_responses=True)
        self._patches = [
            patch.object(redis_runtime, 'get_client', return_value=self.redis),
            patch.object(redis_runtime, 'is_available', return_value=True),
        ]
        for p in self._patches:
            p.start()

        self.user = User.objects.create_user(username='file_owner', password='12345')
        self.project = Project.objects.create(
            name='文件项目', owner=self.user, created_by=self.user)
        self.member = User.objects.create_user(username='file_member', password='12345')
        self.project.members.add(self.member)
        self.outsider = User.objects.create_user(username='file_outsider', password='12345')
        self.foreign = User.objects.create_user(username='file_foreign', password='12345')
        self.other_project = Project.objects.create(
            name='其它项目', owner=self.foreign, created_by=self.foreign)

        self.agent, self.token = self._create_agent('Agent-1', self.project, self.user)
        self.other_agent, self.other_token = self._create_agent(
            'Agent-2', self.other_project, self.foreign)

        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.member_client = APIClient()
        self.member_client.force_authenticate(user=self.member)
        self.outsider_client = APIClient()
        self.outsider_client.force_authenticate(user=self.outsider)
        self.anon = APIClient()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        redis_runtime.reset_for_tests()

    @staticmethod
    def _clear_client_root():
        for path in Path(_TEST_CLIENT_ROOT).glob('client_*'):
            shutil.rmtree(path, ignore_errors=True)

    @staticmethod
    def _create_agent(name, project, user, token=None):
        token = token or f'raw-token-{name}'
        agent = Agent.objects.create(
            project=project, user=user, name=name, status='online',
            token_hash=agent_service.hash_secret(token),
            token_expires_at=timezone.now() + timedelta(days=1))
        return agent, token

    def _create_session(self, project=None, name='文件会话'):
        return RecordSession.objects.create(
            project=project or self.project, name=name, status='recording',
            host='https://example.com',
            created_by=self.foreign if project is self.other_project else self.user)

    def _agent_auth(self, token=None):
        return {'HTTP_AUTHORIZATION': f'Bearer {token or self.token}'}

    def _upload(self, name, content, client=None):
        return (client or self.client).post(
            f'/api/v1/ui/projects/{self.project.id}/files/',
            {'file': SimpleUploadedFile(name, content)}, format='multipart')

    def _write_material(self, name, content):
        directory = file_service.project_files_dir(self.project.id)
        (directory / name).write_bytes(content)

    def _request_urls(self, filenames, token=None):
        return self.anon.post(
            '/api/agent/files/download-urls/', {'filenames': filenames},
            format='json', **self._agent_auth(token))

    def _fetch(self, url, token=None):
        return self.anon.get(url, **self._agent_auth(token))

    @staticmethod
    def _body(response):
        # 迭代耗尽时 Django 的 closing_iterator_wrapper 已调用 response.close()
        # 释放句柄；再显式 close 会二次触发 request_finished 关掉测试连接
        content = b''.join(response.streaming_content)
        return content

    def _save_artifact(self, session, content=b'hello', filename='artifact.txt'):
        return file_service.save_artifact(
            session.project_id, session.id, filename,
            SimpleUploadedFile(filename, content), expected_size=len(content),
            sha256=hashlib.sha256(content).hexdigest())


class ProjectFilesApiTest(FileApiTestBase):
    def test_upload_list_overwrite_and_delete(self):
        response = self._upload('a.txt', b'hello')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['files'][0]['name'], 'a.txt')

        listing = self.client.get(f'/api/v1/ui/projects/{self.project.id}/files/')
        self.assertEqual(listing.status_code, 200)
        data = listing.data['data']
        self.assertEqual([item['name'] for item in data['files']], ['a.txt'])
        self.assertEqual(data['usage'], 5)
        self.assertGreater(data['quota'], 0)
        self.assertTrue(data['files'][0]['mtime'])

        # 同名覆盖：只保留一条，大小更新
        self.assertEqual(self._upload('a.txt', b'hello world').status_code, 200)
        listing = self.client.get(f'/api/v1/ui/projects/{self.project.id}/files/')
        self.assertEqual(len(listing.data['data']['files']), 1)
        self.assertEqual(listing.data['data']['usage'], 11)

        deleted = self.client.delete(
            f'/api/v1/ui/projects/{self.project.id}/files/a.txt/')
        self.assertEqual(deleted.status_code, 200)
        missing = self.client.delete(
            f'/api/v1/ui/projects/{self.project.id}/files/a.txt/')
        self.assertEqual(missing.status_code, 404)

    def test_material_formats_and_rejection_without_publication(self):
        from io import BytesIO
        from zipfile import ZipFile

        for ext, main in [('docx', 'word/document.xml'), ('xlsx', 'xl/workbook.xml')]:
            buf = BytesIO()
            with ZipFile(buf, 'w') as archive:
                for part in ('[Content_Types].xml', '_rels/.rels', main):
                    archive.writestr(part, '<fixture/>')
            self.assertEqual(self._upload('sample.' + ext, buf.getvalue()).status_code, 200)
        self.assertEqual(self._upload('sample.csv', b'id,value\n1,ok').status_code, 200)
        self.assertEqual(self._upload('sample.pdf', b'%PDF-1.4\n%%EOF').status_code, 200)
        base = file_service.project_files_dir(self.project.id)
        before = set(base.iterdir())
        for name in ('sample.exe', 'sample.js', 'sample.html', 'sample.svg', 'sample.zip',
                     'wrong.pdf', 'wrong.xlsx', 'wrong.docx'):
            with self.subTest(name=name):
                self.assertEqual(self._upload(name, b'inert fixture').status_code, 400)
                self.assertIn(name, self._request_urls([name]).data['data']['missing'])
        self.assertEqual(self._upload('sample.pdf', b'inert fixture').status_code, 400)
        self.assertEqual(set(base.iterdir()), before)
        self.assertEqual((base / 'sample.pdf').read_bytes(), b'%PDF-1.4\n%%EOF')
        self.assertFalse(AgentFileArtifact.objects.exists())
        result = self._request_urls(['sample.csv']).data['data']['results'][0]
        response = self._fetch(result['url'])
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertTrue(response['Content-Disposition'].startswith('attachment;'))
        self.assertEqual(self._body(response), b'id,value\n1,ok')

    def test_public_storage_root_refused(self):
        with self.settings(FRONTEND_DIST=_TEST_CLIENT_ROOT):
            self.assertEqual(self._upload('sample.csv', b'id').status_code, 400)
        self.assertFalse(file_service.list_files(self.project.id))

    def test_invalid_filename_400(self):
        self.assertEqual(self._upload('bad name.txt', b'x').status_code, 400)
        self.assertEqual(self._upload('中文.txt', b'x').status_code, 400)

    def test_multi_file_upload(self):
        response = self.client.post(
            f'/api/v1/ui/projects/{self.project.id}/files/',
            {'file': [SimpleUploadedFile('a.txt', b'a'),
                      SimpleUploadedFile('b.txt', b'bb')]},
            format='multipart')
        self.assertEqual(response.status_code, 200)
        self.assertEqual({item['name'] for item in response.data['data']['files']},
                         {'a.txt', 'b.txt'})

    def test_single_file_size_limit_413(self):
        with self.settings(AGENT_FILE_MAX_SIZE_MB=0):
            response = self._upload('big.txt', b'x')
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.data['data']['code'], 'file_too_large')

    def test_project_quota_413(self):
        with self.settings(PROJECT_FILES_QUOTA_GB=0):
            response = self._upload('quota.txt', b'x')
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.data['data']['code'], 'quota_exceeded')
        self.assertFalse(
            (file_service.project_files_dir(self.project.id) / 'quota.txt').exists())

    def test_quota_lock_timeout_503(self):
        """Redis 可用但锁等待超时：不降级绕过，返回 503 quota_busy 且不落盘"""
        with patch.object(file_service, '_acquire_redis_quota_lock',
                          side_effect=file_service.QuotaBusy('项目文件正在处理其它上传，请稍后重试')):
            response = self._upload('busy.txt', b'x')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data['data']['code'], 'quota_busy')
        self.assertFalse(
            (file_service.project_files_dir(self.project.id) / 'busy.txt').exists())

    def test_non_member_403_and_missing_project_404(self):
        self.assertEqual(
            self.outsider_client.get(
                f'/api/v1/ui/projects/{self.project.id}/files/').status_code, 403)
        self.assertEqual(
            self.outsider_client.post(
                f'/api/v1/ui/projects/{self.project.id}/files/',
                {'file': SimpleUploadedFile('x.txt', b'x')},
                format='multipart').status_code, 403)
        self.assertEqual(
            self.client.get('/api/v1/ui/projects/999999/files/').status_code, 404)

    def test_member_can_access(self):
        self.assertEqual(
            self.member_client.get(
                f'/api/v1/ui/projects/{self.project.id}/files/').status_code, 200)


class ProjectArtifactApiTest(FileApiTestBase):
    def test_download_then_expired_410(self):
        session = self._create_session()
        meta = self._save_artifact(session, content=b'artifact-body')
        url = (f'/api/v1/ui/projects/{self.project.id}/artifacts/'
               f'{meta["artifact_ref"]}/')

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._body(response), b'artifact-body')
        self.assertEqual(response['Content-Type'], 'application/octet-stream')

        _, path = file_service.artifact_path(self.project.id, meta['artifact_ref'])
        path.unlink()
        expired = self.client.get(url)
        self.assertEqual(expired.status_code, 410)
        self.assertEqual(expired.data['data']['code'], 'artifact_expired')

    def test_non_member_403_and_cross_project_session_404(self):
        session = self._create_session()
        meta = self._save_artifact(session)
        url = (f'/api/v1/ui/projects/{self.project.id}/artifacts/'
               f'{meta["artifact_ref"]}/')
        self.assertEqual(self.outsider_client.get(url).status_code, 403)

        foreign_session = self._create_session(
            project=self.other_project, name='外部会话')
        foreign_meta = file_service.save_artifact(
            foreign_session.project_id, foreign_session.id, 'x.txt',
            SimpleUploadedFile('x.txt', b'x'), expected_size=1)
        cross = self.client.get(
            f'/api/v1/ui/projects/{self.project.id}/artifacts/'
            f'{foreign_meta["artifact_ref"]}/')
        self.assertEqual(cross.status_code, 404)

    def test_traversal_ref_rejected(self):
        session = self._create_session()
        for ref in (f'downloads/{session.id}/..%2Fevil.txt',
                    f'downloads/{session.id}/../../etc/passwd',
                    'other/1/x.txt'):
            response = self.client.get(
                f'/api/v1/ui/projects/{self.project.id}/artifacts/{ref}/')
            self.assertIn(response.status_code, (400, 404))

    def test_session_file_artifacts_list(self):
        session = self._create_session()
        AgentFileArtifact.objects.create(
            session=session, action='upload', filename='a.pdf', size=0)
        AgentFileArtifact.objects.create(
            session=session, action='download', filename='b.txt', size=2,
            sha256='ab' * 32, artifact_ref=f'downloads/{session.id}/b.txt')

        response = self.client.get(
            f'/api/v1/ui/record-sessions/{session.id}/file-artifacts/')
        self.assertEqual(response.status_code, 200)
        results = response.data['data']['results']
        self.assertEqual([item['name'] for item in results], ['b.txt', 'a.pdf'])
        self.assertEqual(results[0]['ref'], f'downloads/{session.id}/b.txt')
        self.assertEqual(results[1]['action'], 'upload')

        self.assertEqual(
            self.outsider_client.get(
                f'/api/v1/ui/record-sessions/{session.id}/file-artifacts/'
            ).status_code, 403)
        self.assertEqual(
            self.client.get('/api/v1/ui/record-sessions/999999/file-artifacts/'
                            ).status_code, 404)


class AgentDownloadUrlApiTest(FileApiTestBase):
    def test_issue_and_get_once(self):
        self._write_material('a.txt', b'hello')
        response = self._request_urls(['a.txt'])
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['missing'], [])
        grant = data['results'][0]
        self.assertTrue(grant['ok'])
        self.assertGreater(grant['expires_in'], 0)
        self.assertTrue(grant['url'].startswith('/api/agent/files/dl/?'))

        query = parse_qs(urlparse(grant['url']).query)
        self.assertEqual(query['p'][0], str(self.project.id))
        self.assertEqual(query['a'][0], str(self.agent.id))
        self.assertEqual(query['f'][0], 'a.txt')
        self.assertTrue(query['n'][0])
        self.assertTrue(query['e'][0])
        self.assertEqual(len(query['s'][0]), 64)

        fetched = self._fetch(grant['url'])
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(self._body(fetched), b'hello')
        self.assertEqual(fetched['Content-Type'], 'application/octet-stream')
        self.assertEqual(fetched['X-Accel-Buffering'], 'no')
        self.assertIn('attachment', fetched['Content-Disposition'])

        replay = self._fetch(grant['url'])
        self.assertEqual(replay.status_code, 403)

    def test_missing_file_returns_no_urls(self):
        self._write_material('a.txt', b'hello')
        response = self._request_urls(['a.txt', 'missing.txt'])
        self.assertEqual(response.status_code, 200)
        data = response.data['data']
        self.assertEqual(data['missing'], ['missing.txt'])
        self.assertTrue(all(not item['ok'] for item in data['results']))
        self.assertTrue(all(item['code'] == 'file_not_found'
                            for item in data['results']))
        self.assertTrue(all('url' not in item for item in data['results']))

    def test_tampered_signature_403(self):
        self._write_material('a.txt', b'hello')
        url = self._request_urls(['a.txt']).data['data']['results'][0]['url']
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        query['s'] = ['0' * 64]
        tampered = f'{parsed.path}?{urlencode(query, doseq=True)}'
        self.assertEqual(self._fetch(tampered).status_code, 403)

    def test_changed_filename_403(self):
        self._write_material('a.txt', b'hello')
        self._write_material('b.txt', b'world')
        url = self._request_urls(['a.txt']).data['data']['results'][0]['url']
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        query['f'] = ['b.txt']
        tampered = f'{parsed.path}?{urlencode(query, doseq=True)}'
        self.assertEqual(self._fetch(tampered).status_code, 403)

    def test_expired_link_410(self):
        self._write_material('a.txt', b'hello')
        with self.settings(AGENT_FILE_URL_TTL=-120):
            grant = file_service.sign_download(self.project, self.agent, 'a.txt')
        response = self._fetch(grant['url'])
        self.assertEqual(response.status_code, 410)

    def test_cross_agent_403_does_not_consume(self):
        self._write_material('a.txt', b'hello')
        url = self._request_urls(['a.txt']).data['data']['results'][0]['url']
        self.assertEqual(self._fetch(url, token=self.other_token).status_code, 403)
        own = self._fetch(url)
        self.assertEqual(own.status_code, 200)
        self.assertEqual(self._body(own), b'hello')

    def test_body_read_keeps_db_connection_usable(self):
        """回归：读完流式响应体后连接必须仍可用（PG 下曾导致后续用例整类报错）"""
        self._write_material('a.txt', b'hello')
        url = self._request_urls(['a.txt']).data['data']['results'][0]['url']
        self.assertEqual(self._body(self._fetch(url)), b'hello')
        self.assertTrue(User.objects.filter(username='file_owner').exists())

    def test_redis_down_issue_503(self):
        self._write_material('a.txt', b'hello')
        with patch.object(redis_runtime, 'is_available', return_value=False), \
                patch.object(redis_runtime, 'get_client',
                             side_effect=RuntimeError('redis down')):
            response = self._request_urls(['a.txt'])
        self.assertEqual(response.status_code, 503)

    def test_redis_down_get_uses_exp_fallback(self):
        self._write_material('a.txt', b'hello')
        url = self._request_urls(['a.txt']).data['data']['results'][0]['url']
        with patch.object(redis_runtime, 'is_available', return_value=False), \
                patch.object(redis_runtime, 'get_client',
                             side_effect=RuntimeError('redis down')):
            response = self._fetch(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._body(response), b'hello')

    def test_deleted_after_sign_404(self):
        self._write_material('a.txt', b'hello')
        url = self._request_urls(['a.txt']).data['data']['results'][0]['url']
        (file_service.project_files_dir(self.project.id) / 'a.txt').unlink()
        response = self._fetch(url)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data['data']['code'], 'file_not_found')

    def test_missing_or_invalid_token_401(self):
        self.assertEqual(
            self.anon.post('/api/agent/files/download-urls/',
                           {'filenames': ['a.txt']}, format='json').status_code, 401)
        response = self.anon.post(
            '/api/agent/files/download-urls/', {'filenames': ['a.txt']},
            format='json', HTTP_AUTHORIZATION='Bearer not-a-token')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.anon.get(
            '/api/agent/files/dl/?p=1&a=1&f=a.txt&n=x&e=1&s=x').status_code, 401)

    def test_logs_never_contain_signature_or_token(self):
        self._write_material('a.txt', b'hello')
        with self.assertLogs(level='INFO') as captured:
            grant = self._request_urls(['a.txt']).data['data']['results'][0]
            fetched = self._fetch(grant['url'])
            self.assertEqual(fetched.status_code, 200)
            self.assertEqual(self._body(fetched), b'hello')
        text = '\n'.join(captured.output)
        signature = parse_qs(urlparse(grant['url']).query)['s'][0]
        self.assertNotIn('sig=', text)
        self.assertNotIn('?p=', text)
        self.assertNotIn(self.token, text)
        self.assertNotIn(signature, text)


class AgentArtifactApiTest(FileApiTestBase):
    def setUp(self):
        super().setUp()
        self.session = self._create_session()

    def _post_artifact(self, fields, content=None, token=None):
        data = dict(fields)
        if content is not None:
            data['file'] = SimpleUploadedFile(
                fields.get('filename') or 'artifact.bin', content)
        return self.anon.post(
            '/api/agent/files/artifacts/', data, format='multipart',
            **self._agent_auth(token))

    def _artifact_files(self):
        base = (Path(_TEST_CLIENT_ROOT) / f'client_{self.project.id}'
                / 'downloads' / str(self.session.id))
        return [p for p in base.rglob('*') if p.is_file()] if base.exists() else []

    def test_upload_success_and_metadata(self):
        content = b'hello artifact'
        response = self._post_artifact({
            'session_id': self.session.id,
            'filename': 'report.txt',
            'size': len(content),
            'sha256': hashlib.sha256(content).hexdigest(),
            'skipped': 'false',
        }, content=content)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['data']['accepted'])
        ref = response.data['data']['artifact_ref']
        self.assertEqual(ref, f'downloads/{self.session.id}/report.txt')

        row = AgentFileArtifact.objects.get(session=self.session)
        self.assertEqual(row.action, 'download')
        self.assertEqual(row.filename, 'report.txt')
        self.assertEqual(row.size, len(content))
        self.assertEqual(row.sha256, hashlib.sha256(content).hexdigest())
        self.assertEqual(row.artifact_ref, ref)
        self.assertFalse(row.skipped)

        _, path = file_service.artifact_path(self.project.id, ref)
        self.assertEqual(path.read_bytes(), content)

    def test_skipped_records_metadata_only(self):
        size = 60 * 1024 * 1024
        response = self._post_artifact({
            'session_id': self.session.id,
            'filename': 'huge.bin',
            'size': size,
            'sha256': 'ab' * 32,
            'skipped': 'true',
            'reason': 'size_exceeded',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['artifact_ref'], '')
        row = AgentFileArtifact.objects.get(session=self.session)
        self.assertTrue(row.skipped)
        self.assertEqual(row.reason, 'size_exceeded')
        self.assertEqual(row.size, size)
        self.assertEqual(self._artifact_files(), [])

    def test_content_length_precheck_413(self):
        with self.settings(AGENT_FILE_MAX_SIZE_MB=0):
            response = self._post_artifact({
                'session_id': self.session.id,
                'filename': 'big.txt',
                'size': 1,
                'sha256': '',
                'skipped': 'false',
            }, content=b'x')
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.data['data']['code'], 'size_exceeded')
        self.assertEqual(AgentFileArtifact.objects.count(), 0)
        self.assertEqual(self._artifact_files(), [])

    def test_actual_write_limit_413_without_residue(self):
        with self.settings(AGENT_FILE_MAX_SIZE_MB=0):
            response = self._post_artifact({
                'session_id': self.session.id,
                'filename': 'big.txt',
                'size': 0,
                'sha256': '',
                'skipped': 'false',
            }, content=b'0123456789')
        self.assertEqual(response.status_code, 413)
        self.assertEqual(AgentFileArtifact.objects.count(), 0)
        self.assertEqual(self._artifact_files(), [])

    def test_cross_project_session_403(self):
        foreign_session = self._create_session(
            project=self.other_project, name='外部会话')
        response = self._post_artifact({
            'session_id': foreign_session.id,
            'filename': 'x.txt',
            'size': 1,
            'sha256': '',
            'skipped': 'false',
        }, content=b'x')
        self.assertEqual(response.status_code, 403)

    def test_missing_file_400(self):
        response = self._post_artifact({
            'session_id': self.session.id,
            'filename': 'x.txt',
            'size': 1,
            'sha256': '',
            'skipped': 'false',
        })
        self.assertEqual(response.status_code, 400)

    def test_invalid_filename_falls_back_to_generated_ref(self):
        content = b'pdf'
        response = self._post_artifact({
            'session_id': self.session.id,
            'filename': '中文报告.pdf',
            'size': len(content),
            'sha256': hashlib.sha256(content).hexdigest(),
            'skipped': 'false',
        }, content=content)
        self.assertEqual(response.status_code, 200)
        ref = response.data['data']['artifact_ref']
        self.assertRegex(ref, rf'^downloads/{self.session.id}/dl_[0-9a-f]{{8}}\.pdf$')
        row = AgentFileArtifact.objects.get(session=self.session)
        self.assertEqual(row.filename, '中文报告.pdf')

    def test_missing_token_401(self):
        response = self.anon.post('/api/agent/files/artifacts/', {
            'session_id': self.session.id, 'filename': 'x.txt',
            'size': 0, 'skipped': 'true',
        }, format='multipart')
        self.assertEqual(response.status_code, 401)


class RecordActionArtifactsTest(FileApiTestBase):
    def test_records_uploaded_and_artifact(self):
        session = self._create_session()
        rows = file_service.record_action_artifacts(session, {
            'step_id': 7,
            'uploaded': ['a.pdf', 'b.pdf'],
            'artifact': {
                'filename': 'out.txt', 'size': 12, 'sha256': 'ab' * 32,
                'artifact_ref': f'downloads/{session.id}/out.txt',
                'skipped': False, 'reason': '',
            },
        })
        self.assertEqual(len(rows), 3)
        self.assertEqual(AgentFileArtifact.objects.filter(
            session=session, action='upload').count(), 2)
        artifact = AgentFileArtifact.objects.get(
            session=session, action='download')
        self.assertEqual(artifact.step_id, 7)
        self.assertEqual(artifact.filename, 'out.txt')
        self.assertEqual(artifact.size, 12)
        self.assertEqual(artifact.artifact_ref,
                         f'downloads/{session.id}/out.txt')

    def test_empty_payload_creates_nothing(self):
        session = self._create_session()
        self.assertEqual(
            file_service.record_action_artifacts(session, {'session_id': 1}), [])
        self.assertEqual(AgentFileArtifact.objects.count(), 0)

    def test_existing_artifact_ref_is_updated_not_duplicated(self):
        """artifacts 端点已落库的行，action_result 回传按 ref 幂等更新，不重复建行"""
        session = self._create_session()
        ref = f'downloads/{session.id}/out.txt'
        existing = AgentFileArtifact.objects.create(
            session=session, action='download', filename='out.txt',
            artifact_ref=ref, size=0)
        file_service.record_action_artifacts(session, {
            'artifact': {
                'filename': 'out.txt', 'size': 12, 'sha256': 'ab' * 32,
                'artifact_ref': ref, 'skipped': False, 'reason': '',
            },
        })
        rows = AgentFileArtifact.objects.filter(session=session, action='download')
        self.assertEqual(rows.count(), 1)
        row = rows.get()
        self.assertEqual(row.id, existing.id)
        self.assertEqual(row.size, 12)
        self.assertEqual(row.sha256, 'ab' * 32)


class ArtifactCleanupTest(FileApiTestBase):
    def test_removes_only_expired_files(self):
        session = self._create_session()
        old = self._save_artifact(session, filename='old.txt')
        new = self._save_artifact(session, filename='new.txt')
        _, old_path = file_service.artifact_path(self.project.id, old['artifact_ref'])
        _, new_path = file_service.artifact_path(self.project.id, new['artifact_ref'])
        expired_at = time.time() - 8 * 86400
        os.utime(old_path, (expired_at, expired_at))

        self.assertEqual(file_service.cleanup_artifacts(), 1)
        self.assertFalse(old_path.exists())
        self.assertTrue(new_path.exists())

    def test_removes_empty_session_dir(self):
        session = self._create_session()
        meta = self._save_artifact(session)
        _, path = file_service.artifact_path(self.project.id, meta['artifact_ref'])
        expired_at = time.time() - 8 * 86400
        os.utime(path, (expired_at, expired_at))

        file_service.cleanup_artifacts()
        self.assertFalse(path.parent.exists())

    @patch('apps.ui_auto.services.file_service.cleanup_artifacts', return_value=4)
    def test_scheduler_job_invokes_cleanup(self, mock_cleanup):
        self.assertEqual(scheduler_module.artifact_cleanup_job(), 4)
        mock_cleanup.assert_called_once_with()

    @patch('apps.ui_auto.services.file_service.cleanup_artifacts',
           side_effect=RuntimeError('boom'))
    def test_scheduler_job_swallows_exception(self, mock_cleanup):
        self.assertIsNone(scheduler_module.artifact_cleanup_job())

    @patch('apps.ui_auto.scheduler.sync_jobs')
    @patch('apps.ui_auto.scheduler.scheduler')
    def test_scheduler_registers_daily_job(self, mock_scheduler, mock_sync_jobs):
        mock_scheduler.running = False
        with patch('apps.ui_auto.services.process_manager.cleanup_stale_client_processes',
                   return_value={'killed': 0, 'pids': []}):
            scheduler_module.start_scheduler()
        calls = [call for call in mock_scheduler.add_job.call_args_list
                 if call.kwargs.get('id') == scheduler_module.ARTIFACT_CLEANUP_JOB_ID]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].args[0].__name__, 'artifact_cleanup_job')
        self.assertEqual(calls[0].args[1].__class__.__name__, 'CronTrigger')


class SendExecuteActionTest(FileApiTestBase):
    def test_timeout_defaults_and_file_actions(self):
        with patch.object(agent_channel, 'send_command', return_value=9) as send:
            self.assertEqual(agent_service.send_execute_action(
                self.agent, 11, {'action': 'goto', 'url': 'https://x'}), 9)
            self.assertEqual(send.call_args.args[0], self.agent.id)
            payload = send.call_args.args[2]
            self.assertEqual(payload['session_id'], 11)
            self.assertEqual(payload['timeout'], 30)

            agent_service.send_execute_action(
                self.agent, 11, {'action': 'upload'})
            self.assertEqual(send.call_args.args[2]['timeout'], 300)

            agent_service.send_execute_action(
                self.agent, 11, {'action': 'download'}, timeout=12)
            self.assertEqual(send.call_args.args[2]['timeout'], 12)
