"""Presentation helpers scoped to BendSeq widgets, using the active Qt palette."""
from __future__ import annotations

from functools import lru_cache

from freecad.bendseq.ui.localization import interface_language, language_metadata, tr

OUTER_MARGIN = 12
SECTION_PADDING = 12
SECTION_GAP = 8
CONTROL_GAP = 6
CORNER_RADIUS = 8


def heading(label, *, page=False):
    font = label.font()
    font.setBold(True)
    if page and font.pointSizeF() > 0:
        font.setPointSizeF(font.pointSizeF() + 2)
    label.setFont(font)
    label.setWordWrap(True)
    return label


# One neutral surface hierarchy shared by Tasks, dialogs and preferences.
# Foreground and background are always chosen together. Using palette() in
# separate local QSS rules allowed FreeCAD's parent stylesheet to supply the
# opposite half of a colour pair (white text on a light background).
LIGHT = dict(window="#F2F3F5", card="#FFFFFF", base="#FFFFFF", alternate="#F6F7F9",
             text="#202124", muted="#535961", disabled="#646A73", border="#C6CBD3",
             button="#FFFFFF", hover="#E8EDF4", pressed="#DCE5F0",
             accent="#005DBB", accent_hover="#004D9D", accent_ink="#FFFFFF", primary="#D9EAFE", primary_ink="#084782", primary_hover="#C2DEFB",
             warning="#925400", danger="#AB2724", link="#005DBB")
DARK = dict(window="#242528", card="#303236", base="#292B2F", alternate="#33353A",
            text="#F3F4F6", muted="#C3C7CF", disabled="#A6AAB2", border="#5F646E",
            button="#393C42", hover="#444951", pressed="#4D5560",
            accent="#79B4FF", accent_hover="#A0CAFF", accent_ink="#10233D", primary="#244A77", primary_ink="#F3F8FF", primary_hover="#305D91",
            warning="#FFC66D", danger="#FF9791", link="#9CC8FF")


def theme_colors():
    from ..icon_theme import is_dark_theme
    return DARK if is_dark_theme() else LIGHT


