"""Absolute mounting angles, independent of workpiece rotation."""
from dataclasses import replace
from .localization import tr


def selector(W):
    field = W.QComboBox()
    for reverse, angle in ((False, "0°"), (True, "180°")):
        field.addItem(f"{tr('punch')} · {angle}", reverse)
    field.setToolTip(f"{tr('punch')} · 0° / 180°\nB-Code · REVERSE false / true")
    return field


def connected(blocks, item):
    """Touching segments of the selected profile form one working punch."""
    row = sorted((b for b in blocks if b.kind == "punch"), key=lambda b:b.x())
    start = end = row.index(item)
    def joined(a,b):
        return (a.piece.tool == b.piece.tool and
                abs(b.x()-a.x()-(a.piece.length+b.piece.length)/2) <= 1e-6)
    while start and joined(row[start-1],row[start]):
        start -= 1
    while end+1 < len(row) and joined(row[end],row[end+1]):
        end += 1
    return row[start:end+1]


def apply_mount(view, field, changed):
    item = view.current()
    if not item or item.kind != "punch" or field.currentIndex() < 0:
        return
    for block in connected(view.blocks, item):
        block.piece = replace(block.piece, reverse=bool(field.currentData()))
        block.describe()
    changed()
