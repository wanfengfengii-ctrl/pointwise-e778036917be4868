"""Outcome scenarios used by ordinary dispatch while a run is unreconciled.

From installation until terminal reconciliation, every new ordinary dispatch
is adjudicated against *each* authorized end-state of the protected group.
The scenario list mirrors the existing single-authorization outcome model in
``dispatch.promises``:

* one joint arrangement scenario where the two group orders remain flexible
  requirements over their original candidates (the arrangement the open
  certificate guarantees exists);
* one fixed occupation scenario per complete trace of the installed safe
  permission policy, with every sheet the group actually consumes (good and
  bad prints alike) blocked for ordinary paper.

A new ordinary order is ``accepted`` only when a covering assignment exists
in every scenario together with the other accepted ordinary orders; otherwise
it stays ``pending`` and can be re-submitted under its original number.
"""
import json

from protected.planner import (
    derive_state,
    enumerate_terminal_consumptions,
)


def _run_row(desk, batch):
    return desk.execute(
        'SELECT * FROM protected_runs WHERE batch = ? ORDER BY rowid LIMIT 1', (batch,)).fetchone()


def protected_dispatch_outcomes(desk, machine, batch, requirements, unavailable):
    """Return ``(remaining_requirements, blocked)`` pairs, or ``None``.

    ``None`` means no protected run exists in the batch and the caller should
    use the original active-authorization outcome logic.
    """
    run = _run_row(desk, batch)
    if run is None:
        return None

    group_requests = tuple(json.loads(run['requests']))
    group_set = set(group_requests)
    ordinary = {key: value for key, value in requirements.items() if key not in group_set}
    base_blocked = set(unavailable)

    if run['status'] == 'reconciled':
        consumed = {
            row['sheet']
            for row in desk.execute(
                'SELECT sheet FROM protected_receipts WHERE run = ?', (run['run'],))
        }
        return [(ordinary, frozenset(base_blocked | consumed))]

    meta = machine.execute(
        'SELECT * FROM protected_run_meta WHERE run = ?', (run['run'],)).fetchone()
    if meta is None:
        return None

    loaded = json.loads(meta['requests'])
    order = [(item['request'], item['booklet'], tuple(item['candidates'])) for item in loaded]
    commitments = json.loads(meta['commitments'])
    steps = machine.execute(
        'SELECT * FROM protected_steps WHERE run = ? ORDER BY step', (run['run'],)).fetchall()
    index, bads = derive_state(len(order), steps)
    position_of = {
        row['sheet']: row['position']
        for row in machine.execute(
            'SELECT sheet, position FROM machine_positions WHERE batch = ?', (batch,))
    }
    current_consumed = {
        row['sheet']
        for row in machine.execute(
            'SELECT sheet FROM machine_positions WHERE batch = ? AND consumed = 1', (batch,))
    }

    outcomes = []

    # Joint arrangement: group orders still matched over their originals.
    group_requirements = {item['request']: tuple(item['candidates']) for item in loaded}
    outcomes.append(({**ordinary, **group_requirements}, frozenset(current_consumed)))

    # Fixed terminal occupations reachable under the installed permissions.
    terminals = enumerate_terminal_consumptions(
        order, commitments, current_consumed,
        index=index, bads=bads, position_of=position_of)
    for consumed in terminals:
        outcomes.append((ordinary, frozenset(base_blocked | set(consumed))))

    return outcomes
