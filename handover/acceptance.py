from dataclasses import dataclass

from dispatch.requests import read_booklet
from handover.inspection import inspect_delivery
from workbench.storage import DomainError, identifier, transaction


SCHEMA = '''
CREATE TABLE IF NOT EXISTS accepted_deliveries (
    booklet TEXT PRIMARY KEY REFERENCES booklets(booklet),
    shift TEXT NOT NULL REFERENCES shifts(shift),
    request TEXT NOT NULL UNIQUE REFERENCES dispatch_requests(request),
    batch TEXT NOT NULL,
    sheet TEXT NOT NULL,
    operation TEXT NOT NULL UNIQUE REFERENCES feed_intents(operation),
    sequence INTEGER NOT NULL UNIQUE,
    imprint_id TEXT NOT NULL UNIQUE,
    acceptance_id TEXT NOT NULL UNIQUE,
    FOREIGN KEY (batch, sheet) REFERENCES sheets(batch, sheet)
);
CREATE INDEX IF NOT EXISTS acceptance_by_shift ON accepted_deliveries(shift);
CREATE TABLE IF NOT EXISTS delivery_refusals (
    booklet TEXT PRIMARY KEY REFERENCES booklets(booklet),
    sheet TEXT NOT NULL,
    operation TEXT NOT NULL,
    imprint_id TEXT NOT NULL,
    reason TEXT NOT NULL
);
'''


@dataclass(frozen=True)
class AcceptanceRecord:
    booklet: str
    shift: str
    request: str
    batch: str
    sheet: str
    operation: str
    sequence: int
    imprint_id: str
    acceptance_id: str
    status: str = 'accepted'


def _accepted(db, booklet):
    row = db.execute('SELECT * FROM accepted_deliveries WHERE booklet = ?', (booklet,)).fetchone()
    return AcceptanceRecord(**dict(row)) if row is not None else None


def read_delivery_status(db, booklet):
    read_booklet(db, booklet)
    original = _accepted(db, booklet)
    if original is not None:
        return original
    refusal = db.execute('SELECT * FROM delivery_refusals WHERE booklet = ?', (booklet,)).fetchone()
    if refusal is not None:
        return {'status': 'refused', **dict(refusal)}
    return {'status': 'awaiting_acceptance', 'booklet': booklet}


def accept_delivery(desk, machine, booklet, sheet, operation, imprint_id):
    identifier(booklet, 'booklet')
    identifier(sheet, 'sheet')
    identifier(operation, 'operation')
    identifier(imprint_id, 'imprint_id')
    with transaction(desk):
        original = _accepted(desk, booklet)
        if original is not None:
            if (original.sheet, original.operation, original.imprint_id) != (sheet, operation, imprint_id):
                raise DomainError('acceptance_conflict', 'This booklet already has a different formal acceptance', 409)
            return original
        decision = inspect_delivery(desk, machine, booklet, sheet, operation, imprint_id)
        if not decision.passed:
            desk.execute('''
                INSERT INTO delivery_refusals VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(booklet) DO UPDATE SET sheet = excluded.sheet,
                    operation = excluded.operation, imprint_id = excluded.imprint_id, reason = excluded.reason
            ''', (booklet, sheet, operation, imprint_id, decision.reason))
            return read_delivery_status(desk, booklet)
        values = {**decision.origin, 'acceptance_id': 'acceptance/' + booklet}
        desk.execute('''
            INSERT INTO accepted_deliveries
                (booklet, shift, request, batch, sheet, operation, sequence, imprint_id, acceptance_id)
            VALUES (:booklet, :shift, :request, :batch, :sheet, :operation, :sequence, :imprint_id, :acceptance_id)
        ''', values)
        desk.execute('DELETE FROM delivery_refusals WHERE booklet = ?', (booklet,))
        return AcceptanceRecord(**values)


def list_accepted_booklets(db, shift):
    return [AcceptanceRecord(**dict(row)) for row in db.execute(
        'SELECT * FROM accepted_deliveries WHERE shift = ? ORDER BY booklet', (shift,)
    )]
