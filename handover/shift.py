from dataclasses import dataclass

from handover.acceptance import list_accepted_booklets
from handover.archive import ArchivedBooklet, find_snapshot_for_shift, read_shift_snapshot, store_shift_snapshot
from workbench.session import read_shift
from workbench.storage import DomainError, identifier, transaction


@dataclass(frozen=True)
class ShiftCloseReceipt:
    seal: str
    shift: str
    batch: str
    booklets: tuple[ArchivedBooklet, ...]


def seal_shift(db, shift, seal):
    identifier(seal, 'seal')
    identifier(shift, 'shift')
    with transaction(db):
        try:
            original = read_shift_snapshot(db, seal)
        except DomainError as error:
            if error.code != 'unknown_seal':
                raise
        else:
            if original['shift'] != shift:
                raise DomainError('seal_conflict', 'Close receipt already belongs to another shift', 409)
            return ShiftCloseReceipt(**original)
        session = read_shift(db, shift)
        if find_snapshot_for_shift(db, shift) is not None:
            raise DomainError('shift_already_sealed', 'Retrieve this shift by its original close number', 409)
        accepted = list_accepted_booklets(db, shift)
        return ShiftCloseReceipt(**store_shift_snapshot(db, seal, shift, session.batch, accepted))
