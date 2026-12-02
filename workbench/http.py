import argparse
import json
from contextlib import closing
from dataclasses import asdict, is_dataclass
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from inspect import signature
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from dispatch import promises, receipts, requests
from handover import acceptance, archive
from handover.shift import seal_shift
from press import impressions, operations, positions
from press.flow_sequence import SCHEMA as FLOW_SEQUENCE_SCHEMA
from protected import service as protected_service
from stock import batches, sampling, sheets, specifications
from workbench import intake, lookup, queues, session
from workbench.storage import DomainError, initialize_database, open_database


DESK_SCHEMAS = (
    batches.SCHEMA, sheets.SCHEMA, specifications.SCHEMA, sampling.SCHEMA,
    session.SCHEMA, requests.SCHEMA, promises.SCHEMA, receipts.SCHEMA,
    acceptance.SCHEMA, archive.SCHEMA, protected_service.DESK_SCHEMA,
)
MACHINE_SCHEMAS = (
    positions.SCHEMA, operations.SCHEMA, impressions.SCHEMA,
    FLOW_SEQUENCE_SCHEMA, protected_service.MACHINE_SCHEMA,
)


def _encode_instance(value):
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f'Cannot encode {type(value).__name__} as JSON')


def _invoke(function, body):
    try:
        arguments = signature(function).bind(**body)
    except TypeError as error:
        raise DomainError('invalid_input', str(error)) from error
    return function(*arguments.args, **arguments.kwargs)


def _query_value(query, name):
    if not query:
        return None
    if set(query) != {name} or len(query[name]) != 1:
        raise DomainError('invalid_input', f'Expected at most one {name} parameter')
    return query[name][0]


class WorkbenchRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send(self, status, result):
        encoded = json.dumps(result, default=_encode_instance, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _read_body(self):
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 1024 * 1024:
                raise ValueError('invalid body size')
            result = json.loads(self.rfile.read(size))
        except (ValueError, UnicodeError) as error:
            raise DomainError('invalid_json', 'Provide a JSON object of at most 1 MiB') from error
        if not isinstance(result, dict):
            raise DomainError('invalid_json', 'Request body must be a JSON object')
        return result

    def _post(self, desk, machine, path):
        routes = {
            ('inputs',): partial(intake.load_shift_inputs, desk, machine),
            ('shifts',): partial(session.open_shift, desk),
            ('samples',): partial(intake.submit_shift_sample, desk),
            ('dispatch',): partial(intake.submit_shift_request, desk, machine),
            ('press',): lambda shift, request, operation: intake.run_press_operation(
                desk, machine, shift, request, operation, checkpoint=self.server.checkpoint,
            ),
            ('press', 'reconcile'): partial(intake.reconcile_press_operation, desk, machine),
            ('deliveries',): partial(acceptance.accept_delivery, desk, machine),
            ('seals',): partial(seal_shift, desk),
        }
        handler = routes.get(path)
        if handler is None:
            raise DomainError('unknown_route', 'Unknown workbench route', 404)
        return _invoke(handler, self._read_body())

    def _get(self, desk, machine, path, query):
        if len(path) == 4 and path[0] == 'shifts' and path[2] == 'queues':
            return queues.list_role_queue(desk, machine, path[1], path[3], _query_value(query, 'booklet_type'))
        if path == ('machine', 'takes'):
            batch = _query_value(query, 'batch')
            batches.read_batch(desk, batch)
            return {'batch': batch, 'takes': operations.list_takes(machine, batch)}
        if query:
            raise DomainError('invalid_input', 'This read takes no query parameters')
        routes = {
            'dispatch': partial(lookup.lookup_dispatch_request, desk),
            'press': partial(lookup.lookup_press_result, machine),
            'deliveries': partial(acceptance.read_delivery_status, desk),
            'seals': partial(archive.read_shift_snapshot, desk),
            'archive': partial(lookup.lookup_sealed_booklet, desk),
        }
        if len(path) == 2 and path[0] in routes:
            return routes[path[0]](path[1])
        raise DomainError('unknown_route', 'Unknown workbench route', 404)

    def _handle(self, post):
        status = 200
        try:
            parsed = urlsplit(self.path)
            path = tuple(unquote(segment) for segment in parsed.path.split('/')[1:])
            query = parse_qs(parsed.query, keep_blank_values=True)
            if path and path[0] == 'protected-runs':
                status, result = self._route_protected(post, path)
            else:
                with closing(open_database(self.server.desk_path)) as desk, closing(open_database(self.server.machine_path)) as machine:
                    if post:
                        if query:
                            raise DomainError('invalid_input', 'POST takes parameters in its JSON body')
                        result = self._post(desk, machine, path)
                    else:
                        result = self._get(desk, machine, path, query)
        except DomainError as error:
            self._send(error.status, {'error': error.code, 'message': str(error)})
        except Exception as error:  # keep loopback clients on a JSON error instead of a dropped socket
            import traceback
            traceback.print_exc()
            self._send(500, {'error': 'internal_error', 'message': str(error)})
        else:
            self._send(status, result)

    def _route_protected(self, post, path):
        """Route /protected-runs/* with per-route database lifecycles.

        The machine query and step routes open only the machine database, so
        they keep working while the duty desk database is unavailable.
        """
        if len(path) == 1:
            if not post:
                raise DomainError('unknown_route', 'Unknown protected-runs route', 404)
            body = self._read_body()
            with closing(open_database(self.server.desk_path)) as desk, \
                    closing(open_database(self.server.machine_path)) as machine:
                return 200, protected_service.open_run(desk, machine, body)

        if len(path) == 2:
            run = path[1]
            if post:
                raise DomainError('unknown_route', 'Unknown protected-runs route', 404)
            with closing(open_database(self.server.desk_path)) as desk:
                return 200, protected_service.desk_run_view(desk, run)

        if len(path) == 3:
            run, sub = path[1], path[2]
            if sub == 'press' and not post:
                with closing(open_database(self.server.machine_path)) as machine:
                    return 200, protected_service.press_run_view(machine, run)
            if sub == 'step' and post:
                body = self._read_body()
                with closing(open_database(self.server.machine_path)) as machine:
                    return 200, protected_service.post_step(machine, run, body)
            if sub == 'reconcile' and post:
                body = self._read_body()
                with closing(open_database(self.server.desk_path)) as desk, \
                        closing(open_database(self.server.machine_path)) as machine:
                    return protected_service.reconcile_run(desk, machine, run, body)
            raise DomainError('unknown_route', 'Unknown protected-runs route', 404)

        raise DomainError('unknown_route', 'Unknown protected-runs route', 404)

    def do_POST(self):
        self._handle(post=True)

    def do_GET(self):
        self._handle(post=False)


def create_server(directory, port=0, *, checkpoint=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    desk_path = directory / 'desk.sqlite3'
    machine_path = directory / 'machine.sqlite3'
    for path, schemas in ((desk_path, DESK_SCHEMAS), (machine_path, MACHINE_SCHEMAS)):
        with closing(open_database(path)) as db:
            initialize_database(db, schemas)
    server = ThreadingHTTPServer(('127.0.0.1', port), WorkbenchRequestHandler)
    server.desk_path = desk_path
    server.machine_path = machine_path
    server.checkpoint = checkpoint
    return server


def _demo():
    from tempfile import TemporaryDirectory
    from threading import Thread
    from urllib.request import Request, urlopen

    directory = Path(__file__).resolve().parent.parent / 'samples'
    steps = json.loads((directory / 'workday.json').read_text(encoding='utf-8'))
    expectations = json.loads((directory / 'expected.json').read_text(encoding='utf-8'))
    results = {}
    with TemporaryDirectory(prefix='tactile-print-demo-') as data:
        with create_server(data) as server:
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                for step in steps:
                    body = json.dumps(step['body']).encode() if 'body' in step else None
                    request = Request(base + step['path'], data=body, headers={'Content-Type': 'application/json'})
                    with urlopen(request, timeout=5) as response:
                        results[step['id']] = json.load(response)
            finally:
                server.shutdown()
                worker.join()
    for check in expectations:
        actual = results[check['step']]
        for key in check['path']:
            actual = actual[key]
        if actual != check['value']:
            raise AssertionError(f'{check}: got {actual!r}')
    print(json.dumps({'dispatch': results['dispatch'], 'press': results['press'], 'archive': results['archive']},
                     ensure_ascii=False, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description='Tactile booklet printing workbench')
    parser.add_argument('--data-dir', default='data')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--demo', action='store_true')
    options = parser.parse_args()
    if options.demo:
        _demo()
        return
    with create_server(options.data_dir, options.port) as server:
        print(f'Listening on http://127.0.0.1:{server.server_port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


if __name__ == '__main__':
    main()
