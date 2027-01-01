"""Project the live, checked operation list onto the portable program model."""
import json
from hashlib import sha256
from dataclasses import replace

from .model import Program, Operation
from .validator import validate, require


def legacy_signature(session, *, canonical_rings=True):
    bends = session.fold_state.bends
    contour = {k: [[float(x), float(y)] for x,y in vs] for k,vs in session.panel_vertices_xy.items()}
    lines = {k: (b.axis_xyz, b.bend_zone.inner_radius_mm, session.controller.target_for(k))
             for k,b in bends.items()}
    geometry = [contour, lines]
    meshes = getattr(getattr(session,"unfold_data",None),"panel_meshes",{})
    if meshes:
        # Distinguish manual imports with identical outlines but different cutouts.
        holes = {key:rings[1:] for key,(_,rings) in meshes.items() if len(rings)>1}
        if holes:
            geometry.append(holes)
    if canonical_rings and getattr(getattr(session, "unfold_data", None), "compact", False):
        from ..integration.manual_project import stable_ring
        geometry[0] = {key: stable_ring(ring) for key, ring in contour.items()}
        if len(geometry) > 2:
            geometry[2] = {key: sorted(map(stable_ring, rings)) for key, rings in holes.items()}
    data = json.dumps(geometry, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(data.encode()).hexdigest()


def stable_number(value):
    """Match the native manifest's 1e-8 mm/degree numeric precision."""
    return round(float(value), 8) or 0.


def signature(session):
    """Versioned, stable geometry fingerprint independent of OCC vertex order."""
    from ..integration.manual_project import stable_ring
    bends = session.fold_state.bends
    contour = {k: stable_ring(vs) for k, vs in session.panel_vertices_xy.items()}
    lines = {}
    for key, bend in bends.items():
        zone = bend.bend_zone
        lines[key] = (
            tuple(tuple(map(stable_number, point)) for point in bend.axis_xyz),
            stable_number(zone.inner_radius_mm),
            stable_number(session.controller.target_for(key)),
            stable_number(zone.thickness_mm),
            stable_number(zone.k_factor_ansi),
            stable_number(zone.bend_allowance_mm),
        )
    meshes = getattr(getattr(session, "unfold_data", None), "panel_meshes", {})
    holes = {key: sorted(map(stable_ring, rings[1:]))
             for key, (_, rings) in meshes.items() if len(rings) > 1}
    data = json.dumps([contour, lines, holes], sort_keys=True,
                      separators=(",", ":"), allow_nan=False)
    return "v2:" + sha256(data.encode()).hexdigest()


def _observed(panel,index):
    # A sampled setup is evidence, never an implicit override of automatic positioning.
    if not getattr(panel.backgauge_model, "cad_geometry_enabled", False):
        return {}, ""
    result = panel._backgauge_preview_position(index)
    if not result or result[0] is None:
        return {}, str(result[1] or "") if result else ""
    stop = result[0]
    stations = panel._gauge_stations_for_index(index)
    return dict(X=stop.s_mm, R=stop.z_mm, **dict(zip(("Z1","Z2"),stations))), str(result[1] or "")


def generate(panel, *, resolved=None, proof=None):
    from .runtime import machine_settings
    from .setup_snapshot import snapshot, collision_rows
    from .tool_references import capture, ToolBindingError
    from ..commands.operation_storage import assignment_settings, UnavailablePair
    session = panel.session
    table = resolved if resolved is not None else getattr(panel,"_station_tools",panel._operation_tools)()
    cycle, clamps = machine_settings(panel)
    from .workspace import current_proof
    proof = current_proof(panel) if proof is None else proof
    contacts = collision_rows(panel) if proof else {}
    checked = getattr(panel, "_operation_checks", {}) if proof else {}
    if getattr(panel,"_collision_preview_tools",None):
        checked, contacts = {}, {}
    previous = {}
    row_cache = {}
    refs, ref_memo, ref_files = {}, {}, {}
    rotations = panel._effective_operation_orientation_map()
    extra = getattr(panel, "_program_meta", {})
    steps, layouts = [], {}
    for index,step in enumerate(session.controller.operation_steps):
        op, bid = step.operation_id, step.bend_id
        setup = table.get(op, panel.tooling_setup)
        require(not isinstance(setup, UnavailablePair), op+" · missing stock")
        key = (id(setup), op in panel._operation_overrides)
        if key not in row_cache:
            row_cache[key] = assignment_settings(setup, key[1])
            capture((setup.punch, setup.die, *getattr(getattr(setup, "station_layout", None), "profiles", ())),
                    refs, ref_memo, ref_files)
        row = row_cache[key]
        station = ""
        if getattr(setup, "station_layout", None):
            layout = setup.station_layout.layout
            station = layout.name
            if station in layouts and layouts[station] != layout:
                station += " · " + op
                require(station not in layouts, "Duplicate STATION")
                layout = replace(layout, name=station)
            layouts[station] = layout
        checks = checked.get(op)
        lock = op in panel._manual_operation_orientation_overrides or bid in panel._manual_orientation_overrides
        gauge,note = _observed(panel,index)
        details = snapshot(session.fold_state.bends[bid],setup,clamps,previous.get(bid,0.),
                           step.target_angle_deg,gauge,contacts.get(op,[]) if checks else [])
        if checks:
            details["check_note"] = str(checks[1])
            details["motion"] = getattr(panel,"_bcode_motion",{}).get(op,[])
        details["gauge_note"] = note
        details["flip_transition"] = bool(steps and (steps[-1].angle<0)!=(step.target_angle_deg<0))
        previous[bid] = step.target_angle_deg
        steps.append(Operation(
            id=op, bend=bid, angle=step.target_angle_deg, stage=step.kind,
            rotate=180 if rotations.get(op, rotations.get(bid)) else 0, lock_rotation=lock,
            rear_frame=op in panel._fast_advisory_orientation_keys,
            punch=str(setup.punch.tool_id) if setup.punch is not None else "",
            die=str(setup.die.tool_id) if setup.die is not None else "",
            reverse=row["punch_reversed"], station=station, pinned=row["pinned"],
            length=row["length_mm"], die_length=row["die_length_mm"], virtual=row["virtual"],
            segments={k:row[k] for k in ("punch_layout","supported_stock") if k in row},
            gauge_sample=gauge, setup=details,
            axes=dict(extra.get("axes",{}).get(op,{})), collision=str(checks[0]) if checks else "UNCHECKED"))
    zone = next(iter(session.fold_state.bends.values())).bend_zone
    options = {}
    if isinstance(getattr(panel, "_operation_weights", None), dict):
        options["operation_weights"] = dict(panel._operation_weights)
    if hasattr(panel, "retract_warning_checkbox"):
        options["retract_warning"] = panel.retract_warning_checkbox.isChecked()
    # An edit unrelated to tooling must not silently bless changed assets of
    # the same live profile objects. Explicit tool reselection binds new objects.
    prior_session, prior_refs, token = getattr(panel, "_bcode_profile_bindings", (None, {}, None))
    if prior_session is not session:
        token = object()
    else:
        for key, (profile, ref) in ref_memo.items():
            prior = prior_refs.get(key)
            inherited = getattr(profile, "_bendseq_bcode_binding", None)
            if ((prior is not None and prior[0] is profile and prior[1] != ref)
                    or (isinstance(inherited, tuple) and inherited[0] is token and inherited[1] != ref)):
                raise ToolBindingError("Missing or modified profile: " + ref["id"] + " · reselect tool")
    program = validate(Program(tuple(steps), tuple(layouts.values()), thickness=zone.thickness_mm,
                            kfactor=zone.k_factor_ansi, material=extra.get("material",""),
                            options=options, tool_refs=refs, cycle=cycle, clamps=clamps.to_dict() if clamps else {},
                            geometry=signature(session), machine=extra.get("machine","OFFLINE"),
                            gauge=panel.backgauge_model.to_dict() if panel.backgauge_model else {}))
    if proof and checked and getattr(panel,"_path_results",None):
        from .review_history import attach,archive
        program = attach(program,{key:archive(path,hits=len(contacts.get(key,())))
                                  for key,path in panel._path_results.items() if key in checked})
    for profile, ref in ref_memo.values():
        # Mounting copies inherit this private token; fresh library loads do not.
        try:
            profile._bendseq_bcode_binding = token, ref
        except (AttributeError, TypeError):
            pass
    panel._bcode_profile_bindings = session, ref_memo, token
    return program
