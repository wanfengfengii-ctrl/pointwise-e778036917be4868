from dataclasses import dataclass

from dispatch.receipts import read_press_fact
from dispatch.requests import read_booklet, request_for_booklet
from press.recovery import lookup_operation
from protected.service import inspect_protected_delivery
from workbench.storage import DomainError


@dataclass(frozen=True)
class InspectionDecision:
    passed: bool
    reason: str
    origin: dict | None = None


def inspect_delivery(desk, machine, booklet, sheet, operation, imprint_id):
    read_booklet(desk, booklet)
    request = request_for_booklet(desk, booklet)
    if request is None:
        return InspectionDecision(False, 'no_dispatch_request')
    protected_decision = inspect_protected_delivery(
        desk, machine, booklet, sheet, operation, imprint_id)
    if protected_decision is not None:
        return InspectionDecision(
            protected_decision.passed, protected_decision.reason, protected_decision.origin)
    fact = read_press_fact(desk, request.request)
    if fact is None:
        return InspectionDecision(False, 'take_unverified')
    if fact['operation'] != operation:
        return InspectionDecision(False, 'wrong_operation')
    try:
        result = lookup_operation(machine, operation)
    except DomainError as error:
        if error.code != 'unknown_operation':
            raise
        return InspectionDecision(False, 'take_unverified')
    if result.take is None:
        return InspectionDecision(False, 'take_unverified')
    take = result.take
    if (take.booklet, take.batch, take.sheet, take.sequence) != (
        booklet, fact['batch'], fact['sheet'], fact['sequence'],
    ) or result.operation.request != request.request:
        return InspectionDecision(False, 'take_mismatch')
    if sheet != take.sheet:
        return InspectionDecision(False, 'wrong_sheet')
    impression = result.impression
    if impression is None:
        return InspectionDecision(False, 'impression_unverified')
    if (impression.imprint_id, impression.sequence) != (imprint_id, take.sequence):
        return InspectionDecision(False, 'wrong_impression')
    if impression.quality != 'pass':
        return InspectionDecision(False, 'failed_impression')
    return InspectionDecision(True, 'verified', {
        'booklet': booklet,
        'shift': request.shift,
        'request': request.request,
        'batch': take.batch,
        'sheet': take.sheet,
        'operation': operation,
        'sequence': take.sequence,
        'imprint_id': imprint_id,
    })
