"""native_tool_loader.py - Loads FreeCAD CAD tooling into Machine Coordinate Space.

Machine Coordinate Space (X_m, Y_m, Z_m) Contract:
- X_m: Along press brake tooling length (coaxial with active bend line).
       Midpoint of tooling length is placed at X_m = 0.0.
- Y_m: Horizontal transverse axis in cross-section plane (depth of bed, perpendicular to tooling).
       Die V-groove center is placed at Y_m = 0.0.
       Punch tip line is placed at Y_m = 0.0.
- Z_m: Vertical along ram motion:
       Die top shoulder reference plane is at Z_m = 0.0 (die body extends into -Z_m).
       Punch tip is at Z_m = ram_z_mm (punch body extends into +Z_m from the tip).

Native CAD profiles are aligned using the selected tool's extracted datums.
No fixed coordinates or legacy tool filenames participate in this mapping.
"""
from __future__ import annotations

import math
from collections import OrderedDict
from hashlib import sha256
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional, Sequence, Tuple

try:
    import FreeCAD as App
    import Part
    HAS_FREECAD = True
except ImportError:
    App = None
    Part = None
    HAS_FREECAD = False

from freecad.bendseq.core.kinematics2d.tooling_25d import ToolLibrary25D, ToolKind
from .tooling_assembly import SectionSpans, normalize_section_spans


@dataclass(frozen=True)
class ToolSectionConfig:
    section_id: str
    tool_id: str
    length_mm: float
    span_xm: Tuple[float, float]
    offset_xm: float


@dataclass(frozen=True)
class LoadedTool:
    tool_id: str
    kind: str  # "PUNCH" or "DIE"
    file_path: str
    cad_shape: Any  # Part.Shape
    machine_shape: Any  # Part.Shape in Machine Space
    tip_radius_mm: float
    included_angle_deg: float
    v_opening_mm: float = 0.0
    effective_v_opening_mm: float = 0.0
    shoulder_radius_mm: float = 0.0
    v_depth_mm: float = 0.0
    height_mm: float = 0.0
    length_mm: float = 100.0
    span_xm: Tuple[float, float] = (-50.0, 50.0)
    origin_cad: Tuple[float, float] = (0.0, 0.0)
    sections: Tuple[ToolSectionConfig, ...] = ()
    source_length_mm: float = 100.0
    is_virtual_length: bool = False
    tool_length_mode: str = "LIBRARY_FIXED"
    validity_proof: Optional[Tuple[Any, Tuple[bool, str]]] = None
    ram_z_mm: float = 0.0
    punch_reversed: bool = False
    # Only loader clones share a generation. Reloads get a fresh identity.
    mesh_generation: object = field(default_factory=object, repr=False, compare=False)
    relief_windows: tuple = ()
    working_sections: tuple = ()


