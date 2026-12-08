import unittest
from types import SimpleNamespace

from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
    BendToolAssignment,
    BendToolAssignmentBook,
    ToolAssignmentMode,
    ToolAssignmentStatus,
)


class BendToolAssignmentTests(unittest.TestCase):
    def test_assignment_round_trip_preserves_mode_and_tool_ids(self):
        source = BendToolAssignment(
            "B03.1", "B03", ToolAssignmentMode.MANUAL,
            "PUNCH_A", "DIE_B", ToolAssignmentStatus.UNVERIFIED,
            "native geometry is incomplete", "library:123", True,
        )
        restored = BendToolAssignment.from_dict(source.to_dict())
        self.assertEqual(restored, source)
        self.assertTrue(restored.has_pair)
        self.assertTrue(restored.is_manual)
        self.assertTrue(restored.punch_reversed)

    def test_manual_pair_requires_both_tools(self):
        assignment = BendToolAssignment("B01", "B01")
        with self.assertRaisesRegex(ValueError, "both a punch and a die"):
            assignment.with_manual_pair("PUNCH_A", "")

    def test_switching_existing_pair_to_manual_preserves_tooling_identity(self):
        plan = {
            "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
            "required_mm": 200.0,
            "punch_segments": [{"start_x_mm": -100.0, "end_x_mm": 100.0}],
            "die_segments": [{"start_x_mm": -100.0, "end_x_mm": 100.0}],
            "clamps": {
                "centers_mm": [-70.0, 70.0],
                "width_mm": 20.0,
                "proposed_reposition": False,
            },
        }
        assignment = BendToolAssignment("B01", "B01").with_resolution(
            "P1", "D1", tooling_identity="geometry-hash", segment_plan=plan,
        )
        manual = assignment.with_manual_mode()
        self.assertTrue(manual.is_manual)
        self.assertEqual(manual.tooling_identity, "geometry-hash")
        self.assertEqual(manual.segment_plan, plan)

    def test_auto_resolution_cannot_overwrite_manual_assignment(self):
        assignment = BendToolAssignment("B01", "B01").with_manual_pair(
            "PUNCH_A", "DIE_A"
        )
        with self.assertRaisesRegex(ValueError, "MANUAL"):
            assignment.with_resolution("PUNCH_B", "DIE_B")

    def test_manual_tool_components_can_be_selected_incrementally(self):
        assignment = BendToolAssignment("B01", "B01").with_manual_mode()
        assignment = assignment.with_manual_tool("punch", "P1", punch_reversed=True)
        self.assertIs(assignment.mode, ToolAssignmentMode.MANUAL)
        self.assertEqual(assignment.punch_tool_id, "P1")
        self.assertIsNone(assignment.die_tool_id)
        self.assertTrue(assignment.punch_reversed)
        assignment = assignment.with_manual_tool("die", "D1")
        self.assertTrue(assignment.has_pair)
        self.assertEqual(assignment.die_tool_id, "D1")

    def test_auto_assignment_can_store_resolved_pair_and_identity(self):
        assignment = BendToolAssignment("B01", "B01").with_resolution(
            "PUNCH_A", "DIE_A",
            status=ToolAssignmentStatus.UNVERIFIED,
            reason="sampled review incomplete",
            tooling_identity="catalog:abc",
        )
        self.assertIs(assignment.mode, ToolAssignmentMode.AUTO)
        self.assertEqual(assignment.punch_tool_id, "PUNCH_A")
        self.assertEqual(assignment.die_tool_id, "DIE_A")
        self.assertIs(assignment.status, ToolAssignmentStatus.UNVERIFIED)
        self.assertEqual(assignment.tooling_identity, "catalog:abc")

    def test_reconcile_preserves_exact_operation_ids_and_prunes_removed_rows(self):
        book = BendToolAssignmentBook((
            BendToolAssignment("B01", "B01").with_manual_pair("P1", "D1"),
            BendToolAssignment("B02", "B02"),
        ))
        operations = (
            SimpleNamespace(operation_id="B01", bend_id="B01"),
            SimpleNamespace(operation_id="B03", bend_id="B03"),
        )
        result = book.reconcile(operations)
        self.assertEqual([item.operation_id for item in result], ["B01", "B03"])
        self.assertTrue(result[0].is_manual)
        self.assertEqual(result[0].punch_tool_id, "P1")
        self.assertIsNone(book.get("B02"))

    def test_new_staged_operation_inherits_only_unambiguous_physical_bend_assignment(self):
        book = BendToolAssignmentBook((
            BendToolAssignment("B07", "B07").with_manual_pair("P7", "D7"),
        ))
        operations = (
            SimpleNamespace(operation_id="B07.1", bend_id="B07"),
            SimpleNamespace(operation_id="B07.2", bend_id="B07"),
        )
        first = book.reconcile(operations)
        self.assertTrue(all(item.is_manual for item in first))
        self.assertTrue(all(item.punch_tool_id == "P7" for item in first))

        ambiguous = BendToolAssignmentBook((
            BendToolAssignment("B07.1", "B07").with_manual_pair("P1", "D1"),
            BendToolAssignment("B07.2", "B07").with_manual_pair("P2", "D2"),
        ))
        added = ambiguous.reconcile((
            SimpleNamespace(operation_id="B07.3", bend_id="B07"),
        ))[0]
        self.assertIs(added.mode, ToolAssignmentMode.AUTO)
        self.assertIsNone(added.punch_tool_id)
        self.assertIsNone(added.die_tool_id)

    def test_assignment_book_round_trip_is_stable(self):
        book = BendToolAssignmentBook((
            BendToolAssignment("B02", "B02"),
            BendToolAssignment("B01", "B01").with_manual_pair("P1", "D1"),
        ))
        payload = book.to_dict()
        restored = BendToolAssignmentBook.from_dict(payload)
        self.assertEqual(restored.to_dict(), payload)

    def test_duplicate_operation_id_replaces_existing_record(self):
        book = BendToolAssignmentBook((BendToolAssignment("B01", "B01"),))
        book.set(BendToolAssignment("B01", "B01").with_manual_pair("P2", "D2"))
        self.assertEqual(len(book), 1)
        self.assertEqual(book.get("B01").punch_tool_id, "P2")


if __name__ == "__main__":
    unittest.main()
