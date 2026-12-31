"""Lazy preference pages. Registration must not import the simulation engine."""
from __future__ import annotations


_FIELDS = (
    ("bend_rate_deg_s", "bend_rate_s", 1., 720., 15.),
    ("approach_speed_mm_s", "approach_speed_mm_s", .5, 500., 1.),
    ("retract_speed_mm_s", "retract_speed_mm_s", .5, 500., 1.),
    ("initial_clearance_mm", "initial_clearance_mm", .5, 200., .5),
    ("preview_stroke_mm", "preview_stroke_mm", .5, 150., .5),
    ("bottom_dwell_s", "bottom_dwell_s", 0., 30., .05),
)


_MANUFACTURING_POPUP_KEY = "HideManufacturingPopup"


def _general_group():
    import FreeCAD
    from .native_preferences import ROOT
    return FreeCAD.ParamGet(ROOT + "/General")


def manufacturing_popup_hidden():
    try:
        return _general_group().GetBool(_MANUFACTURING_POPUP_KEY, False)
    except (ImportError, AttributeError, RuntimeError):
        return False


_INTERVAL_RANGE = (1, 86400)


def recovery_settings():
    group = _general_group()
    seconds = group.GetInt("AutosaveSeconds", 120)
    if not _INTERVAL_RANGE[0] <= seconds <= _INTERVAL_RANGE[1]:
        seconds = 120
    return group.GetBool("Autosave", True), group.GetBool("TimedAutosave", True), seconds


class GeneralPreferences:
    def __init__(self):
        from ..commands.workspace_runtime import _qt
        from .localization import tr
        core, _, qt = _qt()
        from .preference_layout import check, group, note, row, scroll_page
        self.form, layout = scroll_page(qt, tr("general_preferences"))
        _, form = group(qt, layout, tr("warning"))
        notice = note(qt, "manufacturing_notice")
        notice.setTextFormat(core.Qt.PlainText)
        notice.setWordWrap(True)
        notice.setTextInteractionFlags(core.Qt.TextSelectableByMouse)
        form.addRow(notice)
        self.hide_popup = check(qt, "hide_manufacturing_popup")
        self.hide_popup.setObjectName("BendSeqHideManufacturingPopup")
        form.addRow(self.hide_popup)
        _, form = group(qt, layout, tr("recovery_copies"))
        self.autosave = check(qt, "autosave_plan")
        self.timed = check(qt, "autosave_timed")
        self.interval = qt.QSpinBox()
        self.interval.setRange(*_INTERVAL_RANGE)
        form.addRow(self.autosave)
        form.addRow(self.timed)
        row(qt, form, "autosave_seconds", self.interval)
        self.interval_label = form.labelForField(self.interval)
        self.autosave.toggled.connect(self._sync_autosave)
        self.timed.toggled.connect(self._sync_autosave)
        layout.addStretch()
        self.loadSettings()

    def loadSettings(self):
        self.hide_popup.setChecked(manufacturing_popup_hidden())
        self.original = recovery_settings()
        enabled, timed, seconds = self.original
        self.autosave.setChecked(enabled)
        self.timed.setChecked(timed)
        self.interval.setValue(seconds)
        self._sync_autosave()

    def _sync_autosave(self, *_):
        enabled = self.autosave.isChecked()
        self.timed.setEnabled(enabled)
        for widget in (self.interval, self.interval_label):
            widget.setEnabled(enabled and self.timed.isChecked())

    def saveSettings(self):
        group = _general_group()
        group.SetBool(_MANUFACTURING_POPUP_KEY, self.hide_popup.isChecked())
        values = self.autosave.isChecked(), self.timed.isChecked(), self.interval.value()
        if values == self.original:
            return
        group.SetBool("Autosave", values[0])
        group.SetBool("TimedAutosave", values[1])
        group.SetInt("AutosaveSeconds", values[2])
        self.original = values
        from ..commands.workspace_windows import get_workspace_widget
        workspace = get_workspace_widget()
        if workspace is not None:
            workspace.apply_recovery_settings(*values)


def _group():
    import FreeCAD
    from .native_preferences import ROOT
    return FreeCAD.ParamGet(ROOT + "/Simulation")


from ..commands.machine_backend import backend
from .visual_palette import (
    DEFAULTS as VISUAL_DEFAULTS, GROUPS as VISUAL_GROUPS,
    valid_color as valid_sheet_edge_color, rgb as sheet_edge_rgb, read_palette,
    FLAT_FIELDS, read_flat_palette,
)

DEFAULT_SHEET_EDGE_COLOR = VISUAL_DEFAULTS["SheetEdgeColor"]


def sheet_edge_color():
    return read_palette()["SheetEdgeColor"]


