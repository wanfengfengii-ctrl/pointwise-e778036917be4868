from dataclasses import dataclass

from workbench.storage import DomainError, boolean, identifier, integer


SCHEMA = '''
CREATE TABLE IF NOT EXISTS machine_positions (
    batch TEXT NOT NULL,
    sheet TEXT NOT NULL,
    position INTEGER NOT NULL,
    imprint_ok INTEGER NOT NULL CHECK (imprint_ok IN (0, 1)),
    consumed INTEGER NOT NULL DEFAULT 0 CHECK (consumed IN (0, 1)),
    PRIMARY KEY (batch, sheet),
    UNIQUE (batch, position)
);
'''


@dataclass(frozen=True)
class MachinePosition:
    batch: str
    sheet: str
    position: int
    imprint_ok: bool


def load_position(db, batch, sheet, position, imprint_ok):
    identifier(batch, 'batch')
    identifier(sheet, 'sheet')
    integer(position, 'position')
    boolean(imprint_ok, 'imprint_ok')
    previous = db.execute('''
        SELECT sheet, position, imprint_ok FROM machine_positions
        WHERE batch = ? AND (sheet = ? OR position = ?)
    ''', (batch, sheet, position)).fetchall()
    proposed = (sheet, position, int(imprint_ok))
    if previous:
        if len(previous) != 1 or tuple(previous[0]) != proposed:
            raise DomainError('position_conflict', 'Machine already has a different original position', 409)
    else:
        db.execute('''
            INSERT INTO machine_positions (batch, sheet, position, imprint_ok) VALUES (?, ?, ?, ?)
        ''', (batch, *proposed))
    return MachinePosition(batch, sheet, position, imprint_ok)


def available_positions(db, batch, candidates):
    allowed = set(candidates)
    rows = db.execute('''
        SELECT sheet, position, imprint_ok FROM machine_positions
        WHERE batch = ? AND consumed = 0 ORDER BY position
    ''', (batch,))
    return [MachinePosition(batch, row['sheet'], row['position'], bool(row['imprint_ok']))
            for row in rows if row['sheet'] in allowed]


def consume_position(db, position):
    update = db.execute('''
        UPDATE machine_positions SET consumed = 1
        WHERE batch = ? AND sheet = ? AND position = ? AND consumed = 0
    ''', (position.batch, position.sheet, position.position))
    if update.rowcount != 1:
        raise DomainError('position_unavailable', 'Machine position is no longer available', 409)
