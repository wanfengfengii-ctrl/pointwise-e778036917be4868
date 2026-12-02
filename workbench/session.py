from dataclasses import dataclass

from stock.batches import read_batch
from workbench.storage import DomainError, identifier, transaction


SCHEMA = '''
CREATE TABLE IF NOT EXISTS shifts (
    shift TEXT PRIMARY KEY NOT NULL,
    batch TEXT NOT NULL REFERENCES paper_batches(batch)
);
'''


@dataclass(frozen=True)
class ShiftSession:
    shift: str
    batch: str


def open_shift(db, shift, batch):
    identifier(shift, 'shift')
    identifier(batch, 'batch')
    with transaction(db):
        row = db.execute('SELECT batch FROM shifts WHERE shift = ?', (shift,)).fetchone()
        if row is not None:
            if row['batch'] != batch:
                raise DomainError('shift_conflict', 'This shift already belongs to another batch', 409)
            return ShiftSession(shift, batch)
        read_batch(db, batch)
        db.execute('INSERT INTO shifts VALUES (?, ?)', (shift, batch))
    return ShiftSession(shift, batch)


def read_shift(db, shift):
    identifier(shift, 'shift')
    row = db.execute('SELECT * FROM shifts WHERE shift = ?', (shift,)).fetchone()
    if row is None:
        raise DomainError('unknown_shift', f'Unknown shift {shift}', 404)
    return ShiftSession(**dict(row))
