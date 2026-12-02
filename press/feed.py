from press.impressions import record_impression
from press.operations import claim_operation, read_take, record_take
from press.positions import available_positions, consume_position
from press.recovery import lookup_operation
from workbench.storage import transaction


def feed_and_imprint(db, authorization, *, checkpoint=None):
    with transaction(db):
        operation = claim_operation(db, authorization)
    if checkpoint is not None and read_take(db, operation.operation) is None:
        checkpoint('before_take', authorization)

    new_take = False
    with transaction(db):
        take = read_take(db, operation.operation)
        if take is None:
            positions = available_positions(db, operation.batch, operation.candidates)
            if positions:
                position = positions[0]
                consume_position(db, position)
                take = record_take(db, operation, position)
                new_take = True
    if take is None:
        return lookup_operation(db, operation.operation)
    if checkpoint is not None and new_take:
        checkpoint('after_take', authorization)

    with transaction(db):
        record_impression(db, operation.operation)
    return lookup_operation(db, operation.operation)
