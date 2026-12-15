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
    _plan.cache_clear()


def layout(profile, length, *, punch):
    from ...user_data_migration import relocated_path
    source = getattr(profile, "source_file", None)
    if not source or not str(source).lower().endswith(".fcstd"):
        return ()
    path = Path(relocated_path(source)).expanduser()
    try:
        stamp = path.with_suffix(".tooling.json").stat()
    except FileNotFoundError:
        return ()
    return _plan(path, stamp.st_mtime_ns, stamp.st_size, round(length, 6), punch)


@lru_cache(maxsize=256)
def _plan(path, modified, size, length, punch):
    rows = read_positions(path)
    if not rows or length <= 0:
        return ()
    stock = {}
    ends = {"left": {}, "right": {}}
    for row in rows:
        nominal = row["length_mm"]
        stock[nominal] = stock.get(nominal, 0) + row["quantity"]
        if punch and row.get("cutout_side"):
            side = ends[row["cutout_side"]]
            side[nominal] = max(side.get(nominal, 0), row["cutout_mm"])
    inventory = [dict(length_mm=k, quantity=v) for k, v in stock.items()]
    choices, limited = _segment_combinations(inventory, length, max(stock))
    if not choices:
        return ()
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


def preview_spans(parts, length):
    """Scale only the visual partition. Keep stock lengths unchanged."""
    total = sum(row[0] for row in parts)
    cursor = -length / 2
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
