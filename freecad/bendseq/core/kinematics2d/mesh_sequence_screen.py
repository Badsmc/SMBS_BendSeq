"""Time-budgeted triangle surface screen for the press-cycle poses."""
from collections import OrderedDict
from threading import local
from copy import copy
from functools import partial
from dataclasses import dataclass
from math import isfinite
from time import perf_counter

from .press_cycle import CyclePhase, PressCycleController
from .preview_mesh_3d import build_sheet_preview_faces


class _CandidateRejected(Exception):
    """Stop one automatic trial after an OCC-confirmed blocking collision."""


class MeshBudgetExpired(Exception):
    pass


def _bounds(points):
    return tuple((min(axis), max(axis)) for axis in zip(*points))


def _overlaps(a, b):
    return (a[2][0] <= b[2][1] and b[2][0] <= a[2][1]
            and a[1][0] <= b[1][1] and b[1][0] <= a[1][1]
            and a[0][0] <= b[0][1] and b[0][0] <= a[0][1])


def _sub(a, b):
    return a[0]-b[0], a[1]-b[1], a[2]-b[2]


def _dot(a, b):
    return sum((a[0]*b[0], a[1]*b[1], a[2]*b[2]))


def _cross(a, b):
    x, y, z = a
    u, v, w = b
    return y*w-z*v, z*u-x*w, x*v-y*u


def _pierces(start, end, triangle):
    """Transverse crossing of the triangle interior by the open segment."""
    a, b, c = triangle
    ab, ac = _sub(b, a), _sub(c, a)
    direction = _sub(end, start)
    h = _cross(direction, ac)
    det = _dot(ab, h)
    if abs(det) <= 1e-10:
        return False
    offset = _sub(start, a)
    u = _dot(offset, h) / det
    eps = 1e-7
    if u <= eps or u >= 1-eps:
        return False
    q = _cross(offset, ab)
    v = _dot(direction, q) / det
    if not (v > eps and u+v < 1-eps):
        return False
    return eps < _dot(ac, q) / det < 1-eps


@dataclass(frozen=True)
class _Node:
    bounds: tuple
    entries: tuple = ()
    children: tuple = ()


def _tree(entries, check_budget):
    check_budget()
    bounds = tuple(
        (min(box[i][0] for box, _ in entries), max(box[i][1] for box, _ in entries))
        for i in range(3)
    )
    if len(entries) <= 8:
        return _Node(bounds, tuple(entries))
    axis = max(range(3), key=lambda i: bounds[i][1] - bounds[i][0])
    ordered = sorted(entries, key=lambda entry: sum(entry[0][axis]))
    mid = len(ordered) // 2
    return _Node(bounds, children=(
        _tree(ordered[:mid], check_budget), _tree(ordered[mid:], check_budget),
    ))


def _crosses_tool(triangle, tree, ram_z, check_budget):
    # Query punch and clamps in ram coordinates. The die uses zero travel.
    (ax, ay, az), (bx, by, bz), (cx, cy, cz) = triangle
    az, bz, cz = az-ram_z, bz-ram_z, cz-ram_z
    x, y, z = tree.bounds
    zlo, zhi = min(az, bz, cz), max(az, bz, cz)
    if zhi < z[0] or zlo > z[1]:
        return False
    ylo, yhi = min(ay, by, cy), max(ay, by, cy)
    if yhi < y[0] or ylo > y[1]:
        return False
    xlo, xhi = min(ax, bx, cx), max(ax, bx, cx)
    if xhi < x[0] or xlo > x[1]:
        return False
    bounds = ((xlo, xhi), (ylo, yhi), (zlo, zhi))
    triangle = ((ax, ay, az), (bx, by, bz), (cx, cy, cz))
    stack = [tree]
    while stack:
        check_budget()
        node = stack.pop()
        if node is not tree and not _overlaps(bounds, node.bounds):
            continue
        stack.extend(node.children)
        for other_bounds, other in node.entries:
            if not _overlaps(bounds, other_bounds):
                continue
            for edges, target in ((triangle, other), (other, triangle)):
                a, b, c = edges
                if (_pierces(c, a, target) or _pierces(a, b, target)
                        or _pierces(b, c, target)):
                    return True
    return False


_mesh_state = local()
_MAX_TOOLS = 12
_MAX_TRIANGLES = 60000


def _build_tree(triangles, deadline, cancelled):
    """Only numeric tuples cross the worker boundary."""
    def check():
        if cancelled() or perf_counter() >= deadline:
            raise MeshBudgetExpired

    entries = []
    for index, triangle in enumerate(triangles):
        if index % 256 == 0:
            check()
        entries.append((_bounds(triangle), triangle))
    return _tree(entries, check)


def _prepared_mesh(kind, tool, check_budget, need_tree):
    return run_inline(_mesh_preparation(kind, tool, check_budget, need_tree, float("inf")))


def _mesh_preparation(kind, tool, check_budget, need_tree, deadline):
    """Reuse immutable local triangles and BVH, never mutable CAD shapes."""
    check_budget()
    cache = getattr(_mesh_state, "cache", None)
    if cache is None:
        cache = _mesh_state.cache = OrderedDict()
    generation = getattr(tool, "mesh_generation", None)
    key = (generation, kind, getattr(tool, "ram_z_mm", 0.0))
    cached = cache.get(key)
    if cached is None:
        vertices, facets = tool.machine_shape.tessellate(0.1)
        check_budget()
        points = [(float(v.x), float(v.y), float(v.z)) for v in vertices]
        if not facets or not all(isfinite(c) for p in points for c in p):
            raise ValueError("Invalid tooling mesh: " + kind)
        triangles = tuple(tuple(points[i] for i in facet) for facet in facets)
        tree = None
    else:
        triangles, tree = cached
    if need_tree and tree is None:
        tree = yield partial(_build_tree, triangles, deadline)
    check_budget()
    if generation is not None and len(triangles) <= _MAX_TRIANGLES:
        cache[key] = (triangles, tree)
        cache.move_to_end(key)
        while len(cache) > _MAX_TOOLS or sum(len(v[0]) for v in cache.values()) > _MAX_TRIANGLES:
            cache.popitem(last=False)
    return triangles, tree


