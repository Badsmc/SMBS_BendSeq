"""A modeless top-level window borrowing the live views and sequence controls."""
from ..commands.machine_backend import backend
from .localization import tr
from ..icon_theme import action_icon, set_action_icon


def draft_notice(panel):
    """Report uncommitted changes without opening, closing or selecting a tab."""
    pages = getattr(panel, "_program_pages", ())
    if isinstance(pages, (tuple, list)) and any(
            page.session is panel.session and page.dirty for page in pages):
        return "⚠ B-Code · " + tr("draft_program")
    return ""


def review_draft(panel):
    """Ask before export or automatic selection uses committed data."""
    notice = draft_notice(panel)
    if not notice:
        return False
    from ..commands.workspace_runtime import _qt
    _, _, widgets = _qt()
    box = widgets.QMessageBox
    return box.question(panel, tr("bend_program"),
                        notice + "\n" + tr("applied_layout") + "?",
                        box.Yes | box.No, box.No) != box.Yes


def confirm_discard_draft(panel):
    """Only leaving the part/workspace discards an unapplied draft."""
    notice = draft_notice(panel)
    if not notice:
        return True
    from ..commands.workspace_runtime import _qt
    _, _, widgets = _qt()
    box = widgets.QMessageBox
    return box.question(panel, tr("bend_program"), notice + "\n" + tr("program_discard_draft"),
                        box.Yes | box.No, box.No) == box.Yes


def prepare_workspace_close(panel):
    """Check user drafts and recovery before tearing down the native views."""
    return confirm_discard_draft(panel) and panel._autosave_plan() is not False


def hide_editors(panel):
    tabs = panel._viewer_tabs
    for page in panel._program_pages:
        index = tabs.indexOf(page)
        if index >= 0:
            page.tab_title = tabs.tabText(index)
            tabs.removeTab(index)


def open_program(panel, C, G, W):
    host = getattr(panel, "_program_window", None)
    if host is None:
        host = _make_window(panel, C, W)
        panel._program_window = host
    if not host.isVisible():
        host.attach()
    host.setWindowState(host.windowState() & ~C.Qt.WindowMinimized)
    host.raise_()
    host.activateWindow()


def _make_window(panel, C, W):
    tabs, strip, root = panel._viewer_tabs, panel._sequence_strip, panel._program_root
    index = root.indexOf(strip)
    reopen = W.QPushButton(tr("bend_program")+" ↗", panel)
    from .pressbrake_theme import style_action
    style_action(reopen)
    set_action_icon(reopen, "btn_program.svg")
    root.insertWidget(index, reopen)
    reopen.hide()

    class ProgramWindow(W.QWidget):
        def __init__(self):
            super().__init__(panel, C.Qt.Window)
            self.setObjectName("BendSeq_ProgramWindow")
            self.setAutoFillBackground(True)
            self.setWindowIcon(action_icon("btn_program.svg"))
            from .pressbrake_theme import layout_spacing, theme_surface
            self.body = layout_spacing(W.QVBoxLayout(self))
            theme_surface(self)
            self.resize(1140,740)

        def attach(self):
            self.setWindowTitle(tr("bend_program")+" · "+panel.session.part_label)
            self.body.addWidget(strip)
            self.body.addWidget(tabs,1)
            mode = backend(panel).mode
            self.station = None
            self.preview_index = -1
            if mode is not None:
                from ..folding_brake.stations import station_page
                mode.pause(render=False)
                self.preview_index = tabs.indexOf(panel._preview_3d)
                if self.preview_index >= 0:
                    tabs.removeTab(self.preview_index)
                self.station = station_page(mode, tabs)
                tabs.addTab(self.station, action_icon("btn_station_layout.svg"), tr("tool_stations"))
            for page in (() if mode is not None else panel._program_pages):
                if tabs.indexOf(page) < 0:
                    tabs.addTab(page, page.tab_icon, page.tab_title)
            target = getattr(self,"previous",None)
            tabs.setCurrentWidget(target if target is not None and tabs.indexOf(target)>=0 and target.session is panel.session
                                  else panel._flat_view)
            strip.setVisible(tabs.currentWidget() is panel._flat_view)
            tabs.show()
            reopen.show()
            screen = self.screen() if hasattr(self,"screen") else W.QApplication.primaryScreen()
            if screen:
                bounds = screen.availableGeometry()
                self.resize(min(self.width(),bounds.width()),min(self.height(),bounds.height()-48))
            self.show()

        def closeEvent(self, event):
            # Return the original widgets, including any unsaved drafts, to the
            # workspace. No second controller, document observer or timer.
            if tabs.parentWidget() is self:
                selected = tabs.currentWidget()
                self.previous = selected if selected in panel._program_pages else None
                if self.previous is not None:
                    tabs.setCurrentWidget(panel._flat_view)
                if self.station is not None:
                    tabs.setCurrentWidget(panel._flat_view)
                    tabs.removeTab(tabs.indexOf(self.station))
                    self.station.deleteLater()
                    self.station = None
                    if self.preview_index >= 0:
                        tabs.insertTab(self.preview_index, panel._preview_3d,
                                       action_icon("btn_coin3d_tab.svg"), "Coin3D")
                hide_editors(panel)
                root.insertWidget(index,strip)
                root.insertWidget(index+1,tabs,1)
                reopen.hide()
                tabs.show()
                strip.setVisible(tabs.currentWidget() is panel._flat_view)
            event.accept()

    window = ProgramWindow()
    reopen.clicked.connect(lambda *_: open_program(panel,C,None,W))
    return window
