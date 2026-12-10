import unittest
from types import SimpleNamespace as NS

from freecad.bendseq.core.kinematics2d.fast_bfm_beam_search import FastCandidate
from freecad.bendseq.core.kinematics2d.fast_shortlist_screening import screen_fast_shortlist


class FakeFoldState:
    def __init__(self):
        self.angles = {}
        self.transforms = {}

    def reset_all(self):
        self.angles.clear()
        self.transforms.clear()

    def set_angle(self, bend_id, angle):
        self.angles[bend_id] = angle


class PerOperationShortlistScreeningTests(unittest.TestCase):
    def setUp(self):
        self.operations = (
            NS(operation_id="B01", bend_id="B01", kind="SINGLE", target_angle_deg=90.0),
            NS(operation_id="B02", bend_id="B02", kind="SINGLE", target_angle_deg=-90.0),
        )
        self.candidate = FastCandidate(
            operation_ids=("B01", "B02"),
            orientation_by_operation=(("B01", False), ("B02", True)),
            estimated_cost=1.0,
            proximity_risk=0.0,
        )
        self.tools = {
            "B01": NS(punch=NS(tool_id="P1", punch_reversed=False),
                      die=NS(tool_id="D1"), tool_assembly=None,
                      match_active_bend_length=False),
            "B02": NS(punch=NS(tool_id="P2", punch_reversed=True),
                      die=NS(tool_id="D2"), tool_assembly=None,
                      match_active_bend_length=False),
        }

    def test_probe_receives_the_tooling_assigned_to_each_operation(self):
        state = FakeFoldState()
        seen = []

        def probe(fold_state, operation, reverse, tooling, outlines, deadline):
            seen.append((operation.operation_id, tooling.punch.tool_id, tooling.die.tool_id))
            return "SAMPLED_2D_TOOLS_GAUGE_CLEAR", "test_clear"

        report = screen_fast_shortlist(
            state, self.operations, (self.candidate,), {"P0": ((0, 0), (1, 0), (0, 1))},
            None, tooling_by_operation=self.tools, probe=probe, budget_seconds=1.0,
        )
        self.assertEqual(seen, [("B01", "P1", "D1"), ("B02", "P2", "D2")])
        self.assertEqual(report.checks[0].status, "SAMPLED_2D_TOOLS_GAUGE_CLEAR")
        self.assertEqual(
            report.checks[0].to_dict()["score_breakdown"]["estimated_cost"], 1.0,
        )
        self.assertEqual(state.angles, {})
        self.assertEqual(state.transforms, {})

    def test_cache_identity_includes_operation_tool_pair(self):
        state = FakeFoldState()
        seen = []

        def probe(fold_state, operation, reverse, tooling, outlines, deadline):
            seen.append((operation.operation_id, tooling.punch.tool_id))
            return "SAMPLED_2D_TOOLS_GAUGE_CLEAR", "test_clear"

        cache = {}
        first = dict(self.tools)
        second = dict(self.tools)
        second["B01"] = NS(
            punch=NS(tool_id="P9", punch_reversed=False), die=NS(tool_id="D9"),
            tool_assembly=None, match_active_bend_length=False,
        )
        second["B02"] = NS(
            punch=NS(tool_id="P3", punch_reversed=True), die=NS(tool_id="D3"),
            tool_assembly=None, match_active_bend_length=False,
        )
        screen_fast_shortlist(
            state, self.operations, (self.candidate,), {"P0": ((0, 0), (1, 0), (0, 1))},
            None, tooling_by_operation=first, probe=probe, transition_cache=cache,
            budget_seconds=1.0,
        )
        screen_fast_shortlist(
            state, self.operations, (self.candidate,), {"P0": ((0, 0), (1, 0), (0, 1))},
            None, tooling_by_operation=second, probe=probe, transition_cache=cache,
            budget_seconds=1.0,
        )
        self.assertEqual(seen, [
            ("B01", "P1"), ("B02", "P2"),
            ("B01", "P9"), ("B02", "P3"),
        ])

    def test_2d_interference_is_retained_as_needing_3d_review(self):
        state = FakeFoldState()

        def probe(fold_state, operation, reverse, tooling, outlines, deadline):
            if operation.operation_id == "B01":
                return "SAMPLED_2D_TOOLS_GAUGE_CLEAR", "clear"
            return "NEEDS_3D_REVIEW", "section_hit:panel:P05"

        report = screen_fast_shortlist(
            state, self.operations, (self.candidate,),
            {"P0": ((0, 0), (1, 0), (0, 1))}, None,
            tooling_by_operation=self.tools, probe=probe, budget_seconds=1.0,
        )
        check = report.checks[0]
        self.assertEqual(check.status, "NEEDS_3D_REVIEW")
        self.assertEqual(check.clear_prefix_steps, 1)
        self.assertIn("B02:reverse_axis=True", check.first_issue)
        self.assertEqual(check.failed_transition[1], "B02")

    def test_2d_review_feedback_remains_available_to_fast_recovery(self):
        from freecad.bendseq.core.kinematics2d.fast_collision_gate import coarse_tool_gate
        from freecad.bendseq.core.kinematics2d.fast_multiside_feedback import (
            transition_feedback_penalties,
        )
        check = NS(
            status="NEEDS_3D_REVIEW",
            failed_transition=(1, "B02", True),
            first_issue=(
                "B02:reverse_axis=True:tool=PUNCH;phase=BENDING;"
                "component=P05;contact=proper_material_boundary_crossing"
            ),
        )
        screen = NS(checks=(check,))
        gate = coarse_tool_gate(screen)
        self.assertEqual(gate.forbidden_transitions, ((1, "B02", True),))
        self.assertEqual(
            transition_feedback_penalties(screen), {(1, "B02", True): 1500.0},
        )

    def test_mapping_must_cover_every_operation(self):
        with self.assertRaisesRegex(ValueError, "cover every operation"):
            screen_fast_shortlist(
                FakeFoldState(), self.operations, (self.candidate,),
                {"P0": ((0, 0), (1, 0), (0, 1))}, None,
                tooling_by_operation={"B01": self.tools["B01"]},
                probe=lambda *args: ("SAMPLED_2D_TOOLS_GAUGE_CLEAR", ""),
                budget_seconds=1.0,
            )


if __name__ == "__main__":
    unittest.main()
