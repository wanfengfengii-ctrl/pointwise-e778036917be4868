"""Protected dual-booklet run service (HTTP-facing operations).

The machine-side tables (``protected_run_meta`` / ``protected_steps``) hold
everything the machine endpoints need, so ``GET .../press`` and
``POST .../step`` keep working when the duty desk database is unavailable.
The desk-side ``protected_runs`` row tracks installation and reconciliation;
``protected_receipts`` is the verified copy of the real press receipts.
"""
import json
from dataclasses import dataclass

from dispatch.receipts import list_confirmed_takes, read_press_fact
from dispatch.requests import read_request
from protected.planner import (
    derive_state,
    enumerate_terminal_consumptions,
    safe_open_sheets,
)
from press.flow_sequence import allocate_sequence
from press.positions import MachinePosition, consume_position as consume_position_row
from workbench.session import read_shift
from workbench.storage import DomainError, identifier, transaction


DESK_SCHEMA = '''
CREATE TABLE IF NOT EXISTS protected_runs (
    run TEXT PRIMARY KEY NOT NULL,
    shift TEXT NOT NULL REFERENCES shifts(shift),
    batch TEXT NOT NULL REFERENCES paper_batches(batch),
    requests TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ready', 'reconciled')),
    result TEXT,
    created_seq INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS protected_receipts (
    run TEXT NOT NULL REFERENCES protected_runs(run),
    step INTEGER NOT NULL,
    operation TEXT NOT NULL UNIQUE,
    request TEXT NOT NULL,
    booklet TEXT NOT NULL,
    batch TEXT NOT NULL,
    sheet TEXT NOT NULL,
    sequence INTEGER NOT NULL UNIQUE,
    imprint_id TEXT NOT NULL UNIQUE,
    quality TEXT NOT NULL CHECK (quality IN ('pass', 'fail')),
    PRIMARY KEY (run, step)
);
'''

MACHINE_SCHEMA = '''
CREATE TABLE IF NOT EXISTS protected_run_meta (
    run TEXT PRIMARY KEY NOT NULL,
    shift TEXT NOT NULL,
    batch TEXT NOT NULL,
    requests TEXT NOT NULL,
    commitments TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'complete', 'stopped')),
    result TEXT
);
CREATE TABLE IF NOT EXISTS protected_steps (
    run TEXT NOT NULL,
    step INTEGER NOT NULL,
    operation TEXT NOT NULL UNIQUE,
    request TEXT NOT NULL,
    booklet TEXT NOT NULL,
    batch TEXT NOT NULL,
    sheet TEXT NOT NULL,
    sequence INTEGER NOT NULL UNIQUE,
    imprint_id TEXT NOT NULL UNIQUE,
    imprint_ok INTEGER NOT NULL,
    quality TEXT NOT NULL CHECK (quality IN ('pass', 'fail')),
    PRIMARY KEY (run, step)
);
'''


@dataclass(frozen=True)
class ProtectedInspection:
    passed: bool
    reason: str
    origin: dict | None = None


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _require_identifier(body, name):
    value = body.get(name) if isinstance(body, dict) else None
    try:
        return identifier(value, name)
    except DomainError:
        raise DomainError('invalid_input', f'{name} must be a nonempty printable identifier', 400)


def _parse_open_requests(body):
    requests = body.get('requests')
    if not isinstance(requests, list) or len(requests) != 2:
        raise DomainError('invalid_input', 'requests must be an array of exactly two original dispatch numbers', 400)
    parsed = []
    for item in requests:
        try:
            parsed.append(identifier(item, 'request'))
        except DomainError:
            raise DomainError('invalid_input', 'Each request must be a nonempty printable identifier', 400)
    if parsed[0] == parsed[1]:
        raise DomainError('protected_requests_duplicate', 'The two protected orders must be different dispatch numbers', 409)
    return parsed