def _native_tools(tooling, virtual_length, check_budget=lambda: None):
    """Load the same machine-space CAD mesh for collision screening and display.

    The punch mesh is at ram Z=0. Both consumers apply the saved ram height
    as a translation, with no modification of the die.
    """
    from .native_tool_loader import load_native_die, load_native_punch
    from .physical_validation_25d import _source_path
    from .tooling_assembly import native_section_options

    for kind, load in (("punch", load_native_punch), ("die", load_native_die)):
        check_budget()
        path = _source_path(getattr(tooling, kind))
        if path is None:
            raise ValueError("No verified FCStd for " + kind)
        length = virtual_length
        if kind == "die" and virtual_length is not None:
            length = getattr(tooling, "die_length_override_mm", None) or virtual_length
        tool = load(path, virtual_length_mm=length, **native_section_options(tooling, kind))
        check_budget()
        yield kind, tool


def native_cutouts(tooling, length, virtual_length, virtual_clamps):
    """Same inherited end-zone rules for detached and owner-thread reviews."""
    if virtual_length is not None:
        from .virtual_segments import cutouts as selected_cutouts, layout
        saved = getattr(tooling, "virtual_segments", ())
        parts = saved[0] if saved else layout(getattr(tooling, "punch", None), length, punch=True, clamps=virtual_clamps)
        return selected_cutouts(parts)
    from .segment_assembly_planner import punch_cutouts
    return punch_cutouts(tooling)


def native_tool_meshes(tooling, virtual_length, check_budget=lambda: None):
    for kind, tool in _native_tools(tooling, virtual_length, check_budget):
        triangles, _ = _prepared_mesh(kind, tool, check_budget, False)
        yield kind, tool, triangles


def _native_tool_trees(tooling, virtual_length, check_budget, deadline, virtual_clamps=None, *, native_only=False):
    tools = {}
    for kind, tool in _native_tools(tooling, virtual_length, check_budget):
        yield None
        tree = None
        if not native_only:
            _, tree = yield from _mesh_preparation(kind, tool, check_budget, True, deadline)
        tools[kind] = (tool, tree)
    if getattr(tooling, "station_layout", None) or getattr(virtual_clamps, "centres_mm", ()):
        from .station_cad import clamp_obstacle
        clamps = clamp_obstacle(tooling, tools["punch"][0], virtual_clamps)
        tree = None
        if not native_only:
            _, tree = yield from _mesh_preparation("clamps", clamps, check_budget, True, deadline)
        tools["clamps"] = (clamps, tree)
    return tools


class PanelGeometry:
    """Reusable source panels. Never cache poses, bend zones or findings."""

    @classmethod
    def for_session(cls, session):
        # Auto, direct checks and folding consume the same unplaced solids.
        state = getattr(session, "fold_state", None)
        bends = getattr(state, "ordered_bends", None)
        if not bends or not getattr(session, "panel_build", None):
            return cls()
        from .source_geometry import source_geometry
        source = source_geometry(session, bends[0].bend_zone.thickness_mm)
        if source.mesh is None:
            source.mesh = cls()
            source.mesh._shared = True
        return source.mesh

    def __init__(self):
        self._shared = False
        self._key = None
        self._sources = ()
        self._data = None

    def prepare(self, session, state, check_budget):
        return run_inline(self.prepare_steps(session, state, check_budget))

    def prepare_steps(self, session, state, check_budget):
        check_budget()
        build = getattr(session, "panel_build", None)
        faces = tuple(getattr(build, "panel_faces", ()) or ())
        panels = tuple(getattr(build, "panels", ()) or ())
        if not faces or not panels:
            return {}, {}
        ids = tuple(panel.panel_id for panel in panels)
        thickness = state.ordered_bends[0].bend_zone.thickness_mm
        source = None
        if self._shared:
            from .source_geometry import source_geometry
            source = source_geometry(session, thickness)
        key = (ids, thickness, tuple(map(id, faces)), frozenset(state.graph.panels),
               source.key if source is not None else None)
        if self._key != key or self._sources[0] is not build:
            # Publish only a complete, validated build. Hold face references
            # while using their identities, even if the session replaces them.
            prisms = dict(source.prisms) if source is not None else {}
            meshes = yield from _panel_meshes(session, state, check_budget, prisms)
            check_budget()
            if source is not None and source.mesh is self:
                source.prisms.update(prisms)
                if sum(len(points) + len(tris) for points, tris in meshes.values()) > 300000:
                    source.mesh = None  # Limit retention to this job for exceptionally large parts.
            self._sources = (build, faces)
            self._data = meshes, prisms
            self._key = key
        return self._data


def _panel_meshes(session, state, check_budget, prisms=None):
    """Tessellate rigid CAD panels once, preserving their through holes."""
    panel_build = getattr(session, "panel_build", None)
    faces = getattr(panel_build, "panel_faces", ())
    panels = getattr(panel_build, "panels", ())
    if not faces or not panels:
        return {}
    import FreeCAD as App
    from .native_bend_solid_3d import _source_panel_prism

    thickness = state.ordered_bends[0].bend_zone.thickness_mm
    meshes = {}
    for panel, face in zip(panels, faces):
        yield None
        check_budget()
        solid = _source_panel_prism(panel.panel_id, face, thickness, App, prisms)
        vertices, facets = solid.tessellate(0.1)
        check_budget()
        if not facets:
            raise ValueError("Empty mesh for panel " + panel.panel_id)
        points = tuple((float(v.x), float(v.y), float(v.z)) for v in vertices)
        facets = tuple(tuple(facet) for facet in facets)
        if any(len(facet) != 3 or any(not 0 <= i < len(points) for i in facet) for facet in facets):
            raise ValueError("Invalid mesh facets for panel " + panel.panel_id)
        meshes[panel.panel_id] = (points, facets)
    if set(meshes) != set(state.graph.panels):
        raise ValueError("Mesh panel geometry does not match the workpiece")
    return meshes


