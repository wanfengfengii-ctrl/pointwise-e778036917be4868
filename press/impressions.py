from dataclasses import dataclass

from press.operations import read_take
from workbench.storage import DomainError


SCHEMA = '''
CREATE TABLE IF NOT EXISTS machine_impressions (
    operation TEXT PRIMARY KEY REFERENCES machine_takes(operation),
    imprint_id TEXT NOT NULL UNIQUE,
    sequence INTEGER NOT NULL UNIQUE REFERENCES machine_takes(sequence),
    quality TEXT NOT NULL CHECK (quality IN ('pass', 'fail'))
);
'''


@dataclass(frozen=True)
class ImpressionResult:
    operation: str
    imprint_id: str
    sequence: int
    quality: str


def read_impression(db, operation):
    row = db.execute('SELECT * FROM machine_impressions WHERE operation = ?', (operation,)).fetchone()
    return ImpressionResult(**dict(row)) if row is not None else None


def record_impression(db, operation):
    original = read_impression(db, operation)
    if original is not None:
        return original
    take = read_take(db, operation)
    if take is None:
        raise DomainError('missing_take', 'An impression requires a committed take', 409)
    observation = db.execute('SELECT imprint_ok FROM machine_takes WHERE sequence = ?', (take.sequence,)).fetchone()
    result = ImpressionResult(
        operation, f'imprint/{take.sequence}', take.sequence, 'pass' if observation['imprint_ok'] else 'fail',
    )
    db.execute('INSERT INTO machine_impressions VALUES (?, ?, ?, ?)', (
        result.operation, result.imprint_id, result.sequence, result.quality,
    ))
    return result
