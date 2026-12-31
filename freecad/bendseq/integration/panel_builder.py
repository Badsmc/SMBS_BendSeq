"""Conservative FreeCAD PanelBuilder for planar SheetMetal unfolded sketches.

Builds material islands separated by finite bend-axis strips. Never guesses
topology: a bend must separate exactly two distinct panels. The strip is a
computational separator, NOT a physical bend allowance or a final panel shape.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import hypot, isfinite
from freecad.bendseq.ui.localization import tr

from freecad.bendseq.core.kinematics2d.axis_matching import match_bend_axes
from freecad.bendseq.core.kinematics2d.bend_zone import (
    BendZone,
    BendZoneError,
    bend_parameters,
    make_bend_zone,
)


class PanelBuildError(RuntimeError):
    pass


class BendZoneOverlapError(PanelBuildError):
    pass


@dataclass(frozen=True)
class Panel:
    panel_id: str
    area_mm2: float
    centroid_xy: tuple


@dataclass(frozen=True)
class PanelConnection:
    bend_id: str
    panel_a: str
    panel_b: str
    angle_deg: float
    radius_mm: float
    axis_xy: tuple
    bend_zone: BendZone | None = None


@dataclass(frozen=True)
class PanelBuildResult:
    panels: tuple
    connections: tuple
    axis_matches: tuple
    # Geometry retained only for FreeCAD visualization; not serializable.
    panel_faces: tuple
    bend_zones: tuple = ()
    bend_zone_faces: tuple = ()
    generation_token: int = 0
    # Full unfolded outer boundary; retained independently of partition panels.
    outline_vertices_xy: tuple = ()
    # Original exterior CAD edge segmentation: each item is a discretized
    # polyline belonging to ONE real outer wire Edge. Retain short flanges,
    # chamfers and concave notches; never derive sides from panel BBoxes.
    outline_edge_polylines_xy: tuple = ()
    # Grouped axes remain one operation, but the current 3D bend-zone
    # extrusion cannot reproduce material interruptions from those slots.
    # This is evidence metadata, not a change to the material or graphs.
    unrepresented_bend_zones: tuple = ()


def _xy(p):
    return (float(p.x), float(p.y))


def _segment(edge):
    vertices = edge.Vertexes
    if len(vertices) != 2:
        raise PanelBuildError("Bend sketch must contain straight edges")
    return _xy(vertices[0].Point), _xy(vertices[1].Point)


def _strip(Part, App, a, b, width, extension):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = hypot(dx, dy)
    if length <= 0:
        raise PanelBuildError("Zero-length bend axis")
    ux, uy = dx / length, dy / length
    nx, ny = -uy * width / 2, ux * width / 2
    x0, y0 = a[0] - ux * extension, a[1] - uy * extension
    x1, y1 = b[0] + ux * extension, b[1] + uy * extension
    corners = [(x0 + nx, y0 + ny), (x1 + nx, y1 + ny),
               (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)]
    points = [App.Vector(x, y, 0) for x, y in corners]
    return Part.Face(Part.makePolygon(points + [points[0]]))


def _contains(face, point, tol):
    import FreeCAD as App
    return bool(face.isInside(App.Vector(point[0], point[1], 0), tol, True))


def _side_panel(faces, a, b, side, sample_mm, tol):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = hypot(dx, dy)
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    probe = (mx - side * dy / length * sample_mm,
             my + side * dx / length * sample_mm)
    hits = [i for i, face in enumerate(faces) if _contains(face, probe, tol)]
    if len(hits) != 1:
        raise PanelBuildError("Probe at {} has {} panels; expected 1".format(probe, len(hits)))
    return hits[0]


def build_panels(unfold_name="Body_Unfold", outline_name=None, bends_name=None,
                 document=None, strip_width_mm=0.02, extension_mm=0.2, *, unfold_data=None):
    """Split a planar closed outline using canonical matched bend sketch lines.

    Fails closed for ambiguous/non-partitioning bends, curved or multiple
    outlines, or coordinate-frame mismatch. Does not determine moving side,
    collision clearance, or 3D press feasibility.
    """
    import FreeCAD as App
    import Part
    from freecad.bendseq.integration.sheetmetal_unfold_reader import read_unfold

    doc = document if document is not None else App.ActiveDocument
    if doc is None:
        raise PanelBuildError("No active document")
    if not all(isfinite(v) and v > 0 for v in (strip_width_mm, extension_mm)):
        raise PanelBuildError("Positive finite strip width and extension required")
    data = unfold_data or read_unfold(unfold_name, doc)
    unfold = doc.getObject(unfold_name)
    use_extracted_geometry = False
    # First use the sketches owned by THIS unfold. FreeCAD may assign numeric
    # internal-name suffixes after a remodel (e.g. ..._Sketch001) while the
    # visible Label and UnfoldSketches links continue to identify their roles.
    # Never use sketches from another unfold or pick an arbitrary first match.
    if outline_name is None or bends_name is None:
        import re

        def _as_object(entry):
            if isinstance(entry, str):
                obj = doc.getObject(entry)
                if obj is not None:
                    return obj
                # FreeCAD may migrate internal names while restoring an FCStd.
                # A stored sketch name can survive only as its exact label.
                matches = [candidate for candidate in doc.Objects
                           if getattr(candidate, "Label", None) == entry
                           and hasattr(candidate, "Shape")]
                if len(matches) > 1:
                    raise PanelBuildError("Ambiguous UnfoldSketches reference: " + entry)
                return matches[0] if matches else None
            if isinstance(entry, (tuple, list)) and entry:
                return _as_object(entry[0])
            return entry if hasattr(entry, "Name") else None

        def _unique_objects(entries):
            seen = set()
            result = []
            for entry in entries:
                obj = _as_object(entry)
                if obj is None or not hasattr(obj, "Shape"):
                    continue
                name = str(obj.Name)
                if name not in seen:
                    result.append(obj)
                    seen.add(name)
            return result

        # The property is populated by SheetMetal when separate sketches
        # are generated. An empty property is not considered a valid link set.
        linked = _unique_objects(getattr(unfold, "UnfoldSketches", ()) or ())
        if linked:
            candidates = linked
            source_kind = "UnfoldSketches links"
        else:
            # Older/partially recomputed SheetMetal objects may not expose
            # UnfoldSketches. Accept numeric FreeCAD internal-name suffixes.
            pattern = re.compile(
                r"^" + re.escape(unfold.Name) +
                r"_Sketch(?:_Bends|_Labels)?\d*$"
            )
            candidates = _unique_objects(
                o for o in doc.Objects if pattern.fullmatch(str(o.Name))
            )
            source_kind = "generated sketch names"

        def _role(obj):
            # Labels can retain the original name when FreeCAD auto-renames
            # the internal Name to avoid duplicate names after remodeling.
            names = (str(getattr(obj, "Name", "")),
                     str(getattr(obj, "Label", "")))
            for value in names:
                if re.search(r"_Sketch_Bends\d*$", value):
                    return "bends"
                if re.search(r"_Sketch_Labels\d*$", value):
                    return "labels"
            for value in names:
                if re.search(r"_Sketch\d*$", value):
                    return "outline"
            return None

        outline_candidates = [o for o in candidates if _role(o) == "outline"]
        bends_candidates = [o for o in candidates if _role(o) == "bends"]
        # A restored document can lose every generated sketch name. The
        # native SheetMetal unfold above still produces geometry for this
        # exact source face and K-factor without guessing another sketch.
        use_extracted_geometry = (
            outline_name is None and bends_name is None and not candidates
            and data.sketch_outline is not None
        )
        if outline_name is None and not use_extracted_geometry:
            if len(outline_candidates) != 1:
                raise PanelBuildError(
                    "Cannot identify unique outline sketch for {} via {}: "
                    "found {} candidate(s), names={}. Recompute SheetMetal "
                    "Unfold with GenerateSketch and SeparateSketchLayers "
                    "enabled, or supply outline_name explicitly.".format(
                        unfold.Name, source_kind, len(outline_candidates),
                        [o.Name for o in candidates],
                    )
                )
            outline_name = outline_candidates[0].Name
        if bends_name is None and not use_extracted_geometry:
            if len(bends_candidates) != 1:
                raise PanelBuildError(
                    "Cannot identify unique bend-lines sketch for {} via {}: "
                    "found {} candidate(s), names={}. Recompute SheetMetal "
                    "Unfold with GenerateSketch and SeparateSketchLayers "
                    "enabled, or supply bends_name explicitly.".format(
                        unfold.Name, source_kind, len(bends_candidates),
                        [o.Name for o in candidates],
                    )
                )
            bends_name = bends_candidates[0].Name
    canonical = tuple((b.start_xyz[:2], b.end_xyz[:2]) for b in data.bends)
    if use_extracted_geometry:
        outline_shape = data.sketch_outline
        lines = canonical
    else:
        outline = doc.getObject(outline_name)
        bend_sketch = doc.getObject(bends_name)
        if outline is None or bend_sketch is None:
            raise PanelBuildError("Unfold sketch object missing")
        outline_shape = outline.Shape
        lines = tuple(_segment(edge) for edge in bend_sketch.Shape.Edges)
        if getattr(data,"slots",()):
            match_bend_axes(data.original_axes, lines)
            lines = canonical
        elif len(lines) != len(canonical) and data.sketch_outline is not None:
            outline_shape = data.sketch_outline
            lines = canonical
    return partition_flat_pattern(outline_shape, canonical, lines, data.bends,
                                  strip_width_mm, extension_mm, slots=getattr(data,"slots",()),
                                  probes=getattr(data,"probes",None))


def cut_inner_contours(sheet, outer_wire, holes):
    """Check all closed loops and cut the validated holes in one OCC operation."""
    checked = []
    for hole in holes:
        # Validate against the original face, not a growing multi-hole BRep.
        box = hole.BoundBox
        if (abs(sheet.common(hole).Area - hole.Area) > 1e-5
                or outer_wire.distToShape(hole)[0] < 1e-6
                or any(box.intersect(bounds) and hole.common(other).Area > 1e-5
                       for bounds, other in checked)):
            raise PanelBuildError(tr("inner_contours_must_lie_within_the_outer_contour_and"))
        checked.append((box, hole))
    if holes:
        expected = sheet.Area - sum(h.Area for h in holes)
        sheet = sheet.cut(holes)
        if not sheet.isValid() or abs(sheet.Area - expected) > 1e-5:
            raise PanelBuildError(tr("inner_contours_must_lie_within_the_outer_contour_and"))
    return sheet


def partition_flat_pattern(outline_shape, canonical, lines, bends,
                           strip_width_mm=0.02, extension_mm=0.2, *, hole_faces=(),
                           zone_extension_mm=None, max_panel_sliver_area_mm2=0.0,
                           on_panel_slivers=None, slots=(), probes=None):
    """Build rigid panels and finite-radius zones from planar geometry."""
    import FreeCAD as App
    import Part

    if len(outline_shape.Wires) != 1 or not outline_shape.Wires[0].isClosed():
        raise PanelBuildError("Expected exactly one closed outline wire")
    if not outline_shape.Edges:
        raise PanelBuildError("Invalid outline")
    # Sample the entire ordered wire (including arcs), rather than concatenating
    # edge vertices whose individual orientations are not guaranteed.
    try:
        outline_points = outline_shape.Wires[0].discretize(Deflection=0.05)
    except Exception as exc:
        raise PanelBuildError("Cannot discretize unfolded outer outline") from exc
    outline_vertices_xy = tuple((float(p.x), float(p.y)) for p in outline_points)
    # Capture each authoritative exterior CAD Edge independently. The whole
    # wire's sampling alone loses where one short true edge ends and another
    # begins, and creates arbitrarily many synthetic edges along circular arcs.
    outline_edge_polylines_xy = []
    try:
        for source_edge in outline_shape.Wires[0].Edges:
            edge_points = source_edge.discretize(Deflection=0.05)
            coords = tuple((float(p.x), float(p.y)) for p in edge_points)
            if len(coords) < 2:
                raise PanelBuildError("Exterior CAD edge has no sampled span")
            outline_edge_polylines_xy.append(coords)
    except PanelBuildError:
        raise
    except Exception as exc:
        raise PanelBuildError("Cannot sample exterior CAD edges") from exc
    if len(outline_vertices_xy) < 3:
        raise PanelBuildError("Unfolded outer outline has insufficient points")
    try:
        sheet = Part.Face(outline_shape.Wires[0])
    except Exception as exc:
        raise PanelBuildError("Cannot construct planar face from outline") from exc
    if not sheet.isValid() or sheet.Area <= 0:
        raise PanelBuildError("Invalid planar outline face")
    if abs(sheet.BoundBox.ZLength) > 1e-5:
        raise PanelBuildError("Outline is not in a single XY plane")
    # Geometry is in world coordinates via Shape; align to z=0 for planar OCC.
    z = sheet.CenterOfMass.z
    if abs(z) > 1e-5:
        raise PanelBuildError("Outline plane must be z=0")
    outer_wire = outline_shape.Wires[0]
    holes = (*hole_faces, *slots)
    sheet = cut_inner_contours(sheet, outer_wire, holes)
    zone_extension = extension_mm if zone_extension_mm is None else zone_extension_mm
    axis_matches = match_bend_axes(canonical, lines)
    # Reject source/sketch frame mismatch; never silently shift canonical data.
    cutters = []
    for m in axis_matches:
        a, b = lines[m.sketch_index]
        cutters.append(_strip(Part, App, a, b, strip_width_mm, extension_mm))
    material = sheet
    for cutter in cutters:
        material = material.cut(cutter)
    faces = tuple(f for f in material.Faces if f.Area > 1e-5)
    if len(faces) < 2 or not all(f.isValid() for f in faces):
        raise PanelBuildError("Cutting bend strips did not produce valid panels")
    # Sample beyond the separator; enough to clear its half-width.
    sample = max(strip_width_mm * 2, 0.05)
    graph = []
    zones = []
    zone_cutters = []
    zone_faces = []
    unrepresented_zones = []
    for bend, match in zip(bends, axis_matches):
        a, b = lines[match.sketch_index]
        pa,pb = (probes or {}).get(bend.bend_id,(a,b))
        left = _side_panel(faces, pa, pb, +1, sample, 1e-6)
        right = _side_panel(faces, pa, pb, -1, sample, 1e-6)
        if left == right:
            from ..core.kinematics2d.developer_debug_log import debug_event
            debug_event("UNFOLD_PANEL_CONNECTED", bend=bend.bend_id, axis=(a,b),
                        probe=(pa,pb), panels=len(faces), slots=len(slots),
                        axes=canonical[:100])
            raise PanelBuildError("{} does not separate two panels".format(bend.bend_id))
        try:
            params = bend_parameters(
                bend.source_angle_deg,
                bend.radius_mm,
                bend.thickness_mm,
                bend.k_factor_ansi,
            )
            zone = make_bend_zone(bend.bend_id, (a, b), params)
        except BendZoneError as exc:
            raise PanelBuildError("Invalid bend zone for {}: {}".format(bend.bend_id, exc)) from exc
        if zone.bend_allowance_mm <= strip_width_mm:
            raise PanelBuildError(
                "Bend allowance ({:.5f} mm) for {} does not exceed topology strip width ({:.5f} mm)".format(
                    zone.bend_allowance_mm, bend.bend_id, strip_width_mm
                )
            )
        zcutter = _strip(Part, App, a, b, zone.bend_allowance_mm, zone_extension)
        if any(hole.distToShape(zcutter)[0] < 1e-6 for hole in hole_faces):
            raise PanelBuildError(tr("a_hole_intersects_the_bend_zone", bend=bend.bend_id))
        # A grouped probe is supplied by join_slots only when the gap
        # between material fragments is proven to lie in an internal
        # cutout. The native/preview zone still extrudes the full joined
        # axis. Preserve that known uncertainty without extra CAD calls
        # or changes to the previously accepted panel graph and grouping.
        if slots and bend.bend_id in (probes or {}):
            unrepresented_zones.append(zone.bend_id)
        zface = sheet.common(zcutter)
        if zface.Area <= 1e-5:
            raise PanelBuildError("Empty bend zone face for {}".format(bend.bend_id))
        for prev_zone, prev_face in zip(zones, zone_faces):
            overlap = zface.common(prev_face)
            if overlap.Area > 1e-5:
                box = overlap.BoundBox
                x, y = (box.XMin + box.XMax) / 2, (box.YMin + box.YMax) / 2
                raise BendZoneOverlapError(
                    tr("bend_zones_and_overlap_near_x_y_mm_area",
                       first=prev_zone.bend_id, second=zone.bend_id, x=x, y=y,
                       area=overlap.Area, width1=prev_zone.bend_allowance_mm,
                       width2=zone.bend_allowance_mm)
                )
        zones.append(zone)
        zone_cutters.append((left, right, zcutter))
        zone_faces.append(zface)
        graph.append(PanelConnection(bend.bend_id, "P{:02d}".format(left + 1),
                                     "P{:02d}".format(right + 1),
                                     bend.fold_angle_deg, bend.radius_mm, (a, b), zone))
    rigid_faces = []
    for i, island in enumerate(faces):
        rigid_shape = island
        for left_idx, right_idx, zcutter in zone_cutters:
            if i in (left_idx, right_idx):
                rigid_shape = rigid_shape.cut(zcutter)
        subfaces = [f for f in rigid_shape.Faces if f.Area > 1e-5]
        panel_id = "P{:02d}".format(i + 1)
        if len(subfaces) > 1 and max_panel_sliver_area_mm2 > 0:
            subfaces.sort(key=lambda face: face.Area, reverse=True)
            sliver_area = sum(face.Area for face in subfaces[1:])
            if (subfaces[0].Area > max_panel_sliver_area_mm2
                    and sliver_area <= max_panel_sliver_area_mm2):
                if on_panel_slivers is not None:
                    on_panel_slivers(panel_id, [face.Area for face in subfaces[1:]])
                subfaces = subfaces[:1]
        if len(subfaces) != 1 or not subfaces[0].isValid():
            areas = ", ".join(f"{face.Area:.8g}" for face in subfaces) or "none"
            raise PanelBuildError(
                f"Bend zones consume or split rigid panel {panel_id} "
                f"(got {len(subfaces)} subfaces, areas mm²: {areas})"
            )
        rigid_faces.append(subfaces[0])
    rigid_faces_t = tuple(rigid_faces)
    panels = tuple(Panel("P{:02d}".format(i + 1), float(f.Area),
                         _xy(f.CenterOfMass)) for i, f in enumerate(rigid_faces_t))
    return PanelBuildResult(
        panels,
        tuple(graph),
        axis_matches,
        rigid_faces_t,
        tuple(zones),
        tuple(zone_faces),
        outline_vertices_xy=outline_vertices_xy,
        outline_edge_polylines_xy=tuple(outline_edge_polylines_xy),
        unrepresented_bend_zones=tuple(unrepresented_zones),
    )
