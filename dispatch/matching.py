from collections import deque


def _extend(root, requirements, blocked, assignment, holders):
    frontier = deque([root])
    visited = {root}
    previous = {}
    while frontier:
        request = frontier.popleft()
        for sheet in sorted(requirements[request]):
            if sheet in blocked or sheet in previous:
                continue
            previous[sheet] = request
            owner = holders.get(sheet)
            if owner is None:
                while sheet is not None:
                    request = previous[sheet]
                    former = assignment.get(request)
                    assignment[request] = sheet
                    holders[sheet] = request
                    sheet = former
                return True
            if owner not in visited:
                visited.add(owner)
                frontier.append(owner)
    return False


def find_covering_assignment(requirements, unavailable=()):
    """Return one distinct sheet per request, or None if no complete assignment exists."""
    blocked = set(unavailable)
    assignment, holders = {}, {}
    for root in sorted(requirements):
        if not _extend(root, requirements, blocked, assignment, holders):
            return None
    return assignment


def feasible_feed_candidates(requirements, unavailable, request):
    """Return each sheet that this request can consume while preserving all others."""
    blocked = set(unavailable)
    others = {key: sheets for key, sheets in requirements.items() if key != request}
    return tuple(
        sheet for sheet in sorted(requirements[request])
        if sheet not in blocked and find_covering_assignment(others, blocked | {sheet}) is not None
    )
