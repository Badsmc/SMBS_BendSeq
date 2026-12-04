"""Bidirectional adapter for real FoldState planar bend transitions.

This adapter uses the existing Stage A / Stage B screening pipeline in both
search directions. Its state is the exact set of bends already completed.
That state key is valid only in the deliberately restricted mode documented
below: fixed NORMAL loading orientation, no dynamic backgauge variants, and
no path-dependent tooling/station changes.

A returned route is a sampled 2D candidate, never a 3D manufacturing
clearance certificate. Unknown transitions are retained and make the result
unverified; only blocking Stage A / sampled planar Stage B results are pruned.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from math import isfinite
from time import perf_counter
from typing import Any, Mapping, Optional, Sequence

from .bidirectional_search import (
    SearchEdge, SearchResult, SearchStatus, bidirectional_dijkstra,
)
from .operation_cost import compute_workpiece_machine_setup
from .preliminary_screening import (
    ScreeningDecision, screen_candidate_stage_a, screen_candidate_stage_b,
)
from .sequence_search_2d import (
    PlanarStep, _classify_step, _setup_with_scored_tool_lengths,
)


class BidirectionalPlanarStatus(str, Enum):
    FOUND = "BIDIRECTIONAL_2D_CANDIDATE"
    UNVERIFIED = "BIDIRECTIONAL_2D_UNVERIFIED_CANDIDATE"
    NO_PATH = "NO_BIDIRECTIONAL_2D_PATH"
    LIMIT_REACHED = "BIDIRECTIONAL_SEARCH_LIMIT_REACHED"
    INVALID_INPUT = "INVALID_INPUT"
    REPLAY_REJECTED = "BIDIRECTIONAL_REPLAY_REJECTED"


@dataclass(frozen=True)
class BidirectionalPlanarReport:
    status: BidirectionalPlanarStatus
    sequence: tuple[str, ...]
    steps: tuple[PlanarStep, ...]
    search: Optional[SearchResult]
    elapsed_seconds: float
    evaluated_transitions: int
    blocked_transitions: int
    unverified_transitions: int
    evidence: str
    message: str
    warnings: tuple[str, ...]
    transition_rejections: tuple[dict[str, Any], ...] = ()
    transition_cache_hits: int = 0
    stage_a_seconds: float = 0.0
    stage_b_seconds: float = 0.0

    @property
    def found(self) -> bool:
        return bool(self.sequence)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "sequence": list(self.sequence),
            "steps": [step.to_dict() for step in self.steps],
            "elapsed_seconds": self.elapsed_seconds,
            "evaluated_transitions": self.evaluated_transitions,
            "blocked_transitions": self.blocked_transitions,
            "unverified_transitions": self.unverified_transitions,
            "evidence": self.evidence,
            "message": self.message,
            "optimal": bool(self.search and self.search.optimal),
            "expanded_forward": self.search.expanded_forward if self.search else 0,
            "expanded_backward": self.search.expanded_backward if self.search else 0,
            "discovered_forward": self.search.discovered_forward if self.search else 0,
            "discovered_backward": self.search.discovered_backward if self.search else 0,
            "meeting_state": (
                list(self.search.meeting_key)
                if self.search and self.search.meeting_key is not None else None
            ),
            "warnings": list(self.warnings),
            "transition_rejections": list(self.transition_rejections),
            "transition_cache_hits": self.transition_cache_hits,
            "stage_a_seconds": round(self.stage_a_seconds, 4),
            "stage_b_seconds": round(self.stage_b_seconds, 4),
            "cost_model": "UNWEIGHTED_FEASIBILITY_ONLY",
        }


def search_bend_sequences_bidirectional_2d(
    session: Any,
    tooling: Any,
    *,
    max_expansions: int = 10000,
    max_search_time_s: float = 30.0,
    match_active_bend_length: bool = True,
    bend_shifts: Optional[Mapping[str, float]] = None,
    allow_end_zone_collision: bool = False,
    end_zone_length_mm: float = 0.0,
    allow_retract_warning: bool = False,
    multi_station_enabled: bool = False,
    verified_punch_span_xm: Optional[tuple[float, float]] = None,
    verified_die_span_xm: Optional[tuple[float, float]] = None,
    tolerance_mm: float = 0.02,
) -> BidirectionalPlanarReport:
    """Search real FoldState transitions from flat to fully folded.

    Restrictions are intentional and fail closed:
    - no BackgaugeModel2D or dynamic contact variants;
    - fixed NORMAL loading orientation (no per-edge 180-degree alternative);
    - one fixed tooling configuration for the whole search.

    The search objective is feasibility with unit edge costs. Since every
    complete sequence has the same number of bends, this does not optimize
    setup-changeover/ergonomic cost. Those costs are reported as a separate
    future integration task, because they require path-dependent state.
    """
    started = perf_counter()
    warnings = (
        "Sampled 2D result only; native Stage C / full 3D collision validation was not run.",
        "Unknown transitions are retained and make the returned candidate unverified.",
        "Fixed NORMAL orientation and fixed tooling are assumed throughout the route.",
        "Dynamic backgauge variants and path-dependent setup costs are not included.",
        "Unit edge costs search for a feasible route; they do not optimize setup-changeover cost.",
    )
    state = getattr(session, "fold_state", None)
    panel_vertices = getattr(session, "panel_vertices_xy", None)
    order = tuple(str(bid) for bid in getattr(session, "bend_order", ()))
    backgauge_model = getattr(session, "backgauge_model", None)
    backgauge_polygon = getattr(session, "backgauge_polygon_machine", None)
    if backgauge_model is not None or backgauge_polygon is not None:
        return BidirectionalPlanarReport(
            BidirectionalPlanarStatus.INVALID_INPUT, (), (), None,
            perf_counter() - started, 0, 0, 0, "NOT_RUN",
            "This adapter currently requires backgauge model/geometry to be disabled.",
            warnings,
        )
    if (state is None or tooling is None or not panel_vertices or not order
            or not isinstance(getattr(state, "bends", None), Mapping)
            or len(set(order)) != len(order) or set(order) != set(state.bends)):
        return BidirectionalPlanarReport(
            BidirectionalPlanarStatus.INVALID_INPUT, (), (), None,
            perf_counter() - started, 0, 0, 0, "NOT_RUN",
            "Missing or inconsistent FoldState, tooling, panel vertices, or bend order.",
            warnings,
        )
    if (type(max_expansions) is not int or max_expansions < 1
            or isinstance(max_search_time_s, bool)
            or not isinstance(max_search_time_s, (int, float))
            or not isfinite(float(max_search_time_s))
            or max_search_time_s <= 0
            or not isfinite(float(tolerance_mm))
            or not 1e-5 <= float(tolerance_mm) <= 1.0):
        return BidirectionalPlanarReport(
            BidirectionalPlanarStatus.INVALID_INPUT, (), (), None,
            perf_counter() - started, 0, 0, 0, "NOT_RUN",
            "Invalid search limits or planar tolerance.", warnings,
        )
    try:
        shifts = {str(bid): float(value)
                  for bid, value in dict(bend_shifts or {}).items()}
        if (any(bid not in state.bends or not isfinite(value)
                for bid, value in shifts.items())
                or not isfinite(float(end_zone_length_mm))
                or float(end_zone_length_mm) < 0):
            raise ValueError("invalid bend shift or end-zone length")
    except (TypeError, ValueError, OverflowError):
        return BidirectionalPlanarReport(
            BidirectionalPlanarStatus.INVALID_INPUT, (), (), None,
            perf_counter() - started, 0, 0, 0, "NOT_RUN",
            "Invalid bend shift or end-zone length configuration.", warnings,
        )

    original_angles = dict(state.angles)
    original_transforms = dict(state.transforms)
    deadline = started + float(max_search_time_s)
    step_cache: dict[tuple[tuple[str, ...], str], PlanarStep] = {}
    evaluated = blocked = unverified = 0
    transition_cache_hits = 0
    stage_a_seconds = stage_b_seconds = 0.0
    rejection_counts: dict[str, int] = {}
    transition_rejections: list[dict[str, Any]] = []

    def evaluate_transition(
        completed: tuple[str, ...], bend_id: str, *, force: bool = False,
    ) -> PlanarStep:
        nonlocal evaluated, blocked, unverified
        nonlocal transition_cache_hits, stage_a_seconds, stage_b_seconds
        key = (tuple(sorted(completed)), bend_id)
        if not force and key in step_cache:
            transition_cache_hits += 1
            return step_cache[key]
        evaluated += 1
        step_started = perf_counter()
        try:
            state.reset_all()
            for done in completed:
                state.set_angle(done, float(state.bends[done].angle_deg))
            setup = compute_workpiece_machine_setup(
                state,
                bend_id,
                desired_midpoint_xm=float(shifts.get(bend_id, 0.0)),
                # Match the established 2D DFS setup convention exactly:
                # without an active backgauge model, the support plane is 0.
                # Bend-zone radius is used only by the backgauge-aware path.
                support_plane_zm=0.0,
                align_bisector=True,
            )
            stage_a_started = perf_counter()
            stage_a = screen_candidate_stage_a(
                state, bend_id, tooling,
                match_active_bend_length=match_active_bend_length,
                desired_midpoint_xm=float(shifts.get(bend_id, 0.0)),
            )
            stage_a_seconds += max(0.0, perf_counter() - stage_a_started)
            if stage_a.decision is ScreeningDecision.PROVEN_BLOCKING:
                evidence = (
                    "INVALID_INPUT"
                    if stage_a.stage in ("STAGE_A_GEOMETRY", "STAGE_A_INPUT")
                    else "2D_TOOLING_CONSTRAINT"
                )
                step = PlanarStep(
                    bend_id, evidence, stage_a.reason, (), (), setup,
                )
            else:
                setup = _setup_with_scored_tool_lengths(
                    setup, tooling, match_active_bend_length,
                )
                stage_b_started = perf_counter()
                stage_b = screen_candidate_stage_b(
                    state, bend_id, tooling, panel_vertices,
                    desired_midpoint_xm=float(shifts.get(bend_id, 0.0)),
                    match_active_bend_length=match_active_bend_length,
                    allow_end_zone_collision=allow_end_zone_collision,
                    end_zone_length_mm=end_zone_length_mm,
                    allow_retract_warning=allow_retract_warning,
                    tolerance_mm=float(tolerance_mm),
                    fractions=tuple(i / 16 for i in range(17)),
                    stroke_fractions=tuple(i / 8 for i in range(9)),
                    deadline_monotonic=deadline,
                    multi_station_enabled=multi_station_enabled,
                    verified_punch_span_xm=verified_punch_span_xm,
                    verified_die_span_xm=verified_die_span_xm,
                )
                stage_b_seconds += max(0.0, perf_counter() - stage_b_started)
                evidence = _classify_step(stage_b)
                # A section-boundary crossing is not a proven 2D collision.
                # Stage B explicitly requests native 3D validation for this
                # finding, so retain the edge as unknown instead of pruning
                # it from the bidirectional graph. The final candidate remains
                # UNVERIFIED_2D and must not be presented as collision-free.
                if stage_b.stage == "STAGE_B_SECTION_REQUIRES_3D":
                    evidence = "UNVERIFIED_2D"
                step = PlanarStep(
                    bend_id, evidence, stage_b.reason,
                    stage_b.sampled_phases, stage_b.contact_statuses,
                    setup, stage_b.backgauge_checked,
                    timing_ms=stage_b.timing_ms,
                    diagnostic_findings=stage_b.diagnostic_findings,
                    touch_summary=stage_b.touch_summary,
                    orientation_variant="NORMAL",
                )
        except Exception as exc:
            step = PlanarStep(
                bend_id, "UNVERIFIED_2D",
                "bidirectional_transition_error:"
                + type(exc).__name__ + ":" + str(exc),
                (), (), orientation_variant="NORMAL",
            )
        finally:
            state.angles = dict(original_angles)
            state.transforms = dict(original_transforms)
        step = replace(
            step, elapsed_s=max(0.0, perf_counter() - step_started),
        )
        if step.evidence in (
            "2D_INTERFERENCE", "CAD_3D_INTERFERENCE",
            "CAD_CONTACT_UNAVAILABLE", "BACKGAUGE_Z_OUT_OF_RANGE",
            "INVALID_INPUT", "2D_TOOLING_CONSTRAINT",
        ):
            blocked += 1
        elif step.evidence == "UNVERIFIED_2D":
            unverified += 1
        rejection_counts[step.evidence] = rejection_counts.get(step.evidence, 0) + 1
        if step.evidence in blocked_evidence and len(transition_rejections) < 40:
            transition_rejections.append({
                "completed": list(key[0]),
                "bend_id": bend_id,
                "evidence": step.evidence,
                "reason": str(step.reason)[:500],
                "elapsed_seconds": round(step.elapsed_s, 3),
            })
        step_cache[key] = step
        return step

    blocked_evidence = {
        "2D_INTERFERENCE", "CAD_3D_INTERFERENCE",
        "CAD_CONTACT_UNAVAILABLE", "BACKGAUGE_Z_OUT_OF_RANGE",
        "INVALID_INPUT", "2D_TOOLING_CONSTRAINT",
    }

    def expand_forward(completed: tuple[str, ...]):
        done = set(completed)
        for bend_id in order:
            if bend_id in done:
                continue
            step = evaluate_transition(completed, bend_id)
            if step.evidence not in blocked_evidence:
                yield SearchEdge(
                    tuple(sorted((*completed, bend_id))), bend_id, 1.0,
                )

    def expand_backward(completed: tuple[str, ...]):
        # A predecessor is the same state with one completed bend removed.
        # The edge is accepted only after screening that exact forward
        # transition: predecessor -> current, with bend_id as its action.
        for bend_id in completed:
            predecessor = tuple(item for item in completed if item != bend_id)
            step = evaluate_transition(predecessor, bend_id)
            if step.evidence not in blocked_evidence:
                yield SearchEdge(predecessor, bend_id, 1.0)

    try:
        search = bidirectional_dijkstra(
            (),
            tuple(sorted(order)),
            state_key=lambda value: tuple(sorted(value)),
            expand_forward=expand_forward,
            expand_backward=expand_backward,
            max_expansions=max_expansions,
            time_limit_s=float(max_search_time_s),
        )
        if not search.found:
            status = (
                BidirectionalPlanarStatus.LIMIT_REACHED
                if search.status is SearchStatus.LIMIT_REACHED
                else BidirectionalPlanarStatus.NO_PATH
            )
            return BidirectionalPlanarReport(
                status, (), (), search, perf_counter() - started,
                evaluated, blocked, unverified, "NO_COMPLETE_PLANAR_ROUTE",
                search.message,
                warnings + ("Transition evidence counts: " + repr(rejection_counts),),
                tuple(transition_rejections),
                transition_cache_hits=transition_cache_hits,
                stage_a_seconds=stage_a_seconds,
                stage_b_seconds=stage_b_seconds,
            )

        sequence = tuple(str(item) for item in search.actions)
        # Independently replay the joined route from the flat state in the
        # ordinary forward direction, bypassing the transition cache.
        replay_steps = []
        completed: tuple[str, ...] = ()
        for bend_id in sequence:
            if perf_counter() >= deadline:
                return BidirectionalPlanarReport(
                    BidirectionalPlanarStatus.LIMIT_REACHED,
                    (), (), search, perf_counter() - started,
                    evaluated, blocked, unverified, "REPLAY_BUDGET_EXHAUSTED",
                    "Time budget exhausted during forward replay.", warnings,
                    tuple(transition_rejections),
                    transition_cache_hits=transition_cache_hits,
                    stage_a_seconds=stage_a_seconds,
                    stage_b_seconds=stage_b_seconds,
                )
            step = evaluate_transition(completed, bend_id, force=True)
            if step.evidence in blocked_evidence:
                return BidirectionalPlanarReport(
                    BidirectionalPlanarStatus.REPLAY_REJECTED,
                    (), tuple(replay_steps), search, perf_counter() - started,
                    evaluated, blocked, unverified, "FORWARD_REPLAY_REJECTED",
                    bend_id + ":" + step.reason, warnings,
                    tuple(transition_rejections),
                    transition_cache_hits=transition_cache_hits,
                    stage_a_seconds=stage_a_seconds,
                    stage_b_seconds=stage_b_seconds,
                )
            replay_steps.append(step)
            completed = tuple(sorted((*completed, bend_id)))

        has_unknown = any(
            step.evidence not in (
                "SAMPLED_2D_CLEAR_OR_TOUCH",
                "2D_RETRACT_WARNING_NOT_3D_VALIDATED",
            )
            for step in replay_steps
        )
        has_retract_warning = any(
            step.evidence == "2D_RETRACT_WARNING_NOT_3D_VALIDATED"
            for step in replay_steps
        )
        status = (
            BidirectionalPlanarStatus.LIMIT_REACHED
            if search.status is SearchStatus.LIMIT_REACHED else
            BidirectionalPlanarStatus.UNVERIFIED
            if has_unknown or has_retract_warning else
            BidirectionalPlanarStatus.FOUND
        )
        evidence = (
            "UNVERIFIED_2D_RETAINED_NOT_3D_VALIDATED" if has_unknown else
            "CONDITIONAL_RETRACT_WARNING_NOT_3D_VALIDATED" if has_retract_warning else
            "SAMPLED_2D_CLEAR_OR_TOUCH_NOT_3D_VALIDATED"
        )
        return BidirectionalPlanarReport(
            status, sequence, tuple(replay_steps), search,
            perf_counter() - started, evaluated, blocked, unverified,
            evidence, search.message, warnings,
            transition_cache_hits=transition_cache_hits,
            stage_a_seconds=stage_a_seconds,
            stage_b_seconds=stage_b_seconds,
        )
    finally:
        state.angles = original_angles
        state.transforms = original_transforms
