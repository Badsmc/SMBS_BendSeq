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


def folded_edge_length(state, bend_id, edges, *, references=None):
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
        if references is not None:
            references.append((corner, along, edge))
    # Two controlling fingers may identify different values on a taper.
    return results.pop() if len(results) == 1 else None


def folded_length_text(value):
    return "—" if value is None else f"{value:.2f}"


def gauged_flange_extent(state, bend_id, faces, placement, gauge, model, *, witnesses=None):
    """Trace the controlling section to the active flange's flat coordinates.

    A stop can seat on a previously formed return, not just a cut edge.
    The entire gauged side moves rigidly relative to the active flange for
    this single operation. Its projected extent can therefore be measured
    in the adjoining panel's own frame without treating it as a free edge.
    """
    if model is None or not model.automatic or gauge.stop is None or not gauge.stations:
        return None
    # S may carry a CAD travel warning, but L is a dimension of the sheet.
    # Only use a warned target from CAD, and only if the independent section
    # below still locates the same material extent at the same finger station.
    if (gauge.nominal or gauge.note) and not gauge.from_cad_setup:
        return None
    bend = state.bends[bend_id]
    zone = bend.bend_zone
    if zone is None:
        return None
    wanted_s = gauge.stop.s_mm - model.edge_clearance_mm
    panels = {str(panel): panel for panel in state.transforms}
    inverse = placement.inverse()
    sides = set()
    values = []
    for x in gauge.stations:
        rear = gauge_rear_envelope_from_faces(faces, x)
        if rear is None or abs(wanted_s - rear[0]) > .05:
            continue
        rear_s, _ = rear
        for face in faces:
            cut = [(u, s, z) for s, u, z in face.vertices]
            hits = [(s, z) for s, z in slice_polygon_3d_at_x(cut, target_x=x)
                    if abs(s-rear_s) <= 1e-5]
            if not hits:
                continue
            if face.kind.startswith("panel_"):
                panel = panels.get(face.identifier)
            elif face.kind.startswith("zone_") and face.identifier != str(bend_id):
                other = state.bends.get(face.identifier)
                panel = other.fixed_panel if other is not None else None
            else:
                return None  # The active bend itself is not a flange reference.
            if panel is None:
                return None
            moving_side = panel in bend.moving_subtree
            sides.add(moving_side)
            adjacent = bend.moving_panel if moving_side else bend.fixed_panel
            sign = 1 if moving_side == bend.moving_left else -1
            for s, z in hits:
                point = _flat_point(state.transforms[adjacent], inverse.apply((x, -s, z)))
                values.append(sign * zone.signed_offset(point[:2]))
                if witnesses is not None:
                    witnesses.append((adjacent, sign, point))
    if (len(sides) != 1 or not values or max(values) - min(values) > .05
            or min(values) <= zone.half_width_mm):
        return None
    return max(values)


def formed_flange_extent(state, bend_id, extent):
    """Outside dimension to the gauged extent after this bend."""
    zone = state.bends[bend_id].bend_zone
    angle = state.angles[bend_id]
    if extent is None or zone is None or not 0 < abs(angle) < 180:
        return None
    length = extent + zone.arc_start_offset(angle) + zone.outer_radius_mm * tan(radians(abs(angle))/2)
    return round(length, 2) if isfinite(length) and length > 0 else None

def return_reference(state, bid, witnesses):
    """Follow a return contact through the bend in the adjoining panel frame."""
    zone = state.bends[bid].bend_zone
    adjacent, sign, point = max(witnesses, key=lambda w: w[1] * zone.signed_offset(w[2][:2]))
    flange = state.transforms[adjacent]
    angle = state.angles[bid]
    offset = -zone.arc_start_offset(angle) - zone.outer_radius_mm * tan(radians(abs(angle))/2)
    direction = tuple(sign * component for component in zone.left_xy) + (0.,)
    corner = flange.point((zone.origin_xy[0] + direction[0]*offset,
                           zone.origin_xy[1] + direction[1]*offset,
                           -zone.thickness_mm if angle > 0 else 0.))
    along = tuple(_dot(row, direction) for row in flange.rotation)
    return corner, along, flange.point(point)


def outside_return(state, bid, pitch, extent, witnesses):
    """Use the adjacent outside corner when the stop seats at a bend tangent.

    A relief can expose the tangent beside a shorter return. Draw the outside
    dimension through the shared section of both bends, leaving S unchanged.
    """
    if not witnesses or pitch is None or extent is None:
        return extent, witnesses
    panel, sign, _ = witnesses[0]
    zone = state.bends[bid].bend_zone
    nx, ny = (sign * v for v in zone.left_xy)
    along = (-ny, nx)
    lo, hi = sorted(_dot(p, along) for p in zone.axis_xy)
    for key, other in state.bends.items():
        ref = other.bend_zone
        angle = state.angles[key]
        if (key == bid or panel not in (other.fixed_panel, other.moving_panel)
                or ref is None or not 0 < abs(angle) < 180):
            continue
        if any(abs(sign * zone.signed_offset(p) - pitch) > 1e-5 for p in ref.axis_xy):
            continue
        tangent = pitch + ref.arc_start_offset(angle)
        if abs(tangent - extent) > 1e-5:
            continue
        a, b = sorted(_dot(p, along) for p in ref.axis_xy)
        left, right = max(lo, a), min(hi, b)
        if right - left <= 1e-5:
            continue
        outside = tangent + ref.outer_radius_mm * tan(radians(abs(angle))/2)
        mid = (left + right)/2 - _dot(zone.origin_xy, along)
        x, y = zone.origin_xy
        point = (x + nx*outside - ny*mid, y + ny*outside + nx*mid,
                 -ref.thickness_mm if angle > 0 else 0.)
        return outside, [(panel, sign, point)]
    return extent, witnesses
