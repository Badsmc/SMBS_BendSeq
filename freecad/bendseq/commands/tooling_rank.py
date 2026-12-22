"""Production costs of already screened setups in the operator's fixed order."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from math import degrees, atan2
from functools import lru_cache, partial

from ..core.kinematics2d.operation_cost import OperationWeights, WorkpieceMachineSetup, transition_penalty

from ..core.kinematics2d.punch_orientation import punch_angle
from ..core.kinematics2d.virtual_segments import preview_spans


def _sections(setup, kind):
    """Station-relative slots. Charge a whole station shift only once."""
    punch = kind == "punch"
    assembly = setup.tool_assembly
    spans = getattr(assembly, kind + "_spans_xm", ())
    parts = ()
    if setup.virtual_segments:
        parts = setup.virtual_segments[0 if punch else 1]
    if parts:
        spans = preview_spans(parts, sum(p[0] for p in parts), setup.station_xm_mm)
    if not spans:
        offsets = getattr(setup, kind + "_section_offsets_xm", ())
        # Fixed native tools don't change length when the bend line changes.
        length = None
        if getattr(setup, "match_active_bend_length", False):
            length = (None if punch else setup.die_length_override_mm) or setup.active_bend_length_mm
        return frozenset((round(x-setup.station_xm_mm, 6), length) for x in offsets)
    relief = getattr(assembly, "punch_cutouts_mm", None) if punch else None
    slots = set()
    x = setup.station_xm_mm
    for i, (start, end) in enumerate(spans):
        left = right = 0
        if parts:
            _, side, width = parts[i]
            left, right = (width if side == "left" else 0), (width if side == "right" else 0)
        elif relief:
            left, right = relief[0] if not i else 0, relief[1] if i == len(spans)-1 else 0
        slots.add((round(start-x, 6), round(end-x, 6), left, right))
    return frozenset(slots)


def _handling(before, after):
    """Compare actual exit and entry frames, including opposite directed bend axes."""
    if not before or not after:
        return 0, 0
    # Relative rotation R_in * R_out^T. A large tilt and an in-plane
    # half-turn are distinct handling operations. A 90° turn is not a flip.
    x, _, z = before
    u, v, w = after
    def dot(a, b):
        return sum(i*j for i, j in zip(a, b))
    tilt = dot(z, w) < -1e-6
    a, b = dot(x, u), dot(x, v)
    turn = abs(degrees(atan2(b, a))) if abs(a)+abs(b) > 1e-9 else 0.
    return round(turn, 6), tilt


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
    reaches: tuple = (None, None)
    bend_length: float | None = None

    def motion(self, op):
        setup = self.setup
        unavailable, _, s, z = self.gauge
        if unavailable or not (s or z):
            s = z = None
        def length(kind):
            if setup.match_active_bend_length or setup.tool_assembly is not None:
                method = setup.effective_punch_length_mm if kind == "punch" else setup.effective_die_length_mm
                return method(self.bend_length)
            return getattr(getattr(setup, kind), "length_mm", None)

        return WorkpieceMachineSetup(
            bend_id=op, rotation_deg=180. if self.reverse else 0., flipped=False,
            shift_xm_mm=setup.station_xm_mm, bend_length_mm=self.bend_length or 1.,
            punch_length_mm=length("punch"), die_length_mm=length("die"),
            backgauge_s_mm=s, backgauge_z_mm=z,
            operator_reach_mm=self.reaches[0], rear_reach_mm=self.reaches[1])

    def slots(self):
        return (self.setup.punch.tool_id, self.setup.die.tool_id, punch_angle(self.setup.punch),
                _sections(self.setup, "punch"), _sections(self.setup, "die"))


def _segment_actions(old, new):
    """Match unchanged slots first, then reusable sections by size and relief."""
    if old == new:
        return 0, 0
    def profile(slot):
        if len(slot) == 2:
            return slot[1:]
        a, b, left, right = slot
        return round(b-a, 6), left, right

    removed = Counter(map(profile, old-new))
    added = Counter(map(profile, new-old))
    moves = sum((removed & added).values())
    return sum(removed.values()) + sum(added.values()) - 2*moves, moves


def _changeover(before, after, weights):
    if before is None:
        return 0, 0, {}
    p, d, angle, upper, lower = before
    punch, die, mount, new_upper, new_lower = after
    # Tool replacement and a complete punch reversal are charged once.
    edits, moves = (0, 0) if p != punch else _segment_actions(upper, new_upper)
    if d == die:
        additions, shifts = _segment_actions(lower, new_lower)
        edits += additions
        moves += shifts
    return (int(p != punch) + int(d != die), edits + moves, {
        "punch_change": weights.punch_change if p != punch else 0.,
        "die_change": weights.die_change if d != die else 0.,
        "punch_remount": weights.punch_remount if p == punch and angle != mount else 0.,
        "segment_edit": weights.segment_edit * edits,
        "segment_move": weights.segment_move * moves,
    })


@dataclass
class _Node:
    op: str
    trial: Trial
    slots: tuple
    motion: WorkpieceMachineSetup
    score: tuple
    previous: object
    breakdown: dict


def best_path(steps, choices, *, totals=None, weights=None):
    """Retain tooling continuity across gaps without inventing sheet transfers."""
    weights = weights or OperationWeights()
    plan = {}
    frontier = []
    def finish():
        if frontier:
            node = min(frontier, key=lambda entry: entry.score)
            if totals is not None:
                for key, n in zip(("gauge_unavailable", "gauge_warnings", "penalty", "tool_changes",
                                   "segment_moves", "flips", "turns"), node.score):
                    totals[key] = totals.get(key, 0) + n
            while node:
                if totals is not None:
                    totals.setdefault("penalties", {})[node.op] = node.breakdown
                plan[node.op] = node.trial
                node = node.previous

    # Cache only within this search. Tool changes depend on slots and fixed
    # weights, not on operation IDs or the sheet's pose.
    changes = lru_cache(maxsize=2048)(partial(_changeover, weights=weights))
    handling = lru_cache(maxsize=256)(_handling)
    gap = False
    for step in steps:
        op = step.operation_id
        trials = tuple(choices.get(op) or ())
        if not trials:
            gap = True
            continue
        row = []
        motions = lru_cache(maxsize=1024)(partial(transition_penalty, weights=weights))
        # Every screened trial can follow every predecessor. The first two
        # lexicographic criteria are additive and independent of transitions.
        gauge_rank = min(t.gauge[:2] for t in trials)
        for trial in trials:
            if trial.gauge[:2] != gauge_rank:
                continue
            slots, motion = trial.slots(), trial.motion(op)
            unavailable, warned, reach, height = trial.gauge
            # Equal setups should not be decided by sub-micron CAD noise.
            excess = sum(max(0., n-trial.bend_length)
                         for n in (motion.punch_length_mm, motion.die_length_mm)
                         if n and trial.bend_length)
            best = None
            for node in frontier or (None,):
                prior = node.score if node else (0,)*11
                lost, notes, points, swaps, segments, flips, turns, s, z, overhang, defaults = prior
                change, actions, tools = changes(node.slots if node else None, slots)
                cost = points + sum(tools.values())
                # All surviving paths share the gauge rank. Motion costs are nonnegative.
                if best and round(cost, 6) > best.score[2]:
                    continue
                transfer = None
                if node and not gap and node.trial.rotations and trial.rotations:
                    transfer = handling(node.trial.rotations[-1], trial.rotations[0])
                move = motions(node.motion if node and not gap else None, motion, transfer=transfer)
                penalty = round(cost+move.total, 6)
                if best and penalty > best.score[2]:
                    continue
                score = (lost+unavailable, notes+warned, penalty,
                         swaps+change, segments+actions, flips+move.is_flipped,
                         turns+(move.turn_deg > weights.rotation_deadband_deg),
                         round(s+abs(reach), 6), round(z+abs(height), 6),
                         round(overhang+excess, 6), defaults+trial.changed_default)
                if best is None or score < best.score:
                    detail = {**tools, "turn": move.turn_cost, "flip": move.flip_cost,
                              "shift": move.shift_cost, "length": move.length_change_cost,
                              "punch_length": move.punch_length_cost, "die_length": move.die_length_cost,
                              "gauge_s": move.backgauge_move_cost, "gauge_z": move.backgauge_height_cost,
                              "operator_side": move.operator_side_cost}
                    best = _Node(op, trial, slots, motion, score, node,
                                 {key: value for key, value in detail.items() if value})
            row.append(best)
        frontier = row
        gap = False
    finish()
    return plan
