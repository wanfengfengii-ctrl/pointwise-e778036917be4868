from dispatch.promises import read_promise_state
from handover.archive import read_archived_booklet
from press.recovery import lookup_operation


def lookup_dispatch_request(desk, request):
    return read_promise_state(desk, request)


def lookup_press_result(machine, operation):
    return lookup_operation(machine, operation)


def lookup_sealed_booklet(desk, booklet):
    return read_archived_booklet(desk, booklet)
