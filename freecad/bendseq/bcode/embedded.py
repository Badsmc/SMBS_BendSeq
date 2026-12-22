"""Decode the embedded program before mutating the workspace.

The native envelope supplies CAD fingerprints, UI history and partial selection.
Collision evidence is historical and never reinstated as a live pass.
"""
from .interpreter import prepare_timeline
from .parser import loads
from .runtime import resolve_settings
from .validator import require


def project(payload, session):
    if "bcode" not in payload:
        return payload
    program = loads(payload["bcode"])
    require(bool(program.geometry), "B-Code · GEOMETRY")
    prepare_timeline(session, program)
    resolve_settings(program)
    ops = program.operations
    order = dict(payload["order"])
    ids = list(dict.fromkeys(op.bend for op in ops))
    require(set(ids) == set(order["bend_ids"]), "B-Code · BEND")
    if order["manual_prefix"] == order["bend_ids"]:
        order["manual_prefix"] = ids
    order.update(bend_ids=ids, operation_steps=[op.step() for op in ops],
                 manual_orientation_overrides={op.id: bool(op.rotate) for op in ops
                                               if op.lock_rotation and op.id == op.bend},
                 operation_orientation_overrides={op.id: bool(op.rotate) for op in ops
                                                  if op.lock_rotation and op.id != op.bend},
                 fast_advisory_orientation_ids=[op.id for op in ops if op.rear_frame])
    simulation = dict(payload["simulation"], **program.options)
    if program.cycle:
        cycle = dict(program.cycle)
        simulation.update(execution_mode=cycle.pop("execution_mode"), cycle_config=cycle)
    tooling = dict(payload["tooling"])
    tooling.update(program_meta=dict(machine=program.machine, material=program.material,
                                     axes={op.id: dict(op.axes) for op in ops if op.axes}),
                   backgauge=program.gauge or None)
    if program.clamps:
        tooling["clamps"] = program.clamps
    stations = {s.name: s.to_dict() for s in program.stations}
    rows = {}
    for op in ops:
        saved = tooling.get("operations", {}).get(op.id)
        if saved is None:
            require(not op.pinned, op.id + " · missing assignment")
            continue
        row = dict(saved)
        for kind in ("punch", "die"):
            require((row.get(kind) or {}).get("id", "") == getattr(op, kind),
                    op.id + " · " + kind)
        for field in ("station", "supported_stock", "punch_layout", "automatic_loading"):
            row.pop(field, None)
        row.update(pinned=op.pinned, punch_reversed=op.reverse, virtual=op.virtual,
                   length_mm=op.length, die_length_mm=op.die_length)
        if op.station:
            row["station"] = stations[op.station]
        for field in ("supported_stock", "punch_layout"):
            if field in op.segments:
                row[field] = op.segments[field]
        if not op.lock_rotation:
            row["automatic_loading"] = bool(op.rotate)
        rows[op.id] = row
    tooling["operations"] = rows
    return dict(payload, order=order, simulation=simulation, tooling=tooling,
                bcode_loading={op.id: bool(op.rotate) for op in ops if not op.lock_rotation})
