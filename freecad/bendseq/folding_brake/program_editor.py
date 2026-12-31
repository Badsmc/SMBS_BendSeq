"""Folding B-Code in the same native Program/Data page as CNC.

The common sequence is authoritative. Editable raw B-Code may change only a
valid folding snapshot bound to that exact geometry and committed sequence.
"""
from ..bcode import dumps, loads, to_json
from ..bcode.parser import LIMIT
from ..bcode.storage import migrate
from ..ui.localization import tr, stage_label
from ..ui.program_tabs import button
from ..ui.pressbrake_theme import style_action
from .program import generate, bound
from .storage import import_file


def build(page,mode,C,G,W):
    panel=mode.panel
    layout=W.QVBoxLayout(page.editor)
    bar=W.QHBoxLayout();layout.addLayout(bar)
    actions=W.QHBoxLayout();layout.addLayout(actions)
    stack=W.QStackedWidget();layout.addWidget(stack,1)
    data=W.QSplitter(C.Qt.Horizontal);stack.addWidget(data)
    operations=W.QListWidget();operations.setObjectName("BCode_operations")
    data.addWidget(operations)
    details=W.QWidget();form=W.QFormLayout(details)
    from ..ui.preference_layout import row
    values={}
    for key in ("bend","folding_bend_length","bend_angle","punch","segments","folding_segment_start",
                "folding_part_x","folding_clamped_side"):
        label=W.QLabel();label.setWordWrap(True);label.setTextFormat(C.Qt.PlainText)
        row(W,form,key,label);values[key]=label
    edit=style_action(W.QPushButton(tr("edit")+" · "+tr("tool_stations")))
    form.addRow(edit)
    data.addWidget(details);data.setStretchFactor(1,1);data.setSizes([205,790])
    raw=W.QPlainTextEdit();raw.setObjectName("BCode_folding_raw")
    raw.setLineWrapMode(W.QPlainTextEdit.NoWrap)
    raw.setFont(G.QFontDatabase.systemFont(G.QFontDatabase.FixedFont))
    stack.addWidget(raw)
    baseline=None
    program=None

    def live():
        mode.sync_steps()
        return generate(mode.session,mode.name,mode.profile,mode.layouts,virtual=mode.virtual,pending=mode.pending)

    def state_text():
        page.status.setText(tr("draft_program" if page.dirty else "offline_program"))

    def selected(index):
        if program is None or not 0<=index<len(program.operations):return
        op=program.operations[index]
        row_data=mode.layouts.get(op.id) if not page.dirty else None
        tool=mode.tool_name(row_data.tool if row_data else mode.pending.get(op.id)) if not page.dirty else "-"
        info={"bend":op.id+" · "+stage_label(op.stage),"folding_bend_length":f"{op.setup['bend_length_mm']:.2f} mm",
              "bend_angle":f"{op.angle:+g}°","punch":tool,"segments":"-","folding_segment_start":"-",
              "folding_part_x":"-","folding_clamped_side":"-"}
        if row_data:
            info.update(segments=" + ".join(f"{n:g}" for n in row_data.lengths_mm),
                        folding_segment_start=f"{row_data.start_x_mm:.3f} mm",
                        folding_part_x=f"{row_data.part_x_mm:.3f} mm",
                        folding_clamped_side=tr("folding_opposite" if row_data.opposite else "folding_normal"))
        for key,label in values.items():label.setText(info[key])
        edit.setEnabled(not page.dirty)

    def display(value,*,draft=False):
        nonlocal program
        program=value
        old=raw.blockSignals(True)
        raw.setPlainText(dumps(value))
        raw.blockSignals(old)
        old=operations.blockSignals(True)
        operations.clear()
        for i,op in enumerate(value.operations):
            operations.addItem(f"{i+1:02}   {op.id}   {op.angle:+g}°")
        operations.setCurrentRow(min(mode.index,len(value.operations)-1))
        operations.blockSignals(old)
        page.dirty=draft
        selected(operations.currentRow());state_text()

    def refresh():
        nonlocal baseline
        baseline=live()
        display(baseline)

    def dirty():
        page.dirty=True
        edit.setEnabled(False);state_text()

    def collect():
        value=migrate(loads(raw.toPlainText()),mode.session)
        bound(mode.session,value)
        return value

    def discard():
        return not page.dirty or W.QMessageBox.question(page,"B-Code",tr("program_replace"),
               W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)==W.QMessageBox.Yes

    def toggle():
        if stack.currentWidget() is raw:
            # Raw edits are not silently dropped or applied when switching views.
            if page.dirty:
                collect()
                return
            stack.setCurrentWidget(data);switch.setText("B-Code")
        else:
            stack.setCurrentWidget(raw);switch.setText(tr("program_data"))
        switch.setAccessibleName(switch.text());switch.setToolTip(switch.text())

    def read():
        path=W.QFileDialog.getOpenFileName(page,"B-Code","","B-Code (*.bcode *.json)")[0]
        if path and discard():
            value=import_file(path,mode.session)
            display(value,draft=True)
            stack.setCurrentWidget(raw);switch.setText(tr("program_data"))

    def save(ext):
        value=collect() if page.dirty else live()
        path=W.QFileDialog.getSaveFileName(page,tr("save"),"BendSeq."+ext,"B-Code (*."+ext+")")[0]
        if not path:return
        payload=(to_json if ext=="json" else dumps)(value).encode("utf-8")
        if len(payload)>LIMIT:raise ValueError(tr("bcode_program_limit"))
        dest=C.QSaveFile(path)
        if not dest.open(C.QIODevice.WriteOnly) or dest.write(payload)!=len(payload) or not dest.commit():
            raise OSError(dest.errorString())
        page.status.setText(tr("saved")+" · "+path)

    def commit(save_part=False):
        if page.dirty:
            if baseline!=live():raise ValueError(tr("stock_or_clamps_changed_calculate_the_layout_again"))
            value=collect()
            from ..commands.collision_identity import verify_source
            verify_source(panel)
            # Users must not silently overwrite a protected or incompatible
            # source snapshot. Restore only after validated B-Code is bound.
            if mode.protected_snapshot:raise ValueError(tr("folding_preserved"))
            if value!=baseline:
                reports,rejected,dirty_state=dict(mode.reports),dict(mode.rejected),mode.dirty
                try:
                    mode.restore(value);mode.invalidate();mode.select(mode.index)
                    if not mode.save(quiet=True):raise ValueError(tr("folding_preserved"))
                except (ValueError,RuntimeError,OSError,TypeError):
                    mode.restore(baseline)
                    mode.reports,mode.rejected,mode.dirty=reports,rejected,dirty_state
                    mode.select(mode.index)
                    raise
            elif save_part and not mode.save():return
        elif save_part and not mode.save():return
        refresh()
        if save_part:page.status.setText(tr("folding_saved"))

    def play():
        if page.dirty:commit()
        panel.play_all()

    def station():
        if page.dirty:return
        index=operations.currentRow()
        if 0<=index<len(mode.steps):
            mode.edit_layout(mode.steps[index].operation_id,parent=page)
            refresh()

    page.refresh=refresh
    operations.currentRowChanged.connect(selected)
    raw.textChanged.connect(dirty)
    edit.clicked.connect(lambda:page.guard(station))
    switch=button(W,bar,"B-Code",lambda:page.guard(toggle),"btn_program.svg")
    switch.setObjectName("BCode_switch")
    bar.addStretch()
    button(W,bar,tr("refresh"),lambda:page.guard(lambda:discard() and refresh()),"btn_catalog_refresh.svg")
    files=style_action(W.QPushButton(tr("file")));menu=W.QMenu(files);files.setMenu(menu)
    for title,fn in ((tr("import"),read),(tr("save")+" .bcode",lambda:save("bcode")),
                     (tr("save")+" .json",lambda:save("json"))):
        menu.addAction(title).triggered.connect(lambda _checked=False,call=fn:page.guard(call))
    bar.addWidget(files)
    actions.addStretch()
    button(W,actions,"▶ B-Code",lambda:page.guard(play),"control_play.svg")
    button(W,actions,tr("apply"),lambda:page.guard(commit),"btn_apply.svg",primary=True)
    button(W,actions,tr("save_to_fcstd"),lambda:page.guard(lambda:commit(True)),"btn_save_fcstd.svg")
