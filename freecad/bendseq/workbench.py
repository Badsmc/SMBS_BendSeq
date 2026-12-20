"""FreeCAD workbench for manual bend orders, tooling, and Coin3D simulation."""
from __future__ import annotations

from freecad.bendseq.feature_flags import is_fast_search_enabled, is_debug_enabled

try:
    import FreeCADGui
    from FreeCADGui import Workbench
except ImportError:
    FreeCADGui = None
    Workbench = object

from freecad.bendseq.paths import ICONS as _ICON_ROOT

# Registration does not need translation catalogs or formatting helpers.
def tr(*args, **kwargs):
    from freecad.bendseq.ui.localization import tr as translate
    return translate(*args, **kwargs)


def interface_language(*args, **kwargs):
    from freecad.bendseq.ui.localization import interface_language as resolve
    return resolve(*args, **kwargs)


# Resolve command implementations only when the user invokes a command.
# FreeCAD discovers workbenches on every GUI startup; importing the entire
# simulator, DXF and tooling UI in this module is unnecessarily expensive.
CMD_PRESSBRAKE_2D = "SMBS_PressBrake2D"
CMD_TOOLING = "SMBS_Tooling"
CMD_DXF_MANUAL = "SMBS_DxfManual"
CMD_LOAD_PART = "SMBS_LoadPart"
CMD_TOOLING_TAB = "SMBS_ToolingTab"
CMD_SEQUENCE_CATALOG = "SMBS_SequenceCatalog"
CMD_BACKGAUGE = "SMBS_Backgauge"
CMD_MANUAL = "SMBS_Manual"
CMD_SETTINGS = "SMBS_Settings"
CMD_FAST = "SMBS_FastSearch"
CMD_INFORMATION = "SMBS_BendInformation"
CMD_ABOUT = "SMBS_About"
CMD_BEND_INSTRUCTIONS_PDF = "SMBS_BendInstructionsPdf"
CMD_AUTO_TOOLING = "SMBS_AutoTooling"
CMD_MESH = "SMBS_MeshCheck"

COMMANDS_MAP = {
    CMD_PRESSBRAKE_2D: ("commands.pressbrake_2d", "PressBrake2DCommand"),
    CMD_DXF_MANUAL: ("integration.dxf_manual", "DxfManualCommand"),
    CMD_LOAD_PART: ("commands.pressbrake_2d", "LoadPartCommand"),
    CMD_TOOLING_TAB: ("commands.pressbrake_2d", "ToolingTabCommand"),
    CMD_SEQUENCE_CATALOG: ("commands.pressbrake_2d", "SequenceCatalogCommand"),
    CMD_BACKGAUGE: ("commands.pressbrake_2d", "BackgaugeCommand"),
    CMD_MANUAL: ("commands.pressbrake_2d", "ManualCommand"),
    CMD_SETTINGS: ("commands.pressbrake_2d", "SettingsCommand"),
    CMD_FAST: ("commands.pressbrake_2d", "FastSearchCommand"),
    CMD_INFORMATION: ("commands.pressbrake_2d", "BendInformationCommand"),
    CMD_ABOUT: ("ui.about", "AboutCommand"),
    CMD_BEND_INSTRUCTIONS_PDF: ("commands.pressbrake_2d", "BendInstructionsPdfCommand"),
    CMD_AUTO_TOOLING: ("commands.pressbrake_2d", "AutoToolingCommand"),
    CMD_MESH: ("commands.pressbrake_2d", "MeshCheckCommand"),
    CMD_TOOLING: ("commands.tooling", "ToolingCommand"),
    "SMBS_SegmentStock": ("commands.tooling", "SegmentStockCommand"),
    "SMBS_VirtualClamps": ("commands.tooling", "VirtualClampsCommand"),
    "SMBS_ToolLayout": ("commands.tooling", "ToolLayoutCommand"),
}


