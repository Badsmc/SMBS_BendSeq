"""Native sampled trajectory validation and verified FCStd source resolution.

Explicitly requested, never called during animation. No result certifies a
continuous swept volume or machine safety.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from .tooling_25d import ValidationStatus
from .tooling_assembly import has_native_sections, native_section_options


class PhysicalEvidence(str, Enum):
    COLLISION = "COLLISION"
    UNVERIFIED = "UNVERIFIED"
    CONDITIONAL = "CONDITIONAL"
    SECTION_CLEAR_3D_UNVERIFIED = "SECTION_CLEAR_3D_UNVERIFIED"
    SAMPLED_3D_CLEAR_NOT_CONTINUOUS = "SAMPLED_3D_CLEAR_NOT_CONTINUOUS"


@dataclass(frozen=True)
class CurrentPosePhysicalReport:
    status: PhysicalEvidence
    section_status: str
    native_status: str
    reason: str
    checked_scope: tuple[str, ...]
    raw_report: Any = None
    tool_length_info: dict[str, Any] | None = None
    end_zone_analysis: Any = None
    is_conditional: bool = False

    @property
    def is_fully_qualified(self) -> bool:
        # A single sample never certifies an entire press cycle, tool
        # coverage, support, transport or frame/backgauge clearance.
        return False


def _unverified(
    reason: str,
    section_status: str = "NOT_CHECKED",
    native_status: str = "NOT_CHECKED",
    tool_length_info: dict[str, Any] | None = None,
    end_zone_analysis: Any = None,
) -> CurrentPosePhysicalReport:
    return CurrentPosePhysicalReport(
        PhysicalEvidence.UNVERIFIED,
        section_status,
        native_status,
        str(reason),
        (),
        tool_length_info=tool_length_info,
        end_zone_analysis=end_zone_analysis,
        is_conditional=False,
    )


def _build_tool_length_info(
    active_bend_id: str,
    active_bend_length_mm: float,
    effective_bend_span_xm: tuple[float, float],
    desired_midpoint_xm: float,
    punch,
    die,
) -> dict[str, Any]:
    is_virtual = bool(getattr(punch, "is_virtual_length", False) or getattr(die, "is_virtual_length", False))
    p_span = getattr(punch, "span_xm", (0.0, 0.0))
    d_span = getattr(die, "span_xm", (0.0, 0.0))
    return {
        "active_bend_id": str(active_bend_id),
        "active_bend_length_mm": float(active_bend_length_mm),
        "effective_bend_span_xm": [float(effective_bend_span_xm[0]), float(effective_bend_span_xm[1])],
        "desired_midpoint_xm": float(desired_midpoint_xm),
        "is_virtual_tool_geometry": is_virtual,
        "tool_length_mode": str(getattr(punch, "tool_length_mode", "SOURCE_CAD_LENGTH")),
        "punch_tool_id": str(getattr(punch, "tool_id", "")),
        "punch_source_file": str(getattr(punch, "file_path", getattr(punch, "source_file", ""))),
        "punch_source_length_mm": float(getattr(punch, "source_length_mm", getattr(punch, "total_length_mm", 0.0))),
        "punch_virtual_length_mm": (
            float(punch.virtual_length_mm) if getattr(punch, "virtual_length_mm", None) is not None else None
        ),
        "punch_effective_length_mm": float(getattr(punch, "length_mm", getattr(punch, "total_length_mm", 0.0))),
        "punch_span_xm": [float(p_span[0]), float(p_span[1])],
        "punch_sections": [
            [float(x) for x in sec.span_xm] for sec in getattr(punch, "sections", ())
        ],
        "die_tool_id": str(getattr(die, "tool_id", "")),
        "die_source_file": str(getattr(die, "file_path", getattr(die, "source_file", ""))),
        "die_source_length_mm": float(getattr(die, "source_length_mm", getattr(die, "total_length_mm", 0.0))),
        "die_virtual_length_mm": (
            float(die.virtual_length_mm) if getattr(die, "virtual_length_mm", None) is not None else None
        ),
        "die_effective_length_mm": float(getattr(die, "length_mm", getattr(die, "total_length_mm", 0.0))),
        "die_span_xm": [float(d_span[0]), float(d_span[1])],
        "die_sections": [
            [float(x) for x in sec.span_xm] for sec in getattr(die, "sections", ())
        ],
    }


def _source_path(profile) -> Path | None:
    if profile is None or getattr(profile, "validation_status", None) != ValidationStatus.GEOMETRY_VERIFIED:
        return None
    value = getattr(profile, "source_file", "")
    if not isinstance(value, str) or not value.strip():
        return None
    from freecad.bendseq.user_data_migration import relocated_path
    p = Path(relocated_path(value)).expanduser()
    # Native loader resolves CAD datums again by FCStd stem. Refuse a
    # different profile identity instead of checking the wrong tool.
    if (p.is_file() and p.suffix.lower() == ".fcstd"
            and p.stem == getattr(profile, "tool_id", None)):
        return p
    return None


def check_active_25d_bend_trajectory(
    session,
    tooling,
    *,
    config=None,
    desired_midpoint_xm: float | None = None,
    match_active_bend_length: bool | None = None,
    virtual_tool_length_mm: float | None = None,
    allow_end_zone_collision: bool | None = None,
    end_zone_length_mm: float | None = None,
    classify_end_zone_length_mm: float = 0.0,
    reverse_axis: bool = False,
    sequence_geometry_cache=None,
):
    """Run the existing D6.3.4 adaptive 3D oracle for ONE active bend.

    Invoked only by explicit request, never from the animation timer.
    The D6 validator restores FoldState in its own finally block. This
    service still checks the incoming state afterward and refuses a result
    if a mutation escaped. The result is bounded SAMPLED evidence only.
    """
    if desired_midpoint_xm is None:
        desired_midpoint_xm = getattr(tooling, "station_xm_mm", 0.)
    if session is None or getattr(session, "fold_state", None) is None:
        return _unverified("part_not_loaded")
    if not getattr(tooling, "aligned", False):
        return _unverified("tooling_not_aligned")
    punch_file = _source_path(getattr(tooling, "punch", None))
    die_file = _source_path(getattr(tooling, "die", None))
    if punch_file is None or die_file is None:
        return _unverified("real_verified_selected_punch_and_die_fcstd_required")

    eff_match_len = (
        bool(getattr(tooling, "match_active_bend_length", False))
        if match_active_bend_length is None
        else bool(match_active_bend_length)
    )
    eff_allow_end_zone = (
        bool(getattr(tooling, "allow_end_zone_collision", False))
        if allow_end_zone_collision is None
        else bool(allow_end_zone_collision)
    )
    eff_end_zone_len = (
        float(getattr(tooling, "end_zone_length_mm", 0.0))
        if end_zone_length_mm is None
        else float(end_zone_length_mm)
    )
    eff_classify_end_zone_len = (
        float(classify_end_zone_length_mm)
        if float(classify_end_zone_length_mm) > 0.0
        else eff_end_zone_len
    )

    if has_native_sections(tooling) and (eff_match_len or virtual_tool_length_mm is not None):
        return _unverified("native_sections_incompatible_with_virtual_tool_length")

    state = session.fold_state
    original_angles = dict(state.angles)
    original_transforms = dict(state.transforms)
    active_id = session.active_bend_id
    order = tuple(session.bend_order)
    if active_id not in order:
        return _unverified("active_bend_not_in_order")
    index = order.index(active_id)
    prior = {}
    for bid in order[:index]:
        target = float(state.bends[bid].angle_deg)
        if abs(float(original_angles.get(bid, 0.0)) - target) > 1e-6:
            return _unverified("prior_bend_not_completed:" + bid)
        prior[bid] = target
    if any(abs(float(original_angles.get(bid, 0.0))) > 1e-6
           for bid in order[index + 1:]):
        return _unverified("later_bend_already_modified")

    report = None
    tool_len_info = None
    try:
        import FreeCAD as App
        from math import dist
        from .native_tool_loader import load_native_die, load_native_punch
        from .native_collision_3d import EndZoneCollisionPolicy
        from .motion_trajectory_3d import (
            AdaptiveTrajectoryValidator3D, TrajectoryEvidenceStatus, is_blocking_collision,
        )
        active = state.bends[active_id]
        axis = getattr(active, "axis_xyz", None)
        if axis is not None:
            length = dist(axis[0], axis[1])
        elif eff_match_len or virtual_tool_length_mm is not None:
            raise ValueError("VIRTUAL_TOOL_CONSTRUCTION_FAILED: active bend missing axis_xyz")
        else:
            length = 0.0
        span = (-length / 2.0 + desired_midpoint_xm, length / 2.0 + desired_midpoint_xm)
        eff_virt_len = (
            float(virtual_tool_length_mm)
            if virtual_tool_length_mm is not None
            else (float(length) if eff_match_len else None)
        )
        prev = getattr(getattr(App, "ActiveDocument", None), "Name", None)
        try:
            punch = load_native_punch(
                punch_file, ram_z_mm=50.0, virtual_length_mm=eff_virt_len,
                **native_section_options(tooling, "punch"),
            )
            die = load_native_die(
                die_file, virtual_length_mm=(getattr(tooling, "die_length_override_mm", None) or eff_virt_len)
                if eff_virt_len is not None else None, **native_section_options(tooling, "die"),
            )
            tool_len_info = _build_tool_length_info(
                active_id, length, span, desired_midpoint_xm, punch, die,
            )
            ez_policy = (
                EndZoneCollisionPolicy(
                    allow_end_zone_collision=eff_allow_end_zone,
                    end_zone_length_mm=eff_end_zone_len,
                )
                if (eff_allow_end_zone or eff_end_zone_len > 0.0)
                else None
            )
            if ez_policy is not None or eff_classify_end_zone_len > 0.0:
                validator = AdaptiveTrajectoryValidator3D(
                    state,
                    session.panel_build,
                    punch,
                    die,
                    config=config,
                    desired_midpoint_xm=desired_midpoint_xm,
                    reverse_axis=bool(reverse_axis),
                    end_zone_policy=ez_policy,
                    classify_end_zone_length_mm=eff_classify_end_zone_len,
                    sequence_geometry_cache=sequence_geometry_cache,
                )
            else:
                validator = AdaptiveTrajectoryValidator3D(
                    state,
                    session.panel_build,
                    punch,
                    die,
                    config=config,
                    desired_midpoint_xm=desired_midpoint_xm,
                    reverse_axis=bool(reverse_axis),
                    sequence_geometry_cache=sequence_geometry_cache,
                )
            report = validator.validate_bend_trajectory(active_id, prior)
        finally:
            if prev and App.getDocument(prev) is not None:
                App.setActiveDocument(prev)
    except Exception as exc:
        exc_msg = str(exc)
        if "VIRTUAL_TOOL_CONSTRUCTION_FAILED" in exc_msg:
            return _unverified(
                exc_msg,
                native_status="VIRTUAL_TOOL_CONSTRUCTION_FAILED",
                tool_length_info=tool_len_info,
            )
        return _unverified("d634_validation_failed:" + exc_msg, tool_length_info=tool_len_info)
    finally:
        if state.angles != original_angles or state.transforms != original_transforms:
            # Never attempt an unverified automatic repair here. FoldState
            # restoration failure is a real blocker; a qualified status is
            # forbidden and the caller must reset before any further play.
            raise RuntimeError("D634_FOLDSTATE_RESTORATION_FAILED")

    native = report.evidence_status.value
    # Extract representative end_zone_analysis from trajectory states if any
    peak_ez_analysis = None
    ez_states = getattr(report, "end_zone_collision_states", None) or []
    if ez_states:
        peak_st = max(
            ez_states,
            key=lambda st: float(getattr(getattr(st, "punch_end_zone_analysis", None), "total_overlap_volume_mm3", 0.0)),
        )
        peak_ez_analysis = getattr(peak_st, "punch_end_zone_analysis", None)
    elif report.first_collision_state is not None:
        peak_ez_analysis = getattr(report.first_collision_state, "punch_end_zone_analysis", None)

    # Surface phase-level evidence (including exact unresolved intervals),
    # not just the first few aggregate messages.
    phase_details = []
    for phase in report.phase_results:
        status = getattr(phase.evidence_status, "value", str(phase.evidence_status))
        pieces = ["{}={}".format(phase.phase_name, status)]
        if phase.unresolved_intervals:
            pieces.append("unresolved={}".format(len(phase.unresolved_intervals)))
            pieces.append("first_interval={}".format(phase.unresolved_intervals[0]))
        if getattr(phase, "uninspected_intervals", None):
            pieces.append("uninspected={}".format(len(phase.uninspected_intervals)))
            pieces.append("first_uninspected={}".format(phase.uninspected_intervals[0]))
        if phase.discontinuities:
            pieces.append("discontinuity={}".format(phase.discontinuities[0]))
        if phase.diagnostics:
            pieces.append("reason={}".format(phase.diagnostics[0]))
        pieces.append("samples={}".format(len(phase.states)))
        pieces.append("solid_rebuilds={}".format(phase.solid_reconstructions_count))
        pieces.append("3d_collision_queries={}".format(phase.collision_queries_count))
        pieces.append("elapsed_s={:.2f}".format(phase.elapsed_ms / 1000.0))
        p_eval_s = getattr(phase, "total_punch_eval_ms", 0.0) / 1000.0
        d_eval_s = getattr(phase, "total_die_eval_ms", 0.0) / 1000.0
        pieces.append("punch_eval_s={:.2f}".format(p_eval_s))
        pieces.append("die_eval_s={:.2f}".format(d_eval_s))
        pieces.append("die_hits={}".format(getattr(phase, "die_cache_hits", 0)))
        pieces.append("die_misses={}".format(getattr(phase, "die_cache_misses", 0)))
        pieces.append("punch_overlap_mm3={:.6f}".format(phase.max_punch_overlap_volume_mm3))
        pieces.append("die_overlap_mm3={:.6f}".format(phase.max_die_overlap_volume_mm3))
        phase_details.append(",".join(pieces))
    phase_evidence = "; ".join(phase_details)
    if report.evidence_status is TrajectoryEvidenceStatus.DISCRETE_SAMPLES_REJECTED:
        return CurrentPosePhysicalReport(
            PhysicalEvidence.COLLISION if is_blocking_collision(report.first_collision_state)
            else PhysicalEvidence.UNVERIFIED,
            "NOT_APPLICABLE", native,
            "native_d634_rejected:" + phase_evidence,
            ("3D_PUNCH_DIE_SAMPLED_BEND", "3D_TOOL_LENGTH"),
            raw_report=report,
            tool_length_info=tool_len_info,
            end_zone_analysis=peak_ez_analysis,
        )
    if (
        report.evidence_status is TrajectoryEvidenceStatus.SAMPLED_INTERVAL_CONDITIONAL_END_ZONE
        and getattr(report, "is_conditional", False)
        and report.fold_state_restored
    ):
        return CurrentPosePhysicalReport(
            PhysicalEvidence.CONDITIONAL,
            "NOT_APPLICABLE",
            native,
            "d634_conditional_end_zone:"
            + "samples=" + str(report.total_states_evaluated)
            + ";max_end_zone_overlap_mm3={:.6f}".format(float(getattr(report, "max_end_zone_overlap_volume_mm3", 0.0)))
            + ";" + phase_evidence,
            ("3D_PUNCH_DIE_SAMPLED_BEND", "3D_TOOL_LENGTH"),
            raw_report=report,
            tool_length_info=tool_len_info,
            end_zone_analysis=peak_ez_analysis,
            is_conditional=True,
        )
    if (report.evidence_status is TrajectoryEvidenceStatus.SAMPLED_INTERVAL_CONVERGED
            and report.is_qualified and report.fold_state_restored):
        return CurrentPosePhysicalReport(
            PhysicalEvidence.SAMPLED_3D_CLEAR_NOT_CONTINUOUS,
            "NOT_APPLICABLE", native,
            "d634_samples=" + str(report.total_states_evaluated)
            + "; continuous=" + report.continuous_certification_status.value
            + "; transfer_backgauge_clamps_frame_unverified",
            ("3D_PUNCH_DIE_SAMPLED_BEND", "3D_TOOL_LENGTH"),
            raw_report=report,
            tool_length_info=tool_len_info,
            end_zone_analysis=peak_ez_analysis,
        )
    return CurrentPosePhysicalReport(
        PhysicalEvidence.UNVERIFIED, "NOT_APPLICABLE", native,
        "d634_incomplete:" + phase_evidence,
        ("3D_PUNCH_DIE_SAMPLED_BEND",),
        raw_report=report,
        tool_length_info=tool_len_info,
        end_zone_analysis=peak_ez_analysis,
    )
