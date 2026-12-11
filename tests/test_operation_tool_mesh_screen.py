import unittest
from types import SimpleNamespace
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen import (
    screen_operation_tool_sequence,
)


class OperationToolMeshScreenTests(unittest.TestCase):
    def setUp(self):
        self.ops = (
            SimpleNamespace(operation_id="B01", bend_id="B01"),
            SimpleNamespace(operation_id="B02", bend_id="B02"),
        )
        self.session = SimpleNamespace(
            controller=SimpleNamespace(operation_steps=self.ops),
            panel_vertices_xy={},
            fold_state=SimpleNamespace(bends={
                "B01": SimpleNamespace(axis_xyz=((0, 0, 0), (100, 0, 0))),
                "B02": SimpleNamespace(axis_xyz=((0, 0, 0), (250, 0, 0))),
            }),
        )
        self.toolings = (
            SimpleNamespace(
                punch=SimpleNamespace(tool_id="P1"),
                die=SimpleNamespace(tool_id="D1"),
                match_active_bend_length=False,
            ),
            SimpleNamespace(
                punch=SimpleNamespace(tool_id="P2"),
                die=SimpleNamespace(tool_id="D2"),
                match_active_bend_length=False,
            ),
        )
        self.cycle = SimpleNamespace(
            operation_setup=((self.toolings[0], 0.0), (self.toolings[1], 0.0)),
        )
        self.assignments = SimpleNamespace(
            get=lambda op_id: SimpleNamespace(
                punch_tool_id="P1" if op_id == "B01" else "P2",
                die_tool_id="D1" if op_id == "B01" else "D2",
                mode=SimpleNamespace(value="AUTO"),
            )
        )

    def test_native_meshes_are_built_and_passed_per_operation(self):
        identities = {"B01": "identity-1", "B02": "identity-2"}

        def fake_native(tooling, _virtual, _check):
            yield "punch", tooling.punch, [("triangle",)]
            yield "die", tooling.die, [("triangle",)]

        expected_report = {
            "completed": ["B01", "B02"], "pending": [],
            "findings": [], "unresolved": [], "conditional_findings": [],
            "forming_contact_slivers": [], "samples": 20, "reason": "",
        }
        sections = {
            "B01": {"bend_id": "B01", "neutral_curve": ((0.0, 0.0),)},
            "B02": {"bend_id": "B02", "neutral_curve": ((1.0, 0.0),)},
        }
        zones = {"B01": None, "B02": None}
        with patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.build_operation_cross_sections",
            return_value=(sections, zones),
        ) as cross_sections, patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.build_operation_tool_cycle",
            return_value=(self.cycle, identities),
        ) as build_cycle, patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.native_tool_meshes",
            side_effect=fake_native,
        ), patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.screen_mesh_sequence",
            return_value=expected_report,
        ) as screen:
            report = screen_operation_tool_sequence(
                self.session, object(), self.assignments, {}, {},
                SimpleNamespace(initial_clearance_mm=2.0),
                budget_seconds=10.0,
            )
        cross_sections.assert_called_once_with(
            self.session.fold_state, self.ops, self.session.panel_vertices_xy,
            segments=16,
        )
        self.assertIs(build_cycle.call_args.kwargs["cross_sections_by_operation"], sections)
        self.assertEqual(build_cycle.call_args.kwargs["bend_zones_by_operation"], zones)
        self.assertEqual(build_cycle.call_args.kwargs["clearance_mm"], 2.0)
        kwargs = screen.call_args.kwargs
        meshes = kwargs["operation_tool_meshes"]
        self.assertEqual(set(meshes), {"B01", "B02"})
        self.assertEqual(meshes["B01"]["punch"][0].tool_id, "P1")
        self.assertEqual(meshes["B02"]["die"][0].tool_id, "D2")
        self.assertEqual(report["tooling_assignments"]["B02"]["identity"], "identity-2")
        self.assertEqual(report["scope"], "PER_OPERATION_TOOLING_SAMPLED")

    def test_native_machine_scene_is_attached_when_clamps_and_library_are_available(self):
        identities = {"B01": "identity-1", "B02": "identity-2"}

        def fake_native(tooling, _virtual, _check):
            yield "punch", tooling.punch, [("triangle",)]
            yield "die", tooling.die, [("triangle",)]

        expected_report = {
            "completed": ["B01", "B02"], "pending": [],
            "findings": [], "unresolved": [], "conditional_findings": [],
            "forming_contact_slivers": [], "samples": 20, "reason": "",
        }
        scene = SimpleNamespace(unchecked=[])
        with patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.build_operation_cross_sections",
            return_value=({}, {}),
        ), patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.build_operation_tool_cycle",
            return_value=(self.cycle, identities),
        ), patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.native_tool_meshes",
            side_effect=fake_native,
        ), patch(
            "freecad.bendseq.core.kinematics2d.operation_machine_scene.OperationMachineSceneSampler",
            return_value=scene,
        ) as scene_factory, patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.screen_mesh_sequence",
            return_value=expected_report,
        ) as screen:
            report = screen_operation_tool_sequence(
                self.session, object(), self.assignments, {}, {},
                SimpleNamespace(initial_clearance_mm=2.0),
                budget_seconds=10.0, clamps=object(), library_root="/machine-library",
            )
        scene_factory.assert_called_once()
        self.assertIs(screen.call_args.kwargs["native_scene"], scene)
        self.assertTrue(report["native_machine_scene_checked"])
        self.assertEqual(report["machine_scene_unchecked"], [])

    def test_requested_prefix_does_not_mesh_or_report_unselected_suffix(self):
        identities = {"B01": "identity-1", "B02": "identity-2"}

        def fake_native(tooling, _virtual, _check):
            yield "punch", tooling.punch, [("triangle",)]
            yield "die", tooling.die, [("triangle",)]

        expected_report = {
            "completed": ["B01"], "pending": [],
            "findings": [], "unresolved": [], "conditional_findings": [],
            "forming_contact_slivers": [], "samples": 10, "reason": "",
        }
        with patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.build_operation_cross_sections",
            return_value=({}, {}),
        ), patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.build_operation_tool_cycle",
            return_value=(self.cycle, identities),
        ), patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.native_tool_meshes",
            side_effect=fake_native,
        ) as native_meshes, patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.screen_mesh_sequence",
            return_value=expected_report,
        ) as screen:
            report = screen_operation_tool_sequence(
                self.session, object(), self.assignments, {}, {},
                SimpleNamespace(initial_clearance_mm=2.0),
                budget_seconds=10.0, operation_ids=("B01",),
            )

        self.assertEqual(native_meshes.call_count, 1)
        self.assertEqual(screen.call_args.args[2], ("B01",))
        self.assertEqual(set(screen.call_args.kwargs["operation_tool_meshes"]), {"B01"})
        self.assertEqual(set(report["tooling_assignments"]), {"B01"})

    def test_invalid_requested_operation_ids_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "unique members"):
            screen_operation_tool_sequence(
                self.session, object(), self.assignments, {}, {},
                SimpleNamespace(initial_clearance_mm=2.0),
                budget_seconds=10.0, operation_ids=("B99",),
            )

    def test_preparation_fails_closed_when_assignment_missing(self):
        cycle = SimpleNamespace(operation_setup=((self.toolings[0], 0.0),))
        with patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.build_operation_cross_sections",
            return_value=(
                {"B01": {"bend_id": "B01", "neutral_curve": ((0.0, 0.0),)},
                 "B02": {"bend_id": "B02", "neutral_curve": ((1.0, 0.0),)}},
                {"B01": None, "B02": None},
            ),
        ), patch(
            "freecad.bendseq.core.kinematics2d.operation_tool_mesh_screen.build_operation_tool_cycle",
            return_value=(cycle, {"B01": "identity-1"}),
        ):
            report = screen_operation_tool_sequence(
                self.session, object(), self.assignments, {}, {},
                SimpleNamespace(initial_clearance_mm=2.0),
                budget_seconds=10.0,
            )
        self.assertEqual(report["completed"], [])
        self.assertEqual(report["pending"], ["B01", "B02"])
        self.assertIn("does not cover every operation", report["reason"])
        self.assertEqual(report["scope"], "PER_OPERATION_TOOLING_NOT_COMPLETED")


if __name__ == "__main__":
    unittest.main()
