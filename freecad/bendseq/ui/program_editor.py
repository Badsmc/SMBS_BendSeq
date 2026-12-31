"""One draft shared by the operation form, code view and file exports."""
from pathlib import Path

from ..bcode import dumps, loads, to_json
from ..bcode.editing import invalidate, move, update
from ..bcode.workspace import current as generate
from ..bcode.interpreter import apply
from ..bcode.parser import LIMIT
from .localization import bcode_error_text, stage_label, tr
from .program_fields import Fields
from .program_tabs import button


def build(page, panel, C, G, W):
    layout = W.QVBoxLayout(page.editor)
    bar = W.QHBoxLayout()
    layout.addLayout(bar)
    actions = W.QHBoxLayout()
    layout.addLayout(actions)
    portable = W.QCheckBox(tr("embed_portable_tools"))
    portable.setObjectName("BCode_embed_portable_tools")
    portable.setToolTip(tr("embed_portable_tools_hint"))
    layout.addWidget(portable)

    def toggle_portable(enabled):
        if not enabled and getattr(panel, "_portable_assets", None) is not None:
            box = W.QMessageBox
            if box.question(page, tr("embed_portable_tools"), tr("portable_tools_remove_warning"),
                            box.Yes | box.No, box.No) != box.Yes:
                portable.blockSignals(True)
                portable.setChecked(True)
                portable.blockSignals(False)
                return
        panel._embed_portable_tools = bool(enabled)

    portable.toggled.connect(toggle_portable)
    stack = W.QStackedWidget()
    layout.addWidget(stack,1)
    form = W.QSplitter(C.Qt.Horizontal)
    stack.addWidget(form)
    left = W.QWidget()
    sidebar = W.QVBoxLayout(left)
    sidebar.setContentsMargins(0,0,0,0)
    rows = W.QListWidget()
    rows.setObjectName("BCode_operations")
    sidebar.addWidget(rows)
    arrows = W.QHBoxLayout()
    sidebar.addLayout(arrows)
    form.addWidget(left)
    raw = W.QPlainTextEdit()
    raw.setLineWrapMode(W.QPlainTextEdit.NoWrap)
    raw.setFont(G.QFontDatabase.systemFont(G.QFontDatabase.FixedFont))
    stack.addWidget(raw)
    program, index, layouts, catalog = None, 0, {}, {}

    def dirty():
        page.dirty = True
        page.status.setText(tr("draft_program"))

    fields = Fields(W, dirty)
    form.addWidget(fields.widget)
    form.setStretchFactor(1,1)
    form.setSizes([205,790])
    raw.textChanged.connect(dirty)

    def revision():
        from ..bcode.workspace import revision as version
        return version(panel)

    def title(i):
        op = program.operations[i]
        suffix = " · "+op.station if op.station else ""
        return f"{i+1:02}   {op.id}   {op.angle:+g}°"+suffix

    def show_rows(target):
        nonlocal index
        index = min(max(0,target),len(program.operations)-1)
        rows.blockSignals(True)
        try:
            rows.clear()
            for i,op in enumerate(program.operations):
                rows.addItem(title(i))
                rows.item(i).setToolTip(f"{stage_label(op.stage)} · {op.punch} / {op.die}")
            rows.setCurrentRow(index)
        finally:
            rows.blockSignals(False)
        fields.load(program,program.operations[index],layouts,catalog)

    def display(value, target, imported=False):
        nonlocal program, layouts, catalog
        program = value
        layouts = {s.name:s for s in value.stations}
        catalog = {key:set() for key in ("punch","die")}
        for tool in panel.tool_library.list_tools():
            key = tool.kind.value.lower()
            if key in catalog:
                catalog[key].add(tool.tool_id)
        for layout in layouts.values():
            for piece in layout.pieces:
                catalog[piece.kind].add(piece.tool)
        raw.setPlainText(dumps(program))
        show_rows(target)
        save_part_button.setEnabled(bool(getattr(panel,"_smbs_allow_auto_embed",False)))
        portable.blockSignals(True)
        portable.setChecked(bool(getattr(panel, "_embed_portable_tools", False)))
        portable.setEnabled(save_part_button.isEnabled())
        portable.blockSignals(False)
        from ..bcode.workspace import evidence
        page.evidence = evidence(panel)
        page.revision = revision()
        page.dirty = imported
        page.status.setText(tr("draft_program" if imported else "offline_program"))

    def refresh():
        display(generate(panel),panel.session.controller.active_index)

    def collect():
        nonlocal program, layouts
        if stack.currentWidget() is raw:
            value = loads(raw.toPlainText(), session=panel.session)
            if value != program:
                program = invalidate(value)
                layouts = {s.name:s for s in program.stations}
        else:
            program = update(program,index,*fields.values())
            rows.item(index).setText(title(index))
        return program

    def select(target):
        nonlocal index
        if target < 0 or target == index:
            return
        try:
            collect()
        except Exception as exc:
            rows.blockSignals(True)
            rows.setCurrentRow(index)
            rows.blockSignals(False)
            page.status.setText("⚠ "+bcode_error_text(exc)[:700])
            return
        index = target
        fields.load(program,program.operations[index],layouts,catalog)
        if page.dirty:
            page.status.setText(tr("draft_program"))

    def reorder(delta):
        nonlocal program
        program = move(collect(),index,delta)
        show_rows(index+delta)
        dirty()

    def toggle():
        collect()
        if stack.currentWidget() is raw:
            show_rows(index)
            stack.setCurrentWidget(form)
            switch.setText("B-Code")
        else:
            raw.blockSignals(True)
            raw.setPlainText(dumps(program))
            raw.blockSignals(False)
            block = raw.document().findBlockByNumber(
                [i for i,line in enumerate(raw.toPlainText().splitlines()) if line.startswith("BEND ")][index])
            raw.setTextCursor(G.QTextCursor(block))
            stack.setCurrentWidget(raw)
            raw.centerCursor()
            switch.setText(tr("program_data"))
        switch.setAccessibleName(switch.text())
        switch.setToolTip(switch.text())
        page.status.setText(tr("draft_program" if page.dirty else "offline_program"))

    def discard():
        return not page.dirty or W.QMessageBox.question(
            page,"B-Code",tr("program_replace"),W.QMessageBox.Yes | W.QMessageBox.No,
            W.QMessageBox.No) == W.QMessageBox.Yes

    def read():
        from ..paths import user_data
        folder = user_data() / "programs"
        path = W.QFileDialog.getOpenFileName(page,"B-Code",str(folder) if folder.is_dir() else "",
                                             "B-Code (*.bcode *.json *.txt)")[0]
        if path and discard():
            with Path(path).open("rb") as stream:
                display(loads(stream.read(LIMIT+1), session=panel.session),0,True)

    def verified_live_program():
        from ..bcode.workspace import bindings
        from ..bcode.tool_references import verify_live
        program, tools = bindings(panel, verify_proof=True)
        verify_live(program, tools, panel.tooling_setup)
        return program

    def save(ext):
        value = collect() if page.dirty else verified_live_program()
        chooser = W.QFileDialog(page,tr("save"))
        chooser.setAcceptMode(W.QFileDialog.AcceptSave)
        chooser.setNameFilter("B-Code (*."+ext+")")
        chooser.setDefaultSuffix(ext)
        chooser.selectFile("BendSeq."+ext)
        try:
            if not (getattr(chooser,"exec",None) or chooser.exec_)():
                return
            path = chooser.selectedFiles()[0]
        finally:
            chooser.deleteLater()
        data = (to_json if ext=="json" else dumps)(value).encode("utf-8")
        dest = C.QSaveFile(path)
        if not dest.open(C.QIODevice.WriteOnly) or dest.write(data)!=len(data) or not dest.commit():
            raise OSError(dest.errorString())
        page.status.setText(tr("saved")+" · "+path)

    def commit(save_part=False):
        # A clean form saves the live panel, never its older display copy.
        if (page.revision[0] != id(panel.session.controller) or
                ((page.dirty or not save_part) and page.revision != revision())):
            raise ValueError(tr("stock_or_clamps_changed_calculate_the_layout_again"))
        if save_part:
            panel._bound_smbs_document()
            if not getattr(panel,"_smbs_allow_auto_embed",False):
                raise ValueError(tr("smbs_json_was_not_embedded_in_the_fcstd",
                                    error=getattr(panel,"_smbs_auto_embed_error","FCStd")))
            if not page.dirty:
                verified_live_program()
                page.status.setText("✓ "+panel._persist_manual_check_to_fcstd())
                return
        value = collect()
        for op in value.operations:
            if (op.stage != "PREBEND" and op.bend in panel.session.fold_state.bends
                    and abs(op.angle-panel.session.controller.target_for(op.bend))>1e-6):
                raise ValueError(op.id+" · "+tr("program_final"))
        apply(panel,value)
        if 0 < index < len(value.operations) and hasattr(panel,"operations"):
            from .station_assignment import preview_target
            preview_target(panel,{value.operations[index].id})
        current = generate(panel)
        display(current,index)
        from ..bcode.checkpoint import checkpoint
        checkpoint(panel,current)
        message = tr("run_mesh_again_for_the_current_part_and_tooling")
        if save_part:
            message = panel._persist_manual_check_to_fcstd()+" · "+message
        page.status.setText("✓ "+message)

    def play_program():
        if page.dirty:
            commit()
        else:
            # Play binds a fresh snapshot. Keep valid Mesh results on a clean page.
            refresh()
        panel.play_all()

    page.refresh = refresh
    rows.currentRowChanged.connect(select)
    for key, delta in (("move_up", -1), ("move_down", 1)):
        arrow = button(W, arrows, "", lambda d=delta:page.guard(lambda:reorder(d)), f"btn_{key}.svg")
        arrow.setToolTip(tr(key))
        arrow.setAccessibleName(tr(key))
    switch = button(W, bar, "B-Code", lambda:page.guard(toggle), "btn_program.svg")
    switch.setObjectName("BCode_switch")
    bar.addStretch()
    button(W, bar, tr("refresh"), lambda:page.guard(lambda:discard() and refresh()),
           "btn_catalog_refresh.svg")
    from .pressbrake_theme import style_action
    file_button = style_action(W.QPushButton(tr("file")))
    file_menu = W.QMenu(file_button)
    file_button.setMenu(file_menu)
    for label, fn in ((tr("import"), read), (tr("save")+" .bcode", lambda:save("bcode")),
                      (tr("save")+" .json", lambda:save("json"))):
        item = file_menu.addAction(label)
        item.triggered.connect(lambda _checked=False, f=fn:page.guard(f))
    bar.addWidget(file_button)
    actions.addStretch()
    button(W, actions, "▶ B-Code", lambda:page.guard(play_program), "control_play.svg")
    button(W, actions, tr("apply"), lambda:page.guard(commit), "btn_apply.svg", primary=True)
    save_part_button = button(W, actions, tr("save_to_fcstd"), lambda:page.guard(lambda:commit(True)),
                              "btn_save_fcstd.svg")
    shortcut = getattr(G,"QShortcut",None) or W.QShortcut
    quick_save = shortcut(G.QKeySequence(G.QKeySequence.Save),page.editor)
    quick_save.setContext(C.Qt.WidgetWithChildrenShortcut)
    quick_save.activated.connect(lambda:page.guard(
        lambda:commit(True) if save_part_button.isEnabled() else save("bcode")))
