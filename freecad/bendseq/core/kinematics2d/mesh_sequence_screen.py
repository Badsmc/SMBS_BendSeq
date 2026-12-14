"""Time-budgeted triangle surface screen for the press-cycle poses."""
from copy import copy
from dataclasses import dataclass
from math import isfinite, ceil
from time import perf_counter

from .press_cycle import CyclePhase
from .preview_mesh_3d import build_sheet_preview_faces


class MeshBudgetExpired(Exception):
    pass


def _bounds(points):
    return tuple((min(axis), max(axis)) for axis in zip(*points))


def _overlaps(a, b):
    return all(lo <= end and start <= hi for (lo, hi), (start, end) in zip(a, b))


def _sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _cross(a, b):
    x, y, z = a
    u, v, w = b
    return y*w-z*v, z*u-x*w, x*v-y*u


def _pierces(start, end, triangle):
    """Transverse crossing of the triangle interior by the open segment."""
    a, b, c = triangle
    ab, ac = _sub(b, a), _sub(c, a)
    direction = _sub(end, start)
    h = _cross(direction, ac)
    det = _dot(ab, h)
    if abs(det) <= 1e-10:
        return False
    offset = _sub(start, a)
    u = _dot(offset, h) / det
    q = _cross(offset, ab)
    v = _dot(direction, q) / det
    t = _dot(ac, q) / det
    eps = 1e-7
    return eps < t < 1-eps and u > eps and v > eps and u+v < 1-eps


@dataclass(frozen=True)
class _Node:
    bounds: tuple
    entries: tuple = ()
    children: tuple = ()


def _tree(entries, check_budget):
    check_budget()
    bounds = tuple(
        (min(box[i][0] for box, _ in entries), max(box[i][1] for box, _ in entries))
        for i in range(3)
    )
    if len(entries) <= 8:
        return _Node(bounds, tuple(entries))
    axis = max(range(3), key=lambda i: bounds[i][1] - bounds[i][0])
    ordered = sorted(entries, key=lambda entry: sum(entry[0][axis]))
    mid = len(ordered) // 2
    return _Node(bounds, children=(
        _tree(ordered[:mid], check_budget), _tree(ordered[mid:], check_budget),
    ))


def _crosses_tool(triangle, tree, ram_z, check_budget):
    # Only the punch translates. Query its original mesh in local coordinates.
    triangle = tuple((x, y, z-ram_z) for x, y, z in triangle)
    bounds = _bounds(triangle)
    stack = [tree]
    while stack:
        check_budget()
        node = stack.pop()
        if not _overlaps(bounds, node.bounds):
            continue
        stack.extend(node.children)
        for other_bounds, other in node.entries:
            if not _overlaps(bounds, other_bounds):
                continue
            for edges, target in ((triangle, other), (other, triangle)):
                if any(_pierces(edges[i-1], point, target) for i, point in enumerate(edges)):
                    return True
    return False


def native_tool_meshes(tooling, virtual_length, check_budget=lambda: None):
    """Load the same machine-space CAD mesh for collision screening and display.

    The punch mesh is at ram Z=0. Both consumers apply the saved ram height
    as a translation, with no modification of the die.
    """
    from .native_tool_loader import load_native_die, load_native_punch
    from .physical_validation_25d import _source_path
    from .tooling_assembly import native_section_options

    for kind, load in (("punch", load_native_punch), ("die", load_native_die)):
        check_budget()
        path = _source_path(getattr(tooling, kind))
        if path is None:
            raise ValueError("No verified FCStd for " + kind)
        tool = load(path, virtual_length_mm=virtual_length, **native_section_options(tooling, kind))
        check_budget()
        vertices, facets = tool.machine_shape.tessellate(0.1)
        check_budget()
        points = [(float(v.x), float(v.y), float(v.z)) for v in vertices]
        if not facets or not all(isfinite(c) for p in points for c in p):
            raise ValueError("Invalid tooling mesh: " + kind)
        yield kind, tool, tuple(tuple(points[i] for i in facet) for facet in facets)


