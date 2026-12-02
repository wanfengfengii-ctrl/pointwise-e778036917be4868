from dataclasses import dataclass

from stock.batches import read_batch
from workbench.storage import DomainError, boolean, identifier, integer


SCHEMA = '''
CREATE TABLE IF NOT EXISTS sheets (
    batch TEXT NOT NULL REFERENCES paper_batches(batch),
    sheet TEXT NOT NULL,
    position INTEGER NOT NULL,
    imprint_ok INTEGER NOT NULL CHECK (imprint_ok IN (0, 1)),
    PRIMARY KEY (batch, sheet),
    UNIQUE (batch, position)
);
'''


@dataclass(frozen=True)
class SheetIdentity:
    batch: str
    sheet: str
    position: int


def register_sheet(db, batch, sheet, position, imprint_ok):
    read_batch(db, batch)
    identifier(sheet, 'sheet')
    integer(position, 'position')
    boolean(imprint_ok, 'imprint_ok')
    old = db.execute(
        'SELECT position, imprint_ok FROM sheets WHERE batch = ? AND sheet = ?', (batch, sheet)
    ).fetchone()
    if old is not None:
        if (old['position'], bool(old['imprint_ok'])) != (position, imprint_ok):
            raise DomainError('sheet_conflict', 'The sheet already has different intake parameters', 409)
        return SheetIdentity(batch, sheet, position)
    occupant = db.execute(
        'SELECT sheet FROM sheets WHERE batch = ? AND position = ?', (batch, position)
    ).fetchone()
    if occupant is not None:
        raise DomainError('position_conflict', 'This paper position already names another sheet', 409)
    db.execute('INSERT INTO sheets VALUES (?, ?, ?, ?)', (batch, sheet, position, imprint_ok))
    return SheetIdentity(batch, sheet, position)


def read_sheet(db, batch, sheet):
    identifier(sheet, 'sheet')
    row = db.execute(
        'SELECT batch, sheet, position FROM sheets WHERE batch = ? AND sheet = ?', (batch, sheet)
    ).fetchone()
    if row is None:
        raise DomainError('unknown_sheet', f'Sheet {sheet} is absent from batch {batch}', 404)
    return SheetIdentity(**dict(row))


def list_sheets(db, batch):
    return [SheetIdentity(**dict(row)) for row in db.execute(
        'SELECT batch, sheet, position FROM sheets WHERE batch = ? ORDER BY sheet', (batch,)
    )]
