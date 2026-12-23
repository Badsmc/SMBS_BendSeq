"""Partial diagnostic installs and host handlers must not leak on failure."""
import sys
import types
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.ui import lifecycle_debug
from test_lifecycle_debug_opt_in import FakeApplication, FakeObject


class PartialDiagnosticInstall(TestCase):
    def tearDown(self):
        lifecycle_debug.uninstall()

    def test_failed_install_rolls_back_document_signal_and_filter(self):
        for failing in ("observer", "signal", "filter"):
            with self.subTest(failing=failing):
                app = FakeApplication()
                observers = []
                fc = types.ModuleType("FreeCAD")
                fc.listDocuments = dict
                fc.addDocumentObserver = observers.append
                fc.removeDocumentObserver = observers.remove
                gui = types.ModuleType("FreeCADGui")
                gui.getMainWindow = lambda: None

                def fail_after(attach):
                    def run(arg):
                        attach(arg)
                        raise RuntimeError("Qt teardown")
                    return run

                if failing == "observer":
                    fc.addDocumentObserver = fail_after(fc.addDocumentObserver)
                elif failing == "signal":
                    app.aboutToQuit.connect = fail_after(app.aboutToQuit.connect)
                else:
                    app.installEventFilter = fail_after(app.installEventFilter)
                before = sys.excepthook
                core = types.SimpleNamespace(QObject=FakeObject)
                widgets = types.SimpleNamespace(QApplication=types.SimpleNamespace(instance=lambda:app))
                with patch.dict(sys.modules, {"FreeCAD":fc,"FreeCADGui":gui}),                      patch("freecad.bendseq.core.kinematics2d.developer_debug_log.is_debug_log_enabled",return_value=True),                      patch("freecad.bendseq.core.kinematics2d.developer_debug_log.debug_event"):
                    lifecycle_debug.install(core,widgets)
                self.assertIsNone(lifecycle_debug._installed)
                self.assertEqual(observers,[])
                self.assertEqual(app.filters,[])
                self.assertEqual(app.aboutToQuit.callbacks,[])
                self.assertIs(sys.excepthook,before)

    def test_host_exception_hook_not_overwritten_on_teardown(self):
        app = FakeApplication()
        fc = types.ModuleType("FreeCAD")
        fc.listDocuments = dict
        fc.addDocumentObserver = lambda _:None
        fc.removeDocumentObserver = lambda _:None
        gui = types.ModuleType("FreeCADGui")
        gui.getMainWindow = lambda:None
        core = types.SimpleNamespace(QObject=FakeObject)
        widgets = types.SimpleNamespace(QApplication=types.SimpleNamespace(instance=lambda:app))
        before = sys.excepthook
        self.addCleanup(setattr,sys,"excepthook",before)
        replacement = lambda *_:None
        with patch.dict(sys.modules,{"FreeCAD":fc,"FreeCADGui":gui}),              patch("freecad.bendseq.core.kinematics2d.developer_debug_log.is_debug_log_enabled",return_value=True),              patch("freecad.bendseq.core.kinematics2d.developer_debug_log.debug_event"):
            lifecycle_debug.install(core,widgets)
            sys.excepthook = replacement
            lifecycle_debug.uninstall()
        self.assertIs(sys.excepthook,replacement)

    def test_journal_write_failure_preserves_existing_native_fault_handler(self):
        from unittest.mock import Mock
        from freecad.bendseq.core.kinematics2d import developer_debug_log as debug
        journal = Mock()
        journal.emit.side_effect = OSError("disk full")
        journal.close.side_effect = OSError("disk full")
        with patch.object(debug,"is_debug_enabled",return_value=True),              patch.object(debug,"_debug_log_enabled",False),              patch.object(debug,"_JOURNAL",journal),              patch.object(debug,"_NATIVE_FAULT_STREAM",None),              patch.object(debug,"faulthandler") as handler:
            handler.is_enabled.return_value = True
            self.assertTrue(debug.set_debug_log_enabled(True))
            self.assertTrue(debug.set_debug_log_enabled(False))
            self.assertFalse(debug.is_debug_log_enabled())
            handler.enable.assert_not_called()
            handler.disable.assert_not_called()
