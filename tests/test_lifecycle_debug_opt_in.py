"""Regression tests for strictly opt-in global FreeCAD lifetime diagnostics."""
from __future__ import annotations

import sys
import types
import unittest
from unittest.mock import patch

from freecad.bendseq.ui import lifecycle_debug


class FakeSignal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def disconnect(self, callback):
        self.callbacks.remove(callback)


class FakeApplication:
    def __init__(self):
        self.aboutToQuit = FakeSignal()
        self.filters = []

    def installEventFilter(self, obj):
        self.filters.append(obj)

    def removeEventFilter(self, obj):
        self.filters.remove(obj)


class FakeObject:
    def __init__(self, parent=None):
        self.parent = parent


class LifecycleDebugTest(unittest.TestCase):
    def tearDown(self):
        lifecycle_debug.uninstall()

    def test_disabled_setting_does_not_install_any_hooks(self):
        lifecycle_debug.uninstall()
        with patch(
            "freecad.bendseq.core.kinematics2d.developer_debug_log.is_debug_log_enabled",
            return_value=False,
        ):
            lifecycle_debug.install(None, None)
        self.assertIsNone(lifecycle_debug._installed)

    def test_opt_in_and_explicit_teardown_restore_host_state(self):
        lifecycle_debug.uninstall()
        app = FakeApplication()
        observer_list = []
        freecad = types.ModuleType("FreeCAD")
        freecad.listDocuments = lambda: {}
        freecad.addDocumentObserver = observer_list.append
        freecad.removeDocumentObserver = observer_list.remove
        gui = types.ModuleType("FreeCADGui")
        gui.getMainWindow = lambda: None
        qtcore = types.SimpleNamespace(QObject=FakeObject)
        qtwidgets = types.SimpleNamespace(
            QApplication=types.SimpleNamespace(instance=lambda: app)
        )
        original_hook = sys.excepthook
        with (
            patch.dict(sys.modules, {"FreeCAD": freecad, "FreeCADGui": gui}),
            patch(
                "freecad.bendseq.core.kinematics2d.developer_debug_log.is_debug_log_enabled",
                return_value=True,
            ),
            patch(
                "freecad.bendseq.core.kinematics2d.developer_debug_log.debug_event"
            ),
        ):
            lifecycle_debug.install(qtcore, qtwidgets)
            lifecycle_debug.install(qtcore, qtwidgets)  # Idempotent.
            self.assertEqual(len(observer_list), 1)
            self.assertEqual(len(app.filters), 1)
            self.assertEqual(len(app.aboutToQuit.callbacks), 1)
            self.assertIsNot(sys.excepthook, original_hook)
            lifecycle_debug.uninstall()
            lifecycle_debug.uninstall()  # Idempotent.
            self.assertEqual(observer_list, [])
            self.assertEqual(app.filters, [])
            self.assertEqual(app.aboutToQuit.callbacks, [])
            self.assertIs(sys.excepthook, original_hook)

    def test_unavailable_gui_does_not_install_hooks(self):
        lifecycle_debug.uninstall()
        qtwidgets = types.SimpleNamespace(
            QApplication=types.SimpleNamespace(instance=lambda: None)
        )
        with patch(
            "freecad.bendseq.core.kinematics2d.developer_debug_log.is_debug_log_enabled",
            return_value=True,
        ):
            lifecycle_debug.install(types.SimpleNamespace(QObject=FakeObject), qtwidgets)
        self.assertIsNone(lifecycle_debug._installed)


if __name__ == "__main__":
    unittest.main()
