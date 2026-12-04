"""Tests for the FoldState-backed bidirectional planar adapter."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d.preliminary_screening import ScreeningDecision
from freecad.bendseq.core.kinematics2d.bidirectional_planar_adapter import (
    BidirectionalPlanarStatus,
    search_bend_sequences_bidirectional_2d,
)


class _FoldState:
    def __init__(self, bend_ids):
        self.bends = {
            bid: SimpleNamespace(angle_deg=90.0, bend_zone=None)
            for bid in bend_ids
        }
        self.angles = {bid: 0.0 for bid in bend_ids}
        self.transforms = {"panel": object()}

    def reset_all(self):
        self.angles = {bid: 0.0 for bid in self.bends}

    def set_angle(self, bend_id, angle):
        self.angles[bend_id] = float(angle)


class BidirectionalPlanarAdapterTests(unittest.TestCase):
    def make_session(self, bend_ids=("A", "B", "C")):
        state = _FoldState(bend_ids)
        session = SimpleNamespace(
            fold_state=state,
            panel_vertices_xy={"panel": ((0, 0), (100, 0), (100, 50))},
            bend_order=tuple(bend_ids),
        )
        return session

    def patch_screeners(self, stage_b_side_effect):
        stage_a = SimpleNamespace(
            decision=ScreeningDecision.CONTINUE_TO_3D,
            stage="STAGE_A_PREVIEW",
            reason="stage_a_ok",
        )
        stage_b = SimpleNamespace(
            stage="STAGE_B_PREVIEW",
            reason="stage_b_ok",
            sampled_phases=("APPROACH", "BENDING", "BOTTOM", "RETRACT"),
            contact_statuses=("CLEAR", "CLEAR", "CLEAR", "CLEAR"),
            backgauge_checked=False,
            timing_ms=(),
            diagnostic_findings=(),
            touch_summary=(),
            station_reports=(),
        )
        return (
            patch(
                "freecad.bendseq.core.kinematics2d.bidirectional_planar_adapter."
                "screen_candidate_stage_a",
                return_value=stage_a,
            ),
            patch(
                "freecad.bendseq.core.kinematics2d.bidirectional_planar_adapter."
                "screen_candidate_stage_b",
                side_effect=stage_b_side_effect or (lambda *a, **k: stage_b),
            ),
            patch(
                "freecad.bendseq.core.kinematics2d.bidirectional_planar_adapter."
                "_classify_step",
                side_effect=lambda report: report,
            ),
            patch(
                "freecad.bendseq.core.kinematics2d.bidirectional_planar_adapter."
                "compute_workpiece_machine_setup",
                return_value=SimpleNamespace(is_complete=True),
            ),
            patch(
                "freecad.bendseq.core.kinematics2d.bidirectional_planar_adapter."
                "_setup_with_scored_tool_lengths",
                side_effect=lambda setup, *a: setup,
            ),
        )

    def test_search_uses_real_predecessor_screening_and_forward_replay(self):
        session = self.make_session()
        tooling = object()

        def classify(report):
            return report

        def stage_b(state, bend_id, *_args, **_kwargs):
            completed = {bid for bid, angle in state.angles.items() if angle > 0}
            # The directed transition A -> B is blocked, but B -> A is clear.
            report = SimpleNamespace(
                stage="STAGE_B_PREVIEW",
                reason="blocked A then B" if completed == {"A"} and bend_id == "B" else "clear",
                sampled_phases=("APPROACH", "BENDING", "BOTTOM", "RETRACT"),
                contact_statuses=("CLEAR",) * 4,
                backgauge_checked=False,
                timing_ms=(),
                diagnostic_findings=(),
                touch_summary=(),
                station_reports=(),
            )
            return report

        patches = self.patch_screeners(stage_b)
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            # _classify_step normally interprets the full Stage B report.
            with patch(
                "freecad.bendseq.core.kinematics2d.bidirectional_planar_adapter."
                "_classify_step",
                side_effect=lambda report: (
                    "2D_INTERFERENCE" if report.reason == "blocked A then B"
                    else "SAMPLED_2D_CLEAR_OR_TOUCH"
                ),
            ):
                result = search_bend_sequences_bidirectional_2d(
                    session, tooling, max_search_time_s=5.0,
                )

        self.assertIn(
            result.status,
            (BidirectionalPlanarStatus.FOUND, BidirectionalPlanarStatus.UNVERIFIED),
        )
        self.assertTrue(result.sequence)
        self.assertEqual(set(result.sequence), {"A", "B", "C"})
        self.assertFalse(
            any(
                result.sequence[i:i + 2] == ("A", "B")
                for i in range(len(result.sequence) - 1)
            )
        )
        self.assertEqual(len(result.steps), 3)
        self.assertTrue(result.search)
        self.assertGreater(result.search.expanded_backward, 0)

    def test_without_backgauge_support_plane_matches_existing_2d_search(self):
        session = self.make_session(("A", "B"))
        for bend in session.fold_state.bends.values():
            bend.bend_zone = SimpleNamespace(outer_radius_mm=8.0)
        stage_a, stage_b, classify, setup, scored = self.patch_screeners(None)
        with stage_a, stage_b, setup as setup_mock, scored:
            with patch(
                "freecad.bendseq.core.kinematics2d.bidirectional_planar_adapter."
                "_classify_step",
                return_value="SAMPLED_2D_CLEAR_OR_TOUCH",
            ):
                result = search_bend_sequences_bidirectional_2d(
                session, object(), max_search_time_s=5.0,
            )
        self.assertTrue(result.search)
        self.assertTrue(setup_mock.call_args_list)
        self.assertTrue(all(
            call.kwargs.get("support_plane_zm") == 0.0
            for call in setup_mock.call_args_list
        ))

    def test_proven_planar_interference_can_exhaust_graph(self):
        session = self.make_session(("A", "B"))
        tooling = object()
        stage_a, stage_b, classify, setup, scored = self.patch_screeners(None)
        with stage_a, stage_b, classify, setup, scored:
            with patch(
                "freecad.bendseq.core.kinematics2d.bidirectional_planar_adapter."
                "_classify_step",
                return_value="2D_INTERFERENCE",
            ):
                result = search_bend_sequences_bidirectional_2d(
                    session, tooling, max_search_time_s=5.0,
                )
        self.assertEqual(result.status, BidirectionalPlanarStatus.NO_PATH)
        self.assertFalse(result.sequence)

    def test_section_finding_requiring_3d_is_retained_as_unverified(self):
        session = self.make_session(("A", "B"))
        tooling = object()

        def stage_b_requires_3d(*_args, **_kwargs):
            return SimpleNamespace(
                stage="STAGE_B_SECTION_REQUIRES_3D",
                reason="2d_section_finding_requires_3d_validation:APPROACH:P01:proper_material_boundary_crossing",
                sampled_phases=("APPROACH", "BENDING", "BOTTOM", "RETRACT"),
                contact_statuses=(),
                backgauge_checked=False,
                timing_ms=(),
                diagnostic_findings=(),
                touch_summary=(),
                station_reports=(),
            )

        stage_a, stage_b, classify, setup, scored = self.patch_screeners(
            stage_b_requires_3d,
        )
        with stage_a, stage_b, setup, scored:
            with patch(
                "freecad.bendseq.core.kinematics2d.bidirectional_planar_adapter."
                "_classify_step",
                return_value="2D_INTERFERENCE",
            ):
                result = search_bend_sequences_bidirectional_2d(
                    session, tooling, max_search_time_s=5.0,
                )

        self.assertEqual(result.status, BidirectionalPlanarStatus.UNVERIFIED)
        self.assertEqual(set(result.sequence), {"A", "B"})
        self.assertTrue(all(step.evidence == "UNVERIFIED_2D" for step in result.steps))

    def test_unknown_transitions_are_retained_but_candidate_is_unverified(self):
        session = self.make_session(("A", "B"))
        tooling = object()
        stage_a, stage_b, classify, setup, scored = self.patch_screeners(None)
        with stage_a, stage_b, classify, setup, scored:
            with patch(
                "freecad.bendseq.core.kinematics2d.bidirectional_planar_adapter."
                "_classify_step",
                return_value="UNVERIFIED_2D",
            ):
                result = search_bend_sequences_bidirectional_2d(
                    session, tooling, max_search_time_s=5.0,
                )
        self.assertEqual(result.status, BidirectionalPlanarStatus.UNVERIFIED)
        self.assertEqual(set(result.sequence), {"A", "B"})
        diagnostics = result.to_dict()
        self.assertIn("transition_cache_hits", diagnostics)
        self.assertGreaterEqual(diagnostics["stage_a_seconds"], 0.0)
        self.assertGreaterEqual(diagnostics["stage_b_seconds"], 0.0)


if __name__ == "__main__":
    unittest.main()
