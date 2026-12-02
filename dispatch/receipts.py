import json
from dataclasses import dataclass

from workbench.storage import DomainError


SCHEMA = '''
CREATE TABLE IF NOT EXISTS dispatch_receipts (
    request TEXT PRIMARY KEY REFERENCES dispatch_requests(request),
    receipt_id TEXT NOT NULL UNIQUE,
    snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS press_facts (
    request TEXT PRIMARY KEY REFERENCES dispatch_requests(request),
    operation TEXT NOT NULL UNIQUE REFERENCES feed_intents(operation),
    batch TEXT NOT NULL,
    sheet TEXT NOT NULL,
    sequence INTEGER NOT NULL UNIQUE,
    UNIQUE (batch, sheet),
    FOREIGN KEY (batch, sheet) REFERENCES sheets(batch, sheet)
);
'''


@dataclass(frozen=True)
class DispatchReceipt:
    receipt_id: str
    request: str
    shift: str
    booklet: str
    candidates: tuple[str, ...]


def record_first_receipt(db, dispatch):
    receipt_id = 'dispatch/' + dispatch.request
    snapshot = {'shift': dispatch.shift, 'booklet': dispatch.booklet, 'candidates': dispatch.candidates}
    db.execute('''
        INSERT INTO dispatch_receipts VALUES (?, ?, ?) ON CONFLICT(request) DO NOTHING
    ''', (dispatch.request, receipt_id, json.dumps(snapshot)))
    return read_dispatch_receipt(db, dispatch.request)


def read_dispatch_receipt(db, request):
    row = db.execute('SELECT * FROM dispatch_receipts WHERE request = ?', (request,)).fetchone()
    if row is None:
        return None
    values = json.loads(row['snapshot'])
    values['candidates'] = tuple(values['candidates'])
    return DispatchReceipt(row['receipt_id'], request, **values)


def read_press_fact(db, request):
    row = db.execute('SELECT * FROM press_facts WHERE request = ?', (request,)).fetchone()
    return dict(row) if row is not None else None


def record_press_fact(db, outcome):
    take = outcome.take
    if take is None:
        return None
    operation = outcome.operation
    row = db.execute('''
        SELECT i.operation, i.candidates, r.request, r.shift, r.booklet, s.batch
        FROM feed_intents i JOIN dispatch_requests r USING (request) JOIN shifts s USING (shift)
        WHERE i.operation = ?
    ''', (operation.operation,)).fetchone()
    if row is None or row['candidates'] is None:
        raise DomainError('unverified_take', 'No matching dispatch authorization', 409)
    expected = (row['request'], row['shift'], row['batch'], row['booklet'], tuple(json.loads(row['candidates'])))
    actual = (operation.request, operation.shift, operation.batch, operation.booklet, operation.candidates)
    if expected != actual or (take.operation, take.batch, take.booklet) != (row['operation'], row['batch'], row['booklet']):
        raise DomainError('unverified_take', 'Machine identity differs from the dispatch authorization', 409)
    if take.sheet not in operation.candidates:
        raise DomainError('unverified_take', 'Machine sheet falls outside the dispatch authorization', 409)
    fact = {
        'request': operation.request, 'operation': operation.operation,
        'batch': take.batch, 'sheet': take.sheet, 'sequence': take.sequence,
    }
    prior = read_press_fact(db, operation.request)
    if prior is not None:
        if prior != fact:
            raise DomainError('take_conflict', 'The original verified take is already recorded', 409)
        return prior
    db.execute('''
        INSERT INTO press_facts (request, operation, batch, sheet, sequence)
        VALUES (:request, :operation, :batch, :sheet, :sequence)
    ''', fact)
    return fact


def list_confirmed_takes(db, batch):
    return [dict(row) for row in db.execute('SELECT * FROM press_facts WHERE batch = ? ORDER BY sequence', (batch,))]
