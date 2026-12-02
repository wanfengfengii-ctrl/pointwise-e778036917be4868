import json
from dataclasses import dataclass

from stock.batches import read_batch
from stock.specifications import read_specification
from workbench.storage import DomainError, identifier


SCHEMA = '''
CREATE TABLE IF NOT EXISTS booklets (
    booklet TEXT PRIMARY KEY NOT NULL,
    batch TEXT NOT NULL REFERENCES paper_batches(batch),
    booklet_type TEXT NOT NULL REFERENCES booklet_specifications(booklet_type)
);
CREATE TABLE IF NOT EXISTS dispatch_requests (
    request TEXT PRIMARY KEY NOT NULL,
    shift TEXT NOT NULL REFERENCES shifts(shift),
    booklet TEXT NOT NULL UNIQUE REFERENCES booklets(booklet),
    candidates TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS dispatch_by_shift ON dispatch_requests(shift);
'''


@dataclass(frozen=True)
class Booklet:
    booklet: str
    batch: str
    booklet_type: str


@dataclass(frozen=True)
class DispatchRequest:
    request: str
    shift: str
    booklet: str
    candidates: tuple[str, ...]


def register_booklet(db, batch, booklet, booklet_type):
    identifier(booklet, 'booklet')
    read_batch(db, batch)
    read_specification(db, booklet_type)
    db.execute('INSERT INTO booklets VALUES (?, ?, ?) ON CONFLICT(booklet) DO NOTHING', (booklet, batch, booklet_type))
    registered = read_booklet(db, booklet)
    if registered != Booklet(booklet, batch, booklet_type):
        raise DomainError('booklet_conflict', 'The booklet already has a different batch or type', 409)
    return registered


def read_booklet(db, booklet):
    identifier(booklet, 'booklet')
    row = db.execute('SELECT * FROM booklets WHERE booklet = ?', (booklet,)).fetchone()
    if row is None:
        raise DomainError('unknown_booklet', f'Unknown booklet {booklet}', 404)
    return Booklet(**dict(row))


def normalize_candidates(candidates):
    if not isinstance(candidates, list) or not candidates:
        raise DomainError('invalid_candidates', 'candidates must be a nonempty array of sheet identifiers')
    return tuple(sorted({identifier(sheet, 'candidate sheet') for sheet in candidates}))


def _decode(row):
    if row is None:
        return None
    return DispatchRequest(row['request'], row['shift'], row['booklet'], tuple(json.loads(row['candidates'])))


def find_request(db, request):
    identifier(request, 'request')
    return _decode(db.execute('SELECT * FROM dispatch_requests WHERE request = ?', (request,)).fetchone())


def request_for_booklet(db, booklet):
    return _decode(db.execute('SELECT * FROM dispatch_requests WHERE booklet = ?', (booklet,)).fetchone())


def record_request(db, proposed):
    old = find_request(db, proposed.request)
    if old is not None:
        if old != proposed:
            raise DomainError('request_conflict', 'This dispatch number has different original parameters', 409)
        return old
    if request_for_booklet(db, proposed.booklet) is not None:
        raise DomainError('booklet_has_request', 'Continue this booklet with its original dispatch number', 409)
    db.execute(
        'INSERT INTO dispatch_requests VALUES (?, ?, ?, ?)',
        (proposed.request, proposed.shift, proposed.booklet, json.dumps(proposed.candidates)),
    )
    return proposed


def read_request(db, request):
    result = find_request(db, request)
    if result is None:
        raise DomainError('unknown_request', f'Unknown dispatch request {request}', 404)
    return result


def list_shift_requests(db, shift):
    return [_decode(row) for row in db.execute(
        'SELECT * FROM dispatch_requests WHERE shift = ? ORDER BY booklet', (shift,)
    )]


def unrequested_booklets(db, batch):
    rows = db.execute('''
        SELECT b.* FROM booklets b LEFT JOIN dispatch_requests r USING (booklet)
        WHERE b.batch = ? AND r.request IS NULL ORDER BY b.booklet
    ''', (batch,))
    return [Booklet(**dict(row)) for row in rows]
