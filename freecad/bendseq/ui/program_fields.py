"""Single operation form. Numeric text retains the full B-Code precision."""
from ..bcode.editing import decimal
from ..bcode.validator import AXES
from .localization import tr


class Fields:
    def __init__(self, W, change):
        self.loading = True
        self.inputs = {}
        self.widget = W.QScrollArea()
        self.widget.setWidgetResizable(True)
        body = W.QWidget()
        self.widget.setWidget(body)
        from .pressbrake_theme import layout_spacing, SECTION_PADDING
        root = layout_spacing(W.QVBoxLayout(body), margin=SECTION_PADDING)

        def field(key, kind="number", caption=""):
            if key == "reverse":
                from .punch_mount import selector
                widget = selector(W)
                signal = widget.currentIndexChanged
            elif kind == "flag":
                widget = W.QCheckBox(caption)
                signal = widget.toggled
            elif kind == "list":
                widget = W.QComboBox()
                widget.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
                widget.setMinimumContentsLength(8)
                signal = widget.currentIndexChanged
            else:
                widget = W.QLineEdit()
                widget.setMinimumWidth(55)
                signal = widget.textChanged
            self.inputs[key] = widget
            widget.setObjectName("BCode_"+key)
            signal.connect(lambda *_: self.changed(key,change))
            return widget

        def group(title):
            box = W.QGroupBox(title)
            root.addWidget(box)
            grid = layout_spacing(W.QGridLayout(box), margin=SECTION_PADDING)
            grid.setColumnStretch(1,1)
            grid.setColumnStretch(3,1)
            return grid

        basic = group(tr("operation"))
        self.heading = basic.parentWidget()
        for col, key, label in ((0,"machine","machine"),(2,"material","program_material")):
            basic.addWidget(W.QLabel(tr(label).rstrip(": ")),0,col)
            basic.addWidget(field(key),0,col+1)
        basic.addWidget(W.QLabel(tr("bend_angle")+" °"),1,0)
        basic.addWidget(field("angle"),1,1)
        basic.addWidget(field("rotate","flag",tr("part_rotation")+" 180°"),1,2,1,2)
        basic.addWidget(field("lock_rotation","flag",tr("program_lock")),2,0,1,2)
        basic.addWidget(field("rear_frame","flag",tr("program_rear")),2,2,1,2)

        tools = group(tr("tool_layout"))
        tools.addWidget(W.QLabel(tr("tool_stations")),0,0)
        tools.addWidget(field("station","list"),0,1,1,3)
        for row, key, size in ((1,"punch","length"),(2,"die","die_length")):
            tools.addWidget(W.QLabel(tr(key)),row,0)
            tools.addWidget(field(key,"list"),row,1,1,2)
            tools.addWidget(field(size),row,3)
            self.inputs[size].setPlaceholderText("L · mm")
        for i,(key,label) in enumerate((("reverse","rotate_punch_180"),("virtual","virtual"),
                                        ("pinned","program_pin"))):
            tools.addWidget(field(key,"flag",tr(label)),3+i//2,(i%2)*2,1,2)
        for title,keys in ((tr("backgauge")+" · mm", ("X","R","Z1","Z2")),
                           (tr("program_extra"), tuple(k for k in AXES if k not in ("X","R","Z1","Z2")))):
            grid = group(title)
            if "X" in keys:
                note = W.QLabel(tr("program_gauge"))
                note.setWordWrap(True)
                grid.addWidget(note,2,0,1,4)
            for i,key in enumerate(keys):
                grid.addWidget(W.QLabel(key),i//2,(i%2)*2)
                grid.addWidget(field(key),i//2,(i%2)*2+1)
        root.addStretch()

    def changed(self, key, notify):
        if self.loading:
            return
        f = self.inputs
        if key == "rotate":
            f["lock_rotation"].setChecked(True)
        if key in ("punch","die","reverse","virtual","length","die_length","station"):
            f["pinned"].setChecked(True)
        if key == "station":
            self.station_changed()
        if key in ("punch","die") and f[key].currentData():
            f[key].setToolTip(f[key].currentText())
        if key == "virtual":
            self.enable_tools()
        notify()

    def enable_tools(self):
        f = self.inputs
        free = not f["station"].currentData()
        for key in ("punch","die","pinned","virtual","reverse"):
            f[key].setEnabled(free)
        for key in ("length","die_length"):
            f[key].setEnabled(free and f["virtual"].isChecked())

    def station_changed(self):
        f = self.inputs
        name = f["station"].currentData()
        if name:
            layout = self.layouts[name]
            for key in ("punch","die"):
                p = layout.active(key)[0]
                f[key].setCurrentIndex(f[key].findData(p.tool))
            f["reverse"].setCurrentIndex(int(layout.active("punch")[0].reverse))
            f["virtual"].setChecked(False)
            for key in ("length","die_length"):
                f[key].clear()
        self.enable_tools()

    def load(self, program, op, layouts, catalog):
        self.loading = True
        self.layouts = layouts
        f = self.inputs
        try:
            stage = {"PREBEND":tr("prebend"),"FINISH":tr("program_finish"),"SINGLE":tr("bend")}
            self.heading.setTitle(op.id+" · "+stage[op.stage])
            for key, values in (("station",layouts),*catalog.items()):
                combo = f[key]
                combo.clear()
                combo.addItem("—","")
                for name in sorted(set(values) | {getattr(op,key)}):
                    if name:
                        combo.addItem(name,name)
                combo.setCurrentIndex(max(0,combo.findData(getattr(op,key))))
                combo.setToolTip(combo.currentText())
            f["reverse"].setCurrentIndex(int(op.reverse))
            for key in ("rotate","pinned","virtual","lock_rotation","rear_frame"):
                f[key].setChecked(bool(getattr(op,key)))
            for key in ("machine","material"):
                f[key].setText(getattr(program,key))
            for key in ("angle","length","die_length",*AXES):
                value = op.axes.get(key) if key in AXES else getattr(op,key)
                f[key].setText("" if value is None else str(value))
                if key in AXES:
                    f[key].setPlaceholderText(str(op.gauge_sample.get(key,"")))
            self.station_changed()
        finally:
            self.loading = False

    def values(self):
        f = self.inputs
        values = {k:f[k].isChecked() for k in ("pinned","virtual","lock_rotation","rear_frame")}
        values["reverse"] = bool(f["reverse"].currentData())
        values["rotate"] = 180 if f["rotate"].isChecked() else 0
        for key in ("station","punch","die"):
            values[key] = f[key].currentData() or ""
        for key in ("angle","length","die_length"):
            values[key] = decimal(f[key].text(),key.upper())
        values["axes"] = {k:decimal(f[k].text(),k) for k in AXES if f[k].text().strip()}
        return values, self.layouts, f["material"].text(), f["machine"].text()
