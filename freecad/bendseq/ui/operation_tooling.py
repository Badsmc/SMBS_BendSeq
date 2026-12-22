"""Shared virtual tooling construction and horn suggestions for search and restore."""
from dataclasses import replace
from math import isfinite

from ..core.kinematics2d.virtual_segments import layout, stationed_punch
from .localization import tr


def operation_setup(base, punch, die, bend_length, manual_length=None, clamps=None, *, die_length=None):
    """Build a private virtual setup. Never mutate the library or the global assembly."""
    length = bend_length if manual_length is None else manual_length
    if die_length is not None and (not isfinite(die_length) or die_length <= 0):
        raise ValueError(tr("invalid_configuration"))
    if not isfinite(length) or length <= 0:
        raise ValueError(tr("invalid_configuration"))
    if punch is None or die is None:
        raise ValueError(tr("select_a_punch_and_die_first"))
    station, upper, valid = stationed_punch(punch, length, clamps)
    minimum = 0
    if (not upper and getattr(clamps, "min_clamps_under_punch", 1) > 1
            and clamps.centres_mm and length <= clamps.width_mm):
        # A geometry-only proposal must still pass stock, seam and overhang checks.
        x, trial, ok = stationed_punch(punch, length, replace(clamps, min_clamps_under_punch=1))
        total = sum(row[0] for row in trial)
        if ok and trial and length-1e-6 <= total <= clamps.width_mm and x in clamps.centres_mm:
            minimum = clamps.min_clamps_under_punch
            station, upper = x, trial
            if manual_length is None and total > length + 1e-6:
                die_length = die_length or length
                length = manual_length = total
    parts = (upper, layout(die, die_length or length, punch=False))
    if clamps is not None and not parts[0]:
        from ..core.kinematics2d.virtual_segments import inventory
        if not valid or inventory(punch)[0] in ("LOADED", "INVALID"):
            raise ValueError(tr("no_punch_supported_by_the_specified_clamps"))
    return replace(base, punch=punch, die=die, visible=True, aligned=False,
                   aligned_bend_id=None, tool_assembly=None, station_layout=None, punch_section_offsets_xm=(),
                   die_section_offsets_xm=(), match_active_bend_length=True,
                   active_bend_length_mm=length, length_override_mm=manual_length,
                   station_unsupported=bool(minimum), preview_clamp_minimum=minimum,
                   station_xm_mm=station, virtual_segments=parts, die_length_override_mm=die_length)


def horn_option(panel, punch, length):
    from ..core.kinematics2d.horn_punch import paired_candidate
    from .mesh_preferences import shortfall_limits
    try:
        candidate = paired_candidate(punch, length, shortfall_limits()[0], panel._virtual_clamps())
        if candidate and round(candidate[0], 2) == candidate[0]:
            return candidate
    except (ValueError, RuntimeError, TypeError, OSError, ImportError):
        return None


def horn_label(parts):
    sizes = " + ".join(f"{n:g}" for n, _, _ in parts)
    return f"{tr('horn_cut')} · {tr('left')} + {tr('right')} · {sizes} {tr('unit_mm')}"
