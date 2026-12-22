"""Initial placement of one new station. Never re-pack saved or hand-edited rows."""
from dataclasses import replace

from .stations import _supports
from ..core.kinematics2d.horn_punch import supported_offsets


def punch_origin(layout):
    """Follow a single continuous upper row, never guess between stations."""
    row = layout.row("punch")
    if not row:
        return None
    if any(abs(a.span[1]-b.span[0]) > 1e-6 or
           (a.tool, a.reverse) != (b.tool, b.reverse) for a,b in zip(row,row[1:])):
        return None
    return (row[0].span[0] + row[-1].span[1]) / 2


def centered(layout, config, width, *, fixed_origin=False):
    """Keep insertion order within each row and translate the whole setup together."""
    pieces = list(layout.pieces)
    for kind in ("punch", "die"):
        indices = [i for i, p in enumerate(pieces) if p.kind == kind]
        if len({(pieces[i].tool, pieces[i].reverse) for i in indices}) > 1:
            return layout  # Separate working profiles require explicit positioning.
        # Hands are encoded along machine X, opposite the operator's screen.
        # Keep plain stock in insertion order, with reliefs at the outer ends.
        indices.sort(key=lambda i: {"left":-1, "right":1}.get(pieces[i].side,0))
        cursor = -sum(pieces[i].length for i in indices) / 2
        for i in indices:
            p = pieces[i]
            pieces[i] = replace(p, x=cursor + p.length / 2)
            cursor += p.length

    def place(x):
        return replace(layout, origin=x, pieces=tuple(replace(p, x=p.x+x) for p in pieces))

    spans = tuple(p.span for p in pieces if p.kind == "punch")
    # Keep interactive work bounded for large inventories. The final validation
    # applies in all cases, including incomplete layouts and manually entered X₀.
    if spans and not fixed_origin and len(spans)*len(layout.clamps) <= 1024:
        for x in supported_offsets(spans, layout.clamps, config.width_mm/2):
            candidate = place(x)
            try:
                _supports(candidate, config, width)
            except ValueError:
                continue
            return candidate
    return place(layout.origin)