# Theme templates are rendered with concrete colours so nested host QSS cannot
# accidentally substitute another widget's palette roles.
CARD_STYLE = """
QFrame#SMBS_SectionCard {background: @card; border: 1px solid @border;
 border-radius: 10px;}
QFrame#SMBS_SectionCard QLabel {background: transparent; color: @text; border: none;}
"""
TABLE_STYLE = """
QAbstractItemView {background: @base; color: @text; alternate-background-color: @alternate;
 selection-background-color: @accent; selection-color: @accent_ink;
 border: 1px solid @border; border-radius: 7px; gridline-color: @border;}
QAbstractItemView::item {padding: 4px 3px;}
QHeaderView::section {background: @alternate; color: @text; padding: 6px 4px;
 border: none; border-bottom: 1px solid @border;}
QTableCornerButton::section {background: @alternate; border: none;}
"""
SECONDARY_STYLE = """
QPushButton, QToolButton {background: @button; color: @text;
 border: 1px solid @border; border-radius: 7px; padding: 4px 9px;}
QPushButton:hover, QToolButton:hover {background: @hover; border-color: @accent;}
QPushButton:focus, QToolButton:focus {border-color: @accent;}
QPushButton:pressed, QToolButton:pressed {background: @pressed; color: @text;}
QPushButton:disabled, QToolButton:disabled {background: @alternate; color: @disabled;
 border-color: @border;}
"""
PRIMARY_STYLE = """
QPushButton, QToolButton {background: @primary; color: @primary_ink;
 border: 1px solid @accent; border-radius: 7px; padding: 4px 10px;}
QPushButton:hover, QToolButton:hover {background: @primary_hover; color: @primary_ink;}
QPushButton:focus, QToolButton:focus {border: 1px solid @text;}
QPushButton:pressed, QToolButton:pressed {background: @primary_hover; color: @primary_ink;}
QPushButton:disabled, QToolButton:disabled {background: @alternate; color: @disabled;
 border-color: @border;}
"""
SURFACE_STYLE = """
/* Exact QWidget matches plain layout containers, not CAD/GL subclasses. */
.QWidget, .QFrame, QStackedWidget, QSplitter, QTabWidget, QDialogButtonBox {
 background: transparent; color: @text;}
*[bendseqSurface="true"] {background: @window; color: @text;}
QScrollArea, QScrollArea > QWidget > QWidget {background: @window; border: none;}
QLabel {background: transparent; color: @text;}
QLabel:disabled, QCheckBox:disabled, QRadioButton:disabled {color: @disabled;}
QCheckBox, QRadioButton {background: transparent; color: @text; spacing: 7px; border: 1px solid transparent;}
QCheckBox::indicator, QRadioButton::indicator {width: 15px; height: 15px;
 background: @base; border: 1px solid @border; border-radius: 4px;}
QCheckBox::indicator:checked {background: @accent; border-color: @accent;
 image: url("@check_icon");}
QCheckBox::indicator:indeterminate {background: @accent; border-color: @accent;
 image: url("@dash_icon");}
QRadioButton::indicator {border-radius: 8px;}
QRadioButton::indicator:checked {background: @accent; border: 4px solid @base;}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {background: @alternate;
 border-color: @disabled;}
QCheckBox::indicator:checked:disabled {image: url("@disabled_check_icon");}
QCheckBox:focus, QRadioButton:focus {border: 1px solid @accent; border-radius: 4px;}

QLineEdit, QComboBox, QAbstractSpinBox, QTextEdit, QPlainTextEdit {
 background: @base; color: @text; selection-background-color: @accent;
 selection-color: @accent_ink; border: 1px solid @border; border-radius: 6px;
 padding: 3px 6px;}
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus,
 QTextEdit:focus, QPlainTextEdit:focus {border-color: @accent;}
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled,
 QTextEdit:disabled, QPlainTextEdit:disabled {background: @alternate; color: @disabled;}
QComboBox::drop-down {subcontrol-origin: border; subcontrol-position: top right;
 width: 22px; background: @button; border-left: 1px solid @border;
 border-top-right-radius: 6px; border-bottom-right-radius: 6px;}
QComboBox::down-arrow {image: url("@down_icon"); width: 12px; height: 12px;}
QAbstractSpinBox {padding-right: 22px;}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {
 subcontrol-origin: border; width: 20px; background: @button; border-left: 1px solid @border;}
QAbstractSpinBox::up-button {subcontrol-position: top right; border-top-right-radius: 6px;}
QAbstractSpinBox::down-button {subcontrol-position: bottom right; border-bottom-right-radius: 6px;}
QAbstractSpinBox::up-arrow {image: url("@up_icon"); width: 10px; height: 10px;}
QAbstractSpinBox::down-arrow {image: url("@down_icon"); width: 10px; height: 10px;}
QSlider {background: transparent;}
QSlider::groove:horizontal {background: @border; height: 4px; border-radius: 2px;}
QSlider::groove:vertical {background: @border; width: 4px; border-radius: 2px;}
QSlider::handle:horizontal {background: @accent; border: 1px solid @base;
 width: 13px; margin: -5px 0; border-radius: 7px;}
QSlider::handle:vertical {background: @accent; border: 1px solid @base;
 height: 13px; margin: 0 -5px; border-radius: 7px;}
QSlider::handle:disabled {background: @disabled;}
QSlider::handle:focus {border: 2px solid @text;}
QScrollBar:vertical {background: @window; width: 12px; margin: 0; border: none;}
QScrollBar:horizontal {background: @window; height: 12px; margin: 0; border: none;}
QScrollBar::handle {background: @border; border: 2px solid @window; border-radius: 6px;
}
QScrollBar::handle:vertical {min-height: 24px;}
QScrollBar::handle:horizontal {min-width: 24px;}
QScrollBar::handle:hover {background: @muted;}
QScrollBar::add-line, QScrollBar::sub-line {height: 0; width: 0; border: none;}
QScrollBar::add-page, QScrollBar::sub-page {background: transparent;}
QComboBox QAbstractItemView {background: @base; color: @text;
 selection-background-color: @accent; selection-color: @accent_ink;}
QTabWidget::pane {border: 0; background: @window;}
QTabBar {background: @window; border: none;}
QTabBar::tab {background: @window; color: @muted; padding: 7px 10px;
 border: none; border-bottom: 2px solid transparent; margin-right: 2px;
 border-top-left-radius: 6px; border-top-right-radius: 6px;}
QTabBar::tab:selected {background: @card; color: @link; border-bottom: 2px solid @accent;
 font-weight: bold;}
QTabBar::tab:hover:!selected {background: @hover; color: @text;}
QTabBar::tab:disabled {color: @disabled;}
QMenu {background: @card; color: @text; border: 1px solid @border;}
QMenu::item:selected {background: @accent; color: @accent_ink;}
QMenu::item:disabled {color: @disabled;}
QToolTip {background: @card; color: @text; border: 1px solid @border; padding: 3px;}
""" + SECONDARY_STYLE + TABLE_STYLE