def _native_tool_trees(tooling, virtual_length, check_budget):
    return {
        kind: (tool, _tree([(_bounds(t), t) for t in triangles], check_budget))
        for kind, tool, triangles in native_tool_meshes(tooling, virtual_length, check_budget)
    }


def _panel_meshes(session, state, check_budget):
    """Tessellate rigid CAD panels once, preserving their through holes."""
    panel_build = getattr(session, "panel_build", None)
    faces = getattr(panel_build, "panel_faces", ())
    panels = getattr(panel_build, "panels", ())
    if not faces or not panels:
        return {}
    import FreeCAD as App
    from .native_bend_solid_3d import _source_panel_prism

    thickness = state.ordered_bends[0].bend_zone.thickness_mm
    meshes = {}
    for panel, face in zip(panels, faces):
        check_budget()
        solid = _source_panel_prism(panel.panel_id, face, thickness, App)
        vertices, facets = solid.tessellate(0.1)
        check_budget()
        if not facets:
            raise ValueError("Empty mesh for panel " + panel.panel_id)
        points = tuple((float(v.x), float(v.y), float(v.z)) for v in vertices)
        meshes[panel.panel_id] = (points, facets)
    if set(meshes) != set(state.graph.panels):
        raise ValueError("Mesh panel geometry does not match the workpiece")
    return meshes


def _sheet_triangles(session, cycle, panel_meshes, placement):
    """Return collision triangles from the exact mesh used by the live preview.

    The simulation and Mesh must not tessellate the same sheet through two
    independent CAD/GUI paths. build_sheet_preview_faces owns panel, bend-zone,
    hole-aware panel tessellation and the machine-placement transform for both.
    OCC source solids remain reserved for narrow-phase collision confirmation.
    """
    from freecad.bendseq.ui.tool_cap_triangulation import triangulate_tool_cap

    state = cycle.sequence.fold_state
    faces = build_sheet_preview_faces(
        state, session.panel_vertices_xy,
        cycle.active_bend_id, None,
        machine_placement=placement,
        panel_meshes=getattr(session.unfold_data, "panel_meshes", None),
    )
    for face in faces:
        vertices = tuple((depth, -s, z) for s, depth, z in face.vertices)
        if len(vertices) <= 4 and face.kind not in ("panel_top", "panel_bottom"):
            indices = ((0, i, i+1) for i in range(1, len(vertices)-1))
        elif len(vertices) == 3:
            indices = ((0, 1, 2),)
        else:
            normal = max(
                (_cross(_sub(vertices[i], vertices[0]), _sub(vertices[i+1], vertices[0]))
                 for i in range(1, len(vertices)-1)),
                key=lambda v: _dot(v, v),
            )
            axis = max(range(3), key=lambda i: abs(normal[i]))
            axes = [i for i in range(3) if i != axis]
            indices = triangulate_tool_cap(
                tuple((p[axes[0]], 0., p[axes[1]]) for p in vertices)
            )
        for triple in indices:
            yield face.identifier, tuple(vertices[i] for i in triple)


def _confirm_crossing(session, state, component, placement, tool_shape, prisms, check_budget, end_zone_length=None, min_overlap_mm3=1e-4):
    """Measure common volume only for the component flagged by Mesh."""
    import FreeCAD as App

    from .native_bend_solid_3d import (
        _apply_rigid_transform, _source_panel_prism, build_bend_zone_solid,
    )
    from .native_collision_3d import (
        _evaluate_common_volume, classify_punch_overlap_zones,
        PunchCollisionZoneClassification,
    )

    check_budget()
    if component in state.bends:
        shape = build_bend_zone_solid(state, component, segments=64).shape
        shape = _apply_rigid_transform(shape, placement, App)
    else:
        prism = prisms.get(component)
        if prism is None:
            panel_build = session.panel_build
            face = next(face for panel, face in zip(panel_build.panels, panel_build.panel_faces)
                        if panel.panel_id == component)
            thickness = state.ordered_bends[0].bend_zone.thickness_mm
            prism = _source_panel_prism(component, face, thickness, App, prisms)
        world_shape = _apply_rigid_transform(prism, state.transforms[component], App)
        shape = _apply_rigid_transform(world_shape, placement, App)
    check_budget()
    volume, bounds, common = _evaluate_common_volume(
        shape, tool_shape, include_bbox=True, include_shape=True,
    )
    conditional = False
    if end_zone_length is not None and volume > min_overlap_mm3:
        check_budget()
        zones = classify_punch_overlap_zones(
            shape, tool_shape, end_zone_length, _precomputed_common=common,
        )
        conditional = zones.classification is PunchCollisionZoneClassification.END_ZONE_ONLY
    return volume, bounds, conditional, shape, tool_shape, common


