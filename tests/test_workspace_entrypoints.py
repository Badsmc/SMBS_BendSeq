"""Contracts between FreeCAD commands, session loading and native Tasks."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from freecad.bendseq.commands import part_session, pressbrake_2d as panel
from freecad.bendseq.commands import workspace_commands, workspace_windows


class WorkspaceEntryTests(unittest.TestCase):
    def test_command_exports(self):
        names = ("PressBrake2D", "LoadPart", "ToolingTab", "Backgauge",
                 "SequenceCatalog", "Manual", "FastSearch", "BendInformation",
                 "BendInstructionsPdf", "AutoTooling", "MeshCheck", "Settings")
        for name in names:
            key = name + "Command"
            with self.subTest(key=key):
                command = getattr(panel, key)
                self.assertIs(command, getattr(workspace_commands, key))
                self.assertTrue(callable(command().Activated))
        self.assertIs(panel.LoadedPartSession, part_session.LoadedPartSession)
        self.assertIs(panel.SelectionWarning, part_session.SelectionWarning)

    def test_empty_selection_keeps_session(self):
        build = Mock()
        current = object()
        status, result, _ = panel.execute_load_part(current, object(), [], build)
        self.assertEqual(status, "warning")
        self.assertIs(result, current)
        build.assert_not_called()

    def test_failed_build_uses_selected_document_and_keeps_session(self):
        doc, current = object(), object()
        item = NS(Document=doc)
        build = Mock(side_effect=panel.SelectionWarning("missing unfold"))
        status, result, _ = panel.execute_load_part(current, None, [item], build)
        build.assert_called_once_with(doc, [item])
        self.assertEqual(status, "warning")
        self.assertIs(result, current)

    def test_closed_workspace_is_not_reused(self):
        owner = NS(_closing=False, _qt_is_valid=Mock(return_value=True))
        self.assertTrue(panel._workspace_is_live(owner))
        owner._closing = True
        self.assertFalse(panel._workspace_is_live(owner))
        owner._closing = False
        owner._qt_is_valid.side_effect = RuntimeError("deleted QObject")
        self.assertFalse(panel._workspace_is_live(owner))

    def test_unrelated_task_dialog_stays_open(self):
        gui = Mock()
        adapter = Mock()
        adapter.owns_active_dialog.return_value = False
        with patch.dict("sys.modules", {"FreeCADGui": gui}):
            workspace_windows.close_workspace_controls(NS(_native_task_panel=adapter))
        adapter.closed.assert_called_once_with()
        gui.Control.closeDialog.assert_not_called()

    def test_bind_native_task_to_source(self):
        dialog = Mock()
        panel._SMBSNativeTaskPanel.bind_native_document(dialog, "Source")
        dialog.setDocumentName.assert_called_once_with("Source")
        dialog.setAutoCloseOnTransactionChange.assert_called_once_with(False)
        dialog.setAutoCloseOnDeletedDocument.assert_called_once_with(True)
