"""Front editor. Changes remain a draft until the whole selection validates."""
from dataclasses import replace
from math import dist

from .localization import tr
from .program_tabs import button
from .station_view import create_view
from .punch_mount import selector, apply_mount, connected


def build(page, panel, C, G, W, *, operation=None, seed=None):
    from ..bcode.stations import Station, machine, stock
    from ..bcode.placement import centered, punch_origin
    from .station_assignment import assign, selected_steps, preview_target
    root = W.QVBoxLayout(page.editor)
    header, controls, footer = (W.QHBoxLayout() for _ in range(3))
    root.addLayout(header)
    middle = W.QHBoxLayout()
    root.addLayout(middle,1)
    root.addLayout(controls)
    root.addLayout(footer)
    targets = W.QListWidget()
    targets.setMaximumWidth(195)
    targets.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
    targets.setToolTip(tr("multi_assign"))
    names, catalog = W.QComboBox(), W.QComboBox()
    name = W.QLineEdit()
    name.setMaximumWidth(145)
    reverse = selector(W)
    reverse.setObjectName("StationPunchAngle")
    for combo in (names,catalog):
        combo.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(8)
    def spin():
        field = W.QDoubleSpinBox()
        field.setRange(-100000.,100000.)
        field.setDecimals(3)
        field.setKeyboardTracking(False)
        field.setSuffix(" mm")
        return field
    origin, position = spin(), spin()

    automatic = fixed_origin = False

    def manual_move(item):
        nonlocal automatic
        if item.piece:
            automatic = False
            if item.kind == "punch" and not fixed_origin:
                x = punch_origin(view.layout_data(name.text()))
                if x is not None:
                    show_origin(x)
        changed()
        from ..bcode.stations import _supports
        draft = view.layout_data(name.text())
        if draft.row("punch"):
            try:
                _supports(draft, view.config, view.width_mm)
            except ValueError as exc:
                page.status.setText("⚠ " + str(exc))

    def show_origin(x):
        origin.blockSignals(True)
        origin.setValue(x)
        origin.blockSignals(False)
        view.mark(x)

    def set_origin(x):
        nonlocal fixed_origin
        fixed_origin = True
        view.mark(x)
        changed()

    def changed(*_):
        page.dirty = True
        page.status.setText(tr("draft_program"))

    def selected(item):
        punch = item is not None and item.kind == "punch"
        reverse.blockSignals(True)
        reverse.setEnabled(punch)
        mounts = {b.piece.reverse for b in connected(view.blocks,item)} if punch else set()
        reverse.setCurrentIndex(int(mounts.pop()) if len(mounts)==1 else -1)
        reverse.blockSignals(False)
        position.setEnabled(item is not None)
        if item:
            position.blockSignals(True)
            lo, hi = item.travel()
            position.setRange(lo, hi)
            position.setToolTip(f"X ∈ [{lo:.3f}, {hi:.3f}] mm")
            position.setValue(item.x())
            position.blockSignals(False)

    view = create_view(C,G,W,selected,manual_move)
    middle.addWidget(view,1)
    middle.addWidget(targets)
    if operation is not None:
        targets.hide()
    selected(None)

    def move(value):
        item = view.current()
        if item:
            view.snap = False
            try:
                item.setX(value)
                selected(item)
            finally:
                view.snap = True

    def load():
        nonlocal automatic, fixed_origin
        automatic = names.currentData() is None
        fixed_origin = not automatic
        cfg, width = machine(panel)
        layout = names.currentData() or Station("S01",0.,tuple(cfg.centres_mm),())
        width = width or 2*max(abs(v) for v in cfg.centres_mm)+cfg.width_mm
        view.render_layout(layout,width,cfg)
        for block in view.blocks:
            if block.kind == "punch" and abs(block.x()-layout.origin) <= block.piece.length/2:
                block.setSelected(True)
                break
        name.setText(layout.name)
        origin.blockSignals(True)
        origin.setValue(layout.origin)
        origin.blockSignals(False)
        page.loaded_index = names.currentIndex()
        page.dirty = False
        page.status.clear()

    from ..bcode.workspace import revision

    def check_revision():
        if page.revision != revision(panel):
            raise ValueError(tr("stock_or_clamps_changed_calculate_the_layout_again"))

    def refresh():
        page.revision = revision(panel)
        steps = (operation,) if operation is not None else panel.session.controller.operation_steps
        setups = panel._operation_tools()
        names.clear()
        names.addItem("＋ "+tr("tool_layout"),None)
        targets.clear()
        profiles, available = stock(panel.tool_library)
        current = 0 if operation is not None else panel.session.controller.active_index
        for i,s in enumerate(steps):
            setup = setups.get(s.operation_id)
            station = getattr(setup,"station_layout",None)
            length = dist(*panel.session.fold_state.bends[s.bend_id].axis_xyz)
            label = f"{s.operation_id} · {length:.2f} mm"
            layout = station.layout if station and operation is None else None
            if operation is not None:
                from .operation_station import initial_layout
                layout = initial_layout(operation, seed, machine(panel)[0], available)
            if layout:
                label += " · "+layout.name
                names.addItem(label,layout)
                if i == current:
                    names.setCurrentIndex(names.count()-1)
            targets.addItem(label)
        targets.setCurrentRow(max(0,current))
        catalog.clear()
        for p,count in available.items():
            # Stock hands describe the negative/positive machine ends.
            side = "right" if p.side == "left" else "left"
            hand = f" · {tr(side)} {p.cut:g}" if p.side else ""
            if p.kind == "punch":
                p = replace(p, reverse=bool(getattr(profiles[p], "punch_reversed", False)))
            catalog.addItem(f"{tr(p.kind)} · {p.tool} · {p.length:g} mm{hand} × {count}",p)
        load()
        if not profiles:
            page.status.setText(tr("no_station_stock"))
        page.timeline = tuple(steps)

    def align():
        # Explicit re-centering is limited to one continuous tooling pair.
        nonlocal automatic, fixed_origin
        layout = view.layout_data(name.text())
        if punch_origin(layout) is None or not layout.row("die"):
            raise ValueError(tr("select_a_punch_and_die_first"))
        row = layout.row("die")
        if any(abs(a.span[1]-b.span[0]) > 1e-6 or a.tool != b.tool for a,b in zip(row,row[1:])):
            raise ValueError(tr("multi_assign"))
        automatic, fixed_origin = True, False
        arrange()

    def arrange():
        if automatic:
            cfg, width = machine(panel)
            layout = centered(view.layout_data(name.text()), cfg, width, fixed_origin=fixed_origin)
            # Replace only the draft pieces. Keep zoom, clamps and the insertion order.
            for item in view.blocks[:]:
                if item.piece:
                    view.blocks.remove(item)
                    view.scene().removeItem(item)
            for p in layout.pieces:
                view.block(p.kind,p.x,p.length,p)
            show_origin(layout.origin)
        changed()

    def add():
        p = catalog.currentData()
        if not p:
            raise ValueError(tr("no_station_stock"))
        row = [i for i in view.blocks if i.kind == p.kind]
        x = origin.value() if not row else max(i.x()+i.rect().width()/2 for i in row)+p.length/2
        if p.kind=="punch" and row:
            neighbour = max(row, key=lambda i:i.x()+i.rect().width()/2)
            if neighbour.piece.tool == p.tool:
                p = replace(p,reverse=neighbour.piece.reverse)
        view.scene().clearSelection()
        view.block(p.kind,x,p.length,p)
        arrange()
        view.blocks[-1].setSelected(True)

    def remove():
        item = view.current()
        if item and item.piece:
            view.blocks.remove(item)
            view.scene().removeItem(item)
            arrange()

    def unassign():
        check_revision()
        if operation is not None:
            panel._set_operation_setups({operation.operation_id: None})
            page.accept()
            return
        selected = [step.operation_id for step in selected_steps(panel, page.timeline, targets)]
        updates = {op:None for op in selected if getattr(panel._operation_overrides.get(op),"station_layout",None)}
        if updates:
            panel._set_operation_setups(updates)
            refresh()
            page.status.setText(tr("run_mesh_again_for_the_current_part_and_tooling"))

    def commit():
        check_revision()
        if names.currentIndex() != page.loaded_index:
            raise ValueError(tr("load")+" · "+names.currentText())
        selected = [operation] if operation is not None else selected_steps(panel, page.timeline, targets)
        layout = view.layout_data(name.text().strip())
        page.dirty = True
        try:
            updates = assign(panel, selected, layout)
        except ValueError as exc:
            if "CLAMPS" in str(exc) or " · X=" in str(exc):
                raise ValueError(f"{exc} → X₀ ↔ · "+tr("apply")) from exc
            raise
        steps = panel.session.controller.operation_steps
        shortage = max(max(s.station_layout.shortfall) for s in updates.values())
        page.dirty = False
        prefix = f"⚠ −{shortage:g} mm · "+tr("shortfall_warning")+" " if shortage>1e-6 else ""
        preview_target(panel, updates)
        if operation is not None:
            panel.status.setText("✓ "+tr("applied_layout")+" · "+operation.operation_id+" · "+prefix+
                                 tr("run_mesh_again_for_the_current_part_and_tooling"))
            page.accept()
            return
        refresh()
        for i in range(names.count()):
            if names.itemData(i) == layout:
                names.setCurrentIndex(i)
                load()
                break
        for index,step in enumerate(steps):
            targets.item(index).setSelected(step.operation_id in updates)
        page.status.setText("✓ "+tr("applied_layout")+" · "+layout.name+" · "+", ".join(updates)
                            +" · "+prefix+tr("run_mesh_again_for_the_current_part_and_tooling"))

    page.refresh = refresh
    def choose_layout(*_):
        if not page.dirty:
            page.guard(load)
        elif names.currentIndex() != page.loaded_index:
            page.status.setText(tr("draft_program")+" · "+tr("load")+" → "+names.currentText())

    names.activated.connect(choose_layout)
    header.addWidget(names,1)
    button(W,header,tr("load"),lambda:page.guard(load), "btn_restore_fcstd.svg")
    header.addWidget(name)
    header.addWidget(W.QLabel("X₀"))
    header.addWidget(origin)
    align_btn = button(W,header,"X₀ ↔",lambda:page.guard(align), "btn_virtual_clamps.svg")
    align_btn.setToolTip(tr("tool_layout")+" · X₀ ↔ "+tr("clamps"))
    button(W,header,tr("fit"),view.fit, "btn_fit_view.svg")
    controls.addWidget(catalog,1)
    controls.addWidget(reverse)
    reverse.currentIndexChanged.connect(lambda *_: apply_mount(view, reverse, changed))
    button(W,controls,tr("add"),lambda:page.guard(add), "btn_segment_add_row.svg")
    button(W,controls,tr("remove"),remove, "btn_segment_delete_row.svg")
    controls.addWidget(W.QLabel("X"))
    controls.addWidget(position)
    scope = operation.operation_id if operation is not None else tr("multi_assign")
    hint = W.QLabel(tr("program_front")+" · ← +X   −X →\n"+scope)
    hint.setWordWrap(True)
    footer.addWidget(hint,1)
    button(W,footer,tr("refresh"),lambda:page.guard(refresh), "btn_catalog_refresh.svg")
    reset = button(W,footer,tr("reset"),lambda:page.guard(unassign), "btn_clamp_reset.svg")
    if operation is not None:
        reset.setEnabled(operation.operation_id in panel._operation_overrides)
        button(W,footer,tr("cancel"),page.reject, "btn_dialog_cancel.svg")
    apply_button = button(W,footer,tr("apply"),lambda:page.guard(commit), "btn_layout_apply.svg", primary=True)
    apply_button.setObjectName("SMBS_ApplyStation")
    apply_button.setToolTip(tr("tool_layout")+" · "+scope)
    position.valueChanged.connect(move)
    origin.valueChanged.connect(set_origin)
    name.textEdited.connect(changed)
