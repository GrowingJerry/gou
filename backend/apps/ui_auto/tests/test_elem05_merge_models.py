import uuid

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from apps.core.models import Project
from apps.ui_auto.models import Element, ElementMergeOperation


class ElementRetirementModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='elem05_user', password='12345')
        self.project = Project.objects.create(name='elem05_project', owner=self.user)
        self.target = Element.objects.create(
            project=self.project, name='目标元素', method='css selector', value='#target',
            created_by=self.user)

    def _element(self, name='源元素', value='#source'):
        return Element.objects.create(
            project=self.project, name=name, method='css selector', value=value,
            created_by=self.user)

    def test_existing_elements_default_to_active(self):
        element = self._element()
        self.assertIsNone(element.merged_into)
        self.assertIsNone(element.retired_at)
        self.assertIsNone(element.retired_by)

    def test_active_locator_unique_still_enforced(self):
        self._element(value='#source')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._element(name='同名定位', value='#source')

    def test_retired_source_allows_new_active_same_locator(self):
        source = self._element(value='#source')
        source.merged_into = self.target
        source.retired_at = timezone.now()
        source.retired_by = self.user
        source.save()
        replacement = self._element(name='新活跃元素', value='#source')
        self.assertIsNone(replacement.merged_into)

    def test_name_unique_is_not_relaxed_for_retired_source(self):
        source = self._element(value='#source')
        source.merged_into = self.target
        source.retired_at = timezone.now()
        source.save()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._element(name='源元素', value='#other')

    def test_merge_target_is_protected(self):
        source = self._element(value='#source')
        source.merged_into = self.target
        source.retired_at = timezone.now()
        source.save()
        with self.assertRaises(ProtectedError):
            self.target.delete()


class ElementMergeOperationModelTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='elem05_op_user', password='12345')
        self.project = Project.objects.create(name='elem05_op_project', owner=self.user)

    def test_operation_defaults_and_recovery_fields(self):
        operation = ElementMergeOperation.objects.create(
            created_by=self.user,
            project=self.project,
            source_element_id=11,
            target_element_id=22,
            source_version=3,
            target_version=4,
            request_fingerprint='a' * 64,
        )
        self.assertIsInstance(operation.id, uuid.UUID)
        self.assertEqual(operation.status, 'pending')
        self.assertEqual(operation.lease_token, 0)
        self.assertEqual(operation.attempt_count, 0)
        self.assertIsNone(operation.lease_expires_at)
        self.assertIsNone(operation.started_at)
        self.assertIsNone(operation.finished_at)
        self.assertEqual(operation.result, {})

    def test_project_delete_cascades_operation_and_elements(self):
        target = Element.objects.create(
            project=self.project, name='目标', method='css selector', value='#target',
            created_by=self.user)
        source = Element.objects.create(
            project=self.project, name='退役源', method='css selector', value='#source',
            created_by=self.user, merged_into=target, retired_at=timezone.now())
        ElementMergeOperation.objects.create(
            created_by=self.user,
            project=self.project,
            source_element_id=source.id,
            target_element_id=target.id,
            source_version=0,
            target_version=0,
            request_fingerprint='b' * 64,
        )
        self.project.delete()
        self.assertFalse(ElementMergeOperation.objects.exists())
        self.assertFalse(Element.objects.exists())
