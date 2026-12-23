"""Independent flat dimensions and folded-machine rear stop preview.

The backgauge preview measures the formed sheet before each bend.
The separate flat-pattern dimension measures the nominal local flange.
"""
from __future__ import annotations

from collections import OrderedDict
from math import dist, hypot, isfinite

from .backgauge_2d import BackgaugePosition2D


def local_bend_dimension_mm(axis_xy, outline_xy, other_bend_axes=()):
    """Local straight flange pitch, NOT cumulative reach to the outer outline.

    Measure from the midpoint of the current bend line along either normal,
    stopping at the first *parallel neighbouring bend line* or real external
    blank edge. This yields 10, 22 for bends at x=10 and x=32 on an x=0..100
    blank, rather than 10, 32. Parallel bend lines are accepted only where
    the perpendicular probe really intersects their finite segment.

    This is a flat-pattern nominal dimension (not an inside/outside formed
    flange length or a verified backgauge position). No contact is checked.
    """
    return local_flange_boundaries(axis_xy, outline_xy, other_bend_axes)[0]


def local_flange_boundaries(axis_xy, outline_xy, other_bend_axes=()):
    """Return shortest pitch and all tied boundary indices (None for a free edge)."""
    if len(axis_xy) != 2 or len(outline_xy) < 3:
        raise ValueError("incomplete local bend geometry")
    (x0, y0), (x1, y1) = ((float(x), float(y)) for x, y in axis_xy)
    dx, dy = x1 - x0, y1 - y0
    length = hypot(dx, dy)
    if not isfinite(length) or length <= 1e-9:
        raise ValueError("degenerate bend axis")
    mx, my = (x0 + x1) * 0.5, (y0 + y1) * 0.5
    nx, ny = -dy / length, dx / length

    outline = tuple((float(x), float(y)) for x, y in outline_xy)
    if not all(isfinite(x) and isfinite(y) for x, y in outline):
        raise ValueError("nonfinite blank outline")

    def ray_segment_distance(sign, a, b):
        """Forward ray/finite-segment intersection, in millimetres."""
        rx, ry = nx * sign, ny * sign
        ex, ey = b[0] - a[0], b[1] - a[1]
        det = rx * ey - ry * ex
        if abs(det) <= 1e-10:
            return None
        qx, qy = a[0] - mx, a[1] - my
        distance = (qx * ey - qy * ex) / det
        segment_t = (qx * ry - qy * rx) / det
        if distance > 1e-7 and -1e-8 <= segment_t <= 1.0 + 1e-8:
            return distance
        return None

    segments = [(a, b, None) for a, b in zip(outline, outline[1:] + outline[:1])]
    for index, other in enumerate(other_bend_axes):
        if len(other) != 2:
            raise ValueError("invalid neighbouring bend axis")
        a, b = ((float(x), float(y)) for x, y in other)
        ox, oy = b[0] - a[0], b[1] - a[1]
        other_length = hypot(ox, oy)
        if not isfinite(other_length) or other_length <= 1e-9:
            raise ValueError("invalid neighbouring bend axis")
        # Only a neighbouring bend with almost the same direction creates
        # the requested local flange pitch. Perpendicular/crossing bend lines
        # should not appear as a zero-length flange boundary.
        parallel_cos = abs((dx * ox + dy * oy) / (length * other_length))
        if parallel_cos >= 0.995:
            segments.append((a, b, index))

    hits = [
        (value, index)
        for sign in (-1.0, 1.0)
        for a, b, index in segments
        for value in (ray_segment_distance(sign, a, b),)
        if value is not None
    ]
    if not hits:
        raise ValueError("no local flange boundary at bend midpoint")
    pitch = min(value for value, _ in hits)
    return pitch, tuple(index for value, index in hits if abs(value-pitch) < 1e-6)


