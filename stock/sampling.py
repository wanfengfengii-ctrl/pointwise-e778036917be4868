from dataclasses import dataclass

from stock.sheets import list_sheets, read_sheet
from stock.specifications import read_specification
from workbench.storage import DomainError, boolean, integer


SCHEMA = '''
CREATE TABLE IF NOT EXISTS samples (
    batch TEXT NOT NULL,
    sheet TEXT NOT NULL,
    booklet_type TEXT NOT NULL REFERENCES booklet_specifications(booklet_type),
    thickness_um INTEGER NOT NULL,
    mark_ok INTEGER NOT NULL CHECK (mark_ok IN (0, 1)),
    PRIMARY KEY (batch, sheet),
    FOREIGN KEY (batch, sheet) REFERENCES sheets(batch, sheet)
);
'''


@dataclass(frozen=True)
class SampleRecord:
    batch: str
    sheet: str
    booklet_type: str
    thickness_um: int
    mark_ok: bool


@dataclass(frozen=True)
class SampleQualification:
    batch: str
    sheet: str
    booklet_type: str
    qualified: bool
    reason: str
    thickness_um: int | None
    mark_ok: bool | None


def _read_sample(db, batch, sheet):
    row = db.execute('SELECT * FROM samples WHERE batch = ? AND sheet = ?', (batch, sheet)).fetchone()
    if row is None:
        return None
    return SampleRecord(batch, sheet, row['booklet_type'], row['thickness_um'], bool(row['mark_ok']))


def _assess(identity, spec, record):
    if record is None:
        return SampleQualification(identity.batch, identity.sheet, spec.booklet_type, False, 'unmeasured', None, None)
    if not spec.contains_thickness(record.thickness_um):
        reason = 'too_thin' if record.thickness_um < spec.min_um else 'too_thick'
    else:
        reason = 'qualified' if record.mark_ok else 'failed_mark'
    return SampleQualification(
        identity.batch, identity.sheet, spec.booklet_type, reason == 'qualified', reason,
        record.thickness_um, record.mark_ok,
    )


def record_sample(db, batch, sheet, booklet_type, thickness_um, mark_ok):
    identity = read_sheet(db, batch, sheet)
    spec = read_specification(db, booklet_type)
    integer(thickness_um, 'thickness_um')
    boolean(mark_ok, 'mark_ok')
    proposed = SampleRecord(batch, sheet, booklet_type, thickness_um, mark_ok)
    old = _read_sample(db, batch, sheet)
    if old is not None and old != proposed:
        raise DomainError('sample_conflict', 'This sheet already has a different sample record', 409)
    if old is None:
        db.execute('INSERT INTO samples VALUES (?, ?, ?, ?, ?)', (batch, sheet, booklet_type, thickness_um, mark_ok))
    return proposed, _assess(identity, spec, proposed)


def assess_sheet(db, batch, sheet, booklet_type):
    identity = read_sheet(db, batch, sheet)
    spec = read_specification(db, booklet_type)
    return _assess(identity, spec, _read_sample(db, batch, sheet))


def list_qualified_sheets(db, batch, booklet_type):
    spec = read_specification(db, booklet_type)
    return [_assess(identity, spec, _read_sample(db, batch, identity.sheet)) for identity in list_sheets(db, batch)]


def sampled_sheet_ids(db, batch):
    return {row['sheet'] for row in db.execute('SELECT sheet FROM samples WHERE batch = ?', (batch,))}
