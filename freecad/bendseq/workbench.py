"""FreeCAD workbench for manual bend orders, tooling, and Coin3D simulation."""
from __future__ import annotations

import importlib
from pathlib import Path

try:
    import FreeCADGui
    from FreeCADGui import Workbench
except ImportError:
    FreeCADGui = None
    Workbench = object

from freecad.bendseq.paths import ICONS as _ICON_ROOT

from freecad.bendseq.ui.localization import tr
from freecad.bendseq.manual_mode_config import fast_search_enabled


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
CMD_SEGMENT_STOCK = "SMBS_SegmentStock"
CMD_VIRTUAL_CLAMPS = "SMBS_VirtualClamps"
CMD_TOOL_LAYOUT = "SMBS_ToolLayout"
COMMANDS_MAP = {}
_COMMAND_SPECS = (
    (CMD_PRESSBRAKE_2D, "freecad.bendseq.commands.pressbrake_2d", "PressBrake2DCommand"),
    (CMD_DXF_MANUAL, "freecad.bendseq.integration.dxf_manual", "DxfManualCommand"),
    (CMD_LOAD_PART, "freecad.bendseq.commands.pressbrake_2d", "LoadPartCommand"),
    (CMD_TOOLING_TAB, "freecad.bendseq.commands.pressbrake_2d", "ToolingTabCommand"),
    (CMD_SEQUENCE_CATALOG, "freecad.bendseq.commands.pressbrake_2d", "SequenceCatalogCommand"),
    (CMD_BACKGAUGE, "freecad.bendseq.commands.pressbrake_2d", "BackgaugeCommand"),
    (CMD_MANUAL, "freecad.bendseq.commands.pressbrake_2d", "ManualCommand"),
    (CMD_SETTINGS, "freecad.bendseq.commands.pressbrake_2d", "SettingsCommand"),
    (CMD_INFORMATION, "freecad.bendseq.commands.pressbrake_2d", "BendInformationCommand"),
    (CMD_BEND_INSTRUCTIONS_PDF, "freecad.bendseq.commands.pressbrake_2d", "BendInstructionsPdfCommand"),
    (CMD_MESH, "freecad.bendseq.commands.pressbrake_2d", "MeshCheckCommand"),
    (CMD_FAST, "freecad.bendseq.commands.pressbrake_2d", "FastSearchCommand"),
    (CMD_TOOLING, "freecad.bendseq.commands.tooling", "ToolingCommand"),
    (CMD_SEGMENT_STOCK, "freecad.bendseq.commands.tooling", "SegmentStockCommand"),
    (CMD_VIRTUAL_CLAMPS, "freecad.bendseq.commands.tooling", "VirtualClampsCommand"),
    (CMD_TOOL_LAYOUT, "freecad.bendseq.commands.tooling", "ToolLayoutCommand"),
)
_REGISTERED_COMMANDS: set[str] = set()


def _remove_disabled_fast_actions() -> None:
    """Remove stale FAST actions left by an earlier workbench initialization.

    FreeCAD keeps menu and toolbar QAction objects for the lifetime of the GUI
    session. Updating the workbench source/config does not necessarily remove
    actions that were appended by a previous version.
    """
    if fast_search_enabled() or FreeCADGui is None:
        return
    try:
        from freecad.bendseq.ui.qt_compat import qt_modules
        _core, _gui, QtWidgets = qt_modules()
        main_window = FreeCADGui.getMainWindow()
        if main_window is None:
            return

        def is_fast_action(action):
            command_id = str(action.objectName() or "")
            label = str(action.text() or "").replace("&", "").strip().casefold()
            return command_id == CMD_FAST or label in {"fast", "fast search"}

        for menu in main_window.findChildren(QtWidgets.QMenu):
            for action in tuple(menu.actions()):
                if is_fast_action(action):
                    menu.removeAction(action)

        for toolbar in main_window.findChildren(QtWidgets.QToolBar):
            title = str(toolbar.windowTitle() or toolbar.objectName() or "").replace("&", "").strip()
            if title.casefold() in {"bendseq", "pressbrakesim"}:
                for action in tuple(toolbar.actions()):
                    if is_fast_action(action):
                        toolbar.removeAction(action)
    except Exception:
        # A missing Qt main window must not prevent the workbench from loading.
        return


