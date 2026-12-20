"""Thickness checks must not depend on the orientation of a previous fold."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d import tooling_25d as tooling
if __package__:
    from .test_pdf_folded_dimension import _sheet
else:
    from test_pdf_folded_dimension import _sheet


class SectionThickness(TestCase):
    def setUp(self):
        self.state, _, self.panels = _sheet(t=1.5, angle=-90, inner=1.2, k=.3505)
        self.setup = tooling.ToolingSetup2D()
        self.setup.die = SimpleNamespace(
            validation_status=tooling.ValidationStatus.GEOMETRY_VERIFIED,
            die_datums=object(), working_datum=(0, 0))

    def test_rotated_parent_and_prebend(self):
        with patch("logging.Logger.warning") as warning:
            for parent, active in ((0, 0), (-45, 0), (-90, 0), (-90, 35)):
                self.state.set_angle("B01", parent)
                self.state.set_angle("B02", active)
                section = self.state.cross_section_2d("B02", self.panels)
                if parent == -90 and active == 0:
                    heights = [z for _, z in section["zone_polygon"]]
                    self.assertAlmostEqual(max(heights) - min(heights), 2.711, places=3)
                self.assertAlmostEqual(section["profile_thickness_mm"], 1.5)
                self.setup.align_to_cross_section(section)
                self.assertEqual(self.setup.sheet_top_z_mm, 1.5)
            warning.assert_not_called()

    def test_mismatch_reports_bend_and_keeps_authoritative_thickness(self):
        section = self.state.cross_section_2d("B02", self.panels)
        with self.assertLogs(tooling.__name__, level="WARNING") as messages:
            self.setup.align_to_cross_section(section, thickness_mm=1.8)
        self.assertIn("B02", messages.output[0])
        self.assertIn("1.500 mm", messages.output[0])
        self.assertIn("1.800 mm", messages.output[0])
        self.assertEqual(self.setup.sheet_top_z_mm, 1.8)
