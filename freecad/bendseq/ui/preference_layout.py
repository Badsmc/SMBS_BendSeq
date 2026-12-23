"""Shared native Qt layouts for BendSeq preference pages."""
from __future__ import annotations

from .localization import tr
from .pressbrake_theme import layout_spacing, style_form, style_group, SECTION_PADDING, theme_surface


def scroll_page(qt, title):
    page = qt.QScrollArea()
    page.setWindowTitle(title)
    page.setFrameShape(qt.QFrame.NoFrame)
    page.setWidgetResizable(True)
    body = qt.QWidget()
    layout = qt.QVBoxLayout(body)
    layout_spacing(layout, spacing=SECTION_PADDING)
    page.setWidget(body)
    theme_surface(page)
    return page, layout


def group(qt, layout, title):
    box = style_group(qt.QGroupBox(title))
    layout.addWidget(box)
    form = style_form(qt, qt.QFormLayout(box))
    layout_spacing(form, margin=SECTION_PADDING)
    return box, form


def row(qt, form, key, field):
    title = tr(key)
    label = qt.QLabel(title)
    label.setMinimumWidth(0)
    label.setWordWrap(True)
    label.setBuddy(field)
    field.setAccessibleName(title)
    if isinstance(field, qt.QComboBox):
        field.setSizeAdjustPolicy(qt.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        field.setMinimumContentsLength(12)
        field.setMinimumWidth(100)
        field.currentTextChanged.connect(field.setToolTip)
        field.setToolTip(field.currentText())
    else:
        field.setMinimumWidth(min(140, field.sizeHint().width()))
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
