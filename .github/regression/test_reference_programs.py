"""Pose parity on built-in examples and optional original workshop FCStd files."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
import os

from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState
from freecad.bendseq.core.kinematics2d.machine_pose_contract import compute_machine_pose
from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import _sheet_geometry
from freecad.bendseq.core.kinematics2d.preview_mesh_3d import (
    IDENTITY_PLACEMENT, build_sheet_preview_faces, transform_preview_faces)
from freecad.bendseq.ui.bend_instructions_pdf import _operation_faces


class ReferencePrograms(TestCase):
    def compare_rows(self, session):
        state = FoldState(session.graph,session.fixed_panel)
        for i,op in enumerate(session.controller.operation_steps):
            bid = op.bend_id
            cycle = NS(sequence=NS(fold_state=state),active_bend_id=bid)
            for phase in ("APPROACH","RETRACT"):
                if phase=="RETRACT":
                    state.set_angle(bid,op.target_angle_deg)
                reverse = bool(i%2)
                placement = compute_machine_pose(state,bid,phase=phase,reverse_axis=reverse,
                                                  desired_midpoint_xm=75.,support_plane_zm=1.5)
                local = build_sheet_preview_faces(state,session.panel_vertices_xy,bid,None,
                    machine_placement=IDENTITY_PLACEMENT,panel_meshes=getattr(session.unfold_data,"panel_meshes",None))
                view = transform_preview_faces(local,placement)
                page = _operation_faces(session,state,bid,phase,reverse,None,1.5,75.)
                screen = tuple(_sheet_geometry(session,cycle,{},placement))
                self.assertGreater(len(view),0)
                self.assertEqual(len(view),len(page))
                self.assertEqual(len(view),len(screen))
                for face,printed,(component,vertices,_) in zip(view,page,screen):
                    self.assertEqual(face.identifier,component)
                    self.assertEqual(face.vertices,printed.vertices)
                    self.assertEqual(tuple((x,-y,z) for y,x,z in face.vertices),vertices)

    def test_signed_pose(self):
        from test_folding_brake import session
        for angle in (90.,-90.,45.,-45.):
            self.compare_rows(session(angle))

    def test_originals(self):
        folder = os.environ.get("BENDSEQ_REFERENCE_DIR")
        if not folder:
            self.skipTest("Set BENDSEQ_REFERENCE_DIR to the local original files")
        import FreeCAD as App
        from freecad.bendseq.commands.part_session import build_part_session
        from freecad.bendseq.bcode.generator import signature
        for name,expected in (("2-1-3-4-(ok).FCStd",[90.]*8+[-45.,45.]),
                              ("SQin.200-25-10-(ok).FCStd",[90.]*8+[-90.]*4)):
            with self.subTest(name=name):
                doc = App.openDocument(str((Path(folder)/name).resolve()))
                try:
                    session = build_part_session(doc,[doc.getObject("Body_Unfold")])
                    ops = session.controller.operation_steps
                    self.assertEqual([round(s.target_angle_deg,5) for s in ops],expected)
                    before = signature(session)
                    self.compare_rows(session)
                    from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import PanelGeometry
                    from time import perf_counter
                    start = perf_counter()
                    cache = PanelGeometry.for_session(session)
                    data = cache.prepare(session, session.fold_state, lambda: None)
                    mid = perf_counter()
                    again = PanelGeometry.for_session(session).prepare(session, session.fold_state, lambda: None)
                    end = perf_counter()
                    self.assertIs(data, again)
                    self.assertTrue(data[0])
                    print(f"{name} source panels={len(data[0])}, cold={(mid-start)*1000:.2f}ms, warm={(end-mid)*1000:.2f}ms")
                    self.assertEqual(signature(session),before)
                finally:
                    App.closeDocument(doc.Name)