# Command descriptors are small and contain no executable solver imports.
_COMMAND_RESOURCES = {
    "SMBS_PressBrake2D": ("btn_simulation.svg", "simulation", "open_the_coin3d_simulation_and_freecad_tasks_panel"),
    "SMBS_DxfManual": ("btn_dxf_flat_pattern.svg", "dxf_flat_pattern", "assign_angles_to_bend_lines_in_a_dxf_flat"),
    "SMBS_LoadPart": ("btn_part.svg", "part", "load_the_selected_sheetmetal_unfold"),
    "SMBS_ToolingTab": ("btn_tooling.svg", "tooling_ab652d22", "open_simulator_tooling"),
    "SMBS_SequenceCatalog": ("btn_sequences.svg", "sequences", "open_bend_sequences_saved_as_json"),
    "SMBS_Backgauge": ("btn_backgauge.svg", "backgauge", "preview_the_fcstd_backgauge_position_against_the_flat_outline"),
    "SMBS_Manual": ("btn_sequence_checks.svg", "sequence_and_checks", "set_the_bend_order_manually_simulate_or_check_collisions"),
    "SMBS_Settings": ("btn_settings.svg", "settings", "bend_mode_speed_checks_tolerances_and_logging"),
    "SMBS_FastSearch": ("btn_fast.svg", "fast_find_sequences_up_to_30_s", "fast_find_sequences_up_to_30_s"),
    "SMBS_BendInformation": ("btn_information.svg", "information", "information"),
    CMD_ABOUT: ("btn_information.svg", "about_bendseq", "about_bendseq"),
    "SMBS_BendInstructionsPdf": ("btn_bend_plan_pdf.svg", "bend_plan_pdf", "bend_plan_pdf"),
    CMD_AUTO_TOOLING: ("btn_tool_layout.svg", "auto_tooling", "auto_tooling"),
    "SMBS_MeshCheck": ("btn_mesh.svg", "collision_check", "run_mesh"),
    "SMBS_Tooling": ("btn_tooling_library.svg", "tooling_library", "punches_dies_frame_backgauge_and_clamps"),
    "SMBS_SegmentStock": ("btn_segment_inventory.svg", "segment_inventory", "segment_inventory"),
    "SMBS_VirtualClamps": ("btn_virtual_clamps.svg", "virtual_clamps", "virtual_clamps"),
    "SMBS_ToolLayout": ("btn_tool_layout.svg", "calculate_tool_layout", "calculate_tool_layout"),
}


# The toolbar and menu share FreeCAD commands. Use the same gate before
# and after their implementations have been imported.
_PART_ACTIONS = (CMD_TOOLING_TAB, CMD_AUTO_TOOLING, CMD_MESH,
                 CMD_BEND_INSTRUCTIONS_PDF, "SMBS_ToolLayout", CMD_FAST)
_PART_COMMANDS = frozenset((*_PART_ACTIONS, CMD_SEQUENCE_CATALOG, CMD_BACKGAUGE,
                            CMD_MANUAL, CMD_SETTINGS, CMD_INFORMATION))


def _refresh_part_actions():
    """FreeCAD can defer painting the new IsActive state until the next idle poll."""
    api = getattr(FreeCADGui, "Command", None)
    if not callable(getattr(api, "get", None)):
        return
    for name in _PART_ACTIONS:
        if name == CMD_FAST and not is_fast_search_enabled():
            continue
        try:
            command = api.get(name)
            enabled = command.isActive()
            for action in command.getAction():
                action.setEnabled(enabled)
        except (AttributeError, KeyError, TypeError, RuntimeError, ReferenceError):
            # Older hosts may expose only native IsActive polling.
            continue


class _DeferredCommand:
    """Lazy FreeCAD command wrapper with light resource and enablement paths."""

    def __init__(self, command, module, class_name):
        self._command = command
        self._module = module
        self._class_name = class_name
        self._instance = None

    def _resolve(self):
        if self._instance is None:
            from importlib import import_module
            module = import_module("freecad.bendseq." + self._module)
            self._instance = getattr(module, self._class_name)()
        return self._instance

    def GetResources(self):
        from freecad.bendseq.icon_theme import icon_path
        icon, name, tooltip = _COMMAND_RESOURCES[self._command]
        return {
            "Pixmap": str(icon_path(icon)),
            "MenuText": tr(name),
            "ToolTip": tr(tooltip),
        }

    def IsActive(self):
        if self._command == CMD_FAST and not is_fast_search_enabled():
            return False
        # Polling this method must not import the large solver or UI modules.
        if self._command in _PART_COMMANDS:
            import sys
            module = sys.modules.get("freecad.bendseq.commands.pressbrake_2d")
            return bool(module is not None and module._has_loaded_part())
        if self._instance is not None:
            return self._instance.IsActive()
        return True

    def Activated(self):
        if self._command == CMD_FAST and not is_fast_search_enabled():
            return
        result = self._resolve().Activated()
        if self._command in (CMD_PRESSBRAKE_2D, CMD_LOAD_PART, CMD_DXF_MANUAL):
            _refresh_part_actions()
        return result


_REGISTERED_COMMANDS: set[str] = set()