def gauge_rear_envelope_from_faces(faces, station_xm_mm):
    """Rear sheet edge (S, Z) on the same geometry shown in Coin3D."""
    from .machine_section_3d import slice_polygon_3d_at_x

    candidates = []
    faces = tuple(faces)
    for face in faces:
        # Coin vertices are (S, machine X, Z). Slice at the finger's X
        # through the displayed sheet, including its formed bend zones.
        candidates.extend(
            (s, z) for s, z in slice_polygon_3d_at_x(
                [(x, s, z) for s, x, z in face.vertices], target_x=station_xm_mm,
            )
            if s > 1e-7
        )
    if not candidates:
        return None
    rear_s = max(s for s, _ in candidates)
    z_at_edge = [z for s, z in candidates if rear_s - s <= 1e-5]
    mid = (min(z_at_edge) + max(z_at_edge)) / 2.0
    # A return can have several disjoint vertical lands at identical S.
    # A midpoint in the gap cannot be a material witness for simulation or PDF.
    if max(z_at_edge) - min(z_at_edge) > 1e-5:
        from .gauge_seating import wall_runs
        runs = [(a, b) for s, a, b in wall_runs(faces, station_xm_mm)
                if abs(s - rear_s) <= 1e-5]
        if runs and not any(a <= mid <= b for a, b in runs):
            low, high = max(runs, key=lambda span: (span[1] - span[0], -span[0]))
            mid = (low + high) / 2
    return rear_s, mid


def finger_limits(width, bounds=()):
    """Allowed contact X after accounting for the CAD body on both sides."""
    if not width or width <= 0:
        return None
    left, right = bounds[2:4] if len(bounds) >= 4 else (0., 0.)
    return -width/2 - min(left, 0.), width/2 - max(right, 0.)


def fingers_overlap(stations, bounds):
    return bool(bounds and len(stations) == 2 and
                abs(stations[1]-stations[0]) < bounds[3]-bounds[2]-1e-5)


def centered_gauge_stations(faces, count, spacing_mm=0.0, *, window=None, min_depth=0.,
                            gauge_bounds=()):
    """Widest continuous contact over the active bend, shorter reach on ties.

    Sweep the outermost material at each X, then verify every finger against
    the complete section. An internal seam cannot be used through a rear wall.
    """
    from heapq import heappush, heappop
    if count < 1:
        return ()
    faces = tuple(faces)
    lo, hi = window or (-float("inf"), float("inf"))
    starts, cuts = {}, set()
    for face in faces:
        vertices = tuple(face.vertices)
        for a, b in zip(vertices, vertices[1:] + vertices[:1]):
            if a[0] <= 1e-7 or abs(a[0]-b[0]) > 1e-5:
                continue
            left, right = sorted((a[1], b[1]))
            left, right = max(lo, left), min(hi, right)
            if right-left > 1e-5:
                starts.setdefault(left, []).append((-a[0], right))
                cuts.update((left, right))
    active, spans = [], []
    xs = sorted(cuts)
    for left, right in zip(xs, xs[1:]):
        for run in starts.get(left, ()):
            heappush(active, run)
        while active and active[0][1] <= left:
            heappop(active)
        if not active:
            continue
        depth = -active[0][0]
        # At a relief the mesh can end exactly on the active tangent.
        # This is a panel boundary, not a flange beyond the bend.
        if depth <= min_depth + 1e-5:
            continue
        if spans and abs(spans[-1][0]-depth) < 1e-5 and left-spans[-1][2] < 1e-5:
            spans[-1] = (depth, spans[-1][1], right)
        else:
            spans.append((depth, left, right))
    center = (lo+hi)/2 if window else 0.
    if count == 2 and spacing_mm > 0:
        # The two fingers can touch separate tabs at the same depth. Intersect
        # left-finger runs with the right-finger runs translated by the pitch.
        pairs = []
        j = 0
        for depth, left, right in spans:
            while j < len(spans) and spans[j][2] < left+spacing_mm-1e-6:
                j += 1
            index = j
            while index < len(spans) and spans[index][1] <= right+spacing_mm+1e-6:
                other, a, b = spans[index]
                if abs(other-depth) <= 1e-5:
                    pairs.append((depth, max(left, a-spacing_mm), min(right+spacing_mm, b)))
                index += 1
        spans = pairs
    # Automatic spacing normally uses the quarter points. On narrow lands
    # keep the contact centres on the same material and separate the bodies.
    width = gauge_bounds[3]-gauge_bounds[2] if count == 2 and gauge_bounds and not spacing_mm else 0.
    fallback = ()
    for depth, left, right in sorted(spans, key=lambda span: (
            round(span[1]-span[2], 5), round(span[0], 5), abs((span[1]+span[2])/2-center))):
        if count == 2 and spacing_mm > 0:
            if right-left < spacing_mm-1e-6:
                continue
            mid = (left+right)/2
            stations = (mid-spacing_mm/2, mid+spacing_mm/2)
        else:
            stations = tuple(left+(i+.5)*(right-left)/count for i in range(count))
        if width and right-left >= width and stations[1]-stations[0] < width:
            mid = (left+right)/2
            # Leave up to 1 mm between the bodies without forcing an edge contact.
            pitch = width + min(1., (right-left-width)/2)
            stations = (mid-pitch/2, mid+pitch/2)
        if all((edge := gauge_rear_envelope_from_faces(faces, x)) is not None
               and abs(edge[0]-depth) <= 1e-5 for x in stations):
            if width and fingers_overlap(stations, gauge_bounds):
                fallback = fallback or stations
                continue
            return stations
    if width:
        # A slot can split one bearing surface into two tabs.
        for pitch in (width+1., width):
            pair = centered_gauge_stations(faces, count, pitch, window=window, min_depth=min_depth)
            if pair:
                return pair
    return fallback


