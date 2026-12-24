"""Vector print frames for Qt's rich text (which cannot paint border-radius).

Use the measured text layout, never a fixed pixel grid. Decorations do not
take extra page slots or touch engineering geometry, warning text or settings.
"""
from .pdf_appearance import ink


def _block_marked(block):
    it = block.begin()
    while not it.atEnd():
        fragment = it.fragment()
        if fragment.isValid() and "pdf-module" in fragment.charFormat().anchorNames():
            return True
        it += 1
    return False


def module_rects(document, core, gui):
    """Return rounded module boundaries in document coordinates.

    A one-row illustration table has one frame per picture/cell, including
    captions. Other tables (including the overview schedule) form one module.
    Explicitly marked text groups get their own frame without splitting lines.
    """
    layout = document.documentLayout()
    bounds = core.QRectF(0, 0, document.size().width(), document.size().height())
    def valid(rect):
        rect = rect.intersected(bounds.adjusted(1, 1, -1, -1))
        return rect if rect.width() >= 12 and rect.height() >= 8 else None

    def cells(table):
        if table.rows() != 1 or table.columns() < 2:
            return []
        contents = []
        pictures = False
        for column in range(table.columns()):
            cell = table.cellAt(0, column)
            block = cell.firstCursorPosition().block()
            end = cell.lastCursorPosition().position()
            rect = core.QRectF()
            while block.isValid() and block.position() <= end:
                text = block.text()
                if text.strip():
                    pictures |= "\ufffc" in text
                    box = layout.blockBoundingRect(block)
                    rect = rect.united(box) if not rect.isEmpty() else box
                block = block.next()
            if not rect.isEmpty():
                # Space between adjacent picture frames; retain all captions.
                box = valid(rect.adjusted(1.5, -.5, -1.5, .5))
                if box is not None:
                    contents.append(box)
        if not pictures or not contents:
            return []
        # Align the three visual modules along the same row, even when the
        # S/L cross-section is shorter or a translated caption wraps.
        top = min(box.top() for box in contents)
        bottom = max(box.bottom() for box in contents)
        return [core.QRectF(box.left(), top, box.width(), bottom-top) for box in contents]

    # Root child tables are the operator header, figure group, or summary
    # table. Nested layout tables are handled by their parent cells only,
    # avoiding a double outline around the same artwork.
    iterator = document.rootFrame().begin()
    result = []
    while not iterator.atEnd():
        frame = iterator.currentFrame()
        if isinstance(frame, gui.QTextTable):
            pictures = cells(frame)
            if pictures:
                result.extend(pictures)
            else:
                rect = layout.frameBoundingRect(frame)
                rect = valid(rect.adjusted(.8, .8, -.8, -.8))
                if rect is not None:
                    result.append(rect)
        elif frame is None:
            block = iterator.currentBlock()
            if block.isValid() and block.text().strip() and _block_marked(block):
                rect = valid(layout.blockBoundingRect(block).adjusted(-2, -.5, 2, .5))
                if rect is not None:
                    result.append(rect)
        iterator += 1
    return result


def _rounded(rect, gui, radius):
    path = gui.QPainterPath()
    r = min(radius, rect.width()/4, rect.height()/4)
    path.addRoundedRect(rect, r, r)
    return path


def draw_framed_document(painter, document, core, gui, options):
    """Add vector decoration without changing text flow or clipping artwork.

    Paint the entire document first. Only the outlines are rounded: a
    geometry mark, collision symbol or text fragment at a corner must never
    be masked by a presentation effect.
    """
    rects = module_rects(document, core, gui)
    document.drawContents(painter)
    if not rects:
        return
    paths = [_rounded(rect, gui, 4.) for rect in rects]
    painter.save()
    try:
        painter.setRenderHint(gui.QPainter.Antialiasing, True)
        painter.setBrush(core.Qt.NoBrush)
        painter.setPen(gui.QPen(gui.QColor(ink("#d0dbe7", options)), .8))
        for path in paths:
            painter.drawPath(path)
    finally:
        painter.restore()


def draw_card_frame(painter, rect, core, gui, options):
    """Outer outline in page coordinates: consistent stroke and radius."""
    painter.save()
    try:
        painter.setRenderHint(gui.QPainter.Antialiasing, True)
        painter.setBrush(core.Qt.NoBrush)
        painter.setPen(gui.QPen(gui.QColor(ink("#a9bacb", options)), 1.05))
        painter.drawPath(_rounded(rect, gui, 8.))
    finally:
        painter.restore()
