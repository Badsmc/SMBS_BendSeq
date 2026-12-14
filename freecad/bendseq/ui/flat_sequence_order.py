"""Authoritative operation order for the flat-pattern sequence view.

A manual prefix is a draft selection scope, not a second controller. While
editing, the clicked IDs are rendered in click order before they are committed.
Outside editing, a prefix is displayed only when it matches the controller.
"""


def displayed_operations(controller, *, manual_prefix=(), editing=False, catalog_prefix=()):
    steps = tuple(controller.operation_steps)
    if controller.has_stages:
        return steps
    if editing:
        prefix = tuple(manual_prefix)
        if not prefix:
            return ()
        by_id = {str(step.bend_id): step for step in steps}
        if len(set(prefix)) != len(prefix) or any(bid not in by_id for bid in prefix):
            return ()
        # The controller still owns the previous committed order. Render the
        # user's local draft directly; comparing it to controller.order here
        # hides valid draft clicks until the sequence is committed.
        return tuple(by_id[bid] for bid in prefix)

    prefix = tuple(manual_prefix or catalog_prefix)
    if prefix:
        actual = tuple(step.bend_id for step in steps[:len(prefix)])
        # Stale prefixes cannot override the controller's current plan.
        if actual == prefix:
            return steps[:len(prefix)]
    return steps


def complete_manual_order(prefix, current_order):
    """Put the manually selected prefix first and retain the untouched tail.

    The rest of the operations keep their current committed relative order.
    This makes short manual edits useful without silently reverting the tail
    to canonical order.
    """
    current = tuple(str(value) for value in current_order)
    selected = tuple(str(value) for value in prefix)
    if len(set(current)) != len(current):
        raise ValueError("Current operation order contains duplicate bend IDs")
    known = set(current)
    if len(set(selected)) != len(selected) or any(value not in known for value in selected):
        raise ValueError("Manual prefix contains duplicate or unknown bend IDs")
    chosen = set(selected)
    return selected + tuple(value for value in current if value not in chosen)


def operation_numbers(steps):
    labels = {}
    for number, step in enumerate(steps, 1):
        labels.setdefault(step.bend_id, []).append((number, step))
    return labels
