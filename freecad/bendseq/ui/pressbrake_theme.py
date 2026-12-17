"""Presentation helpers scoped to BendSeq widgets, using the active Qt palette."""
from __future__ import annotations

from functools import lru_cache

from freecad.bendseq.ui.localization import interface_language, language_metadata, tr

OUTER_MARGIN = 8
SECTION_PADDING = 10
SECTION_GAP = 8
CORNER_RADIUS = 8


def heading(label, *, page=False):
    font = label.font()
    font.setBold(True)
    if page and font.pointSizeF() > 0:
        font.setPointSizeF(font.pointSizeF() + 2)
    label.setFont(font)
    label.setWordWrap(True)
    return label


def section_card(QtCore, QtWidgets, title: str):
    frame = QtWidgets.QFrame()
    frame.setObjectName("SMBS_SectionCard")
    frame.setStyleSheet(
        "QFrame#SMBS_SectionCard { border: 1px solid palette(mid);"
        " border-radius: 10px; }"
    )
    layout = QtWidgets.QVBoxLayout(frame)
    layout.setContentsMargins(*([SECTION_PADDING] * 4))
    layout.setSpacing(SECTION_GAP)
    if title:
        layout.addWidget(heading(QtWidgets.QLabel(title)))
    return frame, layout


def style_action(button, primary=False, compact=False):
    """Style this control only. Keep native focus, icons and keyboard actions."""
    name = ("SMBS_PrimaryAction" if primary else
            "SMBS_CompactButton" if compact else "SMBS_ActionButton")
    button.setObjectName(name)
    button.setProperty("bendseqAction", True)
    height = button.fontMetrics().height() + (10 if compact else 14)
    button.setMinimumHeight(height)
    # FreeCAD stylesheets can override the application palette. Leave all
    # foreground/background pairs and disabled states to the host style.
    if primary:
        font = button.font()
        font.setBold(True)
        button.setFont(font)
    if not button.toolTip():
        button.setToolTip(button.text())
    return button


def style_tabs(tabs):
    tabs.setDocumentMode(True)
    bar = tabs.tabBar()
    bar.setExpanding(False)
    bar.setUsesScrollButtons(True)
    bar.setDrawBase(False)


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
