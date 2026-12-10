"""Bounded, advisory 2D checking of a FAST shortlist.

Run ONLY after the one-second combinatorial FAST search. Reuse the existing
Stage A / Stage B machine-section checks, not native OCC or Qt. A 2D
interference is evidence for ranking, never proof that a bend is impossible.

The checker temporarily changes FoldState angles and restores them in finally.
It works on SINGLE operations only; staged PREBEND/FINISH need a distinct
partial-angle trajectory and are left explicitly UNVERIFIED.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from time import perf_counter
from typing import Callable, Mapping, Sequence

from .fast_bfm_beam_search import FastCandidate
from .staged_bends import BendOperation


@dataclass(frozen=True)
class ShortlistCandidateCheck:
    operation_ids: tuple[str, ...]
    status: str
    sampled_steps: int = 0
    cached_steps: int = 0
    first_issue: str = ""
    elapsed_seconds: float = 0.0
    # Exact staged-state mask in the initial FAST operation ordering.
    # The mask is meaningful only with that same operations tuple.
    failed_transition: tuple[int, str, bool] | None = None
    # Number of consecutive operations whose sampled tool-section verdict
    # was CLEAR/TOUCH; never a count of physically 3D-certified bends.
    clear_prefix_steps: int = 0
    score_breakdown: tuple[tuple[str, float], ...] = ()

    def to_dict(self) -> dict:
        return {
            "operation_ids": list(self.operation_ids),
            "status": self.status,
            "sampled_steps": self.sampled_steps,
            "cached_steps": self.cached_steps,
            "clear_prefix_steps": self.clear_prefix_steps,
            "score_breakdown": dict(self.score_breakdown),
            "first_issue": self.first_issue,
            "failed_transition": (
                {"completed_mask": self.failed_transition[0],
                 "operation_id": self.failed_transition[1],
                 "reverse_axis": self.failed_transition[2]}
                if self.failed_transition is not None else None
            ),
            "elapsed_seconds": round(self.elapsed_seconds, 5),
            "evidence": "ADVISORY_SAMPLED_2D_NOT_3D_VERIFIED",
        }


@dataclass(frozen=True)
class ShortlistScreenReport:
    checks: tuple[ShortlistCandidateCheck, ...]
    ranked_indices: tuple[int, ...]
    elapsed_seconds: float
    budget_seconds: float
    actual_probes: int
    cache_hits: int
    status: str

    def to_dict(self) -> dict:
        return {
            "checks": [entry.to_dict() for entry in self.checks],
            "ranked_indices": list(self.ranked_indices),
            "elapsed_seconds": round(self.elapsed_seconds, 5),
            "budget_seconds": self.budget_seconds,
            "actual_probes": self.actual_probes,
            "cache_hits": self.cache_hits,
            "status": self.status,
            "disclaimer": (
                "2D samples are not continuous collision verification. "
                "Backgauge CAD, clamps, tool ends, press frame and 3D "
                "loading/retract remain UNVERIFIED."
            ),
        }


# A sampled 2D obstruction should rank below untested candidates but must
# never be erased. This avoids false hard rejections from central slices.
_RANK = {
    "SAMPLED_2D_TOOLS_GAUGE_CLEAR": 0,
    "SAMPLED_2D_TOOLS_ONLY": 1,
    "NEEDS_3D_REVIEW": 2,
    "PARTIAL_UNVERIFIED": 3,
    "STAGED_UNSUPPORTED": 4,
    "NO_TOOLING": 4,
    "BUDGET_EXCEEDED": 4,
    "NOT_CHECKED": 4,
    "POTENTIAL_2D_INTERFERENCE": 4,
    "STATIC_TOOLING_BLOCK": 5,
}


def _probe_existing_stage_b(
    state,
    op: BendOperation,
    reverse_axis: bool,
    tooling,
    outlines: Mapping,
    deadline: float,
    *,
    backgauge_model=None,
) -> tuple[str, str]:
    """One candidate transition in its *actual already folded* state.

    Stage B checks tool cross-sections at sampled approach, bending,
    bottom and retract phases. It restores tooling and FoldState itself.
    The optional simple 2D gauge is a preview, NOT an OCC stop contact.
    """
    from .preliminary_screening import (
        ScreeningDecision, screen_candidate_stage_a, screen_candidate_stage_b,
    )

    if perf_counter() >= deadline:
        return ("BUDGET_EXCEEDED", "before_stage_a")
    if tooling is None or getattr(tooling, "punch", None) is None or getattr(tooling, "die", None) is None:
        return ("NO_TOOLING", "selected_punch_die_missing")
    match = bool(getattr(tooling, "match_active_bend_length", False))
    stage_a = screen_candidate_stage_a(
        state, op.bend_id, tooling, match_active_bend_length=match,
    )
    if stage_a.decision is ScreeningDecision.PROVEN_BLOCKING:
        return ("STATIC_TOOLING_BLOCK", str(stage_a.reason))
    if stage_a.decision is ScreeningDecision.UNVERIFIED_NEEDS_3D:
        return ("PARTIAL_UNVERIFIED", "stage_a:" + str(stage_a.reason))
    if perf_counter() >= deadline:
        return ("BUDGET_EXCEEDED", "after_stage_a")

    # Synthetic 2D rear-gauge contact is only used when CAD gauge mode is
    # disabled. In CAD mode never invent a substitute physical contact.
    gauge_polygon = None
    if backgauge_model is not None and not bool(getattr(backgauge_model, "cad_geometry_enabled", False)):
        try:
            target, _depth, _source = backgauge_model.resolve_for_state(
                state, outlines, op.bend_id, desired_midpoint_xm=0.0,
            )
            backgauge_model.validate_z_travel(target, op.bend_id)
            gauge_polygon = backgauge_model.polygon_at(target)
        except (ValueError, TypeError, AttributeError, KeyError) as exc:
            # A failed gauge approximation is not a 3D blocker. Continue
            # checking the actual punch/die geometry independently.
            gauge_polygon = None
    if perf_counter() >= deadline:
        return ("BUDGET_EXCEEDED", "before_stage_b")
    report = screen_candidate_stage_b(
        state, op.bend_id, tooling, dict(outlines),
        match_active_bend_length=match,
        reverse_axis=bool(reverse_axis),
        allow_end_zone_collision=bool(
            getattr(tooling, "allow_end_zone_collision", False)
        ),
        end_zone_length_mm=float(
            getattr(tooling, "end_zone_length_mm", 0.0) or 0.0
        ),
        tolerance_mm=0.1,
        fractions=(0.0, 0.5, 1.0),
        stroke_fractions=(0.0, 1.0),
        enforce_rear_frame=True,
        backgauge_polygon_machine=gauge_polygon,
        deadline_monotonic=deadline,
    )
    if report.stage == "STAGE_B_SECTION_REQUIRES_3D":
        # Preserve which real tool and sheet component collided, and in
        # which phase. The FAST collision gate may reject only *gross*
        # PUNCH/DIE material penetrations, never ambiguous 2D contacts.
        collisions = [
            row for row in getattr(report, "diagnostic_findings", ())
            if len(row) >= 5 and row[3] == "INTERFERENCE"
        ]
        # Prefer an obstruction caused by an OTHER (already formed)
        # panel. Current tool contact on the active bending zone or
        # active flange can be required for the forming operation.
        # Names may be P09 or panel:P09, depending on the section source.
        hit = next((
            row for row in collisions
            if row[2].startswith("panel:")
            or (row[2].startswith("P")
                and row[2][1:].isdigit())
            or row[2].startswith("other_zone:")
        ), collisions[0] if collisions else None)
        diagnostics = [
            {
                "phase": row[0], "tool": row[1], "component": row[2],
                "status": row[3], "reason": row[4],
            }
            for row in getattr(report, "diagnostic_findings", ())[:12]
            if len(row) >= 5
        ]
        context = (
            "diagnostics=" + repr(diagnostics)
            + ";sampled_phases=" + repr(tuple(report.sampled_phases))
            + ";contact_statuses=" + repr(tuple(report.contact_statuses))
            + ";timing_ms=" + repr(dict(report.timing_ms))
            + ";machine_pose=" + repr(tuple(report.pose_diagnostics))
        )
        if hit is not None:
            phase, tool, component, _status, reason = hit[:5]
            tool_note = "tool={};phase={};component={};contact={}".format(
                tool, phase, component, reason,
            )
            return ("NEEDS_3D_REVIEW",
                    tool_note + ";" + str(report.reason) + ";" + context)
        return ("NEEDS_3D_REVIEW", str(report.reason) + ";" + context)
    if report.stage == "STAGE_B_BUDGET":
        return ("BUDGET_EXCEEDED", str(report.reason))
    if report.stage != "STAGE_B_PREVIEW":
        return ("PARTIAL_UNVERIFIED", str(report.stage) + ":" + str(report.reason))
    phases = set(report.sampled_phases)
    statuses = tuple(report.contact_statuses)
    if (not {"APPROACH", "BENDING", "BOTTOM", "RETRACT"}.issubset(phases)
            or not statuses
            or any(status not in ("CLEAR", "TOUCH") for status in statuses)):
        return ("PARTIAL_UNVERIFIED", "incomplete_or_ambiguous_2d_samples")
    if gauge_polygon is None:
        return ("SAMPLED_2D_TOOLS_ONLY", "rear_gauge_not_cad_verified")
    return ("SAMPLED_2D_TOOLS_GAUGE_CLEAR", "synthetic_2d_gauge_only")


def screen_fast_shortlist(
    fold_state,
    operations: Sequence[BendOperation],
    candidates: Sequence[FastCandidate],
    panel_vertices_xy: Mapping,
    tooling,
    *,
    tooling_by_operation: Mapping[str, object] | None = None,
    backgauge_model=None,
    budget_seconds: float = 3.0,
    probe: Callable | None = None,
    transition_cache: dict | None = None,
    priority_candidate_indices: Sequence[int] | None = None,
    clock=perf_counter,
) -> ShortlistScreenReport:
    """Rerank only FAST's existing candidates using sampled 2D evidence.

    Returns each original candidate by index; no mutation of candidates,
    operation order or user orientation pins. This is a *cooperative* budget:
    an individual Stage B call cannot be forcibly interrupted, so timing
    overruns are reported instead of being concealed.
    """
    if (not isinstance(budget_seconds, (int, float))
            or isinstance(budget_seconds, bool)
            or not isfinite(budget_seconds) or not 0 < budget_seconds <= 30):
        raise ValueError("budget_seconds must be finite in (0, 30]")
    if not isinstance(panel_vertices_xy, Mapping):
        raise ValueError("panel outlines required")
    candidates = tuple(candidates)
    operations = tuple(operations)
    by_id = {op.operation_id: op for op in operations}
    positions_by_bend = {
        op.bend_id: index for index,op in enumerate(operations)
        if op.kind == "SINGLE"
    }
    if len(by_id) != len(operations):
        raise ValueError("operation IDs must be unique")
    if any(not isinstance(candidate, FastCandidate) for candidate in candidates):
        raise TypeError("Expected FAST candidates")
    operation_tooling = dict(tooling_by_operation or {})
    if operation_tooling and set(operation_tooling) != set(by_id):
        raise ValueError("tooling_by_operation must cover every operation exactly")
    if any(value is None for value in operation_tooling.values()):
        raise ValueError("tooling_by_operation contains missing tooling")
    start = clock()
    deadline = start + budget_seconds
    # Search feedback should verify newly generated candidates first,
    # rather than consume their budget replaying 25 earlier suspects.
    priority = tuple(priority_candidate_indices or ())
    if (len(set(priority)) != len(priority)
            or any(type(index) is not int or
                   not 0 <= index < len(candidates)
                   for index in priority)):
        raise ValueError("Invalid 2D candidate priority indices")
    visit_indices = priority + tuple(
        i for i in range(len(candidates)) if i not in priority
    )
    checks = [None] * len(candidates)
    # Shared ONLY within one dialog/geometry identity; an injected cache
    # avoids recomputing the original five paths during the side replay.
    memo = transition_cache if transition_cache is not None else {}
    probes = cache_hits = 0
    original_angles = dict(fold_state.angles)
    original_transforms = dict(fold_state.transforms)
    try:
        for candidate_index in visit_indices:
            candidate = candidates[candidate_index]
            c_start = clock()
            sampled = cached = 0
            status = "SAMPLED_2D_TOOLS_GAUGE_CLEAR"
            issue = ""
            first_blocker = None
            done_angles = {}
            any_tool_only = False
            if (len(candidate.operation_ids) != len(operations)
                    or set(candidate.operation_ids) != set(by_id)
                    or set(candidate.orientations()) != set(by_id)):
                status, issue = "PARTIAL_UNVERIFIED", "invalid_candidate_operation_set"
            elif any(by_id[oid].kind != "SINGLE" for oid in candidate.operation_ids):
                status, issue = "STAGED_UNSUPPORTED", "prebend_finish_requires_partial_angle_screen"
            elif not operation_tooling and (
                    tooling is None or getattr(tooling, "punch", None) is None
                    or getattr(tooling, "die", None) is None):
                status, issue = "NO_TOOLING", "select_punch_and_die_for_2d_screen"
            else:
                for oid in candidate.operation_ids:
                    op = by_id[oid]
                    reverse = candidate.orientations()[oid]
                    step_tooling = operation_tooling.get(oid, tooling)
                    if (step_tooling is None
                            or getattr(step_tooling, "punch", None) is None
                            or getattr(step_tooling, "die", None) is None):
                        status, issue = "NO_TOOLING", oid + ":assigned_punch_die_missing"
                        break
                    tool_identity = (
                        getattr(getattr(step_tooling, "punch", None), "tool_id", None),
                        getattr(getattr(step_tooling, "die", None), "tool_id", None),
                        bool(getattr(getattr(step_tooling, "punch", None), "punch_reversed", False)),
                        repr(getattr(step_tooling, "tool_assembly", None)),
                        bool(getattr(step_tooling, "match_active_bend_length", False)),
                    )
                    cache_key = (
                        tuple(sorted(done_angles.items())), oid, op.bend_id,
                        float(op.target_angle_deg), reverse, tool_identity,
                    )
                    if cache_key in memo:
                        step_status, step_reason = memo[cache_key]
                        cached += 1
                        cache_hits += 1
                    else:
                        # After the cooperative deadline, cached decisions
                        # can still reconstruct a known 2D verdict without
                        # doing geometry. Missing transitions must not run.
                        if clock() >= deadline:
                            status, issue = (
                                "BUDGET_EXCEEDED",
                                "shortlist_budget_exhausted",
                            )
                            break
                        fold_state.reset_all()
                        for bend_id, angle in done_angles.items():
                            fold_state.set_angle(bend_id, angle)
                        try:
                            if probe is None:
                                step_status, step_reason = _probe_existing_stage_b(
                                    fold_state, op, reverse, step_tooling, panel_vertices_xy,
                                    deadline, backgauge_model=backgauge_model,
                                )
                            else:
                                step_status, step_reason = probe(
                                    fold_state, op, reverse, step_tooling,
                                    panel_vertices_xy, deadline,
                                )
                        except Exception as exc:
                            step_status = "PARTIAL_UNVERIFIED"
                            step_reason = "2d_probe_error:" + type(exc).__name__ + ":" + str(exc)
                        # Budget and setup failures are not repeatable
                        # geometric evidence. In particular, a later 2D pass
                        # must retry a transition that previously ran out of
                        # time instead of inheriting BUDGET_EXCEEDED.
                        if step_status in (
                                "SAMPLED_2D_TOOLS_GAUGE_CLEAR",
                                "SAMPLED_2D_TOOLS_ONLY",
                                "POTENTIAL_2D_INTERFERENCE",
                                "NEEDS_3D_REVIEW",
                                "STATIC_TOOLING_BLOCK"):
                            memo[cache_key] = (step_status, step_reason)
                        sampled += 1
                        probes += 1
                    if step_status == "SAMPLED_2D_TOOLS_ONLY":
                        any_tool_only = True
                    elif step_status != "SAMPLED_2D_TOOLS_GAUGE_CLEAR":
                        status, issue = (
                            step_status,
                            oid + ":reverse_axis=" + str(bool(reverse)) + ":" + step_reason,
                        )
                        if step_status in (
                                "POTENTIAL_2D_INTERFERENCE",
                                "NEEDS_3D_REVIEW",
                                "STATIC_TOOLING_BLOCK"):
                            completed_mask = sum(
                                1 << positions_by_bend[prior]
                                for prior in done_angles
                            )
                            first_blocker = (completed_mask, oid, reverse)
                        break
                    done_angles[op.bend_id] = float(op.target_angle_deg)
                else:
                    if any_tool_only:
                        status = "SAMPLED_2D_TOOLS_ONLY"
            score_fields = (
                "estimated_cost", "proximity_risk", "ergonomic_penalty",
                "nested_fold_penalty", "axis_penalty", "feedback_penalty",
                "proxy_tool_penalty", "gauge_penalty",
            )
            score_breakdown = tuple(
                (name, float(getattr(candidate, name, 0.0)))
                for name in score_fields
            )
            checks[candidate_index] = ShortlistCandidateCheck(
                tuple(candidate.operation_ids), status, sampled, cached,
                issue, clock() - c_start, first_blocker,
                len(done_angles), score_breakdown,
            )
    finally:
        fold_state.angles.clear()
        fold_state.angles.update(original_angles)
        fold_state.transforms.clear()
        fold_state.transforms.update(original_transforms)
    # Status is the strongest distinction. Among equally obstructed 2D
    # candidates, prefer a longer sampled-clear prefix before comparing
    # heuristic cost. This prevents a cheap plan failing on bend #1 from
    # being shown ahead of a plan that reached bend #6. A sampled-clear
    # prefix is still NOT independent 3D certification.
    ranked = tuple(sorted(
        range(len(candidates)),
        key=lambda i: (
            _RANK.get(checks[i].status, 3),
            -checks[i].clear_prefix_steps,
            candidates[i].estimated_cost,
            i,
        ),
    ))
    elapsed = clock() - start
    return ShortlistScreenReport(
        tuple(checks), ranked, elapsed, budget_seconds, probes, cache_hits,
        "BUDGET_EXCEEDED" if elapsed >= budget_seconds else "FINISHED_UNVERIFIED_3D",
    )
