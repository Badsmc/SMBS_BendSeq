"""FreeCAD workbench for manual bend orders, tooling, and Coin3D simulation."""
# Copyright (c) 2026 Badsmc
# SPDX-License-Identifier: LGPL-2.1-or-later
from __future__ import annotations

from pathlib import Path

try:
    import FreeCADGui
    from FreeCADGui import Workbench
except ImportError:
    FreeCADGui = None
    Workbench = object

from freecad.bendseq.paths import ICONS as _ICON_ROOT

from freecad.bendseq.ui.native_preferences import NativePreferences
from freecad.bendseq.ui.localization import tr, interface_language
from freecad.bendseq.commands.pressbrake_2d import (
    PressBrake2DCommand, LoadPartCommand, ToolingTabCommand,
    SequenceCatalogCommand,
    BackgaugeCommand, ManualCommand, SettingsCommand,
    FastSearchCommand, BendInformationCommand, BendInstructionsPdfCommand, MeshCheckCommand,
)
from freecad.bendseq.commands.tooling import (
    ToolingCommand, SegmentStockCommand, VirtualClampsCommand, ToolLayoutCommand,
)

from freecad.bendseq.integration.dxf_manual import DxfManualCommand

CMD_PRESSBRAKE_2D = "SMBS_PressBrake2D"
CMD_TOOLING = "SMBS_Tooling"  # Preserve existing standalone library command
CMD_DXF_MANUAL = "SMBS_DxfManual"
CMD_LOAD_PART = "SMBS_LoadPart"
CMD_TOOLING_TAB = "SMBS_ToolingTab"
CMD_SEQUENCE_CATALOG = "SMBS_SequenceCatalog"
CMD_BACKGAUGE = "SMBS_Backgauge"
CMD_MANUAL = "SMBS_Manual"
CMD_SETTINGS = "SMBS_Settings"
CMD_FAST = "SMBS_FastSearch"
CMD_INFORMATION = "SMBS_BendInformation"
CMD_BEND_INSTRUCTIONS_PDF = "SMBS_BendInstructionsPdf"
CMD_MESH = "SMBS_MeshCheck"
COMMANDS_MAP = {
    CMD_PRESSBRAKE_2D: PressBrake2DCommand,
    CMD_DXF_MANUAL: DxfManualCommand,
    CMD_LOAD_PART: LoadPartCommand,
    CMD_TOOLING_TAB: ToolingTabCommand,
    CMD_SEQUENCE_CATALOG: SequenceCatalogCommand,
    CMD_BACKGAUGE: BackgaugeCommand,
    CMD_MANUAL: ManualCommand,
    CMD_SETTINGS: SettingsCommand,
    CMD_FAST: FastSearchCommand,
    CMD_INFORMATION: BendInformationCommand,
    CMD_BEND_INSTRUCTIONS_PDF: BendInstructionsPdfCommand,
    CMD_MESH: MeshCheckCommand,
    CMD_TOOLING: ToolingCommand,
    "SMBS_SegmentStock": SegmentStockCommand,
    "SMBS_VirtualClamps": VirtualClampsCommand,
    "SMBS_ToolLayout": ToolLayoutCommand,
}
TOOLING_TOOLBAR = "pressbrakesim_tooling"
_TOOLING_ACTIONS = [
    "SMBS_ToolLayout",
]
_REGISTERED_COMMANDS: set[str] = set()


def register_commands() -> None:
    if FreeCADGui is None:
        return
    from freecad.bendseq.commands.pressbrake_2d import _qt
    from freecad.bendseq.core.kinematics2d.developer_debug_log import set_debug_log_enabled
    core, _, _ = _qt()
    preferences = NativePreferences(core)
    set_debug_log_enabled(preferences.value("debug_log/enabled", False, type=bool))
    registered = set(FreeCADGui.listCommands()) if hasattr(FreeCADGui, "listCommands") else set()
    for name, cls in COMMANDS_MAP.items():
        if name in registered or name in _REGISTERED_COMMANDS:
            _REGISTERED_COMMANDS.add(name)
            continue
        # Do not swallow registration errors: broken installations must fail visibly.
        FreeCADGui.addCommand(name, cls())
        _REGISTERED_COMMANDS.add(name)


class _SMBSAutoOpenObserver:
    """Auto-resume an embedded SMBS session when FreeCAD finishes opening it."""

    def __init__(self, workbench):
        self.workbench = workbench

    def slotFinishOpenDocument(self, document):
        owner = self.workbench
        if owner is not None:
            owner._schedule_saved_document(document)



_DISCLAIMER_ACKNOWLEDGED = False


