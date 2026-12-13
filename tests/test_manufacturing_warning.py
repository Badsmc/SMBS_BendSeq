import sys
import types
import unittest
from unittest.mock import patch

import freecad.bendseq.workbench as workbench


class ManufacturingWarningTest(unittest.TestCase):
    def test_acknowledgement_is_persisted_per_user_and_warning_is_not_repeated(self):
        values = {}
        class Preferences:
            def GetBool(self, key, default=False):
                return values.get(key, default)
            def GetString(self, key, default=""):
                return default
            def SetBool(self, key, value):
                values[key] = value
        preferences = Preferences()
        console_messages = []
        app = types.ModuleType("FreeCAD")
        app.ParamGet = lambda path: preferences
        app.Console = types.SimpleNamespace(PrintWarning=console_messages.append)
        class CheckBox:
            def __init__(self, label):
                self.label = label
            def isChecked(self):
                return True
        class MessageBox:
            Warning = 1
            calls = []
            def __init__(self):
                self.check_box = None
                self.text = None
                self.title = None
                self.icon = None
                MessageBox.calls.append(self)
            def setIcon(self, value): self.icon = value
            def setWindowTitle(self, value): self.title = value
            def setText(self, value): self.text = value
            def setCheckBox(self, value): self.check_box = value
            def exec_(self): return 0
        widgets = types.SimpleNamespace(
            QApplication=types.SimpleNamespace(instance=lambda: object()),
            QMessageBox=MessageBox,
            QCheckBox=CheckBox,
        )
        workbench._DISCLAIMER_ACKNOWLEDGED = False
        with patch.dict(sys.modules, {"FreeCAD": app}):
            with patch("freecad.bendseq.ui.qt_compat.qt_modules", return_value=(None, None, widgets)):
                with patch("freecad.bendseq.core.kinematics2d.developer_debug_log.get_debug_journal") as journal_factory:
                    workbench._show_manufacturing_disclaimer()
                    self.assertTrue(
                        values.get("ManufacturingWarningAcknowledged", False),
                        console_messages,
                    )
                    self.assertEqual(len(MessageBox.calls), 1)
                    self.assertTrue(MessageBox.calls[0].text)
                    self.assertIsNotNone(MessageBox.calls[0].check_box)
                    journal_factory.return_value.emit.assert_called_once()
                    workbench._DISCLAIMER_ACKNOWLEDGED = False
                    workbench._show_manufacturing_disclaimer()
        self.assertEqual(len(MessageBox.calls), 1)
        workbench._DISCLAIMER_ACKNOWLEDGED = False

    def test_warning_text_remains_mandatory_and_not_softened(self):
        source = (
            __import__("pathlib").Path(__file__).resolve().parents[1]
            / "freecad/bendseq/workbench.py"
        ).read_text(encoding="utf-8")
        self.assertIn('tr("smbs_manufacturing_warning_message")', source)
        self.assertIn('tr("smbs_manufacturing_warning_console")', source)


if __name__ == "__main__":
    unittest.main()
