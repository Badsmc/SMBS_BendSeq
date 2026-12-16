from types import SimpleNamespace as NS
import unittest

from freecad.bendseq.ui.bend_instructions_pdf import (
    PdfOptions, _finding_tables, _operation_html, _overview_html,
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

    def test_overview_retains_sequence_numbers(self):
        setup = NS(punch=NS(name="P", tool_id="P"), die=None)
        html = _overview_html(NS(), [self.op]*10, [[""]*6]*10, setup, None, None, [],
                              self.options, {"B<7": setup}, offset=8, limit=10)
        self.assertIn("9, 10", html)
        self.assertIn("<h1>Tooling</h1>", html)
        self.assertNotIn("Bending sequence", html)
        self.assertNotIn("Flat flange", html)
        self.assertNotIn("smbs-flat", html)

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
