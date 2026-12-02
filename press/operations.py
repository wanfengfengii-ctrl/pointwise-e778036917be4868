import json
from dataclasses import dataclass

from press.flow_sequence import allocate_sequence
from workbench.storage import DomainError, identifier


SCHEMA = '''
CREATE TABLE IF NOT EXISTS machine_operations (
    operation TEXT PRIMARY KEY NOT NULL,
    request TEXT NOT NULL UNIQUE,
    shift TEXT NOT NULL,
    batch TEXT NOT NULL,
    booklet TEXT NOT NULL UNIQUE,
    candidates TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS machine_takes (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    operation TEXT NOT NULL UNIQUE REFERENCES machine_operations(operation),
    batch TEXT NOT NULL,
    booklet TEXT NOT NULL UNIQUE,
    sheet TEXT NOT NULL,
    imprint_ok INTEGER NOT NULL CHECK (imprint_ok IN (0, 1)),
    UNIQUE (batch, sheet),
    FOREIGN KEY (batch, sheet) REFERENCES machine_positions(batch, sheet)
);
'''


@dataclass(frozen=True)
class PressOperation:
    operation: str
    request: str
    shift: str
    batch: str
    booklet: str
    candidates: tuple[str, ...]


@dataclass(frozen=True)
class TakeRecord:
    sequence: int
    operation: str
    batch: str
    booklet: str
    sheet: str


def _decode_operation(row):
    fields = dict(row)
    fields['candidates'] = tuple(json.loads(fields['candidates']))
    return PressOperation(**fields)


def claim_operation(db, authorization):
    proposed = PressOperation(
        authorization.operation, authorization.request, authorization.shift, authorization.batch,
        authorization.booklet, authorization.candidates,
    )
    old = db.execute('SELECT * FROM machine_operations WHERE operation = ?', (proposed.operation,)).fetchone()
    if old is not None:
        if _decode_operation(old) != proposed:
            raise DomainError('operation_conflict', 'Machine operation parameters differ from the original', 409)
        return proposed
    owner = db.execute('''
        SELECT operation FROM machine_operations WHERE request = ? OR booklet = ?
    ''', (proposed.request, proposed.booklet)).fetchone()
    if owner is not None:
        raise DomainError('operation_conflict', 'Machine already has an original operation for this booklet', 409)
    db.execute('INSERT INTO machine_operations VALUES (?, ?, ?, ?, ?, ?)', (
        proposed.operation, proposed.request, proposed.shift, proposed.batch, proposed.booklet,
        json.dumps(proposed.candidates),
    ))
    return proposed


def read_operation(db, operation):
    identifier(operation, 'operation')
    row = db.execute('SELECT * FROM machine_operations WHERE operation = ?', (operation,)).fetchone()
    if row is None:
        raise DomainError('unknown_operation', f'Unknown machine operation {operation}', 404)
    return _decode_operation(row)


def read_take(db, operation):
    row = db.execute('''
        SELECT sequence, operation, batch, booklet, sheet FROM machine_takes WHERE operation = ?
    ''', (operation,)).fetchone()
    return TakeRecord(**dict(row)) if row is not None else None


def record_take(db, operation, position):
    if position.batch != operation.batch or position.sheet not in operation.candidates:
        raise DomainError('unauthorized_sheet', 'The take must use an authorized sheet', 409)
    sequence = allocate_sequence(db)
    inserted = db.execute('''
        INSERT INTO machine_takes (sequence, operation, batch, booklet, sheet, imprint_ok)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (sequence, operation.operation, operation.batch, operation.booklet, position.sheet, position.imprint_ok))
    return TakeRecord(inserted.lastrowid, operation.operation, operation.batch, operation.booklet, position.sheet)


def list_takes(db, batch):
    identifier(batch, 'batch')
    rows = db.execute('''
        SELECT sequence, operation, batch, booklet, sheet FROM machine_takes
        WHERE batch = ? ORDER BY sequence
    ''', (batch,))
    takes = [TakeRecord(**dict(row)) for row in rows]
    try:
        protected_rows = db.execute('''
            SELECT sequence, operation, batch, booklet, sheet FROM protected_steps
            WHERE batch = ? ORDER BY sequence
        ''', (batch,))
    except Exception:
        protected_rows = []
    takes.extend(TakeRecord(**dict(row)) for row in protected_rows)
    takes.sort(key=lambda take: take.sequence)
    return takes
