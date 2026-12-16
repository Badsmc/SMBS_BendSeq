import unittest
from types import SimpleNamespace as NS
from freecad.bendseq.ui.tool_segment_display import marked_sections, punch_marks, mark_label
from freecad.bendseq.ui.bend_instructions_pdf import _tools_for_diagram


class ConditionalDisplayTest(unittest.TestCase):
    def setUp(self):
        self.tool = NS(span_xm=(-50, 50), sections=())
        self.tri = (((-50, 0, 0), (50, 0, 0), (50, 0, 10)),)
        self.setup = NS(punch=NS(), match_active_bend_length=True,
                        virtual_segments=(((100,"left",10),(100,"right",15)), ()))

    def test_exact_width_and_original_section_indices(self):
        groups = list(marked_sections(self.tool, self.tri, ((-50,0),(0,50)), (10,15)))
        self.assertEqual([(i,span,m) for i,span,_,m in groups],
                         [(0,(-50,-40),True),(0,(-40,0),False),
                          (1,(0,35),False),(1,(35,50),True)])
        self.assertEqual(punch_marks(self.setup, 100), (10,15))
        self.assertIsNone(punch_marks(self.setup, 25))
        self.assertNotIn("right", mark_label((10,0), str))

    def test_pdf_punch_only(self):
        meshes = [(kind,self.tool,self.tri) for kind in ("punch","die")]
        faces = _tools_for_diagram(self.setup,100,12,meshes)
        bands = [face for face in faces if face.kind=="punch_conditional"]
        self.assertTrue(bands)
        for face in bands:
            xs = [v[1] for v in face.vertices]
            self.assertTrue(max(xs)<=-40 or min(xs)>=35)
        self.assertEqual(sum(f.kind=="die_side" for f in faces),1)
