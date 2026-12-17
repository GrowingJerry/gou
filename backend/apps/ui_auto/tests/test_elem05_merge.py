import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import mock, skipIf

from django.contrib.auth.models import User
from django.db import close_old_connections, connection
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import Project
from apps.ui_auto.models import (
    BatchPickItem, BatchPickTask, Element, ElementChangeLog, ElementMergeOperation,
    HealCandidate, RecordSession, RecordStep, TestReport,
)
from apps.ui_auto.services.element_admin import _is_orphan, _orphan_queryset, cleanup_orphans
from apps.ui_auto.services.element_merge import (
    MergeChainError, _execute, _fingerprint, confirm_merge, resolve_element,
    scan_expired_operations,
)


class MergeAPITestBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='merge_user', password='12345')
        self.other = User.objects.create_user(username='merge_other', password='12345')
        self.project = Project.objects.create(name='merge_project', owner=self.user)
        self.source = Element.objects.create(
            project=self.project, name='源元素', method='css selector', value='#source',
            created_by=self.user)
        self.target = Element.objects.create(
            project=self.project, name='目标元素', method='css selector', value='#target',
            created_by=self.user)
        self.session = RecordSession.objects.create(
            project=self.project, name='合并会话', host='https://e.com', created_by=self.user)
        self.step = RecordStep.objects.create(
            session=self.session, seq=1, action='click', method='css selector',
            value='#source-snapshot', element=self.source)
        self.report = TestReport.objects.create(project=self.project, host='https://e.com')
        self.heal = HealCandidate.objects.create(
            run=self.report, element=self.source, old_method='css selector', old_value='#source')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f'/api/v1/ui/elements/{self.source.id}/merge/'
        self.activity_patch = mock.patch(
            'apps.ui_auto.services.element_merge._activity_blockers', return_value=[])
        self.activity_patch.start()
        self.addCleanup(self.activity_patch.stop)

    def payload(self, **overrides):
        data = {
            'target': self.target.id,
            'source_version': self.source.locators_version,
            'target_version': self.target.locators_version,
            'merge_operation_id': str(uuid.uuid4()),
        }
        data.update(overrides)
        return data

    def confirm(self, **overrides):
        return self.client.post(self.url, self.payload(**overrides), format='json')

    def test_success_retires_source_and_preserves_history(self):
        response = self.confirm()
        self.assertEqual(response.status_code, 200, response.data)
        self.source.refresh_from_db()
        self.step.refresh_from_db()
        self.heal.refresh_from_db()
        self.assertEqual(self.source.merged_into_id, self.target.id)
        self.assertIsNotNone(self.source.retired_at)
        self.assertEqual(self.source.retired_by_id, self.user.id)
        self.assertEqual(self.step.element_id, self.target.id)
        self.assertEqual(self.step.value, '#source-snapshot')
        self.assertEqual(self.heal.element_id, self.source.id)
        operation = ElementMergeOperation.objects.get()
        self.assertEqual(operation.status, 'succeeded')
        self.assertEqual(operation.result['rebound_steps'], 1)
        self.assertEqual(operation.result['source_id'], self.source.id)
        self.assertEqual(ElementChangeLog.objects.get().detail['operation_id'], str(operation.id))

    def test_success_replay_does_not_rebind_or_duplicate_audit(self):
        operation_id = self.payload()['merge_operation_id']
        first = self.confirm(merge_operation_id=operation_id)
        second = self.confirm(merge_operation_id=operation_id)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.data['data']['status'], 'succeeded')
        self.assertEqual(ElementChangeLog.objects.count(), 1)
        self.assertEqual(ElementMergeOperation.objects.count(), 1)
        self.assertEqual(ElementMergeOperation.objects.get().attempt_count, 1)

    def test_same_id_different_parameters_returns_fingerprint_conflict(self):
        operation_id = self.payload()['merge_operation_id']
        self.confirm(merge_operation_id=operation_id)
        response = self.confirm(merge_operation_id=operation_id, target_version=99)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['data']['reason'], 'operation_fingerprint_conflict')

    def test_required_fields_are_enforced(self):
        response = self.client.post(self.url, {'target': self.target.id}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_version_conflict_persists_blocked_without_business_changes(self):
        response = self.confirm(source_version=99)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['data']['reason'], 'merge_blocked')
        operation = ElementMergeOperation.objects.get()
        self.assertEqual(operation.status, 'blocked')
        self.assertEqual(operation.block_type, 'version_conflict')
        self.source.refresh_from_db()
        self.step.refresh_from_db()
        self.assertIsNone(self.source.merged_into)
        self.assertEqual(self.step.element_id, self.source.id)
        replay = self.confirm(merge_operation_id=str(operation.id))
        self.assertEqual(replay.status_code, 409)

    def test_script_block_persists_and_new_uuid_retries(self):
        with mock.patch('apps.ui_auto.services.element_merge.build_impact', return_value={
                'total_cases': 0, 'total_steps': 0, 'cases': [], 'script_refs': ['正式用例'],
                'script_scan_unavailable': False}):
            response = self.confirm()
        self.assertEqual(response.status_code, 409)
        operation = ElementMergeOperation.objects.get()
        self.assertEqual(operation.status, 'blocked')
        self.assertEqual(operation.block_type, 'script_refs')
        response = self.confirm()
        self.assertEqual(response.status_code, 200)

    def test_script_scan_unavailable_is_blocked(self):
        with mock.patch('apps.ui_auto.services.element_merge.build_impact', return_value={
                'total_cases': 0, 'total_steps': 0, 'cases': [], 'script_refs': [],
                'script_scan_unavailable': True}):
            response = self.confirm()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(ElementMergeOperation.objects.get().block_type,
                         'script_scan_unavailable')

    def test_redis_scan_failure_is_blocked_instead_of_no_activity(self):
        self.activity_patch.stop()
        with mock.patch(
                'apps.ui_auto.services.repick_service.redis_runtime.is_available',
                return_value=True), mock.patch(
                'apps.ui_auto.services.repick_service.agent_channel.scan_repick_states',
                side_effect=RuntimeError('scan failed')):
            response = self.confirm()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['data']['block_type'], 'repick_state_unavailable')
        self.source.refresh_from_db()
        self.assertIsNone(self.source.merged_into)

    def test_stale_lease_cannot_commit_business_changes(self):
        operation = ElementMergeOperation.objects.create(
            id=uuid.uuid4(), created_by=self.user, project=self.project,
            source_element_id=self.source.id, target_element_id=self.target.id,
            source_version=0, target_version=0, request_fingerprint='c' * 64,
            lease_token=2, lease_expires_at=timezone.now() + timedelta(seconds=60))
        stale = ElementMergeOperation.objects.get(pk=operation.pk)
        stale.lease_token = 1
        code, _ = _execute(stale)
        self.assertEqual(code, 409)
        operation.refresh_from_db()
        self.source.refresh_from_db()
        self.step.refresh_from_db()
        self.assertEqual(operation.status, 'pending')
        self.assertEqual(operation.lease_token, 2)
        self.assertIsNone(self.source.merged_into)
        self.assertEqual(self.step.element_id, self.source.id)
        self.assertFalse(ElementChangeLog.objects.exists())

    def test_alive_pending_returns_202_without_second_business_transaction(self):
        operation_id = self.payload()['merge_operation_id']
        operation = ElementMergeOperation.objects.create(
            id=uuid.UUID(operation_id), created_by=self.user, project=self.project,
            source_element_id=self.source.id, target_element_id=self.target.id,
            source_version=0, target_version=0,
            request_fingerprint=_fingerprint(
                self.user, self.project, self.source, self.target, 0, 0),
            lease_token=3, attempt_count=2,
            lease_expires_at=timezone.now() + timedelta(seconds=60))
        response = self.confirm(merge_operation_id=operation_id)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(ElementMergeOperation.objects.get(pk=operation.pk).lease_token, 3)
        self.assertFalse(ElementChangeLog.objects.exists())

    def test_expired_pending_is_taken_over_with_new_fencing_token(self):
        operation_id = self.payload()['merge_operation_id']
        operation = ElementMergeOperation.objects.create(
            id=uuid.UUID(operation_id), created_by=self.user, project=self.project,
            source_element_id=self.source.id, target_element_id=self.target.id,
            source_version=0, target_version=0,
            request_fingerprint=_fingerprint(
                self.user, self.project, self.source, self.target, 0, 0),
            lease_token=3, attempt_count=2,
            lease_expires_at=timezone.now() - timedelta(seconds=1))
        response = self.confirm(merge_operation_id=operation_id)
        self.assertEqual(response.status_code, 200, response.data)
        operation.refresh_from_db()
        self.assertEqual(operation.lease_token, 4)
        self.assertEqual(operation.attempt_count, 3)
        self.assertEqual(operation.status, 'succeeded')

    def test_failed_operation_retries_with_all_prechecks(self):
        operation_id = self.payload()['merge_operation_id']
        operation = ElementMergeOperation.objects.create(
            id=uuid.UUID(operation_id), created_by=self.user, project=self.project,
            source_element_id=self.source.id, target_element_id=self.target.id,
            source_version=0, target_version=0,
            request_fingerprint=_fingerprint(
                self.user, self.project, self.source, self.target, 0, 0),
            status='failed', error_code='merge_failed', lease_token=2, attempt_count=2)
        response = self.confirm(merge_operation_id=operation_id)
        self.assertEqual(response.status_code, 200, response.data)
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'succeeded')
        self.assertEqual(operation.lease_token, 3)

    def test_permission_revocation_marks_failed(self):
        operation_id = self.payload()['merge_operation_id']
        operation = ElementMergeOperation.objects.create(
            id=uuid.UUID(operation_id), created_by=self.user, project=self.project,
            source_element_id=self.source.id, target_element_id=self.target.id,
            source_version=0, target_version=0,
            request_fingerprint=_fingerprint(
                self.user, self.project, self.source, self.target, 0, 0),
            lease_expires_at=timezone.now() - timedelta(seconds=1))
        self.project.owner = self.other
        self.project.save()
        scan_expired_operations()
        operation.refresh_from_db()
        self.assertEqual(operation.status, 'failed')
        self.assertEqual(operation.error_code, 'permission_revoked')

    def test_operation_detail_is_creator_only(self):
        response = self.confirm()
        operation = ElementMergeOperation.objects.get()
        url = f'/api/v1/ui/element-merge-operations/{operation.id}/'
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_retired_source_direct_update_is_rejected(self):
        self.confirm()
        response = self.client.post(
            f'/api/v1/ui/elements/{self.source.id}/update-locator/',
            {'method': 'css selector', 'value': '#new', 'expected_version': 0}, format='json')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['data']['reason'], 'element_retired')

    def test_active_batch_pick_blocks_merge(self):
        self.activity_patch.stop()
        task = BatchPickTask.objects.create(
            project=self.project, status='paused', created_by=self.user)
        BatchPickItem.objects.create(
            task=task, element=self.source, status='picked')
        with mock.patch('apps.ui_auto.repick_views.repick_service.active_element_blockers',
                        return_value=[]):
            response = self.confirm()
        self.assertEqual(response.status_code, 409)
        operation = ElementMergeOperation.objects.get()
        self.assertEqual(operation.block_type, 'active_tasks')
        self.assertIn('picked', [row['status'] for row in operation.result['active_tasks']])


class MergeHistoryAndCleanupTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='merge_history_user', password='12345')
        self.project = Project.objects.create(name='merge_history_project', owner=self.user)
        self.target = Element.objects.create(
            project=self.project, name='目标', method='css selector', value='#target',
            created_by=self.user, auto_created=True)
        self.source = Element.objects.create(
            project=self.project, name='源', method='css selector', value='#source',
            created_by=self.user, auto_created=True)
        self.source.merged_into = self.target
        self.source.retired_at = timezone.now()
        self.source.save()

    def test_history_id_resolves_to_final_active_element(self):
        self.assertEqual(resolve_element(self.source.id, self.project.id).id, self.target.id)

    def test_chain_cycle_is_safe_failure(self):
        self.target.merged_into = self.source
        self.target.save()
        with self.assertRaises(MergeChainError):
            resolve_element(self.source.id, self.project.id)

    def test_retired_source_target_and_operation_are_not_orphans(self):
        operation = ElementMergeOperation.objects.create(
            id=uuid.uuid4(), created_by=self.user, project=self.project,
            source_element_id=self.source.id, target_element_id=self.target.id,
            source_version=0, target_version=0, request_fingerprint='a' * 64)
        old = timezone.now() - timedelta(days=8)
        Element.objects.filter(pk=self.source.pk).update(updated_at=old)
        Element.objects.filter(pk=self.target.pk).update(updated_at=old)
        self.assertFalse(_is_orphan(self.source))
        self.assertFalse(_is_orphan(self.target))
        self.assertFalse(_orphan_queryset(self.project).exists())
        self.assertTrue(ElementMergeOperation.objects.filter(pk=operation.pk).exists())

    def test_plain_old_auto_element_still_cleans_up(self):
        element = Element.objects.create(
            project=self.project, name='普通自动孤儿', method='css selector', value='#orphan',
            created_by=self.user, auto_created=True)
        Element.objects.filter(pk=element.pk).update(
            updated_at=timezone.now() - timedelta(days=8))
        element.refresh_from_db()
        self.assertTrue(_is_orphan(element))
        result = cleanup_orphans(self.project)
        self.assertEqual(result['deleted'], 1)
        self.assertFalse(Element.objects.filter(pk=element.pk).exists())