def _is_forming_contact_sliver(kind, phase, component, active_bend, volume, bounds, *, fraction):
    """Recognize only sub-micron forming contact on the active bend at the punch."""
    return (
        kind == "punch"
        and (phase is CyclePhase.BENDING
             or (phase is CyclePhase.RETRACT and fraction == 0.0))
        and component == active_bend
        and 0.0 < volume <= 0.001
        and bounds is not None
        and 0.0 <= bounds["zmax"] - bounds["zmin"] <= 0.001
    )


def _clone_cycle_for_mesh(
    preview_cycle, sequence, tooling, layouts, *, panel_vertices_xy=None,
):
    """Clone playback policy while isolating all mutable Mesh inputs.

    The live simulation remains the authority for machine pose. Mesh reuses
    its configured controller (including operation orientation and rear-frame
    policy), but its cross-section provider must read the isolated FoldState,
    never the mutable GUI session being previewed.
    """
    cycle = copy(preview_cycle)
    cycle.sequence = sequence
    cycle.tooling = tooling
    cycle.operation_setup = layouts
    cycle.loading_orientation_by_bend = dict(
        getattr(preview_cycle, "loading_orientation_by_bend", {}) or {}
    )
    cycle.assisted_retract_preview_bends = set(
        getattr(preview_cycle, "assisted_retract_preview_bends", ()) or ()
    )
    cycle.operation_tooling_assignments = dict(
        getattr(preview_cycle, "operation_tooling_assignments", {}) or {}
    )
    cycle.operation_tooling_identities = dict(
        getattr(preview_cycle, "operation_tooling_identities", {}) or {}
    )

    # Freeze the exact per-operation rear-frame inputs used when Mesh starts.
    # This prevents a live UI callback from changing the loading side halfway
    # through a collision run.
    frame_provider = getattr(preview_cycle, "loading_rear_frame_for_step", None)
    if callable(frame_provider):
        frame_snapshot = {
            index: frame_provider(index)
            for index in range(len(sequence.operation_steps))
        }
        cycle.loading_rear_frame_for_step = (
            lambda index, frames=frame_snapshot: frames.get(int(index))
        )

    # Derived section data must follow the cloned FoldState that Mesh mutates
    # while sampling bends. Reusing the live session callback mixes two states.
    if panel_vertices_xy is not None:
        def isolated_cross_section():
            return sequence.fold_state.cross_section_2d(
                cycle.active_bend_id, panel_vertices_xy, segments=16,
            )
        cycle._cross_section_provider = isolated_cross_section

    # A Mesh run always starts from the committed sequence's initial state.
    # Per-operation loops set the phase, ram position and fold angle explicitly.
    cycle.phase = CyclePhase.IDLE
    cycle.initial_feed_progress = 0.0
    cycle.transfer_progress = 0.0
    cycle.transfer_3d = None
    cycle.transfer_fault = None
    cycle.transfer_feed_mm = 0.0
    cycle.transfer_target_feed_mm = 0.0
    cycle.transfer_lift_mm = 0.0
    cycle.transfer_rotation_deg = 0.0
    cycle._manual_preview_active = False
    return cycle


