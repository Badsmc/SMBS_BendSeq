"""FreeCAD command entry points and simulation window activation."""
from __future__ import annotations

from .machine_backend import backend
from freecad.bendseq.feature_flags import (
    is_fast_search_enabled,
)
import traceback
from freecad.bendseq.ui.localization import (
    tr,
)
from freecad.bendseq.icon_theme import (
    icon_path as _smbs_icon_path,
)
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event,
    is_debug_log_enabled,
)
from .workspace_runtime import _qt
from .part_session import is_sheetmetal_unfold
from .workspace_windows import (
    _workspace_is_live,
    get_workspace_widget,
    _selection_snapshot,
    show_workspace_controls,
)


def _loaded_workspace():
    """Only expose a committed session, including after selection is cleared."""
    workspace = get_workspace_widget()
    if (workspace is None or workspace.session is None
            or getattr(workspace, "_activating_part", False)):
        return None
    source = getattr(workspace, "_activated_unfold", None)
    if source is not None:
        # A document reopened with the same internal name owns new objects.
        try:
            if source.Document is None or source.Document.getObject(source.Name) != source:
                return None
        except (AttributeError, RuntimeError, ReferenceError):
            return None
    return workspace


def _has_loaded_part():
    return _loaded_workspace() is not None


def _restore_active_window(mdi, active):
    if (active is not None and mdi.activeSubWindow() is not active
            and active in mdi.subWindowList()):
        mdi.setActiveSubWindow(active)


class PressBrake2DCommand:
    """Open simulation controls without consulting the CAD selection."""

    def GetResources(self):
        return {
            "Pixmap": str(_smbs_icon_path("btn_simulation.svg")),
            "MenuText": tr("simulation"),
            "ToolTip": tr("open_the_coin3d_simulation_and_freecad_tasks_panel"),
        }

    def IsActive(self):
        return _has_loaded_part()

    def Activated(self):
        workspace = _loaded_workspace()
        if workspace is None:
            return
        # Opening a view never applies, discards or validates editor drafts.
        # Playback and checks still validate them before starting work.
        viewer = getattr(workspace, "_preview_3d", None)
        native = getattr(viewer, "_native", None)
        if isinstance(native, bool):
            editor = getattr(workspace, "_program_window", None)
            if editor is not None and editor.isVisible():
                editor.close()  # Returns the borrowed tabs and retains both drafts.
            if not native:
                shell = workspace._mdi_window
                shell.show()
                shell.mdiArea().setActiveSubWindow(shell)
            tab = None if workspace._task_stack.currentIndex() >= 2 else 1
            show_workspace_controls(workspace, tab=tab)
            workspace._open_coin_preview()
            return
        # A workspace without a Coin viewer can only refresh its existing view.
        window = workspace._mdi_window
        mdi = window.mdiArea() or window._owner_mdi
        active = mdi.activeSubWindow()
        try:
            if window.mdiArea() is not None and window.isHidden():
                window.show()
            # Preserve a specialist form, e.g. an unfinished pre-bend edit.
            tab = None if workspace._task_stack.currentIndex() >= 2 else 1
            show_workspace_controls(workspace, tab=tab)
            if active is not None:
                workspace._update_3d_preview(force=True)
            else:
                workspace._open_coin_preview()
        finally:
            _restore_active_window(mdi, active)


class ProgramCommand:
    def GetResources(self):
        return dict(Pixmap=str(_smbs_icon_path("btn_program.svg")),
                    MenuText=tr("bend_program"), ToolTip=tr("bend_program_tip"))

    def IsActive(self):
        return _has_loaded_part()

    def Activated(self):
        panel = _loaded_workspace()
        if panel is None or panel._task_progress_busy:
            return
        from ..ui.program_window import open_program
        open_program(panel, *_qt())


