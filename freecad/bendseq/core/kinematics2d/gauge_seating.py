"""Conservative lower stop planes for a formed, overhanging rear flange."""
from math import isfinite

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


def lower_planes(faces, stations, edges, min_depth, bounds):
    """Cache only common contact intervals and conservative overhead limits."""
    if not stations or not all(edges) or not bounds or len(stations) != len(edges):
        return ()
    front, _, left, right, bottom, top = bounds
    if front < -_EPS or len(stations) == 2 and abs(stations[1]-stations[0]) < right-left-_EPS:
        return ()
    far = min(s for s, z in edges)
    high = min(z for s, z in edges)
    shared = [(s, lo, min(hi, high)) for face in faces
              for s, lo, hi in _vertical_intervals(face, stations[0])
              if min_depth+_EPS < s < far-_EPS and lo < high-_EPS]
    if not shared:
        return ()
    for x in stations[1:]:
        spans = [v for face in faces for v in _vertical_intervals(face, x)]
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


def lower_stop(planes, stations, model, geometry):
    """Choose nearest accessible S, then centre the face on shared material."""
    if not planes or not model.automatic or model.edge_clearance_mm:
        return None
    bounds, span, outline, spans = geometry
    for s, lo, hi, limit in planes:
        cap = min(model.z_max_mm, limit)
        if cap < model.z_min_mm:
            continue
        mid = (lo+hi)/2
        height = bounded_gauge_height(mid, mid, model.z_min_mm, cap,
            s_mm=s, stations=stations, gauge_bounds=bounds, face_z_span=span,
            die_polygon=outline, die_spans=spans)
        if height.z_mm is None:
            continue
        z = height.z_mm
        a, b = max(lo,z+span[0]), min(hi,z+span[1])
        if b-a > _EPS:
            return BackgaugePosition2D(s,z), (a+b)/2
    return None
