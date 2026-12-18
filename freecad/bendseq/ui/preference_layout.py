"""Shared native Qt layouts for BendSeq preference pages."""
from __future__ import annotations

from .localization import tr


def scroll_page(qt, title):
    page = qt.QScrollArea()
    page.setWindowTitle(title)
    page.setFrameShape(qt.QFrame.NoFrame)
    page.setWidgetResizable(True)
    body = qt.QWidget()
    layout = qt.QVBoxLayout(body)
    layout.setContentsMargins(8, 8, 8, 8)
    layout.setSpacing(12)
    page.setWidget(body)
    return page, layout


def group(qt, layout, title):
    box = qt.QGroupBox(title)
    layout.addWidget(box)
    form = qt.QFormLayout(box)
    form.setRowWrapPolicy(qt.QFormLayout.WrapLongRows)
    form.setFieldGrowthPolicy(qt.QFormLayout.AllNonFixedFieldsGrow)
    form.setHorizontalSpacing(16)
    form.setVerticalSpacing(8)
    return box, form


def row(qt, form, key, field):
    title = tr(key)
    label = qt.QLabel(title)
    label.setMinimumWidth(210)
    label.setWordWrap(True)
    label.setBuddy(field)
    field.setAccessibleName(title)
    if isinstance(field, qt.QComboBox):
        field.setSizeAdjustPolicy(qt.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        field.setMinimumContentsLength(12)
        field.setMinimumWidth(160)
        field.currentTextChanged.connect(field.setToolTip)
        field.setToolTip(field.currentText())
    else:
        field.setMinimumWidth(max(140, field.sizeHint().width()))
    form.addRow(label, field)


def note(qt, key):
    label = qt.QLabel(tr(key))
    label.setWordWrap(True)
    return label


def check(qt, key):
    # Wrap by font metrics, including locales without spaces.
    text = tr(key)
    control = qt.QCheckBox(text)
    control.setAccessibleName(text)
    metrics = control.fontMetrics()
    limit = max(270, metrics.height() * 18)
    lines = []
    for line in text.splitlines():
        while metrics.boundingRect(line).width() > limit:
            end = len(line)
            while end > 1 and metrics.boundingRect(line[:end]).width() > limit:
                end -= 1
            split = line.rfind(" ", 0, end + 1)
            end = split if split > 0 else end
            lines.append(line[:end])
            line = line[end:].lstrip()
        lines.append(line)
    control.setText("\n".join(lines))
    return control