class LoadPartCommand:
    """Activate one explicit SheetMetal unfold and restore its saved plan."""

    def GetResources(self):
        return {
            "Pixmap": str(_smbs_icon_path("btn_part.svg")),
            "MenuText": tr("activate_unfold"),
            "ToolTip": tr("activate_unfold_tip"),
        }

    def IsActive(self):
        return True

    def Activated(self):
        import FreeCADGui as Gui
        doc, selected = _selection_snapshot()
        if (doc is None or len(selected) != 1
                or not is_sheetmetal_unfold(selected[0])
                or getattr(selected[0], "Document", doc) != doc):
            _, _, widgets = _qt()
            widgets.QMessageBox.warning(
                Gui.getMainWindow(), tr("activate_unfold"),
                tr("select_a_sheetmetal_unfold").rstrip(" :：") + ".",
            )
            return
        workspace = self._show(doc, selected)
        if workspace is not None:
            name = getattr(selected[0], "Label", selected[0].Name)
            Gui.getMainWindow().statusBar().showMessage(tr("unfold_active", name=name), 5000)

    def open_empty_workspace(self):
        """Bootstrap DXF import or the independent tool library without CAD selection."""
        self._show(None, [])

    def _show(self, doc, selected):
        import FreeCADGui as Gui
        QtCore, _QtGui, QtWidgets = _qt()
        main = Gui.getMainWindow()
        # Lifetime instrumentation is strictly optional and only runs when
        # the user's explicit Debug Log preference is enabled.
        if is_debug_log_enabled():
            from freecad.bendseq.ui.lifecycle_debug import install
            install(QtCore, QtWidgets)
        mdi = main.findChild(QtWidgets.QMdiArea)
        if mdi is None:
            raise RuntimeError("FreeCAD MDI area was not found")

        # The sequence editor is an auxiliary MDI window. Opening the
        # simulation controls must not take focus from the active drawing
        # or native animation, even if FreeCAD creates a new document.
        active = mdi.activeSubWindow()
        try:
            return self._open(mdi, main, QtCore, QtWidgets, doc, selected)
        finally:
            _restore_active_window(mdi, active)

    @staticmethod
    def _load_selected(workspace, doc, selected, main, widgets):
        if not selected:  # Independent library or DXF bootstrap.
            return True
        source = (doc.Name, selected[0].Name)
        if (workspace.session is not None
                and getattr(workspace, "_activated_unfold", None) == selected[0]
                and workspace._simulation_source == source):
            return True
        if workspace._task_progress_busy or getattr(workspace, "_activating_part", False):
            message = tr("stop_the_simulation_or_wait_for_the_check_to")
        else:
            workspace._activating_part = True
            try:
                workspace.load_part(selection=selected, document=doc)
            finally:
                workspace._activating_part = False
            # A failed load deliberately retains the last valid session. Do
            # not present that part as the newly selected unfold.
            if (workspace.session is not None and workspace._simulation_source == source
                    and workspace._activated_unfold == selected[0]):
                # Activation does not open Tasks, so partial restoration must
                # be visible here even when the status label is hidden.
                warning = getattr(workspace, "_restore_warning", "")
                if warning:
                    widgets.QMessageBox.warning(main, tr("activate_unfold"), warning)
                return True
            message = workspace.status.text()
        widgets.QMessageBox.warning(main, tr("activate_unfold"), message)
        return False

    def _open(self, mdi, main, QtCore, QtWidgets, doc, selected):
        name = "SMBS_PressBrake2D_Workspace"
        existing = main.findChild(QtWidgets.QMdiSubWindow, name)
        if existing is not None:
            try:
                workspace = existing.widget()
            except (RuntimeError, ReferenceError):
                workspace = None
            if not _workspace_is_live(workspace):
                # Closing the MDI window can leave a valid but retired widget
                # behind (WA_DeleteOnClose=False). Never reuse its stopped
                # timer, detached Tasks or released Coin scene.
                _desktop_debug_event(
                    "WORKSPACE_STALE_REPLACED",
                    closing=getattr(workspace, "_closing", None),
                )
                if existing.mdiArea() is not None:
                    mdi.removeSubWindow(existing)
                existing.setObjectName("")
                existing.hide()
                existing.deleteLater()
                existing = None
        if existing is not None:
            if self._load_selected(workspace, doc, selected, main, QtWidgets):
                return workspace
            return None

        # Import only on first creation, after command registration.
        from .pressbrake_2d import _PreviewPanel
        widget = _PreviewPanel()
        class WorkspaceSubWindow(QtWidgets.QMdiSubWindow):
            def closeEvent(self, event):
                # QMdiSubWindow dispatches Close to its child first. Native
                # FreeCAD activation during that callback can re-show the shell.
                # Finalise visibility AFTER the MDI base handler returns.
                super().closeEvent(event)
                if widget._closing:
                    self.hide()
                    event.accept()
                    if not getattr(self, "_retirement_scheduled", False):
                        self._retirement_scheduled = True
                        # Hidden subwindows remain tabs in Qt's tabbed MDI.
                        # Remove the shell after the Close dispatch unwinds;
                        # deleting it inside the native handler is unsafe.
                        QtCore.QTimer.singleShot(0, self._retire)
                    _desktop_debug_event("WORKSPACE_MDI_CLOSE_COMPLETED",
                                         visible=self.isVisible())

            def _retire(self):
                if self.mdiArea() is not None:
                    mdi.removeSubWindow(self)
                self.hide()
                self.deleteLater()
                _desktop_debug_event("WORKSPACE_MDI_REMOVED")

        window = WorkspaceSubWindow()
        window.setObjectName(name)
        window.setWindowTitle("PressBrakeSim — Coin3D")
        # This is an auxiliary MDI view, not a FreeCAD document view.
        # Native view activation must not dispose its live simulation owner.
        window.setAttribute(QtCore.Qt.WA_DeleteOnClose, False)
        class WorkspaceLifetimeGuard(QtCore.QObject):
            def eventFilter(self, watched, event):
                if event.type() == QtCore.QEvent.DeferredDelete and not widget._closing:
                    _desktop_debug_event(
                        "WORKSPACE_UNEXPECTED_DELETE_BLOCKED",
                        object_name=watched.objectName(),
                        stack=traceback.format_stack(limit=24) if is_debug_log_enabled() else None,
                    )
                    return True
                return False
        # The filter closes over this workspace. Parenting it to the FreeCAD
        # main window kept every retired panel (and its CAD session) alive
        # until FreeCAD itself exited. Retire the filter with its MDI shell.
        widget._mdi_lifetime_guard = WorkspaceLifetimeGuard(window)
        widget._mdi_lifetime_guard.setObjectName("BendSeq_WorkspaceLifetimeGuard")
        window.installEventFilter(widget._mdi_lifetime_guard)
        widget.installEventFilter(widget._mdi_lifetime_guard)
        widget._mdi_window = window
        window.setWidget(widget)
        native = getattr(getattr(widget, "_preview_3d", None), "_native", False)
        if native:
            # Retain the session owner without registering a third FreeCAD tab.
            window._owner_mdi = mdi
            window.setParent(main)
            window.hide()
        else:
            mdi.addSubWindow(window)
            # On Qt6/Windows a newly added tab can become active on the
            # following event turn even before Simulation is requested.
            if selected:window.hide()
        window.resize(1000, 720)
        if not self._load_selected(widget, doc, selected, main, QtWidgets):
            window.close()
            return None
        if not selected and not native:
            window.show()
        return widget


