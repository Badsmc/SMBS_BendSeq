from types import SimpleNamespace as NS
import unittest

from freecad.bendseq.ui.pdf_bend_table import bend_tables, gauge_only_tables
from freecad.bendseq.ui.pdf_export_options import PdfOptions


class BendTableTest(unittest.TestCase):
    def setUp(self):
        def bend(x):
            zone = NS(fold_angle_deg=-90, outer_radius_mm=3, bend_allowance_mm=3.3)
            return NS(axis_xyz=((x,0,0),(x,50,0)), bend_zone=zone)
        self.bends = dict(A=bend(23.65), B=bend(70.95))
        self.session = NS(fold_state=NS(bends=self.bends), unfold_data=NS(thickness_mm=1.5),
                          panel_build=NS(outline_vertices_xy=((0,0),(150,0),(150,50),(0,50))))

    def test_pages_assignments_and_visibility(self):
        ops = [NS(operation_id=str(i), bend_id="A", target_angle_deg=-47) for i in range(16)]
        options = PdfOptions()
        args = (self.session, "A&B", ops, ["23.65"]*len(ops), NS(punch=NS(name="P1")),
                {"15":NS(punch=NS(name="P2"))}, [], options, None, None, {}, lambda a:"Down")
        first, last = bend_tables(*args)
        self.assertIn("A&amp;B", first)
        self.assertIn("1.50 mm", first)
        self.assertEqual(first.count("P1"), 1)
        self.assertEqual(first.split("</table>")[-2].count(">P01</b>"), 15)
        self.assertIn(">P02</b>", last)
        self.assertIn("P2", last)
        self.assertIn("47.00°", last)
        self.assertIn(">16</b>", last)
        options.visible["punch"] = False
        options.content["gauge_text"] = False
        html = next(bend_tables(*args))
        self.assertNotIn("Punch", html)
        self.assertIn("23.65", html)

    def test_both_dimensions_and_staged_measurements(self):
        from freecad.bendseq.ui.localization import tr
        ops = [NS(operation_id=f"A.{i}", bend_id="A", target_angle_deg=angle)
               for i, angle in enumerate((30, 60), 1)]
        options = PdfOptions()
        stops = ["89.56*", "89.22*"]
        args = (self.session, "Sirmi toe", ops, stops, None, {}, [], options,
                None, None, {}, lambda _: "Up")
        html = next(bend_tables(*args, folded_lengths=[89.80, 90.24]))
        for needle in ("89.56*", "89.80", "90.24", tr("pdf_calculated"), tr("pdf_flange_note")):
            self.assertIn(needle, html)
        self.assertIn("90.24", next(gauge_only_tables(ops, stops, [89.80, 90.24])))
        options.content["folded_edge_length"] = False
        html = next(bend_tables(*args, folded_lengths=[89.80, 90.24]))
        self.assertIn("89.56*", html)
        self.assertNotIn("90.24", html)
        self.assertNotIn(tr("pdf_flange_note"), html)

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

    def test_clamp_notes_and_tool_names_are_outside_cells(self):
        from freecad.bendseq.ui.localization import tr
        from html import escape
        ops = [NS(operation_id=str(i), bend_id="A", target_angle_deg=90.) for i in range(16)]
        def setup(count, turned=False):
            return NS(punch=NS(name="High & long", tool_id="PX", punch_reversed=turned),
                      die=NS(name="Die <12>", tool_id="V12"),
                      station_unsupported=True, preview_clamp_minimum=count)
        first, last = bend_tables(self.session, "Test", ops, ["10"]*16, setup(2),
                                  {"1":setup(3, True)}, [], PdfOptions(), None, None, {}, lambda _: "Up")
        for block in (first, last):
            table, notes = block.rsplit("</table>", 1)
            self.assertNotIn("High &amp; long", table)
            self.assertIn(">P01</b>", table)
            self.assertIn(">D01</b>", table)
            self.assertEqual(notes.count("High &amp; long (PX)"), 1)
            self.assertEqual(notes.count("Die &lt;12&gt; (V12)"), 1)
            warning = escape(tr("single_clamp_preview", count=2))
            self.assertNotIn(warning, table)
            self.assertEqual(notes.count(warning), 1)
        self.assertIn("180°", first)
        self.assertIn("<sup>2</sup>", first)
        self.assertNotIn("<sup>", last)
