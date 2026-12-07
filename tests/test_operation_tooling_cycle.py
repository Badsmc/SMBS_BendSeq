import unittest
from dataclasses import dataclass
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
    BendToolAssignment, BendToolAssignmentBook,
)
from freecad.bendseq.core.kinematics2d.operation_tooling_cycle import (
    build_operation_tool_cycle, tooling_for_operation,
)
from freecad.bendseq.core.kinematics2d.tooling_25d import (
    ToolKind, ToolingSetup2D, ValidationStatus,
)


@dataclass
class FakeProfile:
    tool_id: str
    kind: ToolKind
    validation_status: ValidationStatus = ValidationStatus.GEOMETRY_VERIFIED
    punch_reversed: bool = False

    def to_dict(self):
        return {
            "tool_id": self.tool_id, "kind": self.kind.value,
            "validation_status": self.validation_status.value,
            "punch_reversed": self.punch_reversed,
        }


@dataclass
class FakeOperation:
    operation_id: str
    bend_id: str


class FakeSequence:
    def __init__(self):
        self.operation_steps = (
            FakeOperation("B01", "B01"),
            FakeOperation("B02", "B02"),
        )


class OperationToolingCycleTests(unittest.TestCase):
    def setUp(self):
        self.profiles = {
            ("punch", "P1"): FakeProfile("P1", ToolKind.PUNCH),
            ("punch", "P2"): FakeProfile("P2", ToolKind.PUNCH),
            ("die", "D1"): FakeProfile("D1", ToolKind.DIE),
            ("die", "D2"): FakeProfile("D2", ToolKind.DIE),
        }
        self.base = ToolingSetup2D(
            punch=self.profiles[("punch", "P1")],
            die=self.profiles[("die", "D1")],
        )

    def test_per_operation_setup_selects_independent_tool_pairs(self):
        sequence = FakeSequence()
        book = BendToolAssignmentBook((
            BendToolAssignment("B01", "B01", punch_tool_id="P1", die_tool_id="D1"),
            BendToolAssignment("B02", "B02", punch_tool_id="P2", die_tool_id="D2",
                               punch_reversed=True),
        ))
        class CycleStub:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
        with patch(
            "freecad.bendseq.core.kinematics2d.operation_tooling_cycle.PressCycleController",
            CycleStub,
        ):
            cycle, identities = build_operation_tool_cycle(
                sequence, self.base, book, self.profiles, {}, {}, None,
            )
        layouts = cycle.kwargs["operation_setup"]
        self.assertEqual(len(layouts), 2)
        self.assertEqual(layouts[0][0].punch.tool_id, "P1")
        self.assertEqual(layouts[0][0].die.tool_id, "D1")
        self.assertEqual(layouts[1][0].punch.tool_id, "P2")
        self.assertEqual(layouts[1][0].die.tool_id, "D2")
        self.assertTrue(layouts[1][0].punch.punch_reversed)
        self.assertNotEqual(identities["B01"], identities["B02"])

    def test_tool_change_does_not_carry_old_segment_assembly(self):
        self.base.tool_assembly = object()
        assignment = BendToolAssignment(
            "B02", "B02", punch_tool_id="P2", die_tool_id="D2"
        )
        tooling = tooling_for_operation(self.base, assignment, self.profiles)
        self.assertIsNone(tooling.tool_assembly)

    def test_same_pair_preserves_segment_assembly(self):
        assembly = object()
        self.base.tool_assembly = assembly
        assignment = BendToolAssignment(
            "B01", "B01", punch_tool_id="P1", die_tool_id="D1"
        )
        tooling = tooling_for_operation(self.base, assignment, self.profiles)
        self.assertIs(tooling.tool_assembly, assembly)

    def test_unresolved_pair_fails_closed(self):
        sequence = FakeSequence()
        book = BendToolAssignmentBook((
            BendToolAssignment("B01", "B01", punch_tool_id="P1"),
            BendToolAssignment("B02", "B02", punch_tool_id="P2", die_tool_id="D2"),
        ))
        class CycleStub:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
        with patch(
            "freecad.bendseq.core.kinematics2d.operation_tooling_cycle.PressCycleController",
            CycleStub,
        ):
            with self.assertRaisesRegex(ValueError, "not both assigned"):
                build_operation_tool_cycle(
                    sequence, self.base, book, self.profiles, {}, {}, None,
                )

    def test_missing_profile_fails_closed(self):
        assignment = BendToolAssignment(
            "B01", "B01", punch_tool_id="MISSING", die_tool_id="D1"
        )
        with self.assertRaisesRegex(ValueError, "Missing punch profile"):
            tooling_for_operation(self.base, assignment, self.profiles)


if __name__ == "__main__":
    unittest.main()
