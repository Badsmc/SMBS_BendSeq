import unittest

from freecad.bendseq.ui.auto_tool_selection_task import native_mesh_candidate_accepted


class AutoToolNativeMeshGateTests(unittest.TestCase):
    def report(self, **updates):
        value = {
            "completed": ["B01", "B02"],
            "pending": [],
            "reason": "",
            "findings": [],
            "unresolved": [],
            "conditional_findings": [],
            "samples": 30,
            "native_machine_scene_checked": True,
            "machine_scene_unchecked": [
                "CONTINUOUS_MOTION", "INTER_OPERATION_TRANSFER",
                "BACKGAUGE_MOTION", "TOOL_TOOL_CONTACT",
            ],
        }
        value.update(updates)
        return value

    def test_accepts_only_complete_sampled_native_machine_clear_report(self):
        accepted, reason = native_mesh_candidate_accepted(
            self.report(), ("B01", "B02"),
        )
        self.assertTrue(accepted)
        self.assertEqual(reason, "SAMPLED_NATIVE_MACHINE_SCENE_CLEAR")

    def test_rejects_workpiece_machine_frame_collision(self):
        accepted, reason = native_mesh_candidate_accepted(
            self.report(findings=[{"component": "PANEL-2", "tool": "beam"}]),
            ("B01", "B02"),
        )
        self.assertFalse(accepted)
        self.assertEqual(reason, "MESH_COLLISION_FOUND")

    def test_rejects_unresolved_or_incomplete_machine_check(self):
        for report, expected in (
            (self.report(unresolved=[{"reason": "OCC failure"}]),
             "MESH_COLLISION_UNRESOLVED"),
            (self.report(completed=["B01"], pending=["B02"]),
             "MESH_SEQUENCE_INCOMPLETE"),
            (self.report(reason="TIME_BUDGET"), "MESH_CHECK_ERROR_OR_BUDGET"),
            (self.report(native_machine_scene_checked=False),
             "MACHINE_FRAME_CHECK_NOT_RUN"),
            (self.report(machine_scene_unchecked=["MACHINE_BODY_CAD_UNAVAILABLE"]),
             "MACHINE_FRAME_OR_CLAMPS_UNAVAILABLE"),
            (self.report(machine_scene_unchecked=["CLAMPS_NOT_CONFIGURED"]),
             "MACHINE_FRAME_OR_CLAMPS_UNAVAILABLE"),
        ):
            with self.subTest(expected=expected):
                accepted, reason = native_mesh_candidate_accepted(
                    report, ("B01", "B02"),
                )
                self.assertFalse(accepted)
                self.assertEqual(reason, expected)


if __name__ == "__main__":
    unittest.main()