def receipt_dict(row):
    return {
        'run': row['run'],
        'step': row['step'],
        'request': row['request'],
        'booklet': row['booklet'],
        'sheet': row['sheet'],
        'operation': row['operation'],
        'sequence': row['sequence'],
        'imprint_id': row['imprint_id'],
        'quality': row['quality'],
    }


def _order_from_meta(meta):
    loaded = json.loads(meta['requests'])
    return [(item['request'], item['booklet'], tuple(item['candidates'])) for item in loaded]


def _position_map(machine, batch):
    return {row['sheet']: row['position'] for row in machine.execute(
        'SELECT sheet, position FROM machine_positions WHERE batch = ?', (batch,))}


def _consumed_sheets(machine, batch):
    return {row['sheet'] for row in machine.execute(
        'SELECT sheet FROM machine_positions WHERE batch = ? AND consumed = 1', (batch,))}


def _ordinary_commitments(desk, batch, group_requests):
    rows = desk.execute('''
        SELECT r.request, r.candidates FROM dispatch_requests r
        JOIN shifts s USING (shift)
        JOIN promise_states p USING (request)
        WHERE s.batch = ? AND p.status = 'accepted'
          AND NOT EXISTS (SELECT 1 FROM press_facts f WHERE f.request = r.request)
    ''', (batch,)).fetchall()
    return {
        row['request']: tuple(json.loads(row['candidates']))
        for row in rows if row['request'] not in group_requests
    }


def _assert_batch_clear_of_unverified(desk, machine, batch):
    active = desk.execute('''
        SELECT i.operation FROM feed_intents i
        JOIN dispatch_requests r USING (request)
        JOIN shifts s USING (shift)
        LEFT JOIN press_facts f ON f.operation = i.operation
        WHERE s.batch = ? AND i.candidates IS NOT NULL AND f.operation IS NULL
    ''', (batch,)).fetchall()
    if active:
        raise DomainError(
            'protected_unverified_take',
            'The batch has an ordinary authorization whose real take is not reconciled', 409)
    fact_operations = {row['operation'] for row in desk.execute('SELECT operation FROM press_facts')}
    machine_takes = machine.execute(
        'SELECT operation FROM machine_takes WHERE batch = ?', (batch,)).fetchall()
    for take in machine_takes:
        if take['operation'] not in fact_operations:
            raise DomainError(
                'protected_unverified_take',
                'The batch contains a real take that has not been reconciled to the duty desk', 409)


def _derive_active_state(machine, meta):
    steps = machine.execute(
        'SELECT * FROM protected_steps WHERE run = ? ORDER BY step', (meta['run'],)).fetchall()
    order = _order_from_meta(meta)
    index, bads = derive_state(len(order), steps)
    return steps, order, index, bads


# ---------------------------------------------------------------------------
# Open / install
# ---------------------------------------------------------------------------

