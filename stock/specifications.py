from dataclasses import dataclass

from workbench.storage import DomainError, identifier, integer


SCHEMA = '''
CREATE TABLE IF NOT EXISTS booklet_specifications (
    booklet_type TEXT PRIMARY KEY NOT NULL,
    min_um INTEGER NOT NULL,
    max_um INTEGER NOT NULL CHECK (min_um <= max_um)
);
'''


@dataclass(frozen=True)
class BookletSpecification:
    booklet_type: str
    min_um: int
    max_um: int

    def contains_thickness(self, thickness_um):
        return self.min_um <= thickness_um <= self.max_um


def register_specification(db, booklet_type, min_um, max_um):
    identifier(booklet_type, 'booklet_type')
    integer(min_um, 'min_um')
    integer(max_um, 'max_um')
    if min_um > max_um:
        raise DomainError('invalid_range', 'Minimum thickness exceeds maximum thickness')
    proposed = BookletSpecification(booklet_type, min_um, max_um)
    db.execute(
        'INSERT INTO booklet_specifications VALUES (?, ?, ?) ON CONFLICT(booklet_type) DO NOTHING',
        (booklet_type, min_um, max_um),
    )
    result = read_specification(db, booklet_type)
    if result != proposed:
        raise DomainError('specification_conflict', 'The booklet type already has another range', 409)
    return result


def read_specification(db, booklet_type):
    identifier(booklet_type, 'booklet_type')
    row = db.execute(
        'SELECT * FROM booklet_specifications WHERE booklet_type = ?', (booklet_type,)
    ).fetchone()
    if row is None:
        raise DomainError('unknown_booklet_type', f'Unknown booklet type {booklet_type}', 404)
    return BookletSpecification(**dict(row))
