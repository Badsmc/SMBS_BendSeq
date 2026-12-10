import unittest
from types import SimpleNamespace
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
    BendToolAssignment, BendToolAssignmentBook,
)
from freecad.bendseq.core.kinematics2d.auto_tool_selection import BendRequirement, SelectionResult, ToolCandidate
from freecad.bendseq.core.kinematics2d.operation_tool_candidate_inventory import (
    build_operation_candidate_inventory,
)


class OperationToolCandidateInventoryTests(unittest.TestCase):
    def test_plans_each_auto_operation_against_its_own_bend_requirement(self):
        operations = (
            SimpleNamespace(operation_id="OP1", bend_id="B1", kind="SINGLE"),
            SimpleNamespace(operation_id="OP2", bend_id="B2", kind="SINGLE"),
        )
        requirements = {
            "B1": BendRequirement("B1", 120.0, 8.0, 2.0, 90.0),
            "B2": BendRequirement("B2", 640.0, 24.0, 2.0, 45.0),
        }
        book = BendToolAssignmentBook(
            BendToolAssignment(op.operation_id, op.bend_id) for op in operations
        )
        def candidate(punch, die, length):
            plan = {
                "punch_segments": [{"length_mm": length}],
                "die_segments": [{"length_mm": length}],
            }
            return ToolCandidate(punch, die, 12.0, plan, (), (0,), punch_reversed=False)
        calls = []
        def fake_shortlist(_catalog, bends, _clamps, **kwargs):
            calls.append((bends[0], kwargs))
            row = candidate("P" + bends[0].bend_id, "D" + bends[0].bend_id, bends[0].length_mm)
            return SelectionResult((row,), (), True, 1)
        with patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_candidate_inventory.shortlist",
            side_effect=fake_shortlist,
        ):
            result = build_operation_candidate_inventory(
                object(), operations, requirements, book, object(),
            )
        self.assertEqual([item[0].length_mm for item in calls], [120.0, 640.0])
        self.assertEqual(
            result.candidates_by_operation["OP1"][0].pair_key[:2], ("PB1", "DB1")
        )
        self.assertEqual(
            result.candidates_by_operation["OP2"][0].payload.plan["punch_segments"][0]["length_mm"],
            640.0,
        )
        self.assertTrue(result.complete)

    def test_virtual_continuous_mode_is_stamped_on_each_candidate_plan(self):
        operation = SimpleNamespace(operation_id="OP1", bend_id="B1", kind="SINGLE")
        book = BendToolAssignmentBook((BendToolAssignment("OP1", "B1"),))
        requirement = BendRequirement("B1", 300.0, 12.0, 2.0, 90.0)
        candidate = ToolCandidate(
            "P1", "D1", 12.0,
            {
                "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
                "layout_mode": "CONTINUOUS_TOOL_LENGTH",
                "punch_segments": [{"length_mm": 300.0}],
                "die_segments": [{"length_mm": 300.0}],
            },
            (), (0,),
        )
        with patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_candidate_inventory.shortlist",
            return_value=SelectionResult((candidate,), (), True, 1),
        ):
            result = build_operation_candidate_inventory(
                object(), (operation,), {"B1": requirement}, book, object(),
                ignore_segments=True,
                continuous_lengths={("punch", "P1"): 500.0, ("die", "D1"): 500.0},
                continuous_length_mode="VIRTUAL_ACTIVE_BEND",
                punch_orientation_defaults={"P1": False},
            )
        saved = result.candidates_by_operation["OP1"][0].payload.plan
        self.assertEqual(saved["continuous_length_mode"], "VIRTUAL_ACTIVE_BEND")

    def test_missing_library_default_orientation_rejects_candidate_without_guessing(self):
        operation = SimpleNamespace(operation_id="OP1", bend_id="B1", kind="SINGLE")
        book = BendToolAssignmentBook((BendToolAssignment("OP1", "B1"),))
        requirement = BendRequirement("B1", 300.0, 12.0, 2.0, 90.0)
        candidate = ToolCandidate(
            "P1", "D1", 12.0,
            {"status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
             "punch_segments": [{"length_mm": 300.0}],
             "die_segments": [{"length_mm": 300.0}]},
            (), (0,),
        )
        with patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_candidate_inventory.shortlist",
            return_value=SelectionResult((candidate,), (), True, 1),
        ):
            result = build_operation_candidate_inventory(
                object(), (operation,), {"B1": requirement}, book, object(),
            )
        self.assertEqual(result.candidates_by_operation["OP1"], ())
        self.assertEqual(result.rejected_operations, ("OP1",))

    def test_manual_assignment_is_not_replaced_by_inventory(self):
        operation = SimpleNamespace(operation_id="OP1", bend_id="B1", kind="SINGLE")
        book = BendToolAssignmentBook((
            BendToolAssignment("OP1", "B1").with_manual_pair("PM", "DM"),
        ))
        with patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_candidate_inventory.shortlist",
        ) as planner:
            result = build_operation_candidate_inventory(
                object(), (operation,),
                {"B1": BendRequirement("B1", 100.0)},
                book, object(),
            )
        planner.assert_not_called()
        self.assertEqual(result.candidates_by_operation, {})
        self.assertTrue(result.complete)
        self.assertEqual(result.rejected_operations, ())


if __name__ == "__main__":
    unittest.main()