class GaugeProjectionCache:
    """Bounded numeric approach projections, local to one loaded geometry.

    No native shapes or collision verdicts are cached. A different prefix
    angle, active stroke, orientation or finger geometry misses naturally.
    """
    def __init__(self, maximum=128, plane_budget=8192):
        self.maximum = maximum
        self.plane_budget = plane_budget
        self._geometry = None
        self._rows = OrderedDict()
        self._planes = 0

    def bind(self, session, meshes):
        geometry = (session.graph, session.panel_vertices_xy, meshes)
        if self._geometry is None or any(a is not b for a, b in zip(self._geometry, geometry)):
            self._rows.clear()
            self._planes = 0
            self._geometry = geometry

    def get(self, key):
        value = self._rows.get(key)
        if value is not None:
            self._rows.move_to_end(key)
        return value

    def remember(self, key, value):
        cost = len(value[1])
        if cost > self.plane_budget or self.maximum <= 0:
            return
        old = self._rows.pop(key, None)
        if old is not None:
            self._planes -= len(old[1])
        while self._rows and (len(self._rows) >= self.maximum or self._planes + cost > self.plane_budget):
            _, removed = self._rows.popitem(last=False)
            self._planes -= len(removed[1])
        self._rows[key] = value
        self._planes += cost


def sequenced_gauge_envelopes(session, *, finger_count,
                              reverse_axis_by_bend, rear_frame_bend_ids=(), spacing_mm=0.0, x_limits=None,
                              lower_by_bend=None, gauge_bounds=(), start_strokes=None, only_operation=None,
                              projection_cache=None):
    """Calculate automatic stations and their rear envelopes for each bend."""
    from .panel_kinematics import FoldState
    from .preview_mesh_3d import build_sheet_preview_faces
    from .machine_pose_contract import compute_machine_pose, bend_support_plane_zm, operation_start_stroke

    order = tuple(session.bend_order)
    if len(order) != len(set(order)):
        raise ValueError("duplicate bends in sequence")
    if any(bid not in session.fold_state.bends for bid in order):
        raise ValueError("unknown bend in sequence")

    state = FoldState(session.graph, session.fixed_panel)
    targets, errors = {}, {}
    meshes = getattr(getattr(session, "unfold_data", None), "panel_meshes", None)
    if projection_cache is not None:
        projection_cache.bind(session, meshes)
    steps = getattr(getattr(session, "controller", None), "operation_steps", ())
    timeline = ((op.operation_id, op.bend_id, op.target_angle_deg) for op in steps) if steps else (
        (bid, bid, state.bends[bid].angle_deg) for bid in order)
    for op_id, bend_id, target in timeline:
        if only_operation is not None and op_id != only_operation:
            state.set_angle(bend_id, float(target))
            continue
        bend = state.bends[bend_id]
        zone = bend.bend_zone
        try:
            if zone is None:
                raise ValueError("missing authoritative bend zone")
            stroke = (start_strokes or {}).get(op_id)
            if stroke is None:
                stroke = operation_start_stroke(state, bend_id, state.angles[bend_id], None)
            rear_frame = op_id in rear_frame_bend_ids
            reverse = bool(reverse_axis_by_bend.get(op_id, reverse_axis_by_bend.get(bend_id, False)))
            cache_key = (session.fixed_panel, op_id, bend_id, float(target), tuple(state.angles.items()),
                         stroke, rear_frame, reverse, finger_count, spacing_mm,
                         tuple(x_limits) if x_limits else None, tuple(gauge_bounds or ()),
                         lower_by_bend is not None)
            cached = projection_cache.get(cache_key) if projection_cache is not None else None
            if cached is not None:
                targets[op_id], planes = cached
                if lower_by_bend is not None and gauge_bounds:
                    lower_by_bend[op_id] = planes
                if only_operation is not None:
                    break
                state.set_angle(bend_id, float(target))
                continue
            placement = compute_machine_pose(
                state, bend_id,
                support_plane_zm=bend_support_plane_zm(zone.outer_radius_mm, stroke),
                phase="APPROACH",
                rear_panel_vertices_xy=(
                    session.panel_vertices_xy if rear_frame else None
                ),
                reverse_axis=reverse,
            )
            faces = build_sheet_preview_faces(
                state, session.panel_vertices_xy, bend_id, None,
                machine_placement=placement,
                panel_meshes=meshes,
            )
            half = dist(*bend.axis_xyz)/2
            window = (-half, half)
            if x_limits:
                window = max(-half, x_limits[0]), min(half, x_limits[1])
            stations = centered_gauge_stations(faces, finger_count, spacing_mm, window=window,
                                               min_depth=zone.half_width_mm, gauge_bounds=gauge_bounds)
            targets[op_id] = (stations, tuple(
                gauge_rear_envelope_from_faces(faces, station) for station in stations
            ))
            planes = ()
            if lower_by_bend is not None and gauge_bounds:
                from .gauge_seating import lower_planes
                planes = lower_by_bend[op_id] = lower_planes(
                    faces, stations, targets[op_id][1], zone.half_width_mm, gauge_bounds)
            if projection_cache is not None:
                projection_cache.remember(cache_key, (targets[op_id], planes))
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            errors[op_id] = str(exc)
        if only_operation is not None:
            break
        state.set_angle(bend_id, float(target))
    return targets, errors


