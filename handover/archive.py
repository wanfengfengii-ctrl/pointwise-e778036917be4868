import json
from dataclasses import asdict, dataclass

from workbench.storage import DomainError, identifier


SCHEMA = '''
CREATE TABLE IF NOT EXISTS shift_snapshots (
    seal TEXT PRIMARY KEY NOT NULL,
    shift TEXT NOT NULL UNIQUE REFERENCES shifts(shift),
    batch TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS archived_booklets (
    booklet TEXT PRIMARY KEY REFERENCES accepted_deliveries(booklet),
    seal TEXT NOT NULL REFERENCES shift_snapshots(seal),
    origin TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS archived_by_seal ON archived_booklets(seal, booklet);
'''


@dataclass(frozen=True)
class ArchivedBooklet:
    booklet: str
    seal: str
    origin: dict


def store_shift_snapshot(db, seal, shift, batch, accepted):
    db.execute('INSERT INTO shift_snapshots VALUES (?, ?, ?)', (seal, shift, batch))
    db.executemany('INSERT INTO archived_booklets VALUES (?, ?, ?)', (
        (item.booklet, seal, json.dumps(asdict(item), sort_keys=True)) for item in accepted
    ))
    return read_shift_snapshot(db, seal)


def _archived(row):
    return ArchivedBooklet(row['booklet'], row['seal'], json.loads(row['origin']))


def read_shift_snapshot(db, seal):
    identifier(seal, 'seal')
    header = db.execute('SELECT * FROM shift_snapshots WHERE seal = ?', (seal,)).fetchone()
    if header is None:
        raise DomainError('unknown_seal', f'Unknown close receipt {seal}', 404)
    rows = db.execute('SELECT * FROM archived_booklets WHERE seal = ? ORDER BY booklet', (seal,))
    return {**dict(header), 'booklets': tuple(_archived(row) for row in rows)}


def find_snapshot_for_shift(db, shift):
    row = db.execute('SELECT seal FROM shift_snapshots WHERE shift = ?', (shift,)).fetchone()
    return row['seal'] if row is not None else None


def read_archived_booklet(db, booklet):
    identifier(booklet, 'booklet')
    row = db.execute('SELECT * FROM archived_booklets WHERE booklet = ?', (booklet,)).fetchone()
    if row is None:
        raise DomainError('unknown_archived_booklet', f'No archived booklet {booklet}', 404)
    return _archived(row)
