"""Conservative lower stop planes for a formed, overhanging rear flange."""
from math import floor, isfinite

from .backgauge_2d import BackgaugePosition2D
from .gauge_motion_limits import bounded_gauge_height

_EPS = 1e-5


def _vertical_intervals(face, x):
    # Only broad skin surfaces, never end caps between panels or bend facets.
    if getattr(face, "kind", "") not in ("panel_top", "panel_bottom"):
        return
    s = face.vertices[0][0]
    if any(abs(a-s) > _EPS for a, _, _ in face.vertices):
        return
    zs = []
    for ring in (face.vertices, *getattr(face, "holes", ())):
        for (_, a, z), (_, b, w) in zip(ring, (*ring[1:], ring[0])):
            if min(a,b) <= x < max(a,b):
                zs.append(z + (w-z)*(x-a)/(b-a))
    zs.sort()
    if len(zs) % 2 == 0:
        for lo, hi in zip(zs[::2], zs[1::2]):
            if hi-lo > _EPS:
                yield s, lo, hi


def wall_runs(faces, x):
    """Join coplanar triangles at a finger without filling slots in the wall."""
    spans = sorted(span for face in faces for span in _vertical_intervals(face, x))
    joined = []
    for s, low, high in spans:
        if joined and abs(s - joined[-1][0]) <= _EPS and low <= joined[-1][2] + _EPS:
            depth, a, b = joined[-1]
            joined[-1] = (depth, min(low, a), max(b, high))
        else:
            joined.append((s, low, high))
    return joined


def lower_planes(faces, stations, edges, min_depth, bounds):
    """Cache only common contact intervals and conservative overhead limits."""
    if not stations or not all(edges) or not bounds or len(stations) != len(edges):
        return ()
    front, _, left, right, bottom, top = bounds
    from .gauge_preview import fingers_overlap
    if front < -_EPS or fingers_overlap(stations, bounds):
        return ()
    far = min(s for s, z in edges)
    high = min(z for s, z in edges)
    shared = [(s, lo, min(hi, high)) for s, lo, hi in wall_runs(faces, stations[0])
              if min_depth+_EPS < s < far-_EPS and lo < high-_EPS]
    if not shared:
        return ()
    for x in stations[1:]:
        spans = wall_runs(faces, x)
        shared = [(s, max(a,c), min(b,d)) for s,a,b in shared for depth,c,d in spans
                  if abs(s-depth) <= _EPS and max(a,c) < min(b,d)-_EPS]
    result = []
    for s, lo, hi in sorted(shared):
        # Screen the entire finger width and rear approach corridor. Reject
        # inner skins when an outer skin or another wall obstructs insertion.
        ceiling = float("inf")
        for face in faces:
            pts = face.vertices
            if max(p[0] for p in pts) <= s+_EPS:
                continue
            a, b = min(p[1] for p in pts), max(p[1] for p in pts)
            if any(a <= x+right and b >= x+left for x in stations):
                ceiling = min(ceiling, min(p[2] for p in pts))
        if isfinite(ceiling) and ceiling > lo+_EPS:
            result.append((s, lo, min(hi,ceiling), ceiling-top-_EPS))
    return tuple(result)


def _die_under_finger(outline, start, end):
    """Clip the die perimeter to the finger footprint, including edge crossings.

    A broad base below a narrow shoulder must not project the top of
    the die across the entire base. Keep the full profile if malformed.
    """
    if len(outline) < 3 or not all(isfinite(v) for pt in outline for v in pt):
        return outline
    points = []
    for (a, z), (b, w) in zip(outline, (*outline[1:], outline[0])):
        if start <= a <= end:
            points.append((a, z))
        for x in (start, end):
            if min(a,b) < x < max(a,b):
                points.append((x, z + (w-z)*(x-a)/(b-a)))
    return tuple(points)


def matching_planes(planes, face):
    return tuple(p for p in planes if face and all(abs(a-b) <= 1e-5 for a,b in zip(p[:3], face)))


def lower_stop(planes, stations, model, geometry, *, trace=None):
    """Choose nearest accessible S, then centre the face on shared material."""
    if not stations or not planes or not model.automatic or model.edge_clearance_mm:
        return None
    bounds, span, outline, spans = geometry
    for s, lo, hi, limit in planes:
        # Do not let two-decimal output round the finger into the overhang.
        cap = min(model.z_max_mm, floor(limit*100)/100)
        profile = _die_under_finger(outline, s+bounds[0], s+bounds[1])
        if trace is not None:
            trace.append(dict(s_mm=s, wall_z_mm=(lo,hi), max_center_z_mm=cap,
                              die_top_under_finger_mm=max((z for _,z in profile), default=None),
                              finger_z_bounds_mm=bounds[4:6], result="Z_TRAVEL"))
        if cap < model.z_min_mm:
            continue
        mid = (lo+hi)/2
        height = bounded_gauge_height(mid, mid, model.z_min_mm, cap,
            s_mm=s, stations=stations, gauge_bounds=bounds, face_z_span=span,
            die_polygon=profile, die_spans=spans)
        if height.z_mm is None:
            if trace is not None:
                trace[-1]["result"] = "DIE_CLEARANCE" if height.overlaps_die else "Z_TRAVEL"
            continue
        z = height.z_mm
        a, b = max(lo,z+span[0]), min(hi,z+span[1])
        if trace is not None:
            trace[-1]["result"] = "CONTACT" if b-a > _EPS else "NO_FACE_OVERLAP"
        if b-a > _EPS:
            return BackgaugePosition2D(s,z), (a+b)/2
    return None
