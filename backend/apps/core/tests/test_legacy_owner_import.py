from contextlib import redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path

from django.contrib.auth.models import User
from django.test import TestCase

from apps.core.models import Project
from apps.core.tests.factories import create_supervisor


class LegacyImportOwnerTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        path = Path(__file__).resolve().parents[4] / 'scripts' / 'migrate_legacy.py'
        spec = spec_from_file_location('legacy_owner_import', path)
        cls.importer = module_from_spec(spec)
        spec.loader.exec_module(cls.importer)

    def test_missing_or_ineligible_first_owner_requires_manual_resolution(self):
        member = User.objects.create_user('member')
        lead = create_supervisor('lead')
        with redirect_stdout(StringIO()):
            for names in ('former,lead', 'member,lead', 'member'):
                with self.subTest(names=names), self.assertRaisesRegex(ValueError, '负责人'):
                    self.importer.migrate_one_project({'id': 9, 'user': names}, None)
        self.assertFalse(Project.objects.exists())
        self.assertFalse(hasattr(member, 'platform_account'))
        self.assertFalse(lead.is_staff)

    def test_keeps_supervisor_and_member_identities(self):
        lead = create_supervisor('first')
        member = User.objects.create_user('second')
        owner, members = self.importer.parse_users(' first , second ')
        self.assertEqual((owner, members), (lead, [member]))