def _report_command_import_error(command, error):
    try:
        import FreeCAD as App
        try:
            message = tr("command_import_failed", command=command, error=error)
        except Exception:
            message = str(error)
        App.Console.PrintWarning(message + "\n")
    except Exception:
        return

def register_commands() -> None:
    """Import and register commands only when FreeCAD activates the workbench."""
    if FreeCADGui is None:
        return
    try:
        from freecad.bendseq.ui.native_preferences import NativePreferences
        from freecad.bendseq.ui.qt_compat import qt_modules
        from freecad.bendseq.core.kinematics2d.developer_debug_log import set_debug_log_enabled
        QtCore, _QtGui, _QtWidgets = qt_modules()
        preferences = NativePreferences(QtCore)
        set_debug_log_enabled(preferences.value("debug_log/enabled", False, type=bool))
    except Exception as exc:
        try:
            import FreeCAD as App
            App.Console.PrintWarning(tr("workbench_preferences_unavailable", error=exc) + "\n")
        except Exception:
            pass

    registered = set(FreeCADGui.listCommands()) if hasattr(FreeCADGui, "listCommands") else set()
    COMMANDS_MAP.clear()
    module_cache = {}
    module_errors = {}
    for name, module_name, class_name in _COMMAND_SPECS:
        if name == CMD_FAST and not fast_search_enabled():
            continue
        if module_name in module_errors:
            continue
        try:
            module = module_cache.get(module_name)
            if module is None:
                module = importlib.import_module(module_name)
                module_cache[module_name] = module
            command_class = getattr(module, class_name)
            COMMANDS_MAP[name] = command_class
        except Exception as exc:
            module_errors[module_name] = exc
            try:
                import FreeCAD as App
                App.Console.PrintWarning(tr("command_import_failed", command=name, error=exc) + "\n")
            except Exception:
                pass
            continue
        if name in registered or name in _REGISTERED_COMMANDS:
            _REGISTERED_COMMANDS.add(name)
            continue
        try:
            FreeCADGui.addCommand(name, command_class())
            _REGISTERED_COMMANDS.add(name)
        except Exception as exc:
            try:
                import FreeCAD as App
                App.Console.PrintWarning(tr("command_registration_failed", command=name, error=exc) + "\n")
            except Exception:
                pass


class _SMBSAutoOpenObserver:
    """Auto-resume an embedded BendSeq session when FreeCAD finishes opening it."""

    def __init__(self, workbench):
        self.workbench = workbench

    def slotFinishOpenDocument(self, document):
        owner = self.workbench
        if owner is not None:
            owner._schedule_saved_document(document)



_DISCLAIMER_ACKNOWLEDGED = False


