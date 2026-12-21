"""Lazy pages share the existing MDI window and its single live session."""
from pathlib import Path
from .localization import tr


def button(W, layout, title, action):
    widget = W.QPushButton(title)
    widget.clicked.connect(lambda *_:action())
    layout.addWidget(widget)
    return widget


def install_pages(panel, tabs, C, G, W):
    class Page(W.QWidget):
        def __init__(self, key):
            super().__init__()
            self.kind = key
            self.setObjectName("BendSeq_"+key)
            self.body = W.QVBoxLayout(self)
            self.status = W.QLabel()
            self.status.setWordWrap(True)
            self.status.setTextFormat(C.Qt.PlainText)
            self.body.addWidget(self.status)
            self.editor, self.session, self.dirty = None, None, False
            tabs.addTab(self,tr(key) if key != "B-Code" else key)
            tabs.currentChanged.connect(self.enter)

        def reset_session(self):
            self.session = None
            self.refresh = None
            self.revision = None
            self.dirty = False
            if self.editor:
                self.editor.hide()
                self.editor.deleteLater()
                self.editor = None

        def guard(self, task):
            try:
                if panel.session is None or self.session is not panel.session:
                    raise ValueError(tr("load_a_sheetmetal_unfold_first"))
                if panel._task_progress_busy or panel.playing or panel._manual_selection_enabled:
                    raise ValueError(tr("finish_edit"))
                self.status.clear()
                task()
            except Exception as exc:
                self.status.setText("⚠ "+str(exc)[:700])

        def enter(self,*_):
            if tabs.currentWidget() is not self:
                return
            if self.session is not panel.session:
                self.reset_session()
                self.session = panel.session
            self.guard(self.show_page)

        def show_page(self):
            if self.editor is None:
                self.editor = W.QWidget(self)
                self.body.insertWidget(0,self.editor,1)
                if self.kind == "B-Code":
                    code_editor(self,panel,W,G)
                else:
                    from .station_editor import build
                    build(self,panel,C,G,W)
            if not self.dirty:
                self.refresh()
            else:
                self.status.setText(tr("draft_program"))

    return Page("tool_stations"), Page("B-Code")


def code_editor(page,panel,W,G):
    from ..bcode import dumps, loads, to_json
    from ..bcode.generator import generate
    from ..bcode.interpreter import apply
    from ..bcode.parser import LIMIT
    layout = W.QVBoxLayout(page.editor)
    bar = W.QHBoxLayout()
    layout.addLayout(bar)
    text = W.QPlainTextEdit()
    text.setLineWrapMode(W.QPlainTextEdit.NoWrap)
    text.setFont(G.QFontDatabase.systemFont(G.QFontDatabase.FixedFont))
    layout.addWidget(text)
    text.textChanged.connect(lambda:setattr(page,"dirty",True))

    def revision():
        return (tuple(panel.session.controller.operation_steps),
                tuple(sorted((op,id(row)) for op,row in panel._operation_tools().items())),
                tuple(sorted(panel._effective_operation_orientation_map().items())),
                panel.backgauge_model, getattr(panel,"_program_meta",{}))

    def refresh():
        text.setPlainText(dumps(generate(panel)))
        page.revision = revision()
        page.dirty = False
        page.status.setText(tr("offline_program"))

    def read():
        path = W.QFileDialog.getOpenFileName(page,"B-Code","","B-Code (*.bcode *.json *.txt)")[0]
        if path:
            with Path(path).open("rb") as stream:
                text.setPlainText(dumps(loads(stream.read(LIMIT+1))))
            page.revision = revision()
            page.status.setText(tr("draft_program"))

    def save(ext):
        program = loads(text.toPlainText())
        path = W.QFileDialog.getSaveFileName(page,"B-Code","BendSeq."+ext,"B-Code (*."+ext+")")[0]
        if path:
            if not path.lower().endswith("."+ext):
                path += "."+ext
            Path(path).write_text((to_json if ext=="json" else dumps)(program), encoding="utf-8")
            page.status.setText(path)

    def commit():
        if getattr(page,"revision",None) != revision():
            raise ValueError(tr("stock_or_clamps_changed_calculate_the_layout_again"))
        apply(panel,loads(text.toPlainText()))
        refresh()
        page.status.setText(tr("run_mesh_again_for_the_current_part_and_tooling"))

    page.refresh = refresh
    for label, fn in ((tr("refresh"),refresh),(tr("import"),read),("↓ .bcode",lambda:save("bcode")),
                      ("↓ .json",lambda:save("json")),(tr("apply"),commit)):
        button(W,bar,label,lambda f=fn:page.guard(f))
