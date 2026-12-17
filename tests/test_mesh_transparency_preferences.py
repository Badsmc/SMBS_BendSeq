import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from freecad.bendseq.ui import mesh_preferences as prefs
from freecad.bendseq.ui.pdf_export_options import DEFAULT_TRANSPARENCY


class MeshTransparencyPreferences(unittest.TestCase):
    def setUp(self):
        self.data = {}
        self.group = SimpleNamespace(GetInt=self.data.get, GetFloat=self.data.get,
                                     SetInt=self.data.__setitem__, SetFloat=self.data.__setitem__)
        self.enterContext(patch.object(prefs, "_group", return_value=self.group))

    def test_round_trip_and_separate_defaults(self):
        self.assertEqual(prefs.mesh_transparency(), (35, 55))
        before_pdf = DEFAULT_TRANSPARENCY.copy()
        limits = prefs.mesh_defaults()
        prefs.save_mesh_transparency(0, 100)
        self.assertEqual(prefs.mesh_transparency(), (0, 100))
        self.assertEqual(prefs.mesh_defaults(), limits)
        self.assertEqual(DEFAULT_TRANSPARENCY, before_pdf)
        with self.assertRaises(ValueError):
            prefs.save_mesh_transparency(42, 101)
        self.assertEqual(prefs.mesh_transparency(), (0, 100))
        self.data["SheetTransparency"] = -1
        self.assertEqual(prefs.mesh_transparency(), (35, 100))

    def test_apply_refreshes_current_view_not_collision_results(self):
        page = prefs.CollisionPreferences.__new__(prefs.CollisionPreferences)
        page.form = SimpleNamespace(budget=Mock(), overlap=Mock())
        page.form.budget.value.return_value = 120
        page.form.overlap.value.return_value = .0002
        page.transparency = [Mock(), Mock()]
        page.transparency[0].value.return_value = 25
        page.transparency[1].value.return_value = 70
        page._core = None
        page.display_mode = Mock()
        page.display_mode.currentData.return_value = True
        page.shortfalls = [Mock(), Mock()]
        page.shortfalls[0].value.return_value = 1.25
        page.shortfalls[1].value.return_value = 2.
        old_hit = object()
        ws = SimpleNamespace(_mesh_sheet_transparency=35, _mesh_tool_transparency=55,
                             _collision_display_active=True, _mesh_collision_index=2,
                             _latest_mesh_collision=old_hit, _update_3d_preview=Mock(),
                             _mesh_grouped=True)
        with patch("freecad.bendseq.commands.workspace_windows.get_workspace_widget", return_value=ws), \
                patch.object(prefs, "save_mesh_grouped_view") as save_mode:
            page.saveSettings()
            page.saveSettings()
            save_mode.assert_called_with(True, None)
            self.assertEqual(ws._mesh_collision_index, 2)
            ws._update_3d_preview.assert_called_once_with(force=True)
            page.display_mode.currentData.return_value = False
            page.saveSettings()
            self.assertEqual(ws._mesh_collision_index, 0)
            self.assertFalse(ws._mesh_grouped)
            self.assertEqual(ws._update_3d_preview.call_count, 2)
        self.assertEqual(prefs.mesh_transparency(), (25, 70))
        self.assertEqual((ws._mesh_sheet_transparency, ws._mesh_tool_transparency), (25, 70))
        self.assertIs(ws._latest_mesh_collision, old_hit)
        self.assertEqual(prefs.mesh_defaults(), (120, .0002))
        self.assertEqual(prefs.shortfall_limits(), (1.25, 2.))

    def test_grouping_keeps_existing_native_preference_key(self):
        native = Mock()
        native.value.return_value = False
        with patch.object(prefs, "NativePreferences", return_value=native):
            self.assertFalse(prefs.mesh_grouped_view(None))
            native.value.assert_called_once_with("mesh/grouped_view", True, type=bool)
            prefs.save_mesh_grouped_view(True)
            native.setValue.assert_called_once_with("mesh/grouped_view", True)
