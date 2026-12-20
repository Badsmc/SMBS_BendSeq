"""Pointer regressions for PressBrakeSim tables in a styled FreeCAD host."""
import os
import unittest

from freecad.bendseq.commands.workspace_runtime import _qt
from freecad.bendseq.ui.item_views import click_only_rows
from freecad.bendseq.ui.workspace_widgets import workspace_widgets


class ItemViews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            cls.core, cls.gui, cls.qt = _qt()
        except ImportError as exc:
            raise unittest.SkipTest(str(exc))
        cls.app = cls.qt.QApplication.instance() or cls.qt.QApplication([])

    def send_mouse(self, target, point, kind, button, buttons):
        event = self.gui.QMouseEvent(kind, self.core.QPointF(point), button, buttons,
                                     self.core.Qt.NoModifier)
        self.app.sendEvent(target, event)

    def click(self, target, point):
        q, event = self.core.Qt, self.core.QEvent
        self.send_mouse(target, point, event.MouseButtonPress, q.LeftButton, q.LeftButton)
        self.send_mouse(target, point, event.MouseButtonRelease, q.LeftButton, q.NoButton)

    def hover(self, target, point):
        c = self.core
        self.send_mouse(target, point, c.QEvent.MouseMove, c.Qt.NoButton, c.Qt.NoButton)
        self.app.sendEvent(target, self.gui.QHoverEvent(
            c.QEvent.HoverMove, c.QPointF(point), c.QPointF(-1, -1)))
        self.app.processEvents()

    def test_hover_keeps_selection_and_row_colours_click_selects_once(self):
        c, w = self.core, self.qt
        tree = workspace_widgets(c, self.gui, w).operations_tree()
        table = w.QTableWidget(3, 1)
        picker = w.QListWidget()
        for row in range(3):
            text = f"B0{row+1}"
            w.QTreeWidgetItem(tree, [text])
            table.setItem(row, 0, w.QTableWidgetItem(text))
            picker.addItem(text)
        for view in (tree, table, picker):
            with self.subTest(view=type(view).__name__):
                self.addCleanup(view.close)
                click_only_rows(view, c)
                view.setStyleSheet("QAbstractItemView::item:hover {background:#ff00ff;}")
                viewport = view.viewport()
                viewport.setMouseTracking(True)  # Simulate the host reapplying a theme.
                view.show()
                self.app.processEvents()
                first, second = (view.model().index(i, 0) for i in (0, 1))
                view.setCurrentIndex(first)
                entered, clicked = [], []
                view.entered.connect(lambda index: entered.append(index.row()))
                view.clicked.connect(lambda index: clicked.append(index.row()))
                point = view.visualRect(second).center()
                before = viewport.grab().toImage().pixelColor(point)
                self.hover(viewport, point)
                self.assertEqual(view.currentIndex(), first)
                self.assertEqual(viewport.grab().toImage().pixelColor(point), before)
                self.assertEqual((entered, clicked), ([], []))
                self.click(viewport, point)
                self.assertEqual(view.currentIndex(), second)
                self.assertEqual(clicked, [1])
                self.hover(viewport, view.visualRect(first).center())
                self.assertEqual(view.currentIndex(), second)
                view.close()

    def test_embedded_button_and_drag_moves(self):
        c, w = self.core, self.qt
        view = click_only_rows(w.QTreeWidget(), c)
        self.addCleanup(view.close)
        view.setColumnCount(2)
        row = w.QTreeWidgetItem(view, ["B01", ""])
        button = w.QToolButton(view)
        view.setItemWidget(row, 1, button)
        view.show()
        self.app.processEvents()
        actions = []
        button.clicked.connect(lambda *_: actions.append("edit"))
        view.itemClicked.connect(lambda *_: actions.append("seek"))
        point = button.rect().center()
        self.hover(button, point)
        self.assertEqual(actions, [])
        self.click(button, point)
        self.assertEqual(actions, ["edit"])
        self.click(view.viewport(), view.visualRect(view.model().index(0,0)).center())
        self.assertEqual(actions, ["edit", "seek"])
        move = self.gui.QMouseEvent(c.QEvent.MouseMove, c.QPointF(point), c.Qt.NoButton,
                                    c.Qt.LeftButton, c.Qt.NoModifier)
        for event in (move, c.QEvent(c.QEvent.ToolTip), c.QEvent(c.QEvent.Wheel)):
            self.assertFalse(view._passive_motion_filter.eventFilter(view.viewport(), event))
