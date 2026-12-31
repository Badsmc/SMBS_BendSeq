"""Lazy pages share a single live session with the detached program window."""
from ..commands.machine_backend import backend
from .localization import bcode_error_text, tr
from ..icon_theme import action_icon, set_action_icon
from .pressbrake_theme import style_action, layout_spacing, style_surface


def button(W, layout, title, action, icon, *, primary=False):
    widget = style_action(W.QPushButton(title), primary=primary, compact=not bool(title))
    set_action_icon(widget, icon)
    widget.clicked.connect(lambda *_:action())
    layout.addWidget(widget)
    return widget


def install_pages(panel, tabs, C, G, W):
    class Page(W.QWidget):
        def __init__(self, key):
            super().__init__()
            self.kind = key
            self.setObjectName("BendSeq_"+key)
            self.body = layout_spacing(W.QVBoxLayout(self), margin=0)
            self.status = W.QLabel()
            self.status.setWordWrap(True)
            self.status.setTextFormat(C.Qt.PlainText)
            self.body.addWidget(self.status)
            self.editor, self.session, self.dirty = None, None, False
            self.machine = None
            self.tab_icon = action_icon("btn_program.svg" if key == "B-Code" else "btn_station_layout.svg")
            title = tr(key) if key != "B-Code" else tr("program_data")+" · B-Code"
            tabs.addTab(self, self.tab_icon, title)
            tabs.currentChanged.connect(self.enter)

        def reset_session(self):
            self.session = None
            self.machine = None
            self.refresh = None
            self.revision = None
            self.dirty = False
            if self.editor:
                self.editor.hide()
                self.editor.deleteLater()
                self.editor = None

        def guard(self, task):
            try:
                if (panel.session is None or self.session is not panel.session
                        or self.machine is not backend(panel).mode):
                    raise ValueError(tr("load_a_sheetmetal_unfold_first"))
                if panel._task_progress_busy or panel.playing or panel._manual_selection_enabled:
                    raise ValueError(tr("finish_edit"))
                self.status.clear()
                task()
            except Exception as exc:
                self.status.setText("⚠ "+bcode_error_text(exc)[:700])

        def enter(self,*_):
            if tabs.currentWidget() is not self:
                return
            machine=backend(panel).mode
            if self.session is not panel.session or self.machine is not machine:
                self.reset_session()
                self.session = panel.session
                self.machine = machine
            self.guard(self.show_page)

        def show_page(self):
            if self.editor is None:
                self.editor = W.QWidget(self)
                self.body.insertWidget(0,self.editor,1)
                if self.machine is not None:
                    if self.kind=="B-Code":
                        from ..folding_brake.program_editor import build
                        build(self,self.machine,C,G,W)
                    else:
                        from ..folding_brake.stations import station_page
                        layout=W.QVBoxLayout(self.editor)
                        layout.setContentsMargins(0,0,0,0)
                        station=station_page(self.machine,self.editor,owner=self)
                        layout.addWidget(station)
                        self.refresh=station.refresh
                elif self.kind == "B-Code":
                    from .program_editor import build
                    build(self,panel,C,G,W)
                else:
                    from .station_editor import build
                    build(self,panel,C,G,W)
                style_surface(W, self.editor)
            if not self.dirty:
                self.refresh()
            else:
                self.status.setText(tr("draft_program"))

    return Page("tool_stations"), Page("B-Code")
