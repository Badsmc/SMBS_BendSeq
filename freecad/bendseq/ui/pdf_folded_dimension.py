"""Transfer the gauged material edge to the pose after this operation."""
from math import hypot, isfinite, radians, tan

from ..core.kinematics2d.gauge_preview import gauge_rear_envelope_from_faces
from ..core.kinematics2d.machine_section_3d import slice_polygon_3d_at_x


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _flat_point(transform, world):
    offset = tuple(v - o for v, o in zip(world, transform.translation))
    return tuple(_dot(column, offset) for column in zip(*transform.rotation))


def _on_blank_edge(point, outline):
    """Reject internal panel seams and cutout edges as length references."""
    x, y = point[:2]
    for (ax, ay), (bx, by) in zip(outline, outline[1:] + outline[:1]):
        dx, dy = bx - ax, by - ay
        size = hypot(dx, dy)
        if size > 1e-8:
            along = ((x - ax)*dx + (y - ay)*dy) / size
            across = abs((x - ax)*dy - (y - ay)*dx) / size
            if across <= .02 and -.02 <= along <= size + .02:
                return True
    return False


def locate_gauged_edges(state, outline, faces, placement, gauge, model):
    """Identify the material points at the controlling stop, not the closest bend.

    The contact tolerance checks identity in the preview, not machine
    feasibility. If the stop cannot be tied to the free edge, leave L unknown.
    """
    if gauge.stop is None or not gauge.stations:
        return ()
    wanted_s = gauge.stop.s_mm
    if model is not None and model.automatic:
        wanted_s -= model.edge_clearance_mm
    by_id = {str(panel): panel for panel in state.transforms}
    sheet_edges = tuple(face for face in faces if face.kind == "panel_edge")
    inverse = placement.inverse()
    found = set()
    for x in gauge.stations:
        rear = gauge_rear_envelope_from_faces(faces, x)
        if rear is None or abs(wanted_s - rear[0]) > .05:
            continue
        rear_s, _ = rear
        contact = set()
        for face in sheet_edges:
            panel = by_id.get(face.identifier)
            if panel is None:
                continue
            cut = [(u, s, z) for s, u, z in face.vertices]
            for s, z in slice_polygon_3d_at_x(cut, target_x=x):
                if rear_s - s > 1e-5:
                    continue
                if model is not None and abs(z - gauge.stop.z_mm) > model.height_z_mm/2 + .05:
                    continue
                world = inverse.apply((x, -s, z))
                point = _flat_point(state.transforms[panel], world)
                if _on_blank_edge(point, outline):
                    contact.add((panel, point[:2]))
        if not contact:
            return ()  # A controlling finger is on a bend surface or has no identifiable edge.
        found.update(contact)
    return tuple(found)


def folded_edge_length(state, bend_id, edges):
    """Projected outside dimension to the same edge after the operation.

    Measure along the outer face adjacent to the active bend, from its
    theoretical sharp corner. The saved edge may now be on a different plane.
    """
    bend = state.bends[bend_id]
    zone = bend.bend_zone
    angle = state.angles[bend_id]
    if not edges or zone is None or not 0 < abs(angle) < 180:
        return None
    setback = zone.outer_radius_mm * tan(radians(abs(angle))/2)
    corner_offset = -zone.arc_start_offset(angle) - setback
    z_outer = -zone.thickness_mm if angle > 0 else 0.
    results = set()
    for panel, xy in edges:
        # Follow the same connected flange, even if a remote panel of a
        # non-parallel part crosses the extension of this bend's flat axis.
        moving_side = panel in bend.moving_subtree
        sign = 1 if moving_side == bend.moving_left else -1
        direction = tuple(sign * component for component in zone.left_xy) + (0.,)
        flange = state.transforms[bend.moving_panel if moving_side else bend.fixed_panel]
        along = tuple(_dot(row, direction) for row in flange.rotation)
        corner = flange.point((zone.origin_xy[0] + direction[0]*corner_offset,
                               zone.origin_xy[1] + direction[1]*corner_offset, z_outer))
        edge = state.transforms[panel].point((*xy, z_outer))
        length = _dot(along, (v - c for v, c in zip(edge, corner)))
        if not isfinite(length) or length <= 0:
            return None
        results.add(round(length, 2))
    # Two controlling fingers may identify different values on a taper.
    return results.pop() if len(results) == 1 else None


def folded_length_text(value):
    return "—" if value is None else f"{value:.2f}"
