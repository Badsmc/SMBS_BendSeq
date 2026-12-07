"""Orchestrate FAST sequence candidates with local, per-operation recovery.

The FreeCAD adapter supplies existing FAST, tooling-library, staged-bend and
collision-review functions. Each branch owns independent assignment/stage
maps and must replay the complete sequence before ranking. Sampled 2D clear
evidence remains advisory and is never upgraded to 3D certification.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from math import isfinite
from typing import Any, Callable, Mapping, Sequence

TOOL_REPLACEMENT = "TOOL_REPLACEMENT"
PREBEND = "PREBEND"
CONDITIONAL_PUNCH = "CONDITIONAL_PUNCH"

_CLEAR_STATUSES = frozenset({
    "SAMPLED_2D_TOOLS_GAUGE_CLEAR", "SAMPLED_2D_TOOLS_ONLY",
    "SAMPLED_NO_COLLISION", "VERIFIED_CLEAR", "CLEAR",
})


@dataclass(frozen=True)
class BendToolAssignment:
    operation_id: str
    bend_id: str
    punch_id: str
    die_id: str
    station_id: str = ""
    recovery: str = "ORIGINAL"
    punch_variant: str = ""
    die_variant: str = ""

    def __post_init__(self):
        for name in ("operation_id", "bend_id", "punch_id", "die_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(name + " must be a non-empty string")
        if self.recovery not in ("ORIGINAL", TOOL_REPLACEMENT, PREBEND, CONDITIONAL_PUNCH):
            raise ValueError("Unsupported tooling recovery: " + str(self.recovery))

    def to_dict(self) -> dict[str, str]:
        return {
            "operation_id": self.operation_id, "bend_id": self.bend_id,
            "punch_id": self.punch_id, "die_id": self.die_id,
            "station_id": self.station_id, "recovery": self.recovery,
            "punch_variant": self.punch_variant, "die_variant": self.die_variant,
        }


@dataclass(frozen=True)
class SmartSequence:
    fast_candidate: Any
    assignments: tuple[tuple[str, BendToolAssignment], ...] = ()
    stages: tuple[tuple[str, str], ...] = ()
    validation: Mapping[str, Any] = field(default_factory=dict)
    weight: float = float("inf")
    weight_breakdown: Mapping[str, float] = field(default_factory=dict)
    evidence: str = "UNVERIFIED"

    @property
    def operation_ids(self) -> tuple[str, ...]:
        return tuple(self.fast_candidate.operation_ids)

    def assignment_map(self) -> dict[str, BendToolAssignment]:
        return dict(self.assignments)

    def stage_map(self) -> dict[str, str]:
        return dict(self.stages)

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation_ids": list(self.operation_ids),
            "orientations": dict(self.fast_candidate.orientations()),
            "assignments": {key: value.to_dict() for key, value in self.assignments},
            "stages": dict(self.stages), "weight": self.weight,
            "weight_breakdown": dict(self.weight_breakdown),
            "evidence": self.evidence, "validation": dict(self.validation),
        }


@dataclass(frozen=True)
class SmartSearchReport:
    candidates: tuple[SmartSequence, ...]
    examined_states: int
    duplicate_states: int
    recovery_attempts: int
    unresolved_states: int
    complete: bool
    stop_reason: str
    diagnostics: tuple[Mapping[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidates": [item.to_dict() for item in self.candidates],
            "examined_states": self.examined_states,
            "duplicate_states": self.duplicate_states,
            "recovery_attempts": self.recovery_attempts,
            "unresolved_states": self.unresolved_states,
            "complete": self.complete, "stop_reason": self.stop_reason,
            "diagnostics": [dict(row) for row in self.diagnostics],
            "evidence": "ADVISORY_REVIEW_ONLY_NOT_CONTINUOUS_3D_CERTIFICATION",
        }


def _mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if hasattr(value, "to_dict"):
        result = value.to_dict()
        if isinstance(result, Mapping):
            return result
    raise TypeError("Sequence evaluator must return a mapping or to_dict report")


def _collision_operation_ids(report: Mapping[str, Any]) -> tuple[str, ...]:
    rows = report.get("collisions", report.get("findings", ()))
    if not isinstance(rows, (tuple, list)):
        return ()
    result = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        operation_id = row.get("operation_id", row.get("operation"))
        if isinstance(operation_id, str) and operation_id and operation_id not in result:
            result.append(operation_id)
    return tuple(result)


def _is_complete_clear(report: Mapping[str, Any]) -> bool:
    status = str(report.get("status", report.get("outcome", ""))).upper()
    return (
        report.get("complete", report.get("completed_all", True)) is True
        and not report.get("pending", ())
        and not report.get("unresolved", ())
        and not report.get("conditional_findings", ())
        and not _collision_operation_ids(report)
        and status in _CLEAR_STATUSES
    )


def _state_key(candidate: Any, assignments: Mapping[str, BendToolAssignment],
               stages: Mapping[str, str]) -> tuple:
    return (
        tuple(candidate.operation_ids),
        tuple(sorted(candidate.orientations().items())),
        tuple(sorted((key, value.punch_id, value.die_id, value.station_id,
                      value.recovery, value.punch_variant, value.die_variant)
                     for key, value in assignments.items())),
        tuple(sorted(stages.items())),
    )


def _score_result(raw: Any) -> tuple[float, dict[str, float]]:
    if isinstance(raw, Mapping):
        breakdown = {str(key): float(value) for key, value in raw.items()}
        if any(not isfinite(value) or value < 0 for value in breakdown.values()):
            raise ValueError("Weight components must be finite and non-negative")
        total = sum(breakdown.values())
    else:
        total = float(raw)
        breakdown = {"total": total}
    if not isfinite(total) or total < 0:
        raise ValueError("Total weight must be finite and non-negative")
    return total, breakdown


def search_smart_sequences(
    sequence_candidates: Sequence[Any],
    *,
    evaluate: Callable[[Any, Mapping[str, BendToolAssignment], Mapping[str, str]], Any],
    tool_options: Callable[[str, BendToolAssignment | None], Sequence[BendToolAssignment]],
    try_prebend: Callable[[Any, str, Mapping[str, BendToolAssignment],
                           Mapping[str, str]], str | None],
    try_conditional_punch: Callable[[Any, str, Mapping[str, BendToolAssignment],
                                     Mapping[str, str]], BendToolAssignment | None],
    score: Callable[[Any, Mapping[str, BendToolAssignment], Mapping[str, str]], Any],
    initial_assignments: Mapping[str, BendToolAssignment] | None = None,
    max_results: int = 10,
    max_states: int = 500,
    cancelled: Callable[[], bool] = lambda: False,
    trace: Callable[..., None] = lambda *a, **k: None,
) -> SmartSearchReport:
    """Return up to ten distinct complete plans after local recovery.

    The first reported collision is repaired in this order: alternate library
    pair for that operation, staged pre-bend, then conditional end-relieved
    punch. Every child is replayed from the initial part state by evaluate().
    Empty, timed-out, conditional, partial or unknown reports never count as
    collision-free and never trigger speculative recovery.
    """
    if not 1 <= max_results <= 10 or max_states < 1:
        raise ValueError("max_results must be in [1, 10] and max_states positive")
    candidates = tuple(sequence_candidates)
    if not candidates:
        return SmartSearchReport((), 0, 0, 0, 0, True, "NO_SEQUENCE_CANDIDATES")
    seeds = dict(initial_assignments or {})
    queue = deque((candidate, dict(seeds), {}) for candidate in candidates)
    seen, accepted, diagnostics = set(), {}, []
    examined = duplicates = attempts = unresolved = 0
    complete, stop_reason = True, "SEARCH_EXHAUSTED"

    while queue and examined < max_states and len(accepted) < max_results:
        if cancelled():
            complete, stop_reason = False, "CANCELLED"
            break
        candidate, assignments, stages = queue.popleft()
        key = _state_key(candidate, assignments, stages)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        examined += 1
        try:
            report = _mapping(evaluate(candidate, dict(assignments), dict(stages)))
        except Exception as exc:
            unresolved += 1
            diagnostics.append({"state": examined, "outcome": "EVALUATION_ERROR",
                                "error": type(exc).__name__ + ": " + str(exc)})
            trace("SMART_SEQUENCE_EVALUATION_ERROR", state=examined, error=str(exc))
            continue

        collisions = _collision_operation_ids(report)
        status = str(report.get("status", report.get("outcome", "UNVERIFIED"))).upper()
        trace("SMART_SEQUENCE_REPLAY", state=examined, status=status,
              collisions=list(collisions), assignments={
                  key: value.to_dict() for key, value in assignments.items()},
              stages=dict(stages))

        if _is_complete_clear(report):
            try:
                weight, breakdown = _score_result(score(candidate, dict(assignments), dict(stages)))
            except Exception as exc:
                unresolved += 1
                diagnostics.append({"state": examined, "outcome": "WEIGHT_ERROR",
                                    "error": type(exc).__name__ + ": " + str(exc)})
                continue
            accepted[key] = SmartSequence(
                candidate, tuple(sorted(assignments.items())),
                tuple(sorted(stages.items())), dict(report), weight, breakdown, status,
            )
            trace("SMART_SEQUENCE_ACCEPTED", state=examined, weight=weight,
                  assignment_count=len(assignments), stages=dict(stages))
            continue

        if not collisions:
            unresolved += 1
            diagnostics.append({"state": examined, "outcome": "UNRESOLVED",
                                "status": status, "reason": report.get("reason", "")})
            continue

        operation_id = collisions[0]
        current = assignments.get(operation_id)
        try:
            alternatives = tuple(tool_options(operation_id, current) or ())
        except Exception as exc:
            alternatives = ()
            diagnostics.append({"state": examined, "operation_id": operation_id,
                                "outcome": "TOOL_OPTIONS_ERROR", "error": str(exc)})
        valid_alternatives = []
        for alternative in alternatives:
            if not isinstance(alternative, BendToolAssignment):
                continue
            if alternative.operation_id != operation_id:
                continue
            if current is not None and (
                alternative.punch_id, alternative.die_id, alternative.station_id
            ) == (current.punch_id, current.die_id, current.station_id):
                continue
            valid_alternatives.append(alternative)

        if valid_alternatives:
            # Exhaust compatible tool pairs for this bend before falling back
            # to a different process operation.
            for alternative in valid_alternatives:
                branch = dict(assignments)
                branch[operation_id] = BendToolAssignment(
                    alternative.operation_id, alternative.bend_id,
                    alternative.punch_id, alternative.die_id, alternative.station_id,
                    TOOL_REPLACEMENT, alternative.punch_variant, alternative.die_variant,
                )
                attempts += 1
                queue.append((candidate, branch, dict(stages)))
                trace("SMART_SEQUENCE_TOOL_RETRY_QUEUED", operation_id=operation_id,
                      punch=alternative.punch_id, die=alternative.die_id)
            continue

        # No remaining compatible library pair solved this bend: try PREBEND.
        if operation_id not in stages:
            try:
                stage = try_prebend(candidate, operation_id, dict(assignments), dict(stages))
            except Exception as exc:
                stage = None
                diagnostics.append({"state": examined, "operation_id": operation_id,
                                    "outcome": "PREBEND_ERROR", "error": str(exc)})
            if isinstance(stage, str) and stage:
                branch_stages = dict(stages)
                branch_stages[operation_id] = stage
                attempts += 1
                queue.append((candidate, dict(assignments), branch_stages))
                trace("SMART_SEQUENCE_PREBEND_QUEUED", operation_id=operation_id, stage=stage)
                continue

        # PREBEND unavailable or already exhausted: last resort is a
        # conditional punch whose physical end relief is checked in replay.
        if current is None or current.recovery != CONDITIONAL_PUNCH:
            try:
                conditional = try_conditional_punch(
                    candidate, operation_id, dict(assignments), dict(stages))
            except Exception as exc:
                conditional = None
                diagnostics.append({"state": examined, "operation_id": operation_id,
                                    "outcome": "CONDITIONAL_PUNCH_ERROR", "error": str(exc)})
            if isinstance(conditional, BendToolAssignment):
                branch = dict(assignments)
                branch[operation_id] = BendToolAssignment(
                    conditional.operation_id, conditional.bend_id,
                    conditional.punch_id, conditional.die_id, conditional.station_id,
                    CONDITIONAL_PUNCH, conditional.punch_variant, conditional.die_variant,
                )
                attempts += 1
                queue.append((candidate, branch, dict(stages)))
                trace("SMART_SEQUENCE_CONDITIONAL_PUNCH_QUEUED",
                      operation_id=operation_id, punch=conditional.punch_id)
            else:
                unresolved += 1

    if queue and len(accepted) < max_results and complete:
        complete = False
        stop_reason = "STATE_LIMIT_REACHED" if examined >= max_states else "RESULT_LIMIT_REACHED"
    ranked = tuple(sorted(accepted.values(), key=lambda item: (
        item.weight, item.operation_ids,
        tuple((key, value.punch_id, value.die_id) for key, value in item.assignments),
    ))[:max_results])
    return SmartSearchReport(ranked, examined, duplicates, attempts, unresolved,
                             complete, stop_reason, tuple(diagnostics))
