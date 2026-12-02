from dataclasses import dataclass

from workbench.storage import DomainError, identifier


SCHEMA = '''
CREATE TABLE IF NOT EXISTS paper_batches (
    batch TEXT PRIMARY KEY NOT NULL
);
'''


@dataclass(frozen=True)
class PaperBatch:
    batch: str


def register_batch(db, batch):
    identifier(batch, 'batch')
    db.execute('INSERT INTO paper_batches VALUES (?) ON CONFLICT(batch) DO NOTHING', (batch,))
    return PaperBatch(batch)


def read_batch(db, batch):
    identifier(batch, 'batch')
    if db.execute('SELECT batch FROM paper_batches WHERE batch = ?', (batch,)).fetchone() is None:
        raise DomainError('unknown_batch', f'Unknown paper batch {batch}', 404)
    return PaperBatch(batch)
