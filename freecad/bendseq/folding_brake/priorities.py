"""Folding-only priorities. Costs order trials, never change the geometric verdict."""
from collections import Counter

from ..core.kinematics2d.operation_cost import OperationWeights

FIELDS = {
    "priority_punch": ("punch_change",),
    "priority_station": ("shift_fixed", "shift_per_100_mm"),
    "priority_edit": ("segment_edit", "punch_length_change_fixed", "punch_length_delta_per_100_mm"),
    "priority_move": ("segment_move",),
    "part_rotation": ("turn_fixed", "turn_per_90_deg"),
}


def _settings():
    import FreeCAD
    from ..ui.native_preferences import ROOT
    return FreeCAD.ParamGet(ROOT + "/FoldingPriorities")


def load_weights():
    group = _settings()
    values = OperationWeights().to_dict()
    for fields in FIELDS.values():
        for key in fields:
            value = group.GetFloat(key, values[key])
            if 0 < value <= 100000:
                values[key] = value
    return values


def save_weights(values):
    import FreeCAD
    group = _settings()
    for fields in FIELDS.values():
        for key in fields:
            group.SetFloat(key, values[key])
    FreeCAD.saveParameter()


def cost(layout, previous, w):
    old = previous.lengths_mm if previous else ()
    new = layout.lengths_mm
    changed = previous is not None and previous.tool != layout.tool
    common = Counter() if changed else Counter(old) & Counter(new)
    kept = sum(common.values())
    edits = len(old)+len(new)-2*kept
    # Moving an existing segment along the bed differs from adding or removing it.
    fixed = 0
    if previous and not changed:
        original = {(round(x, 6), n) for (x, _), n in zip(previous.spans, old)}
        fixed = sum((round(x, 6), n) in original for (x, _), n in zip(layout.spans, new))
    delta = abs(sum(new)-sum(old))
    shift = abs(sum(layout.span)/2 - (sum(previous.span)/2 if previous else 0.))
    turned = layout.opposite != (previous.opposite if previous else False)
    return (changed*w["punch_change"] + edits*w["segment_edit"] +
            (kept-fixed)*w["segment_move"] +
            (delta > 1e-6)*w["punch_length_change_fixed"] +
            delta/100*w["punch_length_delta_per_100_mm"] +
            (shift > 1e-6)*w["shift_fixed"] + shift/100*w["shift_per_100_mm"] +
            turned*(w["turn_fixed"]+2*w["turn_per_90_deg"]))
