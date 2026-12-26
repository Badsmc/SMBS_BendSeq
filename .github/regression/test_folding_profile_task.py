"""Folding profiles are independent of the tooling task."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from freecad.bendseq.commands.workspace_runtime import _qt
from freecad.bendseq.commands.machine_profile_catalog import MachineProfilesCommand


class FoldingProfileTask(unittest.TestCase):
    def test_explicit_apply_and_reuse(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            core, gui, qt = _qt()
        except ImportError as exc:
            self.skipTest(str(exc))
        app = qt.QApplication.instance() or qt.QApplication([])
        panel = qt.QWidget()
        self.addCleanup(panel.close)
        panel._task_dialogs = {}
        mode = SimpleNamespace(panel=panel, qt=qt, core=core,
                               name="first", pause=Mock(), edit_profile=Mock(),
                               fail=Mock(), busy=False, show_tooling=Mock())
        panel._folding_mode = mode
        def populate(box):
            box.clear()
            for name in ("first", "second"):
                box.addItem(name, name)
            box.setCurrentIndex(box.findData(mode.name))
        mode.populate_profiles = populate
        mode.profile_changed = lambda key: setattr(mode, "name", key)
        mode.display_name = lambda: mode.name
        def embed(_, dialog, title, key):
            panel._task_dialogs[key] = dialog
        with patch("freecad.bendseq.commands.workspace_commands._loaded_workspace", return_value=panel), \
             patch("freecad.bendseq.commands.workspace_windows.activate_task_dialog",
                   side_effect=lambda _, key: key in panel._task_dialogs), \
             patch("freecad.bendseq.commands.workspace_windows.embed_task_dialog", side_effect=embed) as attach:
            command = MachineProfilesCommand()
            command.Activated()
            dialog = panel._task_dialogs["folding_machine_profiles"]
            combo = dialog.findChild(qt.QComboBox, "SMBS_FoldingProfileSelection")
            apply = dialog.findChild(qt.QPushButton, "SMBS_FoldingProfileApply")
            edit = dialog.findChild(qt.QPushButton, "SMBS_FoldingProfileEdit")
            self.assertFalse(apply.isEnabled())
            combo.setCurrentIndex(1)
            self.assertEqual(mode.name, "first")
            self.assertTrue(apply.isEnabled())
            self.assertFalse(edit.isEnabled())
            apply.click()
            self.assertEqual(mode.name, "second")
            self.assertFalse(apply.isEnabled())
            self.assertTrue(edit.isEnabled())
            edit.click()
            mode.edit_profile.assert_called_once()
            command.Activated()
            attach.assert_called_once()
            self.assertIs(panel._task_dialogs["folding_machine_profiles"], dialog)
            combo.setCurrentIndex(0)
            panel._folding_mode = None
            apply.click()
            self.assertEqual(mode.name, "second")
        mode.show_tooling.assert_not_called()
        self.assertIsNotNone(app)
