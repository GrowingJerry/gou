import json
from io import BytesIO
import tarfile
import tempfile
import zipfile
from pathlib import Path

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.core.models import ApiToken, Project


class AgentPackageDownloadTest(TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix='agent-package-test-')
        self.root = Path(self.temp_dir.name)
        self.settings_override = override_settings(
            AGENT_PACKAGE_ROOT=self.root / 'packages', CLIENT_ROOT=self.root / 'clients')
        self.settings_override.enable()
        (self.root / 'packages').mkdir()
        self.user = User.objects.create_user(username='package-user', password='12345')
        self.other = User.objects.create_user(username='package-other', password='12345')
        self.project = Project.objects.create(name='Agent 下载项目', owner=self.user)
        self.initial_token_count = ApiToken.objects.count()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.list_url = f'/api/v1/ui/projects/{self.project.id}/agent-packages/'
        self.download_url = self.list_url + 'windows-x64/download/'

    def tearDown(self):
        self.settings_override.disable()
        self.temp_dir.cleanup()

    def write_package(self, manifest=None):
        manifest = manifest or {
            'agent_version': '1.0.0-preview.1',
            'build_id': 'windows-x64-test-build',
            'platform': 'windows-x64',
            'release_status': 'preview',
        }
        path = self.root / 'packages/agent-windows-x64.zip'
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as package:
            package.writestr('manifest.json', json.dumps(manifest))
            package.writestr('start_agent.cmd', '@echo off\r\n')
            package.writestr('agent/agent_main.py', '# package fixture\n')
        return path

    def write_kylin_package(self, manifest=None):
        manifest = manifest or {
            'agent_version': '1.0.0-preview.1',
            'build_id': 'kylin-v10-arm64-test-build',
            'platform': 'kylin-v10-arm64',
            'release_status': 'preview',
        }
        path = self.root / 'packages/agent-kylin-v10-arm64.tar.gz'
        with tarfile.open(path, 'w:gz') as package:
            for name, text in (
                ('agent-kylin/manifest.json', json.dumps(manifest)),
                ('start_agent.sh', '#!/bin/sh\n'),
                ('agent/agent_main.py', '# package fixture\n'),
            ):
                info = tarfile.TarInfo(name)
                payload = text.encode('utf-8')
                info.size = len(payload)
                package.addfile(info, BytesIO(payload))
        return path

    def test_package_list_marks_supported_previews_available(self):
        path = self.write_package()
        kylin_path = self.write_kylin_package()
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        options = {item['platform']: item for item in response.data['data']['platforms']}
        windows = options['windows-x64']
        self.assertTrue(windows['available'])
        self.assertEqual(windows['release_status'], 'preview')
        self.assertEqual(windows['size'], path.stat().st_size)
        self.assertEqual(windows['build_id'], 'windows-x64-test-build')
        self.assertIn('Windows 11', windows['description'])
        self.assertIn('Windows 10', windows['description'])
        self.assertNotIn('kylin-v10-x86_64', options)
        kylin = options['kylin-v10-arm64']
        self.assertTrue(kylin['available'])
        self.assertEqual(kylin['release_status'], 'preview')
        self.assertEqual(kylin['size'], kylin_path.stat().st_size)
        self.assertEqual(kylin['build_id'], 'kylin-v10-arm64-test-build')
        self.assertEqual(kylin['filename'], 'agent-kylin-v10-arm64.tar.gz')

    def test_download_streams_zip_without_issuing_project_token(self):
        path = self.write_package()
        response = self.client.get(self.download_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/zip')
        self.assertIn('filename="agent-windows-x64.zip"', response['Content-Disposition'])
        self.assertEqual(response['X-Accel-Buffering'], 'no')
        self.assertEqual(b''.join(response.streaming_content), path.read_bytes())
        self.assertEqual(ApiToken.objects.count(), self.initial_token_count)

    def test_download_streams_kylin_tar_gzip_without_issuing_project_token(self):
        path = self.write_kylin_package()
        response = self.client.get(self.list_url + 'kylin-v10-arm64/download/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/gzip')
        self.assertIn('filename="agent-kylin-v10-arm64.tar.gz"', response['Content-Disposition'])
        self.assertEqual(response['X-Accel-Buffering'], 'no')
        self.assertEqual(b''.join(response.streaming_content), path.read_bytes())
        self.assertEqual(ApiToken.objects.count(), self.initial_token_count)

    def test_missing_or_unpublished_platform_returns_503(self):
        response = self.client.get(self.download_url)
        self.assertEqual(response.status_code, 503)
        self.assertIn('尚未发布', response.data['message'])
        response = self.client.get(self.list_url + 'kylin-v10-arm64/download/')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(ApiToken.objects.count(), self.initial_token_count)

    def test_invalid_manifest_is_hidden_and_not_downloadable(self):
        self.write_package({'platform': 'windows-x64', 'release_status': 'release'})
        listed = self.client.get(self.list_url)
        windows = listed.data['data']['platforms'][0]
        self.assertFalse(windows['available'])
        response = self.client.get(self.download_url)
        self.assertEqual(response.status_code, 503)

    def test_invalid_kylin_manifest_is_hidden_and_not_downloadable(self):
        self.write_kylin_package({'platform': 'kylin-v10-arm64', 'release_status': 'release'})
        listed = self.client.get(self.list_url)
        kylin = next(item for item in listed.data['data']['platforms']
                     if item['platform'] == 'kylin-v10-arm64')
        self.assertFalse(kylin['available'])
        response = self.client.get(self.list_url + 'kylin-v10-arm64/download/')
        self.assertEqual(response.status_code, 503)

    def test_unknown_platform_returns_400(self):
        response = self.client.get(self.list_url + 'linux-x64/download/')
        self.assertEqual(response.status_code, 400)

    def test_unauthenticated_and_non_member_cannot_query_or_download(self):
        self.write_package()
        anonymous = APIClient()
        self.assertEqual(anonymous.get(self.list_url).status_code, 403)
        self.assertEqual(anonymous.get(self.download_url).status_code, 403)
        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(self.list_url).status_code, 403)
        self.assertEqual(self.client.get(self.download_url).status_code, 403)