def visual_gauge_target(model, bend_id, envelopes, translate=None):
    """Return stop-face coordinates and any differences between finger stations."""
    translate = translate or (lambda source: source)
    if not model.automatic:
        centre = model.position_for(bend_id)
        return BackgaugePosition2D(centre.s_mm - model.width_s_mm / 2.0, centre.z_mm), ""

    if not envelopes:
        return None, translate("No rear edge was found for automatic backgauge placement")
    edges = tuple(edge for edge in envelopes if edge is not None)
    if not edges:
        return None, translate("Workpiece edge is outside the backgauge X stations")
    # The fingers share the S/R axes. Set the common S beyond the rear-most
    # edge, so the other station's shallower edge cannot push that finger in.
    rear_s, rear_z = max(edges, key=lambda edge: edge[0])
    warnings = []
    for index, edge in enumerate(envelopes, 1):
        if edge is None:
            warnings.append(translate("gauge {} is outside the workpiece outline along X").format(index))
        elif rear_s - edge[0] > 0.05:
            warnings.append(translate("gauge {} is {:.2f} mm from the edge").format(
                index, rear_s - edge[0] + model.edge_clearance_mm))
    return BackgaugePosition2D(rear_s + model.edge_clearance_mm, rear_z), " · ".join(warnings)
