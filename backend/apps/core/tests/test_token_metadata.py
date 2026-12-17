import hashlib
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.core.models import ApiToken, PlatformAccount, Project
from apps.core.token_service import (
    generate_token, revoke_token_by_hash, revoke_tokens_by_project,
    revoke_tokens_by_run, verify_token,
)


class TokenMetadataTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user('token-owner')
        cls.project = Project.objects.create(name='Token project', owner=cls.owner)

    def issue(self, **kwargs):
        raw = generate_token(self.project.pk, **kwargs)
        return raw, ApiToken.objects.get(token_hash=hashlib.sha256(raw.encode()).hexdigest())

    def test_success_updates_last_used_only_and_returns_timestamp(self):
        raw, token = self.issue()
        self.assertIsNone(token.last_used_at)
        self.assertIsNone(token.revoked_at)
        initial_updated = token.updated_at
        initial_count = ApiToken.objects.count()
        for now in (timezone.now(), timezone.now() + timedelta(seconds=1)):
            with patch('apps.core.token_service.timezone.now', return_value=now):
                verified = verify_token(raw)
            self.assertEqual(verified.last_used_at, now)
            token.refresh_from_db()
            self.assertEqual(token.last_used_at, now)
            self.assertEqual(token.updated_at, initial_updated)
            self.assertIsNone(token.revoked_at)
            self.assertEqual(token.token_hash, hashlib.sha256(raw.encode()).hexdigest())
            self.assertEqual(ApiToken.objects.count(), initial_count)

    def test_invalid_expired_and_revoked_never_change_last_success(self):
        raw, token = self.issue()
        for invalid in ('', 'not-issued'):
            self.assertIsNone(verify_token(invalid))
        token.refresh_from_db()
        self.assertIsNone(token.last_used_at)
        verify_token(raw)
        token.refresh_from_db()
        last_used = token.last_used_at
        ApiToken.objects.filter(pk=token.pk).update(expired_at=timezone.now() - timedelta(seconds=1))
        self.assertIsNone(verify_token(raw))
        token.refresh_from_db()
        self.assertEqual(token.last_used_at, last_used)
        self.assertIsNone(token.revoked_at)
        self.assertTrue(revoke_token_by_hash(token.token_hash))
        self.assertIsNone(verify_token(raw))
        token.refresh_from_db()
        self.assertEqual(token.last_used_at, last_used)

    def test_all_revocation_paths_record_first_timestamp(self):
        for mode in ('hash', 'project', 'run', 'rotation'):
            with self.subTest(mode=mode):
                raw, token = self.issue(deactivate_existing=False, run_id=700)
                verify_token(raw)
                token.refresh_from_db()
                last_used = token.last_used_at
                now = timezone.now()
                with patch('apps.core.token_service.timezone.now', return_value=now):
                    if mode == 'hash':
                        self.assertTrue(revoke_token_by_hash(token.token_hash))
                    elif mode == 'project':
                        self.assertGreaterEqual(revoke_tokens_by_project(self.project.pk, 'ui'), 1)
                    elif mode == 'run':
                        self.assertEqual(revoke_tokens_by_run(700), 1)
                    else:
                        generate_token(self.project.pk)
                token.refresh_from_db()
                self.assertFalse(token.is_active)
                self.assertEqual(token.revoked_at, now)
                self.assertEqual(token.updated_at, now)
                self.assertEqual(token.last_used_at, last_used)
                self.assertFalse(revoke_token_by_hash(token.token_hash))
                revoke_tokens_by_project(self.project.pk)
                revoke_tokens_by_run(700)
                token.refresh_from_db()
                self.assertEqual(token.revoked_at, now)
                self.assertIsNone(verify_token(raw))

    def test_project_revocation_preserves_other_project_and_subsystem(self):
        raw, token = self.issue(subsystem='api')
        other = Project.objects.create(name='Other token project', owner=self.owner)
        other_raw = generate_token(other.pk)
        revoke_tokens_by_project(self.project.pk, subsystem='ui')
        self.assertIsNotNone(verify_token(raw))
        self.assertIsNotNone(verify_token(other_raw))
        token.refresh_from_db()
        self.assertIsNone(token.revoked_at)
        self.assertEqual(revoke_tokens_by_project(self.project.pk, subsystem='api'), 1)
        self.assertEqual(revoke_tokens_by_project(self.project.pk, subsystem='api'), 0)
        self.assertIsNotNone(verify_token(other_raw))

    def test_revocation_logs_do_not_include_hash_or_raw(self):
        raw, token = self.issue()
        with self.assertLogs('apps.core.token_service', level='INFO') as logs:
            revoke_token_by_hash(token.token_hash)
            revoke_token_by_hash(token.token_hash)
        output = str(logs.output)
        self.assertNotIn(raw, output)
        self.assertNotIn(token.token_hash, output)
        self.assertNotIn(token.token_hash[:8], output)


class TokenMetadataAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user('metadata-owner')
        cls.member = User.objects.create_user('metadata-member')
        cls.outsider = User.objects.create_user('metadata-outsider')
        cls.staff = User.objects.create_user('metadata-staff', is_staff=True, is_superuser=True)
        cls.supervisor = User.objects.create_user('metadata-supervisor')
        PlatformAccount.objects.create(user=cls.supervisor, role='supervisor')
        cls.project = Project.objects.create(name='Metadata project', owner=cls.owner)
        cls.project.members.add(cls.member)
        cls.other = Project.objects.create(name='Other metadata project', owner=cls.outsider)
        cls.raw = generate_token(cls.project.pk, created_by=cls.owner)
        cls.token = ApiToken.objects.get(token_hash=hashlib.sha256(cls.raw.encode()).hexdigest())
        verify_token(cls.raw)
        revoke_token_by_hash(cls.token.token_hash)
        cls.url = reverse('project-tokens', kwargs={'pk': cls.project.pk})

    def test_supervisor_receives_project_metadata_without_secrets(self):
        self.client.force_login(self.supervisor)
        response = self.client.get(self.url, {'page_size': 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        data = response.json()['data']
        self.assertEqual(data['page_size'], 1)
        self.assertEqual(data['count'], ApiToken.objects.filter(project=self.project).count())
        row = data['results'][0]
        self.assertEqual(set(row), {'id', 'project_id', 'subsystem', 'run_id', 'is_active',
            'created_by_id', 'created_at', 'expired_at', 'last_used_at', 'revoked_at'})
        self.assertEqual(row['project_id'], self.project.pk)
        self.assertEqual(row['created_by_id'], self.owner.pk)
        self.assertFalse(row['is_active'])
        self.assertIsNotNone(row['last_used_at'])
        self.assertIsNotNone(row['revoked_at'])
        for secret in (self.raw, self.token.token_hash, 'token_hash', 'raw_token'):
            self.assertNotIn(secret, response.content.decode())
        response = self.client.get(self.url, {'page_size': 100})
        self.assertTrue(all(row['project_id'] == self.project.pk
                            for row in response.json()['data']['results']))

    def test_anonymous_owner_member_outsider_and_legacy_staff_denied(self):
        self.assertEqual(self.client.get(self.url).status_code, 403)
        for user in (self.owner, self.member, self.outsider, self.staff):
            self.client.force_login(user)
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn(self.raw, response.content.decode())
            self.assertNotIn(self.token.token_hash, response.content.decode())

    def test_inactive_supervisor_denied(self):
        self.client.force_login(self.supervisor)
        User.objects.filter(pk=self.supervisor.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_method_missing_project_and_pagination_validation(self):
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.post(self.url).status_code, 405)
        missing_url = reverse('project-tokens', kwargs={'pk': 999999})
        self.assertEqual(self.client.get(missing_url).status_code, 404)
        for params in ({'page': 'bad'}, {'page': 0}, {'page': 999}, {'page_size': 'bad'}):
            self.assertEqual(self.client.get(self.url, params).status_code, 400)