def _show_manufacturing_disclaimer() -> None:
    """Show the mandatory manufacturing notice until acknowledged by this user."""
    global _DISCLAIMER_ACKNOWLEDGED
    if _DISCLAIMER_ACKNOWLEDGED:
        return
    preferences = None
    try:
        import FreeCAD as App
        preferences = App.ParamGet("User parameter:BaseApp/Preferences/Mod/BendSeq")
        if preferences.GetBool("ManufacturingWarningAcknowledged", False):
            _DISCLAIMER_ACKNOWLEDGED = True
            return
    except Exception:
        preferences = None
    try:
        from freecad.bendseq.ui.qt_compat import qt_modules, exec_dialog
        _QtCore, _QtGui, QtWidgets = qt_modules()
        if QtWidgets.QApplication.instance() is None:
            return
        dialog = QtWidgets.QMessageBox()
        warning_icon = getattr(QtWidgets.QMessageBox, "Warning", None)
        if warning_icon is None:
            warning_icon = QtWidgets.QMessageBox.Icon.Warning
        dialog.setIcon(warning_icon)
        dialog.setWindowTitle(tr("smbs_manufacturing_warning_title"))
        dialog.setText(tr("smbs_manufacturing_warning_message"))
        acknowledge = QtWidgets.QCheckBox(tr("manufacturing_warning_do_not_show_again"))
        dialog.setCheckBox(acknowledge)
        exec_dialog(dialog)
        acknowledged = bool(acknowledge.isChecked())
        if acknowledged and preferences is not None:
            preferences.SetBool("ManufacturingWarningAcknowledged", True)
        _DISCLAIMER_ACKNOWLEDGED = True
        try:
            from freecad.bendseq.core.kinematics2d.developer_debug_log import get_debug_journal
            get_debug_journal().emit(
                "MANUFACTURING_WARNING_SHOWN",
                do_not_show_again=acknowledged,
                preference_saved=bool(acknowledged and preferences is not None),
            )
        except Exception:
            pass
    except Exception as exc:
        # The warning remains mandatory even when the Qt dialog cannot be built.
        try:
            import FreeCAD as App
            try:
                message = tr("smbs_manufacturing_warning_console")
            except Exception:
                message = str(exc)
            App.Console.PrintWarning(message + "\n")
        except Exception:
            pass


class SMBSWorkbench(Workbench):
    MenuText = "BendSeq"
    ToolTip = tr("bendseq_workbench_tooltip")
    Icon = str(_ICON_ROOT / "gui_workbench.svg")

    def Initialize(self) -> None:
        register_commands()
        _remove_disabled_fast_actions()
        fast_enabled = fast_search_enabled()

        # Process-oriented menus: each command is registered before it is added.
        self.appendMenu([self.MenuText, tr("part")], [CMD_LOAD_PART, CMD_DXF_MANUAL])
        self.appendMenu(
            [self.MenuText, tr("tooling_ab652d22")],
            [CMD_TOOLING_TAB, CMD_TOOLING, CMD_BACKGAUGE, CMD_TOOL_LAYOUT,
             CMD_SEGMENT_STOCK, CMD_VIRTUAL_CLAMPS],
        )
        sequence_commands = [CMD_MANUAL, CMD_SEQUENCE_CATALOG]
        if fast_enabled:
            sequence_commands.append(CMD_FAST)
        self.appendMenu([self.MenuText, tr("sequence")], sequence_commands)
        self.appendMenu([self.MenuText, tr("check")], [CMD_PRESSBRAKE_2D, CMD_MESH])
        self.appendMenu(
            [self.MenuText, tr("result")],
            [CMD_INFORMATION, CMD_BEND_INSTRUCTIONS_PDF],
        )
        self.appendMenu([self.MenuText, tr("settings")], [CMD_SETTINGS])

        toolbar = [
            CMD_LOAD_PART, CMD_DXF_MANUAL, "Separator",
            CMD_TOOLING_TAB, CMD_BACKGAUGE, CMD_TOOL_LAYOUT, "Separator",
            CMD_MANUAL, CMD_SEQUENCE_CATALOG,
        ]
        if fast_enabled:
            toolbar.append(CMD_FAST)
        toolbar.extend([
            "Separator", CMD_PRESSBRAKE_2D, CMD_MESH, "Separator",
            CMD_INFORMATION, CMD_BEND_INSTRUCTIONS_PDF, "Separator", CMD_SETTINGS,
        ])
        self.appendToolbar(self.MenuText, toolbar)
        _remove_disabled_fast_actions()
    def Activated(self) -> None:
        _remove_disabled_fast_actions()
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
        from freecad.bendseq.ui.qt_compat import qt_modules
        QtCore, _QtGui, _QtWidgets = qt_modules()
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
                from freecad.bendseq.commands.pressbrake_2d import PressBrake2DCommand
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
