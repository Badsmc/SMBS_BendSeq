"""Per-profile stock suggestions for bend-length previews, not physical assemblies."""
from functools import lru_cache
from pathlib import Path

from .segment_assembly_planner import _segment_combinations, read_positions


def inventory(profile):
    """Report the exact sidecar and rows used by the virtual planner."""
    from ...user_data_migration import relocated_path
    source = getattr(profile, "source_file", None)
    if not source or not str(source).lower().endswith(".fcstd"):
        return "NO_CAD", "", []
    path = Path(relocated_path(source)).expanduser()
    sidecar = path.with_suffix(".tooling.json")
    if not sidecar.is_file():
        return "NO_SIDECAR", str(sidecar), []
    try:
        rows = read_positions(path)
    except (ValueError, TypeError, OSError):
        return "INVALID", str(sidecar), []
    return "LOADED" if rows else "EMPTY", str(sidecar), rows


def clear_cache():
    from .horn_punch import _pair
    _pair.cache_clear()
    _plan.cache_clear()


def layout(profile, length, *, punch, clamps=None):
    from ...user_data_migration import relocated_path
    source = getattr(profile, "source_file", None)
    if not source or not str(source).lower().endswith(".fcstd"):
        return ()
    path = Path(relocated_path(source)).expanduser()
    # Atomic stock edits can preserve both file size and timestamp. Use
    # the actual validated stock for both the cache key and the calculation.
    rows = tuple((row["length_mm"], row["quantity"], row.get("cutout_side"), row.get("cutout_mm", 0))
                 for row in read_positions(path))
    return _plan(rows, round(length, 6), punch, clamps if punch else None)


@lru_cache(maxsize=256)
def _plan(rows, length, punch, clamps):
    if not rows or length <= 0:
        return ()
    stock = {}
    plain = {}
    ends = {"left": {}, "right": {}}
    for nominal, quantity, cutout_side, width in rows:
        stock[nominal] = stock.get(nominal, 0) + quantity
        if not cutout_side:
            plain[nominal] = plain.get(nominal, 0) + quantity
        elif punch:
            side = ends[cutout_side]
            side[nominal] = max(side.get(nominal, 0), width)
    inventory = [dict(length_mm=k, quantity=v) for k, v in stock.items()]
    choices, limited = _segment_combinations(inventory, length, max(stock))
    if not choices:
        return ()
    if clamps is not None:
        return _supported_order(choices, length, ends, plain, clamps)
    # Prefer full coverage with the least excess. Within that length try
    # both handed end pieces before minimizing the number of segments.
    best = None
    for total, counts in choices:
        if total > choices[0][0]:
            break
        available = dict(counts)
        lefts = [x for x in available if x in ends["left"]] + [None]
        rights = [x for x in available if x in ends["right"]] + [None]
        for left in lefts:
            for right in rights:
                if left and left == right and available[left] < 2:
                    continue
                rank = (int(bool(left)) + int(bool(right)), -sum(available.values()),
                        ends["left"].get(left, 0) + ends["right"].get(right, 0))
                if best is None or rank > best[0]:
                    best = rank, left, right, available
    _, left, right, available = best
    result = []
    if left:
        result.append((left, "left", ends["left"][left]))
        available[left] -= 1
    if right:
        available[right] -= 1
    for nominal, count in available.items():
        result.extend([(nominal, "", 0)] * count)
    if right:
        result.append((right, "right", ends["right"][right]))
    return tuple(result)


