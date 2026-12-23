"""Validate all selected operations before publishing a single change."""
from .localization import tr
from ..bcode.stations import compile_station, machine, stock
from ..core.kinematics2d.developer_debug_log import debug_event, is_debug_log_enabled
from ..core.kinematics2d.verified_tool_spans import verified_fixed_tool_spans


def selected_steps(panel, timeline, targets):
    """Match by stable operation, tolerating reordering but never relabelling a pass."""
    current = panel.session.controller.operation_steps
    wanted = {timeline[targets.row(item)].operation_id: timeline[targets.row(item)]
              for item in targets.selectedItems()}
    if not wanted:
        raise ValueError(tr("multi_assign"))
    selected = [s for s in current if s.operation_id in wanted]
    if len(selected) != len(wanted) or any(s != wanted[s.operation_id] for s in selected):
        raise ValueError(tr("refresh"))
    return selected


def prepare(panel, steps, layout):
    if not layout.row("punch") or not layout.row("die"):
        raise ValueError(tr("select_a_punch_and_die_first"))
    resources = machine(panel), stock(panel.tool_library,
                                     selected=((p.kind, p.tool) for p in layout.pieces))
    updates = {}
    for step in steps:
        try:
            setup = compile_station(panel, step, layout, resources=resources)
            if not updates:
                verified_fixed_tool_spans(setup)
        except ValueError as exc:
            detail = str(exc)
            if detail.startswith("CLAMPS"):
                detail = tr("no_punch_supported_by_the_specified_clamps") + " · " + detail
            elif detail.endswith(" · stock"):
                detail = tr("stock_or_clamps_changed_calculate_the_layout_again") + " · " + detail
            for kind in ("punch", "die"):
                if detail.startswith(step.operation_id+" · "+kind+" · "):
                    detail = detail.replace(" · "+kind+" · ", " · "+tr(kind)+" · "+tr("shortfall_per_side")+" · ")
            if not detail.startswith(step.operation_id+" ·"):
                detail = step.operation_id+" · "+detail
            raise ValueError(detail) from exc
        updates[step.operation_id] = setup
    return updates


def preview_target(panel, updates):
    controller = panel.session.controller
    if controller.active_operation_id in updates or not hasattr(panel, "operations"):
        return
    index = next(i for i,s in enumerate(controller.operation_steps) if s.operation_id in updates)
    item = panel.operations.topLevelItem(index)
    if item is not None:
        panel.operations.setCurrentItem(item)
        panel._on_operation_selected(item)


def assign(panel, steps, layout):
    ops = [s.operation_id for s in steps]
    try:
        updates = prepare(panel, steps, layout)
    except Exception as exc:
        if is_debug_log_enabled():
            debug_event("STATION_REJECTED", operations=ops, layout=layout.to_dict(), error=str(exc))
        raise
    panel._set_operation_setups(updates)
    if is_debug_log_enabled():
        debug_event("STATION_APPLIED", operations=ops, layout=layout.to_dict(),
                    shortfall_mm={op:s.station_layout.shortfall for op,s in updates.items()})
    return updates
