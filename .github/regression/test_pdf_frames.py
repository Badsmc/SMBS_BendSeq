"""Rounded PDF frames are vector decorations, not extra layout or clipped data."""
from unittest import TestCase
from freecad.bendseq.ui.pdf_export_options import PdfOptions


class PdfFrames(TestCase):
    def test_native_rounded_modules_preserve_text_and_layout(self):
        try:
            from freecad.bendseq.commands.workspace_runtime import _qt
            core, gui, widgets = _qt()
        except ImportError:
            self.skipTest("Qt host unavailable")
        from freecad.bendseq.ui.pdf_frames import (
            module_rects, draw_framed_document, draw_card_frame,
        )
        app = widgets.QApplication.instance() or widgets.QApplication([])
        doc = gui.QTextDocument()
        doc.setTextWidth(500)
        resource = gui.QImage(160, 80, gui.QImage.Format_RGB32)
        resource.fill(gui.QColor("#dbdee5"))
        doc.addResource(gui.QTextDocument.ImageResource, core.QUrl("view.png"), resource)
        doc.setHtml(
            '<table width="100%" cellpadding="2"><tr><td>01/04 B01</td>'
            '<td>90°</td><td>S 190.00*</td></tr></table>'
            '<table width="100%" cellspacing="2"><tr><td align="center">'
            'Before<br><img src="view.png" width="160" height="80"></td>'
            '<td align="center">After<br><img src="view.png" width="160" height="80"></td>'
            '<td align="center"><img src="view.png" width="100" height="50"></td></tr></table>'
            '<p id="pdf-module">Punch P1 · Die D1 · X₀ = -50</p>'
            '<p>Warning: contact unconfirmed</p>'
        )
        before = doc.toPlainText()
        size = doc.size()
        rects = module_rects(doc, core, gui)
        self.assertEqual(len(rects), 5)  # header + 3 visual cells + tooling text
        for rect in rects[1:4]:
            self.assertAlmostEqual(rect.top(), rects[1].top())
            self.assertAlmostEqual(rect.bottom(), rects[1].bottom())
        self.assertLessEqual(rects[1].right(), rects[2].left())
        self.assertLessEqual(rects[2].right(), rects[3].left())
        image = gui.QImage(520, int(size.height())+30, gui.QImage.Format_RGB32)
        image.fill(gui.QColor("white"))
        painter = gui.QPainter(image)
        try:
            painter.translate(10, 10)
            draw_framed_document(painter, doc, core, gui, PdfOptions())
        finally:
            painter.end()
        self.assertEqual(doc.toPlainText(), before)
        self.assertEqual(doc.size(), size)
        # Native outer stroke is rounded, not a rectangular CSS fallback.
        frame_image = gui.QImage(100, 60, gui.QImage.Format_RGB32)
        frame_image.fill(gui.QColor("white"))
        painter = gui.QPainter(frame_image)
        try:
            draw_card_frame(painter, core.QRectF(10, 10, 80, 40), core, gui, PdfOptions())
        finally:
            painter.end()
        self.assertEqual(frame_image.pixelColor(10,10).name(), "#ffffff")
        self.assertNotEqual(frame_image.pixelColor(50,10).name(), "#ffffff")
