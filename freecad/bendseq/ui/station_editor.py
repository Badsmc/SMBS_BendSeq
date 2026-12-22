"""Front editor. Changes remain a draft until the whole selection validates."""
from dataclasses import replace
from math import dist

from .localization import tr
from .program_tabs import button
from .station_view import create_view


def build(page, panel, C, G, W):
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
    reverse = W.QCheckBox("↻ 180°")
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
        position.setEnabled(item is not None)
        if item:
            position.blockSignals(True)
            position.setValue(item.x())
            position.blockSignals(False)

    view = create_view(C,G,W,selected,manual_move)
    middle.addWidget(view,1)
    middle.addWidget(targets)
    selected(None)

    def move(value):
        item = view.current()
        if item:
            view.snap = False
            try:
                item.setX(value)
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
        name.setText(layout.name)
        origin.blockSignals(True)
        origin.setValue(layout.origin)
        origin.blockSignals(False)
        page.loaded_index = names.currentIndex()
        page.dirty = False
        page.status.clear()

    def refresh():
        steps = panel.session.controller.operation_steps
        setups = panel._operation_tools()
        names.clear()
        names.addItem("＋ "+tr("tool_layout"),None)
        targets.clear()
        current = panel.session.controller.active_index
        for i,s in enumerate(steps):
            setup = setups.get(s.operation_id)
            station = getattr(setup,"station_layout",None)
            length = dist(*panel.session.fold_state.bends[s.bend_id].axis_xyz)
            label = f"{s.operation_id} · {length:.2f} mm"
            if station:
                label += " · "+station.layout.name
                names.addItem(label,station.layout)
                if i == current:
                    names.setCurrentIndex(names.count()-1)
            targets.addItem(label)
        targets.setCurrentRow(max(0,current))
        catalog.clear()
        profiles, available = stock(panel.tool_library)
        for p,count in available.items():
            # Stock hands describe the negative/positive machine ends.
            side = "right" if p.side == "left" else "left"
            hand = f" · {tr(side)} {p.cut:g}" if p.side else ""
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
        if p.kind=="punch":
            p = replace(p,reverse=reverse.isChecked())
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
        selected = [step.operation_id for step in selected_steps(panel, page.timeline, targets)]
        updates = {op:None for op in selected if getattr(panel._operation_overrides.get(op),"station_layout",None)}
        if updates:
            panel._set_operation_setups(updates)
            refresh()
            page.status.setText(tr("run_mesh_again_for_the_current_part_and_tooling"))

    def commit():
        if names.currentIndex() != page.loaded_index:
            raise ValueError(tr("load")+" · "+names.currentText())
        selected = selected_steps(panel, page.timeline, targets)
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
        preview_target(panel, updates)
        refresh()
        for i in range(names.count()):
            if names.itemData(i) == layout:
                names.setCurrentIndex(i)
                load()
                break
        for index,step in enumerate(steps):
            targets.item(index).setSelected(step.operation_id in updates)
        prefix = f"⚠ −{shortage:g} mm · "+tr("shortfall_warning")+" " if shortage>1e-6 else ""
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
    button(W,controls,tr("add"),lambda:page.guard(add), "btn_segment_add_row.svg")
    button(W,controls,tr("remove"),remove, "btn_segment_delete_row.svg")
    controls.addWidget(W.QLabel("X"))
    controls.addWidget(position)
    hint = W.QLabel(tr("program_front")+" · ← +X   −X →\n"+tr("multi_assign"))
    hint.setWordWrap(True)
    footer.addWidget(hint,1)
    button(W,footer,tr("refresh"),lambda:page.guard(refresh), "btn_catalog_refresh.svg")
    button(W,footer,tr("reset"),lambda:page.guard(unassign), "btn_clamp_reset.svg")
    apply_button = button(W,footer,tr("apply"),lambda:page.guard(commit), "btn_layout_apply.svg")
    apply_button.setObjectName("SMBS_ApplyStation")
    apply_button.setToolTip(tr("tool_layout")+" · "+tr("multi_assign"))
    position.valueChanged.connect(move)
    origin.valueChanged.connect(set_origin)
    name.textEdited.connect(changed)