def open_run(desk, machine, body):
    run = _require_identifier(body, 'run')
    shift = _require_identifier(body, 'shift')
    requests = _parse_open_requests(body)
    if not isinstance(body, dict) or set(body) - {'run', 'shift', 'requests'}:
        raise DomainError('invalid_input', 'Open body accepts only run, shift and requests', 400)

    existing = desk.execute('SELECT * FROM protected_runs WHERE run = ?', (run,)).fetchone()
    if existing is not None:
        if existing['shift'] != shift or json.loads(existing['requests']) != requests:
            raise DomainError(
                'protected_run_conflict',
                'This protected run number already exists with different shift, orders or order', 409)
        return desk_run_view(desk, run)

    shift_row = desk.execute('SELECT batch FROM shifts WHERE shift = ?', (shift,)).fetchone()
    if shift_row is None:
        raise DomainError('unknown_shift', f'Unknown shift {shift}', 404)
    batch = shift_row['batch']

    sibling = desk.execute('SELECT run FROM protected_runs WHERE batch = ?', (batch,)).fetchone()
    if sibling is not None:
        raise DomainError(
            'protected_group_exists',
            f'Batch {batch} already has protected run {sibling["run"]}; only one group per batch', 409)

    loaded = []
    for request_no in requests:
        dispatch = read_request(desk, request_no)  # raises unknown_request -> 404
        if dispatch.shift != shift:
            raise DomainError(
                'protected_shift_mismatch',
                f'Original dispatch {request_no} belongs to another shift', 409)
        state = desk.execute(
            'SELECT status FROM promise_states WHERE request = ?', (request_no,)).fetchone()
        if state is None or state['status'] != 'accepted' or read_press_fact(desk, request_no) is not None:
            raise DomainError(
                'protected_request_not_accepted',
                f'Original dispatch {request_no} must be accepted and not already taken', 409)
        if desk.execute('SELECT 1 FROM feed_intents WHERE request = ?', (request_no,)).fetchone() is not None:
            raise DomainError(
                'protected_request_bound',
                f'Original dispatch {request_no} is already bound to a machine operation', 409)
        bound = machine.execute(
            'SELECT operation FROM machine_operations WHERE request = ? OR booklet = ?',
            (request_no, dispatch.booklet)).fetchone()
        if bound is not None:
            raise DomainError(
                'protected_request_bound',
                f'Booklet {dispatch.booklet} already has a machine operation', 409)
        loaded.append({
            'request': request_no,
            'booklet': dispatch.booklet,
            'candidates': list(dispatch.candidates),
        })

    _assert_batch_clear_of_unverified(desk, machine, batch)

    commitments = _ordinary_commitments(desk, batch, set(requests))
    position_of = _position_map(machine, batch)
    blocked = _consumed_sheets(machine, batch)
    blocked.update(take['sheet'] for take in list_confirmed_takes(desk, batch))
    order = [(item['request'], item['booklet'], tuple(item['candidates'])) for item in loaded]

    opens = safe_open_sheets(order, commitments, blocked, position_of=position_of)
    if not opens:
        # No realizable robust arrangement: leave every original order untouched.
        raise DomainError(
            'protected_no_arrangement',
            'No arrangement guarantees both booklets with at most one bad imprint while preserving commitments',
            409)

    with transaction(desk):
        desk.execute(
            'INSERT INTO protected_runs (run, shift, batch, requests, status, result, created_seq) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (run, shift, batch, json.dumps(requests), 'ready', None, 0))
    with transaction(machine):
        machine.execute(
            'INSERT INTO protected_run_meta (run, shift, batch, requests, commitments, status, result) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (run, shift, batch, json.dumps(loaded), json.dumps(commitments), 'active', None))
    return desk_run_view(desk, run)


# ---------------------------------------------------------------------------
# Desk query
# ---------------------------------------------------------------------------

def desk_run_view(desk, run):
    row = desk.execute('SELECT * FROM protected_runs WHERE run = ?', (run,)).fetchone()
    if row is None:
        raise DomainError('unknown_protected_run', f'Unknown protected run {run}', 404)
    requests = json.loads(row['requests'])
    if row['status'] == 'ready':
        return {
            'run': run,
            'shift': row['shift'],
            'requests': requests,
            'status': 'ready',
            'result': None,
            'receipts': [],
        }
    receipts = [
        receipt_dict(row)
        for row in desk.execute(
            'SELECT * FROM protected_receipts WHERE run = ? ORDER BY step', (run,))
    ]
    return {
        'run': run,
        'shift': row['shift'],
        'requests': requests,
        'status': 'reconciled',
        'result': row['result'],
        'receipts': receipts,
    }


# ---------------------------------------------------------------------------
# Machine query (machine database only — works with the desk library offline)
# ---------------------------------------------------------------------------

def press_run_view(machine, run):
    meta = machine.execute('SELECT * FROM protected_run_meta WHERE run = ?', (run,)).fetchone()
    if meta is None:
        raise DomainError('unknown_protected_run', f'Unknown protected run {run}', 404)
    steps, order, index, bads = _derive_active_state(machine, meta)
    receipts = [receipt_dict(step) for step in steps]

    stopped = bads >= 2
    complete = index >= len(order)
    if meta['status'] in ('complete', 'stopped') or complete or stopped:
        status = 'stopped' if (stopped or meta['status'] == 'stopped') else 'complete'
        return {'run': run, 'status': status, 'receipts': receipts, 'next': None}

    consumed = _consumed_sheets(machine, meta['batch'])
    opens = safe_open_sheets(
        order, json.loads(meta['commitments']), consumed,
        index=index, bads=bads, position_of=_position_map(machine, meta['batch']))
    if not opens:
        # Defensive: the recorded history was produced through safe opens, so
        # this only happens if the state was tampered with.  Report terminal
        # rather than offering an empty step.
        return {'run': run, 'status': 'stopped', 'receipts': receipts, 'next': None}
    nxt = {
        'step': len(steps) + 1,
        'request': order[index][0],
        'booklet': order[index][1],
        'sheets': list(opens),
    }
    return {'run': run, 'status': 'active', 'receipts': receipts, 'next': nxt}


# ---------------------------------------------------------------------------
# One real press step
# ---------------------------------------------------------------------------

def post_step(machine, run, body):
    if not isinstance(body, dict):
        raise DomainError('invalid_json', 'Request body must be a JSON object', 400)
    if 'step' not in body:
        raise DomainError('invalid_input', 'step is required', 400)
    step_number = body['step']
    if type(step_number) is not int or step_number < 1:
        raise DomainError('invalid_input', 'step must be a positive integer', 400)
    sheet = body.get('sheet')
    if sheet is not None:
        try:
            identifier(sheet, 'sheet')
        except DomainError:
            raise DomainError('invalid_input', 'sheet must be a nonempty printable identifier', 400)
    unexpected = set(body) - {'step', 'sheet'}
    if unexpected:
        raise DomainError('invalid_input', f'Unexpected step fields: {sorted(unexpected)}', 400)

    existing = machine.execute(
        'SELECT * FROM protected_steps WHERE run = ? AND step = ?', (run, step_number)).fetchone()
    if existing is not None:
        # Replay of a successful step: same number and same parameters only
        # re-claims the original receipt; a changed sheet is a conflict.
        if sheet is not None and sheet != existing['sheet']:
            raise DomainError(
                'protected_step_conflict',
                'Replaying a step with different parameters returns the original execution only', 409)
        return receipt_dict(existing)

    meta = machine.execute('SELECT * FROM protected_run_meta WHERE run = ?', (run,)).fetchone()
    if meta is None:
        raise DomainError('unknown_protected_run', f'Unknown protected run {run}', 404)
    steps = machine.execute(
        'SELECT * FROM protected_steps WHERE run = ? ORDER BY step', (run,)).fetchall()
    expected_step = len(steps) + 1
    if step_number != expected_step:
        raise DomainError(
            'protected_step_order',
            f'Step {step_number} is out of order; the next step is {expected_step}', 409)
    if meta['status'] != 'active':
        raise DomainError('protected_run_terminal', 'The protected run is already at a terminal state', 409)

    order = _order_from_meta(meta)
    index, bads = derive_state(len(order), steps)
    consumed = _consumed_sheets(machine, meta['batch'])
    position_of = _position_map(machine, meta['batch'])
    opens = safe_open_sheets(
        order, json.loads(meta['commitments']), consumed,
        index=index, bads=bads, position_of=position_of)
    if not opens:
        raise DomainError('protected_no_open_sheet', 'No sheet is currently open for this step', 409)

    if sheet is None:
        chosen = opens[0]  # server chooses any open sheet; machine position order is the default
    else:
        if sheet not in opens:
            raise DomainError(
                'sheet_not_open',
                f'Sheet {sheet} is not among the open sheets {list(opens)} for step {step_number}', 409)
        chosen = sheet

    with transaction(machine):
        position = machine.execute(
            'SELECT * FROM machine_positions WHERE batch = ? AND sheet = ?',
            (meta['batch'], chosen)).fetchone()
        if position is None:
            raise DomainError('unknown_sheet', f'Unknown sheet {chosen} in batch {meta["batch"]}', 404)
        if position['consumed']:
            raise DomainError('position_unavailable', f'Sheet {chosen} has already been consumed', 409)
        consume_position_row(machine, MachinePosition(
            batch=position['batch'], sheet=position['sheet'],
            position=position['position'], imprint_ok=bool(position['imprint_ok']),
        ))

        sequence = allocate_sequence(machine)
        quality = 'pass' if position['imprint_ok'] else 'fail'
        operation = f'{run}-S{step_number}'
        imprint_id = f'imprint/{sequence}'
        machine.execute('''
            INSERT INTO protected_steps
                (run, step, operation, request, booklet, batch, sheet, sequence,
                 imprint_id, imprint_ok, quality)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            run, step_number, operation, order[index][0], order[index][1], meta['batch'],
            chosen, sequence, imprint_id, int(position['imprint_ok']), quality,
        ))

        new_bads = bads + (1 if quality == 'fail' else 0)
        new_index = index + (1 if quality == 'pass' else 0)
        if new_bads >= 2:
            new_status, new_result = 'stopped', 'stopped'
        elif new_index >= len(order):
            new_status, new_result = 'complete', 'complete'
        else:
            new_status, new_result = 'active', None
        machine.execute(
            'UPDATE protected_run_meta SET status = ?, result = ? WHERE run = ?',
            (new_status, new_result, run))

    recorded = machine.execute(
        'SELECT * FROM protected_steps WHERE run = ? AND step = ?', (run, step_number)).fetchone()
    return receipt_dict(recorded)


# ---------------------------------------------------------------------------
# Reconcile terminal outcome back to the duty desk
# ---------------------------------------------------------------------------

def reconcile_run(desk, machine, run, body=None):
    desk_row = desk.execute('SELECT * FROM protected_runs WHERE run = ?', (run,)).fetchone()
    if desk_row is None:
        raise DomainError('unknown_protected_run', f'Unknown protected run {run}', 404)
    meta = machine.execute('SELECT * FROM protected_run_meta WHERE run = ?', (run,)).fetchone()
    if meta is None:
        raise DomainError('unknown_protected_run', f'Unknown protected run {run}', 404)
    steps = machine.execute(
        'SELECT * FROM protected_steps WHERE run = ? ORDER BY step', (run,)).fetchall()
    order = _order_from_meta(meta)
    index, bads = derive_state(len(order), steps)
    terminal = meta['status'] in ('complete', 'stopped') or bads >= 2 or index >= len(order)

    if not terminal:
        # No terminal outcome yet: 202 with the current duty-desk run view.
        return 202, desk_run_view(desk, run)

    result = 'stopped' if (bads >= 2 or meta['status'] == 'stopped') else 'complete'
    with transaction(desk):
        desk.execute(
            "UPDATE protected_runs SET status = 'reconciled', result = ? WHERE run = ?",
            (result, run))
        for step in steps:
            desk.execute('''
                INSERT INTO protected_receipts
                    (run, step, operation, request, booklet, batch, sheet, sequence,
                     imprint_id, quality)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(operation) DO UPDATE SET
                    step = excluded.step, request = excluded.request,
                    booklet = excluded.booklet, batch = excluded.batch,
                    sheet = excluded.sheet, sequence = excluded.sequence,
                    imprint_id = excluded.imprint_id, quality = excluded.quality
            ''', (
                run, step['step'], step['operation'], step['request'], step['booklet'],
                step['batch'], step['sheet'], step['sequence'], step['imprint_id'],
                step['quality'],
            ))
        # The formal acceptance table has an FK to feed_intents(operation);
        # register the qualified completing step of each booklet there so the
        # original /deliveries scan can form a formal acceptance.  No ordinary
        # press fact is created: group steps are verified through this run.
        candidates_by_request = {item[0]: item[2] for item in order}
        for step in steps:
            if step['quality'] == 'pass':
                desk.execute('''
                    INSERT OR IGNORE INTO feed_intents (operation, request, candidates)
                    VALUES (?, ?, ?)
                ''', (step['operation'], step['request'],
                      json.dumps(list(candidates_by_request.get(step['request'], ())))))
    return 200, desk_run_view(desk, run)


# ---------------------------------------------------------------------------
# Ordinary /press gate and delivery inspection integration
# ---------------------------------------------------------------------------

def ordinary_press_gate(desk, shift, request):
    """Return ``'ok'``, ``'group'`` (409) or ``'defer'`` (first take waits).

    The batch is resolved from the original dispatch request's own shift; the
    supplied body shift is validated later by ``authorize_feed`` so the
    original wrong-shift/conflict precedence is preserved.
    """
    dispatch = read_request(desk, request)  # raises unknown_request -> 404
    session = read_shift(desk, dispatch.shift)
    row = desk.execute(
        'SELECT run, requests, status FROM protected_runs WHERE batch = ?',
        (session.batch,)).fetchone()
    if row is None:
        return 'ok'
    group_requests = json.loads(row['requests'])
    if request in group_requests:
        return 'group'
    if row['status'] == 'ready' and read_press_fact(desk, request) is None:
        return 'defer'
    return 'ok'


def find_run_for_request(desk, request_no):
    for row in desk.execute('SELECT * FROM protected_runs'):
        if request_no in json.loads(row['requests']):
            return row
    return None


def inspect_protected_delivery(desk, machine, booklet, sheet, operation, imprint_id):
    """Validate a scan against a reconciled protected run's qualified step.

    Returns ``None`` when the booklet is not part of any protected run so the
    caller can fall back to the ordinary inspection.
    """
    request_row = desk.execute(
        'SELECT request FROM dispatch_requests WHERE booklet = ?', (booklet,)).fetchone()
    if request_row is None:
        return None
    request_no = request_row['request']
    run_row = find_run_for_request(desk, request_no)
    if run_row is None:
        return None
    if run_row['status'] != 'reconciled':
        return ProtectedInspection(False, 'protected_not_reconciled')

    step = machine.execute(
        'SELECT * FROM protected_steps WHERE operation = ?', (operation,)).fetchone()
    if step is None or step['run'] != run_row['run'] or step['booklet'] != booklet \
            or step['request'] != request_no:
        return ProtectedInspection(False, 'wrong_operation')
    if step['quality'] != 'pass':
        return ProtectedInspection(False, 'failed_impression')
    if sheet != step['sheet']:
        return ProtectedInspection(False, 'wrong_sheet')
    if imprint_id != step['imprint_id']:
        return ProtectedInspection(False, 'wrong_impression')
    origin = {
        'booklet': booklet,
        'shift': run_row['shift'],
        'request': request_no,
        'batch': run_row['batch'],
        'sheet': step['sheet'],
        'operation': operation,
        'sequence': step['sequence'],
        'imprint_id': imprint_id,
    }
    return ProtectedInspection(True, 'verified', origin)


def qualified_step_for_booklet(desk, machine, booklet):
    """The reconciled qualified step of a protected booklet, if any."""
    request_row = desk.execute(
        'SELECT request FROM dispatch_requests WHERE booklet = ?', (booklet,)).fetchone()
    if request_row is None:
        return None
    run_row = find_run_for_request(desk, request_row['request'])
    if run_row is None or run_row['status'] != 'reconciled':
        return None
    return machine.execute(
        "SELECT * FROM protected_steps WHERE run = ? AND booklet = ? AND quality = 'pass' "
        'ORDER BY step LIMIT 1',
        (run_row['run'], booklet)).fetchone()
