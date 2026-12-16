"""Reconstruct flat PDF surfaces without stroking internal mesh edges."""
from collections import defaultdict
from dataclasses import replace
from math import hypot

from .pdf_cross_section import contours
from .pdf_export_options import face_layer


def _normal(a, b, c):
    x, y, z = (u-v for u, v in zip(b, a))
    i, j, k = (u-v for u, v in zip(c, a))
    n = (y*k-z*j, z*i-x*k, x*j-y*i)
    size = hypot(*n)
    return tuple(v/size for v in n) if size else None


def flat_surfaces(faces):
    """Join only edge-connected triangles of the same panel or tool section."""
    edges = defaultdict(list)
    normals = {}
    neighbors = defaultdict(set)
    boundaries = {}
    for index, face in enumerate(faces):
        if (len(face.vertices) != 3 or face.holes or face.kind.endswith("_seam")
                or face_layer(face) not in ("part", "punch", "die", "collision")):
            continue
        normal = _normal(*face.vertices)
        points = tuple(tuple(round(v, 7) for v in p) for p in face.vertices)
        if not normal or len(set(points)) < 3:
            continue
        normals[index] = normal
        boundaries[index] = set()
        for a, b in zip(points, points[1:] + points[:1]):
            edge = (a, b) if a < b else (b, a)
            boundaries[index].add(edge)
            edges[face.kind, face.identifier, face.section_index, edge].append(index)

    for owners in edges.values():
        if len(owners) == 2:
            i, j = owners
            if abs(sum(a*b for a, b in zip(normals[i], normals[j]))) >= 1 - 1e-12:
                neighbors[i].add(j)
                neighbors[j].add(i)

    seen = set()
    for index, face in enumerate(faces):
        if index in seen:
            continue
        if index not in neighbors:
            yield face
            continue
        group = [index]
        seen.add(index)
        rim = set()
        for i in group:
            rim.symmetric_difference_update(boundaries[i])
            for j in neighbors[i]:
                if j not in seen:
                    seen.add(j)
                    group.append(j)
        loops = contours(rim, tol=1e-7)
        if not loops or not all(closed for _, closed in loops):
            yield from (faces[i] for i in group)
            continue
        # The PDF painter uses odd-even fill, so ring winding is immaterial.
        rings = [points[:-1] for points, _ in loops]
        yield replace(face, vertices=rings[0], holes=tuple(rings[1:]))