def _render(sheet, colors):
    import re
    from ..paths import ICONS
    icons = ICONS / "ui_chrome"
    variant = "dark" if colors is DARK else "light"
    colors = dict(colors, **{name+"_icon": (icons / (variant+"_"+name+".svg")).as_posix()
                              for name in ("up", "down", "check", "dash", "disabled_check")})
    return re.sub(r"@([a-z_]+)", lambda match: colors[match.group(1)], sheet)


def _apply_palette(widget, gui, colors):
    p = gui.QPalette(widget.palette())
    roles = {"Window":"window", "WindowText":"text", "Base":"base",
             "AlternateBase":"alternate", "Text":"text", "Button":"button",
             "ButtonText":"text", "Highlight":"accent", "HighlightedText":"accent_ink",
             "ToolTipBase":"card", "ToolTipText":"text", "Link":"link",
             "LinkVisited":"link", "Mid":"border", "Midlight":"border",
             "Light":"card", "Dark":"muted", "PlaceholderText":"muted"}
    for group in (gui.QPalette.Active, gui.QPalette.Inactive, gui.QPalette.Disabled):
        for role, name in roles.items():
            value = getattr(gui.QPalette, role, None)
            if value is not None:
                if group == gui.QPalette.Disabled and name in ("text", "muted", "link"):
                    name = "disabled"
                p.setColor(group, value, gui.QColor(colors[name]))
    widget.setPalette(p)


def layout_spacing(layout, *, margin=OUTER_MARGIN, spacing=SECTION_GAP):
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(spacing)
    return layout


def palette_style(widget, sheet, *, surface=False):
    """Own only this widget; refresh colours on an application theme change."""
    from ..commands.workspace_runtime import _qt
    core, gui, qt = _qt()
    app = qt.QApplication.instance()
    watcher = getattr(widget, "_bendseq_palette_style", None)

    def apply(owner, template, is_surface):
        colors = theme_colors()
        if is_surface and gui is not None:
            _apply_palette(owner, gui, colors)
        owner.setStyleSheet(_render(template, colors))

    if watcher is not None:
        watcher.sheet = sheet
        watcher.surface = surface
        apply(widget, sheet, surface)
        return
    apply(widget, sheet, surface)
    if app is None or not hasattr(app, "paletteChanged"):
        return

    class PaletteStyle(core.QObject):
        def __init__(self, owner, text, is_surface):
            super().__init__(owner)
            self.sheet = text
            self.surface = is_surface

        @core.Slot()
        def refresh(self):
            owner = self.parent()
            if owner is not None:
                apply(owner, self.sheet, self.surface)

    watcher = PaletteStyle(widget, sheet, surface)
    widget._bendseq_palette_style = watcher
    app.paletteChanged.connect(watcher.refresh)