def _supported_order(choices, length, ends, plain, clamps):
    """Check both physical stock and the centered virtual representation."""
    from dataclasses import replace
    from ..geometry_backend.io.clamp_validator import PunchSegment, validate_punch_chain
    from .segment_assembly_planner import _unique_segment_orders

    config = replace(clamps, joints_must_be_on_clamps=True, repositionable=False)
    zones = tuple((x-config.width_mm/2, x+config.width_mm/2) for x in config.centres_mm)

    def supported(parts, span):
        spans = preview_spans(parts, span)
        if any(not any(lo < b-1e-6 and hi > a+1e-6 for a, b in zones) for lo, hi in spans):
            return False
        if any(not any(a+1e-6 < joint < b-1e-6 for a, b in zones)
               for _, joint in spans[:-1]):
            return False
        return validate_punch_chain(tuple(PunchSegment(*pair) for pair in spans), config).valid

    best = None
    attempts = 0
    for total, counts in choices:
        if best and total > best[0]:
            break
        sizes = [size for size, n in counts for _ in range(n)]
        if len(sizes) > 1 and not zones:
            continue
        for order in _unique_segment_orders(sizes):
            attempts += 1
            if attempts > 12000:
                return best[2] if best else ()
            parts = [(size, "", 0) for size in order]
            if zones and (not supported(parts, total) or not supported(parts, length)):
                continue
            left = ends["left"].get(order[0], 0)
            right = ends["right"].get(order[-1], 0)
            if len(order) == 1 and left and right:
                if left >= right:
                    right = 0
                else:
                    left = 0
            if left:
                parts[0] = (order[0], "left", left)
            if right:
                parts[-1] = (order[-1], "right", right)
            # A handed segment can only be taken from stock at its own end.
            if any(n - int(bool(left) and size == order[0]) - int(bool(right) and size == order[-1])
                   > plain.get(size, 0) for size, n in counts):
                continue
            rank = (bool(left) + bool(right), -len(parts), left+right)
            if not best or rank > best[1]:
                best = (total, rank, tuple(parts))
    return best[2] if best else ()


def punch_station(length, clamps):
    """Leave a supported center unchanged. Edge-only contact is not support."""
    centers = getattr(clamps, "centres_mm", ())
    if not centers or 0. in centers:
        return 0.
    nearest = min(centers, key=lambda x: (abs(x), x))
    # A short piece can touch both inner edges yet still straddle the gap.
    if clamps.min_clamps_under_punch == 1 and length <= clamps.width_mm:
        return nearest
    return nearest if abs(nearest) >= (length + clamps.width_mm)/2 - 1e-6 else 0.


def fixed_station(setup, length, clamps):
    """For a single native tool, translate both solids without changing their length."""
    from dataclasses import replace
    from ..geometry_backend.io.clamp_validator import PunchSegment, validate_punch_chain
    if (setup.tool_assembly or setup.punch_section_offsets_xm or setup.die_section_offsets_xm
            or not isinstance(length, (int, float)) or length <= 0):
        return setup
    x = punch_station(length, clamps)
    if not x:
        return setup
    segment = PunchSegment(x-length/2, x+length/2)
    valid = validate_punch_chain((segment,), replace(clamps, repositionable=False)).valid
    return replace(setup, station_xm_mm=x, punch_section_offsets_xm=(x,),
                   die_section_offsets_xm=(x,), station_unsupported=not valid)


def stationed_punch(profile, length, clamps):
    """Plan in station coordinates, keeping the press and all clamp blocks fixed."""
    from dataclasses import replace
    from ..geometry_backend.io.clamp_validator import PunchSegment, validate_punch_chain
    from .horn_punch import paired_layout
    pair = paired_layout(profile, length, clamps)
    if pair:
        return pair
    x = punch_station(length, clamps)
    local = clamps
    if x:
        local = replace(clamps, positions_mm=tuple(c-x for c in clamps.centres_mm),
                        clamp_count=0, repositionable=False, joints_must_be_on_clamps=True)
    parts = layout(profile, length, punch=True, clamps=local)
    valid = True
    if x and not parts:
        valid = (inventory(profile)[0] not in ("LOADED", "INVALID") and
                 validate_punch_chain((PunchSegment(-length/2, length/2),), local).valid)
    return x, parts, valid


def preview_spans(parts, length, station=0.):
    """Scale only the visual partition. Keep stock lengths unchanged."""
    total = sum(row[0] for row in parts)
    cursor = station - length / 2
    spans = []
    for nominal, _, _ in parts:
        end = cursor + length * nominal / total
        spans.append((cursor, end))
        cursor = end
    return tuple(spans)


def cutouts(parts):
    if not parts:
        return None
    left = parts[0][2] if parts[0][1] == "left" else 0
    right = parts[-1][2] if parts[-1][1] == "right" else 0
    return (left, right) if left or right else None
