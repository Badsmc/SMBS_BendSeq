import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from freecad.bendseq import workbench
from freecad.bendseq.ui import workbench_preferences as pages


class ManufacturingPopupTest(unittest.TestCase):
    def setUp(self):
        self.data = {}
        self.warning = Mock()
        qt = SimpleNamespace(
            QApplication=SimpleNamespace(instance=lambda: True),
            QMessageBox=SimpleNamespace(warning=self.warning),
        )
        self.enterContext(patch.dict(sys.modules, {"PySide": SimpleNamespace(QtWidgets=qt)}))
        self.enterContext(patch.object(workbench, "_DISCLAIMER_ACKNOWLEDGED", False))
        self.group = self.enterContext(patch.object(pages, "_general_group",
                                       return_value=SimpleNamespace(GetBool=self.data.get)))

    def test_default_shows_only_once_per_session(self):
        workbench._show_manufacturing_disclaimer()
        workbench._show_manufacturing_disclaimer()
        self.warning.assert_called_once()

    def test_hidden_preference_does_not_count_as_acknowledgment(self):
        self.data["HideManufacturingPopup"] = True
        workbench._show_manufacturing_disclaimer()
        self.warning.assert_not_called()
        self.assertFalse(workbench._DISCLAIMER_ACKNOWLEDGED)
        self.data["HideManufacturingPopup"] = False
        workbench._show_manufacturing_disclaimer()
        self.warning.assert_called_once()

    def test_missing_preferences_do_not_hide_popup(self):
        self.group.side_effect = RuntimeError("Unavailable parameter store")
        workbench._show_manufacturing_disclaimer()
        self.warning.assert_called_once()
