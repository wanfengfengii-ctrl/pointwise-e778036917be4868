"""Robust arrangement planning for a two-booklet protected run.

A run prints exactly two accepted original dispatch requests, in fixed order.
The guarantee is: if the whole group suffers at most one bad imprint, both
booklets finish on distinct real sheets taken from their own original
candidate sets. A bad imprint consumes its sheet and the *current* booklet is
replenished first; a second bad stops the group.

The planner never reads ``machine_positions.imprint_ok``: every open choice
must stay safe while the actual quality is unknown.  Safety is a recursive
worst-case argument over the one allowed failure budget.
"""
from functools import lru_cache

from dispatch.matching import find_covering_assignment


def ordered_sheets(sheets, position_of):
    """Order sheets by machine paper position (smaller first), then name."""
    return tuple(sorted(sheets, key=lambda sheet: (position_of.get(sheet, 1 << 30), sheet)))


def derive_state(order_length, steps):
    """Derive ``(current_index, bad_count)`` from recorded step rows.

    A good imprint completes the current booklet and advances; a bad imprint
    keeps the same booklet for replenishment and consumes one failure budget.
    ``steps`` is an iterable of rows/dicts with ``quality``.
    """
    index = 0
    bads = 0
    for step in steps:
        quality = step['quality'] if not isinstance(step, dict) else step.get('quality')
        if quality == 'fail':
            bads += 1
        elif quality == 'pass' and index < order_length:
            index += 1
    return index, bads


def safe_open_sheets(order, commitments, blocked, *, index=0, bads=0, position_of=None):
    """Return the nonempty-safe sheets open for the current step.

    ``order`` is ``[(request, booklet, candidates_tuple), ...]``.
    ``commitments`` maps ordinary accepted request numbers to candidate
    tuples that must stay coverable at every complete terminal state.
    ``blocked`` is the set of sheets already consumed before this step
    (including sheets consumed earlier in the run).
    """
    position_of = position_of or {}
    commitments = {key: tuple(value) for key, value in commitments.items()}
    initial_blocked = frozenset(blocked)
    total = len(order)

    def terminal_covers(X):
        return find_covering_assignment(commitments, set(X)) is not None

    @lru_cache(maxsize=None)
    def viable(i, X, failures):
        if i == total:
            return terminal_covers(X)
        candidates = order[i][2]
        for sheet in ordered_sheets((s for s in candidates if s not in X), position_of):
            if choice_safe(i, X, failures, sheet):
                return True
        return False

    def choice_safe(i, X, failures, sheet):
        X2 = X | {sheet}
        # Branch where this imprint is good: the current booklet is done and
        # the next booklet (or the terminal) must remain coverable.
        if not viable(i + 1, X2, failures):
            return False
        if failures == 0:
            # Branch where this is the group's single bad imprint: the same
            # booklet is replenished with the failure budget exhausted.
            return viable(i, X2, 1)
        # With the budget already spent, another bad stops the group (the
        # mandated behaviour); only the good branch needs a completion path.
        return True

    if index >= total:
        return ()
    available = [sheet for sheet in order[index][2] if sheet not in initial_blocked]
    return tuple(
        sheet for sheet in ordered_sheets(available, position_of)
        if choice_safe(index, initial_blocked, bads, sheet)
    )


def enumerate_terminal_consumptions(order, commitments, blocked, *, index=0, bads=0, position_of=None):
    """Enumerate distinct consumed-sheet sets of all complete authorized traces.

    Walks the maximal safe open sets at every reachable state and branches on
    good/bad quality within the at-most-one-failure guarantee.  Every yielded
    frozenset is the set of sheets consumed (good and bad imprints included)
    at a ``complete`` terminal state.
    """
    position_of = position_of or {}
    total = len(order)
    results = set()

    def walk(i, X, failures):
        if i == total:
            if find_covering_assignment({k: tuple(v) for k, v in commitments.items()}, set(X)) is not None:
                results.add(frozenset(X))
            return
        opens = safe_open_sheets(
            order, commitments, X, index=i, bads=failures, position_of=position_of,
        )
        for sheet in opens:
            X2 = X | {sheet}
            walk(i + 1, X2, failures)  # this imprint is good
            if failures == 0:
                walk(i, X2, 1)        # this is the unique bad imprint, replenish

    walk(index, frozenset(blocked), bads)
    return tuple(sorted(results, key=lambda items: (len(items), sorted(items))))
