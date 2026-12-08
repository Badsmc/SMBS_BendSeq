"""Bounded FAST/Stage B replay on isolated fold state and one selected tool pair."""
from dataclasses import dataclass
from .fast_bfm_beam_search import search_fast_candidates
from .fast_shortlist_screening import screen_fast_shortlist
from .panel_kinematics import FoldState

SAMPLED_CLEAR = frozenset(("SAMPLED_2D_TOOLS_GAUGE_CLEAR", "SAMPLED_2D_TOOLS_ONLY"))


def library_fallback_reason(*, have_tools, candidate_count, screen=None):
    """No positive current-tool evidence; never equate timeout with impossibility."""
    if not have_tools:
        return "CURRENT_TOOLING_MISSING"
    if not candidate_count:
        return "NO_CURRENT_FAST_CANDIDATES"
    if screen is None:
        return "CURRENT_2D_UNAVAILABLE"
    if any(check.status in SAMPLED_CLEAR for check in screen.checks):
        return None
    return "NO_CURRENT_SAMPLED_CLEAR_CANDIDATE"


def ranked_seed_candidates(screen, candidates):
    """Return ranked FAST seeds, or an empty tuple when Stage B is unavailable."""
    if screen is None:
        return ()
    result = []
    for index in getattr(screen, "ranked_indices", ()):
        if type(index) is not int or not 0 <= index < len(candidates):
            return ()
        result.append(candidates[index])
    return tuple(result)


def usable_seed_candidates(seeds, operations, pinned):
    expected = {op.operation_id for op in operations}
    result, seen = [], set()
    for candidate in seeds:
        order = tuple(candidate.operation_ids)
        orientations = candidate.orientations()
        if (len(order) != len(expected) or set(order) != expected
                or set(orientations) != expected
                or any(type(v) is not bool for v in orientations.values())
                or any(orientations.get(k) != v for k, v in pinned.items())):
            continue
        key = (order, tuple(sorted(orientations.items())))
        if key not in seen:
            seen.add(key)
            result.append(candidate)
        if len(result) == 5:
            break
    return tuple(result)


@dataclass(frozen=True)
class PairFastReview:
    status: str
    candidate: object = None
    fast_report: object = None
    screen_report: object = None

    def rank(self):
        order = {
            "SAMPLED_2D_TOOLS_GAUGE_CLEAR": 0, "SAMPLED_2D_TOOLS_ONLY": 1,
            "PARTIAL_UNVERIFIED": 2, "STAGED_UNSUPPORTED": 3,
            "BUDGET_EXCEEDED": 3, "NOT_CHECKED": 3,
            "POTENTIAL_2D_INTERFERENCE": 4, "STATIC_TOOLING_BLOCK": 5,
            "NO_FAST_CANDIDATE": 6, "TIME_BUDGET_UNVERIFIED": 7,
            "ESTIMATED_LIMIT_EXCEEDED": 8, "ERROR": 8,
        }
        return (order.get(self.status, 3),
                getattr(self.candidate, "estimated_cost", float("inf")))


