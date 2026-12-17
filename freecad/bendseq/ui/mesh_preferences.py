"""FreeCAD-owned collision check and 3D preview preferences."""
from __future__ import annotations

import math

PARAM_PATH = "User parameter:BaseApp/Preferences/Mod/BendSeq/Mesh"
DEFAULT_BUDGET = 60
DEFAULT_OVERLAP = 0.0001


def _group():
    import FreeCAD as App
    return App.ParamGet(PARAM_PATH)


def _valid_budget(value):
    return 1 <= value <= 3600


def _valid_overlap(value):
    return math.isfinite(value) and 0.000001 <= value <= 1000.0


def mesh_defaults():
    group = _group()
    budget = group.GetInt("BudgetSeconds", DEFAULT_BUDGET)
    overlap = group.GetFloat("MinimumOverlapMM3", DEFAULT_OVERLAP)
    return (budget if _valid_budget(budget) else DEFAULT_BUDGET,
            overlap if _valid_overlap(overlap) else DEFAULT_OVERLAP)


def save_mesh_defaults(budget, overlap):
    budget, overlap = int(budget), float(overlap)
    if not _valid_budget(budget) or not _valid_overlap(overlap):
        raise ValueError("Invalid mesh verification settings")
    group = _group()
    group.SetInt("BudgetSeconds", budget)
    group.SetFloat("MinimumOverlapMM3", overlap)


_VIEW_TRANSPARENCY = (("SheetTransparency", 35, "mesh_sheet_alpha"),
                      ("ToolTransparency", 55, "mesh_tool_alpha"))


def mesh_transparency():
    """Visual-only settings, independent from PDF layers and collision limits."""
    group = _group()
    values = []
    for key, default, _ in _VIEW_TRANSPARENCY:
        value = group.GetInt(key, default)
        values.append(value if 0 <= value <= 100 else default)
    return tuple(values)


def save_mesh_transparency(sheet, tools):
    values = (sheet, tools)
    if any(type(value) is not int or not 0 <= value <= 100 for value in values):
        raise ValueError("Invalid mesh preview transparency")
    group = _group()
    for (key, _, _), value in zip(_VIEW_TRANSPARENCY, values):
        group.SetInt(key, value)


SHORT_KEYS = ("PunchShortfallPerSideMM", "DieShortfallPerSideMM")


def shortfall_limits():
    values = [_group().GetFloat(key, 0.) for key in SHORT_KEYS]
    return tuple(x if math.isfinite(x) and x >= 0 else 0. for x in values)


def shortfall_warning():
    from .localization import tr
    return tr("shortfall_warning")


class CollisionPreferences:
    """Localize the native preference page when FreeCAD opens it."""

    def __init__(self):
        import FreeCADGui as Gui
        from pathlib import Path
        from .localization import tr
        from ..commands.workspace_runtime import _qt

        path = Path(__file__).resolve().parents[1] / "resources" / "panels" / "MeshPreferences.ui"
        self.form = Gui.PySideUic.loadUi(str(path))
        self.form.setWindowTitle(tr("collision_check"))
        self.form.meshGroup.setTitle(tr("collision_defaults"))
        self.form.budgetLabel.setText(tr("time_limit_s"))
        self.form.overlapLabel.setText(tr("minimum_penetration_volume_mm"))
        _, _, qt = _qt()
        transparent_group = qt.QGroupBox(tr("pdf_transparency"), self.form)
        form = qt.QFormLayout(transparent_group)
        form.setRowWrapPolicy(qt.QFormLayout.WrapLongRows)
        self.transparency = []
        for key, _, caption in _VIEW_TRANSPARENCY:
            spin = qt.QSpinBox(transparent_group)
            spin.setObjectName(key)
            spin.setRange(0, 100)
            spin.setSuffix(" %")
            spin.setToolTip(tr("pdf_transparency_hint"))
            label = tr(caption)
            spin.setAccessibleName(label)
            form.addRow(label, spin)
            self.transparency.append(spin)
        self.form.layout().insertWidget(1, transparent_group)

    def loadSettings(self):
        budget, overlap = mesh_defaults()
        self.form.budget.setValue(budget)
        self.form.overlap.setValue(overlap)
        for control, value in zip(self.transparency, mesh_transparency()):
            control.setValue(value)

    def saveSettings(self):
        from ..commands.workspace_windows import get_workspace_widget
        save_mesh_defaults(self.form.budget.value(), self.form.overlap.value())
        values = tuple(control.value() for control in self.transparency)
        save_mesh_transparency(*values)
        workspace = get_workspace_widget()
        if workspace is None:
            return
        previous = workspace._mesh_sheet_transparency, workspace._mesh_tool_transparency
        workspace._mesh_sheet_transparency, workspace._mesh_tool_transparency = values
        if values != previous and workspace._collision_display_active:
            workspace._update_3d_preview(force=True)
        dialog = getattr(workspace, "_task_dialogs", {}).get("mesh")
        if dialog is not None and workspace._qt_is_valid(dialog):
            dialog.reload_limits()
