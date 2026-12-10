"""Regression tests for auto-tool FAST review and diagnostic event ordering."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from freecad.bendseq.core.kinematics2d.auto_tool_fast_review import (
    review_pair, review_operation_tooling_map, optimize_and_review_operation_tooling,
    PairFastReview, ranked_seed_candidates,
)
from freecad.bendseq.ui.auto_tool_selection_task import _clamp_fast_pair_budget_seconds

MODULE = "freecad.bendseq.core.kinematics2d.auto_tool_fast_review"


class AutoToolFastReviewTests(unittest.TestCase):
    def test_fast_pair_budget_is_clamped_to_engine_limit(self):
        self.assertEqual(_clamp_fast_pair_budget_seconds(120), 30)
        self.assertEqual(_clamp_fast_pair_budget_seconds(45), 30)
        self.assertEqual(_clamp_fast_pair_budget_seconds(15), 15)
        self.assertEqual(_clamp_fast_pair_budget_seconds(1), 5)
        self.assertEqual(_clamp_fast_pair_budget_seconds("invalid"), 30)

    def test_reuses_fast_and_stage_b_without_live_fold_state(self):
        live = NS(graph=object(), fixed_panel="P0")
        state = object()
        operations = (NS(operation_id="B01"),)
        candidate_a = NS(estimated_cost=2)
        candidate_b = NS(estimated_cost=5)
        report = Mock(candidates=(candidate_a, candidate_b))
        screen = Mock(ranked_indices=(1, 0), checks=(
            NS(status="POTENTIAL_2D_INTERFERENCE"),
            NS(status="SAMPLED_2D_TOOLS_ONLY")))
        events = []
        def trace(name, **data):
            events.append(name)
        with patch(MODULE + ".FoldState", return_value=state) as clone, \
             patch(MODULE + ".search_fast_candidates", return_value=report) as fast, \
             patch(MODULE + ".screen_fast_shortlist", return_value=screen) as check:
            result = review_pair(live, operations, {}, object(), pinned={"B01": True},
                                 weights={}, backgauge_model=None, trace=trace)
        clone.assert_called_once_with(live.graph, "P0")
        self.assertIs(fast.call_args.args[0], state)
        self.assertIs(check.call_args.args[0], state)
        self.assertEqual(fast.call_args.kwargs["fixed_orientations"], {"B01": True})
        self.assertIs(result.candidate, candidate_b)
        self.assertEqual(events, ["FAST_STARTED", "FAST_RESULT", "2D_STARTED", "2D_RESULT"])

    def test_empty_fast_report_is_not_clearance(self):
        live = NS(graph=object(), fixed_panel="P0")
        with patch(MODULE + ".FoldState"), \
             patch(MODULE + ".search_fast_candidates", return_value=Mock(candidates=())), \
             patch(MODULE + ".screen_fast_shortlist") as check:
            result = review_pair(live, (), {}, object(), pinned={}, weights={}, backgauge_model=None)
        self.assertEqual(result.status, "NO_FAST_CANDIDATE")
        self.assertIsNone(result.candidate)
        check.assert_not_called()

    def test_pair_review_matches_standard_fast_budget(self):
        live = NS(graph=object(), fixed_panel="P0")
        report = Mock(candidates=(NS(estimated_cost=1),), status="CANDIDATES_UNVERIFIED")
        screen = Mock(ranked_indices=(0,), checks=(NS(status="SAMPLED_2D_TOOLS_ONLY"),))
        with patch(MODULE + ".FoldState"), \
             patch(MODULE + ".search_fast_candidates", return_value=report) as fast, \
             patch(MODULE + ".screen_fast_shortlist", return_value=screen):
            review_pair(live, (NS(operation_id="B01"),), {}, object(),
                        pinned={}, weights={}, backgauge_model=None)
        self.assertEqual(fast.call_args.kwargs["limit_seconds"], 30.0)
        self.assertEqual(fast.call_args.kwargs["beam_width"], 32)
        self.assertEqual(fast.call_args.kwargs["max_candidates"], 10)


    def test_per_operation_tooling_is_forwarded_to_fast_and_2d_review(self):
        live = NS(graph=object(), fixed_panel="P0")
        tooling_by_operation = {"B01": object(), "B02": object()}
        report = Mock(candidates=(NS(estimated_cost=1),))
        screen = Mock(ranked_indices=(0,), checks=(NS(status="SAMPLED_2D_TOOLS_ONLY"),))
        with (
            patch(MODULE + ".FoldState"),
            patch(MODULE + ".search_fast_candidates", return_value=report) as fast,
            patch(MODULE + ".screen_fast_shortlist", return_value=screen) as check,
        ):
            review_pair(
                live, (NS(operation_id="B01"), NS(operation_id="B02")), {},
                object(), pinned={}, weights={}, backgauge_model=None,
                tooling_by_operation=tooling_by_operation,
            )
        self.assertIs(fast.call_args.kwargs["tooling_by_operation"], tooling_by_operation)
        self.assertIs(check.call_args.kwargs["tooling_by_operation"], tooling_by_operation)
        self.assertEqual(fast.call_args.kwargs["max_candidates"], 10)

    def test_operation_map_wrapper_builds_setups_then_uses_standard_review(self):
        operations = (NS(operation_id="B01", bend_id="B01"),)
        candidates = {"B01": object()}
        assignments = object()
        base_tooling = object()
        profiles = object()
        setups = {"B01": object()}
        expected = PairFastReview("SAMPLED_2D_TOOLS_ONLY")
        with (
            patch(
                "freecad.bendseq.core.kinematics2d.operation_tooling_cycle.build_candidate_tooling_map",
                return_value=setups,
            ) as build,
            patch(MODULE + ".review_pair", return_value=expected) as review,
        ):
            result = review_operation_tooling_map(
                "fold", operations, {}, base_tooling, candidates, assignments, profiles,
                pinned={}, weights={}, backgauge_model=None,
            )
        self.assertIs(result, expected)
        build.assert_called_once_with(
            operations, candidates, assignments, base_tooling, profiles,
            cross_sections_by_operation=None, clearance_mm=None,
            bend_zones_by_operation=None,
        )
        self.assertIs(review.call_args.kwargs["tooling_by_operation"], setups)

    def test_optimizer_review_uses_one_snapshot_sections_and_returns_tool_identities(self):
        operations = (NS(operation_id="B01", bend_id="B01"),)
        candidate = NS(operation_id="B01", punch_tool_id="P2", die_tool_id="D2",
                       punch_reversed=False, pair_key=("P2", "D2", False),
                       payload=NS(plan={"status":"ASSEMBLY_CANDIDATE_UNVERIFIED"}))
        manual_assignment = NS(is_manual=False, with_resolution=Mock(return_value="resolved"))
        book = NS(get=lambda _key: manual_assignment)
        plan = NS(assignments=(candidate,), status="NEEDS_3D_REVIEW")
        search_result = NS(plans=(plan,))
        sections, zones, identities = {"B01": {"bend_id":"B01"}}, {"B01": None}, {"B01":"hash"}
        reviewed = PairFastReview("NEEDS_3D_REVIEW")
        with (
            patch(MODULE + ".review_operation_tooling_map", return_value=reviewed) as review,
            patch("freecad.bendseq.core.kinematics2d.operation_tooling_cycle.build_operation_cross_sections",
                  return_value=(sections, zones)) as build_sections,
            patch("freecad.bendseq.core.kinematics2d.operation_tooling_cycle.operation_tooling_identity",
                  return_value="hash"),
            patch("freecad.bendseq.core.kinematics2d.operation_tooling_optimizer.optimize_operation_tooling",
                  side_effect=lambda *args, **kwargs: (kwargs["review"]({"B01": candidate}), search_result)[1]) as optimize,
        ):
            result = optimize_and_review_operation_tooling(
                "fold", operations, {}, "base", book, {}, {"B01": (candidate,)},
                pinned={}, weights={}, backgauge_model=None, clearance_mm=2.0,
            )
        build_sections.assert_called_once_with("fold", operations, {})
        self.assertIs(result.search_result, search_result)
        self.assertEqual(result.cross_sections_by_operation, sections)
        self.assertEqual(result.bend_zones_by_operation, zones)
        self.assertEqual(result.tooling_identities_by_plan, (identities,))
        self.assertIs(review.call_args.kwargs["cross_sections_by_operation"], sections)
        self.assertEqual(review.call_args.kwargs["clearance_mm"], 2.0)
        self.assertEqual(optimize.call_args.args[2], {"B01": (candidate,)})

    def test_fast_timeout_without_candidates_is_not_reported_as_no_candidate(self):
        live = NS(graph=object(), fixed_panel="P0")
        report = Mock(candidates=(), status="TIME_BUDGET_UNVERIFIED",
                      elapsed_seconds=30.0, explored_states=180)
        events = []
        with patch(MODULE + ".FoldState"), \
             patch(MODULE + ".search_fast_candidates", return_value=report), \
             patch(MODULE + ".screen_fast_shortlist") as screen:
            result = review_pair(
                live, (NS(operation_id="B01"),), {}, object(),
                pinned={}, weights={}, backgauge_model=None,
                trace=lambda name, **data: events.append((name, data)))
        self.assertEqual(result.status, "TIME_BUDGET_UNVERIFIED")
        self.assertIs(result.fast_report, report)
        screen.assert_not_called()
        self.assertIn("FAST_NO_CANDIDATE_CLASSIFIED",
                      [name for name, _ in events])

    def test_sampled_clear_ranks_before_potential_interference(self):
        candidate = NS(estimated_cost=10)
        self.assertLess(PairFastReview("SAMPLED_2D_TOOLS_ONLY", candidate).rank(),
                        PairFastReview("NEEDS_3D_REVIEW", NS(estimated_cost=1)).rank())
        self.assertLess(PairFastReview("NEEDS_3D_REVIEW").rank(),
                        PairFastReview("POTENTIAL_2D_INTERFERENCE", NS(estimated_cost=1)).rank())
        self.assertLess(PairFastReview("NOT_CHECKED").rank(), PairFastReview("ERROR").rank())


    def test_unverified_tool_maps_are_ranked_by_clear_sequence_prefix(self):
        from freecad.bendseq.core.kinematics2d.operation_tooling_optimizer import (
            OperationToolCandidate, optimize_operation_tooling,
        )
        operation = NS(operation_id="B01", bend_id="B01")
        assignment = NS(is_manual=False, bend_id="B01")
        book = NS(get=lambda _operation_id: assignment)
        shorter = OperationToolCandidate(
            "B01", "P_SHORT", "D1", local_score=0.0, payload=object(),
        )
        longer = OperationToolCandidate(
            "B01", "P_LONG", "D1", local_score=2.0, payload=object(),
        )

        def review(mapping):
            prefix = 0 if mapping["B01"].punch_tool_id == "P_SHORT" else 1
            report = NS(screen_report=NS(
                checks=(NS(clear_prefix_steps=prefix),),
                ranked_indices=(0,),
            ))
            return "NEEDS_3D_REVIEW", report

        result = optimize_operation_tooling(
            (operation,), book, {"B01": (shorter, longer)},
            review=review, beam_width=4, budget_s=2.0,
        )
        self.assertEqual(
            result.plans[0].assignments[0].punch_tool_id, "P_LONG",
        )

    def test_optimizer_retries_tooling_on_the_exact_2d_blocked_operation(self):
        from freecad.bendseq.core.kinematics2d.operation_tooling_optimizer import (
            OperationToolCandidate, optimize_operation_tooling,
        )
        operations = tuple(
            NS(operation_id=key, bend_id=key)
            for key in ("B01", "B02", "B03")
        )
        assignments = {
            op.operation_id: NS(is_manual=False, bend_id=op.bend_id)
            for op in operations
        }
        book = NS(get=lambda key: assignments[key])

        def candidate(operation_id, punch_id, die_id, score):
            return OperationToolCandidate(
                operation_id, punch_id, die_id, local_score=score,
                payload=NS(plan={"status": "ASSEMBLY_CANDIDATE_UNVERIFIED"}),
            )

        candidates = {
            "B01": (
                candidate("B01", "P1A", "D1A", 0.0),
                candidate("B01", "P1B", "D1B", 0.1),
            ),
            "B02": (
                candidate("B02", "P2A", "D2A", 0.0),
                candidate("B02", "P2B", "D2B", 0.1),
            ),
            "B03": (
                candidate("B03", "P3_BAD", "D3_BAD", 0.0),
                candidate("B03", "P3_GOOD", "D3_GOOD", 1.0),
            ),
        }
        reviewed_maps = []

        def review(mapping):
            reviewed_maps.append({
                key: value.punch_tool_id for key, value in mapping.items()
            })
            if mapping["B03"].punch_tool_id == "P3_BAD":
                screen = NS(
                    checks=(NS(
                        clear_prefix_steps=2,
                        failed_transition=(3, "B03", False),
                    ),),
                    ranked_indices=(0,),
                )
                return "NEEDS_3D_REVIEW", NS(screen_report=screen)
            screen = NS(
                checks=(NS(clear_prefix_steps=3, failed_transition=None),),
                ranked_indices=(0,),
            )
            return "SAMPLED_2D_TOOLS_ONLY", NS(screen_report=screen)

        result = optimize_operation_tooling(
            operations, book, candidates, review=review,
            beam_width=4, max_results=4, budget_s=2.0,
        )
        self.assertTrue(any(row["B03"] == "P3_GOOD" for row in reviewed_maps))
        self.assertEqual(result.plans[0].status, "SAMPLED_2D_TOOLS_ONLY")
        self.assertEqual(result.plans[0].as_mapping()["B03"].punch_tool_id, "P3_GOOD")

    def test_fallback_only_without_current_sampled_clear(self):
        from freecad.bendseq.core.kinematics2d.auto_tool_fast_review import library_fallback_reason
        self.assertIsNone(library_fallback_reason(have_tools=True,candidate_count=2,
            screen=NS(checks=[NS(status="POTENTIAL_2D_INTERFERENCE"),NS(status="SAMPLED_2D_TOOLS_ONLY")])))
        self.assertEqual(library_fallback_reason(have_tools=True,candidate_count=1,
            screen=NS(checks=[NS(status="BUDGET_EXCEEDED")])), "NO_CURRENT_SAMPLED_CLEAR_CANDIDATE")
        self.assertEqual(library_fallback_reason(have_tools=True,candidate_count=0),"NO_CURRENT_FAST_CANDIDATES")
        self.assertEqual(library_fallback_reason(have_tools=True,candidate_count=2,screen=None),
                         "CURRENT_2D_UNAVAILABLE")
        self.assertEqual(library_fallback_reason(have_tools=False,candidate_count=2),"CURRENT_TOOLING_MISSING")

    def test_existing_sequence_is_replayed_before_new_fast_search(self):
        live=NS(graph=object(),fixed_panel="P0")
        ops=(NS(operation_id="B01"),)
        seed=NS(operation_ids=("B01",),orientations=lambda:{"B01":False},estimated_cost=1)
        blocked_pin=NS(operation_ids=("B01",),orientations=lambda:{"B01":True},estimated_cost=0)
        screen=Mock(ranked_indices=(0,),checks=(NS(status="SAMPLED_2D_TOOLS_ONLY"),))
        with patch(MODULE+".FoldState"),patch(MODULE+".search_fast_candidates") as search, \
             patch(MODULE+".screen_fast_shortlist",return_value=screen) as check:
            result=review_pair(live,ops,{},object(),pinned={"B01":False},weights={},
                backgauge_model=None,seed_candidates=(blocked_pin,seed,seed))
        search.assert_not_called()
        self.assertEqual(check.call_args.args[2],(seed,))
        self.assertIs(result.candidate,seed)

    def test_failed_seed_triggers_fresh_search(self):
        live=NS(graph=object(),fixed_panel="P0")
        ops=(NS(operation_id="B01"),)
        seed=NS(operation_ids=("B01",),orientations=lambda:{"B01":False},estimated_cost=1)
        fresh=NS(estimated_cost=3)
        failed=Mock(ranked_indices=(0,),checks=(NS(status="POTENTIAL_2D_INTERFERENCE"),))
        clear=Mock(ranked_indices=(0,),checks=(NS(status="SAMPLED_2D_TOOLS_ONLY"),))
        with patch(MODULE+".FoldState"),patch(MODULE+".search_fast_candidates",return_value=Mock(candidates=(fresh,))) as search, \
             patch(MODULE+".screen_fast_shortlist",side_effect=(failed,clear)):
            result=review_pair(live,ops,{},object(),pinned={},weights={},backgauge_model=None,
                seed_candidates=(seed,))
        search.assert_called_once()
        self.assertIs(result.candidate,fresh)

    def test_ranked_seed_extraction_is_safe_when_screen_is_missing_or_invalid(self):
        candidates = ("A", "B")
        self.assertEqual(ranked_seed_candidates(None, candidates), ())
        self.assertEqual(ranked_seed_candidates(
            NS(ranked_indices=(1, 0)), candidates), ("B", "A"))
        self.assertEqual(ranked_seed_candidates(
            NS(ranked_indices=(2,)), candidates), ())
        self.assertEqual(ranked_seed_candidates(
            NS(ranked_indices=(True,)), candidates), ())

    def test_empty_seed_screen_does_not_abort_fresh_fast_search(self):
        live = NS(graph=object(), fixed_panel="P0")
        ops = (NS(operation_id="B01"),)
        seed = NS(operation_ids=("B01",), orientations=lambda: {"B01": False}, estimated_cost=1)
        fresh = NS(estimated_cost=2)
        empty = Mock(ranked_indices=(), checks=())
        clear = Mock(ranked_indices=(0,), checks=(NS(status="SAMPLED_2D_TOOLS_ONLY"),))
        with (
            patch(MODULE + ".FoldState"),
            patch(MODULE + ".search_fast_candidates", return_value=Mock(candidates=(fresh,))) as search,
            patch(MODULE + ".screen_fast_shortlist", side_effect=(empty, clear)),
        ):
            result = review_pair(live, ops, {}, object(), pinned={}, weights={},
                                 backgauge_model=None, seed_candidates=(seed,))
        search.assert_called_once()
        self.assertIs(result.candidate, fresh)
        self.assertEqual(result.status, "SAMPLED_2D_TOOLS_ONLY")

    def test_empty_fresh_screen_is_budget_limited_not_exception(self):
        live = NS(graph=object(), fixed_panel="P0")
        report = Mock(candidates=(NS(estimated_cost=1),))
        empty = Mock(ranked_indices=(), checks=())
        with (
            patch(MODULE + ".FoldState"),
            patch(MODULE + ".search_fast_candidates", return_value=report),
            patch(MODULE + ".screen_fast_shortlist", return_value=empty),
        ):
            result = review_pair(live, (NS(operation_id="B01"),), {}, object(),
                                 pinned={}, weights={}, backgauge_model=None)
        self.assertEqual(result.status, "BUDGET_EXCEEDED")
        self.assertIsNone(result.candidate)
        self.assertIs(result.screen_report, empty)
