"""Display-only LOD must preserve panel and bend boundaries."""
from unittest import TestCase
from freecad.bendseq.commands.coin_preview import _preview_segments
from freecad.bendseq.core.kinematics2d.preview_mesh_3d import (
    build_sheet_preview_faces, IDENTITY_PLACEMENT,
)
from test_pdf_folded_dimension import _sheet


class PreviewDetail(TestCase):
    def test_motion_never_reduces_evidence(self):
        for moving in (False, True):
            for collision in (False, True):
                for proposal in (False, True):
                    with self.subTest(moving=moving, collision=collision, proposal=proposal):
                        self.assertEqual(
                            _preview_segments(moving=moving, collision_review=collision,
                                              tooling_proposal=proposal),
                            4 if moving and not (collision or proposal) else 12)

    def test_reduced_detail_actually_uses_fewer_faces_with_same_boundaries(self):
        state, _, panels = _sheet(angle=90, pitch=30, edge=70)
        for bid in state.bends:
            state.set_angle(bid, state.bends[bid].angle_deg)
        kwargs = dict(machine_placement=IDENTITY_PLACEMENT)
        full = build_sheet_preview_faces(state, panels, "B01", None, **kwargs)
        moving = build_sheet_preview_faces(state, panels, "B01", None, segments=4, **kwargs)
        self.assertEqual(
            [face for face in full if face.kind.startswith("panel_")],
            [face for face in moving if face.kind.startswith("panel_")],
        )
        self.assertLess(len(moving), len(full))
        full_points = {v for face in full for v in face.vertices}
        moving_points = {v for face in moving for v in face.vertices}
        # Four-segment samples are a subset of twelve-segment samples;
        # tolerate tiny angle arithmetic differences across platforms.
        round_v = lambda v: tuple(round(x, 8) for x in v)
        self.assertLessEqual({round_v(v) for v in moving_points},
                             {round_v(v) for v in full_points})
        restored = build_sheet_preview_faces(state, panels, "B01", None, **kwargs)
        self.assertEqual(full, restored)
