"""Bounded independent tooling assignment search for operation rows.

The optimizer is deliberately independent of FreeCAD and the UI. Candidate
construction remains the responsibility of the existing tooling inventory
planner; the review callback must replay the complete operation sequence with
the proposed per-operation tool map before a plan can be accepted.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from time import monotonic

from .bend_tool_assignments import ToolAssignmentStatus


SAMPLED_CLEAR = frozenset({
    "SAMPLED_NO_COLLISION",
    "CLEAR",
    "SAMPLED_2D_TOOLS_GAUGE_CLEAR",
    "SAMPLED_2D_TOOLS_ONLY",
})
_CLEAR_RANK = {
    "SAMPLED_NO_COLLISION": 0,
    "CLEAR": 0,
    "SAMPLED_2D_TOOLS_GAUGE_CLEAR": 0,
    "SAMPLED_2D_TOOLS_ONLY": 0,
               "NEEDS_3D_REVIEW": 1, "POTENTIAL_2D_INTERFERENCE": 1, "INCOMPLETE": 1,
               "NOT_CHECKED": 2, "ERROR": 3, "CONFIRMED_COLLISION": 4}


@dataclass(frozen=True)
class OperationToolCandidate:
    operation_id: str
    punch_tool_id: str
    die_tool_id: str
    punch_reversed: bool = False
    local_score: float = 0.0
    payload: object = None

    def __post_init__(self):
        if not str(self.operation_id).strip():
            raise ValueError("Candidate operation_id is required")
        if not str(self.punch_tool_id).strip() or not str(self.die_tool_id).strip():
            raise ValueError("A tooling candidate requires both punch and die IDs")
        if type(self.punch_reversed) is not bool:
            raise ValueError("punch_reversed must be boolean")
        if isinstance(self.local_score, bool) or not isfinite(float(self.local_score)):
            raise ValueError("Candidate score must be finite")
        object.__setattr__(self, "operation_id", str(self.operation_id))
        object.__setattr__(self, "punch_tool_id", str(self.punch_tool_id))
        object.__setattr__(self, "die_tool_id", str(self.die_tool_id))
        object.__setattr__(self, "local_score", float(self.local_score))

    @property
    def pair_key(self):
        return self.punch_tool_id, self.die_tool_id, self.punch_reversed


@dataclass(frozen=True)
class OperationToolPlan:
    assignments: tuple[OperationToolCandidate, ...]
    status: str
    score: float
    report: object = None

    def as_mapping(self):
        return {item.operation_id: item for item in self.assignments}


@dataclass(frozen=True)
class OperationToolSearchResult:
    plans: tuple[OperationToolPlan, ...]
    complete: bool
    examined: int
    reason: str = ""


def _manual_candidate(operation, assignment):
    if not assignment.has_pair:
        raise ValueError(
            f"{operation.operation_id}: MANUAL mode requires a complete punch/die pair"
        )
    return OperationToolCandidate(
        operation_id=operation.operation_id,
        punch_tool_id=assignment.punch_tool_id,
        die_tool_id=assignment.die_tool_id,
        punch_reversed=bool(assignment.punch_reversed),
        local_score=0.0,
        payload={"mode": "MANUAL"},
    )


def _best_screen_check(report):
    screen = getattr(report, "screen_report", None)
    checks = tuple(getattr(screen, "checks", ()) or ())
    ranked = tuple(getattr(screen, "ranked_indices", ()) or ())
    if ranked:
        index = ranked[0]
        if type(index) is int and 0 <= index < len(checks):
            return checks[index]
    return None


def _review_clear_prefix(report):
    """Return the sampled-clear prefix of the best FAST sequence in a review."""
    check = _best_screen_check(report)
    return max(0, int(getattr(check, "clear_prefix_steps", 0))) if check else 0


def _review_failed_operation(report):
    """Return the exact operation that stopped the best sampled FAST path."""
    check = _best_screen_check(report)
    transition = getattr(check, "failed_transition", None)
    if isinstance(transition, tuple) and len(transition) == 3:
        operation_id = transition[1]
        return operation_id if isinstance(operation_id, str) else None
    return None


def _tool_map_key(chosen):
    """Include segment plans so physically different assemblies remain distinct."""
    return tuple(
        (item.operation_id, item.pair_key,
         repr(getattr(getattr(item.payload, "plan", None), "items", None))
         if not isinstance(getattr(item.payload, "plan", None), dict)
         else repr(sorted(item.payload.plan.items())))
        for item in chosen
    )


def _die_preference_key(chosen):
    """Prefer fewer distinct dies, then the narrowest available die set.

    The die opening is carried by the existing shortlist candidate payload
    (ToolCandidate.opening_mm). Unknown openings remain neutral within the
    same die-count tier rather than being guessed from a tool ID.
    """
    openings_by_die = {}
    for candidate in chosen:
        die_id = candidate.die_tool_id
        if die_id in openings_by_die:
            continue
        payload = candidate.payload
        opening = getattr(payload, "opening_mm", None)
        try:
            opening = float(opening)
        except (TypeError, ValueError, OverflowError):
            opening = None
        if opening is None or not isfinite(opening) or opening <= 0:
            openings_by_die[die_id] = None
        else:
            openings_by_die[die_id] = opening
    known = [value for value in openings_by_die.values() if value is not None]
    # If any opening is unknown, do not claim that this set is narrower.
    total_opening = (
        sum(known) if len(known) == len(openings_by_die) else float("inf")
    )
    return (
        len(openings_by_die),
        total_opening,
        tuple(sorted(openings_by_die)),
    )


def optimize_operation_tooling(
    operations,
    assignment_book,
    candidates_by_operation,
    *,
    review,
    max_results=10,
    beam_width=128,
    budget_s=30.0,
    tool_change_weight=1.0,
    flip_weight=0.25,
    cancelled=lambda: False,
    trace=lambda *args, **kwargs: None,
):
    """Find independently assigned pairs, preserving every MANUAL row.

    `candidates_by_operation` maps operation IDs to candidates produced by
    the existing library compatibility/segment planner. MANUAL rows ignore
    that mapping and remain pinned. AUTO rows with no candidates fail closed.

    The review callback receives the full operation-keyed candidate mapping
    and must return either a status string or (status, report). Only sampled
    clear plans are ranked ahead of unresolved/colliding plans; no status is
    promoted to a continuous-motion or manufacturing safety guarantee.
    """
    operations = tuple(operations)
    if not operations:
        raise ValueError("At least one operation is required")
    if len({op.operation_id for op in operations}) != len(operations):
        raise ValueError("Duplicate operation IDs")
    if max_results < 1 or beam_width < 1 or budget_s <= 0:
        raise ValueError("Invalid bounded-search limits")
    for value, name in ((tool_change_weight, "tool_change_weight"),
                        (flip_weight, "flip_weight")):
        if isinstance(value, bool) or not isfinite(float(value)) or float(value) < 0:
            raise ValueError(name + " must be finite and nonnegative")

    options = []
    for operation in operations:
        assignment = assignment_book.get(operation.operation_id)
        if assignment is None or assignment.bend_id != operation.bend_id:
            raise ValueError(f"{operation.operation_id}: missing tooling assignment")
        if assignment.is_manual:
            rows = (_manual_candidate(operation, assignment),)
        else:
            rows = tuple(candidates_by_operation.get(operation.operation_id, ()))
            rows = tuple(sorted(
                (candidate for candidate in rows
                 if isinstance(candidate, OperationToolCandidate)
                 and candidate.operation_id == operation.operation_id),
                key=lambda item: (item.local_score, item.pair_key),
            ))
            if not rows:
                raise ValueError(
                    f"{operation.operation_id}: no compatible AUTO tooling candidates"
                )
        options.append(rows)

    start = monotonic()
    beam = [(0.0, tuple())]
    complete = True
    for index, rows in enumerate(options):
        next_beam = []
        for score, chosen in beam:
            if cancelled() or monotonic() - start >= budget_s:
                complete = False
                break
            previous = chosen[-1] if chosen else None
            for candidate in rows:
                if cancelled() or monotonic() - start >= budget_s:
                    complete = False
                    break
                extra = candidate.local_score
                if previous is not None and previous.pair_key != candidate.pair_key:
                    extra += float(tool_change_weight)
                if candidate.punch_reversed:
                    extra += float(flip_weight)
                next_beam.append((score + extra, chosen + (candidate,)))
            if not complete:
                break
        if not next_beam:
            beam = []
            break
        next_beam.sort(key=lambda item: (
            _die_preference_key(item[1]),
            item[0],
            tuple(row.pair_key for row in item[1])
        ))
        # Preserve at least one partial path for each distinct die set before
        # filling the remaining beam slots. This prevents a narrow but
        # ultimately unusable die from crowding out a wider die that may be
        # the only one compatible with later operations.
        diverse = []
        seen_die_sets = set()
        for item in next_beam:
            die_set = tuple(sorted({row.die_tool_id for row in item[1]}))
            if die_set in seen_die_sets:
                continue
            seen_die_sets.add(die_set)
            diverse.append(item)
            if len(diverse) >= beam_width:
                break
        if len(diverse) < beam_width:
            selected_keys = {
                (tuple(row.operation_id for row in item[1]),
                 tuple(row.pair_key for row in item[1]))
                for item in diverse
            }
            for item in next_beam:
                key = (
                    tuple(row.operation_id for row in item[1]),
                    tuple(row.pair_key for row in item[1]),
                )
                if key in selected_keys:
                    continue
                diverse.append(item)
                if len(diverse) >= beam_width:
                    break
        beam = diverse
        trace("OP_TOOL_BEAM", operation=operations[index].operation_id,
              depth=index + 1, retained=len(beam), complete=complete)
        if not complete:
            break

    if not beam or len(beam[0][1]) != len(operations):
        return OperationToolSearchResult((), False, 0, "SEARCH_INCOMPLETE_OR_CANCELLED")

    reviewed = []
    examined = 0
    operation_index = {
        operation.operation_id: index
        for index, operation in enumerate(operations)
    }

    def _score_map(chosen):
        total = 0.0
        previous = None
        for candidate in chosen:
            total += candidate.local_score
            if previous is not None and previous.pair_key != candidate.pair_key:
                total += float(tool_change_weight)
            if candidate.punch_reversed:
                total += float(flip_weight)
            previous = candidate
        return total

    # Start with the bounded beam, but reserve its tail for targeted retries.
    # Otherwise low-cost choices on early bends can occupy every beam slot and
    # prevent alternatives on a late blocker (often the last bend) from ever
    # being reviewed.
    review_limit = max(beam_width, max_results)
    review_queue = list(beam[:review_limit])
    pending_keys = {_tool_map_key(chosen) for _score, chosen in review_queue}
    reviewed_keys = set()
    while review_queue and examined < review_limit:
        if cancelled() or monotonic() - start >= budget_s:
            complete = False
            break
        score, chosen = review_queue.pop(0)
        map_key = _tool_map_key(chosen)
        pending_keys.discard(map_key)
        if map_key in reviewed_keys:
            continue
        reviewed_keys.add(map_key)
        mapping = {item.operation_id: item for item in chosen}
        try:
            verdict = review(mapping)
            if isinstance(verdict, tuple):
                status, report = verdict
            else:
                status, report = str(verdict), None
            status = str(status).upper()
        except Exception as exc:
            status, report = "ERROR", {"reason": str(exc)}
        reviewed.append(OperationToolPlan(chosen, status, score, report))
        examined += 1
        clear_prefix = _review_clear_prefix(report)
        trace("OP_TOOL_REVIEW", status=status, score=score,
              clear_prefix_steps=clear_prefix,
              assignments={key: value.pair_key for key, value in mapping.items()})

        # A sampled 2D hit is not a final collision verdict. Use its exact
        # operation ID to try the other library candidates for that row while
        # keeping every other operation's pair and segment plan unchanged.
        if status in ("NEEDS_3D_REVIEW", "POTENTIAL_2D_INTERFERENCE"):
            failed_operation = _review_failed_operation(report)
            failed_index = operation_index.get(failed_operation)
            if failed_index is not None:
                targeted = []
                for alternative in options[failed_index]:
                    current = chosen[failed_index]
                    if (
                        alternative.pair_key == current.pair_key
                        and repr(getattr(alternative.payload, "plan", None))
                        == repr(getattr(current.payload, "plan", None))
                    ):
                        continue
                    variant = list(chosen)
                    variant[failed_index] = alternative
                    variant = tuple(variant)
                    key = _tool_map_key(variant)
                    if key in pending_keys or key in reviewed_keys:
                        continue
                    targeted.append((_score_map(variant), variant, key))
                targeted.sort(key=lambda item: (
                    _die_preference_key(item[1]),
                    item[0],
                    tuple(row.pair_key for row in item[1]),
                ))
                for retry_score, variant, key in reversed(targeted):
                    # Keep the bounded review count fixed: replace the
                    # lowest-priority unreviewed beam maps with targeted maps.
                    if examined + len(review_queue) >= review_limit:
                        dropped_score, dropped = review_queue.pop()
                        pending_keys.discard(_tool_map_key(dropped))
                    review_queue.insert(0, (retry_score, variant))
                    pending_keys.add(key)
                if targeted:
                    trace(
                        "OP_TOOL_TARGETED_RETRY",
                        operation_id=failed_operation,
                        alternatives=len(targeted),
                        assignments=[
                            {item.operation_id: item.pair_key for item in variant}
                            for _retry_score, variant, _key in targeted
                        ],
                    )

    reviewed.sort(key=lambda plan: (
        _CLEAR_RANK.get(plan.status, 3),
        -_review_clear_prefix(plan.report),
        _die_preference_key(plan.assignments),
        plan.score,
        tuple(item.pair_key for item in plan.assignments),
    ))
    return OperationToolSearchResult(
        tuple(reviewed[:max_results]), complete, examined,
        "" if complete else "BOUNDED_SEARCH_LIMIT",
    )



def apply_operation_tool_plan(
    assignment_book,
    plan,
    *,
    tooling_identities,
    accepted_statuses=SAMPLED_CLEAR,
):
    """Atomically apply a reviewed plan to AUTO rows only.

    Segment layouts are copied from each selected inventory candidate. Manual
    assignments remain untouched. Every AUTO row must have a stable tooling
    identity so downstream collision caches can invalidate stale evidence.
    """
    status = str(getattr(plan, "status", "")).upper()
    if status not in {str(value).upper() for value in accepted_statuses}:
        raise ValueError("Only a sampled-clear full-sequence plan can be applied")
    assignments = tuple(getattr(plan, "assignments", ()))
    if not assignments:
        raise ValueError("Reviewed tooling plan is empty")

    pending = []
    seen = set()
    for candidate in assignments:
        operation_id = str(candidate.operation_id)
        if operation_id in seen:
            raise ValueError("Reviewed tooling plan contains duplicate operations")
        seen.add(operation_id)
        current = assignment_book.get(operation_id)
        if current is None:
            raise ValueError(f"{operation_id}: tooling assignment no longer exists")
        if current.is_manual:
            if (
                current.punch_tool_id != candidate.punch_tool_id
                or current.die_tool_id != candidate.die_tool_id
                or current.punch_reversed != candidate.punch_reversed
            ):
                raise ValueError(f"{operation_id}: reviewed plan changed a MANUAL assignment")
            continue

        identity = str(tooling_identities.get(operation_id, "")).strip()
        if not identity:
            raise ValueError(f"{operation_id}: missing tooling identity")
        payload = candidate.payload
        segment_plan = getattr(payload, "plan", None)
        if not isinstance(segment_plan, dict):
            raise ValueError(f"{operation_id}: candidate has no pair-specific segment plan")
        if segment_plan.get("status") != "ASSEMBLY_CANDIDATE_UNVERIFIED":
            raise ValueError(f"{operation_id}: segment plan is not a valid assembly candidate")
        pending.append(current.with_resolution(
            candidate.punch_tool_id,
            candidate.die_tool_id,
            status=ToolAssignmentStatus.UNVERIFIED,
            reason=(
                f"Full-sequence review returned {status}; native Mesh review remains required."
            ),
            tooling_identity=identity,
            punch_reversed=candidate.punch_reversed,
            segment_plan=segment_plan,
        ))

    # The reviewed mapping must cover every operation in the current book.
    expected_ids = {item.operation_id for item in assignment_book}
    if seen != expected_ids:
        raise ValueError("Reviewed tooling plan does not cover every operation")

    for assignment in pending:
        assignment_book.set(assignment)
    return tuple(assignment_book.get(item.operation_id) for item in assignments)
