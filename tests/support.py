import json
import unittest
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from workbench.http import create_server


class HttpCase(unittest.TestCase):
    def setUp(self):
        data = TemporaryDirectory(prefix='tactile-print-test-')
        self.addCleanup(data.cleanup)
        self.directory = data.name
        self.gaps = set()
        self.gap_lock = Lock()
        self.server = None
        self.addCleanup(self.stop)
        self.start()

    def checkpoint(self, stage, authorization):
        key = (stage, authorization.operation)
        with self.gap_lock:
            if key in self.gaps:
                self.gaps.remove(key)
                raise TimeoutError(f'Interrupted machine handoff at {stage}')

    def interrupt(self, stage, operation):
        with self.gap_lock:
            self.gaps.add((stage, operation))

    def start(self):
        self.server = create_server(self.directory, checkpoint=self.checkpoint)
        self.worker = Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.02})
        self.worker.start()

    def stop(self):
        if self.server is not None:
            self.server.shutdown()
            self.worker.join(timeout=5)
            self.server.server_close()
            self.server = None
            if self.worker.is_alive():
                raise RuntimeError('HTTP test server did not stop')

    def restart(self):
        self.stop()
        self.start()

    def call(self, path, body=None, *, status=200):
        encoded = None if body is None else json.dumps(body).encode('utf-8')
        request = Request(f'http://127.0.0.1:{self.server.server_port}' + path, data=encoded,
                          headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            result = json.load(response)
            self.assertEqual(response.code, status, (path, result))
            return result

    def prepare(self, order=('A', 'B', 'C'), *, booklets=('K', 'U', 'V', 'F'), batch='P', shift='day',
                specifications=None, measure=True, failed_imprints=()):
        if specifications is None:
            specifications = [{'booklet_type': 'tactile', 'min_um': 150, 'max_um': 180}]
        if not isinstance(booklets, dict):
            booklets = dict.fromkeys(booklets, specifications[0]['booklet_type'])
        data = {
            'batch': batch,
            'specifications': specifications,
            'sheets': [{'sheet': sheet, 'position': number, 'imprint_ok': sheet not in failed_imprints}
                       for number, sheet in enumerate(order)],
            'booklets': [{'booklet': booklet, 'booklet_type': kind} for booklet, kind in booklets.items()],
        }
        self.call('/inputs', data)
        self.call('/shifts', {'shift': shift, 'batch': batch})
        if measure:
            for sheet in order:
                self.sample(sheet, batch=batch, booklet_type=specifications[0]['booklet_type'])
        return data

    def sample(self, sheet, um=165, mark=True, *, batch='P', booklet_type='tactile', status=200):
        return self.call('/samples', {
            'batch': batch, 'sheet': sheet, 'booklet_type': booklet_type,
            'thickness_um': um, 'mark_ok': mark,
        }, status=status)

    def dispatch(self, booklet, candidates, *, request=None, shift='day', status=200):
        return self.call('/dispatch', {
            'shift': shift, 'booklet': booklet, 'request': request or f'D-{booklet}',
            'candidates': candidates,
        }, status=status)

    def press(self, booklet, *, operation=None, shift='day', status=200):
        return self.call('/press', {
            'shift': shift, 'request': f'D-{booklet}', 'operation': operation or f'M-{booklet}',
        }, status=status)

    def reconcile(self, booklet):
        return self.call('/press/reconcile', {'operation': f'M-{booklet}'})

    def takes(self, batch='P'):
        return self.call(f'/machine/takes?batch={batch}')['takes']

    def deliver(self, result, *, sheet=None, booklet=None, status=200):
        take, impression = result['take'], result['impression']
        return self.call('/deliveries', {
            'booklet': booklet or take['booklet'], 'sheet': sheet or take['sheet'],
            'operation': take['operation'], 'imprint_id': impression['imprint_id'],
        }, status=status)

    def seal(self, shift='day', seal='close-day', *, status=200):
        return self.call('/seals', {'shift': shift, 'seal': seal}, status=status)

    def queue(self, role, *, shift='day', booklet_type=None):
        path = f'/shifts/{shift}/queues/{role}'
        if booklet_type is not None:
            path += '?booklet_type=' + booklet_type
        return self.call(path)
