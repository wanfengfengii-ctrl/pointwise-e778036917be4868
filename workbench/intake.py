from dispatch.promises import authorize_feed, submit_request
from dispatch.receipts import record_press_fact
from dispatch.requests import register_booklet
from press.feed import feed_and_imprint
from press.positions import load_position
from press.recovery import lookup_operation
from protected import service as protected_service
from stock.batches import register_batch
from stock.sampling import record_sample
from stock.sheets import register_sheet
from stock.specifications import register_specification
from workbench.storage import DomainError, transaction


def _rows(value, name, fields):
    if not isinstance(value, list):
        raise DomainError('invalid_input', f'{name} must be an array')
    required = set(fields)
    for row in value:
        if not isinstance(row, dict) or row.keys() != required:
            raise DomainError('invalid_input', f'{name} entries require {", ".join(fields)}')
    return value


def load_shift_inputs(desk, machine, batch, specifications, sheets, booklets):
    specifications = _rows(specifications, 'specifications', ('booklet_type', 'min_um', 'max_um'))
    sheets = _rows(sheets, 'sheets', ('sheet', 'position', 'imprint_ok'))
    booklets = _rows(booklets, 'booklets', ('booklet', 'booklet_type'))
    with transaction(desk):
        original = register_batch(desk, batch)
        registered_specs = [register_specification(desk, **item) for item in specifications]
        registered_sheets = [register_sheet(desk, batch, **item) for item in sheets]
        registered_booklets = [register_booklet(desk, batch, **item) for item in booklets]
        with transaction(machine):
            for item in sheets:
                load_position(machine, batch, **item)
    return {
        'batch': original.batch,
        'specifications': registered_specs,
        'sheets': registered_sheets,
        'booklets': registered_booklets,
    }


def submit_shift_sample(desk, batch, sheet, booklet_type, thickness_um, mark_ok):
    with transaction(desk):
        original, qualification = record_sample(desk, batch, sheet, booklet_type, thickness_um, mark_ok)
    return {'sample': original, 'qualification': qualification}


def submit_shift_request(desk, machine, shift, booklet, request, candidates):
    return submit_request(desk, shift, booklet, request, candidates, machine=machine)


def _register_outcome(desk, outcome):
    if outcome.take is not None:
        with transaction(desk):
            record_press_fact(desk, outcome)
    return outcome


def run_press_operation(desk, machine, shift, request, operation, *, checkpoint=None):
    gate = protected_service.ordinary_press_gate(desk, shift, request)
    if gate == 'group':
        raise DomainError(
            'protected_group_request',
            'This original order belongs to a protected run; use /protected-runs/{run}/step', 409)
    if gate == 'defer':
        return {'status': 'pending', 'reason': 'waiting_for_protected_reconciliation', 'operation': operation}
    authorization = authorize_feed(desk, shift, request, operation)
    if authorization is None:
        return {'status': 'pending', 'reason': 'waiting_for_reconciliation', 'operation': operation}
    try:
        if checkpoint is not None:
            checkpoint('before_delivery', authorization)
        outcome = feed_and_imprint(machine, authorization, checkpoint=checkpoint)
        if checkpoint is not None:
            checkpoint('after_reply', authorization)
    except TimeoutError:
        return {'status': 'pending', 'reason': 'press_reply_unavailable', 'operation': operation}
    return _register_outcome(desk, outcome)


def reconcile_press_operation(desk, machine, operation):
    return _register_outcome(desk, lookup_operation(machine, operation))
