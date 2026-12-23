"""Machine-X layout shared by Coin3D and the native OCC check."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from math import isfinite


SectionSpans = tuple[tuple[float, float], ...]
CONTACT_EPS_MM = 1e-6
MAX_PUNCH_SHORTFALL_MM = 15.0


@dataclass(frozen=True)
class ToolAssembly:
    bend_length_mm: float
    punch_spans_xm: SectionSpans
    die_spans_xm: SectionSpans
    clamp_spans_xm: SectionSpans

    # None preserves historical cutout inference. A verified plain stock
    # choice must not inherit allowances from same-length handed stock.
    punch_cutouts_mm: tuple[float, float] | None = None

    @property
    def punch_center_xm(self):
        return (self.punch_spans_xm[0][0] + self.punch_spans_xm[-1][1]) / 2

    @classmethod
    def from_plan(cls, plan):
        if plan["status"] == "ASSEMBLY_SEARCH_LIMIT":
            raise ValueError("Selection stopped before all layout candidates were checked.")
        if plan["status"] != "ASSEMBLY_CANDIDATE_UNVERIFIED":
            raise ValueError("Could not find a shared set for the longest bend line.")
        clamps = plan["clamps"]
        if clamps["proposed_reposition"]:
            raise ValueError("Enter actual clamp centers or their count for a symmetric row.")

        def spans(kind):
            return normalize_section_spans(
                (item["start_x_mm"], item["end_x_mm"]) for item in plan[kind + "_segments"]
            )

        return cls(
            plan["required_mm"], spans("punch"), spans("die"),
            clamp_spans_for_centres(clamps["centers_mm"], clamps["width_mm"]),
        )


def clamp_spans_for_centres(centres_mm, width_mm) -> SectionSpans:
    half = width_mm / 2.0
    return tuple((centre - half, centre + half) for centre in centres_mm)


def punch_segment_supports(punch_spans, clamp_spans):
    """Clamp numbers and positive axial overlap for every punch segment."""
    supports = []
    for left, right in punch_spans:
        contacts = []
        for number, (clamp_left, clamp_right) in enumerate(clamp_spans, 1):
            overlap = min(right, clamp_right) - max(left, clamp_left)
            if overlap > CONTACT_EPS_MM:
                contacts.append((number, overlap))
        supports.append(tuple(contacts))
    return tuple(supports)


def normalize_section_spans(spans) -> SectionSpans:
    spans = tuple(sorted((float(left), float(right)) for left, right in spans))
    if any(not (isfinite(left) and isfinite(right) and right - left > 1e-3)
           for left, right in spans):
        raise ValueError("Invalid tooling segment bounds.")
    if any(a[1] > b[0] + 1e-6 for a, b in pairwise(spans)):
        raise ValueError("Tooling segments overlap along X.")
    return spans


def end_shortfalls_mm(centre, length, spans):
    """Uncovered length at each end of a continuous working run.

    A neighbour on the same ram is not working coverage. Reject a gap,
    overlap, invalid span or a run that does not contain the bend centre;
    never use a global bounding box to bridge an empty space.
    """
    spans = normalize_section_spans(spans)
    if (not isfinite(centre) or not isfinite(length) or length <= 0
            or not spans or not spans[0][0] < centre < spans[-1][1]
            or any(abs(a[1]-b[0]) > CONTACT_EPS_MM for a,b in pairwise(spans))):
        raise ValueError("Invalid continuous working tool span")
    return (max(0., spans[0][0] - centre + length/2),
            max(0., centre + length/2 - spans[-1][1]))


def native_section_options(tooling, kind: str) -> dict:
    stack = getattr(tooling, "station_layout", None)
    if stack is not None:
        return {"station_stack": stack}
    spans = getattr(tooling, f"{kind}_section_spans_xm", ())
    options = (
        {"section_spans_xm": spans} if spans
        else {"section_offsets_xm": getattr(tooling, f"{kind}_section_offsets_xm", ()) or None}
    )
    if not spans and getattr(tooling, "match_active_bend_length", False) and getattr(tooling, "station_xm_mm", 0.):
        options["section_offsets_xm"] = (tooling.station_xm_mm,)
    punch = getattr(tooling, "punch", None)
    if kind == "punch" and punch is not None:
        options["reverse_punch"] = bool(getattr(punch, "punch_reversed", False))
        from .horn_punch import relief_windows
        windows = relief_windows(tooling)
        if windows:
            options["relief_windows"] = windows
    return options


def has_native_sections(tooling) -> bool:
    return any(
        getattr(tooling, f"{kind}_section_{field}_xm", ())
        for kind in ("punch", "die") for field in ("offsets", "spans")
    )
