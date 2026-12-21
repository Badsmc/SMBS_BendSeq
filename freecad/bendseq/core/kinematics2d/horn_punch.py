"""Handed end segments. Left and right refer to installed machine X."""
from dataclasses import replace
from functools import lru_cache

from .segment_assembly_planner import _segment_combinations, _unique_segment_orders, _validate_clamps
from ..geometry_backend.io.clamp_validator import PunchSegment


def paired_sizes(profile, length, limit):
    """Offer real left + right stock even if the mixed stock search is capped."""
    from .virtual_segments import inventory
    rows = inventory(profile)[2]
    left = {r["length_mm"] for r in rows if r.get("cutout_side") == "left"}
    right = {r["length_mm"] for r in rows if r.get("cutout_side") == "right"}
    if not left or not right:
        return ()
    minimum = length - 2*limit
    sizes = {round(a+b, 6) for a in left for b in right if minimum <= a+b <= length}
    # Check for plain filler stock only when a pair fits within the line.
    if min(left) + min(right) < length and any(not r.get("cutout_side") for r in rows):
        sizes.add(round(length, 6))
    return sorted(sizes, reverse=True)


def paired_candidate(profile, length, limit, clamps):
    """Find a clamp-supported pair without altering a die or a manual override."""
    for size in paired_sizes(profile, length, limit):
        result = paired_layout(profile, size, clamps)
        if result:
            return size, result[0], result[1]
    return None


def paired_layout(profile, length, clamps):
    """Use a real left and right segment, with plain stock between them."""
    if not getattr(clamps, "centres_mm", ()) or not hasattr(clamps, "width_mm"):
        return None
    from .virtual_segments import inventory
    rows = inventory(profile)[2]
    if not rows:
        return None
    stock = tuple((r["length_mm"], r["quantity"], r.get("cutout_side"), r.get("cutout_mm", 0))
                  for r in rows)
    return _pair(stock, round(length, 6), clamps)


@lru_cache(maxsize=256)
def _pair(stock, length, clamps):
    from .virtual_segments import preview_spans
    lefts = [(n, side, w) for n, q, side, w in stock if side == "left"]
    rights = [(n, side, w) for n, q, side, w in stock if side == "right"]
    if not lefts or not rights:
        return None
    plain = {}
    for n, q, side, w in stock:
        if not side:
            plain[n] = plain.get(n, 0) + q
    rows = [dict(length_mm=n, quantity=q) for n, q in plain.items()]
    config = replace(clamps, repositionable=False, joints_must_be_on_clamps=True)
    centers = config.centres_mm
    half = config.width_mm/2
    pairs = sorted(((l,r) for l in lefts for r in rights), key=lambda p: -(p[0][0]+p[1][0]))
    attempts = 0
    for left, right in pairs:
        gap = length - left[0] - right[0]
        if gap < -1e-6:
            continue
        options = [(0., ())] if gap <= 1e-6 else _segment_combinations(rows, gap, 0, max_states=4096)[0]
        for _, counts in options:
            if sum(q for _, q in counts) > 62:
                continue
            sizes = [size for size, q in counts for _ in range(q)]
            for order in (_unique_segment_orders(sizes, max_orders=32) if sizes else [()]):
                attempts += 1
                if attempts > 128:
                    return None
                parts = (left, *((size, "", 0) for size in order), right)
                spans = preview_spans(parts, length)
                # Search the interiors between clamp-edge crossings. Translating
                # only the punch would move the joint relative to the sheet.
                edges = {c + offset - edge for c in centers for offset in (-half, half)
                         for edge in (spans[0][0], *(b for a,b in spans))}
                edges = sorted(edges)
                stations = {0., *((a+b)/2 for a,b in zip(edges, edges[1:]))}
                for x in sorted(stations, key=lambda x: (abs(x), x)):
                    if any(not any(abs(b+x-c) < half-1e-6 for c in centers) for _, b in spans[:-1]):
                        continue
                    chain = tuple(PunchSegment(a+x,b+x) for a,b in spans)
                    if _validate_clamps(chain, config):
                        return x, parts, True
    return None


def relief_windows(tooling):
    """Resolve unambiguous measured windows only for the installed end pieces."""
    from .virtual_segments import inventory
    saved = getattr(tooling, "virtual_segments", ())
    parts = saved[0] if saved else ()
    if parts:
        length = getattr(tooling, "length_override_mm", None) or getattr(tooling, "active_bend_length_mm", None)
        if length and abs(sum(p[0] for p in parts)-length) > 1e-6:
            # A visually scaled partition is not a measured physical segment.
            return ()
    else:
        assembly = getattr(tooling, "tool_assembly", None)
        widths = getattr(assembly, "punch_cutouts_mm", None)
        if not widths or not any(widths):
            return ()
        spans = assembly.punch_spans_xm
        parts = tuple((b-a, side, width) for (a,b),side,width in
                      zip((spans[0], spans[-1]), ("left","right"), widths))
    if not (parts[0][2] or parts[-1][2]):
        return ()
    rows = inventory(tooling.punch)[2]
    result = []
    for side, (size, hand, width) in zip(("left", "right"), (parts[0], parts[-1])):
        if side != hand or not width:
            continue
        matches = {(r.get("cutout_bottom_mm"), r.get("cutout_top_mm"))
                   for r in rows if r.get("cutout_side") == side and r["cutout_mm"] == width
                   and abs(r["length_mm"]-size) < 1e-6}
        if len(matches) == 1:
            low, high = matches.pop()
            if low is not None and high is not None:
                result.append((side, width, low, high))
    return tuple(result)


def cut_windows(shape, span, ram_z, windows):
    """Subtract measured rectangular through-reliefs only, preserving the toe."""
    import FreeCAD as App
    import Part
    box = shape.BoundBox
    for side, width, low, high in windows:
        if (side not in ("left", "right") or not 0 < width < span[1]-span[0]
                or not 0 < low < high or high+ram_z >= box.ZMax):
            raise ValueError("Invalid punch cutout size or side")
        start = span[0]-1 if side == "left" else span[1]-width
        cutter = Part.makeBox(width+1, box.YLength+2, high-low,
                              App.Vector(start, box.YMin-1, ram_z+low))
        before = shape
        shape = shape.cut(cutter)
        if (shape.isNull() or not shape.isValid() or len(shape.Solids) != len(before.Solids)
                or not 0 < shape.Volume < before.Volume):
            raise ValueError("Invalid punch cutout size or side")
    return shape