class ToolingTabCommand:
    def GetResources(self):
        return {
            "Pixmap": str(_smbs_icon_path("btn_tooling.svg")),
            "MenuText": tr("tooling_ab652d22"),
            "ToolTip": tr("open_simulator_tooling"),
        }

    def IsActive(self):
        workspace = _loaded_workspace()
        return workspace is not None and vars(workspace).get("_machine_mode", "cnc") in ("cnc", "folding")

    def Activated(self):
        workspace = _loaded_workspace()
        if workspace is not None and vars(workspace).get("_machine_mode", "cnc") in ("cnc", "folding"):
            workspace.open_tooling_settings_dialog()


class BackgaugeCommand:
    """Configure explicit backgauge stop geometry and per-bend targets."""
    def GetResources(self):
        return {
            "Pixmap": str(_smbs_icon_path("btn_backgauge.svg")),
            "MenuText": tr("backgauge"),
            "ToolTip": tr("preview_the_fcstd_backgauge_position_against_the_flat_outline"),
        }

    def IsActive(self):
        return _has_loaded_part() and backend(_loaded_workspace()).supports_backgauge

    def Activated(self):
        workspace = _loaded_workspace()
        if workspace is not None and backend(workspace).supports_backgauge:
            workspace.open_backgauge_dialog()