def screen_mesh_sequence(session, preview_cycle, order, *, budget_seconds=60.0, min_overlap_mm3=1e-4,
                         progress=None, on_collision=None, mounted_meshes=None,
                         station_ids=None, operation_tool_meshes=None,
                         trace=lambda *a, **k: None, native_scene=None):
    """Check sampled surfaces using the same press-cycle pose and native meshes.

    With installed station meshes, every punch shares ram Z, all dies stay
    fixed, and every component is tested even at inactive stations. No transfer
    or continuous motion, machine body, clamp or gauge clearance is implied.
    """
    order = tuple(order)
    if (mounted_meshes is None) != (station_ids is None):
        raise ValueError("Station meshes and assignment IDs must be supplied together")
    if station_ids is not None and operation_tool_meshes is not None:
        raise ValueError("Station and per-operation tooling cannot be combined")
    if operation_tool_meshes is not None:
        if (not isinstance(operation_tool_meshes, dict)
                or set(operation_tool_meshes) != set(order)
                or preview_cycle.operation_setup is None
                or len(preview_cycle.operation_setup) != len(order)):
            raise ValueError("Per-operation tool meshes do not match the simulation order")
        for operation_id, pair in operation_tool_meshes.items():
            if not isinstance(pair, dict) or set(pair) != {"punch", "die"}:
                raise ValueError(f"{operation_id}: both punch and die meshes are required")
            if any(not isinstance(value, tuple) or len(value) != 2 or not value[1]
                   for value in pair.values()):
                raise ValueError(f"{operation_id}: assigned tool mesh is empty or invalid")
    if station_ids is not None:
        station_ids = tuple(station_ids)
        if (len(station_ids) != len(order) or preview_cycle.operation_setup is None
                or len(preview_cycle.operation_setup) != len(order)):
            raise ValueError("Station Mesh operation configuration mismatch")
    start = perf_counter()

    def check_budget():
        if perf_counter() - start >= budget_seconds:
            raise MeshBudgetExpired

    sequence = copy(preview_cycle.sequence)
    sequence.fold_state = copy(sequence.fold_state)
    sequence.reset()
    tooling = copy(preview_cycle.tooling)
    tool_cache = {}
    finished, findings, unresolved = [], [], []
    unconfirmed_crossings = 0
    forming_contact_slivers = []
    conditional_findings = []
    panel_prisms = {}
    samples = 0
    transfer_samples = 0
    reason = ""
    try:
        layouts = None if preview_cycle.operation_setup is None else tuple(
            (copy(t), midpoint) for t, midpoint in preview_cycle.operation_setup)
        # Preserve the live controller's complete machine-pose contract.
        # Only sequence, FoldState and operation tooling are isolated for Mesh;
        # orientation maps, rear-frame providers and policy callbacks are shared
        # unchanged with the simulation.
        cycle = _clone_cycle_for_mesh(
            preview_cycle, sequence, tooling, layouts,
            panel_vertices_xy=getattr(session, "panel_vertices_xy", None),
        )
        installed = None
        operation_installed = None
        if operation_tool_meshes is not None:
            operation_installed = {}
            for operation_id, pair in operation_tool_meshes.items():
                operation_installed[operation_id] = {}
                for kind, (tool, triangles) in pair.items():
                    check_budget()
                    operation_installed[operation_id][(None, kind)] = (
                        tool, _tree([(_bounds(t), t) for t in triangles], check_budget)
                    )
            trace("OPERATION_TOOL_BVHS_READY", operations=list(operation_installed))
        if station_ids is not None:
            installed = {}
            for sid, kind, tool, triangles in mounted_meshes:
                check_budget()
                if not sid or kind not in ("punch", "die") or not triangles or (sid, kind) in installed:
                    raise ValueError("Invalid or duplicate installed station mesh")
                installed[sid, kind] = (tool, _tree([(_bounds(t), t) for t in triangles], check_budget))
            if (not installed or any((sid, kind) not in installed
                    for sid in set(station_ids) | {k[0] for k in installed}
                    for kind in ("punch", "die"))):
                raise ValueError("Incomplete installed station meshes")
            trace("BVH_READY", tools=[dict(station=sid, kind=kind) for sid,kind in installed])
        # Broad-phase sheet triangles now come from the same
        # build_sheet_preview_faces() geometry as Coin3D. Native OCC solids are
        # still built only for narrow-phase confirmation of a candidate hit.
        for index, operation_id in enumerate(order):
            check_budget()
            sequence.select_operation(index)
            bend_id = cycle.active_bend_id
            if operation_id != sequence.active_operation_id:
                raise ValueError("Mesh sequence does not match the simulation order")
            if progress is not None:
                progress(index, len(order), operation_id)
            cycle._sync_bounds_and_orientation_for_active_bend()
            bend = sequence.fold_state.bends[bend_id]
            points = bend.axis_xyz
            length = sum((a-b)**2 for a,b in zip(*points))**0.5
            active_station = station_ids[index] if station_ids is not None else None
            if installed is not None:
                tools = installed
            elif operation_installed is not None:
                tools = operation_installed[operation_id]
            else:
                virtual_length = length if tooling.match_active_bend_length else None
                if virtual_length not in tool_cache:
                    tool_cache[virtual_length] = _native_tool_trees(tooling, virtual_length, check_budget)
                tools = {(None, kind): value for kind,value in tool_cache[virtual_length].items()}
            active_tooling = cycle.tooling
            assignment = getattr(cycle, "operation_tooling_assignments", {}).get(operation_id)
            tooling_identity = getattr(cycle, "operation_tooling_identities", {}).get(operation_id)
            trace("OPERATION_STARTED", operation=operation_id, active_station=active_station,
                  punch_tool_id=getattr(getattr(active_tooling, "punch", None), "tool_id", None),
                  die_tool_id=getattr(getattr(active_tooling, "die", None), "tool_id", None),
                  tooling_identity=tooling_identity,
                  tool_count=len(tools), bend=bend_id, midpoint_xm=(
                      layouts[index][1] if layouts is not None else None))
            start_angle = cycle.current_angle_deg
            target = cycle.target_angle_deg
            fractions = (0., .25, .5, .75, 1.)
            phases = (CyclePhase.APPROACH, CyclePhase.BENDING, CyclePhase.RETRACT)
            if station_ids is not None and index+1 < len(order):
                phases += (CyclePhase.TRANSFER,)
            reported = set()
            conditional_reported = set()
            confirmed = {}
            last_pose = last_triangles = None
            for phase in phases:
                phase_fractions = fractions
                if phase is CyclePhase.TRANSFER:
                    check_budget()
                    cycle.phase = CyclePhase.STEP_COMPLETE
                    cycle.ram_z_mm = cycle.upper_z_mm
                    cycle._begin_workpiece_transfer()
                    path = cycle.transfer_3d
                    if path is None or cycle.phase is not CyclePhase.TRANSFER:
                        raise ValueError("Station transfer trajectory unavailable")
                    segments = max(8, ceil(path.translation_distance_mm/25),
                                   ceil(path.angular_displacement_deg/10))
                    if segments > 128:
                        raise ValueError("Station transfer sampling limit exceeded")
                    phase_fractions = tuple(i/segments for i in range(segments+1))
                    trace("TRANSFER_STARTED", operation=operation_id,
                          from_station=active_station, to_station=station_ids[index+1],
                          duration_s=path.duration_s, sample_count=len(phase_fractions),
                          translation_mm=path.translation_distance_mm,
                          rotation_deg=path.angular_displacement_deg)
                for fraction in phase_fractions:
                    check_budget()
                    cycle.phase = phase
                    if phase is CyclePhase.TRANSFER:
                        cycle.transfer_progress = fraction
                        cycle.ram_z_mm = cycle.upper_z_mm
                    elif phase is CyclePhase.APPROACH:
                        cycle.ram_z_mm = cycle.upper_z_mm + fraction*(cycle.contact_z_mm-cycle.upper_z_mm)
                    elif phase is CyclePhase.RETRACT:
                        cycle.ram_z_mm = cycle.bottom_z_mm + fraction*(cycle.upper_z_mm-cycle.bottom_z_mm)
                    else:
                        angle = start_angle + fraction*(target-start_angle)
                        sequence.fold_state.set_angle(bend_id, angle)
                        cycle.ram_z_mm = cycle.contact_z_mm - cycle.coupled_kinematics.stroke_for_angle(abs(angle))
                    placement = cycle.current_workpiece_placement_3d()
                    cycle_mode = getattr(cycle, "execution_mode", None)
                    reverse_axis_resolver = getattr(
                        cycle, "_loading_reverse_axis_for_step", None
                    )
                    reverse_axis = (
                        reverse_axis_resolver(getattr(cycle.sequence, "active_index", 0))
                        if callable(reverse_axis_resolver) else None
                    )
                    trace(
                        "WORKPIECE_MACHINE_POSE",
                        operation=operation_id, bend=bend_id,
                        phase=phase.value, fraction=fraction,
                        angle_deg=cycle.current_angle_deg,
                        execution_mode=getattr(
                            cycle_mode, "value", str(cycle_mode or "UNKNOWN")
                        ),
                        coupled_kinematics=(
                            getattr(cycle, "coupled_kinematics", None) is not None
                        ),
                        reverse_axis=reverse_axis,
                        rear_frame_applied=(
                            cycle._loading_rear_frame(
                                getattr(cycle.sequence, "active_index", 0)
                            ) is not None
                        ),
                        rotation=placement.rotation,
                        translation=placement.translation,
                    )
                    pose = (cycle.current_angle_deg, placement)
                    if pose != last_pose:
                        triangles = []
                        for item in _sheet_triangles(session, cycle, None, placement):
                            check_budget()
                            triangles.append(item)
                        last_pose, last_triangles = pose, triangles
                    tested = set()
                    tool_shapes = {}
                    for component, triangle in last_triangles:
                        check_budget()
                        for (sid, kind), (tool, tree) in tools.items():
                            pair = sid, kind, component, phase is CyclePhase.TRANSFER
                            if pair in tested or pair in reported:
                                continue
                            ram_z = cycle.ram_z_mm if kind == "punch" else 0.0
                            if not _crosses_tool(triangle, tree, ram_z, check_budget):
                                continue
                            tested.add(pair)
                            key = pair, pose, ram_z
                            hit = {
                                "operation": operation_id, "bend": bend_id,
                                "phase": phase.value, "fraction": fraction,
                                "tool": kind, "component": component,
                                "ram_z_mm": cycle.ram_z_mm, "angle_deg": cycle.current_angle_deg,
                                "punch_tool_id": getattr(getattr(active_tooling, "punch", None), "tool_id", None),
                                "die_tool_id": getattr(getattr(active_tooling, "die", None), "tool_id", None),
                                "tooling_identity": tooling_identity,
                            }
                            if station_ids is not None:
                                hit.update(station=sid, active_station=active_station,
                                           neighboring_station=sid != active_station)
                            try:
                                if key not in confirmed:
                                    if (sid, kind) not in tool_shapes:
                                        from .native_tool_loader import set_punch_ram_z

                                        tool_shapes[sid, kind] = (
                                            set_punch_ram_z(tool, ram_z).machine_shape
                                            if kind == "punch" else tool.machine_shape
                                        )
                                    confirmed[key] = _confirm_crossing(
                                        session, sequence.fold_state, component, placement,
                                        tool_shapes[sid, kind], panel_prisms, check_budget,
                                        min_overlap_mm3=min_overlap_mm3,
                                        end_zone_length=(
                                            active_tooling.end_zone_length_mm
                                            if station_ids is None and kind == "punch" and active_tooling.allow_end_zone_collision
                                            else None
                                        ),
                                    )
                                    check_budget()
                                volume, bounds, conditional, component_shape, tool_shape, common = confirmed[key]
                            except MeshBudgetExpired:
                                raise
                            except Exception as exc:
                                unresolved.append({**hit, "reason": str(exc)})
                                trace("CONFIRMATION_ERROR", hit=hit, error=str(exc))
                                continue
                            if sid == active_station and volume > min_overlap_mm3 and _is_forming_contact_sliver(
                                kind, phase, component, bend_id, volume, bounds, fraction=fraction,
                            ):
                                forming_contact_slivers.append({
                                    **hit, "occ_overlap_volume_mm3": volume,
                                    "overlap_bbox_xyz_mm": bounds,
                                })
                            elif volume > min_overlap_mm3:
                                result = {
                                    **hit,
                                    "occ_overlap_volume_mm3": volume,
                                    "overlap_bbox_xyz_mm": bounds,
                                    "sampled_machine_pose": {
                                        "angles_deg": dict(sequence.fold_state.angles),
                                        "rotation": placement.rotation,
                                        "translation": placement.translation,
                                    },
                                }
                                if conditional:
                                    if pair not in conditional_reported:
                                        conditional_findings.append(result)
                                        conditional_reported.add(pair)
                                else:
                                    if on_collision is not None:
                                        on_collision(result, component_shape, tool_shape, common)
                                    findings.append(result)
                                    trace("COLLISION", hit=result)
                                    reported.add(pair)
                            else:
                                unconfirmed_crossings += 1
                    if native_scene is not None:
                        # AABB/common-volume supplement for exact component
                        # pairs missed by the mesh surface-crossing trigger.
                        extra = native_scene.sample(cycle,placement,operation_id,active_station,
                            phase,fraction,min_overlap_mm3,tested|reported,check_budget)
                        findings.extend(extra["findings"])
                        unresolved.extend(extra["unresolved"])
                        forming_contact_slivers.extend(extra["slivers"])
                    samples += 1
                    if phase is CyclePhase.TRANSFER:
                        transfer_samples += 1
                    if station_ids is not None:
                        trace("SAMPLE", operation=operation_id, active_station=active_station,
                              phase=phase.value, fraction=fraction, ram_z_mm=cycle.ram_z_mm,
                              angles_deg=dict(sequence.fold_state.angles),
                              rotation=placement.rotation, translation=placement.translation,
                              triangle_count=len(last_triangles), findings=len(findings))
            if station_ids is not None and index+1 < len(order):
                trace("TRANSFER_FINISHED", operation=operation_id, next_operation=order[index+1],
                      total_transfer_samples=transfer_samples)
                cycle.transfer_progress = 0.0
                cycle.transfer_3d = None
            finished.append(operation_id)
            trace("OPERATION_FINISHED", operation=operation_id, samples=samples)
    except MeshBudgetExpired:
        reason = "TIME_BUDGET"
    except Exception as exc:
        import traceback
        reason = f"{type(exc).__name__}: {exc}"
        trace("ERROR", error=reason, traceback=traceback.format_exc())
    return {
        "completed": finished, "pending": list(order[len(finished):]),
        "findings": findings, "unresolved": unresolved,
        "forming_contact_slivers": forming_contact_slivers,
        "conditional_findings": conditional_findings,
        "mesh_crossings_without_occ_penetration": unconfirmed_crossings,
        "samples": samples, "reason": reason,
        "elapsed_seconds": perf_counter()-start,
        **({"scope": "ALL_MOUNTED_TOOLS_SAMPLED_OPERATIONS_AND_TRANSFERS",
            "transfer_samples": transfer_samples,
            "unchecked": (list(native_scene.unchecked) if native_scene is not None else
                         ["CONTINUOUS_MOTION", "CLAMPS", "BACKGAUGE",
                          "MACHINE_BODY", "SIMULTANEOUS_GROUPED_FORMING", "TOOL_TOOL_CONTACT",
                          "CONTAINMENT_WITHOUT_SURFACE_CROSSING"]),
            "native_scene_checked": native_scene is not None}
           if station_ids is not None else
           ({"scope": "PER_OPERATION_TOOLING_SAMPLED",
             "native_machine_scene_checked": native_scene is not None,
             "unchecked": list(dict.fromkeys(
                 ["CONTINUOUS_MOTION", "INTER_OPERATION_TRANSFER",
                  "BACKGAUGE_MOTION", "TOOL_TOOL_CONTACT",
                  "CONTAINMENT_WITHOUT_SURFACE_CROSSING"]
                 + (list(native_scene.unchecked) if native_scene is not None else
                    ["CLAMPS", "MACHINE_BODY"])
             ))}
            if operation_tool_meshes is not None else {})),
    }
