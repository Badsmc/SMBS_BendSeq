"""One compiled program and its native CAD bindings per live workspace."""
from .generator import generate


def revision(panel):
    from ..commands.plan_recovery import edit_key
    if not hasattr(panel, "_recovery_ready"):
        return (id(panel.session.controller), tuple(panel.session.controller.operation_steps),
                tuple(sorted((k, id(v)) for k, v in panel._operation_tools().items())))
    return (id(panel.session.controller), edit_key(panel), panel._virtual_clamps(),
            tuple(sorted(panel._effective_operation_orientation_map().items())),
            tuple(sorted((k, id(v)) for k, v in panel._operation_tools().items())))


def current_proof(panel, *, content=False):
    """Only a successful check of the actual current inputs is evidence."""
    if not getattr(panel, "_operation_checks", {}):
        return False
    check = getattr(panel, "_current_mesh_evidence", None)
    try:
        if callable(check):
            valid = bool(check(content=True) if content else check())
            if content and not valid:
                invalidate = getattr(panel, "_invalidate_mesh_evidence", None)
                if callable(invalidate):
                    invalidate()
            return valid
        identity = getattr(panel, "_mesh_collision_identity", None)
        preview_identity = getattr(panel, "_mesh_preview_identity", None)
        return identity is not None and callable(preview_identity) and identity == preview_identity()
    except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
        return False


def evidence(panel, *, fresh=True, content=False):
    # Idle polling need not re-stat every source on every GUI timer tick.
    # Explicit compile/export/save calls always use a fresh truth check.
    from time import monotonic
    now = monotonic()
    key = (id(getattr(panel, "_operation_checks", None)),
           id(getattr(panel, "_mesh_collision_identity", None)))
    cached = getattr(panel, "_bcode_proof_poll", None)
    if not fresh and not content and cached and cached[0] == key and now-cached[1] < 1:
        proof = cached[2]
    else:
        proof = current_proof(panel, content=content)
        panel._bcode_proof_poll = key, now, proof
    return (repr(getattr(panel, "_operation_checks", {})), proof,
            id(getattr(panel, "_mesh_collision_identity", None)),
            id(getattr(panel, "_mesh_collision_hits", None)),
            id(getattr(panel, "_bcode_motion", None)),
            bool(getattr(panel, "_collision_preview_tools", None)))


def bindings(panel, *, verify_proof=False):
    # Lightweight test/headless adapters have no edit observer.
    key = None
    if hasattr(panel, "_recovery_ready"):
        key = (revision(panel), evidence(panel, content=verify_proof))
        cached = getattr(panel, "_compiled_bcode", None)
        if cached and cached[0] == key:
            return cached[1]
    tools = dict(getattr(panel, "_station_tools", panel._operation_tools)())
    program = generate(panel, resolved=tools, proof=key[1][1] if key is not None else None)
    result = program, {op.id: tools[op.id] for op in program.operations if op.id in tools}
    if key is not None:
        panel._compiled_bcode = key, result
    return result


def current(panel, *, verify_proof=False):
    return bindings(panel, verify_proof=verify_proof)[0]


def assignments(panel, *, verify=False):
    if not hasattr(panel, "_recovery_ready"):
        return getattr(panel, "_station_tools", getattr(panel, "_operation_tools", dict))()
    from .tool_references import ToolBindingError, verify_live
    try:
        program, tools = bindings(panel, verify_proof=verify)
        if verify:
            verify_live(program, tools, panel.tooling_setup)
        return tools
    except ToolBindingError as exc:
        # Never leave previous clearance evidence visible for changed stock.
        invalidate = getattr(panel, "_invalidate_mesh_evidence", None)
        if callable(invalidate):
            invalidate()
        else:
            panel._operation_checks = {}
            panel._bcode_motion = {}
            panel._mesh_collision_identity = None
            panel._mesh_collision_hits = ()
            panel._latest_mesh_collision = None
            button = getattr(panel, "mesh_show_collision_btn", None)
            if button is not None:
                button.hide()
        if verify:
            raise
        # Table/preview reads remain lightweight and can show the old binding
        # for diagnosis. Explicit check/export/play paths reject it.
        status = getattr(panel, "status", None)
        if status is not None:
            from ..ui.localization import tr_message
            status.setText("B-Code · " + tr_message(exc))
        return panel._station_tools()
    except ValueError:
        # Keep unavailable stock visible for diagnosis, never substitute a tool.
        return panel._station_tools()


def sync_views(panel):
    """Coalesce edits. Never compile during playback or replace an open draft."""
    if (getattr(panel, "_machine_mode", "cnc") != "cnc"
            or not getattr(panel, "_recovery_ready", False) or not panel.session or panel.playing
            or getattr(panel, "_task_progress_busy", False)
            or getattr(panel, "_staged_dnd_in_progress", False)
            or getattr(panel, "_manual_selection_enabled", False)):
        return
    from ..commands.plan_recovery import edit_key
    try:
        # No tool library reads or geometric calculations on idle ticks.
        key = (id(panel.session.controller), edit_key(panel), evidence(panel, fresh=False))
        if key == getattr(panel, "_bcode_seen", None):
            return
        panel._bcode_seen = key
        current(panel)
        for page in getattr(panel, "_program_pages", ()):
            if (page.editor is None or page.dirty or page.session is not panel.session
                    or not page.isVisible()):
                continue
            if (page.revision != revision(panel) or
                    (page.kind == "B-Code" and getattr(page, "evidence", None) != key[2])):
                page.guard(page.refresh)
    except Exception as exc:
        from ..core.kinematics2d.developer_debug_log import debug_event
        panel._compiled_bcode = None
        debug_event("BCODE_SYNC_FAILED", error=str(exc))
        for page in getattr(panel, "_program_pages", ()):
            if page.editor is not None and page.isVisible():
                from ..ui.localization import tr_message
                page.status.setText("⚠ " + tr_message(exc)[:700])
