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
        from .preference_layout import check, group, note, scroll_page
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
        layout.addStretch()
        self.mode.currentIndexChanged.connect(self._sync_mode)
        self.loadSettings()

    def _sync_mode(self, *_):
        self.cycle_group.setEnabled(self.mode.currentData() == "FULL_CYCLE")

    def loadSettings(self):
        self.original = simulation_defaults()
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
