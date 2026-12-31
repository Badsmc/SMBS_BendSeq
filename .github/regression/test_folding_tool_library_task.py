"""Manual folding library UI does not mutate CNC or saved bend identities."""
import os
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from unittest.mock import patch, Mock

from freecad.bendseq.commands.workspace_runtime import _qt
from freecad.bendseq.folding_brake import tool_library_task as ui
from freecad.bendseq.folding_brake.profile import FingerStock
from freecad.bendseq.folding_brake.tool_library import ToolLibrary, create_tool


class FoldingToolLibraryTask(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            self.core, self.gui, self.qt = _qt()
        except ImportError as exc:
            self.skipTest(str(exc))
        self.app = self.qt.QApplication.instance() or self.qt.QApplication([])
        self.panel = self.qt.QWidget()
        self.addCleanup(self.panel.close)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.library = ToolLibrary(Path(temp.name) / "manual-tools.json")

    def test_create_edit_and_cancel(self):
        qt = self.qt
        dialog, result = ui._build_editor(self.panel, qt, self.library.save)
        self.addCleanup(dialog.close)
        dialog.findChild(qt.QLineEdit, "SMBS_FoldingToolName").setText("First punch")
        table = dialog.findChild(qt.QTableWidget, "SMBS_FoldingToolStock")
        self.assertEqual(table.rowCount(), 11)
        dialog.findChild(qt.QPushButton, "SMBS_FoldingToolAddStock").click()
        table.cellWidget(11, 0).setValue(175.)
        table.cellWidget(11, 1).setValue(3)
        buttons = dialog.findChild(qt.QDialogButtonBox)
        self.assertEqual(self.library.read(), {})
        buttons.button(qt.QDialogButtonBox.Save).click()
        tool = result[0]
        self.assertEqual(tool.stock[-1], FingerStock(175., 3))
        self.assertEqual(tool.section,"reference")
        self.assertEqual(self.library.read(), {tool.id: tool})

        dialog, result = ui._build_editor(self.panel, qt, self.library.save, tool=tool)
        self.addCleanup(dialog.close)
        dialog.findChild(qt.QLineEdit, "SMBS_FoldingToolName").setText("Not saved")
        dialog.findChild(qt.QDialogButtonBox).button(qt.QDialogButtonBox.Cancel).click()
        self.assertEqual(result, [])
        self.assertEqual(self.library.read(), {tool.id: tool})

        dialog, result = ui._build_editor(self.panel, qt, self.library.save, tool=tool)
        self.addCleanup(dialog.close)
        dialog.findChild(qt.QLineEdit, "SMBS_FoldingToolName").setText("Edited punch")
        dialog.findChild(qt.QDialogButtonBox).button(qt.QDialogButtonBox.Save).click()
        edited = result[0]
        self.assertEqual(edited.id, tool.id)
        self.assertEqual(edited.name, "Edited punch")
        self.assertEqual(tool.name, "First punch")
        self.assertEqual(self.library.read(), {edited.id: edited})

    def test_name_edit_preserves_exact_tool_geometry(self):
        qt = self.qt
        original = create_tool("Precise", [FingerStock(75.123456789, 2)],
                               finger_height_mm=44.123456789, nose_radius_mm=1.123456789)
        self.library.save(original)
        dialog, result = ui._build_editor(self.panel, qt, self.library.save, tool=original)
        self.addCleanup(dialog.close)
        dialog.findChild(qt.QLineEdit, "SMBS_FoldingToolName").setText("Renamed")
        dialog.findChild(qt.QDialogButtonBox).button(qt.QDialogButtonBox.Save).click()
        saved = result[0]
        self.assertEqual(saved.stock, original.stock)
        self.assertEqual(saved.finger_height_mm, original.finger_height_mm)
        self.assertEqual(saved.nose_radius_mm, original.nose_radius_mm)

    def test_failed_save_keeps_draft(self):
        qt = self.qt
        save = Mock(side_effect=OSError("cannot write"))
        dialog, result = ui._build_editor(self.panel, qt, save)
        self.addCleanup(dialog.close)
        name = dialog.findChild(qt.QLineEdit, "SMBS_FoldingToolName")
        name.setText("Unsaved punch")
        with patch.object(qt.QMessageBox, "warning") as warn:
            dialog.findChild(qt.QDialogButtonBox).button(qt.QDialogButtonBox.Save).click()
        warn.assert_called_once()
        save.assert_called_once()
        self.assertEqual(result, [])
        self.assertEqual(name.text(), "Unsaved punch")

    def test_select_and_browse_do_not_modify_library(self):
        qt = self.qt
        first = create_tool("One", [FingerStock(75., 2)])
        second = create_tool("Two", [FingerStock(100., 1)])
        self.library.save(first)
        self.library.save(second)
        def choose(dialog):
            listing = dialog.findChild(qt.QListWidget, "SMBS_FoldingToolLibraryList")
            self.assertEqual(listing.currentItem().text(), second.name)
            self.assertEqual(dialog.tabs.count(), 1)
            self.assertIsNotNone(dialog._tooling_splitter)
            self.assertIsNotNone(dialog.info_group)
            dialog.findChild(qt.QPushButton, "SMBS_FoldingToolUse").click()
        with patch.object(ui, "_exec", side_effect=choose):
            self.assertEqual(ui.manage_library(self.panel, qt, self.library, second.id), second)
        with patch.object(ui, "_exec", side_effect=lambda dialog: dialog.reject()):
            self.assertIsNone(ui.manage_library(self.panel, qt, self.library, first.id))
        self.assertEqual(self.library.read(), {first.id: first, second.id: second})