class SheetSamples:
    """Numeric sheet poses shared only by candidates of one operation."""
    def __init__(self):
        self.poses = {}
        self.remaining = 24000
        self.remaining_vertices = 72000
        self.hits = 0
        kinds = ("punch", "die", "clamps")
        self.crossings = {k: {} for k in kinds}
        self.crossing_hits = 0
        self.clear_tools = {k: set() for k in kinds}
        self.volumes = {k: {} for k in kinds}
        self.skips = dict.fromkeys(kinds, 0)
        self.occ_hits = dict.fromkeys(kinds, 0)
        self.occ_calls = 0
        self.occ_seconds = 0.0

    def get(self, key):
        sample = self.poses.get(key)
        if sample is not None:
            self.hits += 1
        return sample

    def remember(self, key, sample):
        vertices = getattr(sample, "vertex_count", 3*len(sample))
        if (sample and len(self.poses) < 12 and len(sample) <= self.remaining
                and vertices <= self.remaining_vertices and key not in self.poses):
            self.poses[key] = sample
            self.remaining -= len(sample)
            self.remaining_vertices -= vertices


@dataclass(frozen=True)
class _SheetPart:
    component: str
    points: tuple
    facets: tuple
    bounds: tuple


@dataclass(frozen=True)
class _SheetSample:
    """Indexed numeric mesh; transform vertices once, keep faces as indices."""
    parts: tuple
    component_bounds: tuple
    triangle_count: int
    vertex_count: int

    def __len__(self):
        return self.triangle_count

    def __iter__(self):
        for part in self.parts:
            for i, j, k in part.facets:
                yield part.component, (part.points[i], part.points[j], part.points[k])


class _PlacedMeshes(dict):
    """Vertices are already in machine space."""


def _place_panels(rows, placement, cancelled):
    result = _PlacedMeshes()
    for key, transform, points, facets in rows:
        vertices = []
        for i, point in enumerate(points):
            if i % 512 == 0 and cancelled():
                raise MeshBudgetExpired
            vertices.append(placement.apply(transform.point(point)))
        result[key] = (tuple(vertices), facets)
    return result


def _sheet_geometry(session, cycle, panel_meshes, placement):
    from freecad.bendseq.ui.tool_cap_triangulation import triangulate_tool_cap

    state = cycle.sequence.fold_state
    for panel_id, (points, facets) in panel_meshes.items():
        transform = state.transforms[panel_id]
        placed = (points if isinstance(panel_meshes, _PlacedMeshes)
                  else tuple(placement.apply(transform.point(p)) for p in points))
        yield panel_id, placed, facets

    faces = build_sheet_preview_faces(
        state, {} if panel_meshes else session.panel_vertices_xy,
        cycle.active_bend_id, None,
        machine_placement=placement,
        panel_meshes=getattr(session.unfold_data, "panel_meshes", None),
    )
    for face in faces:
        vertices = tuple((depth, -s, z) for s, depth, z in face.vertices)
        if len(vertices) <= 4 and face.kind not in ("panel_top", "panel_bottom"):
            indices = ((0, i, i+1) for i in range(1, len(vertices)-1))
        elif len(vertices) == 3:
            indices = ((0, 1, 2),)
        else:
            normal = max(
                (_cross(_sub(vertices[i], vertices[0]), _sub(vertices[i+1], vertices[0]))
                 for i in range(1, len(vertices)-1)),
                key=lambda v: _dot(v, v),
            )
            axis = max(range(3), key=lambda i: abs(normal[i]))
            axes = [i for i in range(3) if i != axis]
            indices = triangulate_tool_cap(
                tuple((p[axes[0]], 0., p[axes[1]]) for p in vertices)
            )
        yield face.identifier, vertices, tuple(indices)


@dataclass(frozen=True)
class _SheetGeometry:
    """One traversal of grouped facets, also iterable as the flat mesh stream."""
    chunks: object

    def __iter__(self):
        for component, points, facets in self.chunks:
            for i, j, k in facets:
                yield component, (points[i], points[j], points[k])


def _sheet_triangles(session, cycle, panel_meshes, placement):
    return _SheetGeometry(_sheet_geometry(session, cycle, panel_meshes, placement))


def _sheet_sample(session, cycle, panel_meshes, placement, check_budget):
    """Build bounds once per pose, before expanding any candidate triangles.

    Include even unused vertices in the bounds (conservative), but use only
    facet vertices for the actual intersection and loading-reach calculations.
    No OCC or Qt objects are retained in the sample.
    """
    if panel_meshes and sum(len(points) for points, _ in panel_meshes.values()) >= 2048:
        from .panel_kinematics import RigidTransform
        from .workpiece_placement_3d import PlacementTransform3D
        transforms = cycle.sequence.fold_state.transforms
        if type(placement) is PlacementTransform3D and all(
                type(transforms[k]) is RigidTransform for k in panel_meshes):
            check_budget()
            rows = tuple((k, transforms[k], pts, facets) for k, (pts, facets) in panel_meshes.items())
            panel_meshes = yield partial(_place_panels, rows, placement)
            check_budget()
    source = _sheet_triangles(session, cycle, panel_meshes, placement)
    if not isinstance(source, _SheetGeometry):
        # A caller supplying a flat triangle stream can still use the same
        # screen; preserve its traversal order without requiring indexed data.
        triangles = []
        for item in source:
            check_budget()
            triangles.append(item)
            if len(triangles) % 2048 == 0:
                yield None
        return tuple(triangles)
    parts, boxes = [], {}
    triangles = vertices = 0
    for component, points, facets in source.chunks:
        check_budget()
        if not facets:
            continue
        # Do not let non-finite geometry evade broad phase tests.
        if not all(isfinite(c) for p in points for c in p):
            raise ValueError("Invalid sheet mesh: " + component)
        bounds = _bounds(points)
        old = boxes.get(component, bounds)
        boxes[component] = tuple((min(a, c), max(b, d)) for (a, b), (c, d) in zip(old, bounds))
        parts.append(_SheetPart(component, points, facets, bounds))
        triangles += len(facets)
        vertices += len(points)
        # Yield between large parts rather than materialising every triangle.
        if len(facets) >= 2048 or len(parts) % 32 == 0:
            yield None
    check_budget()
    return _SheetSample(tuple(parts), tuple(boxes.items()), triangles, vertices)