def theme_surface(root):
    """Paint a local, self-contained surface even under a conflicting host QSS."""
    from ..commands.workspace_runtime import _qt
    core, _, qt = _qt()
    if not isinstance(getattr(qt, "QWidget", None), type):
        return root
    root.setProperty("bendseqSurface", True)
    root.setAttribute(core.Qt.WA_StyledBackground, True)
    palette_style(root, SURFACE_STYLE, surface=True)
    return root


def style_card(frame):
    frame.setObjectName("SMBS_SectionCard")
    palette_style(frame, CARD_STYLE)
    return frame


def section_card(QtCore, QtWidgets, title: str):
    frame = style_card(QtWidgets.QFrame())
    layout = layout_spacing(QtWidgets.QVBoxLayout(frame), margin=SECTION_PADDING)
    if title:
        layout.addWidget(heading(QtWidgets.QLabel(title)))
    return frame, layout


def style_action(button, primary=False, compact=False):
    """Style one action; never replace its identity, signal or enabled state."""
    name = ("SMBS_PrimaryAction" if primary else
            "SMBS_CompactButton" if compact else "SMBS_ActionButton")
    if not button.objectName():
        button.setObjectName(name)
    button.setProperty("bendseqAction", True)
    height = button.fontMetrics().height() + (10 if compact else 14)
    button.setMinimumHeight(min(button.maximumHeight(), max(button.minimumHeight(), height, 28 if compact else 32)))
    # Palette roles adapt when switching the FreeCAD theme. Do not change
    # native icon-only controls: their existing icon colour/focus must survive.
    if primary:
        font = button.font()
        font.setBold(True)
        button.setFont(font)
        if button.text():
            palette_style(button, PRIMARY_STYLE)
        else:
            palette_style(button, SECONDARY_STYLE)
    elif not button.styleSheet():
        palette_style(button, SECONDARY_STYLE)
    if not button.toolTip():
        button.setToolTip(button.text())
    if not button.accessibleName():
        button.setAccessibleName(button.text())
    return button


def style_tabs(tabs):
    tabs.setDocumentMode(True)
    bar = tabs.tabBar()
    bar.setExpanding(False)
    bar.setUsesScrollButtons(True)
    bar.setDrawBase(False)


def style_table(view):
    view.setAlternatingRowColors(True)
    if not view.styleSheet():
        palette_style(view, TABLE_STYLE)
    return view


def style_group(box):
    # A quiet inset panel with the title outside its border. Native field
    # painting (including check indicators) remains untouched.
    title_height = box.fontMetrics().height() + 6
    palette_style(box,
        "QGroupBox {background: @card; color: @text; border: 1px solid @border; border-radius: 10px;"
        f" margin-top: {title_height}px; padding-top: 2px;" + "}"
        "QGroupBox::title {subcontrol-origin: margin; subcontrol-position: top left;"
        " left: 2px; padding: 1px 0; font-weight: bold; color: @text; background: transparent;}"
    )
    return box


def style_form(qt, form):
    form.setRowWrapPolicy(qt.QFormLayout.WrapLongRows)
    form.setFieldGrowthPolicy(qt.QFormLayout.AllNonFixedFieldsGrow)
    form.setHorizontalSpacing(SECTION_PADDING)
    form.setVerticalSpacing(SECTION_GAP)
    return form