def review_pair(fold_state, operations, outlines, tooling, *, pinned, weights,
                backgauge_model, fast_s=30.0, screen_s=3.0,
                trace=lambda *a, **k: None, seed_candidates=(),
                tooling_by_operation=None):
    # Never temporarily fold the live simulation's geometry.
    state = FoldState(fold_state.graph, fold_state.fixed_panel)
    seeds = usable_seed_candidates(seed_candidates, operations, pinned)
    seed_review = None
    if seeds:
        trace("SEED_REPLAY_STARTED", count=len(seeds), budget_s=screen_s)
        seed_screen = screen_fast_shortlist(
            state, operations, seeds, outlines, tooling,
            tooling_by_operation=tooling_by_operation,
            backgauge_model=backgauge_model, budget_seconds=screen_s)
        trace("SEED_REPLAY_RESULT", report=seed_screen.to_dict())
        if seed_screen.ranked_indices:
            best = seed_screen.ranked_indices[0]
            seed_review = PairFastReview(seed_screen.checks[best].status,
                                        seeds[best], screen_report=seed_screen)
            if seed_review.status in SAMPLED_CLEAR:
                return seed_review
        else:
            # A zero-result/budget-limited replay is unknown, not a hard
            # failure. Continue with a fresh FAST search for this tool pair.
            seed_review = PairFastReview("BUDGET_EXCEEDED", screen_report=seed_screen)
            trace("SEED_REPLAY_NO_RESULT", reason="NO_RANKED_SCREEN_RESULT")
    trace("FAST_STARTED", operation_ids=[o.operation_id for o in operations],
          pinned=pinned, weights=weights, budget_s=fast_s)
    report = search_fast_candidates(
        state, operations, fixed_orientations=pinned, panel_vertices_xy=outlines,
        weights=weights, screen_tool_center_axis=True, axis_clearance_mm=1.0,
        tooling_setup=tooling, tooling_by_operation=tooling_by_operation,
        backgauge_model=backgauge_model,
        limit_seconds=fast_s, beam_width=32, max_candidates=10)
    trace("FAST_RESULT", report=report.to_dict())
    if not report.candidates:
        status = ("TIME_BUDGET_UNVERIFIED"
                  if getattr(report, "status", "") == "TIME_BUDGET_UNVERIFIED"
                  else "NO_FAST_CANDIDATE")
        trace("FAST_NO_CANDIDATE_CLASSIFIED", status=status,
              fast_status=getattr(report, "status", None),
              elapsed_s=getattr(report, "elapsed_seconds", None),
              explored_states=getattr(report, "explored_states", None))
        fresh = PairFastReview(status, fast_report=report)
        return min((seed_review, fresh), key=lambda r: r.rank()) if seed_review else fresh
    trace("2D_STARTED", budget_s=screen_s, candidate_count=len(report.candidates))
    screen = screen_fast_shortlist(
        state, operations, report.candidates, outlines, tooling,
        tooling_by_operation=tooling_by_operation,
        backgauge_model=backgauge_model, budget_seconds=screen_s)
    trace("2D_RESULT", report=screen.to_dict())
    if not screen.ranked_indices:
        fresh = PairFastReview("BUDGET_EXCEEDED", fast_report=report, screen_report=screen)
        trace("2D_NO_RANKED_RESULT", reason="NO_RANKED_SCREEN_RESULT")
    else:
        best = screen.ranked_indices[0]
        fresh = PairFastReview(screen.checks[best].status, report.candidates[best], report, screen)
    return min((seed_review, fresh), key=lambda r: r.rank()) if seed_review else fresh



def review_operation_tooling_map(
    fold_state,
    operations,
    outlines,
    base_tooling,
    candidate_by_operation,
    assignment_book,
    profiles,
    *,
    pinned,
    weights,
    backgauge_model,
    fast_s=30.0,
    screen_s=3.0,
    trace=lambda *args, **kwargs: None,
    seed_candidates=(),
    cross_sections_by_operation=None,
    clearance_mm=None,
    bend_zones_by_operation=None,
):
    """Run the existing FAST + sampled 2D lifecycle with independent tool pairs.

    Candidate-specific ToolingSetup2D instances are built before search. When
    sections are supplied, every setup is aligned to its own operation bend.
    The returned PairFastReview keeps the same evidence semantics as review_pair;
    it is not a native 3D collision certification.
    """
    from .operation_tooling_cycle import build_candidate_tooling_map

    tooling_by_operation = build_candidate_tooling_map(
        operations,
        candidate_by_operation,
        assignment_book,
        base_tooling,
        profiles,
        cross_sections_by_operation=cross_sections_by_operation,
        clearance_mm=clearance_mm,
        bend_zones_by_operation=bend_zones_by_operation,
    )
    return review_pair(
        fold_state,
        operations,
        outlines,
        base_tooling,
        pinned=pinned,
        weights=weights,
        backgauge_model=backgauge_model,
        fast_s=fast_s,
        screen_s=screen_s,
        trace=trace,
        seed_candidates=seed_candidates,
        tooling_by_operation=tooling_by_operation,
    )
