"""Protect the single toolbar and the separate utility menu in both modes."""
import unittest
from unittest.mock import Mock, patch

from freecad.bendseq import workbench as wb


class NavigationTest(unittest.TestCase):
    def test_commands_have_one_home(self):
        for fast in (False, True):
            with self.subTest(fast=fast), patch.object(wb, "register_commands"), patch.object(
                    wb, "is_fast_search_enabled", return_value=fast):
                surface = Mock()
                wb.SMBSWorkbench.Initialize(surface)
                surface.appendMenu.assert_called_once()
                surface.appendToolbar.assert_called_once()
                bar = surface.appendToolbar.call_args.args[1]
                menu = surface.appendMenu.call_args.args[1]
                commands = [c for c in bar + menu if c != "Separator"]
                self.assertEqual(len(commands), len(set(commands)))
                self.assertEqual(wb.CMD_FAST in commands, fast)
                self.assertLess(bar.index(wb.CMD_AUTO_TOOLING), bar.index(wb.CMD_MESH))
                self.assertLess(bar.index(wb.CMD_MESH), bar.index(wb.CMD_BEND_INSTRUCTIONS_PDF))
                self.assertEqual(bar[0], wb.CMD_DXF_MANUAL)
                self.assertIn("SMBS_ToolLayout", menu)
                for command in commands:
                    self.assertIn(command, wb.COMMANDS_MAP)
                    self.assertIn(command, wb._COMMAND_RESOURCES)

    def test_restored_fast_action_follows_switch(self):
        import sys
        gui, qt, action = Mock(), Mock(), Mock()
        window = gui.getMainWindow()
        window.findChildren.return_value = [action]
        with patch.object(wb, "FreeCADGui", gui), patch.dict(sys.modules, {"PySide": qt}):
            for enabled in (False, True):
                with patch.object(wb, "is_fast_search_enabled", return_value=enabled):
                    wb._sync_fast_actions()
                    window.findChildren.assert_called_with(qt.QtCore.QObject, wb.CMD_FAST)
                    action.setVisible.assert_called_with(enabled)
