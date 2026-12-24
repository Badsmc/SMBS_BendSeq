"""Sampled planar replay for imported/manual bend orders; not a sequence search.

Retains the shared Stage A/B gate and planning dimensions used by replay.
A planar result is never clearance certification.
"""
from __future__ import annotations

from dataclasses import replace
from math import isfinite
from typing import Any, Optional, Sequence

from .contact_oracle_2d import ContactStatus
from .backgauge_2d import BackgaugeModel2D
from .operation_cost import (
    WorkpieceMachineSetup,
)
from .preliminary_screening import (
    PreliminaryScreeningReport, ScreeningDecision,
    screen_candidate_stage_a, screen_candidate_stage_b,
)


def _classify_step(report: PreliminaryScreeningReport) -> str:
    """Interpret Stage B as planar evidence, not as its 3D-search decision."""
    if report.stage == "STAGE_B_RETRACT_WARNING":
        return "2D_RETRACT_WARNING_NOT_3D_VALIDATED"
    if report.stage == "STAGE_B_LOADING_ROUTE_UNVERIFIED":
        return "UNVERIFIED_2D"
    if report.stage == "STAGE_B_SECTION_REQUIRES_3D":
        return "2D_INTERFERENCE"
    if report.decision is ScreeningDecision.PROVEN_BLOCKING:
        return "INVALID_INPUT"
    statuses = tuple(report.contact_statuses)
    expected_phases = ("APPROACH", "BENDING", "BOTTOM", "RETRACT")
    if (not statuses or any(p not in report.sampled_phases for p in expected_phases)
            or any(s not in (ContactStatus.CLEAR.value, ContactStatus.TOUCH.value) for s in statuses)
            or report.stage != "STAGE_B_PREVIEW"):
        return "UNVERIFIED_2D"
    if report.station_reports:
        previews = tuple(
            item.get("preview", {}).get("status", "UNVERIFIED")
            for item in report.station_reports
        )
        if any(s == "2D_INTERFERENCE_REQUIRES_3D" for s in previews):
            return "2D_INTERFERENCE"
        if any(s != "SAMPLED_SECTIONS_CLEAR_OR_TOUCH_3D_REQUIRED" for s in previews):
            return "UNVERIFIED_2D"
    return "SAMPLED_2D_CLEAR_OR_TOUCH"