def _confirm_crossing(session, state, component, placement, tool_shape, prisms, check_budget, end_zone_length=None, min_overlap_mm3=1e-4, *, pose_shapes=None):
    """Measure common volume only for the component flagged by Mesh."""
    import FreeCAD as App

    from .native_bend_solid_3d import (
        _apply_rigid_transform, _source_panel_prism, build_bend_zone_solid,
    )
    from .native_collision_3d import (
        _evaluate_common_volume, classify_punch_overlap_zones,
        PunchCollisionZoneClassification,
    )

    check_budget()
    shape = pose_shapes.get(component) if pose_shapes is not None else None
    if shape is None and component in state.bends:
        shape = build_bend_zone_solid(state, component, segments=64).shape
        shape = _apply_rigid_transform(shape, placement, App)
    elif shape is None:
        prism = prisms.get(component)
        if prism is None:
            panel_build = session.panel_build
            face = next(face for panel, face in zip(panel_build.panels, panel_build.panel_faces)
                        if panel.panel_id == component)
            thickness = state.ordered_bends[0].bend_zone.thickness_mm
            prism = _source_panel_prism(component, face, thickness, App, prisms)
        world_shape = _apply_rigid_transform(prism, state.transforms[component], App)
        shape = _apply_rigid_transform(world_shape, placement, App)
    check_budget()
    volume, bounds, common = _evaluate_common_volume(
        shape, tool_shape, include_bbox=True, include_shape=True,
    )
    conditional = False
    if end_zone_length is not None and volume > min_overlap_mm3:
        check_budget()
        zones = classify_punch_overlap_zones(
            shape, tool_shape, end_zone_length, _precomputed_common=common,
        )
        conditional = zones.classification is PunchCollisionZoneClassification.END_ZONE_ONLY
    if pose_shapes is not None and len(pose_shapes) < 8:
        pose_shapes[component] = shape
    return volume, bounds, conditional, shape, tool_shape, common


def _is_forming_contact_sliver(kind, phase, component, active_bend, volume, bounds, *, fraction):
    """Recognize only sub-micron forming contact on the active bend at the punch."""
    return (
        kind == "punch"
        and (phase is CyclePhase.BENDING
             or (phase is CyclePhase.RETRACT and fraction == 0.0))
        and component == active_bend
        and 0.0 < volume <= 0.001
        and bounds is not None
        and 0.0 <= bounds["zmax"] - bounds["zmin"] <= 0.001
    )


def _scan_parts(parts, reported, deadline, cancelled):
    """Screen one or more complete components, preserving first triangle indices."""
    def check():
        if cancelled() or perf_counter() >= deadline:
            raise MeshBudgetExpired

    pairs = []
    tested = set(reported)
    for index, part, candidates in parts:
        check()
        component = part.component
        active = tuple((kind, tree, travel) for kind, tree, travel in candidates
                       if (kind, component) not in tested)
        if not active:
            continue
        points = part.points
        remaining = len(active)
        for offset, (i, j, k) in enumerate(part.facets):
            check()
            triangle = points[i], points[j], points[k]
            for kind, tree, travel in active:
                pair = kind, component
                if pair not in tested and _crosses_tool(triangle, tree, travel, check):
                    tested.add(pair)
                    pairs.append((index+offset, pair))
                    remaining -= 1
            if not remaining:
                break
    return pairs


def _crossing_pairs(triangles, trees, reported, stroke, deadline, cancelled, *, indexed=False):
    """Numeric data only. Keep the first crossing per pair in traversal order."""
    def check():
        if cancelled() or perf_counter() >= deadline:
            raise MeshBudgetExpired

    pairs = []
    tested = set(reported)
    if isinstance(triangles, _SheetSample):
        # Translate the sheet interval by the same subtraction used by the
        # narrow phase, not the tool by addition (rounding at touching bounds).
        def possible(box, tree, travel):
            return _overlaps((box[0], box[1], (box[2][0]-travel, box[2][1]-travel)), tree.bounds)

        candidates = {}
        for component, bounds in triangles.component_bounds:
            check()
            candidates[component] = tuple((kind, tree, travel) for kind, tree in trees
                if (kind, component) not in tested
                for travel in (stroke if kind in ("punch", "clamps") else 0.,)
                if possible(bounds, tree, travel))
        active_parts = []
        index = 0
        for part in triangles.parts:
            check()
            active = tuple((kind, tree, travel) for kind, tree, travel in candidates[part.component]
                           if possible(part.bounds, tree, travel))
            if active:
                active_parts.append((index, part, active))
            index += len(part.facets)
        from .parallel_mesh import active_pool
        pool = active_pool()
        found = pool.scan(active_parts, deadline, cancelled) if pool is not None else None
        if found is None:
            found = _scan_parts(active_parts, tested, deadline, cancelled)
        else:
            # Workers handle disjoint components; restore exactly the same
            # triangle and native tool order before owner-thread OCC checks.
            order = {kind: i for i, (kind, _) in enumerate(trees)}
            found.sort(key=lambda row: (row[0], order[row[1][0]]))
        return found if indexed else [pair for _, pair in found]
    for index, (component, triangle) in enumerate(triangles):
        check()
        for kind, tree in trees:
            pair = kind, component
            if pair in tested:
                continue
            ram_z = stroke if kind in ("punch", "clamps") else 0.0
            if _crosses_tool(triangle, tree, ram_z, check):
                tested.add(pair)
                pairs.append((index, pair) if indexed else pair)
    return pairs


