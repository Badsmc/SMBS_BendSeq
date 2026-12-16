import unittest
from dataclasses import replace

from freecad.bendseq.core.kinematics2d.preview_mesh_3d import PreviewFace3D
from freecad.bendseq.ui.pdf_surfaces import flat_surfaces


class PdfSurfaceTests(unittest.TestCase):
    def test_internal_diagonals(self):
        for kind in ("panel_top", "punch_side", "punch_conditional", "die_side"):
            a, b, c, d = (0,0,0), (1,0,0), (1,1,1), (0,1,1)
            first = PreviewFace3D((a,b,c), kind, "A")
            second = replace(first, vertices=(d,c,a))
            surface, = flat_surfaces([first, second])
            self.assertEqual(set(surface.vertices), {a,b,c,d})
            for change in (dict(section_index=1), dict(identifier="B"),
                           dict(vertices=((0,1,2),c,a)), dict(kind="panel_edge")):
                pair = [first, replace(second, **change)]
                self.assertEqual(list(flat_surfaces(pair)), pair)

    def test_hole_in_panel(self):
        outer = [(0,0,0), (4,0,0), (4,4,0), (0,4,0)]
        inner = [(1,1,0), (3,1,0), (3,3,0), (1,3,0)]
        faces = []
        for i in range(4):
            for tri in ((outer[i-1], outer[i], inner[i]), (inner[i], inner[i-1], outer[i-1])):
                faces.append(PreviewFace3D(tri, "panel_top", "A"))
        panel, = flat_surfaces(faces)
        self.assertEqual(set(panel.vertices), set(outer))
        self.assertEqual(set(panel.holes[0]), set(inner))
