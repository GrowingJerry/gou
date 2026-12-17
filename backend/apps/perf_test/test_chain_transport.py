import json
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase

from apps.api_test.models import ApiRequest

from .test_chain import ChainFixture


class OrderQA(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlsplit(self.path)
        self.server.received.append(('GET', parsed.path, parse_qs(parsed.query)))
        self.send_response(204 if parsed.path == '/items' else 404)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length', 0)))
        self.server.received.append(('POST', self.path, {}))
        self.send_response(201 if self.path == '/setup' else 404)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, *args):
        pass


class BoundedTransportTests(ChainFixture, TestCase):
    simulate = False

    def exercise(self, base, received):
        self.env.base_url = base
        self.env.save()
        self.scenario.endpoint, self.scenario.users = base + '/items', 4
        self.scenario.save()
        self.dataset.rows = [{'value': 'synthetic item'}, {'value': 0}]
        self.dataset.save()
        ApiRequest.objects.create(collection=self.collection, path='/setup', method='POST', expected_status=201)
        self.allow({base + '/items': ['GET'], base + '/setup': ['POST'], base + '/another': ['GET']})
        pk = self.manual()
        self.assertEqual([method for method, *_ in received], ['GET', 'POST', 'GET', 'POST'])
        self.linked(pk, 409, scenario=self.scenario_for(base + '/another'))
        result = self.linked(pk)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(self.linked(pk), result)
        self.assertLessEqual(len(received), 20)
        reads = received[4:]
        self.assertTrue(all(method == 'GET' and path == '/items' for method, path, _ in reads))
        self.assertEqual({query['key'][0] for _, _, query in reads}, {'synthetic item', '0'})
        report = self.get(f'reports/{result["report_id"]}')
        self.assertEqual(report['total'], len(reads))
        self.assertEqual(sum(report['summary']['metrics']['samples_by_row'].values()), len(reads))
        self.assertNotIn('synthetic item', json.dumps(report))

    def test_http_over_connected_sockets_never_repeats_setup_or_exceeds_budget(self):
        # A real HTTP parser and requests/urllib3 codecs, with no listening port, DNS or external host.
        server = SimpleNamespace(received=[])
        workers = []
        def connect(conn):
            self.assertEqual((conn.host, conn.port), ('qa-fixture.invalid', 80))
            client, peer = socket.socketpair()
            def serve():
                with peer:
                    OrderQA(peer, ('local-fixture', 0), server)
            worker = Thread(target=serve, daemon=True)
            workers.append(worker)
            worker.start()
            return client
        try:
            with patch('urllib3.connection.HTTPConnection._new_conn', autospec=True, side_effect=connect):
                self.exercise('http://qa-fixture.invalid', server.received)
        finally:
            for worker in workers:
                worker.join(timeout=2)

    def test_approved_loopback_http_target(self):
        try:
            server = ThreadingHTTPServer(('127.0.0.1', 0), OrderQA)
        except PermissionError:
            self.skipTest('execution sandbox forbids binding a loopback TCP listener')
        with server:
            server.received = []
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.exercise(f'http://127.0.0.1:{server.server_port}', server.received)
            finally:
                server.shutdown()
                thread.join(timeout=2)
