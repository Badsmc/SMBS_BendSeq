"""Presentation must stay local, preserve controls and use native palette roles."""
import unittest
from unittest.mock import patch

class UnifiedUI(unittest.TestCase):
    def qt(self):
        try:
            from freecad.bendseq.commands.workspace_runtime import _qt
            C, G, W = _qt()
        except ImportError:
            self.skipTest("Qt host unavailable")
        self.app = W.QApplication.instance() or W.QApplication([])
        return C, G, W

    def test_scoped_theme_and_roles(self):
        C, G, W = self.qt()
        from freecad.bendseq.ui.pressbrake_theme import style_surface, style_action, OUTER_MARGIN, theme_colors
        before = self.app.styleSheet()
        other = W.QWidget()
        outside = W.QPushButton("Outside", other)
        dialog = W.QDialog()
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(other.deleteLater)
        outer = W.QVBoxLayout(dialog)
        form = W.QFormLayout()
        outer.addLayout(form)
        field = W.QLineEdit()
        form.addRow("Reference distance, millimetres", field)
        tabs = W.QTabWidget()
        tabs.addTab(W.QWidget(), "One")
        outer.addWidget(tabs)
        tree = W.QTreeWidget()
        outer.addWidget(tree)
        box = W.QDialogButtonBox(W.QDialogButtonBox.Save | W.QDialogButtonBox.Cancel)
        outer.addWidget(box)
        save = box.button(W.QDialogButtonBox.Save)
        save.setObjectName("KeepThisName")
        calls = []
        save.clicked.connect(lambda: calls.append(True))
        style_surface(W, dialog)
        self.assertEqual(self.app.styleSheet(), before)
        self.assertFalse(outside.styleSheet())
        self.assertEqual(save.objectName(), "KeepThisName")
        self.assertIn(theme_colors()["primary_ink"], save.styleSheet())
        self.assertNotEqual(save.styleSheet(), box.button(W.QDialogButtonBox.Cancel).styleSheet())
        self.assertEqual(outer.contentsMargins().left(), OUTER_MARGIN)
        self.assertTrue(tabs.documentMode())
        self.assertTrue(tree.alternatingRowColors())
        label = form.labelForField(field)
        self.assertTrue(label.wordWrap())
        self.assertIs(label.buddy(), field)
        self.assertEqual(field.accessibleName(), label.text())
        save.click()
        self.assertEqual(calls, [True])
        save.setEnabled(False)
        save.click()
        self.assertEqual(calls, [True])
        save.setEnabled(True)
        original_palette = G.QPalette(self.app.palette())
        self.addCleanup(self.app.setPalette, original_palette)
        for light in (True, False):
            palette = G.QPalette(original_palette)
            palette.setColor(G.QPalette.Window, G.QColor("#f5f5f7" if light else "#212225"))
            palette.setColor(G.QPalette.Highlight, G.QColor("#0866d9"))
            palette.setColor(G.QPalette.HighlightedText, G.QColor("#ffffff"))
            self.app.setPalette(palette)
            dialog.resize(400, 460)
            dialog.show()
            self.app.processEvents()
            self.assertFalse(dialog.grab().isNull())
            rendered = save.grab().toImage()
            self.assertEqual(rendered.pixelColor(5, rendered.height()//2),
                             G.QColor(theme_colors()["primary"]))
        dialog.close()
        # Deleting a styled control also retires its QObject listener. A later
        # palette change cannot touch a dead widget.
        temporary = W.QPushButton("Temporary", other)
        style_action(temporary, primary=True)
        destroyed = []
        temporary.destroyed.connect(lambda *_: destroyed.append(True))
        temporary.deleteLater()
        C.QCoreApplication.sendPostedEvents(None, C.QEvent.DeferredDelete)
        self.assertEqual(destroyed, [True])
        self.app.setPalette(original_palette)
        self.app.processEvents()

    def test_conflicting_host_styles_have_readable_local_surfaces(self):
        C, G, W = self.qt()
        from freecad.bendseq.ui.pressbrake_theme import style_surface, theme_colors, section_card, LIGHT, DARK
        original = G.QPalette(self.app.palette())
        old_qss = self.app.styleSheet()
        self.addCleanup(self.app.setPalette, original)
        self.addCleanup(self.app.setStyleSheet, old_qss)
        # Reproduce an inherited stylesheet with bright backgrounds and white text.
        self.app.setStyleSheet("QWidget {background: white; color: white;}"
                               "QLineEdit, QComboBox, QPushButton {background: white; color: white;}")
        dialog = W.QDialog()
        self.addCleanup(dialog.deleteLater)
        layout = W.QVBoxLayout(dialog)
        card, content = section_card(C, W, "Section")
        layout.addWidget(card)
        label = W.QLabel("Readable label")
        content.addWidget(label)
        entry = W.QLineEdit("Editable value")
        content.addWidget(entry)
        button = W.QPushButton("Apply")
        content.addWidget(button)
        combo = W.QComboBox()
        combo.addItems(["Selection", "Another"])
        content.addWidget(combo)
        tabs = W.QTabWidget()
        child = W.QWidget()
        tabs.addTab(child, "Tab")
        content.addWidget(tabs)
        table = W.QTableWidget(1, 1)
        table.setItem(0, 0, W.QTableWidgetItem("Cell"))
        table.selectRow(0)
        content.addWidget(table)
        style_surface(W, dialog, primary=button)
        for dark in (False, True):
            with self.subTest(dark=dark):
                pal = G.QPalette(original)
                pal.setColor(G.QPalette.Window, G.QColor("#202124" if dark else "#ffffff"))
                self.app.setPalette(pal)
                dialog.resize(400, 420)
                dialog.show()
                self.app.processEvents()
                colors = DARK if dark else LIGHT
                def pixel(widget, x=6, y=8):
                    return widget.grab().toImage().pixelColor(x, y).name()
                self.assertEqual(pixel(dialog, 2, 2), colors["window"].lower())
                self.assertEqual(pixel(card), colors["card"].lower())
                self.assertEqual(pixel(entry, entry.width()-12), colors["base"].lower())
                self.assertEqual(pixel(tabs, tabs.width()-8, 8), colors["window"].lower())
                self.assertEqual(pixel(button, 8, button.height()//2), colors["primary"].lower())
                self.assertEqual(label.palette().color(G.QPalette.WindowText).name(), colors["text"].lower())
                self.assertEqual(entry.palette().color(G.QPalette.Text).name(), colors["text"].lower())
        self.assertIn("color: white", self.app.styleSheet())
        dialog.close()

    def test_theme_pairs_meet_contrast(self):
        from freecad.bendseq.ui.pressbrake_theme import LIGHT, DARK
        def luminance(value):
            v = [int(value[i:i+2],16)/255 for i in (1,3,5)]
            return sum(w*(x/12.92 if x<=.04045 else ((x+.055)/1.055)**2.4)
                       for w,x in zip((.2126,.7152,.0722),v))
        for colors in (LIGHT,DARK):
            for fg,bg in (("text","window"),("text","card"),("text","base"),
                          ("text","alternate"),("text","button"),("muted","window"),
                          ("disabled","alternate"),("accent_ink","accent"),
                          ("primary_ink","primary"),("primary_ink","primary_hover"),
                          ("link","card"),("warning","card"),("danger","card")):
                a,b=sorted((luminance(colors[fg]),luminance(colors[bg])))
                self.assertGreaterEqual((b+.05)/(a+.05),4.5,(fg,bg,colors))

    def test_preferences_fit_all_catalogs(self):
        try:
            import FreeCAD
        except ImportError:
            self.skipTest("FreeCAD host unavailable")
        C, G, W = self.qt()
        from freecad.bendseq.ui.workbench_preferences import (
            GeneralPreferences, SimulationPreferences, PdfPreferences)
        from freecad.bendseq.ui.mesh_preferences import CollisionPreferences
        from freecad.bendseq.ui.localization import _SUPPORTED
        for language in _SUPPORTED:
            with patch("freecad.bendseq.ui.localization.interface_language", return_value=language):
                for factory in (GeneralPreferences, SimulationPreferences, CollisionPreferences, PdfPreferences):
                    with self.subTest(language=language, page=factory.__name__):
                        page = factory()
                        widget = page.form
                        widget.resize(600, 650)
                        widget.show()
                        self.app.processEvents()
                        if isinstance(widget, W.QScrollArea):
                            self.assertEqual(widget.horizontalScrollBar().maximum(), 0)
                        for tabs in widget.findChildren(W.QTabWidget):
                            for index in range(tabs.count()):
                                tabs.setCurrentIndex(index)
                                self.app.processEvents()
                                area = tabs.currentWidget()
                                if isinstance(area, W.QScrollArea):
                                    self.assertEqual(area.horizontalScrollBar().maximum(), 0)
                        widget.close()
                        widget.deleteLater()

    def test_tool_library_inspector_adapts(self):
        try:
            import FreeCAD
        except ImportError:
            self.skipTest("FreeCAD host unavailable")
        C, G, W = self.qt()
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from freecad.bendseq.core.geometry_backend.io.tooling_library import ToolingLibrary
        from freecad.bendseq.ui.tooling_panel import ToolingPanel
        with TemporaryDirectory() as root:
            (Path(root)/"punch").mkdir()
            (Path(root)/"die").mkdir()
            dialog = ToolingPanel(ToolingLibrary(Path(root)))
            dialog.resize(1000, 660)
            dialog.show()
            self.app.processEvents()
            splitter = dialog._tooling_splitter
            self.assertEqual(splitter.orientation(), C.Qt.Horizontal)
            punch = dialog.punch_list
            dialog.resize(480, 760)
            self.app.processEvents()
            self.assertEqual(splitter.orientation(), C.Qt.Vertical)
            self.assertIs(dialog.punch_list, punch)
            dialog.close()
            dialog.deleteLater()

    def test_warning_visible_in_simulation(self):
        C, G, W = self.qt()
        from freecad.bendseq.commands.task_status import task_status_mixin
        class Panel(task_status_mixin(C,W)):
            pass
        p = Panel()
        p.status = W.QLabel()
        p._task_status_chip = W.QLabel()
        p._native_task_panel = object()
        p._task_stack = W.QStackedWidget()
        p._page_simulation = W.QWidget()
        p._task_stack.addWidget(p._page_simulation)
        for state, caption in (("ready","Ready"),("warning","Warning"),
                               ("unverified","Unverified"),("error","Error")):
            with patch("freecad.bendseq.ui.pressbrake_theme.classify_status",return_value=(state,caption)):
                p._on_task_status_change("message")
            self.assertEqual(p.status.isHidden(),state=="ready")

if __name__ == "__main__":
    unittest.main()
