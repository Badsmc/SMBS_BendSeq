"""Production costs of already screened setups in the operator's fixed order."""
from dataclasses import dataclass

from ..core.kinematics2d.punch_orientation import punch_angle
from ..core.kinematics2d.virtual_segments import preview_spans


def _sections(setup, kind):
    """Absolute machine-X slots, including relief, independent of bend ID."""
    punch = kind == "punch"
    assembly = setup.tool_assembly
    spans = getattr(assembly, kind + "_spans_xm", ())
    parts = ()
    if setup.virtual_segments:
        parts = setup.virtual_segments[0 if punch else 1]
    if parts:
        spans = preview_spans(parts, sum(p[0] for p in parts), setup.station_xm_mm)
    if not spans:
        offsets = getattr(setup, kind + "_section_offsets_xm", ()) or (setup.station_xm_mm,)
        # Fixed native tools don't change length when the bend line changes.
        length = None
        if getattr(setup, "match_active_bend_length", False):
            length = (None if punch else setup.die_length_override_mm) or setup.active_bend_length_mm
        return frozenset((round(x, 6), length) for x in offsets)
    relief = getattr(assembly, "punch_cutouts_mm", None) if punch else None
    slots = set()
    for i, (start, end) in enumerate(spans):
        left = right = 0
        if parts:
            _, side, width = parts[i]
            left, right = (width if side == "left" else 0), (width if side == "right" else 0)
        elif relief:
            left, right = relief[0] if not i else 0, relief[1] if i == len(spans)-1 else 0
        slots.add((round(start, 6), round(end, 6), left, right))
    return frozenset(slots)


def _handling(before, after):
    """Compare actual exit and entry frames, including opposite directed bend axes."""
    if not before or not after:
        return 0, 0
    # Relative rotation R_in * R_out^T. A large tilt and an in-plane
    # half-turn are distinct handling operations. A 90° turn is not a flip.
    x, _, z = before
    u, _, w = after
    def dot(a, b):
        return sum(i*j for i, j in zip(a, b))
    tilt = dot(z, w) < -1e-6
    turned = dot(x, u) < -1e-6
    return int(tilt), int(turned)


def mounting_rank(setup, length):
    """Do not introduce a support deficit or missing stock for fewer changes."""
    if not setup.match_active_bend_length:
        return (0, 0., 0)
    upper = setup.length_override_mm or length
    lower = setup.die_length_override_mm or upper
    missing = 2 - sum(map(bool, setup.virtual_segments))
    deficit = max(0., length-upper) + max(0., length-lower)
    return (missing, round(deficit, 6), int(bool(setup.preview_clamp_minimum)))


@dataclass(frozen=True)
class Trial:
    setup: object
    reverse: bool = False
    rotations: tuple = ()
    gauge: tuple = (0, 0, 0., 0.)
    changed_default: bool = False

    def slots(self):
        return (self.setup.punch.tool_id, self.setup.die.tool_id, punch_angle(self.setup.punch),
                _sections(self.setup, "punch"), _sections(self.setup, "die"))


def _moves(old, new, remount):
    # A moved section is one action, not separate removal and installation.
    return max(len(old), len(new)) - (0 if remount else len(old & new))


def best_path(steps, choices, *, totals=None):
    """Lexicographic dynamic programming. Only clear, mountable rows enter a path."""
    plan = {}
    frontier = []
    def finish():
        if frontier:
            node = min(frontier, key=lambda entry: entry[0])
            if totals is not None:
                for key, n in zip(("tool_changes", "segment_moves", "flips", "turns",
                                   "gauge_unavailable", "gauge_warnings"), node[0]):
                    totals[key] = totals.get(key, 0) + n
            while node:
                _, op, trial, _, node = node
                plan[op] = trial

    for step in steps:
        op = step.operation_id
        if not choices.get(op):
            finish()
            frontier = []
            continue
        row = []
        handling = {}
        for trial in choices[op]:
            slots = trial.slots()
            punch, die, angle, upper, lower = slots
            unavailable, warned, reach, height = trial.gauge
            best = prev = None
            for node in frontier:
                total, segments, flips, turns, lost, notes, s, z, defaults = node[0]
                p, d, mounting, old_upper, old_lower = node[3]
                swaps = total + (p != punch) + (d != die)
                if best is not None and swaps > best[0]:
                    continue
                moves = (segments + _moves(old_upper, upper, p != punch or mounting != angle)
                         + _moves(old_lower, lower, d != die))
                if best is not None and (swaps, moves) > best[:2]:
                    continue
                former = node[2]
                if former.rotations and trial.rotations:
                    key = (former.rotations[-1], trial.rotations[0])
                    if key not in handling:
                        handling[key] = _handling(*key)
                    flip, turn = handling[key]
                else:
                    flip, turn = 0, former.reverse != trial.reverse
                cost = (swaps, moves, flips+flip, turns+turn, lost+unavailable, notes+warned,
                        s+reach, z+height, defaults+trial.changed_default)
                if best is None or cost < best:
                    best, prev = cost, node
            if best is None:
                best = (0, 0, 0, 0, *trial.gauge, int(trial.changed_default))
            row.append((best, op, trial, slots, prev))
        frontier = row
    finish()
    return plan
