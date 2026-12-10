import unittest
from types import SimpleNamespace

from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
    BendToolAssignment, BendToolAssignmentBook,
)
from freecad.bendseq.core.kinematics2d.operation_tooling_optimizer import (
    OperationToolCandidate, OperationToolPlan, apply_operation_tool_plan,
    optimize_operation_tooling,
)


class PerOperationToolingOptimizerTests(unittest.TestCase):
    def setUp(self):
        self.operations = (
            SimpleNamespace(operation_id="B01", bend_id="B01"),
            SimpleNamespace(operation_id="B02", bend_id="B02"),
            SimpleNamespace(operation_id="B03", bend_id="B03"),
        )
        self.book = BendToolAssignmentBook(
            BendToolAssignment(op.operation_id, op.bend_id)
            for op in self.operations
        )

    def candidate(self, op, punch, die, score=0.0, reversed=False):
        return OperationToolCandidate(op, punch, die, reversed, score)

    def test_auto_rows_can_choose_different_pairs_independently(self):
        candidates = {
            "B01": (self.candidate("B01", "P1", "D1"),),
            "B02": (self.candidate("B02", "P2", "D2"),),
            "B03": (self.candidate("B03", "P1", "D1"),),
        }
        seen = []
        result = optimize_operation_tooling(
            self.operations, self.book, candidates,
            review=lambda mapping: (seen.append(mapping) or "SAMPLED_NO_COLLISION"),
        )
        self.assertEqual(len(result.plans), 1)
        plan = result.plans[0]
        self.assertEqual(
            [item.pair_key[:2] for item in plan.assignments],
            [("P1", "D1"), ("P2", "D2"), ("P1", "D1")],
        )
        self.assertEqual(len(seen), 1)

    def test_manual_rows_are_pinned_and_not_replaced(self):
        self.book.set(
            BendToolAssignment("B02", "B02").with_manual_pair("PM", "DM")
        )
        candidates = {
            op.operation_id: (
                self.candidate(op.operation_id, "PA", "DA"),
                self.candidate(op.operation_id, "PB", "DB", 1.0),
            )
            for op in self.operations
        }
        result = optimize_operation_tooling(
            self.operations, self.book, candidates,
            review=lambda mapping: "SAMPLED_NO_COLLISION",
        )
        for plan in result.plans:
            self.assertEqual(plan.as_mapping()["B02"].pair_key[:2], ("PM", "DM"))

    def test_single_die_choice_uses_full_sequence_quality_not_tool_name(self):
        candidates = {
            op.operation_id: (
                OperationToolCandidate(
                    op.operation_id, "PUNCH_ALPHA", "DIE_ALPHA", local_score=2.0,
                ),
                OperationToolCandidate(
                    op.operation_id, "PUNCH_BETA", "DIE_BETA", local_score=0.0,
                ),
            )
            for op in self.operations
        }

        def review(mapping):
            die_ids = {item.die_tool_id for item in mapping.values()}
            if len(die_ids) != 1:
                return "CONFIRMED_COLLISION"
            # DIE_ALPHA has the better complete FAST result despite its worse
            # local inventory score. Tool IDs and nominal openings are irrelevant.
            cost = 1.0 if die_ids == {"DIE_ALPHA"} else 5.0
            report = SimpleNamespace(candidate=SimpleNamespace(
                estimated_cost=cost, proximity_risk=0.1,
            ))
            return "SAMPLED_NO_COLLISION", report

        result = optimize_operation_tooling(
            self.operations, self.book, candidates,
            review=review, beam_width=32, max_results=10,
        )
        self.assertTrue(result.plans)
        self.assertEqual(
            {item.die_tool_id for item in result.plans[0].assignments},
            {"DIE_ALPHA"},
        )

    def test_manual_die_is_reused_by_auto_rows_when_feasible(self):
        self.book.set(
            BendToolAssignment("B02", "B02").with_manual_pair("PM", "DM")
        )
        candidates = {
            "B01": (
                self.candidate("B01", "P1", "D_OTHER", score=0.0),
                self.candidate("B01", "P1", "DM", score=1.0),
            ),
            "B03": (
                self.candidate("B03", "P3", "D_OTHER", score=0.0),
                self.candidate("B03", "P3", "DM", score=1.0),
            ),
        }
        result = optimize_operation_tooling(
            self.operations, self.book, candidates,
            review=lambda mapping: "SAMPLED_NO_COLLISION",
        )
        self.assertTrue(result.plans)
        self.assertEqual(
            {item.die_tool_id for item in result.plans[0].assignments},
            {"DM"},
        )
        self.assertEqual(
            result.plans[0].as_mapping()["B02"].pair_key[:2],
            ("PM", "DM"),
        )

    def test_uses_minimum_number_of_dies_when_no_single_die_covers_all(self):
        candidates = {
            "B01": (
                OperationToolCandidate(
                    "B01", "PUNCH_BETA", "DIE_BETA", local_score=0.0,
                ),
            ),
            "B02": (
                OperationToolCandidate(
                    "B02", "PUNCH_ALPHA", "DIE_ALPHA", local_score=0.0,
                ),
            ),
            "B03": (
                OperationToolCandidate(
                    "B03", "PUNCH_BETA", "DIE_BETA", local_score=0.0,
                ),
                OperationToolCandidate(
                    "B03", "PUNCH_ALPHA", "DIE_ALPHA", local_score=0.0,
                ),
            ),
        }
        result = optimize_operation_tooling(
            self.operations, self.book, candidates,
            review=lambda mapping: "SAMPLED_NO_COLLISION",
            beam_width=32, max_results=10,
        )
        self.assertTrue(result.plans)
        self.assertEqual(
            {item.die_tool_id for item in result.plans[0].assignments},
            {"DIE_BETA", "DIE_ALPHA"},
        )
        self.assertTrue(all(
            len({item.die_tool_id for item in plan.assignments}) == 2
            for plan in result.plans
        ))

    def test_manual_row_without_pair_fails_closed(self):
        self.book.set(BendToolAssignment("B02", "B02").with_manual_mode())
        with self.assertRaisesRegex(ValueError, "MANUAL mode"):
            optimize_operation_tooling(
                self.operations, self.book,
                {"B01": (self.candidate("B01", "P1", "D1"),)},
                review=lambda mapping: "SAMPLED_NO_COLLISION",
            )

    def test_tool_change_and_flip_penalties_affect_ranking(self):
        candidates = {
            "B01": (self.candidate("B01", "P1", "D1"),),
            "B02": (
                self.candidate("B02", "P1", "D1", score=0.2),
                self.candidate("B02", "P2", "D2", score=0.0, reversed=True),
            ),
        }
        result = optimize_operation_tooling(
            self.operations[:2], self.book, candidates,
            review=lambda mapping: "SAMPLED_NO_COLLISION",
            tool_change_weight=2.0, flip_weight=1.0,
        )
        self.assertEqual(result.plans[0].as_mapping()["B02"].pair_key[:2], ("P1", "D1"))

    def test_clear_plan_ranks_ahead_of_lower_cost_collision(self):
        candidates = {
            "B01": (
                self.candidate("B01", "P1", "D1", 0.0),
                self.candidate("B01", "P2", "D2", 5.0),
            ),
            "B02": (self.candidate("B02", "P1", "D1"),),
            "B03": (self.candidate("B03", "P1", "D1"),),
        }
        def review(mapping):
            return "CONFIRMED_COLLISION" if mapping["B01"].punch_tool_id == "P1" else "SAMPLED_NO_COLLISION"
        result = optimize_operation_tooling(
            self.operations, self.book, candidates, review=review,
        )
        self.assertEqual(result.plans[0].status, "SAMPLED_NO_COLLISION")
        self.assertEqual(result.plans[0].as_mapping()["B01"].punch_tool_id, "P2")

    def test_returns_at_most_ten_ranked_plans(self):
        candidates = {
            "B01": tuple(self.candidate("B01", f"P{i}", f"D{i}", i) for i in range(5)),
            "B02": tuple(self.candidate("B02", f"P{i}", f"D{i}", i) for i in range(5)),
            "B03": tuple(self.candidate("B03", f"P{i}", f"D{i}", i) for i in range(5)),
        }
        result = optimize_operation_tooling(
            self.operations, self.book, candidates,
            review=lambda mapping: "NOT_CHECKED", max_results=10, beam_width=40,
        )
        self.assertLessEqual(len(result.plans), 10)
        self.assertEqual(len(result.plans), 10)

    def test_apply_plan_persists_pair_and_its_own_segment_plan(self):
        plan_data = {
            "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
            "required_mm": 250.0,
            "punch_segments": [{"start_x_mm": -125.0, "end_x_mm": 125.0}],
            "die_segments": [{"start_x_mm": -125.0, "end_x_mm": 125.0}],
            "clamps": {
                "centers_mm": [-80.0, 80.0],
                "width_mm": 25.0,
                "proposed_reposition": False,
            },
        }
        candidate = OperationToolCandidate(
            "B01", "P1", "D1", payload=SimpleNamespace(plan=plan_data),
        )
        other = OperationToolCandidate(
            "B02", "P2", "D2", payload=SimpleNamespace(plan=plan_data),
        )
        third = OperationToolCandidate(
            "B03", "P3", "D3", payload=SimpleNamespace(plan=plan_data),
        )
        reviewed = OperationToolPlan(
            (candidate, other, third), "SAMPLED_NO_COLLISION", 0.0,
        )
        identities = {
            "B01": "identity-1", "B02": "identity-2", "B03": "identity-3",
        }
        applied = apply_operation_tool_plan(
            self.book, reviewed, tooling_identities=identities,
        )
        self.assertEqual(len(applied), 3)
        first = self.book.get("B01")
        second = self.book.get("B02")
        self.assertEqual(first.punch_tool_id, "P1")
        self.assertEqual(first.die_tool_id, "D1")
        self.assertEqual(first.segment_plan, plan_data)
        self.assertEqual(first.tooling_identity, "identity-1")
        self.assertEqual(first.status.value, "UNVERIFIED")
        self.assertIn("native Mesh review remains required", first.reason)
        self.assertEqual(second.segment_plan, plan_data)
        self.assertEqual(second.tooling_identity, "identity-2")
        self.assertEqual(self.book.get("B03").tooling_identity, "identity-3")

    def test_apply_plan_preserves_manual_rows(self):
        manual = self.book.get("B02").with_manual_pair("PM", "DM")
        self.book.set(manual)
        plan_data = {
            "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
            "required_mm": 250.0,
            "punch_segments": [{"start_x_mm": -125.0, "end_x_mm": 125.0}],
            "die_segments": [{"start_x_mm": -125.0, "end_x_mm": 125.0}],
            "clamps": {
                "centers_mm": [-80.0, 80.0],
                "width_mm": 25.0,
                "proposed_reposition": False,
            },
        }
        candidates = (
            OperationToolCandidate(
                "B01", "P1", "D1", payload=SimpleNamespace(plan=plan_data),
            ),
            OperationToolCandidate("B02", "PM", "DM", payload={"mode": "MANUAL"}),
            OperationToolCandidate(
                "B03", "P3", "D3", payload=SimpleNamespace(plan=plan_data),
            ),
        )
        reviewed = OperationToolPlan(candidates, "SAMPLED_NO_COLLISION", 0.0)
        apply_operation_tool_plan(
            self.book, reviewed,
            tooling_identities={"B01": "id-1", "B03": "id-3"},
        )
        self.assertEqual(self.book.get("B02").mode.value, "MANUAL")
        self.assertEqual(self.book.get("B02").punch_tool_id, "PM")
        self.assertEqual(self.book.get("B02").die_tool_id, "DM")

    def test_apply_rejects_non_clear_plan_without_mutation(self):
        before = self.book.to_dict()
        candidate = OperationToolCandidate(
            "B01", "P1", "D1",
            payload=SimpleNamespace(plan={"status": "ASSEMBLY_CANDIDATE_UNVERIFIED"}),
        )
        reviewed = OperationToolPlan((candidate,), "CONFIRMED_COLLISION", 0.0)
        with self.assertRaisesRegex(ValueError, "sampled-clear"):
            apply_operation_tool_plan(
                self.book, reviewed, tooling_identities={"B01": "id"},
            )
        self.assertEqual(self.book.to_dict(), before)

    def test_apply_rejects_incomplete_plan_atomically(self):
        before = self.book.to_dict()
        plan_data = {
            "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
            "required_mm": 250.0,
            "punch_segments": [{"start_x_mm": -125.0, "end_x_mm": 125.0}],
            "die_segments": [{"start_x_mm": -125.0, "end_x_mm": 125.0}],
            "clamps": {
                "centers_mm": [-80.0, 80.0],
                "width_mm": 25.0,
                "proposed_reposition": False,
            },
        }
        candidate = OperationToolCandidate(
            "B01", "P1", "D1", payload=SimpleNamespace(plan=plan_data),
        )
        reviewed = OperationToolPlan((candidate,), "SAMPLED_NO_COLLISION", 0.0)
        with self.assertRaisesRegex(ValueError, "every operation"):
            apply_operation_tool_plan(
                self.book, reviewed, tooling_identities={"B01": "id"},
            )
        self.assertEqual(self.book.to_dict(), before)

    def test_targeted_retry_at_review_limit_does_not_pop_empty_queue(self):
        operations = self.operations[:]
        candidates = {
            "B01": (
                self.candidate("B01", "P1", "D1", score=0.0),
                self.candidate("B01", "P2", "D2", score=1.0),
            ),
            "B02": (self.candidate("B02", "P1", "D1"),),
            "B03": (self.candidate("B03", "P1", "D1"),),
        }
        report = SimpleNamespace(
            screen_report=SimpleNamespace(
                checks=(SimpleNamespace(
                    clear_prefix_steps=1,
                    failed_transition=(1, "B01", False),
                ),),
                ranked_indices=(0,),
            ),
        )

        result = optimize_operation_tooling(
            operations, self.book, candidates,
            review=lambda mapping: ("NEEDS_3D_REVIEW", report),
            beam_width=1, max_results=1,
        )

        self.assertEqual(result.examined, 1)
        self.assertEqual(len(result.plans), 1)
        self.assertEqual(result.plans[0].status, "NEEDS_3D_REVIEW")

    def test_incomplete_candidate_list_does_not_fall_back_to_global_pair(self):
        candidates = {"B01": (self.candidate("B01", "P1", "D1"),)}
        with self.assertRaisesRegex(ValueError, "B02.*no compatible"):
            optimize_operation_tooling(
                self.operations, self.book, candidates,
                review=lambda mapping: "SAMPLED_NO_COLLISION",
            )


if __name__ == "__main__":
    unittest.main()
