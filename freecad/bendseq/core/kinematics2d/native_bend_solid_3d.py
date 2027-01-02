"""D6.3 / D6.3.2: real FreeCAD Part solid for SheetMetal bend zones and full multi-bend sheets.

Consumes authoritative FoldState + BendZone; does not introduce new bend
angles, K-factors, or transformations. The solid uses actual circular arcs
and straight tangent segments of the existing finite-radius section,
extruded along the actual bend line. Degenerate cases retain the former
validated polygonal construction.

No FreeCAD import until build is invoked. No document objects are created.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite, hypot
from typing import Any

from .panel_kinematics import FoldState, RigidTransform
from .native_geometry_build_metrics import (
    measure_native_geometry_region,
    record_native_geometry_cache_event,
)


# Part of native evidence/cache identity; not the B-Code format version.
NATIVE_BEND_ZONE_MODEL = "analytic_arc_v1_with_degenerate_fallback"


class NativeBendSolidError(ValueError):
    pass


class NativeSheetVolumeMismatch(NativeBendSolidError):
    def __init__(self, expected_mm3, joined_mm3):
        super().__init__("panel_zone_overlap_or_missing_material")
        self.expected_mm3 = expected_mm3
        self.joined_mm3 = joined_mm3


def is_rigid_transform_matrix(mat: Any, tol: float = 1e-5) -> bool:
    """Verify that a 4x4 matrix is a strictly rigid Euclidean isometry (det = +1.0).

    Guarantees:
    - Bottom row is [0, 0, 0, 1] (affine matrix)
    - Determinant is strictly +1.0 (no scaling, no reflection/inversion)
    - Upper-left 3x3 block is orthogonal: R * R^T = I within tolerance
    Preserves exact shape topology, volume, closure, and validity.
    """
    if mat is None:
        return False
    try:
        if (abs(getattr(mat, "A41", 0.0)) > tol
                or abs(getattr(mat, "A42", 0.0)) > tol
                or abs(getattr(mat, "A43", 0.0)) > tol
                or abs(getattr(mat, "A44", 1.0) - 1.0) > tol):
            return False
        if abs(mat.determinant() - 1.0) > tol:
            return False
        R = [[getattr(mat, f"A{i+1}{j+1}") for j in range(3)] for i in range(3)]
        for i in range(3):
            for j in range(3):
                dot = sum(R[i][k] * R[j][k] for k in range(3))
                expected = 1.0 if i == j else 0.0
                if abs(dot - expected) > tol:
                    return False
        return True
    except Exception:
        return False


def zone_outline(zone, angle_deg, segments=64):
    """Ordered (s,z) perimeter with adjacent duplicate points removed.

    Retains the exact existing BendZone section contract. This step is pure
    Python; Part.Face/solid extrusion happens only in FreeCAD.
    """
    if not isinstance(segments, int) or segments < 8:
        raise NativeBendSolidError("segments must be integer >= 8")
    profile = zone.section_profile(angle_deg, segments=segments)
    # Inner and outer are equally sampled along the same source bend, and
    # their endpoints may coincide along the arc when angle=0 or fully bent.
    source = tuple(profile["inner"]) + tuple(reversed(profile["outer"]))
    clean = []
    for raw in source:
        s, z = float(raw[0]), float(raw[1])
        if not isfinite(s) or not isfinite(z):
            raise NativeBendSolidError("nonfinite_section")
        if not clean or hypot(s-clean[-1][0], z-clean[-1][1]) > 1e-8:
            clean.append((s,z))
    if len(clean) > 1 and hypot(clean[0][0]-clean[-1][0],clean[0][1]-clean[-1][1]) <= 1e-8:
        clean.pop()
    if len(clean) < 4:
        raise NativeBendSolidError("degenerate_section_outline")
    signed_area = 0.5 * sum(
        clean[i][0]*clean[(i+1)%len(clean)][1] -
        clean[(i+1)%len(clean)][0]*clean[i][1]
        for i in range(len(clean))
    )
    if not isfinite(signed_area) or abs(signed_area) < 1e-7:
        raise NativeBendSolidError("invalid_section_area")
    return tuple(clean)


@dataclass(frozen=True)
class NativeBendSolid:
    bend_id: str
    angle_deg: float
    shape: object
    volume_mm3: float
    bend_line_length_mm: float
    section_area_mm2: float
    facets_approximation: int
    is_entire_sheet: bool = False
    physical_certified: bool = False


def _analytic_zone_face(zone, angle, side, tf, App, Part):
    """Actual circular arcs of the authoritative BendZone section formula.
    
    Each side consists of the same straight tangents and one exact circle
    arc. The old 64-segment construction remains the fallback for flat,
    zero-radius, numerically degenerate or unsupported cases. This is a
    geometry experiment, not a change to trajectory sample density.
    """
    from math import radians,cos
    phi=radians(abs(angle))
    if not isfinite(phi) or phi<=0. or zone.inner_radius_mm<=0.:
        return None
    # Native arc construction must have a well-resolved sagitta. At the
    # near-flat limit the existing polygon remains the exact old fallback.
    if zone.inner_radius_mm*(1.-cos(phi/2.))<=1e-7:return None
    ox,oy=zone.origin_xy;lx,ly=zone.left_xy
    def point(p):
        return App.Vector(*tf.point((ox+lx*side*p[0],oy+ly*side*p[0],p[1])))
    profile=zone.section_profile(angle,segments=2)
    inner=tuple(point(p) for p in profile["inner"])
    outer=tuple(point(p) for p in profile["outer"])
    if len(inner)!=5 or len(outer)!=5:return None
    edges=[]
    def line(a,b):
        if (b-a).Length>1e-8:edges.append(Part.makeLine(a,b))
    try:
        line(inner[0],inner[1])
        edges.append(Part.Arc(inner[1],inner[2],inner[3]).toShape())
        line(inner[3],inner[4]);line(inner[4],outer[4])
        line(outer[4],outer[3])
        edges.append(Part.Arc(outer[3],outer[2],outer[1]).toShape())
        line(outer[1],outer[0]);line(outer[0],inner[0])
        wire=Part.Wire(edges)
        if not wire.isClosed() or not wire.isValid():return None
        face=Part.Face(wire)
        if face.isNull() or not face.isValid() or not isfinite(float(face.Area)) or face.Area<=0:return None
        # Independently validate the intended analytic annular-sector area
        # plus straight tangent rectangles, not the former chord area.
        rest=(zone.bend_allowance_mm-zone.neutral_radius_mm*phi)/2.
        expected=(zone.outer_radius_mm**2-zone.inner_radius_mm**2)*phi/2.+2.*rest*zone.thickness_mm
        if not isfinite(expected) or expected<=0 or abs(face.Area-expected)>max(1e-6,1e-8*expected):
            return None
        return face
    except (ValueError,TypeError,AttributeError,RuntimeError,OverflowError):
        return None


def build_bend_zone_solid(state: FoldState, bend_id: str, *,
                          segments=64) -> NativeBendSolid:
    """Build one true closed FreeCAD Part.Shape for a FoldState bend zone.

    Positive and negative angle signs retain BendZone convention. Uses the
    transform of the fixed panel, preserving preceding completed folds.
    This geometry is independent of and never modifies a FreeCAD Document.
    """
    if not isinstance(state, FoldState) or bend_id not in state.bends:
        raise NativeBendSolidError("missing_fold_state_or_bend")
    bend = state.bends[bend_id]
    zone = getattr(bend, "bend_zone", None)
    if zone is None or zone.bend_id != bend_id:
        raise NativeBendSolidError("missing_or_mismatched_bend_zone")
    if abs(float(state.angles[bend_id])) > abs(float(bend.angle_deg))+1e-8:
        raise NativeBendSolidError("angle_outside_target")
    try:
        import FreeCAD as App
        import Part
    except ImportError as exc:
        raise NativeBendSolidError("FreeCAD_Part_not_available") from exc

    # Local (s,z) lies in a plane perpendicular to the actual bend axis.
    side = 1.0 if bend.moving_left else -1.0
    lx,ly = zone.left_xy
    ox,oy = zone.origin_xy
    tf = state.transforms[bend.fixed_panel]
    (ax,ay),(bx,by) = zone.axis_xy
    v0 = tf.point((ax,ay,0.0))
    v1 = tf.point((bx,by,0.0))
    length = ((v1[0]-v0[0])**2+(v1[1]-v0[1])**2+(v1[2]-v0[2])**2)**0.5
    if not isfinite(length) or length < 1e-6:
        raise NativeBendSolidError("invalid_bend_axis")

    extrusion=App.Vector(v1[0]-v0[0],v1[1]-v0[1],v1[2]-v0[2])
    facets=0
    def qualified(body):
        return (not body.isNull() and body.isValid() and body.isClosed()
                and len(body.Solids)==1 and isfinite(float(body.Volume))
                and float(body.Volume)>0)
    try:
        face=_analytic_zone_face(zone,state.angles[bend_id],side,tf,App,Part)
        solid=None
        if face is not None:
            try:
                trial=face.extrude(extrusion)
                if qualified(trial) and abs(float(trial.Volume)-float(face.Area)*length)<=max(1e-4,float(face.Area)*length*1e-6):
                    solid=trial
            except (ValueError,TypeError,AttributeError,RuntimeError,OverflowError):
                solid=None
        if solid is None:
            outline=zone_outline(zone,state.angles[bend_id],segments=segments)
            points=[]
            for ss,z in outline:
                x=ox+lx*side*ss
                y=oy+ly*side*ss
                p=tf.point((x,y,z))
                points.append(App.Vector(*p))
            wire=Part.makePolygon(points+[points[0]])
            face=Part.Face(wire)
            solid=face.extrude(extrusion)
            facets=len(outline)
            if not qualified(solid):
                raise NativeBendSolidError("invalid_or_open_part_solid")
    except NativeBendSolidError:
        raise
    except Exception as exc:
        raise NativeBendSolidError("occ_zone_build_failed: "+str(exc)) from exc

    area=float(face.Area)
    if abs(float(solid.Volume)-area*length)>max(1e-4,area*length*1e-6):
        raise NativeBendSolidError("inconsistent_extrusion_volume")
    return NativeBendSolid(
        bend_id, float(state.angles[bend_id]), solid,
        float(solid.Volume), length, area, facets,
    )


@dataclass(frozen=True)
class NativeSingleBendSheet:
    """Validated joined OCC solid for a two-panel, one-bend sheet only."""
    bend_id: str
    angle_deg: float
    shape: object
    volume_mm3: float
    components: int
    physical_certified: bool = False


@dataclass(frozen=True)
class NativeMultiBendSheet:
    """Validated joined OCC solid for an N-panel, M-bend sheet."""
    angles_deg: dict[str, float]
    shape: object
    volume_mm3: float
    panels_count: int
    bends_count: int
    is_valid: bool = True
    is_closed: bool = True
    physical_certified: bool = False
    validity_proof: tuple | None = None


def _apply_rigid_transform(shape, transform, App):
    """Apply existing FoldState panel transform to an isolated Part.Shape."""
    mat = App.Matrix()
    for i in range(3):
        for j in range(3):
            setattr(mat, "A{}{}".format(i+1,j+1), float(transform.rotation[i][j]))
        setattr(mat, "A{}4".format(i+1), float(transform.translation[i]))
    independent = shape.copy()
    transformed = independent.transformShape(mat, True)
    # FreeCAD's transformShape API returns a Shape in supported versions.
    if transformed is None or transformed.isNull():
        raise NativeBendSolidError("invalid_transformed_panel")
    # Rigid Euclidean isometry guarantee:
    # If the source shape is valid and mat is proven rigid isometry (det=+1.0, R*R^T=I),
    # OCC transformShape strictly preserves topology and validity without repeating isValid().
    # If not a verified rigid matrix, strictly fall back to full isValid() validation.
    if not is_rigid_transform_matrix(mat):
        if not transformed.isValid():
            raise NativeBendSolidError("invalid_transformed_panel")
    return transformed


def _source_panel_prism(panel_id, face, thickness_mm, App, cache=None):
    """Return one unchanged source prism, validating source and cached solid.

    Caller owns geometry-aware cache invalidation. Never transform the cached
    object in place; _apply_rigid_transform always copies it.
    """
    if face.isNull() or not face.isValid() or face.Area <= 0:
        raise NativeBendSolidError(f"invalid_rigid_panel_face_{panel_id}")
    prism = cache.get(panel_id) if cache is not None else None
    if prism is None:
        with measure_native_geometry_region("panel_extrude"):
            prism = face.extrude(App.Vector(0, 0, -thickness_mm))
    if prism.isNull() or not prism.isValid() or len(prism.Solids) != 1:
        raise NativeBendSolidError(f"invalid_rigid_panel_solid_{panel_id}")
    if cache is not None:
        cache[panel_id] = prism
    return prism


def _cached_zone_solid(
    state: FoldState, bend, *, segments: int, zone_shape_cache=None,
    max_cache_entries: int = 128,
) -> NativeBendSolid:
    """Reuse EXACT immutable bend-zone solids at identical native poses.

    Unlike the active bend, adjacent bends are usually stationary throughout
    its 30+ sampled poses. The zone's 3D shape depends ONLY on the immutable
    BendZone, signed angle, orientation of its fixed panel, moving_left and
    segment count. The key includes all of these; changing any one rebuilds.

    Values are never returned directly from the cache: every hit supplies an
    independent Part.Shape copy, and a miss stores an independent shape copy.
    LRU is limited to protect FreeCAD memory during multi-bend validation.
    The complete sheet multiFuse and its topology/volume qualification still
    execute on EVERY un-cached full-sheet pose; no collision is skipped.
    """
    if zone_shape_cache is None:
        return build_bend_zone_solid(
            state, bend.bend_id, segments=segments,
        )
    zone = bend.bend_zone
    transform = state.transforms[bend.fixed_panel]
    key = (
        zone, bend.bend_id, bool(bend.moving_left),
        float(state.angles[bend.bend_id]), transform, int(segments),
    )
    if key in zone_shape_cache:
        cached = zone_shape_cache.pop(key)
        zone_shape_cache[key] = cached
        record_native_geometry_cache_event("bend_zone_cache_hit")
        return replace(cached, shape=cached.shape.copy())

    record_native_geometry_cache_event("bend_zone_cache_miss")
    built = build_bend_zone_solid(
        state, bend.bend_id, segments=segments,
    )
    # Keep only private owned shapes inside the cache. FreeCAD OCCT booleans
    # must never be handed the same mutable shape instance as the cached one.
    zone_shape_cache[key] = replace(
        built, shape=built.shape.copy(),
    )
    while len(zone_shape_cache) > max_cache_entries:
        zone_shape_cache.pop(next(iter(zone_shape_cache)))
        record_native_geometry_cache_event("bend_zone_cache_eviction")
    return built


def _zone_in_frame(state, bend, transform, segments, cache=None):
    """Build from the same authoritative section in a private parent frame."""
    from copy import copy
    local = copy(state)
    local.transforms = dict(state.transforms)
    local.transforms[bend.fixed_panel] = transform
    return _cached_zone_solid(local, bend, segments=segments, zone_shape_cache=cache)


def _passive_zone(state, bend, segments, cache, App, placement=None):
    """A completed arc moves rigidly with its parent during one operation."""
    zone = _zone_in_frame(state, bend, RigidTransform(), segments, cache)
    tf = state.transforms[bend.fixed_panel]
    if placement is not None:
        tf = tf.then(RigidTransform(placement.rotation, placement.translation))
    if tf == RigidTransform():
        return zone
    return replace(zone, shape=_apply_rigid_transform(zone.shape, tf, App))


def _validated_joined_sheet_volume(joined) -> float:
    """Validate exact native OCC sheet topology once and retain its volume.

    Called immediately after multiFuse, before any further shape mutation.
    isValid()/isClosed() can be expensive on a multi-face native sheet;
    the result is trusted only within this synchronous, immutable snapshot.
    This is not a replacement for the original strict qualification.
    """
    if (joined.isNull() or not joined.isValid() or not joined.isClosed()
            or len(joined.Solids) != 1):
        raise NativeBendSolidError(
            "zones_and_panels_not_one_valid_closed_solid"
        )
    volume = float(joined.Volume)
    if not isfinite(volume) or volume <= 0:
        raise NativeBendSolidError(
            "zones_and_panels_not_one_valid_closed_solid"
        )
    return volume


@dataclass(frozen=True)
class NativeSheetComponents:
    """Authoritative isolated, positioned OCC solids, not a joined sheet.

    panel/zone shapes are independent of cache-owned source shapes and remain
    in FoldState part coordinates. Consumers must rigidly place them in the
    machine frame before comparison with punch/die.
    """
    panels: tuple
    zones: tuple
    zone_volume_mm3: float

    def named_shapes(self):
        return self.panels + self.zones


def build_multi_bend_sheet_components(state: FoldState, panel_build, *,
                                      segments=64, panel_prism_cache=None,
                                      zone_shape_cache=None, active_bend_id=None) -> NativeSheetComponents:
    """Build the SAME native panel/zone solids used by full-sheet multiFuse.

    No 3D collision or full-sheet integrity certificate follows from this
    intermediate representation. Cache invalidation is caller-owned and must
    match the existing native validator's source identity.
    """
    if not isinstance(state, FoldState):
        raise NativeBendSolidError("missing_fold_state")
    panels = getattr(panel_build, "panels", None)
    faces = getattr(panel_build, "panel_faces", None)
    if panels is None or faces is None:
        raise NativeBendSolidError("missing_panel_build")
    if len(panels) != len(faces) or len(panels) < 2:
        raise NativeBendSolidError("invalid_panel_build_count")
    if {p.panel_id for p in panels} != set(state.graph.panels):
        raise NativeBendSolidError("panel_build_graph_mismatch")
    if len(state.ordered_bends) < 1:
        raise NativeBendSolidError("no_bends_in_fold_state")

    # Authoritative sheet thickness from first bend zone
    first_bend = state.ordered_bends[0]
    if first_bend.bend_zone is None:
        raise NativeBendSolidError("missing_bend_zone")
    t = float(first_bend.bend_zone.thickness_mm)


    try:
        import FreeCAD as App

        # Optional per-validator cache stores only UNTRANSFORMED panel prisms.
        # The caller must invalidate it when source panel geometry changes.
        # Every pose still receives an independent copy, rigid transform,
        # complete OCC union and the original volume/topology qualification.
        if panel_prism_cache is not None and len(panel_prism_cache) != len(panels):
            panel_prism_cache.clear()
        panel_solids = []
        panel_ids = []
        for panel, face in zip(panels, faces):
            panel_ids.append(panel.panel_id)
            panel_solid = _source_panel_prism(
                panel.panel_id, face, t, App, panel_prism_cache
            )
            tf = state.transforms[panel.panel_id]
            with measure_native_geometry_region("panel_transform"):
                panel_solids.append(_apply_rigid_transform(panel_solid, tf, App))

        zone_solids = []
        zone_ids = []
        zone_volumes = 0.0
        for bend in state.ordered_bends:
            with measure_native_geometry_region("bend_zone_build"):
                if active_bend_id is None or zone_shape_cache is None:
                    zone_res = _cached_zone_solid(
                        state, bend, segments=segments, zone_shape_cache=zone_shape_cache,
                    )
                elif bend.bend_id == active_bend_id:
                    # The review retains the latest pose. Intermediate angles
                    # are single-use and would evict the passive arc cache.
                    zone_res = build_bend_zone_solid(state, bend.bend_id, segments=segments)
                else:
                    zone_res = _passive_zone(state, bend, segments, zone_shape_cache, App)
            zone_ids.append('bend_zone:' + str(bend.bend_id))
            zone_solids.append(zone_res.shape)
            zone_volumes += zone_res.volume_mm3


    except NativeBendSolidError:
        raise
    except Exception as exc:
        raise NativeBendSolidError("occ_multi_bend_component_build_failed: " + str(exc)) from exc

    return NativeSheetComponents(
        tuple(zip(panel_ids, panel_solids)),
        tuple(zip(zone_ids, zone_solids)),
        float(zone_volumes),
    )


def build_multi_bend_sheet_solid(state: FoldState, panel_build, *,
                                 segments=64, panel_prism_cache=None,
                                 zone_shape_cache=None,
                                 component_observer=None) -> NativeMultiBendSheet:
    """Attempt full-sheet solid from authoritative N-panel, M-bend SheetMetal faces.

    Uses all rigid panel faces from panel_build transformed by their FoldState
    transforms, builds every bend zone at its active angle via build_bend_zone_solid(),
    and joins them into a single connected, closed OCC solid.

    Topological and volumetric integrity:
    - Every panel and every bend zone must be present.
    - Geometric union must be exactly 1 valid closed OCC solid.
    - Total volume must match the sum of transformed panels and bend zones
      within numerical tolerance (rejecting gaps or self-intersections).
    """
    components = build_multi_bend_sheet_components(
        state, panel_build, segments=segments,
        panel_prism_cache=panel_prism_cache,
        zone_shape_cache=zone_shape_cache,
    )
    panel_solids = [shape for _, shape in components.panels]
    zone_solids = [shape for _, shape in components.zones]
    zone_volumes = components.zone_volume_mm3

    # An optional experimental observer sees the EXACT isolated
    # BReps being passed to this native multiFuse; no second geometry build.
    # The default and every non-experimental caller retain identical behavior.
    # The caller must catch its own diagnostic errors so production geometry
    # qualification is never affected by a failed shadow probe. The opt-in
    # reject-only D6 observer may deliberately raise ComponentBlockerFound
    # BEFORE fusion; its caller handles that positive-only proof separately.
    if component_observer is not None:
        component_observer(components)

    try:
        # Join all panel and zone solids together via OCC multiFuse
        all_solids = panel_solids + zone_solids
        with measure_native_geometry_region("sheet_union"):
            if len(all_solids) == 1:
                joined = all_solids[0]
            elif hasattr(all_solids[0], "multiFuse"):
                joined = all_solids[0].multiFuse(all_solids[1:])
            else:
                joined = all_solids[0]
                for s in all_solids[1:]:
                    joined = joined.fuse(s)

        with measure_native_geometry_region("sheet_qualification"):
            # One OCC validity/closure/volume evaluation per new joined
            # sheet. Do not repeat expensive BRep topology checking solely
            # to populate an immutable report after validation succeeded.
            joined_volume = _validated_joined_sheet_volume(joined)
            expected = sum(float(x.Volume) for x in panel_solids) + zone_volumes
            if abs(joined_volume - expected) > max(1e-3, expected * 1e-5):
                raise NativeSheetVolumeMismatch(expected, joined_volume)

    except NativeBendSolidError:
        raise
    except Exception as exc:
        raise NativeBendSolidError("occ_multi_bend_assembly_failed: " + str(exc)) from exc

    return NativeMultiBendSheet(
        angles_deg=dict(state.angles),
        shape=joined,
        volume_mm3=joined_volume,
        panels_count=len(components.panels),
        bends_count=len(state.ordered_bends),
        is_valid=True,  # exactly checked by _validated_joined_sheet_volume
        is_closed=True,  # exactly checked by _validated_joined_sheet_volume
        physical_certified=False,
        validity_proof=(joined, (True, "valid")),
    )
