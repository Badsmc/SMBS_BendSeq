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
                self.assertEqual(bar.count(wb.CMD_FAST), int(fast))
                self.assertNotIn(wb.CMD_FAST, menu)
                self.assertLess(bar.index(wb.CMD_AUTO_TOOLING), bar.index(wb.CMD_MESH))
                self.assertLess(bar.index(wb.CMD_MESH), bar.index(wb.CMD_BEND_INSTRUCTIONS_PDF))
                self.assertEqual(bar[0], wb.CMD_DXF_MANUAL)
                self.assertIn("SMBS_ToolLayout", menu)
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