def register_commands() -> None:
    if FreeCADGui is None:
        return
    registered = set(FreeCADGui.listCommands()) if hasattr(FreeCADGui, "listCommands") else set()
    for name, (module, class_name) in COMMANDS_MAP.items():
        if name == CMD_FAST and not is_fast_search_enabled():
            continue
        if name in registered or name in _REGISTERED_COMMANDS:
            _REGISTERED_COMMANDS.add(name)
            continue
        # Do not swallow registration errors: broken installations must fail visibly.
        FreeCADGui.addCommand(name, _DeferredCommand(name, module, class_name))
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
    """Show the preliminary-use popup once per session by default."""
    global _DISCLAIMER_ACKNOWLEDGED
    if _DISCLAIMER_ACKNOWLEDGED:
        return
    from .ui.workbench_preferences import manufacturing_popup_hidden
    if manufacturing_popup_hidden():
        return
    try:
        from PySide import QtWidgets
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        title = "SMBS BendSeq — " + tr("warning")
        message = tr("manufacturing_notice")
        QtWidgets.QMessageBox.warning(None, title, message)
        _DISCLAIMER_ACKNOWLEDGED = True
    except Exception:
        try:
            import FreeCAD as App
            App.Console.PrintWarning(
                "SMBS BendSeq: preliminary-use only; independently verify all "
                "outputs with a qualified specialist before manufacturing.\n"
            )
        except Exception:
            pass


def _sync_nxt_layouts(layouts, enabled):
    """Keep one FAST next to Auto Tooling or let Nxt use the live toolbar."""
    from dataclasses import replace
    changed = False
    for name in ("SMBSWorkbench", getattr(layouts, "SHARED", "*")):
        layout = layouts.load(name)
        if layout is None:
            continue
        areas = {}
        for area, tokens in layout.areas.items():
            kept = []
            for token in tokens:
                if token == CMD_FAST:
                    continue
                if isinstance(token, dict) and CMD_FAST in token.get("members", ()):
                    members = [key for key in token["members"] if key != CMD_FAST]
                    if not members:
                        continue
                    token = dict(token, members=members)
                kept.append(token)
            areas[area] = kept
        removed = [key for key in layout.removed if key != CMD_FAST]
        if enabled and name == "SMBSWorkbench":
            for tokens in areas.values():
                if CMD_AUTO_TOOLING in tokens:
                    tokens.insert(tokens.index(CMD_AUTO_TOOLING), CMD_FAST)
                    break
        if not enabled and (areas != layout.areas or CMD_FAST in layout.removed):
            removed.append(CMD_FAST)
        if areas != layout.areas or removed != layout.removed:
            layouts.save(name, replace(layout, areas=areas, removed=removed))
            changed = True
    return changed


def _sync_nxt_fast():
    # Nxt is optional. Only interact with an already loaded toolbar service.
    import sys
    for prefix in ("freecad.nxt", "nxt"):
        layouts = sys.modules.get(prefix + ".toolbars.layouts")
        if layouts is None:
            continue
        try:
            if _sync_nxt_layouts(layouts, is_fast_search_enabled()):
                services = sys.modules.get(prefix + ".app.services")
                strip = getattr(services.instance(), "_tool_strip", None) if services else None
                if strip is not None:
                    strip.bridge.schedule()
        except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
            # Incompatible Nxt versions must not prevent workbench activation.
            continue


def _sync_fast_actions():
    """FreeCAD can restore QAction instances after building the workbench."""
    if FreeCADGui is None or not hasattr(FreeCADGui, "getMainWindow"):
        return
    try:
        from PySide import QtWidgets
    except ImportError:
        from PySide import QtGui as QtWidgets
    window = FreeCADGui.getMainWindow()
    if window is None:
        return
    _sync_nxt_fast()
    captions = {
        tr("fast_find_sequences_up_to_30_s"),
        tr("fast_find_sequences_up_to_30_s", language="ru"),
        tr("fast_find_sequences_up_to_30_s", language="en"),
    }
    # Restored actions may belong to a command group outside the window
    # and have no objectName. Detach them from their actual containers.
    enabled = is_fast_search_enabled()
    candidates = []
    menu_fast = None
    for kind in (QtWidgets.QToolBar, QtWidgets.QMenu, QtWidgets.QMenuBar):
        for container in window.findChildren(kind):
            for action in container.actions():
                label = action.text().split("\t", 1)[0].replace("&", "").strip()
                if action.objectName() == CMD_FAST or label in captions:
                    if enabled and kind == QtWidgets.QToolBar:
                        candidates.append((container, action))
                    elif (enabled and kind == QtWidgets.QMenu
                          and container.title().replace("&", "") == SMBSWorkbench.MenuText
                          and menu_fast is None):
                        menu_fast = action
                    else:
                        container.removeAction(action)
    if menu_fast is not None:
        menu_fast.setVisible(True)
    if candidates:
        # Prefer the registered action on the actual simulator toolbar.
        candidates.sort(key=lambda pair: (
            pair[1].objectName() == CMD_FAST,
            any(a.objectName() == CMD_AUTO_TOOLING for a in pair[0].actions()),
        ), reverse=True)
        candidates[0][1].setVisible(True)
        for container, action in candidates[1:]:
            container.removeAction(action)