def validate_partial_planar_prefix(
    session: Any,
    tooling: Any,
    sequence: Sequence[str],
    *,
    match_active_bend_length: bool = True,
    tolerance_mm: float = 0.02,
    allow_retract_warning: bool = False,
    backgauge_model: Optional[BackgaugeModel2D] = None,
    backgauge_variant_indices: Optional[Sequence[int]] = None,
    loading_orientation_variants: Optional[Sequence[str]] = None,
) -> tuple[bool, str]:
    """Full-density sampled 2D gate before displaying an exploratory prefix.

    This method cannot certify a continuous motion or 3D collision safety.
    Any interference, missing geometry or setup exception fails closed.
    Restores FoldState even if a preview probe raises an exception.
    """
    state = session.fold_state
    originals = (dict(state.angles), dict(state.transforms))
    completed: set[str] = set()
    conditional_warnings: list[str] = []
    try:
        cad_checker = None
        if (backgauge_model is not None
                and backgauge_model.cad_geometry_enabled):
            from .backgauge_cad_3d import BackgaugeCAD3D
            cad_checker = BackgaugeCAD3D(
                station_xm_mm=backgauge_model.cad_station_xm_mm,
                second_station_xm_mm=backgauge_model.cad_second_station_xm_mm,
            )
        if (not sequence or len(set(sequence)) != len(sequence)
                or any(b not in state.bends for b in sequence)):
            return False, "invalid_partial_bend_order"
        if backgauge_variant_indices is not None:
            if (len(backgauge_variant_indices) != len(sequence)
                    or any(not isinstance(i, int) or isinstance(i, bool)
                           or i < 0 for i in backgauge_variant_indices)):
                return False, "invalid_backgauge_variant_indices"
            if (any(i > 0 for i in backgauge_variant_indices)
                    and (cad_checker is None or backgauge_model is None)):
                return False, "cad_backgauge_variants_require_real_cad"
        if loading_orientation_variants is not None:
            if (len(loading_orientation_variants) != len(sequence)
                    or any(
                        value not in ("NORMAL", "REVERSE_MACHINE_Z_180")
                        and not value.startswith(
                            ("NORMAL_GAUGE_ALTERNATIVE_",
                             "REVERSE_MACHINE_Z_180_GAUGE_ALTERNATIVE_")
                        )
                        for value in loading_orientation_variants
                    )):
                return False, "invalid_loading_orientation_variants"
            if (any(value.startswith("REVERSE_MACHINE_Z_180")
                    for value in loading_orientation_variants)
                    and backgauge_model is not None and cad_checker is None):
                return False, "reversed_loading_requires_cad_backgauge"
        for step_index, bid in enumerate(sequence):
            reverse = bool(
                loading_orientation_variants is not None
                and loading_orientation_variants[step_index].startswith(
                    "REVERSE_MACHINE_Z_180"
                )
            )
            state.reset_all()
            for prior in sequence:
                if prior in completed:
                    state.set_angle(prior, float(state.bends[prior].angle_deg))
            gauge_polygon = None
            cad_contact_s = cad_contact_z = None
            cad_contact_data = None
            if backgauge_model is not None:
                if cad_checker is not None:
                    _point, cad_contact_s, _source, cad_contact_data = (
                        cad_checker.resolve_contact_for_bend(
                            state, session.panel_vertices_xy, bid,
                            backgauge_model, tolerance_mm=tolerance_mm,
                            reverse_axis=reverse,
                        )
                    )
                    cad_contact_z = cad_contact_data["contact_z_mm"]
                    variant_index = (
                        backgauge_variant_indices[step_index]
                        if backgauge_variant_indices is not None else 0
                    )
                    if variant_index:
                        variants = cad_contact_data.get("alternative_contacts", ())
                        if variant_index > len(variants):
                            return False, (
                                "backgauge_variant_no_longer_available:"
                                + bid + ":" + str(variant_index)
                            )
                        alt = variants[variant_index - 1]
                        cad_contact_s = float(alt["contact_s_mm"])
                        cad_contact_z = float(alt["contact_z_mm"])
                        from .backgauge_2d import BackgaugePosition2D
                        _point = BackgaugePosition2D(
                            cad_contact_s + backgauge_model.width_s_mm / 2,
                            cad_contact_z,
                        )
                        cad_contact_data = {
                            **cad_contact_data, **alt,
                            "candidate_variant_index": variant_index,
                            "note": "CAD_GAUGE_VARIANT_REPLAY_" + str(variant_index),
                        }
                    backgauge_model.validate_z_travel(_point, bid)
                else:
                    point, _depth, _ = backgauge_model.resolve_for_state(
                        state, session.panel_vertices_xy, bid,
                    )
                    backgauge_model.validate_z_travel(point, bid)
                    gauge_polygon = backgauge_model.polygon_at(point)
            stage_a = screen_candidate_stage_a(
                state, bid, tooling,
                match_active_bend_length=match_active_bend_length,
            )
            if stage_a.decision is ScreeningDecision.PROVEN_BLOCKING:
                return False, bid + ":" + stage_a.reason
            stage_b = screen_candidate_stage_b(
                state, bid, tooling, session.panel_vertices_xy,
                match_active_bend_length=match_active_bend_length,
                fractions=tuple(i / 16 for i in range(17)),
                stroke_fractions=tuple(i / 8 for i in range(9)),
                tolerance_mm=tolerance_mm,
                allow_retract_warning=allow_retract_warning,
                backgauge_polygon_machine=gauge_polygon,
                backgauge_cad_checker=cad_checker,
                reverse_axis=reverse,
                backgauge_contact_s_mm=cad_contact_s,
                backgauge_contact_z_mm=cad_contact_z,
                backgauge_contact_metadata=cad_contact_data,
                backgauge_initial_feed_mm=(
                    backgauge_model.initial_feed_preview_mm
                    if cad_checker is not None and not completed else 0.0
                ),
            )
            evidence = _classify_step(stage_b)
            if evidence != "SAMPLED_2D_CLEAR_OR_TOUCH" and not (
                    allow_retract_warning
                    and evidence == "2D_RETRACT_WARNING_NOT_3D_VALIDATED"):
                return False, bid + ":" + stage_b.reason
            if evidence == "2D_RETRACT_WARNING_NOT_3D_VALIDATED":
                conditional_warnings.append(bid)
            completed.add(bid)
        if conditional_warnings:
            return True, (
                "CONDITIONAL_RETRACT_WARNING_NOT_3D_CERTIFIED:" +
                ",".join(conditional_warnings)
            )
        return True, "FULL_DENSITY_SAMPLED_2D_ONLY_NOT_3D_CERTIFIED"
    except Exception as exc:
        return False, "partial_replay_error:" + type(exc).__name__ + ":" + str(exc)
    finally:
        state.angles = originals[0]
        state.transforms = originals[1]



def _setup_with_scored_tool_lengths(
    setup: WorkpieceMachineSetup,
    tooling: Any,
    match_active_bend_length: bool,
) -> WorkpieceMachineSetup:
    """Get planning lengths from the SAME mode used by Stage A/B.

    Virtual axial stretching uses bend-line length as an explicitly planned
    tool length. Fixed tooling uses library profile length only. Do not read
    tooling.match_active_bend_length here: it may differ from the per-search
    override passed to the collision stages.
    """
    punch_profile = getattr(tooling, "punch", None)
    die_profile = getattr(tooling, "die", None)

    def planned_length(profile: Any) -> tuple[Optional[float], str]:
        if profile is None:
            return None, "NOT_SPECIFIED"
        if match_active_bend_length:
            return float(setup.bend_length_mm), "VIRTUAL_MATCH_BEND"
        length = getattr(profile, "length_mm", None)
        if (isinstance(length, (int, float)) and not isinstance(length, bool)
                and isfinite(length) and length > 0):
            return float(length), "FIXED_PROFILE"
        return None, "NOT_SPECIFIED"

    punch_len, punch_source = planned_length(punch_profile)
    die_len, die_source = planned_length(die_profile)
    return replace(
        setup,
        punch_length_mm=punch_len,
        die_length_mm=die_len,
        punch_length_source=punch_source,
        die_length_source=die_source,
    )
