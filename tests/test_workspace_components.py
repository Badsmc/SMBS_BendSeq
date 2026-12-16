"""Cross-component checks independent of a running FreeCAD GUI."""
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from freecad.bendseq.commands.backgauge_preview import backgauge_preview_mixin
from freecad.bendseq.commands.coin_preview import coin_preview_mixin
from freecad.bendseq.commands.occ_review import occ_review_mixin
from freecad.bendseq.commands.occ_validation import occ_validation_mixin
from freecad.bendseq.commands.playback import playback_mixin
from freecad.bendseq.commands.press_cycle_controls import press_cycle_controls_mixin
from freecad.bendseq.commands.project_storage import project_storage_mixin


class Workspace(
    coin_preview_mixin(Mock()), backgauge_preview_mixin(Mock()),
    project_storage_mixin(Mock()), press_cycle_controls_mixin(None, Mock(), Mock()),
    playback_mixin(10, Mock(), Mock(), Mock(), Mock()),
    occ_review_mixin(None, Mock()), occ_validation_mixin(None, None, Mock()),
):
    pass


class ComponentTests(unittest.TestCase):
    def setUp(self):
        self.panel = Workspace()
        self.panel.session = NS(bend_order=("B", "A"))

    def test_document_binding_ignores_active_tab(self):
        panel = self.panel
        panel._smbs_document_name = "PartA"
        app = Mock()
        app.ParamGet.return_value.GetString.return_value = "English"
        with patch.dict(sys.modules, {"FreeCAD": app}):
            self.assertIs(panel._bound_smbs_document(), app.getDocument.return_value)
            app.getDocument.assert_called_once_with("PartA")
            app.getDocument.return_value = None
            with self.assertRaises(RuntimeError):
                panel._bound_smbs_document()

    def test_live_report_requires_order_and_tool_match(self):
        panel = self.panel
        report = {"native_tooling_identity": "A",
                  "manual_3d_validation": {"requested_bends": ["B", "A"]}}
        panel._last_manual_sequence_report = report
        panel._current_native_tooling_identity = lambda: "A"
        self.assertIs(panel._matching_manual_occ_report(("B", "A")), report)
        self.assertIsNone(panel._matching_manual_occ_report(("A", "B")))
        panel._current_native_tooling_identity = lambda: "B"
        self.assertIsNone(panel._matching_manual_occ_report(("B", "A")))

    def test_closed_preview_and_empty_session(self):
        panel = self.panel
        panel._closing = True
        self.assertFalse(panel._update_3d_preview())
        panel._closing = False
        panel._qt_is_valid = lambda item: True
        panel.timer = Mock()
        panel.session = None
        panel.status = Mock()
        panel._preview_3d = Mock()
        panel._coin_frame_status = Mock()
        self.assertTrue(panel._update_3d_preview())
        panel._preview_3d.clear_preview.assert_called_once()
        panel._validate_export_manual_order()
        panel.status.setText.assert_called_once()

    def test_partial_playback_and_fixed_stations(self):
        panel = self.panel
        panel.session.controller = NS(is_bend_completed=lambda bid: bid == "B")
        panel._partial_preview_limit = 1
        self.assertTrue(panel._limited_preview_complete())
        panel._partial_preview_limit = 2
        self.assertFalse(panel._limited_preview_complete())
        panel.backgauge_model = NS(automatic=False, cad_station_xm_mm=-100,
                                   cad_second_station_xm_mm=100)
        self.assertEqual(panel._gauge_stations_for_index(0), (-100, 100))
