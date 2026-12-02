import json
from dataclasses import dataclass

from dispatch.matching import feasible_feed_candidates, find_covering_assignment
from dispatch.qualification import qualify_candidates
from dispatch.receipts import (
    DispatchReceipt, list_confirmed_takes, read_dispatch_receipt, read_press_fact, record_first_receipt,
)
from dispatch.requests import (
    DispatchRequest, find_request, normalize_candidates, read_booklet, read_request, record_request,
)
from protected.window import protected_dispatch_outcomes
from workbench.session import read_shift
from workbench.storage import DomainError, identifier, transaction


SCHEMA = '''
CREATE TABLE IF NOT EXISTS promise_states (
    request TEXT PRIMARY KEY REFERENCES dispatch_requests(request),
    status TEXT NOT NULL CHECK (status IN ('pending', 'accepted', 'unavailable')),
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feed_intents (
    operation TEXT PRIMARY KEY NOT NULL,
    request TEXT NOT NULL UNIQUE REFERENCES dispatch_requests(request),
    candidates TEXT
);
'''


@dataclass(frozen=True)
class PromiseDecision:
    request: str
    shift: str
    booklet: str
    candidates: tuple[str, ...]
    status: str
    reason: str
    receipt: DispatchReceipt | None
    take: dict | None


@dataclass(frozen=True)
class TakeAuthorization:
    operation: str
    request: str
    shift: str
    batch: str
    booklet: str
    candidates: tuple[str, ...]


def read_promise_state(db, request):
    dispatch = read_request(db, request)
    state = db.execute('SELECT status, reason FROM promise_states WHERE request = ?', (request,)).fetchone()
    fact = read_press_fact(db, request)
    status, reason = ('taken', 'verified_take') if fact else (state['status'], state['reason'])
    return PromiseDecision(
        request, dispatch.shift, dispatch.booklet, dispatch.candidates,
        status, reason, read_dispatch_receipt(db, request), fact,
    )


def _requirements(db, batch):
    rows = db.execute('''
        SELECT r.request, r.candidates FROM dispatch_requests r
        JOIN shifts s USING (shift) JOIN promise_states p USING (request)
        LEFT JOIN press_facts f USING (request)
        WHERE s.batch = ? AND p.status = 'accepted' AND f.request IS NULL
    ''', (batch,))
    return {row['request']: tuple(json.loads(row['candidates'])) for row in rows}


def read_feed_intent(db, request):
    row = db.execute('SELECT * FROM feed_intents WHERE request = ?', (request,)).fetchone()
    if row is None:
        return None
    return {'operation': row['operation'], 'authorized': row['candidates'] is not None}


def _active_authorization(db, batch):
    return db.execute('''
        SELECT i.request, i.candidates FROM feed_intents i
        JOIN dispatch_requests r USING (request) JOIN shifts s USING (shift)
        LEFT JOIN press_facts f ON f.operation = i.operation
        WHERE s.batch = ? AND i.candidates IS NOT NULL AND f.operation IS NULL
          AND i.operation NOT IN (SELECT operation FROM protected_receipts)
    ''', (batch,)).fetchone()


def _outcomes(requirements, unavailable, active):
    if active is None:
        yield requirements, unavailable
        return
    request = active['request']
    candidates = tuple(json.loads(active['candidates']))
    yield {**requirements, request: candidates}, unavailable
    others = {key: sheets for key, sheets in requirements.items() if key != request}
    for sheet in candidates:
        yield others, unavailable | {sheet}


def submit_request(db, shift, booklet, request, candidates, machine=None):
    identifier(shift, 'shift')
    identifier(booklet, 'booklet')
    identifier(request, 'request')
    proposed = DispatchRequest(request, shift, booklet, normalize_candidates(candidates))
    with transaction(db):
        existing = find_request(db, request)
        if existing is not None:
            record_request(db, proposed)
            old = read_promise_state(db, request)
            if old.status != 'pending':
                return old
        session = read_shift(db, shift)
        original = read_booklet(db, booklet)
        if original.batch != session.batch:
            raise DomainError('wrong_batch', 'The booklet does not belong to the shift batch')
        qualify_candidates(db, original, proposed.candidates)
        record_request(db, proposed)

        unavailable = {take['sheet'] for take in list_confirmed_takes(db, session.batch)}
        requirements = _requirements(db, session.batch)
        protected_outcomes = None
        if machine is not None:
            protected_outcomes = protected_dispatch_outcomes(
                db, machine, session.batch, requirements, unavailable)
        if protected_outcomes is not None:
            outcomes = protected_outcomes
        else:
            active = _active_authorization(db, session.batch)
            outcomes = _outcomes(requirements, unavailable, active)
        feasible = [
            find_covering_assignment({**remaining, request: proposed.candidates}, blocked) is not None
            for remaining, blocked in outcomes
        ]
        if all(feasible):
            status, reason = 'accepted', 'coverable'
            record_first_receipt(db, proposed)
        elif any(feasible):
            status, reason = 'pending', 'unverified_take'
        else:
            status, reason = 'unavailable', 'no_covering_assignment'
        db.execute('''
            INSERT INTO promise_states VALUES (?, ?, ?)
            ON CONFLICT(request) DO UPDATE SET status = excluded.status, reason = excluded.reason
        ''', (request, status, reason))
        return read_promise_state(db, request)


def authorize_feed(db, shift, request, operation):
    identifier(shift, 'shift')
    identifier(operation, 'operation')
    with transaction(db):
        by_number = db.execute('SELECT * FROM feed_intents WHERE operation = ?', (operation,)).fetchone()
        if by_number is not None and by_number['request'] != request:
            raise DomainError('operation_conflict', 'This operation already belongs to another request', 409)
        dispatch = read_request(db, request)
        if dispatch.shift != shift:
            status = 409 if by_number is not None else 400
            raise DomainError('wrong_shift', 'Use the dispatch request original shift', status)
        session = read_shift(db, shift)
        by_request = read_feed_intent(db, request)
        if by_request is not None and by_request['operation'] != operation:
            raise DomainError('operation_conflict', 'This request already has an original operation number', 409)
        promise = read_promise_state(db, request)
        if promise.status not in ('accepted', 'taken'):
            raise DomainError('not_accepted', 'Only an accepted dispatch request may be sent to press', 409)
        if by_number is not None and by_number['candidates'] is not None:
            return TakeAuthorization(
                operation, request, shift, session.batch, dispatch.booklet,
                tuple(json.loads(by_number['candidates'])),
            )
        if by_number is None:
            db.execute('INSERT INTO feed_intents (operation, request) VALUES (?, ?)', (operation, request))
        if _active_authorization(db, session.batch) is not None:
            return None
        unavailable = {take['sheet'] for take in list_confirmed_takes(db, session.batch)}
        candidates = feasible_feed_candidates(_requirements(db, session.batch), unavailable, request)
        if not candidates:
            return None
        db.execute('UPDATE feed_intents SET candidates = ? WHERE operation = ?', (json.dumps(candidates), operation))
        return TakeAuthorization(operation, request, shift, session.batch, dispatch.booklet, candidates)
