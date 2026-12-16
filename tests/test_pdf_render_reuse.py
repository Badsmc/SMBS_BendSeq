import os
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d import collision_groups as groups
from freecad.bendseq.ui import bend_instructions_pdf as pdf


class PDFReuse(TestCase):
    def test_offsets_and_reversal_change_mesh_key(self):
        cache = {}
        setup = NS(punch=NS(punch_reversed=False), die=object(), match_active_bend_length=False,
                   punch_section_spans_xm=(), die_section_spans_xm=(),
                   punch_section_offsets_xm=(), die_section_offsets_xm=())
        with patch.object(pdf, "_source_path", return_value="cad"), \
                patch.object(pdf, "native_tool_meshes", return_value=()) as build:
            for _ in range(2):
                pdf._cached_meshes(cache, setup, 50)
            self.assertEqual(build.call_count, 1)
            setup.die_section_offsets_xm = (10,)
            pdf._cached_meshes(cache, setup, 50)
            setup.punch.punch_reversed = True
            pdf._cached_meshes(cache, setup, 50)
            self.assertEqual(build.call_count, 3)

    def test_same_sample_then_different_placement(self):
        graph = NS(rooted=lambda _: (), panels=("P",))
        def hit(x):
            return dict(operation="B01", phase="APPROACH", component="P",
                        overlap_bbox_xyz_mm=dict(xmin=0,xmax=1,ymin=0,ymax=1,zmin=0,zmax=1),
                        sampled_machine_pose=dict(angles_deg={}, translation=(x,0,0),
                                                  rotation=((1,0,0),(0,1,0),(0,0,1))))
        hits = [hit(0), hit(0), hit(3), hit(3)]
        with patch.object(groups, "sample_state", wraps=groups.sample_state) as build:
            zones = groups.projected_zones(graph, "P", hits, hits[0])
            self.assertEqual(build.call_count, 2)
        self.assertEqual(zones[0]["corners_xyz"], zones[1]["corners_xyz"])
        self.assertEqual(zones[2]["corners_xyz"][0], (-3,0,0))

    def test_inset_uses_one_surface_pass(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide2 import QtCore, QtGui, QtWidgets
        except ImportError:
            try:
                from PySide6 import QtCore, QtGui, QtWidgets
            except ImportError:
                self.skipTest("Qt required")
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        vertices = ((0,0,0),(0,1,0),(1,0,0))
        part = pdf.PreviewFace3D(vertices, "panel", "P")
        frame = pdf.PreviewFace3D(vertices, "frame", "bed")
        with patch.object(pdf, "flat_surfaces", wraps=pdf.flat_surfaces) as join:
            image = pdf._diagram(QtCore, QtGui, (frame,part), (-1,-1,1,1), (-1,-1,1,1),
                                 vertices[:2], sheet_faces=(part,), active_bend="P",
                                 options=pdf.PdfOptions())
            self.assertFalse(image.isNull())
            self.assertEqual(join.call_count, 1)
