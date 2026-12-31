"""Decode the embedded program before mutating the workspace.

The native envelope supplies CAD fingerprints, UI history and partial selection.
Collision evidence is historical and never reinstated as a live pass.
"""
from dataclasses import replace
from math import dist
import re

from .interpreter import prepare_timeline
from .generator import signature, legacy_signature, stable_number
from .serializer import dumps
from .parser import loads
from .runtime import resolve_settings
from .validator import require
from .tool_references import subset
from .machine_profiles import program_machine


def _migrate_legacy_geometry(program, session, validated_native_geometry):
    """Legacy raw floating-point hash may drift after native CAD reopen.

    The full rounded native manifest must already have matched. If only
    the source BRep differed, the user must have explicitly approved that
    recovery. Standalone programs and mismatched mesh holes are not inferred.
    """
    live = signature(session)
    if program.geometry in (live, legacy_signature(session)):
        return program
    require(validated_native_geometry and re.fullmatch(r"[0-9a-f]{64}", program.geometry),
            "GEOMETRY")
    meshes = getattr(getattr(session, "unfold_data", None), "panel_meshes", {})
    require(not any(len(rings) > 1 for _, rings in meshes.values()), "GEOMETRY")
    require(program.thickness is not None and program.kfactor is not None, "GEOMETRY")
    for op in program.operations:
        bend = session.fold_state.bends.get(op.bend)
        require(bend is not None, "GEOMETRY")
        zone = bend.bend_zone
        sample = op.setup
        try:
            axis = tuple(tuple(map(stable_number, p)) for p in sample["axis_mm"])
            actual = tuple(tuple(map(stable_number, p)) for p in bend.axis_xyz)
            require(axis == actual and all(stable_number(sample[key]) == stable_number(value)
                    for key, value in (("length_mm", dist(*bend.axis_xyz)),
                                       ("radius_mm", zone.inner_radius_mm),
                                       ("kfactor", zone.k_factor_ansi),
                                       ("allowance_mm", zone.bend_allowance_mm))), "GEOMETRY")
        except (KeyError, TypeError, OverflowError) as exc:
            raise ValueError("GEOMETRY") from exc
    return replace(program, geometry=live, operations=tuple(
        replace(op, collision="UNCHECKED", gauge_sample={}, setup={}) for op in program.operations))


def project(payload, session, *, validated_native_geometry=False):
    if "bcode" not in payload:
        return payload
    from .storage import migrate
    program = migrate(loads(payload["bcode"]),session)
    require("folding_brake" not in program.options, "Folding program belongs to the folding brake command")
    require(bool(program.geometry), "B-Code · GEOMETRY")
    program = _migrate_legacy_geometry(program, session, validated_native_geometry)
    prepare_timeline(session, program)
    resolve_settings(program)
    # The same model-dependent coordinate constraints as standalone Apply.
    meta, model = program_machine(program)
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
    tooling.update(program_meta=meta, backgauge=model.to_dict() if model else None)
    if program.clamps:
        tooling["clamps"] = program.clamps
    stations = {s.name: s for s in program.stations}
    rows = {}
    for op in ops:
        saved = tooling.get("operations", {}).get(op.id)
        layout = stations.get(op.station)
        refs = subset(program.tool_refs, op, layout)
        if layout is not None:
            upper, lower = layout.active("punch")[0], layout.active("die")[0]
            ids_by_kind = {"punch": upper.tool, "die": lower.tool}
            reverse, pinned, virtual = upper.reverse, True, False
        else:
            ids_by_kind = {"punch": op.punch, "die": op.die}
            reverse, pinned, virtual = op.reverse, op.pinned, op.virtual
        # Older programs retain their original native bindings. New programs
        # can restore implicit/default operations from the authoritative B-Code.
        bound = {kind: refs.get(kind, {}).get(ids_by_kind[kind]) for kind in ("punch", "die")}
        if not any(ids_by_kind.values()) and layout is None:
            # The geometry-bound program records the absence of tooling.
            # Keep it explicit, even when the envelope has global defaults.
            rows[op.id] = dict(punch=None, die=None, length_mm=None,
                               pinned=False, virtual=op.virtual)
            if not op.lock_rotation:
                rows[op.id]["automatic_loading"] = bool(op.rotate)
            continue
        if saved is None and not all(bound.values()):
            require(not pinned, op.id + " · missing assignment")
            continue
        row = dict(saved or {})
        for kind in ("punch", "die"):
            if saved is not None:
                require((row.get(kind) or {}).get("id", "") == ids_by_kind[kind],
                        op.id + " · " + kind)
            if bound[kind] is not None:
                row[kind] = bound[kind]
        for field in ("station", "station_refs", "supported_stock", "punch_layout", "automatic_loading"):
            row.pop(field, None)
        row.update(pinned=pinned, punch_reversed=reverse, virtual=virtual,
                   length_mm=op.length, die_length_mm=op.die_length)
        if op.station:
            row["station"] = stations[op.station].to_dict()
            if refs:
                row["station_refs"] = refs
            elif saved is not None and saved.get("station_refs"):
                row["station_refs"] = saved["station_refs"]
        for field in ("supported_stock", "punch_layout"):
            if field in op.segments:
                row[field] = op.segments[field]
        if not op.lock_rotation:
            row["automatic_loading"] = bool(op.rotate)
        rows[op.id] = row
    tooling["operations"] = rows
    return dict(payload, bcode=dumps(program), order=order, simulation=simulation, tooling=tooling,
                bcode_loading={op.id: bool(op.rotate) for op in ops if not op.lock_rotation})
