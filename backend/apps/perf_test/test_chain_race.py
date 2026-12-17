from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import Barrier, Event
from uuid import uuid4

from django.db import close_old_connections, connection, transaction
from django.test import Client, TransactionTestCase

from apps.test_mgmt.models import ReportArtifact

from .models import PerfRun
from .test_chain import ChainFixture


class ChainRaceTests(ChainFixture, TransactionTestCase):
    def race(self, *, shared_key):
        self.dataset.rows = [{'value': i} for i in range(19)]
        self.dataset.save()
        pk = self.manual()
        entered, release, start = Event(), Event(), Barrier(2)
        key = str(uuid4())
        def slow(*args, **kwargs):
            entered.set()
            if not release.wait(6):
                raise AssertionError('claim did not become visible before network I/O')
            return self.exchange(*args, **kwargs)
        self.wire.side_effect = slow
        def click():
            close_old_connections()
            try:
                client = Client()
                client.cookies = self.client.cookies.copy()
                start.wait(timeout=5)
                return client.post(self.root + 'actions/perf/', {'id': self.scenario.pk, 'upstream': {'kind': 'manual', 'id': pk}},
                                   content_type='application/json', HTTP_IDEMPOTENCY_KEY=key if shared_key else str(uuid4()))
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(click) for _ in range(2)]
            try:
                self.assertTrue(entered.wait(5))
                done, _ = wait(futures, timeout=4, return_when=FIRST_COMPLETED)
                self.assertEqual(len(done), 1)
                busy = done.pop().result()
                self.assertEqual(busy.status_code, 409, busy.content)
            finally:
                release.set()
        results = [f.result() for f in futures]
        self.assertEqual(sorted(r.status_code for r in results), [200, 409])
        winner = next(r.json()['data'] for r in results if r.status_code == 200)
        self.assertEqual(self.linked(pk, HTTP_IDEMPOTENCY_KEY=key), winner)
        self.assertEqual(len(self.hits), 20)
        self.assertEqual(PerfRun.objects.count(), 1)
        self.assertEqual(ReportArtifact.objects.filter(source='perf').count(), 1)

    def test_two_workers_and_fresh_keys(self):
        self.race(shared_key=False)

    def test_two_workers_and_the_same_key(self):
        self.race(shared_key=True)

    def test_sqlite_persistent_write_lock_on_lookup_or_claim_is_conflict_not_http_retry(self):
        from django.db.models import F

        from apps.core.models import Project

        from .models import PerfScenario

        if connection.vendor != 'sqlite' or 'cache=shared' not in str(connection.settings_dict['NAME']):
            self.skipTest('SQLite shared-cache lock boundary')
        pk = self.manual()
        for model, row in ((Project, self.project), (PerfScenario, self.scenario)):
            entered, release = Event(), Event()
            def locker(model=model, row=row, entered=entered, release=release):
                close_old_connections()
                try:
                    with transaction.atomic():
                        model.objects.filter(pk=row.pk).update(name=F('name'))
                        entered.set()
                        release.wait(timeout=5)
                finally:
                    close_old_connections()
            with self.subTest(table=model.__name__), ThreadPoolExecutor(max_workers=1) as pool:
                held = pool.submit(locker)
                try:
                    self.assertTrue(entered.wait(2))
                    result = self.linked(pk, 409, HTTP_IDEMPOTENCY_KEY=str(uuid4()))
                    self.assertEqual(result['state'], 'processing')
                finally:
                    release.set()
                held.result()
        self.assertEqual(len(self.hits), 2)
        self.assertFalse(PerfRun.objects.exists())

    def test_sqlite_locked_report_commit_keeps_the_reservation_and_never_resends(self):
        if connection.vendor != 'sqlite' or 'cache=shared' not in str(connection.settings_dict['NAME']):
            self.skipTest('SQLite shared-cache lock boundary')
        self.dataset.rows = [{'value': i} for i in range(19)]
        self.dataset.save()
        pk = self.manual()
        sampled, locked, release = Event(), Event(), Event()

        def reader():
            close_old_connections()
            try:
                self.assertTrue(sampled.wait(5))
                with transaction.atomic():
                    self.assertEqual(PerfRun.objects.get(upstream_id=pk).reserved_calls, 1)
                    locked.set()
                    self.assertTrue(release.wait(5))
            finally:
                close_old_connections()

        def last_get(*args, **kwargs):
            response = self.exchange(*args, **kwargs)
            sampled.set()
            self.assertTrue(locked.wait(5))
            return response

        self.wire.side_effect = last_get
        key = {'HTTP_IDEMPOTENCY_KEY': str(uuid4())}
        with ThreadPoolExecutor(max_workers=1) as pool:
            held = pool.submit(reader)
            try:
                conflict = self.linked(pk, 409, **key)
            finally:
                release.set()
            held.result()
        run = PerfRun.objects.get(upstream_id=pk)
        self.assertEqual(conflict, {'run_id': run.pk, 'state': 'unconfirmed'})
        self.assertEqual(self.linked(pk, 409, **key)['run_id'], run.pk)
        self.assertEqual(self.linked(pk, 409)['run_id'], run.pk)
        self.assertEqual(run.reserved_calls, 1)
        self.assertFalse(ReportArtifact.objects.filter(source='perf').exists())
        self.assertEqual(len(self.hits), 20)
