"""Detached folding arithmetic. Inputs contain no session, CAD or UI handles."""
from functools import lru_cache

from .collision_bounds import separated
from .segments import candidates


def _ranked(profile, length, opposite, tool, virtual, previous, weights, stop):
    return tuple(candidates(profile, length, opposite, tool=tool, virtual=virtual,
                            previous=previous, weights=dict(weights) if weights is not None else None,
                            stop=stop))


def _possible_pairs(boxes, first, stop):
    # Preserve the exact traversal order. Invalid bounds always go to OCC.
    return tuple(tuple(j for j in range(i+1, len(boxes))
                       if boxes[i] is None or boxes[j] is None
                       or not separated(boxes[i], boxes[j], 1e-7))
                 for i in range(first, stop))


class FoldingWork:
    def __init__(self, job):
        self.job = job
        # The LRU belongs to this review, never a global tool catalogue.
        self.ranked = lru_cache(maxsize=16)(_ranked)

    def candidates(self, profile, length, opposite, *, tool, virtual, previous, weights):
        frozen = tuple(sorted(weights.items())) if weights is not None else None
        # The worker caches immutable rows, each family gets a fresh iterator.
        yield from self.job.run(self.ranked, profile, length, opposite, tool, virtual,
                                previous, frozen, self.job.stopped)

    def pairs(self, sheet, machine):
        from .collision_bounds import bounds
        parts = (*sheet, *machine)
        boxes = tuple(bounds(shape.BoundBox) for _, shape in parts)
        batch = max(1, 32768 // len(parts))
        for first in range(0, len(sheet), batch):
            stop = min(first+batch, len(sheet))
            rows = self.job.box_pairs(boxes, first, stop)
            if rows is None:
                rows = self.job.run(_possible_pairs, boxes, first, stop)
            for i, indices in enumerate(rows, first):
                for j in indices:
                    yield (*parts[i], *parts[j])
