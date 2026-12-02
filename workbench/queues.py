from dataclasses import asdict, dataclass

from dispatch.promises import read_feed_intent, read_promise_state
from dispatch.receipts import list_confirmed_takes
from dispatch.requests import list_shift_requests, unrequested_booklets
from handover.acceptance import AcceptanceRecord, read_delivery_status
from handover.archive import find_snapshot_for_shift, read_shift_snapshot
from press.recovery import lookup_operation
from protected.service import find_run_for_request, qualified_step_for_booklet
from stock.sampling import list_qualified_sheets, sampled_sheet_ids
from stock.sheets import list_sheets
from workbench.session import read_shift
from workbench.storage import DomainError


@dataclass(frozen=True)
class QueueEntry:
    booklet: str
    request: str | None
    stage: str
    reason: str
    archived: bool = False


def _sheet_entries(db, batch, booklet_type):
    taken = {take['sheet'] for take in list_confirmed_takes(db, batch)}
    if booklet_type is None:
        sampled = sampled_sheet_ids(db, batch)
        return [{**asdict(sheet), 'sampled': sheet.sheet in sampled, 'taken': sheet.sheet in taken}
                for sheet in list_sheets(db, batch)]
    return [{**asdict(result), 'taken': result.sheet in taken}
            for result in list_qualified_sheets(db, batch, booklet_type)]


def _protected_stage(desk, machine, promise, *, handover):
    run = find_run_for_request(desk, promise.request)
    if run is None:
        return None
    if run['status'] != 'reconciled':
        return 'pending', 'protected_unverified'
    qualified = qualified_step_for_booklet(desk, machine, promise.booklet)
    if handover:
        return ('actionable', 'ready_to_scan') if qualified is not None else ('pending', 'failed_impression')
    if qualified is not None:
        return 'done', qualified['quality']
    return 'pending', 'failed_impression'


def _press_stage(desk, machine, promise):
    protected = _protected_stage(desk, machine, promise, handover=False)
    if protected is not None:
        return protected
    if promise.take is not None:
        result = lookup_operation(machine, promise.take['operation'])
        if result.impression is None:
            return 'actionable', 'finish_impression'
        return 'done', result.impression.quality
    intent = read_feed_intent(desk, promise.request)
    if intent is None:
        return 'actionable', 'ready_to_feed'
    return ('pending', 'take_unverified') if intent['authorized'] else ('pending', 'awaiting_authorization')


def _handover_stage(desk, machine, promise):
    delivery = read_delivery_status(desk, promise.booklet)
    if isinstance(delivery, AcceptanceRecord):
        return 'done', 'accepted'
    if delivery['status'] == 'refused':
        return 'pending', delivery['reason']
    protected = _protected_stage(desk, machine, promise, handover=True)
    if protected is not None:
        return protected
    if promise.take is None:
        return 'pending', 'take_unverified'
    impression = lookup_operation(machine, promise.take['operation']).impression
    if impression is None:
        return 'pending', 'impression_unverified'
    if impression.quality == 'fail':
        return 'pending', 'failed_impression'
    return 'actionable', 'ready_to_scan'


def list_role_queue(desk, machine, shift, role, booklet_type=None):
    session = read_shift(desk, shift)
    if role not in ('sampling', 'dispatch', 'press', 'handover'):
        raise DomainError('unknown_role', f'Unknown workbench role {role}', 404)
    if booklet_type is not None and role not in ('sampling', 'dispatch'):
        raise DomainError('invalid_input', 'Only sampling and dispatch display sheet qualification')
    result = {'shift': shift, 'batch': session.batch, 'role': role, 'entries': []}
    if role in ('sampling', 'dispatch'):
        result['sheets'] = _sheet_entries(desk, session.batch, booklet_type)
    if role == 'sampling':
        for sheet in result['sheets']:
            missing_sample = sheet.get('reason') == 'unmeasured' or sheet.get('sampled') is False
            sheet['stage'] = 'actionable' if missing_sample else 'done'
        return result

    archived = set()
    if role == 'handover':
        seal = find_snapshot_for_shift(desk, shift)
        if seal is not None:
            archived = {item.booklet for item in read_shift_snapshot(desk, seal)['booklets']}
    entries = result['entries']
    if role == 'dispatch':
        entries.extend(QueueEntry(item.booklet, None, 'actionable', 'awaiting_request')
                       for item in unrequested_booklets(desk, session.batch)
                       if booklet_type is None or item.booklet_type == booklet_type)
    for request in list_shift_requests(desk, shift):
        if booklet_type is not None:
            from dispatch.requests import read_booklet
            if read_booklet(desk, request.booklet).booklet_type != booklet_type:
                continue
        promise = read_promise_state(desk, request.request)
        if role == 'dispatch':
            stage = 'pending' if promise.status == 'pending' else 'done'
            reason = promise.reason
        elif promise.status == 'pending':
            stage, reason = 'pending', 'dispatch_unverified'
        elif promise.status == 'unavailable':
            continue
        elif role == 'press':
            stage, reason = _press_stage(desk, machine, promise)
        else:
            stage, reason = _handover_stage(desk, machine, promise)
        entries.append(QueueEntry(request.booklet, request.request, stage, reason, request.booklet in archived))
    entries.sort(key=lambda entry: entry.booklet)
    return result