def _sample_pairs(samples, keys, triangles, trees, reported, stroke, deadline):
    """Reuse complete mesh scans, never a clearance verdict from a filtered scan.

    A component crossing must still go through OCC and the phase-specific
    contact rules. Merge by triangle and native tool order so an early exit
    reports the same first obstacle as a fresh two-tool traversal.
    """
    if not keys:
        return (yield partial(_crossing_pairs, triangles, trees, frozenset(reported), stroke, deadline))
    pending, hits = [], []
    for kind, tree in trees:
        key = keys.get(kind)
        if kind not in keys:
            pending.append((kind, tree))
        elif key in samples.clear_tools[kind]:
            samples.skips[kind] += 1
        elif key in samples.crossings[kind]:
            samples.crossing_hits += 1
            hits.extend(row for row in samples.crossings[kind][key] if row[1] not in reported)
        else:
            pending.append((kind, tree))
    if pending:
        found = yield partial(_crossing_pairs, triangles, tuple(pending), frozenset(reported),
                              stroke, deadline, indexed=True)
        for kind, _ in pending:
            if kind not in keys or any(k == kind for k, _ in reported):
                continue
            rows = tuple(row for row in found if row[1][0] == kind)
            if not rows and len(samples.clear_tools[kind]) < 128:
                samples.clear_tools[kind].add(keys[kind])
            elif 0 < len(rows) <= 32 and len(samples.crossings[kind]) < 128:
                samples.crossings[kind][keys[kind]] = rows
        hits.extend(found)
    if hits:
        order = {kind: i for i, (kind, _) in enumerate(trees)}
        hits.sort(key=lambda row: (row[0], order[row[1][0]]))
    return [pair for _, pair in hits]


def run_inline(steps):
    """Drive the same screening pipeline for scripts and headless tests."""
    value = error = None
    while True:
        try:
            task = steps.throw(error) if error is not None else steps.send(value)
        except StopIteration as result:
            return result.value
        error = None
        try:
            value = None if task is None else task(lambda: False)
        except Exception as exc:
            error = exc


def screen_mesh_sequence(*args, **kwargs):
    return run_inline(mesh_steps(*args, **kwargs))


def _time_task(task, elapsed, cancelled):
    # The worker receives only numeric work and its own timing slot.
    start = perf_counter()
    try:
        return task(cancelled)
    finally:
        elapsed[0] = perf_counter() - start


class ScreenProfile:
    """Exclusive wall times for one screen. Debug logging only."""
    def __init__(self):
        self.seconds = dict(panels=0., tools=0., sheet=0., confirmation=0.,
                            tree_build=0., mesh=0., dispatch=0., ui_yield=0.)
        self.phase = "panels"
        self.start = perf_counter()

    def switch(self, phase):
        now = perf_counter()
        self.seconds[self.phase] += now - self.start
        self.phase, self.start = phase, now

    def drive(self, steps):
        value = error = None
        self.start = perf_counter()
        try:
            while True:
                try:
                    task = steps.throw(error) if error is not None else steps.send(value)
                except StopIteration as result:
                    return result.value
                error = None
                phase = self.phase
                self.switch("ui_yield" if task is None else "dispatch")
                elapsed = [0.]
                try:
                    value = yield None if task is None else partial(_time_task, task, elapsed)
                except Exception as exc:
                    error = exc
                finally:
                    self.switch(phase)
                    if task is not None:
                        name = "tree_build" if getattr(task, "func", None) is _build_tree else "mesh"
                        self.seconds[name] += elapsed[0]
                        self.seconds["dispatch"] -= elapsed[0]
        finally:
            self.switch(self.phase)
            steps.close()


def mesh_steps(*args, profile=None, **kwargs):
    steps = _mesh_steps(*args, profile=profile, **kwargs)
    return steps if profile is None else profile.drive(steps)


def _observer_projection_allowed(observer,native_only,on_collision,callback_readonly):
    """Unknown collision callbacks may mutate CAD, even after they return."""
    allowed = native_only and (on_collision is None or callback_readonly is True)
    if not allowed and getattr(type(observer),"disable_forming_projection",None) is not None:
        observer.disable_forming_projection()
    return allowed


