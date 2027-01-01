"""Session-local operation dependencies. No shapes or documents in the cache."""
from .machine_backend import backend
from time import perf_counter
from .collision_identity import _frozen, source_stamp, tooling_revision, trajectory_identity


def locks(panel):
    """Explicit, session-only Auto locks, separate from ordinary overrides."""
    mode = backend(panel).key
    owner, rows = vars(panel).get("_operation_locks", (None, {}))
    if owner is not panel.session:
        rows = {}
    identity = tuple(getattr(getattr(panel.session,"controller",None),"operation_steps",()))
    prior, values = rows.get(mode, ((),set()))
    if prior != identity:
        old = {s.operation_id:s for s in prior}
        values.intersection_update(s.operation_id for s in identity if old.get(s.operation_id)==s)
    rows[mode] = identity, values
    panel._operation_locks = panel.session, rows
    return values


def common_prefix(old, new):
    for i, (a, b) in enumerate(zip(old, new)):
        if a != b:
            return i
    return min(len(old), len(new))


def discard_after(rows, steps, index):
    keep = {step.operation_id for step in steps[:index]}
    for row in rows:
        for key in tuple(row):
            if key not in keep:
                row.pop(key)


def source_key(panel):
    from ..core.kinematics2d.source_geometry import face_revision
    session = panel.session
    faces = getattr(getattr(session, "panel_build", None), "panel_faces", ()) or ()
    return (id(session), face_revision(faces), id(getattr(session, "panel_build", None)),
            id(getattr(session, "graph", None)), id(getattr(session, "unfold_data", None)),
            source_stamp(panel), getattr(session, "thickness_mm", None),
            getattr(getattr(session, "unfold_data", None), "thickness_mm", None))


def cnc_keys(panel, cycle, operations, tools, overlap):
    # Compare immutable inputs by value. Keep the generation local to this
    # session. A change to a previous target/order invalidates the suffix.
    # Headless or incomplete adapters may run checks, but cannot reuse proof.
    if not hasattr(cycle, "config") or not hasattr(panel, "execution_mode"):
        return {}
    from ..ui.mesh_preferences import shortfall_limits
    from ..bcode.generator import signature
    fallback, revisions = tooling_revision(panel.tool_library, panel.tooling_setup, tools, content=True)
    by_op = dict(revisions)
    mode,_,assets = trajectory_identity(panel, content=True)
    # Lift is part of the link key, not of a forming cycle.
    base = (source_key(panel), signature(panel.session), overlap, (mode,assets), shortfall_limits(), _frozen(panel._virtual_clamps()),
            _frozen(panel.backgauge_model), _frozen(cycle.config), panel.execution_mode, bool(getattr(cycle,"animate_workpiece_transfer",False)),
            _frozen(cycle.assisted_retract_preview_bends), _frozen(panel._program_meta)
            if hasattr(panel, "_program_meta") else (), _frozen(panel._fast_advisory_orientation_keys))
    orientations = panel._effective_operation_orientation_map()
    from hashlib import sha256
    timeline = sha256()
    result = {}
    gauge = getattr(panel,"_coin_backgauge_positions",None)
    for index,step in enumerate(operations):
        op = step.operation_id
        stations = None
        if mode in ("extended","diagnostic") and callable(gauge):
            try:
                stations = _frozen(gauge(index,at_collision=True,tooling=tools.get(op,panel.tooling_setup)))
            except (ValueError,TypeError,RuntimeError,AttributeError,IndexError,KeyError,OSError):
                return {}  # Review live CAD without using previous evidence.
        timeline.update(repr((op,step.bend_id,step.kind,float(step.target_angle_deg))).encode())
        result[op] = (base,timeline.digest(),by_op.get(op,fallback),op in tools,stations,
                      orientations.get(op),orientations.get(step.bend_id),
                      _frozen(getattr(cycle,"loading_orientation_by_bend",{}).get(op)))
    return result


def previous_rows(panel, keys):
    owner, rows = getattr(panel, "_checked_rows", (None, {}))
    if owner is not panel.session:
        return {}
    return {op: rows[op][1] for op, key in keys.items() if op in rows and rows[op][0] == key}


def remember_rows(panel, keys, report):
    # Only complete negatives can be reused. Hits need fresh CAD witnesses.
    excluded = {hit["operation"] for field in ("findings", "conditional_findings", "unresolved")
                for hit in report[field]}
    rows = {op: (keys[op], report["motion_samples"][op]) for op in report["completed"]
            if op not in excluded and op in keys and op in report["motion_samples"]}
    panel._checked_rows = panel.session, rows


def metrics(panel, machine, started, count, reused, **extra):
    from ..core.kinematics2d.developer_debug_log import is_debug_log_enabled
    if not is_debug_log_enabled():
        return
    from collections import deque
    data = dict(machine=machine, elapsed_ms=round((perf_counter()-started)*1000, 1),
                total=count, reused=reused, scheduled=count-reused,**extra)
    panel.__dict__.setdefault("_check_timings", deque(maxlen=32)).append(data)
    from ..core.kinematics2d.developer_debug_log import debug_event
    debug_event("OPERATION_TIMINGS", **data)
