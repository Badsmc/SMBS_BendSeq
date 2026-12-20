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

    def test_activation_needs_one_explicit_unfold_before_opening_any_window(self):
        gui, widgets = Mock(), Mock()
        doc = NS(Name="Part", getObject=Mock())
        unfold = NS(Name="Body_Unfold", Label="Flat", Document=doc, baseObject=None)
        unrelated = NS(Name="Box", Shape=object(), Document=doc)
        other_doc = NS(Name="Other")
        command = workspace_commands.LoadPartCommand()
        warning_title = workspace_commands.tr("activate_unfold")
        with patch.dict("sys.modules", {"FreeCADGui": gui}), patch.object(
                workspace_commands, "_qt", return_value=(None, None, widgets)), patch.object(
                command, "_show") as show:
            for document, selection in ((None, []), (doc, []), (doc, [unrelated]),
                                        (doc, [unfold, unrelated]), (other_doc, [unfold])):
                with self.subTest(document=document, selection=selection), patch.object(
                        workspace_commands, "_selection_snapshot", return_value=(document, selection)):
                    widgets.QMessageBox.warning.reset_mock()
                    command.Activated()
                    widgets.QMessageBox.warning.assert_called_once_with(
                        gui.getMainWindow(), warning_title,
                        workspace_commands.tr("select_a_sheetmetal_unfold").rstrip(" :：") + ".")
                    show.assert_not_called()
            doc.getObject.assert_not_called()  # No implicit SMBS_Data lookup.
            with patch.object(workspace_commands, "_selection_snapshot", return_value=(doc, [unfold])):
                command.Activated()
            show.assert_called_once_with(doc, [unfold])

    def test_dxf_bootstrap_ignores_the_current_sheetmetal_selection(self):
        command = workspace_commands.LoadPartCommand()
        with patch.object(command, "_show") as show, patch.object(
                workspace_commands, "_selection_snapshot") as snapshot:
            command.open_empty_workspace()
            show.assert_called_once_with(None, [])
            snapshot.assert_not_called()

    def test_failed_or_busy_switch_does_not_preview_the_old_part_as_the_new_one(self):
        workspace, widgets = Mock(), Mock()
        workspace._activating_part = False
        workspace._simulation_source = ("Sheet", "First_Unfold")
        workspace.status.text.return_value = "Cannot read the new unfold"
        doc = NS(Name="Sheet", getObject=Mock())
        selection = [NS(Name="Second_Unfold")]
        for busy in (True, False):
            workspace._task_progress_busy = busy
            self.assertFalse(workspace_commands.LoadPartCommand._load_selected(
                workspace, doc, selection, None, widgets))
        workspace.load_part.assert_called_once_with(selection=selection, document=doc)
        self.assertEqual(widgets.QMessageBox.warning.call_count, 2)
        self.assertEqual(widgets.QMessageBox.warning.call_args.args[-1], workspace.status.text())

    def test_partial_restore_warns_once_and_preserves_live_edits(self):
        doc, widgets = NS(Name="Part"), Mock()
        flat = NS(Name="Body_Unfold")
        workspace = NS(session=None, _task_progress_busy=False)

        def restore(selection, document):
            workspace.session = NS(order=["B02", "B01"])
            workspace._activated_unfold = selection[0]
            workspace._simulation_source = (document.Name, selection[0].Name)
            workspace._restore_warning = "Missing punch"

        workspace.load_part = Mock(side_effect=restore)
        activate = workspace_commands.LoadPartCommand._load_selected
        self.assertTrue(activate(workspace, doc, [flat], None, widgets))
        workspace.session.order.reverse()
        self.assertTrue(activate(workspace, doc, [flat], None, widgets))
        self.assertEqual(workspace.session.order, ["B01", "B02"])
        workspace.load_part.assert_called_once()
        widgets.QMessageBox.warning.assert_called_once()
        self.assertEqual(widgets.QMessageBox.warning.call_args.args[-1], "Missing punch")

    def test_simulation_toolbar_preserves_active_document_and_open_editor(self):
        workspace, mdi, active, shell = Mock(), Mock(), Mock(), Mock()
        workspace._mdi_window.mdiArea.return_value = mdi
        mdi.subWindowList.return_value = [active, shell]
        mdi.activeSubWindow.return_value = active
        with patch.multiple(workspace_commands, _loaded_workspace=lambda: workspace,
                            _selection_snapshot=Mock(side_effect=AssertionError("selection was read")),
                            show_workspace_controls=Mock()):
            for index in (0, 1, 2):
                workspace._task_stack.currentIndex.return_value = index
                workspace_commands.PressBrake2DCommand().Activated()
                workspace_commands.show_workspace_controls.assert_called_with(
                    workspace, tab=None if index==2 else 1)
            workspace.load_part.assert_not_called()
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
        from freecad.bendseq import workbench as wb
        doc = NS(Name="Sheet", getObject=Mock())
        unfold = NS(Name="Body001_Unfold001", Label="Flat 1", Document=doc, baseObject=None)
        viewer.session = None
        viewer._task_progress_busy = False

        def load_part(selection, document):
            self.assertTrue(viewer._activating_part)
            viewer._activated_unfold = document.getObject.return_value = selection[0]
            viewer.session = object()
            viewer._simulation_source = (document.Name, selection[0].Name)

        viewer.load_part = Mock(side_effect=load_part)
        host = NS(getMainWindow=lambda:main, Command=Mock())
        actions = {}
        commands = {}
        for name in wb._PART_ACTIONS:
            wrapper = wb._DeferredCommand(name, *wb.COMMANDS_MAP[name])
            commands[name] = wrapper
            actions[name] = [main.menuBar().addAction(name), main.addToolBar(name).addAction(name)]
            for action in actions[name]:
                action.setEnabled(False)

        host.Command.get.side_effect = lambda name: NS(
            isActive=commands[name].IsActive, getAction=lambda: actions[name])
        with patch.dict("sys.modules", {"FreeCADGui":host}), patch.object(
                panel, "_PreviewPanel", return_value=viewer), patch.multiple(
                workspace_commands, _selection_snapshot=lambda:(doc, [unfold]),
                is_debug_log_enabled=lambda:False, show_workspace_controls=Mock()), patch.object(
                wb, "FreeCADGui", host), patch.object(wb, "is_fast_search_enabled", return_value=False):
            command = wb._DeferredCommand(wb.CMD_LOAD_PART, *wb.COMMANDS_MAP[wb.CMD_LOAD_PART])
            simulation = commands[wb.CMD_PRESSBRAKE_2D]
            simulation.Activated()
            viewer.load_part.assert_not_called()
            self.assertTrue(command.IsActive())
            self.assertFalse(any(c.IsActive() for c in commands.values()))
            mdi.setActiveSubWindow(drawing)
            command.Activated()
            app.processEvents()
            self.assertIs(mdi.activeSubWindow(),drawing)
            viewer.load_part.assert_called_once_with(selection=[unfold], document=doc)
            for name, wrapper in commands.items():
                self.assertEqual(wrapper.IsActive(), name != wb.CMD_FAST)
                for action in actions[name]:
                    self.assertEqual(action.isEnabled(), name != wb.CMD_FAST)
            workspace_commands.show_workspace_controls.assert_not_called()
            viewer._update_3d_preview.assert_not_called()
            command.Activated()
            viewer.load_part.assert_called_once()
            with patch.object(workspace_commands, "_selection_snapshot", return_value=(doc, [])) as snap:
                simulation.Activated()
                snap.assert_not_called()
            self.assertIs(mdi.activeSubWindow(),drawing)
            animation = mdi.addSubWindow(widgets.QWidget())
            animation.show()
            mdi.setActiveSubWindow(animation)
            simulation.Activated()
            app.processEvents()
            self.assertIs(mdi.activeSubWindow(),animation)
            viewer._open_coin_preview.assert_not_called()
            self.assertEqual(viewer._update_3d_preview.call_count,2)
            viewer.load_part.assert_called_once()
            unfold = NS(Name="Body_Unfold", Label="Flat", Document=doc, baseObject=None)
            command.Activated()
            viewer.load_part.assert_called_with(selection=[unfold], document=doc)
            self.assertEqual(viewer.load_part.call_count, 2)
            doc.getObject.return_value = None
            self.assertFalse(simulation.IsActive())
            viewer._closing = True
            self.assertFalse(any(c.IsActive() for c in commands.values()))
        main.close()
