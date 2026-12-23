"""Validate on a separate controller before replacing the active plan."""
from dataclasses import replace
from types import SimpleNamespace

from .generator import signature
from .machine_profiles import metadata
from .validator import validate, require


def _assignments(panel, session, program, clamps=None):
    from ..commands.operation_storage import restore
    from ..core.kinematics2d.verified_tool_spans import verified_fixed_tool_spans
    from ..core.kinematics2d.tooling_25d import ToolKind
    from ..core.kinematics2d.punch_orientation import oriented_punch
    from ..integration.fcstd_session_store import tool_reference
    from .tool_references import subset
    library = panel.tool_library
    profiles, rows = {}, {}
    layouts = {s.name:s for s in program.stations}

    def ref(kind, name, rev=False):
        expected = program.tool_refs.get(kind.value.lower(), {}).get(name)
        if expected is not None:
            # The restore path verifies the actual library before any live edits.
            return expected
        key = (kind,name,rev)
        if key not in profiles:
            profile = library.load_tool(name, kind, use_cache=False)
            if kind == ToolKind.PUNCH:
                profile = oriented_punch(profile, rev)
            profiles[key] = tool_reference(profile)
        return profiles[key]

    for op in program.operations:
        if not op.punch and not op.station:
            require(not op.segments and op.length is None and op.die_length is None, op.id+" · TOOL")
            continue
        row = dict(virtual=op.virtual, pinned=op.pinned, length_mm=op.length,
                   die_length_mm=op.die_length, punch_reversed=op.reverse, **op.segments)
        upper, lower = op.punch, op.die
        if op.station:
            layout = layouts[op.station]
            punch, die = layout.active("punch")[0], layout.active("die")[0]
            require(not op.segments and op.length is None and op.die_length is None and
                    (not upper or (upper, lower, op.reverse) == (punch.tool, die.tool, punch.reverse)),
                    op.id+" · STATION")
            row.update(station=layout.to_dict(), pinned=True, virtual=False, punch_reversed=punch.reverse,
                       station_refs=subset(program.tool_refs, op, layout))
            upper, lower = punch.tool, die.tool
        row.update(punch=ref(ToolKind.PUNCH,upper,row["punch_reversed"]), die=ref(ToolKind.DIE,lower))
        rows[op.id] = row
    temp = SimpleNamespace(session=session, tool_library=library, tooling_setup=panel.tooling_setup,
                           _virtual_clamps=(lambda:clamps) if clamps else panel._virtual_clamps, _preview_3d=getattr(panel,"_preview_3d",None),
                           _current_clamp_config=(lambda:clamps) if clamps else panel._current_clamp_config, _tool_plan_key=lambda:None)
    warnings = []
    restore(temp, rows, warnings)
    require(not warnings, "\n".join(warnings))
    verified = set()
    for setup in temp._operation_overrides.values():
        stack = getattr(setup, "station_layout", None)
        if stack and stack not in verified:
            verified_fixed_tool_spans(setup)
            verified.add(stack)
    return temp._operation_overrides, temp._auto_plan[1] if temp._auto_plan else {}


def prepare_timeline(session, program):
    """Check the geometry and all cumulative targets before any live edits."""
    from ..core.kinematics2d.panel_kinematics import FoldState
    from ..core.kinematics2d.staged_bends import StagedBendSequenceController
    require(not program.geometry or program.geometry == signature(session), "GEOMETRY")
    zone = next(iter(session.fold_state.bends.values())).bend_zone
    for name,value,actual in (("THICKNESS",program.thickness,zone.thickness_mm),
                              ("KFACTOR",program.kfactor,zone.k_factor_ansi)):
        require(value is None or abs(actual-value) < 1e-7, name)
    ops = program.operations
    order = tuple(dict.fromkeys(op.bend for op in ops))
    state = FoldState(session.fold_state.graph, session.fold_state.fixed_panel)
    controller = StagedBendSequenceController(state,order=order)
    controller.restore_operation_snapshot([op.step() for op in ops])
    return state, controller


def apply(panel, program):
    from ..core.kinematics2d.backgauge_2d import BackgaugeModel2D
    from ..ui.localization import tr
    validate(program)
    session = panel.session
    require(not panel._task_progress_busy and not panel.playing and not panel._manual_selection_enabled,
            "B-Code · busy")
    state, controller = prepare_timeline(session, program)
    ops = program.operations
    temp = SimpleNamespace(fold_state=state,controller=controller)
    meta = metadata(dict(machine=program.machine, material=program.material,
                         axes={op.id:dict(op.axes) for op in ops if op.axes}), (op.id for op in ops))
    model = BackgaugeModel2D.from_dict(program.gauge) if program.gauge else panel.backgauge_model
    if model:
        model = replace(model, part_label=session.part_label)
    for op in ops:
        if "X" in op.axes:
            require(model and model.cad_geometry_enabled and op.axes["X"] > 0 and
                    model.z_min_mm <= op.axes["R"] <= model.z_max_mm,
                    op.id+" · BACKGAUGE")
            if "Z1" in op.axes and model.fixed_spacing_mm:
                require("Z2" in op.axes and
                        abs(op.axes["Z2"]-op.axes["Z1"]-model.fixed_spacing_mm) < 1e-6,
                        op.id+" · Z1 / Z2")
    from .runtime import resolve_settings
    clamps,mode,config = resolve_settings(program)
    weights = program.options.get("operation_weights", {})
    require(set(weights) <= set(getattr(panel, "_operation_weights", {})), "OPTIONS · operation_weights")
    manual, automatic = _assignments(panel, temp, program, clamps)
    require(panel.session is session and not panel._task_progress_busy, "B-Code · busy")
    # Commit only after the complete program and all references have resolved.
    panel._stop_timer()
    if weights:
        panel._operation_weights.update(weights)
    if "retract_warning" in program.options:
        panel.retract_warning_checkbox.setChecked(program.options["retract_warning"])
    if clamps is not None:
        panel._project_clamp_config = clamps
    if config is not None:
        panel.cycle_config, panel.execution_mode = config, mode
        controller.speed_deg_per_sec = config.bend_rate_deg_s
    session.fold_state, session.controller, session.active_bend_index = state, controller, 0
    panel._program_meta, panel.backgauge_model = meta, model
    panel._tooling_sections_preview = None
    panel._station_key = None
    if hasattr(panel, "_backgauge_preview_cache"):
        panel._backgauge_preview_cache.clear()
    panel._operation_overrides, panel.press_cycle = manual, None
    panel._manual_orientation_overrides = {op.id:bool(op.rotate) for op in ops if op.lock_rotation and op.id==op.bend}
    panel._manual_operation_orientation_overrides = {op.id:bool(op.rotate) for op in ops if op.lock_rotation and op.id!=op.bend}
    panel._automatic_loading = {op.id:bool(op.rotate) for op in ops if not op.lock_rotation}
    panel._fast_advisory_orientation_keys = {op.id for op in ops if op.rear_frame}
    panel._on_staged_plan_changed(tr("run_mesh_again_for_the_current_part_and_tooling"),
                                   retained_tools=automatic)
