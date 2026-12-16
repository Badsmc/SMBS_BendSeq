"""Reproduce the interrupted B06 -> B02 transition from the desktop log."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from freecad.bendseq.commands.playback import playback_mixin
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState, KinematicsError
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController


class OperationSeek(unittest.TestCase):
    def setUp(self):
        order = "B07 B03 B05 B01 B08 B04 B09 B10 B06 B02".split()
        bends = [NS(bend_id=bid, fixed_panel=i, moving_panel=i+1,
                    axis_xyz=((0, i, 0), (50, i, 0)),
                    angle_deg={"B09": -45, "B10": 45}.get(bid, 90))
                 for i, bid in enumerate(order)]
        self.state = FoldState(NS(rooted=lambda _: bends, panels=range(11)), 0)
        self.ctrl = StagedBendSequenceController(self.state)
        self.panel = playback_mixin(10, None, None, None, None)()
        p = self.panel
        p.session = NS(controller=self.ctrl, active_bend_index=0)
        p.operations = NS(indexOfTopLevelItem=lambda index: index)
        p._closing = p._staged_dnd_pending = p._staged_dnd_in_progress = False
        p._stop_timer = p._configure_for_active_bend = Mock()
        p._update_tooling_status_label = p.draw = Mock()
        p._ensure_press_cycle_controller = lambda: self.ctrl

    def jump(self, index):
        self.panel._on_operation_selected(index, None)

    def test_interrupted_ninth_bend_then_tenth_and_back(self):
        self.jump(8)
        self.ctrl.set_manual_angle(23.137884)
        self.jump(8)
        self.assertEqual(self.state.angles["B06"], 23.137884)
        with patch.object(self.state, "_compute_transforms",
                          wraps=self.state._compute_transforms) as compute:
            self.jump(9)
            compute.assert_called_once()
        expected = FoldState(self.state.graph, 0)
        for step in self.ctrl.operation_steps[:9]:
            expected.set_angle(step.bend_id, step.target_angle_deg)
        self.assertEqual(self.state.angles, expected.angles)
        self.assertEqual(self.state.transforms, expected.transforms)
        self.ctrl.set_manual_angle(53.4)
        self.jump(7)
        self.assertEqual(self.state.angles["B09"], -45)
        for bid in ("B10", "B06", "B02"):
            self.assertEqual(self.state.angles[bid], 0)

    def test_finish_starts_at_prebend(self):
        self.ctrl.add_prebend("B06", 35)
        self.jump(10)
        self.assertEqual(self.state.angles["B06"], 90)
        self.jump(9)
        self.assertEqual(self.state.angles["B06"], 35)
        self.assertEqual(self.ctrl.completed_step_count, 9)
        self.jump(8)
        self.assertEqual(self.state.angles["B06"], 0)

    def test_invalid_pose_is_atomic(self):
        self.jump(9)
        old = self.state.angles, self.state.transforms
        with self.assertRaises(KinematicsError):
            self.state.restore_angles(dict(self.state.angles, B09=45))
        self.assertEqual(old, (self.state.angles, self.state.transforms))

    def test_mesh_starts_from_same_pose_without_changing_preview(self):
        from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
        self.jump(8)
        self.ctrl.set_manual_angle(23.137884)
        original = dict(self.state.angles)
        preview = NS(sequence=self.ctrl, tooling=NS(), config=None,
                     loading_orientation_by_bend={}, assisted_retract_preview_bends=set())
        with patch.object(mesh, "PressCycleController") as cycle:
            job = mesh.mesh_steps(self.panel.session, preview, ("B02",), start_index=9)
            self.assertIsNone(next(job))
            sequence = cycle.call_args.args[0]
            job.close()
        self.assertEqual(self.state.angles, original)
        self.assertEqual(self.ctrl.active_index, 8)
        self.jump(9)
        self.assertEqual(sequence.active_operation_id, "B02")
        self.assertEqual(sequence.fold_state.angles, self.state.angles)
        self.assertEqual(sequence.fold_state.transforms, self.state.transforms)