def _show_manufacturing_disclaimer() -> None:
    """Show the mandatory preliminary-use notice once per FreeCAD session."""
    global _DISCLAIMER_ACKNOWLEDGED
    if _DISCLAIMER_ACKNOWLEDGED:
        return
    try:
        from PySide import QtWidgets
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        if interface_language() == "ru":
            title = "SMBS BendSeq — предупреждение"
            message = (
                "SMBS BendSeq является вспомогательным инструментом для "
                "предварительной инженерной оценки, а не сертифицированной "
                "системой подготовки производства.\n\n"
                "До начала изготовления квалифицированный инженер и/или "
                "опытный оператор обязан независимо проверить геометрию, "
                "последовательность гибки, оснастку, зазоры и настройки станка.\n\n"
                "Результаты могут содержать ошибки. Отсутствие обнаруженных "
                "коллизий не гарантирует безопасность или возможность изготовления. "
                "Программа предоставляется «КАК ЕСТЬ» (AS IS)."
            )
        else:
            title = "SMBS BendSeq — Manufacturing Warning"
            message = (
                "SMBS BendSeq is an auxiliary tool for preliminary engineering "
                "assessment, not a certified production-planning system.\n\n"
                "Before manufacturing, a qualified engineer and/or experienced "
                "press-brake operator must independently verify the geometry, "
                "bend sequence, tooling, clearances and machine settings.\n\n"
                "Results may be inaccurate. No detected collision does not "
                "guarantee safety or manufacturability. The software is provided "
                "AS IS, without warranty."
            )
        QtWidgets.QMessageBox.warning(None, title, message)
        _DISCLAIMER_ACKNOWLEDGED = True
    except Exception:
        # Keep startup robust if the host Qt UI is not available.
        try:
            import FreeCAD as App
            App.Console.PrintWarning(
                "SMBS BendSeq: preliminary-use only; independently verify all "
                "outputs with a qualified specialist before manufacturing.\\n"
            )
        except Exception:
            pass


class SMBSWorkbench(Workbench):
    MenuText = "PressBrakeSim"
    ToolTip = "SheetMetal press-brake bending preview and tooling"
    Icon = str(_ICON_ROOT / "gui_workbench.svg")

    def Initialize(self) -> None:
        register_commands()
        toolbar = [
            CMD_DXF_MANUAL, CMD_TOOLING_TAB, CMD_PRESSBRAKE_2D,
            CMD_FAST, CMD_INFORMATION, CMD_BEND_INSTRUCTIONS_PDF, CMD_MESH,
            CMD_SETTINGS,
        ]
        menu = [
            *toolbar, CMD_SEQUENCE_CATALOG,
            *_TOOLING_ACTIONS,
        ]
        self.appendMenu(self.MenuText, menu)
        self.appendToolbar(self.MenuText, toolbar)
        self.appendToolbar(tr(TOOLING_TOOLBAR), _TOOLING_ACTIONS)

    def Activated(self) -> None:
        _show_manufacturing_disclaimer()
        # FreeCAD owns toolbar icon size, text style, visibility and placement.
        if FreeCADGui is None:
            return
        # On switching to SMBS, restore the active saved document even when
        # it was originally opened using a different FreeCAD workbench.
        import FreeCAD as App
        if getattr(self, "_smbs_open_observer", None) is None:
            observer = _SMBSAutoOpenObserver(self)
            App.addDocumentObserver(observer)
            self._smbs_open_observer = observer
        self._schedule_saved_document(getattr(App, "ActiveDocument", None))

    def _schedule_saved_document(self, document):
        if getattr(self, "_smbs_open_observer", None) is None:
            return
        name = getattr(document, "Name", None)
        if not name:
            return
        from freecad.bendseq.commands.pressbrake_2d import _qt
        QtCore, _QtGui, _QtWidgets = _qt()
        QtCore.QTimer.singleShot(0, lambda: self._resume_saved_document(name))

    def _resume_saved_document(self, name):
        if getattr(self, "_smbs_open_observer", None) is None:
            return
        import FreeCAD as App
        from freecad.bendseq.commands.pressbrake_2d import (
            get_workspace_widget, saved_session_unfold_selection,
        )
        try:
            document = App.getDocument(name)
        except (NameError, RuntimeError, ReferenceError):
            # A document may be closed before the queued resume runs.
            return
        active = getattr(App, "ActiveDocument", None)
        if (document is None or active is None
                or getattr(active, "Name", None) != name):
            return
        workspace = get_workspace_widget()
        if (workspace is not None and workspace.session is not None
                and getattr(workspace, "_smbs_document_name", None) == name):
            return
        try:
            unfold = saved_session_unfold_selection(document)
        except Exception as exc:
            App.Console.PrintWarning(
                tr("smbs_fcstd_automatic_loading_rejected_n", error=exc)
            )
            return
        if unfold:
            # The command builds native FreeCAD Tasks/MDI once; load_part()
            # validates the saved geometry and restores all settings.
            try:
                PressBrake2DCommand().Activated(
                    document=document, selection=unfold,
                )
            except Exception as exc:
                App.Console.PrintWarning(
                    tr("smbs_fcstd_automatic_restoration_failed_n", error=exc)
                )

    def Deactivated(self) -> None:
        observer = getattr(self, "_smbs_open_observer", None)
        self._smbs_open_observer = None
        if observer is not None:
            import FreeCAD as App
            App.removeDocumentObserver(observer)

    def GetClassName(self) -> str:
        return "Gui::PythonWorkbench"


if FreeCADGui is not None and hasattr(FreeCADGui, "addWorkbench"):
    if "SMBSWorkbench" not in (FreeCADGui.listWorkbenches() if hasattr(FreeCADGui, "listWorkbenches") else {}):
        # Register Preferences at startup, even before the user activates BendSeq.
        FreeCADGui.addIconPath(str(_ICON_ROOT))
        FreeCADGui.addLanguagePath(str(_ICON_ROOT.parent / "translations"))
        FreeCADGui.updateLocale()
        from freecad.bendseq.ui.mesh_preferences import migrate_mesh_preferences
        migrate_mesh_preferences()
        FreeCADGui.addWorkbench(SMBSWorkbench())
        FreeCADGui.addPreferencePage(
            str(_ICON_ROOT.parent / "panels" / "MeshPreferences.ui"), "BendSeq"
        )
