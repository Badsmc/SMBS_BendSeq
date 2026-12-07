import unittest
from types import SimpleNamespace

from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
    BendToolAssignment,
    BendToolAssignmentBook,
    ToolAssignmentMode,
    ToolAssignmentStatus,
)
from freecad.bendseq.core.kinematics2d.bend_tool_assignment_persistence import (
    decode_tool_assignments,
    encode_tool_assignments,
)


class BendToolAssignmentPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.operations = (
            SimpleNamespace(operation_id="B01", bend_id="B01"),
            SimpleNamespace(operation_id="B02.PRE", bend_id="B02"),
            SimpleNamespace(operation_id="B02.FIN", bend_id="B02"),
        )

    def test_round_trip_preserves_independent_stage_assignments(self):
        book = BendToolAssignmentBook((
            BendToolAssignment("B01", "B01").with_manual_pair("P1", "D1"),
            BendToolAssignment("B02.PRE", "B02").with_manual_pair("P2", "D2"),
            BendToolAssignment("B02.FIN", "B02").with_manual_pair("P3", "D3"),
        ))
        payload = encode_tool_assignments(book, self.operations)
        restored = decode_tool_assignments(payload, self.operations)
        self.assertEqual(restored.to_dict(), book.to_dict())
        self.assertEqual(restored.get("B02.PRE").punch_tool_id, "P2")
        self.assertEqual(restored.get("B02.FIN").punch_tool_id, "P3")

    def test_legacy_global_pair_is_seeded_as_pending_auto_not_verified(self):
        restored = decode_tool_assignments(
            None, self.operations, legacy_punch_id="GLOBAL_P", legacy_die_id="GLOBAL_D",
            legacy_punch_reversed=True,
        )
        for operation in self.operations:
            item = restored.get(operation.operation_id)
            self.assertIs(item.mode, ToolAssignmentMode.AUTO)
            self.assertEqual(item.punch_tool_id, "GLOBAL_P")
            self.assertEqual(item.die_tool_id, "GLOBAL_D")
            self.assertIs(item.status, ToolAssignmentStatus.PENDING)
            self.assertTrue(item.punch_reversed)

    def test_obsolete_or_wrong_bend_operation_is_rejected(self):
        book = BendToolAssignmentBook((
            BendToolAssignment("B99", "B99"),
        ))
        with self.assertRaisesRegex(ValueError, "obsolete or mismatched"):
            encode_tool_assignments(book, self.operations)

    def test_restore_rejects_obsolete_operation(self):
        payload = {
            "version": 1,
            "assignments": [BendToolAssignment("B99", "B99").to_dict()],
        }
        with self.assertRaisesRegex(ValueError, "does not match"):
            decode_tool_assignments(payload, self.operations)

    def test_restore_preserves_incomplete_manual_pair_for_editing(self):
        payload = {
            "version": 1,
            "assignments": [{
                "operation_id": "B01", "bend_id": "B01",
                "mode": "MANUAL", "punch_tool_id": "P1",
                "die_tool_id": None, "status": "PENDING",
                "reason": "Select a die", "tooling_identity": "",
            }],
        }
        restored = decode_tool_assignments(payload, self.operations)
        self.assertEqual(restored.get("B01").punch_tool_id, "P1")
        self.assertIsNone(restored.get("B01").die_tool_id)
        self.assertIs(restored.get("B01").mode, ToolAssignmentMode.MANUAL)

    def test_missing_new_operation_gets_auto_pending_record(self):
        payload = {
            "version": 1,
            "assignments": [BendToolAssignment("B01", "B01").to_dict()],
        }
        restored = decode_tool_assignments(payload, self.operations)
        self.assertIsNotNone(restored.get("B02.PRE"))
        self.assertIsNotNone(restored.get("B02.FIN"))
        self.assertIs(restored.get("B02.PRE").mode, ToolAssignmentMode.AUTO)


if __name__ == "__main__":
    unittest.main()
