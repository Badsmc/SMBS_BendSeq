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

    def test_simulation_toolbar_preserves_active_document_and_open_editor(self):
        gui, mdi = Mock(), Mock()
        gui.getMainWindow.return_value.findChild.return_value = mdi
        workspace, shell, active = Mock(), Mock(), Mock()
        workspace._closing = workspace._task_progress_busy = False
        workspace._qt_is_valid.return_value = True
        shell.objectName.return_value = "SMBS_PressBrake2D_Workspace"
        shell.widget.return_value = workspace
        mdi.subWindowList.return_value = [active, shell]
        mdi.activeSubWindow.return_value = active
        with patch.dict("sys.modules", {"FreeCADGui":gui}), patch.multiple(
                workspace_commands, _qt=lambda:(Mock(),Mock(),Mock()),
                _selection_snapshot=lambda:(None, []), is_debug_log_enabled=lambda:False,
                show_workspace_controls=Mock()) as _:
            for index in (0, 1, 2):
                workspace._task_stack.currentIndex.return_value = index
                workspace_commands.PressBrake2DCommand().Activated()
                workspace_commands.show_workspace_controls.assert_called_with(
                    workspace, tab=None if index==2 else 1)
            mdi.setActiveSubWindow.assert_not_called()
            workspace._open_coin_preview.assert_not_called()
            workspace._viewer_tabs.setCurrentWidget.assert_not_called()
            self.assertEqual(workspace._update_3d_preview.call_count,3)
            # A native view can temporarily take focus when it gets recreated.
            mdi.activeSubWindow.side_effect = [active, shell]
            workspace_commands.PressBrake2DCommand().Activated()
            mdi.setActiveSubWindow.assert_called_once_with(active)

    def test_tabbed_mdi_keeps_drawing_on_first_open_and_animation_on_reuse(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            core, gui, widgets = workspace_commands._qt()
        except ImportError as exc:
            self.skipTest(str(exc))
        app = widgets.QApplication.instance() or widgets.QApplication([])
        main = widgets.QMainWindow()
        mdi = widgets.QMdiArea(main)
        mdi.setViewMode(widgets.QMdiArea.TabbedView)
        main.setCentralWidget(mdi)
        main.show()
        drawing = mdi.addSubWindow(widgets.QWidget())
        drawing.show()
        viewer = widgets.QWidget()
        viewer._closing = False
        viewer._qt_is_valid = lambda obj: True
        viewer._task_stack = widgets.QStackedWidget(viewer)
        viewer._task_stack.addWidget(widgets.QWidget())
        viewer._open_coin_preview = Mock()
        viewer._update_3d_preview = Mock()
        host = NS(getMainWindow=lambda:main)
        with patch.dict("sys.modules", {"FreeCADGui":host}), patch.object(
                panel, "_PreviewPanel", return_value=viewer), patch.multiple(
                workspace_commands, _selection_snapshot=lambda:(None, []),
                is_debug_log_enabled=lambda:False, show_workspace_controls=Mock()):
            command = workspace_commands.PressBrake2DCommand()
            mdi.setActiveSubWindow(drawing)
            command.Activated()
            app.processEvents()
            self.assertIs(mdi.activeSubWindow(),drawing)
            animation = mdi.addSubWindow(widgets.QWidget())
            animation.show()
            mdi.setActiveSubWindow(animation)
            command.Activated()
            app.processEvents()
            self.assertIs(mdi.activeSubWindow(),animation)
            viewer._open_coin_preview.assert_not_called()
            self.assertEqual(viewer._update_3d_preview.call_count,2)
        viewer._closing = True
        main.close()
