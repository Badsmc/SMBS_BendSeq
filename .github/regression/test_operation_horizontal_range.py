"""Hidden horizontal scrollbar must not retain a stale Qt scroll range."""
import os
import unittest
from freecad.bendseq.commands.workspace_runtime import _qt


class OperationHorizontalRange(unittest.TestCase):
    def test_native_range_and_resize(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            core, gui, qt = _qt()
        except ImportError as exc:
            self.skipTest(str(exc))
        app = qt.QApplication.instance() or qt.QApplication([])
        from freecad.bendseq.ui.workspace_widgets import workspace_widgets
        tree = workspace_widgets(core, gui, qt).operations_tree()
        self.addCleanup(tree.close)
        tree.setRootIsDecorated(False)
        tree.setHeaderLabels(["Header " * 25] * 11)
        tree.configure_columns()
        tree.resize(320, 220)
        tree.show()
        for i in range(50):
            qt.QTreeWidgetItem(tree, [str(i + 1), "B01.1 · pre-bend"])
        app.processEvents()
        for width in (320, 260, 440, 640, 1400, 320):
            with self.subTest(width=width):
                tree.resize(width, 220)
                app.processEvents()
                # Simulate the late range update seen in native Qt6
                # following vertical scrollbar layout.
                bar = tree.horizontalScrollBar()
                bar.setRange(0, 14)
                bar.setValue(14)
                app.processEvents()
                self.assertEqual((bar.minimum(), bar.maximum(), bar.value()), (0, 0, 0))
                self.assertEqual(tree.header().offset(), 0)
                self.assertEqual(tree.header().length(), tree.viewport().width())
                self.assertTrue(tree.verticalScrollBar().isVisible())
                for col in (1, 2, 9, 10):
                    self.assertFalse(tree.isColumnHidden(col))
                if width == 1400:
                    self.assertTrue(all(not tree.isColumnHidden(i) for i in range(11)))
        tree.clear()
        # Row layout and scrollbar geometry can be separate posted events.
        for _ in range(3):
            app.processEvents()
        self.assertFalse(tree.verticalScrollBar().isVisible())
        self.assertEqual(tree.header().length(), tree.viewport().width())