def simulation_defaults():
    from ..core.kinematics2d.press_cycle import CycleConfig, CycleExecutionMode
    group = _group()
    defaults = CycleConfig()
    values = {}
    for key, _, low, high, _ in _FIELDS:
        value = group.GetFloat(key, getattr(defaults, key))
        if low <= value <= high:
            values[key] = value
    mode = group.GetString("ExecutionMode", CycleExecutionMode.FULL_CYCLE.value)
    try:
        return CycleExecutionMode(mode), CycleConfig(**values)
    except ValueError:
        return CycleExecutionMode.FULL_CYCLE, defaults


class SimulationPreferences:
    def __init__(self):
        from ..commands.workspace_runtime import _qt
        from ..core.kinematics2d.press_cycle import CycleExecutionMode
        from .localization import tr
        _, self._gui, qt = _qt()
        from .preference_layout import group, row, scroll_page
        self.form, layout = scroll_page(qt, tr("simulation"))
        self.mode = qt.QComboBox()
        self.mode.addItem(tr("bend_only"), CycleExecutionMode.BEND_ONLY.value)
        self.mode.addItem(tr("full_cycle"), CycleExecutionMode.FULL_CYCLE.value)
        self.inputs = {}
        for title, fields in (("simulation_mode", _FIELDS[:1]), ("cycle_settings", _FIELDS[1:])):
            box, form = group(qt, layout, tr("cnc_brake") + " · " + tr(title))
            if title == "simulation_mode":
                row(qt, form, "mode", self.mode)
            else:
                self.cycle_group = box
                box.setToolTip(tr("full_cycle"))
            for key, label, low, high, step in fields:
                spin = qt.QDoubleSpinBox()
                spin.setRange(low, high)
                spin.setSingleStep(step)
                spin.setObjectName(key)
                row(qt, form, label, spin)
                self.inputs[key] = spin
        # Machine-specific cycle controls use the same native forms. The
        # manual machine has no hydraulic travel/stroke settings.
        _, folding = group(qt, layout, tr("folding_title") + " · " + tr("cycle_settings"))
        self.folding_inputs = {}
        for key, label, low, high, step in (
                ("bend_rate", "bend_rate_s", 1., 720., 15.),
                ("return_rate", "folding_return_rate_s", 1., 720., 15.),
                ("clamp_rate", "folding_clamp_rate_mm_s", .5, 500., 1.)):
            spin = qt.QDoubleSpinBox()
            spin.setRange(low, high)
            spin.setSingleStep(step)
            spin.setObjectName("Folding_" + key)
            row(qt, folding, label, spin)
            self.folding_inputs[key] = spin
        _, appearance = group(qt, layout, tr("palette_appearance"))
        from .preference_layout import note
        self.folding_side = qt.QSpinBox()
        self.folding_side.setRange(0, 100)
        self.folding_side.setSuffix(" %")
        self.folding_side.setObjectName("FoldingSideTransparencyPreference")
        self.folding_side.setToolTip(tr("folding_side_transparency_hint"))
        row(qt, appearance, "folding_side_transparency", self.folding_side)
        from .pressbrake_theme import style_form, layout_spacing, SECTION_PADDING
        appearance.addRow(note(qt, "palette_hint"))
        reset = qt.QPushButton(tr("reset"))
        reset.clicked.connect(self._reset_colors)
        appearance.addRow(reset)
        self.color_buttons = {}
        self._colors = {}
        tabs = qt.QTabWidget()
        tabs.setUsesScrollButtons(True)
        appearance.addRow(tabs)
        def new_tab(title):
            body = qt.QWidget()
            form = style_form(qt, qt.QFormLayout(body))
            layout_spacing(form, margin=SECTION_PADDING)
            tabs.addTab(body, title)
            return form
        for title, fields in VISUAL_GROUPS:
            form = new_tab("CNC" if title == "palette_cnc" else tr(title))
            for key, label, _ in fields:
                button = qt.QPushButton()
                button.setObjectName(key)
                button.setAccessibleName(tr(label))
                button.clicked.connect(lambda checked=False, k=key, l=label: self._choose_color(k,l))
                self.color_buttons[key] = button
                row(qt, form, label, button)
        flat_form = new_tab(tr("palette_flat"))
        flat_form.addRow(note(qt, "palette_flat_hint"))
        self._flat_roles = {key: role for key, _, role in FLAT_FIELDS}
        for key, label, _ in FLAT_FIELDS:
            button = qt.QPushButton()
            button.setObjectName(key)
            button.clicked.connect(lambda checked=False, k=key, l=label: self._choose_color(k,l))
            self.color_buttons[key] = button
            row(qt, flat_form, label, button)
        flat_reset = qt.QPushButton(tr("palette_theme"))
        flat_reset.clicked.connect(self._reset_flat_colors)
        flat_form.addRow(flat_reset)
        self.edge_color = self.color_buttons["SheetEdgeColor"]
        self.edge_color.setToolTip(tr("sheet_edge_color_hint"))
        layout.addStretch()
        self.mode.currentIndexChanged.connect(self._sync_mode)
        self.loadSettings()

    def _choose_color(self, key, label):
        from ..commands.workspace_runtime import _qt
        from .localization import tr
        _, _, qt = _qt()
        current = self._colors[key]
        if not current:
            from .flat_pattern import flat_colors
            current = flat_colors({})[self._flat_roles[key]]
        color = qt.QColorDialog.getColor(self._gui.QColor(current),
                                         self.form, tr(label))
        if color.isValid():
            self._set_color(key, color.name())

    def _set_color(self, key, value):
        self._colors[key] = value.lower()
        button = self.color_buttons[key]
        chip = self._gui.QPixmap(20,16)
        display = self._colors[key]
        if not display:
            from .flat_pattern import flat_colors
            from .localization import tr
            chip.fill(self._gui.QColor(flat_colors({})[self._flat_roles[key]]))
            button.setText(tr("palette_theme"))
        else:
            chip.fill(self._gui.QColor(display))
            button.setText(display.upper())
        button.setIcon(self._gui.QIcon(chip))

    def _set_edge_color(self, value):
        self._set_color("SheetEdgeColor", value)

    def _reset_flat_colors(self):
        for key in self._flat_roles:
            self._set_color(key, "")

    def _reset_colors(self):
        for key, value in VISUAL_DEFAULTS.items():
            self._set_color(key, value)
        self._reset_flat_colors()

    def _sync_mode(self, *_):
        self.cycle_group.setEnabled(self.mode.currentData() == "FULL_CYCLE")

    def loadSettings(self):
        from ..folding_brake.preferences import simulation_settings, side_transparency
        self.original = simulation_defaults()
        self.folding_original = simulation_settings()
        self.side_original = side_transparency()
        for key, spin in self.folding_inputs.items():
            spin.setValue(getattr(self.folding_original, key))
        self.folding_side.setValue(self.side_original)
        group = _group()
        self._colors_original = read_palette(group)
        flat = read_flat_palette(group)
        self._colors_original.update({key: flat.get(role, "") for key, role in self._flat_roles.items()})
        for key, value in self._colors_original.items():
            self._set_color(key, value)
        mode, config = self.original
        self.mode.setCurrentIndex(self.mode.findData(mode.value))
        self._sync_mode()
        for key, spin in self.inputs.items():
            spin.setValue(getattr(config, key))

    def saveSettings(self):
        from ..core.kinematics2d.press_cycle import CycleConfig, CycleExecutionMode
        from ..commands.workspace_windows import get_workspace_widget
        mode = CycleExecutionMode(self.mode.currentData())
        config = CycleConfig(**{k: spin.value() for k, spin in self.inputs.items()})
        from ..folding_brake.preferences import SimulationSettings, save_simulation, save_side_transparency, side_transparency
        folding = SimulationSettings(**{k: spin.value() for k, spin in self.folding_inputs.items()})
        side = self.folding_side.value()
        folding_changed = folding != self.folding_original
        side_changed = side != self.side_original
        cycle_changed = (mode, config) != self.original
        colors_changed = any(self._colors[key] != self._colors_original[key]
                             for key in VISUAL_DEFAULTS)
        flat_changed = any(self._colors[key] != self._colors_original[key]
                           for key in self._flat_roles)
        if not (cycle_changed or folding_changed or side_changed or colors_changed or flat_changed):
            return
        group = _group()
        if cycle_changed:
            group.SetString("ExecutionMode", mode.value)
            for key in self.inputs:
                group.SetFloat(key, getattr(config, key))
            self.original = mode, config
        if folding_changed:
            save_simulation(folding)
            self.folding_original = folding
        if side_changed:
            save_side_transparency(side)
            self.side_original = side
        if colors_changed or flat_changed:
            for key, value in self._colors.items():
                if value != self._colors_original[key]:
                    group.SetString(key, value)
            self._colors_original = dict(self._colors)
        if folding_changed or side_changed:
            import FreeCAD
            FreeCAD.saveParameter()
        workspace = get_workspace_widget()
        if workspace is not None and not workspace._closing:
            if cycle_changed:
                workspace.apply_simulation_preferences(mode, config)
            folding_mode = backend(workspace).mode
            if folding_mode is not None and (folding_changed or side_changed):
                folding_mode.apply_preview_preferences(folding, side if side_changed else side_transparency())
            if colors_changed:
                setter = getattr(getattr(workspace, "_preview_3d", None), "set_visual_palette", None)
                if setter is not None:
                    setter(self._colors)
            if flat_changed:
                setter = getattr(workspace, "set_flat_palette", None)
                if setter is not None:
                    setter({role: self._colors[key] for key, role in self._flat_roles.items()
                            if self._colors[key]})


class PdfPreferences:
    def __init__(self):
        from .pdf_export_task import build_pdf_preferences
        self.form, self._load, self._save = build_pdf_preferences()
        self.loadSettings()

    def loadSettings(self):
        self._load()

    def saveSettings(self):
        self._save()
