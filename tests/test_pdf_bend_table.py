from types import SimpleNamespace as NS
import unittest

from freecad.bendseq.ui.pdf_bend_table import bend_tables, _outside_flange
from freecad.bendseq.ui.pdf_export_options import PdfOptions


class BendTableTest(unittest.TestCase):
    def setUp(self):
        def bend(x):
            zone = NS(fold_angle_deg=-90, outer_radius_mm=3, bend_allowance_mm=3.3)
            return NS(axis_xyz=((x,0,0),(x,50,0)), bend_zone=zone)
        self.bends = dict(A=bend(23.65), B=bend(70.95))
        self.session = NS(fold_state=NS(bends=self.bends), unfold_data=NS(thickness_mm=1.5),
                          panel_build=NS(outline_vertices_xy=((0,0),(150,0),(150,50),(0,50))))

    def test_outside_edge_and_between_bends(self):
        self.assertEqual(_outside_flange(self.session, "A"), (25.0, (None,)))
        self.assertEqual(_outside_flange(self.session, "B"), (50.0, ("A",)))
        self.bends["A"].bend_zone = None
        self.assertIsNone(_outside_flange(self.session, "B"))

    def test_pages_assignments_and_visibility(self):
        ops = [NS(operation_id=str(i), bend_id="A", target_angle_deg=-47) for i in range(16)]
        options = PdfOptions()
        args = (self.session, "A&B", ops, ["23.65"]*len(ops), NS(punch=NS(name="P1")),
                {"15":NS(punch=NS(name="P2"))}, [], options, None, None, {}, lambda a:"Down")
        first, last = bend_tables(*args)
        self.assertIn("A&amp;B", first)
        self.assertIn("1.50 mm", first)
        self.assertEqual(first.count("P1"), 15)
        self.assertIn("P2", last)
        self.assertIn("47.00°", last)
        self.assertIn(">16</b>", last)
        options.visible["punch"] = False
        options.content["gauge_text"] = False
        html = next(bend_tables(*args))
        self.assertNotIn("Punch", html)
        self.assertIn("23.65", html)

    def test_opt_in_marks_dimension_and_endpoint_without_hiding_stop(self):
        from math import radians
        from freecad.bendseq.ui.localization import tr

        # Sirmi toe: visible DXF spans, thickness 1.5, inside radius 1, K=0.31.
        zone = NS(fold_angle_deg=60, outer_radius_mm=2.5,
                  bend_allowance_mm=radians(60) * (1 + 1.5 * .31))
        axes = {"L": -83.6964975756, "A": -14.3236965333, "B": 14.3236965333,
                "R": 83.6964975756}
        session = NS(
            fold_state=NS(bends={bid: NS(axis_xyz=((x, -12.5, 0), (x, 12.5, 0)), bend_zone=zone)
                                 for bid, x in axes.items()}),
            unfold_data=NS(thickness_mm=1.5),
            panel_build=NS(outline_vertices_xy=((-103.8862195126, -12.5), (103.8862195126, -12.5),
                                                (103.8862195126, 12.5), (-103.8862195126, 12.5))),
        )
        ops = [NS(operation_id=bid, bend_id=bid, target_angle_deg=60) for bid in ("A", "L")]
        options = PdfOptions()
        args = (session, "Sirmi toe", ops, ["89.56", "20.19*"], None,
                {}, [], options, None, None, {}, lambda _: "Up")
        default = next(bend_tables(*args))
        self.assertIn("20.19*", default)
        self.assertNotIn(tr("pdf_outside"), default)
        self.assertNotIn(tr("pdf_flange_note"), default)
        options.content["calculated_flange"] = True
        shown = next(bend_tables(*args))
        self.assertIn("20.19*", shown)
        self.assertIn("30.00<br>↔ B", shown)
        self.assertIn("20.87<br>↔ " + tr("pdf_flange_edge"), shown)
        self.assertIn(tr("pdf_flange_note"), shown)

    def test_flat_line_colors_follow_first_use(self):
        from freecad.bendseq.ui.pdf_bend_table import bend_colors
        ops = [NS(bend_id=str(i)) for i in range(60)]
        colors = bend_colors(ops + [ops[1]])
        self.assertEqual(len(set(colors.values())), 60)
        self.assertEqual(colors["1"], bend_colors(ops[:2])["1"])

    def test_fill_columns_before_continuing(self):
        for landscape, limit in ((False, 15), (True, 20)):
            for count in (4, 10, limit, limit+1, 2*limit+3):
                with self.subTest(landscape=landscape, count=count):
                    ops = [NS(operation_id=f"OP{i}", bend_id="A", target_angle_deg=90)
                           for i in range(1, count+1)]
                    opts = PdfOptions(landscape=landscape)
                    opts.content.update(gauge_text=False, tool_details=False)
                    blocks = list(bend_tables(self.session, "Demo", ops, ["23.65"] * count, None, {}, [], opts,
                                              None, None, {}, lambda _: "Up"))
                    self.assertEqual(len(blocks), (count+limit-1)//limit)
                    for i in range(1, count+1):
                        self.assertIn(f">OP{i}</td>", blocks[(i-1)//limit])

    def test_segment_shades_and_nominal_lengths(self):
        from freecad.bendseq.ui.pdf_bend_table import _segment_rows
        ops = [NS(operation_id=str(i), bend_id="A") for i in range(16)]
        opts = PdfOptions()
        parts = ((25, "left", 5), (25, "", 0))
        other = ((25, "", 0), (25, "right", 5))
        die = ((25, "", 0), (25, "", 0))
        def setup(punch):
            return NS(punch=NS(name="P"), die=NS(name="D"), match_active_bend_length=True,
                      virtual_segments=(punch, die))
        rows, shades = _segment_rows(self.session, ops, setup(parts), {"1":setup(other)}, opts)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1][0], "25 + 25")
        self.assertEqual(shades[0], shades[15])
        self.assertNotEqual(shades[0], shades[1])
        opts.content["segment_text"] = False
        self.assertEqual(_segment_rows(self.session, ops, setup(parts), {}, opts), ([], []))

    def test_applied_spans_follow_machine_order(self):
        from freecad.bendseq.ui.pdf_bend_table import _segment_rows
        ops = [NS(operation_id="1", bend_id="A")]
        setup = NS(punch=NS(name="P"), die=NS(name="D"), match_active_bend_length=False,
                   punch_section_spans_xm=((0, 40), (-10.5, 0)), die_section_spans_xm=((-25, 25),))
        rows, _ = _segment_rows(self.session, ops, setup, {}, PdfOptions())
        self.assertEqual([cells for _, cells in rows], [["10.5 + 40"], ["50"]])
        setup.die_section_spans_xm = ()
        rows, _ = _segment_rows(self.session, ops, setup, {}, PdfOptions())
        self.assertEqual(rows[1][1], ["—"])