def _build_virtual_length_cad_prism(
    raw_cad_shape: Any,
    virtual_length_mm: float,
    tool_label: str = "tool",
) -> Any:
    """Build an in-memory CAD solid extruded along CAD Z to `virtual_length_mm` without scaling X/Y cross-section.

    Strictly verifies:
    1. `virtual_length_mm` is finite and strictly positive.
    2. `raw_cad_shape` has planar end-cap faces normal to CAD Z at `ZMin` and `ZMax` with matching areas
       and matching X/Y bounding boxes (confirming a uniform prism along CAD Z).
    3. The extruded solid is valid, closed, has positive volume matching `end_face_area * virtual_length_mm`,
       preserves the exact X/Y bounding box (cross-section height, width, tip/groove radii), and spans
       `[0.0, virtual_length_mm]` along CAD Z.
    Raises `ValueError("VIRTUAL_TOOL_CONSTRUCTION_FAILED: ...")` on any failure so callers fail closed
    with `UNVERIFIED`.
    """
    if not HAS_FREECAD:
        raise ValueError("VIRTUAL_TOOL_CONSTRUCTION_FAILED: FreeCAD Part module is unavailable")
    try:
        target_len = float(virtual_length_mm)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: non-numeric virtual_length_mm={virtual_length_mm!r}") from exc

    if not math.isfinite(target_len) or target_len <= 0.0:
        raise ValueError(
            f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: virtual_length_mm must be finite and > 0, got {target_len}"
        )

    if raw_cad_shape is None or raw_cad_shape.isNull() or not raw_cad_shape.isValid():
        raise ValueError(f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: source CAD shape for '{tool_label}' is invalid")

    bb_src = raw_cad_shape.BoundBox
    src_len = float(bb_src.ZMax - bb_src.ZMin)
    if not math.isfinite(src_len) or src_len <= 1e-3:
        raise ValueError(
            f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: source CAD shape for '{tool_label}' has invalid Z span {src_len}"
        )

    z_min_faces = []
    z_max_faces = []
    for f in getattr(raw_cad_shape, "Faces", ()):
        fbb = f.BoundBox
        if abs(fbb.ZMax - fbb.ZMin) <= 1e-3:
            if abs(fbb.ZMin - bb_src.ZMin) <= 1e-2:
                z_min_faces.append(f)
            elif abs(fbb.ZMax - bb_src.ZMax) <= 1e-2:
                z_max_faces.append(f)

    if len(z_min_faces) != 1 or len(z_max_faces) != 1:
        raise ValueError(
            f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: expected single planar end-cap faces at ZMin/ZMax for '{tool_label}', "
            f"found {len(z_min_faces)} at ZMin and {len(z_max_faces)} at ZMax"
        )

    f_min = z_min_faces[0]
    f_max = z_max_faces[0]
    area_min = float(f_min.Area)
    area_max = float(f_max.Area)
    if area_min <= 1e-3 or abs(area_min - area_max) / max(area_min, 1.0) > 1e-3:
        raise ValueError(
            f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: non-uniform cross-section along Z for '{tool_label}' "
            f"(area_min={area_min:.4f}, area_max={area_max:.4f})"
        )

    expected_src_vol = area_min * src_len
    actual_src_vol = float(raw_cad_shape.Volume)
    if actual_src_vol <= 0.0 or abs(actual_src_vol - expected_src_vol) / expected_src_vol > 2e-3:
        raise ValueError(
            f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: source solid volume ({actual_src_vol:.4f}) does not match "
            f"prismatic extrusion volume ({expected_src_vol:.4f}) for '{tool_label}'"
        )

    # Copy end-cap face at ZMin, shift to Z=0.0 if needed, and extrude along +Z by target_len
    cap_face = f_min.copy()
    z_offset = -float(cap_face.BoundBox.ZMin)
    if abs(z_offset) > 1e-7:
        cap_face.translate(App.Vector(0.0, 0.0, z_offset))

    virt_shape = cap_face.extrude(App.Vector(0.0, 0.0, target_len))
    if virt_shape is None or virt_shape.isNull() or not virt_shape.isValid():
        raise ValueError(
            f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: extruded virtual shape for '{tool_label}' is invalid"
        )

    bb_virt = virt_shape.BoundBox
    virt_z_len = float(bb_virt.ZMax - bb_virt.ZMin)
    if abs(virt_z_len - target_len) > 1e-3:
        raise ValueError(
            f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: virtual Z span {virt_z_len:.6f} != requested {target_len:.6f}"
        )

    # Verify exact preservation of 2D cross-section bounds (X_cad, Y_cad)
    if (
        abs(bb_virt.XMin - bb_src.XMin) > 1e-3
        or abs(bb_virt.XMax - bb_src.XMax) > 1e-3
        or abs(bb_virt.YMin - bb_src.YMin) > 1e-3
        or abs(bb_virt.YMax - bb_src.YMax) > 1e-3
    ):
        raise ValueError(
            f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: cross-section bounds changed for '{tool_label}' "
            f"(src X=[{bb_src.XMin:.4f},{bb_src.XMax:.4f}] Y=[{bb_src.YMin:.4f},{bb_src.YMax:.4f}] vs "
            f"virt X=[{bb_virt.XMin:.4f},{bb_virt.XMax:.4f}] Y=[{bb_virt.YMin:.4f},{bb_virt.YMax:.4f}])"
        )

    expected_virt_vol = area_min * target_len
    actual_virt_vol = float(virt_shape.Volume)
    if actual_virt_vol <= 0.0 or abs(actual_virt_vol - expected_virt_vol) / expected_virt_vol > 2e-3:
        raise ValueError(
            f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: virtual solid volume ({actual_virt_vol:.4f}) does not match "
            f"expected prismatic volume ({expected_virt_vol:.4f}) for '{tool_label}'"
        )

    return virt_shape


@dataclass(frozen=True)
class ToolCoverageResult:
    is_covered: bool
    status: str
    bend_length_mm: float
    bend_span_xm: Tuple[float, float]
    tool_length_mm: float
    tool_span_xm: Tuple[float, float]
    uncovered_left_mm: float
    uncovered_right_mm: float
    gap_count: int
    max_gap_mm: float
    reason: str


def working_coverage(span, tool):
    """Gaps outside the active run do not interrupt a station bend."""
    sections = getattr(tool, "working_sections", ())
    if sections:
        return check_tool_coverage(span, (sections[0].span_xm[0], sections[-1].span_xm[1]), sections)
    return check_tool_coverage(span, tool.span_xm, tool.sections)


def check_tool_coverage(
    bend_span_xm: Tuple[float, float],
    tool_span_xm: Tuple[float, float],
    sections: Optional[Sequence[ToolSectionConfig]] = None,
    tolerance_mm: float = 0.1,
) -> ToolCoverageResult:
    """Verify that physical tooling covers the entire span of the active bend line.

    Verifies:
    1. Overall coverage: tool span extends from bend start to bend end.
    2. Segment continuity: no gaps between consecutive tool sections.
    """
    b_min, b_max = min(bend_span_xm), max(bend_span_xm)
    t_min, t_max = min(tool_span_xm), max(tool_span_xm)

    bend_len = b_max - b_min
    tool_len = t_max - t_min

    uncovered_left = max(0.0, (t_min - b_min))
    uncovered_right = max(0.0, (b_max - t_max))

    # Check for gaps between sections if multiple sections are configured
    gap_count = 0
    max_gap = 0.0
    if sections and len(sections) > 1:
        sorted_secs = sorted(sections, key=lambda s: s.span_xm[0])
        for i in range(len(sorted_secs) - 1):
            curr_end = sorted_secs[i].span_xm[1]
            next_start = sorted_secs[i + 1].span_xm[0]
            gap = next_start - curr_end
            if gap > tolerance_mm:
                gap_count += 1
                max_gap = max(max_gap, gap)

    if gap_count > 0:
        reason = f"Tool assembly has {gap_count} gap(s) between sections (max gap: {max_gap:.2f}mm)."
        return ToolCoverageResult(
            is_covered=False,
            status="TOOL_ASSEMBLY_GAP",
            bend_length_mm=bend_len,
            bend_span_xm=(b_min, b_max),
            tool_length_mm=tool_len,
            tool_span_xm=(t_min, t_max),
            uncovered_left_mm=uncovered_left,
            uncovered_right_mm=uncovered_right,
            gap_count=gap_count,
            max_gap_mm=max_gap,
            reason=reason,
        )

    if uncovered_left > tolerance_mm or uncovered_right > tolerance_mm:
        reason = (
            f"Active bend length ({bend_len:.1f}mm, X_m [{b_min:.1f}, {b_max:.1f}]) "
            f"exceeds tooling span ({tool_len:.1f}mm, X_m [{t_min:.1f}, {t_max:.1f}]). "
            f"Uncovered: left={uncovered_left:.1f}mm, right={uncovered_right:.1f}mm."
        )
        return ToolCoverageResult(
            is_covered=False,
            status="INSUFFICIENT_TOOL_LENGTH",
            bend_length_mm=bend_len,
            bend_span_xm=(b_min, b_max),
            tool_length_mm=tool_len,
            tool_span_xm=(t_min, t_max),
            uncovered_left_mm=uncovered_left,
            uncovered_right_mm=uncovered_right,
            gap_count=0,
            max_gap_mm=0.0,
            reason=reason,
        )

    return ToolCoverageResult(
        is_covered=True,
        status="FULL_TOOL_COVERAGE",
        bend_length_mm=bend_len,
        bend_span_xm=(b_min, b_max),
        tool_length_mm=tool_len,
        tool_span_xm=(t_min, t_max),
        uncovered_left_mm=0.0,
        uncovered_right_mm=0.0,
        gap_count=0,
        max_gap_mm=0.0,
        reason="Tooling fully spans active bend line without gaps.",
    )


def _matrix_for_die(origin_cad: Tuple[float, float], length_mm: float) -> Any:
    """Returns FreeCAD 4x4 Placement Matrix for Die -> Machine Space."""
    if not HAS_FREECAD:
        return None
    v_center_x, top_y = origin_cad
    return App.Matrix(
        0.0, 0.0, 1.0, -0.5 * length_mm,
        1.0, 0.0, 0.0, -v_center_x,
        0.0, 1.0, 0.0, -top_y,
        0.0, 0.0, 0.0, 1.0,
    )


def _matrix_for_punch(origin_cad: Tuple[float, float], length_mm: float,
                      ram_z_mm: float = 0.0, *, reverse_punch: bool = False) -> Any:
    """Place the punch, optionally rotating it 180° about the machine Z axis."""
    if not HAS_FREECAD:
        return None
    tip_x, tip_y = origin_cad
    direction = -1.0 if reverse_punch else 1.0
    return App.Matrix(
        0.0, 0.0, direction, -direction * 0.5 * length_mm,
        direction, 0.0, 0.0, -direction * tip_x,
        0.0, 1.0, 0.0, -tip_y + float(ram_z_mm),
        0.0, 0.0, 0.0, 1.0,
    )


def _assemble_stock_sections(raw_cad_shape, tool_id, spans, placement_matrix):
    """Build each inventoried length from the verified source cross-section."""
    source_length = float(raw_cad_shape.BoundBox.ZLength)
    shapes = []
    sections = []
    templates = {}
    for index, (left, right) in enumerate(spans, 1):
        length = round(right - left, 6)
        if length not in templates:
            cad_shape = (raw_cad_shape if abs(length - source_length) <= 1e-6
                         else _build_virtual_length_cad_prism(raw_cad_shape, length, tool_id))
            template = cad_shape.copy()
            template.transformShape(placement_matrix(length))
            templates[length] = template
        shape = templates[length].copy()
        shape.translate(App.Vector(left - float(shape.BoundBox.XMin), 0.0, 0.0))
        if abs(float(shape.BoundBox.XMax) - right) > 1e-3:
            raise ValueError(f"{tool_id}: CAD segment does not match its configured X span")
        shapes.append(shape)
        sections.append(ToolSectionConfig(
            f"{tool_id}_{index}", tool_id, length, (left, right), (left + right) / 2.0,
        ))
    assembly = shapes[0].multiFuse(shapes[1:]) if len(shapes) > 1 else shapes[0]
    if not assembly.isValid() or assembly.Volume <= 0:
        raise ValueError(f"{tool_id}: invalid CAD segment assembly")
    return assembly, tuple(sections)


# Shared across tool kinds and virtual lengths, like the numeric mesh budget.
_MAX_NATIVE_TOOLS = 12
_NATIVE_TOOLS = OrderedDict()
# Full CAD hashes supplied by explicit collision checks. A same-size edit with
# restored timestamps must not reuse a pre-check native shape (notably Windows).
_CAD_REVISIONS = OrderedDict()
_CACHE_COUNTS = dict(hits=0, misses=0, evictions=0)


def native_cache_stats():
    return dict(_CACHE_COUNTS, entries=len(_NATIVE_TOOLS), capacity=_MAX_NATIVE_TOOLS)



def remember_cad_revision(path, digest):
    path = Path(path).resolve()
    _CAD_REVISIONS[path] = digest
    _CAD_REVISIONS.move_to_end(path)
    while len(_CAD_REVISIONS) > 256:
        _CAD_REVISIONS.popitem(last=False)


def clear_native_tool_cache() -> None:
    """Drop cached CAD models without touching active tool instances."""
    _NATIVE_TOOLS.clear()
    _CAD_REVISIONS.clear()
    _CACHE_COUNTS.update(hits=0, misses=0, evictions=0)


def _tool_key(library, kind, path, offsets, spans, length, mode, reverse=None):
    # Profile edits may preserve both timestamp and size. Hash only the JSON.
    profile = library.profile_path(path.stem, kind)
    try:
        revision = sha256(profile.read_bytes()).digest()
    except FileNotFoundError:
        revision = None  # Legacy libraries derive the profile from FCStd.
    stat = path.stat()
    return (kind, path, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_ino, _CAD_REVISIONS.get(path.resolve()), profile.resolve(), revision,
            tuple(float(x) for x in (offsets or ())), spans, length, str(mode), reverse)


def prioritize_native_lengths(lengths):
    """Keep soon-needed virtual tools near the MRU end without changing lookup keys."""
    if not _NATIVE_TOOLS:
        return
    priority = {}
    for index, length in enumerate(lengths):
        priority.setdefault(round(length, 6), index)

    def next_use(key):
        tool = _NATIVE_TOOLS[key]
        if tool.is_virtual_length:
            length = tool.sections[0].length_mm if tool.sections else tool.length_mm
            return priority.get(round(length, 6), math.inf)
        return math.inf

    # Stable sorting retains LRU order within each group.
    for key in sorted(_NATIVE_TOOLS, key=next_use, reverse=True):
        _NATIVE_TOOLS.move_to_end(key)


def _cached_tool(key):
    tool = _NATIVE_TOOLS.get(key)
    _CACHE_COUNTS["misses" if tool is None else "hits"] += 1
    if tool is not None:
        _NATIVE_TOOLS.move_to_end(key)
        return _clone_loaded_tool(tool)
    return None


def _remember_tool(key, tool):
    _NATIVE_TOOLS[key] = _clone_loaded_tool(tool)
    _NATIVE_TOOLS.move_to_end(key)
    while len(_NATIVE_TOOLS) > _MAX_NATIVE_TOOLS:
        _NATIVE_TOOLS.popitem(last=False)
        _CACHE_COUNTS["evictions"] += 1


def _clone_loaded_tool(tool: LoadedTool) -> LoadedTool:
    cad_copy = tool.cad_shape.copy() if hasattr(tool.cad_shape, "copy") else tool.cad_shape
    mach_copy = tool.machine_shape.copy() if hasattr(tool.machine_shape, "copy") else tool.machine_shape
    proof = (
        (mach_copy, tool.validity_proof[1])
        if (tool.validity_proof is not None
            and isinstance(tool.validity_proof, tuple)
            and len(tool.validity_proof) == 2
            and tool.validity_proof[0] is tool.machine_shape)
        else None
    )
    return LoadedTool(
        tool_id=tool.tool_id,
        kind=tool.kind,
        file_path=tool.file_path,
        cad_shape=cad_copy,
        machine_shape=mach_copy,
        tip_radius_mm=tool.tip_radius_mm,
        included_angle_deg=tool.included_angle_deg,
        v_opening_mm=tool.v_opening_mm,
        effective_v_opening_mm=tool.effective_v_opening_mm,
        shoulder_radius_mm=tool.shoulder_radius_mm,
        v_depth_mm=tool.v_depth_mm,
        height_mm=tool.height_mm,
        length_mm=tool.length_mm,
        span_xm=tool.span_xm,
        origin_cad=tool.origin_cad,
        sections=tool.sections,
        source_length_mm=tool.source_length_mm,
        is_virtual_length=tool.is_virtual_length,
        tool_length_mode=tool.tool_length_mode,
        validity_proof=proof,
        mesh_generation=tool.mesh_generation,
        relief_windows=tool.relief_windows,
        working_sections=tool.working_sections,
        ram_z_mm=tool.ram_z_mm,
        punch_reversed=tool.punch_reversed,
    )


def _length_options(tool_id, virtual_length_mm, section_spans_xm, section_offsets_xm, tool_length_mode):
    """Normalize and validate length inputs before looking up either tool cache."""
    is_virtual = virtual_length_mm is not None
    section_spans_xm = normalize_section_spans(section_spans_xm)
    if section_spans_xm and (is_virtual or section_offsets_xm):
        raise ValueError("stock sections cannot use virtual length or legacy offsets")
    resolved_mode = (
        tool_length_mode
        if tool_length_mode is not None
        else ("SEGMENT_ASSEMBLY" if section_spans_xm else
              "ACTIVE_BEND_LENGTH" if is_virtual else "LIBRARY_FIXED")
    )
    v_len_key: Optional[float] = None
    if is_virtual:
        if (
            isinstance(virtual_length_mm, bool)
            or not isinstance(virtual_length_mm, (int, float))
            or math.isnan(float(virtual_length_mm))
            or math.isinf(float(virtual_length_mm))
            or float(virtual_length_mm) <= 1e-3
        ):
            raise ValueError(
                f"VIRTUAL_TOOL_CONSTRUCTION_FAILED: Invalid virtual_length_mm={virtual_length_mm!r} for {tool_id}"
            )
        # Geometry is extruded at the exact requested length, not at a
        # six-decimal rounded value. Aliasing two distinct lengths here made
        # the native solid depend on which operation populated the cache
        # first (continuous vs detached replay). Use the same binary float
        # as the native construction; no dimensional rounding is introduced.
        v_len_key = float(virtual_length_mm)
    return is_virtual, section_spans_xm, resolved_mode, v_len_key


def _assemble_machine_tool(cad_shape, base_machine_shape, tool_id, sec_len,
                           section_spans_xm, section_offsets_xm, placement_matrix):
    """Apply stock spans, legacy offsets or a centered single section."""
    if section_spans_xm:
        machine_shape, sections = _assemble_stock_sections(
            cad_shape, tool_id, section_spans_xm,
            placement_matrix,
        )
        span_xm = (section_spans_xm[0][0], section_spans_xm[-1][1])
        total_len = sum(section.length_mm for section in sections)
    elif section_offsets_xm and (len(section_offsets_xm) > 1 or section_offsets_xm[0]):
        sections_list = []
        fused_shape = None
        for idx, off_x in enumerate(section_offsets_xm):
            sec_shape = base_machine_shape.copy()
            sec_mat = App.Matrix(1, 0, 0, off_x, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
            sec_shape.transformShape(sec_mat)
            fused_shape = sec_shape if fused_shape is None else fused_shape.fuse(sec_shape)
            sec_span = (off_x - 0.5 * sec_len, off_x + 0.5 * sec_len)
            sections_list.append(ToolSectionConfig(
                section_id=f"{tool_id}_{idx+1}",
                tool_id=tool_id,
                length_mm=sec_len,
                span_xm=sec_span,
                offset_xm=off_x,
            ))
        total_len = sec_len * len(section_offsets_xm)
        span_xm = (min(s.span_xm[0] for s in sections_list), max(s.span_xm[1] for s in sections_list))
        machine_shape = fused_shape
        sections = tuple(sections_list)
    else:
        total_len = sec_len
        span_xm = (-0.5 * sec_len, 0.5 * sec_len)
        machine_shape = base_machine_shape
        sections = (ToolSectionConfig(
            section_id=f"{tool_id}_1",
            tool_id=tool_id,
            length_mm=sec_len,
            span_xm=span_xm,
            offset_xm=0.0,
        ),)
    return machine_shape, sections, span_xm, total_len


def _to_float(val: Any, default: Any = 0.0) -> float:
    try:
        if val not in (None, "", "NOT_SPECIFIED"):
            return float(val)
    except (ValueError, TypeError):
        pass
    try:
        if default not in (None, "", "NOT_SPECIFIED"):
            return float(default)
    except (ValueError, TypeError):
        pass
    return 0.0


def load_native_die(
    file_path: str | Path,
    library_root: Optional[str | Path] = None,
    section_offsets_xm: Optional[Sequence[float]] = None,
    virtual_length_mm: Optional[float] = None,
    tool_length_mode: Optional[str] = None,
    section_spans_xm: SectionSpans = (),
    station_stack=None,
) -> LoadedTool:
    """Load native FreeCAD die CAD model and transform into Machine Space (Z_top = 0.0).

    If section_offsets_xm is provided (e.g. [-50.0, 50.0]), assembles multiple explicitly
    configured 100mm sections along the machine X_m axis.
    If virtual_length_mm is provided, constructs an in-memory prism extruded along X_m to
    `virtual_length_mm` while strictly preserving the 2D cross-section and leaving the
    source .FCStd file untouched.
    """
    if station_stack is not None:
        from .station_cad import load_row
        return load_row(station_stack, "die", library_root, 0.)
    p = Path(file_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Die CAD file not found: {p}")
    if not HAS_FREECAD:
        raise RuntimeError("FreeCAD runtime is required to load native CAD die")

    is_virtual, section_spans_xm, resolved_mode, v_len_key = _length_options(
        p.stem, virtual_length_mm, section_spans_xm, section_offsets_xm, tool_length_mode,
    )
    from ...integration.portable_assets import source_library_root
    tool_lib = ToolLibrary25D(source_library_root(p, library_root))
    cache_key = _tool_key(tool_lib, ToolKind.DIE, p, section_offsets_xm,
                          section_spans_xm, v_len_key, resolved_mode)
    cached = _cached_tool(cache_key)
    if cached is not None:
        return cached

    profile = tool_lib.load_tool(p.stem, ToolKind.DIE)
    if profile.die_datums is None:
        raise ValueError(f"MISSING_TOOLING_EVIDENCE: Die '{p.stem}' has no verified die_datums.")

    datums = profile.die_datums
    origin_cad = (datums.v_groove_center[0], datums.top_datum_plane_y)
    source_sec_len = float(profile.length_mm) if profile.length_mm else 100.0

    # Preserve any pre-existing user-opened CAD tool documents.
    existing_documents = set(App.listDocuments())
    previous_document = getattr(getattr(App, "ActiveDocument", None), "Name", None)
    doc = App.openDocument(str(p), True)
    try:
        pad = doc.getObject("Pad") or doc.getObject("Body")
        if pad is None or not hasattr(pad, "Shape") or pad.Shape.isNull():
            for o in doc.Objects:
                if hasattr(o, "Shape") and not o.Shape.isNull() and o.Shape.Solids:
                    pad = o
                    break
        if pad is None or pad.Shape.isNull():
            raise ValueError(f"No valid Part.Shape solid found in {p}")

        raw_cad_shape = pad.Shape.copy()
        if is_virtual:
            cad_shape = _build_virtual_length_cad_prism(
                raw_cad_shape, float(virtual_length_mm), tool_label=p.stem
            )
            sec_len = float(virtual_length_mm)
        else:
            cad_shape = raw_cad_shape
            sec_len = source_sec_len

        base_mat = _matrix_for_die(origin_cad, sec_len)
        base_machine_shape = cad_shape.copy()
        base_machine_shape.transformShape(base_mat)

        if not base_machine_shape.isValid() or base_machine_shape.Volume <= 0:
            raise ValueError(f"Transformed die shape is invalid or non-solid: {p}")

        machine_shape, sections, span_xm, total_len = _assemble_machine_tool(
            cad_shape, base_machine_shape, p.stem, sec_len, section_spans_xm, section_offsets_xm,
            lambda length: _matrix_for_die(origin_cad, length),
        )

        # Authoritative shoulder fillet center detection from machine solid:
        # The true kinematic die opening V_effective is 2 * y_shoulder_fillet_center
        # which governs the exact tangent contact with the sheet workpiece.
        effective_v = float(profile.v_opening_mm)
        try:
            shoulder_centers = []
            sh_r = float(profile.shoulder_radius_mm)
            for f in machine_shape.Faces:
                surf = getattr(f, "Surface", None)
                if surf is not None and hasattr(surf, "Radius") and abs(surf.Radius - sh_r) < 1e-3:
                    if abs(f.BoundBox.ZMax - 0.0) < 1e-3:
                        shoulder_centers.append(surf.Center)
            if shoulder_centers:
                y_offs = [abs(c.y) for c in shoulder_centers]
                effective_v = float(2.0 * (sum(y_offs) / len(y_offs)))
        except Exception:
            pass

        sh_radius = _to_float(profile.shoulder_radius_mm, getattr(datums, "shoulder_radius_mm", 0.0))

        from freecad.bendseq.core.kinematics2d.native_collision_3d import check_solid_validity
        die_valid = check_solid_validity(machine_shape, "die_machine_shape")

        loaded_die = LoadedTool(
            tool_id=p.stem,
            kind="DIE",
            file_path=str(p),
            cad_shape=cad_shape,
            machine_shape=machine_shape,
            tip_radius_mm=0.0,
            included_angle_deg=float(profile.die_angle_deg),
            v_opening_mm=float(profile.v_opening_mm),
            effective_v_opening_mm=effective_v,
            shoulder_radius_mm=sh_radius,
            v_depth_mm=float(datums.v_depth_mm),
            height_mm=float(profile.height_mm),
            length_mm=total_len,
            span_xm=span_xm,
            origin_cad=origin_cad,
            sections=sections,
            source_length_mm=source_sec_len,
            is_virtual_length=is_virtual,
            tool_length_mode=resolved_mode,
            validity_proof=(machine_shape, die_valid),
        )
        _remember_tool(cache_key, loaded_die)
        return loaded_die
    finally:
        if doc.Name not in existing_documents:
            App.closeDocument(doc.Name)
        if previous_document is not None and App.getDocument(previous_document) is not None:
            App.setActiveDocument(previous_document)


def load_native_punch(
    file_path: str | Path,
    ram_z_mm: float = 0.0,
    library_root: Optional[str | Path] = None,
    section_offsets_xm: Optional[Sequence[float]] = None,
    virtual_length_mm: Optional[float] = None,
    tool_length_mode: Optional[str] = None,
    section_spans_xm: SectionSpans = (),
    reverse_punch: bool | None = None,
    relief_windows: tuple = (),
    station_stack=None,
) -> LoadedTool:
    """Load native FreeCAD punch CAD model and transform into Machine Space (tip at ram_z_mm).

    If section_offsets_xm is provided (e.g. [-50.0, 50.0]), assembles multiple explicitly
    configured 100mm sections along the machine X_m axis.
    If virtual_length_mm is provided, constructs an in-memory prism extruded along X_m to
    `virtual_length_mm` while strictly preserving the 2D cross-section and leaving the
    source .FCStd file untouched.
    """
    if station_stack is not None:
        from .station_cad import load_row
        return load_row(station_stack, "punch", library_root, ram_z_mm)
    p = Path(file_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Punch CAD file not found: {p}")
    if not HAS_FREECAD:
        raise RuntimeError("FreeCAD runtime is required to load native CAD punch")

    ram_z_mm = _ram_height(ram_z_mm)
    is_virtual, section_spans_xm, resolved_mode, v_len_key = _length_options(
        p.stem, virtual_length_mm, section_spans_xm, section_offsets_xm, tool_length_mode,
    )
    from ...integration.portable_assets import source_library_root
    tool_lib = ToolLibrary25D(source_library_root(p, library_root))
    cache_key = _tool_key(tool_lib, ToolKind.PUNCH, p, section_offsets_xm,
                          section_spans_xm, v_len_key, resolved_mode, reverse_punch)
    if relief_windows:
        cache_key = (cache_key, relief_windows)
    cached = _cached_tool(cache_key)
    if cached is not None:
        # _cached_tool already cloned both solids. Only move this private copy.
        if ram_z_mm == cached.ram_z_mm:
            return cached
        cached.machine_shape.translate(App.Vector(0.0, 0.0, ram_z_mm - cached.ram_z_mm))
        return replace(cached, ram_z_mm=ram_z_mm)

    profile = tool_lib.load_tool(p.stem, ToolKind.PUNCH)
    if profile.punch_datums is None:
        raise ValueError(f"MISSING_TOOLING_EVIDENCE: Punch '{p.stem}' has no verified punch_datums.")

    if reverse_punch is None:
        reverse_punch = profile.punch_reversed
    datums = profile.punch_datums
    origin_cad = (datums.working_tip[0], datums.working_tip[1])
    source_sec_len = float(profile.length_mm) if profile.length_mm else 100.0

    # Preserve any pre-existing user-opened CAD tool documents.
    existing_documents = set(App.listDocuments())
    previous_document = getattr(getattr(App, "ActiveDocument", None), "Name", None)
    doc = App.openDocument(str(p), True)
    try:
        pad = doc.getObject("Pad") or doc.getObject("Body")
        if pad is None or not hasattr(pad, "Shape") or pad.Shape.isNull():
            for o in doc.Objects:
                if hasattr(o, "Shape") and not o.Shape.isNull() and o.Shape.Solids:
                    pad = o
                    break
        if pad is None or pad.Shape.isNull():
            raise ValueError(f"No valid Part.Shape solid found in {p}")

        raw_cad_shape = pad.Shape.copy()
        if is_virtual:
            cad_shape = _build_virtual_length_cad_prism(
                raw_cad_shape, float(virtual_length_mm), tool_label=p.stem
            )
            sec_len = float(virtual_length_mm)
        else:
            cad_shape = raw_cad_shape
            sec_len = source_sec_len

        base_mat = _matrix_for_punch(origin_cad, sec_len, ram_z_mm, reverse_punch=reverse_punch)
        base_machine_shape = cad_shape.copy()
        base_machine_shape.transformShape(base_mat)

        if not base_machine_shape.isValid() or base_machine_shape.Volume <= 0:
            raise ValueError(f"Transformed punch shape is invalid or non-solid: {p}")

        machine_shape, sections, span_xm, total_len = _assemble_machine_tool(
            cad_shape, base_machine_shape, p.stem, sec_len, section_spans_xm, section_offsets_xm,
            lambda length: _matrix_for_punch(origin_cad, length, ram_z_mm, reverse_punch=reverse_punch),
        )

        if relief_windows:
            from .horn_punch import cut_windows
            machine_shape = cut_windows(machine_shape, span_xm, ram_z_mm, relief_windows)

        tip_r = _to_float(profile.tip_radius_mm, getattr(datums, "tip_radius_mm", 0.0))

        from freecad.bendseq.core.kinematics2d.native_collision_3d import check_solid_validity
        punch_valid = check_solid_validity(machine_shape, "punch_machine_shape")

        loaded_punch = LoadedTool(
            tool_id=p.stem,
            kind="PUNCH",
            file_path=str(p),
            cad_shape=cad_shape,
            machine_shape=machine_shape,
            tip_radius_mm=tip_r,
            included_angle_deg=float(datums.included_angle_deg),
            v_opening_mm=0.0,
            shoulder_radius_mm=0.0,
            v_depth_mm=0.0,
            height_mm=float(profile.height_mm),
            length_mm=total_len,
            span_xm=span_xm,
            origin_cad=origin_cad,
            sections=sections,
            source_length_mm=source_sec_len,
            is_virtual_length=is_virtual,
            tool_length_mode=resolved_mode,
            validity_proof=(machine_shape, punch_valid),
            ram_z_mm=float(ram_z_mm),
            punch_reversed=reverse_punch,
            relief_windows=relief_windows,
        )
        _remember_tool(cache_key, loaded_punch)
        return loaded_punch
    finally:
        if doc.Name not in existing_documents:
            App.closeDocument(doc.Name)
        if previous_document is not None and App.getDocument(previous_document) is not None:
            App.setActiveDocument(previous_document)


def _ram_height(value):
    z = float(value)
    if not math.isfinite(z):
        raise ValueError("Punch ram height is not finite")
    return z


def set_punch_ram_z(punch: LoadedTool, ram_z_mm: float) -> LoadedTool:
    """Move the previously assembled CAD solid as a rigid body along the ram."""
    if punch.kind != "PUNCH":
        raise ValueError("Can only set ram_z for PUNCH tool")
    z = _ram_height(ram_z_mm)
    machine_shape = punch.machine_shape.copy()
    machine_shape.translate(App.Vector(0.0, 0.0, z - punch.ram_z_mm))
    proof = punch.validity_proof
    return replace(punch, machine_shape=machine_shape, ram_z_mm=z,
                   validity_proof=((machine_shape, proof[1]) if proof is not None
                                   and proof[0] is punch.machine_shape else None))

