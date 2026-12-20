"""Protect the shared toolbar/menu workflow in both FAST modes."""
import unittest
from unittest.mock import Mock, patch

from freecad.bendseq import workbench as wb


class NavigationTest(unittest.TestCase):
    def test_menu_reuses_toolbar_commands_and_retains_tool_layout(self):
        for fast in (False, True):
            with self.subTest(fast=fast), patch.object(wb, "register_commands"), patch.object(
                    wb, "is_fast_search_enabled", return_value=fast):
                surface = Mock()
                wb.SMBSWorkbench.Initialize(surface)
                surface.appendMenu.assert_called_once()
                surface.appendToolbar.assert_called_once()
                bar = surface.appendToolbar.call_args.args[1]
                menu = surface.appendMenu.call_args.args[1]
                self.assertEqual(menu, [*bar, "Separator", "SMBS_ToolLayout", "Separator", wb.CMD_ABOUT])
                for surface_commands in (bar, menu):
                    commands = [c for c in surface_commands if c != "Separator"]
                    self.assertEqual(len(commands), len(set(commands)))
                    self.assertEqual(commands.count(wb.CMD_FAST), int(fast))
                self.assertNotIn(wb.CMD_SEQUENCE_CATALOG, menu)
                self.assertNotIn(wb.CMD_INFORMATION, menu)
                self.assertLess(bar.index(wb.CMD_AUTO_TOOLING), bar.index(wb.CMD_MESH))
                self.assertLess(bar.index(wb.CMD_MESH), bar.index(wb.CMD_BEND_INSTRUCTIONS_PDF))
                self.assertEqual(bar[0], wb.CMD_DXF_MANUAL)
                self.assertIn("SMBS_ToolLayout", menu)
                self.assertEqual(bar[1:3], [wb.CMD_LOAD_PART, wb.CMD_PRESSBRAKE_2D])
                for command in commands:
                    self.assertIn(command, wb.COMMANDS_MAP)
                    self.assertIn(command, wb._COMMAND_RESOURCES)

    def test_restored_fast_actions_are_removed_by_id_or_caption(self):
        import sys
        gui, qt = Mock(), Mock()
        qt.QtCore.QLocale.return_value.name.return_value = "ru_RU"
        bar, menu, other = Mock(), Mock(), Mock()
        named, unnamed = Mock(), Mock()
        named.objectName.return_value = wb.CMD_FAST
        named.text.return_value = "FAST"
        unnamed.objectName.return_value = ""
        unnamed.text.return_value = "&FAST · найти последовательности (до 30 с)"
        other.text.return_value = "Mesh"
        bar.actions.return_value = [named, other]
        menu.actions.return_value = [unnamed, other]
        gui.getMainWindow().findChildren.side_effect = [[bar], [menu], []]
        with patch.object(wb, "FreeCADGui", gui), patch.dict(sys.modules, {"PySide": qt}):
            with patch.object(wb, "is_fast_search_enabled", return_value=False):
                wb._sync_fast_actions()
        bar.removeAction.assert_called_once_with(named)
        menu.removeAction.assert_called_once_with(unnamed)

    def test_enabled_fast_remains_in_pressbrakesim_menu_and_toolbar(self):
        import sys
        gui, qt = Mock(), Mock()
        qt.QtCore.QLocale.return_value.name.return_value = "en_US"
        bar, menu, other_menu = Mock(), Mock(), Mock()
        menu.title.return_value = "&PressBrakeSim"
        other_menu.title.return_value = "&Other"
        fast = Mock()
        fast.objectName.return_value = wb.CMD_FAST
        fast.text.return_value = "FAST"
        duplicate = Mock()
        duplicate.objectName.return_value = wb.CMD_FAST
        duplicate.text.return_value = "FAST"
        bar.actions.return_value = [fast]
        menu.actions.return_value = [fast, duplicate]
        other_menu.actions.return_value = [duplicate]
        gui.getMainWindow().findChildren.side_effect = [[bar], [menu, other_menu], []]
        with patch.object(wb, "FreeCADGui", gui), patch.dict(sys.modules, {"PySide": qt}):
            with patch.object(wb, "is_fast_search_enabled", return_value=True):
                wb._sync_fast_actions()
        bar.removeAction.assert_not_called()
        menu.removeAction.assert_called_once_with(duplicate)
        other_menu.removeAction.assert_called_once_with(duplicate)
        fast.setVisible.assert_called_with(True)

    def test_about_does_not_need_a_part_or_import_the_simulator(self):
        import sys
        from freecad.bendseq import __version__
        from freecad.bendseq.ui import localization

        gui, qt = Mock(), Mock()
        qt.QtCore.QCoreApplication.translate.side_effect = lambda _, source, key: source
        command = wb._DeferredCommand(wb.CMD_ABOUT, *wb.COMMANDS_MAP[wb.CMD_ABOUT])
        with patch.dict(sys.modules, {
            "FreeCADGui": gui,
            "PySide": qt,
            "freecad.bendseq.commands.pressbrake_2d": None,
        }), patch.object(localization, "interface_language", return_value="ru"):
            self.assertTrue(command.IsActive())
            self.assertIsNone(command._instance)
            command.Activated()
            self.assertTrue(command.IsActive())

        dialog = qt.QtWidgets.QDialog.return_value
        dialog.setWindowTitle.assert_called_once_with("О BendSeq")
        dialog.exec.assert_called_once()
        dialog.deleteLater.assert_called_once()
        label = qt.QtWidgets.QLabel.return_value
        label.setOpenExternalLinks.assert_called_once_with(True)
        html = label.setText.call_args.args[0]
        self.assertIn("SMBS BendSeq", html)
        self.assertIn(f"Версия: {__version__}", html)
        self.assertIn('href="https://github.com/Badsmc/SMBS_BendSeq"', html)

    def test_switching_workbench_does_not_activate_saved_plan(self):
        app, qt = Mock(), Mock()
        with patch.dict("sys.modules", {"FreeCAD": app, "PySide": qt}), patch.multiple(
                wb, FreeCADGui=Mock(), is_debug_enabled=lambda: False,
                _show_manufacturing_disclaimer=Mock(), _sync_fast_actions=Mock(),
                _refresh_part_actions=Mock()):
            wb.SMBSWorkbench.Activated(Mock())
        app.addDocumentObserver.assert_not_called()
        app.ActiveDocument.getObject.assert_not_called()
        qt.QtCore.QTimer.singleShot.assert_called_once()
