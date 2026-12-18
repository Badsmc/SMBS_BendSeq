"""The S dimension survives hidden CAD and follows the actual loading pose."""
from math import cos, radians, sin
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock

from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D, BackgaugePosition2D
from freecad.bendseq.core.kinematics2d.preview_mesh_3d import PreviewFace3D
from freecad.bendseq.ui.pdf_backgauge import gauge_for_pdf
from freecad.bendseq.ui.pdf_bend_table import gauge_only_tables
from freecad.bendseq.ui.pdf_export_options import PdfOptions


def flange(angle, x=0, base=30, length=20):
    end = base + length * cos(radians(angle))
    z = length * sin(radians(angle))
    return (PreviewFace3D(((base,x-12,0),(end,x-12,z),(end,x+12,z),(base,x+12,0)), "panel_top", "P1"),)


class PdfBackgaugeTest(TestCase):
    def setUp(self):
        self.op = NS(bend_id="B10", operation_id="B10.2")
        self.ws = NS(backgauge_model=None,
                     session=NS(part_label="Part", controller=NS(has_stages=True)))

    def test_preceding_non_right_bend_changes_projected_dimension(self):
        for angle, value in [(0, "50.00*"), (60, "40.00*"), (90, "30.00*")]:
            with self.subTest(angle=angle):
                gauge = gauge_for_pdf(self.ws, 0, self.op, flange(angle, x=-100), -100)
                self.assertEqual(gauge.table_value(), value)
                self.assertEqual(gauge.stations, (-100,))
                self.assertIn("S = " + value[:-1], gauge.card_value())
                self.assertFalse(gauge.draw_cad)
                self.assertAlmostEqual(gauge.stop.z_mm, 10.0 if angle == 90 else 20 * sin(radians(angle)), places=5)

    def test_cad_toggle_does_not_hide_configuration_or_geometry(self):
        model = BackgaugeModel2D(10, 4, {}, automatic=True, edge_clearance_mm=1,
                                 cad_geometry_enabled=False)
        self.ws.backgauge_model = model
        nominal = gauge_for_pdf(self.ws, 0, self.op, flange(60), 0)
        self.assertEqual(nominal.table_value(), "41.00*")
        self.ws.backgauge_model = BackgaugeModel2D(10, 4, {"B10": BackgaugePosition2D(38, 4)},
                                                  cad_geometry_enabled=False)
        manual = gauge_for_pdf(self.ws, 0, self.op, flange(60), 0)
        self.assertEqual(manual.table_value(), "33.00*")

    def test_cad_limit_failure_has_nominal_value_but_no_false_contact(self):
        self.ws.backgauge_model = BackgaugeModel2D(10, 4, {}, automatic=True, cad_geometry_enabled=True)
        self.ws.session.controller.has_stages = False
        self.ws._backgauge_preview_position = Mock(return_value=(None, "Z limit"))
        gauge = gauge_for_pdf(self.ws, 0, self.op, flange(60), 0)
        self.assertEqual(gauge.table_value(), "40.00*")
        self.assertIn("Z limit", gauge.card_value())
        self.assertFalse(gauge.draw_cad)

    def test_tapered_edge_is_measured_at_finger_not_farthest_corner(self):
        sheet = (PreviewFace3D(((0,-10,0),(30,-10,0),(50,10,0),(0,10,0)), "panel_top", "P1"),)
        gauge = gauge_for_pdf(self.ws, 0, self.op, sheet, 0)
        self.assertEqual(gauge.table_value(), "40.00*")
        self.assertEqual(gauge.stations, (0,))

    def test_never_substitute_flat_dimension_or_front_edge(self):
        gauge = gauge_for_pdf(self.ws, 0, self.op, flange(0, base=-50), 0)
        self.assertEqual(gauge.table_value(), "—")
        self.assertIn("rear edge", gauge.card_value())
        self.assertIsNone(gauge.stop)

    def test_legacy_checkbox_cannot_hide_stop_distance_and_flat_only_has_table(self):
        from dataclasses import asdict
        prefs = asdict(PdfOptions())
        prefs["content"]["gauge_text"] = False
        self.assertTrue(PdfOptions.from_saved(prefs).includes("gauge_text"))
        table, = gauge_only_tables([self.op], ["40.00*"])
        self.assertIn("B10.2", table)
        self.assertIn("40.00*", table)

    def test_both_fingers_must_contact_at_the_stop_height(self):
        from freecad.bendseq.ui.localization import tr
        self.ws.backgauge_model = BackgaugeModel2D(10, 4, {}, automatic=True, cad_geometry_enabled=True)
        self.ws.session.controller.has_stages = False
        self.ws._gauge_limit_geometry = lambda i: ((), (-2., 2.), (), ())
        for x, z, nominal in [(5., 0., False), (5., 8., True), (40., 0., True)]:
            with self.subTest(x=x, z=z):
                self.ws._gauge_stations_for_index = lambda i: (-5., x)
                self.ws._backgauge_preview_position = lambda i: (BackgaugePosition2D(50., z), "")
                gauge = gauge_for_pdf(self.ws, 0, self.op, flange(0), 0)
                self.assertEqual(gauge.nominal, nominal)
                table, = gauge_only_tables([self.op], [gauge.table_value()])
                self.assertEqual(tr("pdf_calculated") in table.split("</table>")[0], nominal)

    def test_recess_cannot_win_over_broad_support(self):
        from freecad.bendseq.core.kinematics2d.gauge_preview import centered_gauge_stations
        faces = flange(0, 0, 0, 10.65) + (
            PreviewFace3D(((0,12,0),(8.15,12,0),(8.15,14.5,0),(0,14.5,0)), "panel_top", "P1"),)
        self.assertEqual(centered_gauge_stations(faces, 2), (-6.,6.))
        self.assertEqual(centered_gauge_stations(faces, 2, 14.), (-7.,7.))

    def test_overlapping_fingers_do_not_confirm_contact(self):
        from freecad.bendseq.ui.pdf_backgauge import _contact_at_stations
        self.ws.backgauge_model = BackgaugeModel2D(10,4,{},automatic=True,cad_geometry_enabled=True)
        self.ws._gauge_limit_geometry = lambda i: ((0,5,-4,4,-2,2), (-2.,2.), (), ())
        self.assertFalse(_contact_at_stations(self.ws, 0, BackgaugePosition2D(50.,0.),
                                             (-1.,1.), flange(0)))

    def test_remote_flange_cannot_move_finger_off_machine(self):
        faces = flange(0, x=-1202.67, base=0, length=10.5433) + flange(0, base=0, length=8.5433)
        gauge = gauge_for_pdf(self.ws, 0, self.op, faces, 0, bend_length=167., ram_width=1965.)
        self.assertEqual(gauge.stations, (0.,))
        self.assertEqual(gauge.table_value(), "8.54*")
        self.assertIsNone(gauge_for_pdf(self.ws, 0, self.op, faces[:1], 0,
                                         bend_length=167., ram_width=1965.).stop)

    def test_nearer_edge_hidden_at_same_x_is_not_a_contact(self):
        faces = flange(0, base=0, length=8.54) + flange(0, base=0, length=10.54)
        gauge = gauge_for_pdf(self.ws, 0, self.op, faces, 0, bend_length=167.)
        self.assertEqual(gauge.table_value(), "10.54*")

    def test_stop_body_cannot_cross_ram_limit(self):
        from freecad.bendseq.commands.backgauge_preview import backgauge_preview_mixin
        panel = backgauge_preview_mixin(lambda _: None)()
        panel._preview_3d = NS(_machine=NS(ram_mount_width=1965.))
        panel._gauge_limit_geometry = lambda *a: ((0, 5, -12, 12, 0, 5), (0, 5), (), ())
        panel.backgauge_model = BackgaugeModel2D(10,4,{},automatic=True,cad_geometry_enabled=True)
        for x in (-1202.67, -975., 975.):
            pos, note = panel._limit_gauge_height(0, BackgaugePosition2D(8.54, 1.), 1., stations=(x,))
            self.assertIsNone(pos)
            self.assertTrue(note)

    def test_fixed_spacing_accepts_separate_tabs_but_not_overtravel(self):
        from freecad.bendseq.core.kinematics2d.gauge_preview import centered_gauge_stations
        faces = flange(0, -30, 0, 8.54) + flange(0, 30, 0, 8.54) + flange(0, 0, 0, 10.54)
        self.assertEqual(centered_gauge_stations(faces, 2, 60., window=(-45,45)), (-30.,30.))
        self.assertEqual(centered_gauge_stations(faces, 2, 60., window=(-25,25)), ())

    def test_shifted_station_uses_only_the_reachable_part_of_the_edge(self):
        gauge = gauge_for_pdf(self.ws, 0, self.op, flange(0, 980, 0, 8.54),
                              980, bend_length=24., ram_width=1965.)
        self.assertEqual(gauge.stations, (975.25,))
        self.assertEqual(gauge.table_value(), "8.54*")
