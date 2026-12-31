"""Common CNC-style tool library layout; adapters supply tabs and actions."""
from .localization import tr
from .pressbrake_theme import (OUTER_MARGIN, SECTION_PADDING, SECTION_GAP,
                              style_action, style_card, style_tabs, heading)


def size_library(dialog, W):
    screen=W.QApplication.primaryScreen()
    available=screen.availableGeometry() if screen else None
    dialog.resize(min(880,available.width()-32) if available else 880,
                  min(560,available.height()-64) if available else 560)


def build_library_shell(dialog, C, W, tabs, actions):
    """One split list/inspector and action grid, independent of tool types."""
    layout=W.QVBoxLayout(dialog)
    layout.setContentsMargins(OUTER_MARGIN,OUTER_MARGIN,OUTER_MARGIN,OUTER_MARGIN)
    layout.setSpacing(SECTION_GAP)
    dialog.tabs=tabs
    style_tabs(tabs)
    dialog.info_group=style_card(W.QFrame())
    info=W.QVBoxLayout(dialog.info_group)
    info.setContentsMargins(SECTION_PADDING,SECTION_PADDING,SECTION_PADDING,SECTION_PADDING)
    info.setSpacing(SECTION_GAP)
    title=heading(W.QLabel(tr("tool_details")))
    title.setObjectName("SMBS_SectionTitle")
    title.setAlignment(C.Qt.AlignLeft)
    info.addWidget(title)
    dialog.lbl_selected_id=W.QLabel(tr("selected_none"))
    dialog.lbl_selected_meta=W.QLabel(tr("metadata"))
    for label in (dialog.lbl_selected_id,dialog.lbl_selected_meta):
        label.setWordWrap(True)
        label.setTextFormat(C.Qt.PlainText)
        info.addWidget(label)
    dialog.tool_picture=W.QLabel()
    dialog.tool_picture.setAlignment(C.Qt.AlignCenter)
    dialog.tool_picture.setMinimumSize(140,105)
    dialog.tool_picture.setMaximumSize(220,145)
    info.addWidget(dialog.tool_picture)
    info.addStretch(1)
    content=W.QSplitter(C.Qt.Horizontal)
    content.setObjectName("SMBS_ToolLibrarySplitter")
    content.setChildrenCollapsible(False)
    content.addWidget(tabs)
    content.addWidget(dialog.info_group)
    content.setStretchFactor(0,3)
    content.setStretchFactor(1,2)
    dialog._tooling_splitter=content
    layout.addWidget(content,1)
    dialog.tool_actions=W.QWidget()
    grid=W.QGridLayout(dialog.tool_actions)
    grid.setContentsMargins(0,0,0,0)
    grid.setSpacing(SECTION_GAP)
    for i,button in enumerate(actions):
        grid.addWidget(style_action(button),i//2,i%2)
    layout.addWidget(dialog.tool_actions)
    dialog.status_label=W.QLabel(tr("status_ready"))
    dialog.status_label.setObjectName("SMBS_SectionCaption")
    dialog.status_label.setWordWrap(True)
    layout.addWidget(dialog.status_label)
    return layout


def resize_library_splitter(dialog,C,width):
    splitter=getattr(dialog,"_tooling_splitter",None)
    if splitter is None:return
    threshold=max(560,dialog.fontMetrics().height()*32)
    orientation=C.Qt.Vertical if width<threshold else C.Qt.Horizontal
    if splitter.orientation()!=orientation:
        splitter.setOrientation(orientation)
        splitter.setStretchFactor(0,3)
        splitter.setStretchFactor(1,2)