class SMBSWorkbench(Workbench):
    MenuText = "PressBrakeSim"
    ToolTip = "SheetMetal press-brake bending preview and tooling"
    Icon = str(_ICON_ROOT / "gui_workbench.svg")

    def Initialize(self) -> None:
        register_commands()
        # Use the same command IDs on both surfaces, including optional FAST.
        # Menu users get the same workflow without needing the toolbar.
        toolbar = [
            CMD_DXF_MANUAL, CMD_PRESSBRAKE_2D, CMD_TOOLING_TAB, "Separator",
            *([CMD_FAST] if is_fast_search_enabled() else []),
            CMD_AUTO_TOOLING, CMD_MESH, CMD_BEND_INSTRUCTIONS_PDF,
        ]
        menu = [*toolbar, "Separator", "SMBS_ToolLayout", "Separator", CMD_ABOUT]
        self.appendMenu(self.MenuText, menu)
        self.appendToolbar(self.MenuText, toolbar)

    def Activated(self) -> None:
        if is_debug_enabled():
            from freecad.bendseq.core.kinematics2d.developer_debug_log import set_debug_log_enabled
            debug_started = set_debug_log_enabled(True)
            # Restore optional probes only for an already loaded workspace.
            import sys
            command_module = sys.modules.get("freecad.bendseq.commands.pressbrake_2d")
            if debug_started and command_module is not None:
                from freecad.bendseq.ui.lifecycle_debug import install
                if command_module.get_workspace_widget() is not None:
                    core, _, widgets = command_module._qt()
                    install(core, widgets)
        _show_manufacturing_disclaimer()
        # FreeCAD owns toolbar icon size, text style, visibility and placement.
        if FreeCADGui is None:
            return
        from PySide import QtCore
        _sync_fast_actions()
        QtCore.QTimer.singleShot(0, _sync_fast_actions)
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
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, lambda: self._resume_saved_document(name))

    def _resume_saved_document(self, name):
        if getattr(self, "_smbs_open_observer", None) is None:
            return
        import FreeCAD as App
        try:
            document = App.getDocument(name)
            active = getattr(App, "ActiveDocument", None)
            if (document is None or active is None
                    or getattr(active, "Name", None) != name
                    or document.getObject("SMBS_Data") is None):
                return
        except (NameError, RuntimeError, ReferenceError):
            # A document may be closed before the queued resume runs.
            return
        # The marker is only a cheap gate. The reader still validates the payload.
        from freecad.bendseq.commands.pressbrake_2d import (
            get_workspace_widget, saved_session_unfold_selection,
        )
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
                _refresh_part_actions()
            except Exception as exc:
                App.Console.PrintWarning(
                    tr("smbs_fcstd_automatic_restoration_failed_n", error=exc)
                )

    def Deactivated(self) -> None:
        if is_debug_enabled():
            from freecad.bendseq.core.kinematics2d.developer_debug_log import set_debug_log_enabled
            set_debug_log_enabled(False)
        # Never leave QApplication-wide hooks in other FreeCAD workbenches.
        import sys
        lifecycle = sys.modules.get("freecad.bendseq.ui.lifecycle_debug")
        if lifecycle is not None:
            lifecycle.uninstall()
        observer = getattr(self, "_smbs_open_observer", None)
        self._smbs_open_observer = None
        if observer is not None:
            import FreeCAD as App
            App.removeDocumentObserver(observer)

    def GetClassName(self) -> str:
        return "Gui::PythonWorkbench"


if FreeCADGui is not None and hasattr(FreeCADGui, "addWorkbench"):
    if "SMBSWorkbench" not in (FreeCADGui.listWorkbenches() if hasattr(FreeCADGui, "listWorkbenches") else {}):
        # Register FreeCAD-native resources without importing simulator modules.
        FreeCADGui.addIconPath(str(_ICON_ROOT))
        FreeCADGui.addLanguagePath(str(_ICON_ROOT.parent / "translations"))
        FreeCADGui.updateLocale()
        FreeCADGui.addWorkbench(SMBSWorkbench())
        from freecad.bendseq.ui.mesh_preferences import CollisionPreferences
        from freecad.bendseq.ui.workbench_preferences import GeneralPreferences, SimulationPreferences, PdfPreferences
        for page in (GeneralPreferences, SimulationPreferences, CollisionPreferences, PdfPreferences):
            FreeCADGui.addPreferencePage(page, "BendSeq")
