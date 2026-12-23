"""Closing the actual MDI command owner must retire its per-workspace Qt guard."""
import gc
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch


class WorkspaceRetirement(TestCase):
    def test_repeated_open_close_does_not_accumulate_filters(self):
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        try:
            from freecad.bendseq.commands.workspace_runtime import _qt, _qt_validity_check
            C,G,W = _qt()
        except ImportError:
            self.skipTest("Qt required")
        app = W.QApplication.instance() or W.QApplication([])
        from freecad.bendseq.commands.workspace_commands import LoadPartCommand
        main = W.QMainWindow()
        mdi = W.QMdiArea(main)
        main.setCentralWidget(mdi)
        self.addCleanup(main.deleteLater)
        valid = _qt_validity_check(C)
        for native in (False,True):
            class FakePanel(W.QWidget):
                def __init__(self):
                    super().__init__()
                    self._closing=False
                    self._qt_is_valid=valid
                    self._preview_3d=SimpleNamespace(_native=native)
                def closeEvent(self,event):
                    self._closing=True
                    event.accept()
            with patch("freecad.bendseq.commands.pressbrake_2d._PreviewPanel",FakePanel):
                for _ in range(12):
                    panel=LoadPartCommand()._open(mdi,main,C,W,None,[])
                    guard=panel._mdi_lifetime_guard
                    shell=panel._mdi_window
                    self.assertIs(guard.parent(),shell)
                    shell.close()
                    for _ in range(3):
                        app.processEvents()
                        C.QCoreApplication.sendPostedEvents(None,C.QEvent.DeferredDelete)
                    self.assertFalse(valid(guard))
                    self.assertFalse(valid(shell))
                    self.assertFalse(main.findChildren(C.QObject,"BendSeq_WorkspaceLifetimeGuard"))
                    del panel,shell,guard
                gc.collect()
