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


DEFAULT_SHEET_EDGE_COLOR = "#24d3ae"


def valid_sheet_edge_color(value):
    return (isinstance(value, str) and len(value) == 7 and value[0] == "#"
            and all(c in "0123456789abcdefABCDEF" for c in value[1:]))


def sheet_edge_color():
    # Keep headless/standalone Coin previews usable without FreeCAD.
    try:
        value = _group().GetString("SheetEdgeColor", DEFAULT_SHEET_EDGE_COLOR)
    except (ImportError, AttributeError, RuntimeError):
        return DEFAULT_SHEET_EDGE_COLOR
    return value.lower() if valid_sheet_edge_color(value) else DEFAULT_SHEET_EDGE_COLOR


def sheet_edge_rgb(value):
    if not valid_sheet_edge_color(value):
        raise ValueError("Invalid sheet edge color")
    return tuple(int(value[i:i+2],16)/255. for i in (1,3,5))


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
            box, form = group(qt, layout, tr(title))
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
        _, appearance = group(qt, layout, tr("sheet_edge_appearance"))
        controls = qt.QWidget()
        line = qt.QHBoxLayout(controls)
        line.setContentsMargins(0,0,0,0)
        self.edge_color = qt.QPushButton()
        self.edge_color.setObjectName("SheetEdgeColor")
        self.edge_color.setAccessibleName(tr("sheet_edge_color"))
        self.edge_color.setToolTip(tr("sheet_edge_color_hint"))
        reset = qt.QPushButton(tr("reset"))
        reset.clicked.connect(lambda: self._set_edge_color(DEFAULT_SHEET_EDGE_COLOR))
        def choose():
            color = qt.QColorDialog.getColor(self._gui.QColor(self._edge_value),
                                             self.form, tr("sheet_edge_color"))
            if color.isValid():
                self._set_edge_color(color.name())
        self.edge_color.clicked.connect(choose)
        line.addWidget(self.edge_color,1)
        line.addWidget(reset)
        row(qt, appearance, "sheet_edge_color", controls)
        layout.addStretch()
        self.mode.currentIndexChanged.connect(self._sync_mode)
        self.loadSettings()

    def _set_edge_color(self, value):
        self._edge_value = value.lower()
        chip = self._gui.QPixmap(20,16)
        chip.fill(self._gui.QColor(self._edge_value))
        self.edge_color.setIcon(self._gui.QIcon(chip))
        self.edge_color.setText(self._edge_value.upper())

    def _sync_mode(self, *_):
        self.cycle_group.setEnabled(self.mode.currentData() == "FULL_CYCLE")

    def loadSettings(self):
        self.original = simulation_defaults()
        self._edge_original = sheet_edge_color()
        self._set_edge_color(self._edge_original)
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
        cycle_changed = (mode, config) != self.original
        edge_changed = self._edge_value != self._edge_original
        if not (cycle_changed or edge_changed):
            return
        group = _group()
        if cycle_changed:
            group.SetString("ExecutionMode", mode.value)
            for key in self.inputs:
                group.SetFloat(key, getattr(config, key))
            self.original = mode, config
        if edge_changed:
            group.SetString("SheetEdgeColor", self._edge_value)
            self._edge_original = self._edge_value
        workspace = get_workspace_widget()
        if workspace is not None and not workspace._closing:
            if cycle_changed:
                workspace.apply_simulation_preferences(mode, config)
            if edge_changed:
                setter = getattr(getattr(workspace, "_preview_3d", None), "set_sheet_edge_color", None)
                if setter is not None:
                    setter(self._edge_value)


class PdfPreferences:
    def __init__(self):
        from .pdf_export_task import build_pdf_preferences
        self.form, self._load, self._save = build_pdf_preferences()
        self.loadSettings()

    def loadSettings(self):
        self._load()

    def saveSettings(self):
        self._save()