class SequenceCatalogCommand:
    """Open saved sequence collection, without spawning a second simulator."""
    def GetResources(self):
        return {
            "Pixmap": str(_smbs_icon_path("btn_sequences.svg")),
            "MenuText": tr("sequences"),
            "ToolTip": tr("open_bend_sequences_saved_as_json"),
        }

    def IsActive(self):
        return _has_loaded_part()

    def Activated(self):
        workspace = _loaded_workspace()
        if workspace is not None:
            workspace.open_sequence_catalog_dialog()


ManualCommand = ProgramCommand


class _WorkspaceActionCommand:
    """Expose an existing simulation action in the native FreeCAD toolbar."""

    label = ""
    method = ""
    icon = "btn_check_and_show.svg"

    def GetResources(self):
        return {"Pixmap": str(_smbs_icon_path(self.icon)), "MenuText": tr(self.label),
                "ToolTip": tr(self.label)}

    def IsActive(self):
        return _has_loaded_part()

    def Activated(self):
        workspace = _loaded_workspace()
        if workspace is None:
            return
        getattr(workspace, self.method)()


class FastSearchCommand(_WorkspaceActionCommand):
    label = "fast_find_sequences_up_to_30_s"
    method = "_run_fast_sequence_search"
    icon = "btn_fast.svg"

    def IsActive(self):
        return is_fast_search_enabled() and super().IsActive() and backend(_loaded_workspace()).supports_search

    def Activated(self):
        if self.IsActive():
            return super().Activated()


class BendInformationCommand(_WorkspaceActionCommand):
    label = "information"
    method = "_show_bend_information"
    icon = "btn_information.svg"


    def IsActive(self):
        return super().IsActive() and backend(_loaded_workspace()).supports_press_info

    def Activated(self):
        if self.IsActive():return super().Activated()


class BendInstructionsPdfCommand(_WorkspaceActionCommand):
    label = "bend_plan_pdf"
    method = "_save_bend_instructions_pdf"
    icon = "btn_bend_plan_pdf.svg"


class ToolingPrioritiesCommand(_WorkspaceActionCommand):
    label = "tooling_priorities"
    method = "_open_tooling_priorities"
    icon = "btn_priorities.svg"


class AutoToolingCommand(_WorkspaceActionCommand):
    label = "auto_tooling"
    method = "_run_auto_tooling"
    icon = "btn_tool_layout.svg"


class MeshCheckCommand(_WorkspaceActionCommand):
    label = "collision_check"
    method = "_run_mesh_sequence_check"
    icon = "btn_mesh.svg"


class SettingsCommand:
    """Open all simulation, machine and diagnostic settings."""

    def GetResources(self):
        return {
            "Pixmap": str(_smbs_icon_path("btn_settings.svg")),
            "MenuText": tr("settings"),
            "ToolTip": tr("bend_mode_speed_checks_tolerances_and_logging"),
        }

    def IsActive(self):
        return _has_loaded_part()

    def Activated(self):
        workspace = _loaded_workspace()
        if workspace is not None:
            workspace.open_settings_dialog()
