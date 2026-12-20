"""Preference pages should work before a part is loaded and while Tasks is open."""
import os
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace as NS

from freecad.bendseq.ui import workbench_preferences as pages, pdf_export_task as pdf
from freecad.bendseq.commands.workspace_runtime import _qt


class PreferencePages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            cls.core, cls.gui, cls.qt = _qt()
        except ImportError:
            raise unittest.SkipTest("Qt unavailable")
        cls.app = cls.qt.QApplication.instance() or cls.qt.QApplication([])

    def test_general_default_apply_and_cancel(self):
        data = {}
        group = NS(GetBool=data.get, SetBool=data.__setitem__, GetInt=data.get)
        with patch.object(pages, "_general_group", return_value=group):
            page = pages.GeneralPreferences()
            self.assertFalse(page.hide_popup.isChecked())
            page.hide_popup.setChecked(True)
            self.assertFalse(pages.manufacturing_popup_hidden())
            page.loadSettings()
            self.assertFalse(page.hide_popup.isChecked())
            page.hide_popup.setChecked(True)
            page.saveSettings()
            reopened = pages.GeneralPreferences()
            self.assertTrue(reopened.hide_popup.isChecked())
            page.hide_popup.setChecked(False)
            page.saveSettings()
            self.assertFalse(pages.manufacturing_popup_hidden())

    def test_autosave_controls_and_live_timer(self):
        from freecad.bendseq.commands.project_storage import project_storage_mixin
        panel = project_storage_mixin(None)()
        panel._recovery_ready = True
        panel._recovery_timer = self.core.QTimer()
        data = {}
        group = NS(GetBool=data.get, SetBool=data.__setitem__,
                   GetInt=data.get, SetInt=data.__setitem__)
        with patch.object(pages, "_general_group", return_value=group), patch(
                "freecad.bendseq.commands.workspace_windows.get_workspace_widget", return_value=panel):
            page = pages.GeneralPreferences()
            self.assertEqual(pages.recovery_settings(), (True, True, 120))
            page.interval.setValue(300)
            page.saveSettings()
            self.assertEqual(panel._recovery_timer.interval(), 300000)
            self.assertTrue(panel._recovery_timer.isActive())
            page.timed.setChecked(False)
            page.saveSettings()
            self.assertFalse(panel._recovery_timer.isActive())
            self.assertTrue(panel._recovery_enabled)
            self.assertFalse(page.interval.isEnabled())
            page.autosave.setChecked(False)
            self.assertFalse(page.timed.isEnabled())
            page.saveSettings()
            self.assertFalse(panel._recovery_enabled)
            panel._autosave_plan()
            page = pages.GeneralPreferences()
            self.assertEqual(page.original, (False, False, 300))
            page.autosave.setChecked(True)
            page.timed.setChecked(True)
            self.assertTrue(page.interval.isEnabled())
            page.loadSettings()
            self.assertFalse(page.autosave.isChecked())

    def test_simulation_defaults_and_apply(self):
        data = {}
        group = NS(GetString=data.get, GetFloat=data.get, SetString=data.__setitem__,
                   SetFloat=data.__setitem__)
        panel = Mock(_closing=False)
        with patch.object(pages, "_group", return_value=group), patch(
                "freecad.bendseq.commands.workspace_windows.get_workspace_widget", return_value=panel):
            page = pages.SimulationPreferences()
            page.saveSettings()
            panel.apply_simulation_preferences.assert_not_called()
            self.assertTrue(page.cycle_group.isEnabled())
            page.mode.setCurrentIndex(0)
            self.assertFalse(page.cycle_group.isEnabled())
            self.assertTrue(page.inputs["bend_rate_deg_s"].isEnabled())
            page.inputs["bend_rate_deg_s"].setValue(120)
            page.inputs["bottom_dwell_s"].setValue(.25)
            page.saveSettings()
            mode, config = pages.simulation_defaults()
            self.assertEqual(mode.value, "BEND_ONLY")
            self.assertEqual(config.bend_rate_deg_s, 120)
            self.assertEqual(config.bottom_dwell_s, .25)
            panel.apply_simulation_preferences.assert_called_once_with(mode, config)
            data["bend_rate_deg_s"] = -1
            self.assertGreater(pages.simulation_defaults()[1].bend_rate_deg_s, 0)

    def test_mesh_task_only_has_run_button(self):
        from freecad.bendseq.commands import mesh_review
        from freecad.bendseq.ui.localization import tr
        opened = []
        run_check = Mock()
        review = mesh_review.mesh_review_mixin(
            self.core, self.gui, self.qt, Mock(), lambda *_: False,
            lambda _, dialog, *_args: opened.append(dialog))
        class Workspace(self.qt.QWidget, review):
            def _run_mesh_sequence_check(self):
                run_check()
        panel = Workspace()
        panel.session = object()
        panel._task_progress_busy = False
        with patch.object(mesh_review, "set_action_icon"):
            panel._open_mesh_menu()
        dialog, = opened
        run, = dialog.findChildren(self.qt.QWidget)
        self.assertIsInstance(run, self.qt.QPushButton)
        self.assertEqual(run.text(), tr("run_mesh"))
        run.click()
        run_check.assert_called_once_with()

    def test_pdf_round_trip_and_cancel(self):
        data = {}
        prefs = NS(value=lambda k, d, **kw: data.get(k, d), setValue=data.__setitem__)
        with patch.object(pdf, "NativePreferences", return_value=prefs), patch.object(pdf, "set_action_icon"):
            page = pages.PdfPreferences()
            count = next(spin for spin in page.form.findChildren(self.qt.QSpinBox) if spin.maximum() == 10)
            count.setValue(8)
            self.assertFalse(data)
            page.saveSettings()
            count.setValue(2)
            page.loadSettings()
            self.assertEqual(count.value(), 8)
            self.assertEqual(pdf.pdf_options(prefs).positions_per_page, 8)

    def test_pdf_section_dependencies_preserve_values(self):
        from freecad.bendseq.ui.localization import tr
        prefs = NS(value=lambda k, d, **kw: d)
        with patch.object(pdf, "NativePreferences", return_value=prefs), patch.object(pdf, "set_action_icon"):
            page = pages.PdfPreferences()
            tabs = page.form.findChild(self.qt.QTabWidget)
            self.assertEqual(tabs.count(), 3)
            controls = {w.accessibleName(): w for w in page.form.findChildren(self.qt.QCheckBox)}
            cards = controls[tr("bend_instructions")]
            before = controls[tr("pdf_content_before")]
            before.setChecked(True)
            cards.setChecked(False)
            self.assertFalse(before.isEnabled())
            cards.setChecked(True)
            self.assertTrue(before.isEnabled() and before.isChecked())
            grouped = controls[tr("pdf_group_collisions")]
            self.assertFalse(grouped.isEnabled())
            controls[tr("pdf_layer_collision")].setChecked(True)
            self.assertTrue(grouped.isEnabled())

    def test_collision_warning_tracks_both_limits(self):
        from freecad.bendseq.ui import mesh_preferences as mesh
        with patch.object(mesh, "mesh_defaults", return_value=(60, .0001)), \
                patch.object(mesh, "mesh_grouped_view", return_value=True), \
                patch.object(mesh, "mesh_transparency", return_value=(35, 55)), \
                patch.object(mesh, "shortfall_limits", return_value=(0., 0.)):
            page = mesh.CollisionPreferences()
            self.assertTrue(page.shortfall_notice.isHidden())
            for spin in page.shortfalls:
                spin.setValue(1.5)
                self.assertFalse(page.shortfall_notice.isHidden())
                spin.setValue(0)
                self.assertTrue(page.shortfall_notice.isHidden())
