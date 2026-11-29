"""Qt-backed integration contract for the multi-station operator sheets."""
import os
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import patch

import test_station_cycle
from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig
from freecad.bendseq.ui.bend_instructions_pdf import _station_plan_pages, export_bend_instructions_pdf
from freecad.bendseq.ui.pdf_export_options import DEFAULT_VISIBLE, PdfOptions

try:
    from PySide6 import QtCore, QtGui
except ImportError:
    try:
        from PySide2 import QtCore, QtGui
    except ImportError:
        QtCore = QtGui = None


@skipIf(QtGui is None, "Requires a Qt runtime")
class StationPdfTests(TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.application = QtGui.QGuiApplication.instance() or QtGui.QGuiApplication([])

    def setUp(self):
        fixture = test_station_cycle.StationCycleTests()
        fixture.setUp()
        outlines = dict(fixture.outlines, flange=((0, 3), (20, 3), (20, 22), (0, 22)))
        self.session = SimpleNamespace(part_label="Two stations", station_draft=fixture.setup,
                                       controller=fixture.source, panel_vertices_xy=outlines,
                                       unfold_data=None)
        self.workspace = SimpleNamespace(
            session=self.session, _manual_sequence_prefix=(), cycle_config=CycleConfig(),
            tool_library=SimpleNamespace(load_tool=lambda tool_id, kind: fixture.profiles[kind.lower(), tool_id]),
            _effective_operation_orientation_map=lambda: {"A.1": False, "A.2": True},
            _station_backgauge_target=lambda *args: ((-100,), (-15, 2), ""),
        )
        self.options = PdfOptions(station_plan=True, visible=dict(DEFAULT_VISIBLE, gauge=False, clamps=False))

    def render(self, options):
        synthetic_tool = SimpleNamespace(sections=(), span_xm=(-125.0, -75.0))
        triangles = (((-125, 0, 0), (-75, 0, 0), (-125, 0, 2)),)
        meshes = (("S1", "punch", synthetic_tool, triangles),)
        with patch("freecad.bendseq.core.kinematics2d.mounted_station_preview.mounted_station_meshes",
                   return_value=meshes):
            return _station_plan_pages(self.workspace, self.session.controller.operation_steps,
                                       options, QtCore, QtGui)

    def test_layout_images_gauge_and_distinct_prebend_and_finish_assignments(self):
        overview, pages, images = self.render(self.options)
        self.assertIn("150 mm", overview)
        self.assertIn("1. S1", pages[0])
        self.assertIn("2. S2", pages[1])
        self.assertTrue(all("S = -15.00 mm" in page for page in pages))
        self.assertEqual(len(images), 5)
        self.assertEqual(self.session.controller.fold_state.angles, {"A": 0.0})
        with TemporaryDirectory() as temp, patch(
            "freecad.bendseq.core.kinematics2d.mounted_station_preview.mounted_station_meshes",
            return_value=(),
        ):
            path = Path(temp) / "stations.pdf"
            export_bend_instructions_pdf(self.workspace, path, QtCore, QtGui, (), options=self.options)
            self.assertEqual(path.read_bytes()[:5], b"%PDF-")

    def test_missing_assignment_falls_back_to_text_and_explains_missing_geometry(self):
        setup = self.session.station_draft
        self.session.station_draft = replace(setup, assignments=(setup.assignments[0],))
        options = replace(self.options, content=dict(self.options.content, overview=False))
        overview, pages, images = self.render(options)
        self.assertEqual((overview, images), ("", []))
        self.assertIn("Unassigned", pages[1])
        self.assertIn("A.2: no assigned station", pages[1])
