"""Verify fixed physical tool spans from the SAME native FreeCAD loaders as 3D.

A catalog length is not geometry evidence. Virtual tool stretching is not
allowed for this physical benchmark. Geometry must be sourced from verified
FCStd tooling and its actual machine-space Part.Shape BoundBox.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from typing import Any

from .tooling_assembly import has_native_sections, native_section_options


@dataclass(frozen=True)
class VerifiedToolSpans:
    punch_span_xm: tuple[float, float]
    die_span_xm: tuple[float, float]
    punch_source: str
    die_source: str
    punch_sections_xm: tuple[tuple[float, float], ...] = ()
    die_sections_xm: tuple[tuple[float, float], ...] = ()

    def to_dict(self) -> dict:
        return {
            "status": "SOURCE_CAD_FIXED_TOOL_MACHINE_BBOX_VERIFIED",
            "punch_span_xm": list(self.punch_span_xm),
            "die_span_xm": list(self.die_span_xm),
            "punch_source": self.punch_source,
            "die_source": self.die_source,
            "punch_sections_xm": [list(x) for x in self.punch_sections_xm],
            "die_sections_xm": [list(x) for x in self.die_sections_xm],
            "note": "X range from native transformed fixed CAD solids; not a continuous trajectory proof",
        }


def span_from_native_shape(tool: Any, name: str) -> tuple[float, float]:
    """Get the actual transformed machine-X extents; fail closed on all gaps."""
    if tool is None or getattr(tool, "is_virtual_length", True):
        raise ValueError(f"{name}: native fixed-length CAD tool required")
    shape = getattr(tool, "machine_shape", None)
    if shape is None:
        raise ValueError(f"{name}: machine-space solid missing")
    if shape.isNull() or not shape.isValid() or float(shape.Volume) <= 0:
        raise ValueError(f"{name}: native machine-space solid is invalid")
    bb = getattr(shape, "BoundBox", None)
    if bb is None:
        raise ValueError(f"{name}: native machine-space BoundBox missing")
    a, b = float(bb.XMin), float(bb.XMax)
    if not (isfinite(a) and isfinite(b) and b > a + 1e-3):
        raise ValueError(f"{name}: invalid machine X extents")
    nominal = getattr(tool, "span_xm", None)
    if nominal is None or len(nominal) != 2:
        raise ValueError(f"{name}: source-loader span missing")
    n0, n1 = map(float, nominal)
    if not all(isfinite(v) for v in (n0, n1)):
        raise ValueError(f"{name}: nonfinite source-loader span")
    if abs(a - n0) > 1e-3 or abs(b - n1) > 1e-3:
        raise ValueError(
            f"{name}: transformed CAD X extents {(a, b)} disagree with loader span {(n0, n1)}"
        )
    return a, b


def _verified_sections(tool: Any, name: str, options: dict):
    """Verify that each native CAD section occupies its configured machine-X range."""
    from freecad.bendseq.core.kinematics2d.native_tool_loader import check_tool_coverage

    sections = tuple(getattr(tool, "sections", ()))
    requested_offsets = options.get("section_offsets_xm") or ()
    requested_spans = options.get("section_spans_xm") or ()
    stack = options.get("station_stack")
    if stack:
        requested = tuple(p.span for p in stack.layout.row(name.lower()))
        if len(sections) != len(requested) or any(
                abs(x-y) > 1e-6 for sec, pair in zip(sections, requested) for x,y in zip(sec.span_xm, pair)):
            raise ValueError(f"{name} · station CAD spans")
        # Neighbouring groups can be separated by air. Only the working
        # run may contribute to coverage of the selected bend.
        return tuple(p.span for p in stack.layout.active(name.lower()))
    expected_count = len(requested_spans or requested_offsets) or 1
    if len(sections) != expected_count:
        raise ValueError(f"{name}: expected {expected_count} native sections, got {len(sections)}")
    spans = tuple(tuple(map(float, sec.span_xm)) for sec in sections)
    for actual, expected in zip(spans, requested_spans):
        if any(abs(a - b) > 1e-6 for a, b in zip(actual, expected)):
            raise ValueError(f"{name}: section placed at unexpected X span")
    if requested_spans or requested_offsets:
        for sec, requested in zip(sections, requested_offsets):
            if abs(float(sec.offset_xm) - float(requested)) > 1e-6:
                raise ValueError(f"{name}: section placed at unexpected X")
            if any(not isfinite(x) for x in sec.span_xm):
                raise ValueError(f"{name}: nonfinite native section extent")
        full = (min(x[0] for x in spans), max(x[1] for x in spans))
        result = check_tool_coverage(full, tuple(tool.span_xm), sections, tolerance_mm=0.01)
        if not result.is_covered:
            raise ValueError(f"{name}: native section coverage failed: {result.reason}")
        # A section assembly with overlapping solid volumes must not pretend
        # two overlapping sections provide additional effective length.
        ordered = sorted(spans)
        for left, right in zip(ordered, ordered[1:]):
            if right[0] < left[1] - 0.01:
                raise ValueError(f"{name}: overlapping native tool sections")
    return spans



_MAX_SIGNATURE_BYTES = 64 * 1024 * 1024


def _content_revision(path, *, optional=False, parse_json=False):
    """Read exact content, not merely timestamps; refuse an unstable read."""
    try:
        before = path.stat()
    except FileNotFoundError:
        if optional:
            return (str(path), "missing"), None
        raise
    def stamp(st):
        return st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino
    limit = 2 * 1024 * 1024 if parse_json else _MAX_SIGNATURE_BYTES
    if before.st_size > limit or not path.is_file():
        raise ValueError("Tool identity unavailable")
    digest = sha256()
    data = b"" if parse_json else None
    with path.open("rb") as stream:
        total = 0
        for block in iter(lambda: stream.read(128 * 1024), b""):
            total += len(block)
            if total > limit:
                raise ValueError("Tool identity too large")
            digest.update(block)
            if parse_json:
                data += block
    if stamp(before) != stamp(path.stat()) or total != before.st_size:
        raise ValueError("Tool source changed while reading")
    return (str(path), stamp(before), digest.digest()), data


class VerifiedSpanCache:
    """Successful numeric native tool spans, local to one tooling search.

    This is not a collision or a coverage verdict. Each caller still checks
    its own required length, clamp support and per-side allowance. Native
    collision screening loads the tools and measures every required pose.
    Only individually mounted legacy/native rows with fully known source
    identity are cached; station stacks and open CAD documents fall back.
    """
    def __init__(self, capacity=128):
        self.capacity = capacity
        self.rows = OrderedDict()
        self.hits = self.misses = self.uncacheable = 0

    @staticmethod
    def _key(source, kind, options, ram_z):
        if "station_stack" in options:
            return None
        source = Path(source).expanduser().resolve()
        if source.parent.name != kind:
            return None
        # Native loader opens this path. An unsaved editor can have geometry
        # not represented by the file content, so don't certify reuse there.
        import FreeCAD as App
        for doc in App.listDocuments().values():
            name = getattr(doc, "FileName", "")
            if name and Path(name).expanduser().resolve() == source:
                return None
        cad, _ = _content_revision(source)
        stock, _ = _content_revision(source.with_suffix(".tooling.json"), optional=True)
        profile, raw = _content_revision(source.with_suffix(".profile25d.json"),
                                         optional=True, parse_json=True)
        if raw is not None:
            # A copied profile with an external original can select a legacy
            # CAD-derived profile conditionally on that other file's content.
            # Do not cache that ambiguous geometry path.
            reference = json.loads(raw)["source_file"]
            if not isinstance(reference, str) or not Path(reference).expanduser().samefile(source):
                return None
        # Same-size edits with restored timestamps also have a new generation
        # in the actual native loader, even for headless selection callers.
        from .native_tool_loader import remember_cad_revision
        remember_cad_revision(source, cad[-1])
        key = (kind, cad, stock, profile, tuple(sorted(options.items())), ram_z)
        hash(key)  # Unknown/unhashable native options cannot certify identity.
        return key

    def _checked_key(self, source, kind, options, ram_z):
        try:
            return self._key(source, kind, options, ram_z)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError, RuntimeError):
            return None

    def lookup(self, source, kind, options, ram_z):
        key = self._checked_key(source, kind, options, ram_z)
        if key is not None and key in self.rows:
            self.hits += 1
            self.rows.move_to_end(key)
            return key, self.rows[key]
        if key is None:
            self.uncacheable += 1
        else:
            self.misses += 1
        return key, None

    def check(self, key, source, kind, options, ram_z):
        if key is not None and key != self._checked_key(source, kind, options, ram_z):
            # Refuse evidence for a tool changed while measuring it.
            raise ValueError("Tool source changed while verifying native spans")

    def remember(self, key, source, kind, options, ram_z, row):
        if key is None:
            return
        self.rows[key] = row
        self.rows.move_to_end(key)
        while len(self.rows) > self.capacity:
            self.rows.popitem(last=False)


def verified_fixed_tool_spans(tooling: Any, *, ram_z_mm: float = 0.0,
                              cache: VerifiedSpanCache | None = None) -> VerifiedToolSpans:
    """Load the selected verified FCStd source models in machine coordinates.

    Does not infer source geometry from catalog length or tool names.
    Does not fabricate a 100mm fallback. Runs only in a FreeCAD environment.
    """
    from freecad.bendseq.core.kinematics2d.physical_validation_25d import _source_path
    from freecad.bendseq.core.kinematics2d.native_tool_loader import (
        load_native_punch, load_native_die,
    )

    punch_source = _source_path(getattr(tooling, "punch", None))
    die_source = _source_path(getattr(tooling, "die", None))
    if punch_source is None or die_source is None:
        raise ValueError("Both selected tools must have GEOMETRY_VERIFIED FCStd source files")
    p_options = native_section_options(tooling, "punch")
    d_options = native_section_options(tooling, "die")
    if bool(getattr(tooling, "match_active_bend_length", False)) and has_native_sections(tooling):
        raise ValueError("physical sections and virtual tool stretching cannot be combined")
    ram_z_mm = float(ram_z_mm)
    p_key = d_key = p_row = d_row = None
    if cache is not None:
        p_key, p_row = cache.lookup(punch_source, "punch", p_options, ram_z_mm)
        d_key, d_row = cache.lookup(die_source, "die", d_options, 0.)
    # Preserve the original native load and validation order for all misses.
    punch = load_native_punch(punch_source, ram_z_mm=ram_z_mm, **p_options) if p_row is None else None
    die = load_native_die(die_source, **d_options) if d_row is None else None
    punch_span = span_from_native_shape(punch, "PUNCH") if p_row is None else p_row[0]
    die_span = span_from_native_shape(die, "DIE") if d_row is None else d_row[0]
    punch_sections = _verified_sections(punch, "PUNCH", p_options) if p_row is None else p_row[1]
    die_sections = _verified_sections(die, "DIE", d_options) if d_row is None else d_row[1]
    # Cache only successful pair verification, never exceptions.
    if cache is not None:
        # Revalidate hits as well: loading the other row may have taken time.
        cache.check(p_key, punch_source, "punch", p_options, ram_z_mm)
        cache.check(d_key, die_source, "die", d_options, 0.)
        if p_row is None:
            cache.remember(p_key, punch_source, "punch", p_options, ram_z_mm,
                           (punch_span, punch_sections))
        if d_row is None:
            cache.remember(d_key, die_source, "die", d_options, 0.,
                           (die_span, die_sections))
    return VerifiedToolSpans(
        punch_span_xm=punch_span,
        die_span_xm=die_span,
        punch_source=str(Path(punch_source).expanduser().resolve()),
        die_source=str(Path(die_source).expanduser().resolve()),
        punch_sections_xm=punch_sections,
        die_sections_xm=die_sections,
    )
