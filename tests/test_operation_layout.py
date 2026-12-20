"""Simulation Tasks layout with a real Qt viewport and a stub CAD viewer."""
import os
import unittest
from unittest.mock import Mock, patch

from freecad.bendseq.commands.workspace_runtime import _qt


class OperationLayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            cls.core, cls.gui, cls.qt = _qt()
        except ImportError as exc:
            raise unittest.SkipTest(str(exc))
        cls.app = cls.qt.QApplication.instance() or cls.qt.QApplication([])

    def test_table_fits_viewport_before_and_after_scrollbar(self):
        from freecad.bendseq.ui.workspace_widgets import workspace_widgets
        tree = workspace_widgets(self.core, self.gui, self.qt).operations_tree()
        self.addCleanup(tree.close)
        tree.setRootIsDecorated(False)
        tree.setHeaderLabels(["Header " * 25] * 11)
        tree.configure_columns()
        tree.resize(320, 220)
        tree.show()
        row = self.qt.QTreeWidgetItem(tree, ["1", "B01.1 · pre-bend"])
        self.app.processEvents()
        before = tree.header().length()
        row.setText(7, "UNVERIFIED " * 400)
        self.app.processEvents()
        self.assertEqual(tree.header().length(), before)
        self.assertEqual(before, tree.viewport().width())
        self.assertTrue(tree.isColumnHidden(7))
        for _ in range(45):
            self.qt.QTreeWidgetItem(tree, ["2", "B02"])
        self.app.processEvents()  # Qt schedules the vertical scrollbar after row layout.
        for width in (320, 260, 440, 640, 1400, 320):
            with self.subTest(width=width):
                tree.resize(width, 220)
                self.app.processEvents()
                self.assertTrue(tree.verticalScrollBar().isVisible())
                self.assertEqual(tree.header().length(), tree.viewport().width())
                self.assertEqual(tree.horizontalScrollBar().maximum(), 0)
                self.assertFalse(tree.horizontalScrollBar().isVisible())
                for col in (1, 2, 9, 10):
                    self.assertFalse(tree.isColumnHidden(col))
                if width == 1400:
                    self.assertTrue(all(not tree.isColumnHidden(i) for i in range(11)))
                if width == 320:
                    self.assertTrue(tree.isColumnHidden(7))
        tree.clear()
        self.app.processEvents()
        self.assertFalse(tree.verticalScrollBar().isVisible())
        self.assertEqual(tree.header().length(), tree.viewport().width())

    def test_simulation_footer_and_playback(self):
        try:
            import FreeCAD
            from PySide import QtCore
        except ImportError as exc:
            self.skipTest(str(exc))
        from freecad.bendseq.commands.pressbrake_2d import _PreviewPanel
        from freecad.bendseq.commands.workspace_windows import show_workspace_controls
        viewer = self.qt.QWidget()
        viewer._available, viewer._native = True, False
        viewer.clear_preview = Mock()
        with patch("freecad.bendseq.ui.coin3d_viewer.create_coin_viewer", return_value=viewer):
            workspace = _PreviewPanel()
        self.addCleanup(workspace.deleteLater)
        stack = workspace._task_stack
        stack.setCurrentWidget(workspace._page_simulation)
        host = Mock()
        host.Control.activeDialog.return_value = None
        host.Control.showDialog.return_value = None
        with patch.dict("sys.modules", {"FreeCADGui": host}):
            panel = show_workspace_controls(workspace)
        self.addCleanup(panel.form.close)
        self.addCleanup(panel.closed)
        panel.form.resize(360, 540)
        panel.form.show()
        self.app.processEvents()
        self.assertFalse(hasattr(workspace, "add_part_btn"))
        self.assertTrue(workspace.fit_btn.isVisible())
        self.assertTrue(workspace.machine_preview_checkbox.isVisible())
        message = "ACTIVE " * 300
        workspace.status.setText(message)
        workspace._coin_frame_status.setText(message)
        workspace._manual_preview_notice.setText(message)
        workspace._manual_preview_notice.show()
        self.app.processEvents()
        self.assertFalse(workspace.status.isVisible())
        self.assertEqual(workspace._task_status_chip.toolTip(), workspace.status.text())
        for indicator in (workspace._coin_frame_status, workspace._manual_preview_notice):
            self.assertEqual(indicator.toolTip(), message)
            self.assertLess(indicator.width(), 60)
        self.assertEqual(panel.form.width(), 360)
        stack.setCurrentWidget(workspace._page_tooling)
        self.assertFalse(workspace.status.isHidden())
        stack.setCurrentWidget(workspace._page_simulation)
        self.assertTrue(workspace.status.isHidden())
        workspace.status.setText("Error: invalid preview")
        self.assertFalse(workspace.status.isHidden())
