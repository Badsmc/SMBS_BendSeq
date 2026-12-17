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


class GeneralPreferences:
    def __init__(self):
        from ..commands.workspace_runtime import _qt
        from .localization import tr
        core, _, qt = _qt()
        self.form = qt.QWidget()
        self.form.setWindowTitle(tr("general_preferences"))
        layout = qt.QVBoxLayout(self.form)
        self.hide_popup = qt.QCheckBox(tr("hide_manufacturing_popup"), self.form)
        self.hide_popup.setObjectName("BendSeqHideManufacturingPopup")
        self.hide_popup.setToolTip(tr("hide_manufacturing_popup"))
        layout.addWidget(self.hide_popup)
        notice = qt.QLabel(tr("manufacturing_notice"), self.form)
        notice.setTextFormat(core.Qt.PlainText)
        notice.setWordWrap(True)
        notice.setTextInteractionFlags(core.Qt.TextSelectableByMouse)
        layout.addWidget(notice)
        layout.addStretch()
        self.loadSettings()

    def loadSettings(self):
        self.hide_popup.setChecked(manufacturing_popup_hidden())

    def saveSettings(self):
        _general_group().SetBool(_MANUFACTURING_POPUP_KEY, self.hide_popup.isChecked())


def _group():
    import FreeCAD
    from .native_preferences import ROOT
    return FreeCAD.ParamGet(ROOT + "/Simulation")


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
        _, _, qt = _qt()
        self.form = qt.QWidget()
        self.form.setWindowTitle(tr("simulation"))
        layout = qt.QVBoxLayout(self.form)
        self.mode = qt.QComboBox()
        self.mode.addItem(tr("bend_only"), CycleExecutionMode.BEND_ONLY.value)
        self.mode.addItem(tr("full_cycle"), CycleExecutionMode.FULL_CYCLE.value)
        self.inputs = {}
        for title, fields in (("simulation_mode", _FIELDS[:1]), ("cycle_settings", _FIELDS[1:])):
            box = qt.QGroupBox(tr(title))
            layout.addWidget(box)
            form = qt.QFormLayout(box)
            form.setRowWrapPolicy(qt.QFormLayout.WrapLongRows)
            if title == "simulation_mode":
                form.addRow(tr("mode"), self.mode)
            for key, label, low, high, step in fields:
                spin = qt.QDoubleSpinBox()
                spin.setRange(low, high)
                spin.setSingleStep(step)
                form.addRow(tr(label), spin)
                self.inputs[key] = spin
        layout.addStretch()
        self.loadSettings()

    def loadSettings(self):
        self.original = simulation_defaults()
        mode, config = self.original
        self.mode.setCurrentIndex(self.mode.findData(mode.value))
        for key, spin in self.inputs.items():
            spin.setValue(getattr(config, key))

    def saveSettings(self):
        from ..core.kinematics2d.press_cycle import CycleConfig, CycleExecutionMode
        from ..commands.workspace_windows import get_workspace_widget
        mode = CycleExecutionMode(self.mode.currentData())
        config = CycleConfig(**{k: spin.value() for k, spin in self.inputs.items()})
        if (mode, config) == self.original:
            return
        group = _group()
        group.SetString("ExecutionMode", mode.value)
        for key in self.inputs:
            group.SetFloat(key, getattr(config, key))
        self.original = mode, config
        workspace = get_workspace_widget()
        if workspace is not None and not workspace._closing:
            workspace.apply_simulation_preferences(mode, config)


class PdfPreferences:
    def __init__(self):
        from .pdf_export_task import build_pdf_preferences
        self.form, self._load, self._save = build_pdf_preferences()
        self.loadSettings()

    def loadSettings(self):
        self._load()

    def saveSettings(self):
        self._save()
