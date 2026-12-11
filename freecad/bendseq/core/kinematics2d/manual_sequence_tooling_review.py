"""Per-operation tooling optimization for an operator-assigned bend order.

This path evaluates tooling maps against one immutable operation order. It does
not call the FAST beam search and cannot propose, rank, or apply another bend
sequence. The native Mesh check remains the final collision gate.
"""
from dataclasses import replace
from types import SimpleNamespace

from .fast_bfm_beam_search import FastCandidate
from .fast_shortlist_screening import screen_fast_shortlist
from .panel_kinematics import FoldState
from .operation_tooling_optimizer import optimize_operation_tooling
from .bend_tool_assignments import ToolAssignmentStatus
from .operation_tooling_cycle import (
    build_candidate_tooling_map,
    build_operation_cross_sections,
    operation_tooling_identity,
)
from .auto_tool_fast_review import (
    OperationToolingOptimizationReview,
    PairFastReview,
    SAMPLED_CLEAR,
    NEEDS_3D_REVIEW,
)


def optimize_manual_sequence_tooling(
    fold_state,
    operations,
    outlines,
    base_tooling,
    assignment_book,
    profiles,
    candidates_by_operation,
    *,
    pinned,
    weights,
    backgauge_model,
    clearance_mm,
    fast_s=0.0,
    screen_s=5.0,
    max_results=10,
    beam_width=128,
    budget_s=90.0,
    tool_change_weight=1.0,
    flip_weight=0.25,
    seed_candidates=(),
    orientation_by_operation=None,
    cancelled=lambda: False,
    trace=lambda *args, **kwargs: None,
):
    """Choose per-operation tools while preserving the exact assigned order."""
    operations = tuple(operations)
    if not operations:
        raise ValueError("The manually assigned sequence is empty")
    operation_ids = tuple(operation.operation_id for operation in operations)
    if len(set(operation_ids)) != len(operation_ids):
        raise ValueError("The manually assigned sequence contains duplicate operations")

    # Keep only explicit operator orientation choices. Unpinned operations use
    # the neutral orientation; no sequence or orientation search is performed.
    orientation_by_operation = dict(orientation_by_operation or {})
    orientations = tuple(sorted(
        (operation_id, bool(orientation_by_operation.get(
            operation_id, pinned.get(operation_id, False)
        )))
        for operation_id in operation_ids
    ))
    fixed_candidate = FastCandidate(
        operation_ids=operation_ids,
        orientation_by_operation=orientations,
        estimated_cost=0.0,
        proximity_risk=0.0,
        evidence="OPERATOR_ASSIGNED_ORDER_FIXED",
    )
    sections, zones = build_operation_cross_sections(
        fold_state, operations, outlines,
    )
    review_count = 0

    def review(candidate_map):
        nonlocal review_count
        if cancelled():
            return "NOT_CHECKED", None
        tooling_by_operation = build_candidate_tooling_map(
            operations,
            candidate_map,
            assignment_book,
            base_tooling,
            profiles,
            cross_sections_by_operation=sections,
            clearance_mm=clearance_mm,
            bend_zones_by_operation=zones,
        )
        state = FoldState(fold_state.graph, fold_state.fixed_panel)
        report = screen_fast_shortlist(
            state,
            operations,
            (fixed_candidate,),
            outlines,
            base_tooling,
            tooling_by_operation=tooling_by_operation,
            backgauge_model=backgauge_model,
            budget_seconds=max(0.1, min(30.0, float(screen_s))),
        )
        check = report.checks[0]
        status = str(check.status).upper()
        # Staged operations are intentionally not 2D-certified here. They may
        # proceed only as explicitly unverified candidates to the native Mesh
        # gate, which must check the same unchanged operation sequence.
        plan_status = "NEEDS_3D_REVIEW" if status == "STAGED_UNSUPPORTED" else status
        review_count += 1
        trace(
            "MANUAL_ORDER_TOOLING_REVIEW",
            review=review_count,
            status=plan_status,
            screen_status=status,
            operation_ids=list(operation_ids),
            assignments={key: value.pair_key for key, value in candidate_map.items()},
            screen=report.to_dict(),
        )
        pseudo_sequence_report = SimpleNamespace(candidates=(fixed_candidate,))
        return plan_status, PairFastReview(
            plan_status,
            fixed_candidate,
            fast_report=pseudo_sequence_report,
            screen_report=report,
        )

    search_result = optimize_operation_tooling(
        operations,
        assignment_book,
        candidates_by_operation,
        review=review,
        max_results=max_results,
        beam_width=beam_width,
        budget_s=budget_s,
        tool_change_weight=tool_change_weight,
        flip_weight=flip_weight,
        cancelled=cancelled,
        trace=trace,
    )

    identities_by_plan = []
    for plan in search_result.plans:
        identities = {}
        if (str(plan.status).upper() not in SAMPLED_CLEAR
                and str(plan.status).upper() not in NEEDS_3D_REVIEW
                and str(plan.status).upper() != "POTENTIAL_2D_INTERFERENCE"):
            identities_by_plan.append(identities)
            continue
        for candidate in plan.assignments:
            current = assignment_book.get(candidate.operation_id)
            if current.is_manual:
                resolved = current
            else:
                payload = getattr(candidate.payload, "plan", None)
                if not isinstance(payload, dict):
                    raise ValueError(
                        f"{candidate.operation_id}: reviewed tooling candidate has no segment plan"
                    )
                resolved = current.with_resolution(
                    candidate.punch_tool_id,
                    candidate.die_tool_id,
                    status=ToolAssignmentStatus.PENDING,
                    reason="Temporary manual-order tooling review; not yet applied.",
                    punch_reversed=candidate.punch_reversed,
                    segment_plan=payload,
                )
            identities[candidate.operation_id] = operation_tooling_identity(
                resolved, profiles,
            )
        identities_by_plan.append(identities)

    return OperationToolingOptimizationReview(
        search_result, sections, zones, tuple(identities_by_plan),
    )
