"""Local flange geometry in the blank frame, independent of machine loading."""
from dataclasses import dataclass
from math import hypot, radians, tan, isfinite

EPS = 1e-5


@dataclass(frozen=True)
class Flange:
    pitch: float
    panel: str
    direction: tuple
    origin: tuple
    neighbour: str | None
    variable: bool


def _dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def local_flange(state, panels, bid):
    """Trace both adjacent panels from their tangent to the next boundary.

    Split the bend at projected polygon vertices. Each open interval has a
    constant set of intersected edges, so a relief cannot masquerade as an
    entire flange. Inner hole loops are not outside dimension references.
    """
    bend = state.bends[bid]
    zone = bend.bend_zone
    if zone is None or any(len(panels.get(p, ())) < 3 for p in (bend.fixed_panel, bend.moving_panel)):
        return None
    (x, y), (u, v) = zone.axis_xy
    width = hypot(u-x, v-y)
    if width <= EPS:
        return None
    axis = ((u-x)/width, (v-y)/width)

    def station(p):
        return (p[0]-x)*axis[0] + (p[1]-y)*axis[1]

    choices = []
    for sign in (-1, 1):
        panel = bend.moving_panel if (sign > 0) == bend.moving_left else bend.fixed_panel
        path = [(station(p), sign*zone.signed_offset(p)) for p in panels.get(panel, ())]
        limits = {0., width, *(s for s, _ in path if 0 < s < width)}
        neighbours = []
        for key, other in state.bends.items():
            ref = other.bend_zone
            if key == bid or ref is None or panel not in (other.fixed_panel, other.moving_panel):
                continue
            for line in ref.tangent_lines():
                a, b = sorted((station(p), sign*zone.signed_offset(p)) for p in line)
                if b[0]-a[0] > EPS and b[0] > 0 and a[0] < width:
                    limits.update((max(0., a[0]), min(width, b[0])))
                    neighbours.append((a, b, key))
        samples = []
        cuts = sorted(limits)
        edges = [sorted((p, q)) for p, q in zip(path, path[1:]+path[:1])]
        entering = sorted((a,b) for a,b in edges if a[0] < b[0])
        active = []
        index = 0
        for left, right in zip(cuts, cuts[1:]):
            if right-left <= EPS:
                continue
            s = (left+right)/2

            def depth(a, b):
                return a[1]+(s-a[0])*(b[1]-a[1])/(b[0]-a[0])

            while index < len(entering) and entering[index][0][0] < s:
                active.append(entering[index])
                index += 1
            active = [(a,b) for a,b in active if b[0] > s]
            hits = sorted((depth(a,b), a, b) for a,b in active)
            for start, (end, a, b) in zip(hits[::2], hits[1::2]):
                if abs(start[0]-zone.half_width_mm) > EPS or end <= zone.half_width_mm+EPS:
                    continue
                key = None
                variable = abs(a[1]-b[1]) > EPS
                for c, d, candidate in neighbours:
                    if c[0] < s < d[0] and abs(depth(c,d)-end) <= EPS:
                        key = candidate
                        ref = state.bends[key].bend_zone
                        end += ref.half_width_mm
                        variable |= abs(c[1]-d[1]) > EPS
                        break
                samples.append((end, right-left, s, key, variable))
        # A shorter adjacent bend leaves tangent extensions and corner
        # chamfers outside the shared span. Only measure between actual axes.
        shared = [item for item in samples if item[3] is not None]
        if shared:
            # Keep genuine straight steps distinct from the extension of a
            # tangent at the end of a shorter return.
            tangents = [p-state.bends[k].bend_zone.half_width_mm for p,_,_,k,_ in shared]
            samples = shared + [item for item in samples if item[3] is None and not item[4]
                                and all(abs(item[0]-t) > EPS for t in tangents)]
        if samples:
            pitch, _, s, key, skew = min(samples, key=lambda item: (item[0], -item[1]))
            varying = skew or any(abs(p-pitch)>EPS or k != key or slope for p,_,_,k,slope in samples)
            choices.append(Flange(pitch, panel, tuple(sign*n for n in zone.left_xy),
                                  (x+s*axis[0], y+s*axis[1]), key, varying))
    if not choices:
        return None
    best = min(choices, key=lambda f: f.pitch)
    if any(abs(f.pitch-best.pitch)<EPS and f.neighbour != best.neighbour for f in choices):
        return None
    return best


def _corner(zone, angle):
    # Intersection of the extended outside faces relative to the flat axis.
    return zone.arc_start_offset(angle) + zone.outer_radius_mm*tan(radians(abs(angle))/2)


def outside_dimension(state, bid, flange):
    """Return post-operation length and both witnesses in the folded frame."""
    angle = state.angles[bid]
    if flange is None or flange.variable or not 0 < abs(angle) < 180:
        return None, None
    zone = state.bends[bid].bend_zone
    start = -_corner(zone, angle)
    end = flange.pitch
    z = -zone.thickness_mm if angle > 0 else 0.
    end_z = z
    if flange.neighbour is not None:
        key = flange.neighbour
        previous = state.angles[key]
        if not 0 < abs(previous) < 180:
            return None, None
        ref = state.bends[key].bend_zone
        end += _corner(ref, previous)
        end_z = -ref.thickness_mm if previous > 0 else 0.
    if not isfinite(end-start) or end-start <= EPS:
        return None, None
    frame = state.transforms[flange.panel]
    x, y = flange.origin
    nx, ny = flange.direction
    corner = frame.point((x+start*nx, y+start*ny, z))
    edge = frame.point((x+end*nx, y+end*ny, end_z))
    along = tuple(_dot(row, (nx, ny, 0.)) for row in frame.rotation)
    return round(end-start, 2), (corner, along, edge)