def _mesh_steps(session, preview_cycle, order, *, budget_seconds=60.0, min_overlap_mm3=1e-4,
                         progress=None, on_collision=None, operation_tools=None, start_index=0, virtual_clamps=None,
                         panel_geometry=None, sheet_samples=None, profile=None, stop_on_collision=False, reviewed_rows=None,
                         mode="quick", observer=None,observer_callback_readonly=False, detached_tools=None):
    """Check sampled surfaces in the current operation order using CAD tool meshes."""
    if mode in ("extended","diagnostic") and observer is None:
        raise ValueError("Extended CNC review requires a machine observer")
    start = perf_counter()
    # Full sequences and collision visualisation always collect every finding.
    stop_on_collision = stop_on_collision and len(order) == 1 and on_collision is None

    def check_budget():
        if perf_counter() - start >= budget_seconds:
            raise MeshBudgetExpired

    sequence = copy(preview_cycle.sequence)
    sequence.fold_state = copy(sequence.fold_state)
    if start_index and hasattr(sequence, "seek_staged_operation_start"):
        sequence.seek_staged_operation_start(start_index)
    else:
        # Plain sequence adapters used by headless callers.
        sequence.reset()
        if start_index:
            for previous in sequence.operation_steps[:start_index]:
                sequence.fold_state.set_angle(previous.bend_id, previous.target_angle_deg)
            sequence.select_operation(start_index)
    operation_tools = operation_tools or {}
    fallback = getattr(preview_cycle, "manual_tooling", preview_cycle.tooling)
    tooling = copy(operation_tools.get(order[0], fallback) if order else fallback)
    tool_cache = {}
    model_spans = {}
    transfer_rotations, loading_reach = {}, {}
    motion = {}
    finished, findings, unresolved = [], [], []
    unassigned = []
    unconfirmed_crossings = 0
    forming_contact_slivers = []
    conditional_findings = []
    if panel_geometry is None:
        panel_geometry = PanelGeometry.for_session(session)
    samples = 0
    reason = ""
    try:
        cycle = PressCycleController(sequence, tooling, config=preview_cycle.config)
        cycle.loading_orientation_by_bend = getattr(preview_cycle, "loading_orientation_by_bend", {})
        cycle.loading_rear_frame_for_step = getattr(preview_cycle, "loading_rear_frame_for_step", None)
        cycle.assisted_retract_preview_bends = set(preview_cycle.assisted_retract_preview_bends)
        # Extended reviews use exact solid bounds and OCC confirmation, not
        # triangle crossings. Do not construct both representations. The
        # candidate-search cache still requires its original numeric meshes.
        native_only = observer is not None and sheet_samples is None
        projection_allowed = _observer_projection_allowed(observer,native_only,on_collision,
                                                          observer_callback_readonly)
        if native_only:
            panel_meshes = {}
            # Fully reused cycles never need detached native sheet geometry.
            panel_prisms = None
        else:
            panel_meshes, panel_prisms = yield from panel_geometry.prepare_steps(session, sequence.fold_state, check_budget)
        for index, operation_id in enumerate(order):
            check_budget()
            sequence.select_operation(start_index + index)
            bend_id = cycle.active_bend_id
            if operation_id != sequence.active_operation_id:
                raise ValueError("Mesh sequence does not match the simulation order")
            if progress is not None:
                progress(index, len(order), operation_id)
            yield None
            source = operation_tools.get(operation_id, fallback)
            if operation_id in operation_tools and (source.die is None or (
                    getattr(source, "station_unsupported", False) and not getattr(source, "preview_clamp_minimum", 0))):
                unassigned.append(operation_id)
                step = sequence.operation_steps[start_index + index]
                sequence.fold_state.set_angle(step.bend_id, step.target_angle_deg)
                continue
            if operation_tools:
                cycle.tooling = tooling = copy(source)
            cycle._sync_bounds_and_orientation_for_active_bend()
            bend = sequence.fold_state.bends[bend_id]
            if observer is None and reviewed_rows and operation_id in reviewed_rows and on_collision is not None:
                # Replay the final formed state so subsequent operations still
                # use the same geometry and cycle state as a full run.
                sequence.fold_state.set_angle(bend_id, cycle.target_angle_deg)
                cycle.phase = CyclePhase.RETRACT
                cycle.ram_z_mm = cycle.upper_z_mm
                motion[operation_id] = reviewed_rows[operation_id]
                finished.append(operation_id)
                continue
            reuse = getattr(observer,"reuse",{}).get(operation_id) if native_only else None
            geometry_free = (reuse and observer_callback_readonly and profile is None
                             and callable(getattr(observer,"restores_without_geometry",None))
                             and observer.restores_without_geometry(start_index+index,operation_id))
            if geometry_free:
                tools = None
            else:
                if native_only and panel_prisms is None:
                    from .source_geometry import source_geometry
                    thickness = sequence.fold_state.ordered_bends[0].bend_zone.thickness_mm
                    panel_prisms = dict(source_geometry(session, thickness).prisms)
                points = bend.axis_xyz
                length = sum((a-b)**2 for a,b in zip(*points))**0.5
                length = getattr(tooling, "length_override_mm", None) or length
                virtual_length = length if tooling.match_active_bend_length else None
                stack = getattr(source, "station_layout", None)
                cache_key = (stack if stack else id(source), virtual_length)
                if profile:
                    profile.switch("tools")
                if detached_tools is not None:
                    if not native_only:
                        raise ValueError("Detached tool input is native-only")
                    tools = detached_tools[operation_id][0]
                elif cache_key not in tool_cache:
                    if len(tool_cache) >= 12:
                        tool_cache.pop(next(iter(tool_cache)))
                    options = {} if virtual_clamps is None else {"virtual_clamps": virtual_clamps}
                    if native_only:
                        options["native_only"] = True
                    tool_cache[cache_key] = yield from _native_tool_trees(
                        tooling, virtual_length, check_budget, start + budget_seconds, **options)
                if detached_tools is None:
                    tools = tool_cache[cache_key]
            if reuse:
                from copy import deepcopy
                saved,_ = reuse
                yield from observer.restore(start_index+index,operation_id,cycle,tooling,tools,
                                            check_budget,panel_prisms)
                check_budget()
                motion[operation_id] = list(deepcopy(saved.motion))
                findings.extend(deepcopy(saved.findings))
                conditional_findings.extend(deepcopy(saved.conditional))
                forming_contact_slivers.extend(deepcopy(saved.slivers))
                samples += len(saved.motion)
                unconfirmed_crossings += saved.negatives
                finished.append(operation_id)
                continue
            before_negatives = unconfirmed_crossings
            if profile:
                for kind, (tool, _) in tools.items():
                    box = getattr(tool.machine_shape, "BoundBox", None)
                    if box is not None:
                        model_spans[kind] = float(box.XLength)
            cutouts = (detached_tools[operation_id][1] if detached_tools is not None else
                       native_cutouts(tooling,length,virtual_length,virtual_clamps))
            if cutouts:
                # Any metal still intersecting after a measured cut is a hit.
                measured = {window[0] for window in getattr(tools["punch"][0], "relief_windows", ())}
                cutouts = tuple(0. if side in measured else width
                                for side, width in zip(("left", "right"), cutouts))
                if not any(cutouts):
                    cutouts = None
            checked_heights = set()
            stack_hit = False
            start_angle = cycle.current_angle_deg
            target = cycle.target_angle_deg
            from .trajectory_sampling import Sampling
            sampling = Sampling(mode)
            reported = set()
            conditional_reported = set()
            confirmed = {}
            last_confirmation_pose = None
            # Only the owner thread uses OCC solids. Callbacks can retain or
            # modify their inputs, so never share their shapes across tools.
            pose_shapes = {} if sheet_samples is not None and on_collision is None else None
            last_pose = last_triangles = None
            # Generations change on native reload, section or mounting changes.
            # Callbacks always receive freshly computed OCC geometry.
            generations = {}
            if sheet_samples is not None and on_collision is None:
                for kind, (tool, _) in tools.items():
                    generation = getattr(tool, "mesh_generation", None)
                    if generation is not None:
                        generations[kind] = (generation, getattr(tool, "punch_reversed", False),
                                             getattr(tool, "ram_z_mm", 0.0))
            all_trees = tuple((kind, tree) for kind, (_, tree) in tools.items())
            for phase in (CyclePhase.APPROACH, CyclePhase.BENDING, CyclePhase.RETRACT):
                angular = target-start_angle if phase is CyclePhase.BENDING else 0.
                linear = (0. if phase is CyclePhase.BENDING else cycle.upper_z_mm -
                          (getattr(cycle,"approach_contact_z_mm",cycle.contact_z_mm)
                           if phase is CyclePhase.APPROACH else cycle.bottom_z_mm))
                for fraction in sampling.press(angular,linear):
                    check_budget()
                    if profile:
                        profile.switch("sheet")
                    cycle.phase = phase
                    if phase is CyclePhase.APPROACH:
                        cycle.ram_z_mm = cycle.upper_z_mm + fraction*(getattr(cycle, "approach_contact_z_mm", cycle.contact_z_mm)-cycle.upper_z_mm)
                    elif phase is CyclePhase.RETRACT:
                        cycle.ram_z_mm = cycle.bottom_z_mm + fraction*(cycle.upper_z_mm-cycle.bottom_z_mm)
                    else:
                        angle = start_angle + fraction*(target-start_angle)
                        sequence.fold_state.set_angle(bend_id, angle)
                        cycle.ram_z_mm = cycle.contact_z_mm - cycle.coupled_kinematics.stroke_for_angle(abs(angle))
                    placement = cycle.current_workpiece_placement_3d()
                    if "clamps" in tools and not stack_hit and cycle.ram_z_mm not in checked_heights:
                        from .station_cad import stack_contact
                        checked_heights.add(cycle.ram_z_mm)
                        contact = stack_contact(tools, cycle.ram_z_mm, min_overlap_mm3,
                                                ("punch", "clamps") if stack else ("clamps",))
                        if contact:
                            kind, volume, bounds, die, moved, common = contact
                            result = dict(operation=operation_id, bend=bend_id, phase=phase.value,
                                          fraction=fraction, tool=kind, component="DIE",
                                          ram_z_mm=cycle.ram_z_mm, angle_deg=cycle.current_angle_deg,
                                          occ_overlap_volume_mm3=volume, overlap_bbox_xyz_mm=bounds,
                                          sampled_machine_pose=dict(angles_deg=dict(sequence.fold_state.angles),
                                                                    rotation=placement.rotation,
                                                                    translation=placement.translation))
                            findings.append(result)
                            if on_collision is not None:
                                on_collision(result, die, moved, common)
                            stack_hit = True
                    if sheet_samples is not None and phase in (CyclePhase.APPROACH, CyclePhase.RETRACT):
                        rotation = getattr(placement, "rotation", None)
                        if rotation is not None:
                            frames = transfer_rotations.setdefault(operation_id, [rotation, rotation])
                            frames[1] = rotation
                    if on_collision is not None:
                        # Keep only numeric machine poses from the full review.
                        motion.setdefault(operation_id, []).append({
                            "phase":phase.value, "fraction":fraction,
                            "angle_deg":cycle.current_angle_deg, "ram_z_mm":cycle.ram_z_mm,
                            "rotation":getattr(placement,"rotation",None),
                            "translation_mm":getattr(placement,"translation",None),
                        })
                    pose = (cycle.current_angle_deg, placement)
                    if sheet_samples is not None:
                        pose = (operation_id, bend_id, tuple(sequence.fold_state.angles.items()), pose)
                    if not native_only and pose != last_pose:
                        if pose_shapes is not None:
                            pose_shapes.clear()
                        sample = None
                        if sheet_samples is not None:
                            sample = sheet_samples.get(pose)
                        if sample is None:
                            sample = yield from _sheet_sample(session, cycle, panel_meshes, placement, check_budget)
                            if not sample:
                                raise ValueError("Empty sheet mesh: " + operation_id)
                            check_budget()
                            if sheet_samples is not None:
                                sheet_samples.remember(pose, sample)
                        last_pose, last_triangles = pose, sample
                    if observer is None and mode != "quick" and hasattr(last_triangles,"component_bounds"):
                        def box(b, z=0.):
                            return (b[0][0],b[1][0],b[2][0]+z,b[0][1],b[1][1],b[2][1]+z)
                        sampling.observe({k:box(b) for k,b in last_triangles.component_bounds},
                                         {k:box(tree.bounds,0. if k=="die" else cycle.ram_z_mm)
                                          for k,tree in all_trees},
                                         (bend_id,bend.fixed_panel,bend.moving_panel))
                    if observer is not None:
                        for _ in observer(start_index+index,operation_id,cycle,placement,tooling,tools,
                                          fraction,check_budget,panel_prisms):
                            check_budget()
                            yield None
                        pose_shapes = observer.shapes
                        # Use exact bounds for the same forming-tool feedback.
                        # Frame/gauge envelopes can cover the entire sheet even
                        # when their real geometry is distant. They are checked
                        # independently at every visited pose; do not let their
                        # coarse boxes force subdivision of the whole cycle.
                        sampling.observe(observer.sheet_bounds,
                                         {k:observer.obstacle_bounds[k] for k in tools},
                                         (bend_id,bend.fixed_panel,bend.moving_panel))
                    if sheet_samples is not None and operation_id not in loading_reach:
                        # Approach in machine coordinates. Positive Y faces the operator.
                        front = max((p[1] for _, tri in last_triangles for p in tri), default=0.)
                        rear = max((-p[1] for _, tri in last_triangles for p in tri), default=0.)
                        loading_reach[operation_id] = (max(0., front), max(0., rear))
                    # Never pass live OCC shapes, Qt callbacks or the session to a worker.
                    keys = {kind: (generation, pose, cycle.ram_z_mm if kind in ("punch", "clamps") else 0.)
                            for kind, generation in generations.items()}
                    if observer is None:
                        pairs = yield from _sample_pairs(
                            sheet_samples, keys, last_triangles, all_trees, reported, cycle.ram_z_mm,
                            start + budget_seconds)
                    else:
                        # Native boxes cover the full solids including containment.
                        # A second triangle pass cannot add any physical pairs.
                        pairs = [p for p in observer.candidates if p not in reported]
                    check_budget()
                    if not pairs:
                        samples += 1
                        continue
                    if profile:
                        profile.switch("confirmation")
                    # Retain proofs for the current sheet pose only. The die
                    # is stationary; preserve its proof as the ram moves.
                    # Discard earlier moving-tool CAD instead of retaining a
                    # BRep history across all adaptive samples.
                    confirmation_pose = (pose, cycle.ram_z_mm)
                    if confirmation_pose != last_confirmation_pose:
                        if last_confirmation_pose is None or pose != last_confirmation_pose[0]:
                            confirmed.clear()
                        else:
                            confirmed = {k:v for k,v in confirmed.items() if k[0][0]=="die"}
                        last_confirmation_pose = confirmation_pose
                    tool_shapes = {}
                    for kind, component in pairs:
                        yield None
                        check_budget()
                        pair = kind, component
                        tool = tools[kind][0]
                        ram_z = cycle.ram_z_mm if kind in ("punch", "clamps") else 0.0
                        key = pair, pose, ram_z
                        hit = {
                            "operation": operation_id, "bend": bend_id,
                            "phase": phase.value, "fraction": fraction,
                            "tool": kind, "component": component,
                            "ram_z_mm": cycle.ram_z_mm, "angle_deg": cycle.current_angle_deg,
                        }
                        try:
                            volumes = sheet_samples.volumes[kind] if kind in keys else None
                            volume_key = (keys.get(kind), component, min_overlap_mm3,
                                          cutouts if kind == "punch" else None)
                            if key not in confirmed and volumes is not None and volume_key in volumes:
                                volume, bounds, conditional = volumes[volume_key]
                                confirmed[key] = (volume, dict(bounds) if bounds is not None else None,
                                                  conditional, None, None, None)
                                sheet_samples.occ_hits[kind] += 1
                            if (key not in confirmed and projection_allowed and
                                    isfinite(min_overlap_mm3) and min_overlap_mm3>=0. and
                                    getattr(type(observer),"proves_forming_separation",None) is not None and
                                    observer.proves_forming_separation(operation_id,sequence.fold_state,
                                        placement,component,panel_prisms,kind,tool,ram_z)):
                                # A strict separation proof excludes common volume.
                                # Still record the original negative candidate,
                                # maintain all sample/phase counters and never
                                # replace an exact collision or distance witness.
                                confirmed[key] = (0.,None,False,None,None,None)
                            if key not in confirmed:
                                if kind not in tool_shapes:
                                    from .native_tool_loader import set_punch_ram_z

                                    tool_shapes[kind] = (
                                        set_punch_ram_z(tool, ram_z).machine_shape
                                        if kind in ("punch", "clamps") else tool.machine_shape
                                    )
                                occ_start = perf_counter()
                                crossing = _confirm_crossing(
                                    session, sequence.fold_state, component, placement,
                                    tool_shapes[kind], panel_prisms, check_budget,
                                    min_overlap_mm3=min_overlap_mm3, pose_shapes=pose_shapes,
                                    end_zone_length=cutouts if kind == "punch" else None,
                                )
                                check_budget()
                                confirmed[key] = (crossing if on_collision is not None else
                                                  crossing[:3] + (None, None, None))
                                del crossing
                                if sheet_samples is not None:
                                    sheet_samples.occ_calls += 1
                                    sheet_samples.occ_seconds += perf_counter() - occ_start
                                if volumes is not None and len(volumes) < 256:
                                    volume, bounds, conditional = confirmed[key][:3]
                                    volumes[volume_key] = (
                                        volume, dict(bounds) if bounds is not None else None, conditional)
                            volume, bounds, conditional, component_shape, tool_shape, common = confirmed[key]
                        except MeshBudgetExpired:
                            raise
                        except Exception as exc:
                            unresolved.append({**hit, "reason": str(exc)})
                            continue
                        if volume > min_overlap_mm3 and _is_forming_contact_sliver(
                            kind, phase, component, bend_id, volume, bounds, fraction=fraction,
                        ):
                            forming_contact_slivers.append({
                                **hit, "occ_overlap_volume_mm3": volume,
                                "overlap_bbox_xyz_mm": bounds,
                            })
                        elif volume > min_overlap_mm3:
                            result = {
                                **hit,
                                "occ_overlap_volume_mm3": volume,
                                "overlap_bbox_xyz_mm": bounds,
                                "sampled_machine_pose": {
                                    "angles_deg": dict(sequence.fold_state.angles),
                                    "rotation": placement.rotation,
                                    "translation": placement.translation,
                                },
                            }
                            if (kind == "die" and phase is CyclePhase.APPROACH and component != bend_id
                                    and sequence.fold_state.angles.get(component) and bounds
                                    and "zmin" in bounds and "zmax" in bounds):
                                result.update(formed_bend_depth_mm=bounds["zmax"]-bounds["zmin"],
                                              formed_bend_angle_deg=sequence.fold_state.angles[component])
                            if conditional:
                                if pair not in conditional_reported:
                                    conditional_findings.append(result)
                                    conditional_reported.add(pair)
                            else:
                                if on_collision is not None:
                                    on_collision(result, component_shape, tool_shape, common)
                                findings.append(result)
                                reported.add(pair)
                                if stop_on_collision and not unresolved:
                                    raise _CandidateRejected
                        else:
                            unconfirmed_crossings += 1
                    samples += 1
            if hasattr(observer,"negatives"):
                observer.negatives[operation_id] = unconfirmed_crossings-before_negatives
            finished.append(operation_id)
    except _CandidateRejected:
        # Count the sampled pose, but never mark a partial cycle completed.
        samples += 1
        reason = "FIRST_CONFIRMED_COLLISION"
    except MeshBudgetExpired:
        reason = "TIME_BUDGET"
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
    trajectory = {}
    if observer is not None:
        from .trajectory_sampling import collect_paths
        trajectory = collect_paths(observer.results,finished,findings,unresolved)
    return {
        "trajectory": trajectory,
        "motion_samples": motion,
        "model_span_mm": model_spans,
        "transfer_rotations": transfer_rotations,
        "loading_reach": loading_reach,
        "completed": finished, "pending": [op for op in order if op not in finished],
        "unassigned": unassigned,
        "findings": findings, "unresolved": unresolved,
        "forming_contact_slivers": forming_contact_slivers,
        "conditional_findings": conditional_findings,
        "mesh_crossings_without_occ_penetration": unconfirmed_crossings,
        "samples": samples, "reason": reason or ("UNASSIGNED_TOOLING" if unassigned else ""),
        "elapsed_seconds": perf_counter()-start,
    }
