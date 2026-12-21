"""Front editor. Changes remain a draft until the whole selection validates."""
from dataclasses import replace
from math import dist

from .localization import tr
from .program_tabs import button
from .station_view import create_view


def build(page, panel, C, G, W):
    from ..bcode.stations import Station, machine, stock, compile_station
    from ..core.kinematics2d.verified_tool_spans import verified_fixed_tool_spans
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

    def changed(*_):
        page.dirty = True
        page.status.setText(tr("draft_program"))

    def selected(item):
        position.setEnabled(item is not None)
        if item:
            position.blockSignals(True)
            position.setValue(item.x())
            position.blockSignals(False)

    view = create_view(C,G,W,selected,changed)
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
        cfg, width = machine(panel)
        layout = names.currentData() or Station("S01",0.,tuple(cfg.centres_mm),())
        width = width or 2*max(abs(v) for v in cfg.centres_mm)+cfg.width_mm
        view.render_layout(layout,width,cfg)
        name.setText(layout.name)
        origin.setValue(layout.origin)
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
            hand = f" · {tr(p.side)} {p.cut:g}" if p.side else ""
            catalog.addItem(f"{tr(p.kind)} · {p.tool} · {p.length:g} mm{hand} × {count}",p)
        load()
        if not profiles:
            page.status.setText(tr("no_station_stock"))
        page.timeline = tuple(steps)

    def add():
        p = catalog.currentData()
        if not p:
            raise ValueError(tr("no_station_stock"))
        row = [i for i in view.blocks if i.kind == p.kind]
        x = origin.value() if not row else max(i.x()+i.rect().width()/2 for i in row)+p.length/2
        if p.kind=="punch":
            p = replace(p,reverse=reverse.isChecked())
        view.scene().clearSelection()
        view.block(p.kind,x,p.length,p).setSelected(True)
        changed()

    def remove():
        item = view.current()
        if item and item.piece:
            view.blocks.remove(item)
            view.scene().removeItem(item)
            changed()

    def unassign():
        steps = panel.session.controller.operation_steps
        if tuple(steps) != getattr(page,"timeline",()):
            raise ValueError(tr("refresh"))
        selected = [steps[targets.row(item)].operation_id for item in targets.selectedItems()]
        updates = {op:None for op in selected if getattr(panel._operation_overrides.get(op),"station_layout",None)}
        if updates:
            panel._set_operation_setups(updates)
            refresh()
            page.status.setText(tr("run_mesh_again_for_the_current_part_and_tooling"))

    def commit():
        steps = panel.session.controller.operation_steps
        if tuple(steps) != getattr(page,"timeline",()):
            raise ValueError(tr("refresh"))
        layout = view.layout_data(name.text().strip())
        resources = machine(panel), stock(panel.tool_library)
        updates = {}
        for item in targets.selectedItems():
            step = steps[targets.row(item)]
            if not item.text().startswith(step.operation_id+" ·"):
                raise ValueError(tr("refresh"))
            setup = compile_station(panel,step,layout,resources=resources)
            if not updates:
                verified_fixed_tool_spans(setup)
            updates[step.operation_id] = setup
        if not updates:
            raise ValueError(tr("multi_assign"))
        panel._set_operation_setups(updates)
        shortage = max(max(s.station_layout.shortfall) for s in updates.values())
        page.dirty = False
        refresh()
        for i in range(names.count()):
            if names.itemData(i) == layout:
                names.setCurrentIndex(i)
                load()
                break
        for index,step in enumerate(steps):
            targets.item(index).setSelected(step.operation_id in updates)
        prefix = f"⚠ −{shortage:g} mm · " if shortage>1e-6 else ""
        page.status.setText(prefix+", ".join(updates)+" · "+tr("run_mesh_again_for_the_current_part_and_tooling"))

    page.refresh = refresh
    header.addWidget(names,1)
    button(W,header,tr("load"),lambda:page.guard(load))
    header.addWidget(name)
    header.addWidget(W.QLabel("X₀"))
    header.addWidget(origin)
    button(W,header,tr("fit"),view.fit)
    controls.addWidget(catalog,1)
    controls.addWidget(reverse)
    button(W,controls,tr("add"),lambda:page.guard(add))
    button(W,controls,tr("remove"),remove)
    controls.addWidget(W.QLabel("X"))
    controls.addWidget(position)
    hint = W.QLabel(tr("multi_assign"))
    hint.setWordWrap(True)
    footer.addWidget(hint,1)
    button(W,footer,tr("refresh"),lambda:page.guard(refresh))
    button(W,footer,tr("reset"),lambda:page.guard(unassign))
    button(W,footer,tr("apply"),lambda:page.guard(commit))
    position.valueChanged.connect(move)
    origin.valueChanged.connect(view.mark)
    origin.valueChanged.connect(changed)
    name.textEdited.connect(changed)
