import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from freecad.bendseq.ui import bend_instructions_pdf as pdf


class PDFCollisionPose(unittest.TestCase):
    def test_finish_uses_step_index_and_override(self):
        workspace = NS(_rear_frame_for_preview=Mock(return_value="finish"))
        operation = NS(operation_id="B03.2", bend_id="B03")
        orientation = pdf._operation_orientation(
            workspace, {"B03": False, "B03.2": True}, 4, operation)
        self.assertEqual(orientation, (True, "finish"))
        workspace._rear_frame_for_preview.assert_called_once_with(4)

    def test_only_first_sample_is_start_even_if_angle_stays_zero(self):
        hit = dict(phase="APPROACH", fraction=0, angle_deg=0, conditional=True)
        self.assertIn("Start of approach", pdf._sample_caption(hit))
        self.assertIn("Conditional", pdf._sample_caption(hit))
        for change in (dict(fraction=.25), dict(phase="BENDING")):
            self.assertNotIn("Start", pdf._sample_caption(dict(hit, **change)))

    def test_pdf_replays_recorded_pose_once(self):
        session = NS(graph=None, fixed_panel=None, panel_vertices_xy={}, unfold_data=None)
        angles = {"B06": 90, "B02": 0}
        pose = dict(angles_deg=angles, rotation=((1,0,0),(0,1,0),(0,0,1)), translation=(1,2,3))
        hit = dict(bend="B02", sampled_machine_pose=pose)
        class StopRender(Exception):
            pass
        with patch.object(pdf, "FoldState") as state, patch.object(
                pdf, "build_sheet_preview_faces", side_effect=StopRender) as draw:
            with self.assertRaises(StopRender):
                pdf._collision_sample_scene(NS(session=session), hit, None, None,
                    bed_faces=(), beam=None, bed_z=0, rest_z=0, punch_outline=(),
                    punch_top=0, clamp_spans=(), clamp_height=0, clamp_depth=0,
                    native_by_length={})
            state.return_value.restore_angles.assert_called_once_with(angles)
            self.assertEqual(draw.call_args.kwargs["machine_placement"].translation, (1,2,3))