class MergeOperationRaceTest(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='merge_race_user', password='12345')
        self.project = Project.objects.create(name='merge_race_project', owner=self.user)
        self.source = Element.objects.create(
            project=self.project, name='竞态源', method='css selector', value='#source',
            created_by=self.user)
        self.target = Element.objects.create(
            project=self.project, name='竞态目标', method='css selector', value='#target',
            created_by=self.user)

    @skipIf(connection.vendor == 'sqlite', '并发唯一约束恢复需在 PostgreSQL 验证')
    def test_same_uuid_concurrent_creation_recovers_without_broken_transaction(self):
        operation_id = uuid.uuid4()
        barrier = threading.Barrier(3)

        def confirm():
            close_old_connections()
            try:
                barrier.wait(timeout=30)
                code, _ = confirm_merge(
                    self.user, self.source, self.target, 0, 0, operation_id)
                return code
            except Exception as exc:  # noqa: BLE001 结果回传主线程断言
                return exc
            finally:
                close_old_connections()

        with mock.patch(
                'apps.ui_auto.services.element_merge._activity_blockers', return_value=[]):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(confirm) for _ in range(2)]
                barrier.wait(timeout=30)
                codes = [future.result(timeout=30) for future in futures]

        self.assertTrue(all(isinstance(code, int) for code in codes), codes)
        self.assertTrue(set(codes).issubset({200, 202}), codes)
        operation = ElementMergeOperation.objects.get(pk=operation_id)
        self.source.refresh_from_db()
        self.assertEqual(operation.status, 'succeeded')
        self.assertEqual(self.source.merged_into_id, self.target.id)
        self.assertEqual(ElementMergeOperation.objects.count(), 1)
        self.assertEqual(ElementChangeLog.objects.count(), 1)
