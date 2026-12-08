"""Build independent per-operation candidates from the existing tool library planner.

Each AUTO operation is planned against its own bend length and flange data.
MANUAL assignments are deliberately omitted: the optimizer pins those rows.
The returned payload retains the exact segment plan for the selected pair.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .auto_tool_selection import BendRequirement, shortlist
from .operation_tooling_optimizer import OperationToolCandidate


@dataclass(frozen=True)
class OperationCandidateInventory:
    candidates_by_operation: dict
    results_by_operation: dict
    complete: bool
    rejected_operations: tuple[str, ...]


def build_operation_candidate_inventory(
    catalog,
    operations,
    requirements_by_bend,
    assignment_book,
    clamps,
    *,
    technology_inputs=None,
    ignore_segments=False,
    continuous_lengths=None,
    continuous_length_mode="PHYSICAL",
    punch_orientation_defaults=None,
    max_candidates_per_operation=8,
    max_pairs_per_operation=250,
    budget_s_per_operation=3.0,
    cancelled=lambda: False,
    trace=lambda *args, **kwargs: None,
):
    """Plan a separate punch/die shortlist for each AUTO operation.

    This is an inventory stage only. Candidate compatibility, sequence
    feasibility and collision evidence still require the full-sequence review.
    """
    operations = tuple(operations)
    if not operations:
        raise ValueError("At least one operation is required")
    if max_candidates_per_operation < 1 or max_pairs_per_operation < 1:
        raise ValueError("Candidate limits must be positive")

    candidates_by_operation = {}
    results_by_operation = {}
    rejected_operations = []
    complete = True
    continuous_lengths = continuous_lengths or {}

    for operation in operations:
        if cancelled():
            complete = False
            break
        assignment = assignment_book.get(operation.operation_id)
        if assignment is None or assignment.bend_id != operation.bend_id:
            raise ValueError(
                f"{operation.operation_id}: missing or mismatched tooling assignment"
            )
        if assignment.is_manual:
            # The optimizer uses the operator's pinned pair and ignores this map.
            continue

        bend = requirements_by_bend.get(operation.bend_id)
        if bend is None:
            raise ValueError(f"{operation.operation_id}: bend geometry is unavailable")
        requirement = BendRequirement(
            bend_id=operation.bend_id,
            length_mm=float(bend.length_mm),
            flange_mm=bend.flange_mm,
            thickness_mm=bend.thickness_mm,
            angle_deg=(None if operation.kind != "SINGLE" else bend.angle_deg),
        )
        result = shortlist(
            catalog,
            (requirement,),
            clamps,
            required_span_mm=requirement.length_mm,
            max_results=max_candidates_per_operation,
            max_pairs=max_pairs_per_operation,
            budget_s=budget_s_per_operation,
            cancelled=cancelled,
            trace=lambda event, **data: trace(
                event, operation_id=operation.operation_id, **data
            ),
            technology_inputs=technology_inputs,
            ignore_segments=ignore_segments,
            continuous_lengths=continuous_lengths,
            continuous_length_mode=continuous_length_mode,
        )
        results_by_operation[operation.operation_id] = result
        rows = []
        for rank, candidate in enumerate(result.candidates):
            # Preserve the exact pair-specific segment layout and the length
            # mode under which its geometry was planned.
            plan = dict(candidate.plan)
            if ignore_segments:
                plan["continuous_length_mode"] = continuous_length_mode
            payload = replace(candidate, plan=plan)
            reversed_flag = candidate.punch_reversed
            if reversed_flag is None:
                defaults = punch_orientation_defaults or {}
                if candidate.punch_id not in defaults:
                    trace(
                        "OPERATION_CANDIDATE_REJECTED",
                        operation_id=operation.operation_id,
                        punch_tool_id=candidate.punch_id,
                        die_tool_id=candidate.die_id,
                        reason="LIBRARY_DEFAULT_PUNCH_ORIENTATION_UNAVAILABLE",
                    )
                    continue
                reversed_flag = defaults[candidate.punch_id]
            if type(reversed_flag) is not bool:
                raise ValueError(
                    f"{operation.operation_id}: invalid punch orientation for {candidate.punch_id}"
                )
            rows.append(OperationToolCandidate(
                operation_id=operation.operation_id,
                punch_tool_id=candidate.punch_id,
                die_tool_id=candidate.die_id,
                punch_reversed=reversed_flag,
                local_score=float(rank),
                payload=payload,
            ))
        candidates_by_operation[operation.operation_id] = tuple(rows)
        if not result.candidates:
            rejected_operations.append(operation.operation_id)
        complete = complete and result.complete
        trace(
            "OPERATION_INVENTORY_RESULT",
            operation_id=operation.operation_id,
            candidates=len(rows),
            examined=result.examined,
            complete=result.complete,
            rejected=result.rejected,
        )

    missing = [
        op.operation_id for op in operations
        if not (assignment_book.get(op.operation_id).is_manual)
        and op.operation_id not in candidates_by_operation
    ]
    rejected_operations.extend(missing)
    if missing:
        complete = False
    return OperationCandidateInventory(
        candidates_by_operation=candidates_by_operation,
        results_by_operation=results_by_operation,
        complete=complete,
        rejected_operations=tuple(dict.fromkeys(rejected_operations)),
    )
