"""Ordered, bounded sampling. Only a rigid path with a known speed bound
can use a distance to certify a whole interval. Forming remains sampled.
"""
from math import hypot, isfinite, radians, sqrt

MODES = ("quick", "adaptive", "extended", "diagnostic")


def separation(a, b):
    """Lower bound on separation, xyz min followed by xyz max."""
    return sqrt(sum(max(0., a[i]-b[i+3], b[i]-a[i+3])**2 for i in range(3)))


def transformed_bounds(box, transform):
    """Enclose all eight transformed corners, including rotations past 90°."""
    if not all(map(isfinite,box)) or any(box[i]>box[i+3] for i in range(3)):
        raise ValueError("Invalid source bounds")
    low,high = [],[]
    for i in range(3):
        offset = transform.translation[i]
        a = b = offset
        scale = abs(offset)
        for j in range(3):
            factor = transform.rotation[i][j]
            x,y = factor*box[j],factor*box[j+3]
            a += min(x,y)
            b += max(x,y)
            scale += max(abs(x),abs(y))
        # Account for cancellation in large, off-origin models.
        margin = 1e-6+1e-12*scale
        low.append(a-margin)
        high.append(b+margin)
    if not all(map(isfinite,low+high)):
        raise ValueError("Invalid transformed bounds")
    return tuple(low+high)


def reach(boxes):
    return max((hypot(max(abs(b[1]), abs(b[4])), max(abs(b[2]), abs(b[5])))
                for b in boxes), default=0.)


def stride(mode, angular, linear, radius, gap):
    """Fraction of a baseline interval. Always revisit its exact endpoint.

    Distance here controls resolution only. A change of seating or a moving
    neutral axis invalidates a rigid speed proof even at large separations.
    """
    if mode == "quick":
        return 1.
    scale = {"adaptive": 1., "extended": .5, "diagnostic": .25}[mode]
    travel = abs(linear) + abs(radians(angular))*radius
    if not isfinite(travel) or gap < 0 or gap != gap:
        raise ValueError("Invalid trajectory bounds")
    # Keep the tip resolution proportional to reach. Short flanges need
    # fewer subdivisions for the same chord than deep return flanges.
    near_angle = min(2.5,max(.35,220./max(1.,radius)))
    divisions = 1
    while (abs(angular)/divisions > 6*scale or abs(linear)/divisions > 12*scale
           or (travel/divisions > max(2.*scale, .65*gap)
               and (abs(angular)/divisions > near_angle*scale or abs(linear)/divisions > 2.*scale))):
        divisions *= 2
        if divisions > 4096:
            raise ValueError("Trajectory subdivision limit")
    return 1./divisions


class Sampling:
    def __init__(self, mode):
        if mode not in MODES:
            raise ValueError("Unknown trajectory mode")
        self.mode = mode
        self.radius = 0.
        self.gap = 0.

    def observe(self, panels, obstacles, forming=(), gripped=()):
        # Normal forming contacts must not dictate the resolution of every
        # flange. Exclusion here never removes a pair from collision testing.
        self.radius = reach(panels.values())
        self.gap = min((separation(box, other)
                        for name,box in panels.items()
                        for kind,other in obstacles.items()
                        if not (name in gripped and kind.startswith("finger:"))
                        and not (name in forming and kind in ("punch","die","bed","folding_leaf"))),
                       default=0.)

    def interval(self, angular, linear):
        # The caller updates radius/gap after each real kinematic evaluation.
        t = 0.
        while t < 1:
            t = min(1., t + stride(self.mode, angular, linear, self.radius, self.gap))
            yield t

    def press(self, angular, linear):
        yield 0.
        for i in range(4):
            for t in self.interval(angular/4, linear/4):
                yield (i+t)/4


def collect_paths(paths,completed,findings,unresolved):
    """Expose the same outcome to scripts, debug logging and the operation tree.

    Separate native witnesses never enter the serializable report. The normal
    CNC pose renderer handles only machine poses that it can reconstruct.
    """
    data = {}
    for key,path in paths.items():
        row = data[key] = path.numeric()
        for hit in row["contacts"]:
            findings.append(dict(operation=key,trajectory=True,component=hit["panel"],
                                 phase=hit["phase"],tool=hit["obstacle"],angle_deg=hit["angle_deg"],
                                 fraction=hit["fraction"],occ_overlap_volume_mm3=hit["overlap_mm3"]))
        if row["open_intervals"] or row["warnings"] or key not in completed:
            unresolved.append(dict(operation=key,geometry_warning=True,trajectory=True,
                                   reason=path.summary()))
    return data