def style_surface(qt, root, *, primary=None, margin=OUTER_MARGIN):
    """One pass over an owned dialog/page, not FreeCAD or the QApplication.

    Preserve explicitly configured controls, scene views, widget ownership,
    signal connections and keyboard shortcuts. No filters or timers.
    """
    theme_surface(root)
    if root.layout() is not None:
        layout_spacing(root.layout(), margin=margin)
    for form in root.findChildren(qt.QFormLayout):
        style_form(qt, form)
        for i in range(form.rowCount()):
            label_item = form.itemAt(i, qt.QFormLayout.LabelRole)
            field_item = form.itemAt(i, qt.QFormLayout.FieldRole)
            label = label_item.widget() if label_item else None
            field = field_item.widget() if field_item else None
            if isinstance(label, qt.QLabel):
                label.setWordWrap(True)
                if field is not None:
                    if not label.buddy():
                        label.setBuddy(field)
                    if not field.accessibleName():
                        field.setAccessibleName(label.text())
    for group in root.findChildren(qt.QGroupBox):
        if not group.styleSheet() and not group.isCheckable():
            style_group(group)
    for tabs in root.findChildren(qt.QTabWidget):
        style_tabs(tabs)
    for kind in (qt.QTreeWidget, qt.QTableWidget, qt.QListWidget):
        for view in root.findChildren(kind):
            style_table(view)
    main_actions = [primary] if primary is not None else []
    for box in root.findChildren(qt.QDialogButtonBox):
        for btn in box.buttons():
            if box.buttonRole(btn) == qt.QDialogButtonBox.AcceptRole:
                main_actions.append(btn)
                break
    for btn in root.findChildren(qt.QPushButton):
        if not btn.property("bendseqAction"):
            style_action(btn, primary=btn in main_actions, compact=not bool(btn.text()))
    return root


@lru_cache(maxsize=16)
def _status_prefixes(language):
    # Match the translated start of a message, never arbitrary tool names.
    groups = (
        ("error", "Error", ("error", "invalid_configuration", "auto_tooling_failed", "confirmed_collisions")),
        ("unverified", "Unverified", ("unverified_5f496335", "collisions_not_checked")),
        ("warning", "Warning", ("warning", "shortfall_warning", "the_check_is_incomplete",
                                "conditional_end_zone_overlaps", "conditional", "not_checked")),
        ("running", "Running", ("checking_for_collisions", "calculating", "working")),
        ("success", "Ready", ("completed", "auto_tooling_ok", "no_collisions_found_at_the_checked_positions")),
    )
    return tuple((state, label, tuple(tr(key, language=language).split("{", 1)[0].strip().casefold()
                                     for key in keys))
                 for state, label, keys in groups)


def classify_status(message: str) -> tuple[str, str]:
    """Conservative visual classification, never infer physical safety."""
    raw = str(message or "")
    language = interface_language()
    text = raw.strip().casefold()
    text = text.removeprefix(tr("collision_check", language=language).casefold() + " · ")
    for state, label, prefixes in _status_prefixes(language):
        if any(prefix and text.startswith(prefix) for prefix in prefixes):
            return state, label
    upper = raw.upper()
    lower = raw.lower()
    tokens = language_metadata("ru").get("status_tokens", {})
    if any(term in lower for term in (
        *tokens.get("error", ()), "cannot", "failed", "error:",
        "could not", "unable", "unavailable", "stopped due to", "invalid", "rejected",
    )):
        return "error", "Error"
    if any(term in upper for term in ("UNVERIFIED", "UNSUPPORTED", "NOT_VERIFIED")):
        return "unverified", "Unverified"
    if any(term in lower for term in (
        *tokens.get("warning", ()), "conditional",
        "not checked", "not verified", "incomplete", "preliminary",
        "did not start", "not started", "no candidates found", "no solution",
    )):
        return "warning", "Warning"
    if any(term in lower for term in (
        *tokens.get("running", ()), "auto play: ",
        "checking", "searching", "calculating", "in progress",
    )):
        return "running", "Running"
    if any(term in lower for term in (
        *tokens.get("success", ()), "ready",
        "loaded", "saved", "completed", "found", "applied",
    )):
        return "success", "Ready"
    return "ready", "Ready"
