import unittest
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
    BendToolAssignment, BendToolAssignmentBook,
)
from freecad.bendseq.core.kinematics2d.operation_tooling_cycle import (
    build_candidate_tooling_map, build_operation_cross_sections, build_operation_tool_cycle,
    operation_tooling_identity, tooling_for_operation,
)
from freecad.bendseq.core.kinematics2d.operation_tooling_optimizer import (
    OperationToolCandidate,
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

    def test_press_cycle_aligns_each_assigned_setup_to_its_own_section(self):
        sequence = FakeSequence()
        book = BendToolAssignmentBook((
            BendToolAssignment("B01", "B01", punch_tool_id="P1", die_tool_id="D1"),
            BendToolAssignment("B02", "B02", punch_tool_id="P2", die_tool_id="D2"),
        ))
        sections = {
            "B01": {"bend_id": "B01", "neutral_curve": ((0.0, 0.0),)},
            "B02": {"bend_id": "B02", "neutral_curve": ((1.0, 0.0),)},
        }
        class CycleStub:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
        with patch(
            "freecad.bendseq.core.kinematics2d.operation_tooling_cycle.PressCycleController",
            CycleStub,
        ), patch.object(ToolingSetup2D, "align_to_cross_section", autospec=True) as align:
            cycle, _identities = build_operation_tool_cycle(
                sequence, self.base, book, self.profiles, {}, {}, None,
                cross_sections_by_operation=sections,
                clearance_mm=2.0,
                bend_zones_by_operation={"B01": "Z1", "B02": "Z2"},
            )
        self.assertEqual(align.call_count, 2)
        self.assertEqual(
            [call.kwargs["bend_id"] for call in align.call_args_list],
            ["B01", "B02"],
        )
        self.assertEqual(
            [call.args[1] for call in align.call_args_list],
            [sections["B01"], sections["B02"]],
        )
        self.assertEqual(
            [call.kwargs["bend_zone"] for call in align.call_args_list],
            ["Z1", "Z2"],
        )

    def test_complete_candidate_map_builds_independent_tooling_setups(self):
        operations = FakeSequence().operation_steps
        plan = {
            "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
            "required_mm": 300.0,
            "punch_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
            "die_segments": [
                {"start_x_mm": -150.0, "end_x_mm": -25.0},
                {"start_x_mm": -25.0, "end_x_mm": 150.0},
            ],
            "clamps": {
                "centers_mm": [-100.0, 100.0],
                "width_mm": 30.0,
                "proposed_reposition": False,
            },
        }
        book = BendToolAssignmentBook((
            BendToolAssignment("B01", "B01"),
            BendToolAssignment("B02", "B02"),
        ))
        candidates = {
            "B01": OperationToolCandidate(
                "B01", "P1", "D1", payload=SimpleNamespace(plan=plan),
            ),
            "B02": OperationToolCandidate(
                "B02", "P2", "D2", payload=SimpleNamespace(plan=plan),
            ),
        }
        setups = build_candidate_tooling_map(
            operations, candidates, book, self.base, self.profiles,
        )
        self.assertEqual(set(setups), {"B01", "B02"})
        self.assertEqual(setups["B01"].punch.tool_id, "P1")
        self.assertEqual(setups["B02"].punch.tool_id, "P2")
        self.assertEqual(setups["B02"].die.tool_id, "D2")
        self.assertEqual(
            setups["B02"].die_section_spans_xm,
            ((-150.0, -25.0), (-25.0, 150.0)),
        )

    def test_operation_cross_sections_come_from_one_snapshot_and_are_keyed_by_operation(self):
        class Fold:
            def __init__(self):
                self.bends = {
                    "B01": SimpleNamespace(bend_zone="zone-1"),
                    "B02": SimpleNamespace(bend_zone="zone-2"),
                }
                self.calls = []

            def cross_section_2d(self, bend_id, vertices, *, segments):
                self.calls.append((bend_id, vertices, segments))
                return {"bend_id": bend_id, "neutral_curve": ((0.0, 0.0),)}

        operations = (
            SimpleNamespace(operation_id="OP01", bend_id="B01"),
            SimpleNamespace(operation_id="OP02", bend_id="B02"),
            SimpleNamespace(operation_id="PRE02", bend_id="B02"),
        )
        fold = Fold()
        vertices = {"P1": ((0.0, 0.0),)}
        sections, zones = build_operation_cross_sections(
            fold, operations, vertices, segments=20,
        )
        self.assertEqual(set(sections), {"OP01", "OP02", "PRE02"})
        self.assertIsNot(sections["OP02"], sections["PRE02"])
        self.assertEqual(zones, {
            "OP01": "zone-1", "OP02": "zone-2", "PRE02": "zone-2",
        })
        self.assertEqual(
            [row[0] for row in fold.calls], ["B01", "B02", "B02"],
        )
        self.assertTrue(all(row[1] is vertices and row[2] == 20 for row in fold.calls))

    def test_operation_cross_section_builder_fails_closed_for_missing_or_bad_bend(self):
        class Fold:
            bends = {"B01": SimpleNamespace(bend_zone="zone-1")}

            def cross_section_2d(self, bend_id, vertices, *, segments):
                return {"bend_id": "WRONG", "neutral_curve": ((0.0, 0.0),)}

        operation = SimpleNamespace(operation_id="OP01", bend_id="B01")
        with self.assertRaisesRegex(ValueError, "wrong bend"):
            build_operation_cross_sections(Fold(), (operation,), {})
        operation = SimpleNamespace(operation_id="OP02", bend_id="MISSING")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            build_operation_cross_sections(Fold(), (operation,), {})

    def test_candidate_map_aligns_each_setup_to_its_own_bend_section(self):
        operations = FakeSequence().operation_steps
        plan = {
            "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
            "required_mm": 300.0,
            "punch_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
            "die_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
            "clamps": {
                "centers_mm": [-100.0, 100.0],
                "width_mm": 30.0,
                "proposed_reposition": False,
            },
        }
        book = BendToolAssignmentBook((
            BendToolAssignment("B01", "B01"),
            BendToolAssignment("B02", "B02"),
        ))
        candidates = {
            operation.operation_id: OperationToolCandidate(
                operation.operation_id, "P1", "D1",
                payload=SimpleNamespace(plan=plan),
            ) for operation in operations
        }
        sections = {
            "B01": {"bend_id": "B01", "neutral_curve": [(0.0, 0.0)]},
            "B02": {"bend_id": "B02", "neutral_curve": [(1.0, 0.0)]},
        }
        with patch.object(ToolingSetup2D, "align_to_cross_section", autospec=True) as align:
            setups = build_candidate_tooling_map(
                operations, candidates, book, self.base, self.profiles,
                cross_sections_by_operation=sections, clearance_mm=2.5,
            )
        self.assertEqual(set(setups), {"B01", "B02"})
        self.assertEqual(align.call_count, 2)
        self.assertEqual(
            [call.kwargs["bend_id"] for call in align.call_args_list],
            ["B01", "B02"],
        )
        self.assertEqual(
            [call.args[1] for call in align.call_args_list],
            [sections["B01"], sections["B02"]],
        )

    def test_candidate_map_rejects_missing_or_mismatched_operation_section(self):
        operations = FakeSequence().operation_steps
        plan = {
            "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
            "required_mm": 300.0,
            "punch_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
            "die_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
            "clamps": {
                "centers_mm": [-100.0, 100.0],
                "width_mm": 30.0,
                "proposed_reposition": False,
            },
        }
        book = BendToolAssignmentBook((
            BendToolAssignment("B01", "B01"),
            BendToolAssignment("B02", "B02"),
        ))
        candidates = {
            operation.operation_id: OperationToolCandidate(
                operation.operation_id, "P1", "D1",
                payload=SimpleNamespace(plan=plan),
            ) for operation in operations
        }
        with patch.object(ToolingSetup2D, "align_to_cross_section", autospec=True):
            with self.assertRaisesRegex(ValueError, "cross-section is unavailable"):
                build_candidate_tooling_map(
                    operations, candidates, book, self.base, self.profiles,
                    cross_sections_by_operation={"B01": {"bend_id": "B01"}},
                    clearance_mm=2.5,
                )
            with self.assertRaisesRegex(ValueError, "does not match"):
                build_candidate_tooling_map(
                    operations, candidates, book, self.base, self.profiles,
                    cross_sections_by_operation={
                        "B01": {"bend_id": "B02"}, "B02": {"bend_id": "B02"},
                    },
                    clearance_mm=2.5,
                )

    def test_candidate_map_rejects_manual_assignment_marked_incompatible(self):
        operations = FakeSequence().operation_steps
        manual = BendToolAssignment(
            "B01", "B01", mode="MANUAL", status="INCOMPATIBLE",
            punch_tool_id="P1", die_tool_id="D1",
        )
        book = BendToolAssignmentBook((
            manual, BendToolAssignment("B02", "B02"),
        ))
        candidates = {
            "B01": OperationToolCandidate("B01", "P1", "D1"),
            "B02": OperationToolCandidate(
                "B02", "P2", "D2",
                payload=SimpleNamespace(plan={
                    "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
                    "required_mm": 300.0,
                    "punch_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
                    "die_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
                    "clamps": {
                        "centers_mm": [-100.0, 100.0],
                        "width_mm": 30.0,
                        "proposed_reposition": False,
                    },
                }),
            ),
        }
        with self.assertRaisesRegex(ValueError, "marked incompatible"):
            build_candidate_tooling_map(
                operations, candidates, book, self.base, self.profiles,
            )

    def test_candidate_map_cannot_override_manual_operation_pair(self):
        operations = FakeSequence().operation_steps
        manual = BendToolAssignment("B02", "B02").with_manual_pair("PM", "DM")
        book = BendToolAssignmentBook((
            BendToolAssignment("B01", "B01").with_manual_pair("P1", "D1"),
            manual,
        ))
        candidates = {
            "B01": OperationToolCandidate("B01", "P1", "D1"),
            "B02": OperationToolCandidate("B02", "P2", "D2"),
        }
        with self.assertRaisesRegex(ValueError, "MANUAL tooling"):
            build_candidate_tooling_map(
                operations, candidates, book, self.base, self.profiles,
            )

    def test_candidate_map_rejects_stale_manual_tool_geometry_identity(self):
        operations = FakeSequence().operation_steps
        plan = {
            "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
            "required_mm": 300.0,
            "punch_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
            "die_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
            "clamps": {
                "centers_mm": [-100.0, 100.0],
                "width_mm": 30.0,
                "proposed_reposition": False,
            },
        }
        manual = BendToolAssignment(
            "B01", "B01", punch_tool_id="P1", die_tool_id="D1",
            mode="MANUAL", tooling_identity="old-identity",
            segment_plan=plan,
        )
        book = BendToolAssignmentBook((
            manual,
            BendToolAssignment("B02", "B02"),
        ))
        candidates = {
            "B01": OperationToolCandidate("B01", "P1", "D1"),
            "B02": OperationToolCandidate(
                "B02", "P2", "D2", payload=SimpleNamespace(plan=plan),
            ),
        }
        with self.assertRaisesRegex(ValueError, "geometry changed"):
            build_candidate_tooling_map(
                operations, candidates, book, self.base, self.profiles,
            )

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

    def test_operation_specific_segment_plan_is_rebuilt_and_used(self):
        plan = {
            "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
            "required_mm": 300.0,
            "punch_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
            "die_segments": [
                {"start_x_mm": -150.0, "end_x_mm": -25.0},
                {"start_x_mm": -25.0, "end_x_mm": 150.0},
            ],
            "clamps": {
                "centers_mm": [-100.0, 100.0],
                "width_mm": 30.0,
                "proposed_reposition": False,
            },
        }
        assignment = BendToolAssignment(
            "B02", "B02", punch_tool_id="P2", die_tool_id="D2",
            segment_plan=plan,
        )
        tooling = tooling_for_operation(self.base, assignment, self.profiles)
        self.assertEqual(
            tooling.punch_section_spans_xm,
            ((-150.0, 150.0),),
        )
        self.assertEqual(
            tooling.die_section_spans_xm,
            ((-150.0, -25.0), (-25.0, 150.0)),
        )
        self.assertEqual(
            tooling.tool_assembly.clamp_spans_xm,
            ((-115.0, -85.0), (85.0, 115.0)),
        )

    def test_virtual_length_candidate_does_not_install_physical_segments(self):
        base = ToolingSetup2D(
            punch=self.profiles[("punch", "P1")],
            die=self.profiles[("die", "D1")],
        )
        base.set_match_active_bend_length(True, 250.0)
        plan = {
            "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
            "layout_mode": "CONTINUOUS_TOOL_LENGTH",
            "continuous_length_mode": "VIRTUAL_ACTIVE_BEND",
            "required_mm": 250.0,
            "punch_segments": [{"start_x_mm": -125.0, "end_x_mm": 125.0}],
            "die_segments": [{"start_x_mm": -125.0, "end_x_mm": 125.0}],
            "clamps": {
                "centers_mm": [-80.0, 80.0],
                "width_mm": 25.0,
                "proposed_reposition": False,
            },
        }
        assignment = BendToolAssignment(
            "B02", "B02", punch_tool_id="P2", die_tool_id="D2",
            segment_plan=plan,
        )
        tooling = tooling_for_operation(base, assignment, self.profiles)
        self.assertTrue(tooling.match_active_bend_length)
        self.assertIsNone(tooling.tool_assembly)
        self.assertEqual(tooling.punch_section_spans_xm, ())

    def test_virtual_plan_is_rejected_when_setup_is_physical(self):
        plan = {
            "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
            "layout_mode": "CONTINUOUS_TOOL_LENGTH",
            "continuous_length_mode": "VIRTUAL_ACTIVE_BEND",
            "required_mm": 250.0,
            "punch_segments": [{"start_x_mm": -125.0, "end_x_mm": 125.0}],
            "die_segments": [{"start_x_mm": -125.0, "end_x_mm": 125.0}],
            "clamps": {
                "centers_mm": [-80.0, 80.0],
                "width_mm": 25.0,
                "proposed_reposition": False,
            },
        }
        assignment = BendToolAssignment(
            "B02", "B02", punch_tool_id="P2", die_tool_id="D2",
            segment_plan=plan,
        )
        with self.assertRaisesRegex(ValueError, "virtual-length tooling plan"):
            tooling_for_operation(self.base, assignment, self.profiles)

    def test_tooling_identity_changes_when_segment_layout_changes(self):
        first_plan = {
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
        second_plan = dict(first_plan)
        second_plan["punch_segments"] = [
            {"start_x_mm": -125.0, "end_x_mm": -10.0},
            {"start_x_mm": -10.0, "end_x_mm": 125.0},
        ]
        first = BendToolAssignment(
            "B01", "B01", punch_tool_id="P1", die_tool_id="D1",
            segment_plan=first_plan,
        )
        second = BendToolAssignment(
            "B01", "B01", punch_tool_id="P1", die_tool_id="D1",
            segment_plan=second_plan,
        )
        self.assertNotEqual(
            operation_tooling_identity(first, self.profiles),
            operation_tooling_identity(second, self.profiles),
        )

    def test_unverified_movable_clamp_plan_fails_closed(self):
        assignment = BendToolAssignment(
            "B02", "B02", punch_tool_id="P2", die_tool_id="D2",
            segment_plan={
                "status": "ASSEMBLY_CANDIDATE_UNVERIFIED",
                "required_mm": 300.0,
                "punch_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
                "die_segments": [{"start_x_mm": -150.0, "end_x_mm": 150.0}],
                "clamps": {
                    "centers_mm": [-100.0, 100.0],
                    "width_mm": 30.0,
                    "proposed_reposition": True,
                },
            },
        )
        with self.assertRaisesRegex(ValueError, "unconfirmed clamp repositioning"):
            tooling_for_operation(self.base, assignment, self.profiles)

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
