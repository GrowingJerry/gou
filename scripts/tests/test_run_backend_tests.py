import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import run_backend_tests


class DiscoverBatchesTest(unittest.TestCase):
    def test_other_batch_includes_all_supported_django_test_layouts(self):
        with tempfile.TemporaryDirectory() as tmp:
            apps = Path(tmp)
            for name in ('standalone/tests.py', 'packaged/tests/test_items.py', 'split/test_flows.py', 'empty/models.py'):
                module = apps / name
                module.parent.mkdir(parents=True)
                module.touch()
            with patch.object(run_backend_tests, 'TEST_ROOT', apps):
                self.assertEqual(run_backend_tests.discover_batches(18), [
                    {'name': 'other', 'labels': ['apps.packaged', 'apps.split', 'apps.standalone']},
                ])
