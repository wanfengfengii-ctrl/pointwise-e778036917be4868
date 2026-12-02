"""Shared monotonic sequence domain for every real machine take.

Ordinary ``machine_takes`` rows and protected-run ``protected_steps`` rows
both draw their ``sequence`` from this counter, so ``/machine/takes`` can
present one true take-order stream (good prints and bad prints alike).
The caller must already hold a write transaction.
"""
from workbench.storage import DomainError

SCHEMA = '''
CREATE TABLE IF NOT EXISTS flow_counter (
    name TEXT PRIMARY KEY NOT NULL,
    next_value INTEGER NOT NULL
);
'''

TAKES_COUNTER = 'takes'


def allocate_sequence(db, name=TAKES_COUNTER):
    """Return the next global take sequence and advance the counter."""
    row = db.execute('SELECT next_value FROM flow_counter WHERE name = ?', (name,)).fetchone()
    if row is None:
        ordinary_max = db.execute('SELECT COALESCE(MAX(sequence), 0) AS m FROM machine_takes').fetchone()['m']
        protected_max = 0
        try:
            protected_max = db.execute('SELECT COALESCE(MAX(sequence), 0) AS m FROM protected_steps').fetchone()['m']
        except Exception:
            # protected schema is initialized alongside the machine schemas;
            # keep the allocator usable if only the base schema is present.
            protected_max = 0
        next_value = max(int(ordinary_max), int(protected_max)) + 1
        db.execute('INSERT INTO flow_counter (name, next_value) VALUES (?, ?)', (name, next_value + 1))
        return next_value
    next_value = int(row['next_value'])
    if next_value <= 0 or next_value > 2**63 - 1:
        raise DomainError('sequence_exhausted', 'Take sequence counter is out of range', 409)
    db.execute('UPDATE flow_counter SET next_value = ? WHERE name = ?', (next_value + 1, name))
    return next_value
