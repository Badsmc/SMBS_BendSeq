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
        group = NS(GetBool=data.get, SetBool=data.__setitem__)
        with patch.object(pages, "_general_group", return_value=group):
            page = pages.GeneralPreferences()
            self.assertFalse(page.hide_popup.isChecked())
            page.hide_popup.setChecked(True)
            self.assertFalse(pages.manufacturing_popup_hidden())
            page.loadSettings()
            self.assertFalse(page.hide_popup.isChecked())
            page.hide_popup.setChecked(True)
            page.saveSettings()
            self.assertTrue(pages.GeneralPreferences().hide_popup.isChecked())
            page.hide_popup.setChecked(False)
            page.saveSettings()
            self.assertFalse(pages.manufacturing_popup_hidden())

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
            page.mode.setCurrentIndex(0)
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

    def test_mesh_task_has_run_but_no_transparency_or_collision_export(self):
        from freecad.bendseq.commands import mesh_review
        from freecad.bendseq.ui import mesh_preferences as mesh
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
        panel._mesh_grouped = True
        with patch.object(mesh_review, "NativePreferences"), patch.object(mesh_review, "set_action_icon"), \
                patch.object(mesh, "mesh_defaults", return_value=(60, .0001)), \
                patch.object(mesh, "shortfall_limits", return_value=(0., 0.)):
            panel._open_mesh_menu()
        dialog, = opened
        run, = dialog.findChildren(self.qt.QPushButton)
        self.assertEqual(run.text(), tr("run_mesh"))
        self.assertFalse(any(spin.suffix() == " %" for spin in dialog.findChildren(self.qt.QSpinBox)))
        self.assertEqual(len(dialog.findChildren(self.qt.QComboBox)), 1)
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
