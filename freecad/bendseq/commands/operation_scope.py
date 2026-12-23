"""The applied operation scope shared by automatic tooling and manual Mesh."""
from ..ui.localization import tr


def selected_operations(session, manual_prefix=()):
    """Use the current controller order, never number the bends again.

    An empty prefix is the existing manual-check convention for the entire
    applied plan. An explicit prefix is the selected beginning of the plan.
    Staged operations are authoritative and may contain several passes per bend.
    Stale prefixes must be rejected, not silently mapped to other operations.
    """
    if session is None:
        return ()
    controller = session.controller
    steps = tuple(controller.operation_steps)
    prefix = tuple(manual_prefix)
    if not prefix or controller.has_stages:
        return steps
    if tuple(step.bend_id for step in steps[:len(prefix)]) != prefix:
        raise ValueError(tr("the_manual_order_changed_review_the_selected_bend_lines"))
    return steps[:len(prefix)]


def prepare_operations(panel):
    """Confirm an in-progress, nonempty sequence draft as the Apply button does."""
    if getattr(panel, "_manual_selection_enabled", False):
        # A wholly empty draft is ambiguous: leave it intact and let the
        # operator explicitly Apply the canonical order or select a bend.
        if not panel._manual_sequence_prefix:
            raise ValueError(tr("finish_edit"))
    steps = selected_operations(panel.session, getattr(panel, "_manual_sequence_prefix", ()))
    if not steps:
        raise ValueError(tr("there_are_no_bends_to_simulate"))
    if getattr(panel, "_manual_selection_enabled", False):
        panel._apply_sequence_edit_controls()
        if selected_operations(panel.session, panel._manual_sequence_prefix) != steps:
            raise ValueError(tr("part_sequence_or_tooling_has_changed"))
    return steps


def scope_notice(session, steps):
    total = len(getattr(getattr(session, "controller", None), "operation_steps", steps))
    if len(steps) < total:
        return tr("sequence_check_scope", selected=len(steps), total=total)
    return ""
