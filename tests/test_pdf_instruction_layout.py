from types import SimpleNamespace as NS
import unittest

from freecad.bendseq.ui.bend_instructions_pdf import (
    PdfOptions, _finding_tables, _operation_html,
)


class InstructionLayoutTest(unittest.TestCase):
    def setUp(self):
        self.op = NS(operation_id="B<7", bend_id="B07", kind="FINISH", target_angle_deg=-90)
        self.options = PdfOptions()

    def test_operator_values_and_findings(self):
        html = _operation_html(2, 9, self.op, -45, True, [("Punch", "A&B")], self.options,
                               conditional="Left 10 mm", hits=[{}, {"conditional": True}], wide=True)
        for text in ("03 / 09", "B&lt;7", "Finish bend", "-45.00° → -90.00°", "Down", "180°",
                     "Left 10 mm", "A&amp;B", "Confirmed: 1", "Conditional: 1"):
            self.assertIn(text, html)
        self.assertLess(html.index("smbs-2-before"), html.index("smbs-2-after"))

    def test_single_view_does_not_reserve_second_column(self):
        self.options.content["after"] = False
        html = _operation_html(0, 1, self.op, 0, False, [], self.options, wide=True)
        self.assertIn('width="640"', html)
        self.assertNotIn("smbs-0-after", html)
        self.assertNotIn("Mesh ·", html)

    def test_long_collision_report_keeps_every_finding(self):
        hit = dict(operation="B07", phase="forming", angle_deg=45, tool="P", occ_overlap_volume_mm3=1)
        group = [dict(hit, component=f"P{i:02d}", conditional=i%2) for i in range(21)]
        sheets = _finding_tables(group, hit, "map.png", "A<B")
        self.assertEqual(len(sheets), 3)
        for html in sheets:
            self.assertIn("Confirmed: 11", html)
            self.assertIn("Conditional: 10", html)
            self.assertIn("A&lt;B", html)
        for item in group:
            self.assertEqual("".join(sheets).count(item["component"]), 1)

    def test_operator_camera_and_pdf_have_same_handedness(self):
        from freecad.bendseq.ui.operator_view import project, EYE
        basis = [(1,0,0), (0,1,0), (0,0,1)]
        right, down = zip(*(project(v) for v in basis))
        up = [-x for x in down]
        for i in range(3):
            self.assertAlmostEqual(right[i-2]*up[i-1] - right[i-1]*up[i-2], EYE[i])
        self.assertLess(EYE[0], 0)
        self.assertGreater(EYE[2], 0)
