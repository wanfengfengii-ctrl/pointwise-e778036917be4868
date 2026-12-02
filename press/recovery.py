from dataclasses import dataclass

from press.impressions import ImpressionResult, read_impression
from press.operations import PressOperation, TakeRecord, read_operation, read_take


@dataclass(frozen=True)
class OperationOutcome:
    status: str
    operation: PressOperation
    take: TakeRecord | None
    impression: ImpressionResult | None


def lookup_operation(db, operation):
    original = read_operation(db, operation)
    take = read_take(db, operation)
    if take is None:
        return OperationOutcome('pending', original, None, None)
    impression = read_impression(db, operation)
    status = 'imprinted' if impression is not None else 'taken'
    return OperationOutcome(status, original, take, impression)
