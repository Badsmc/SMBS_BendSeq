"""FreeCAD command entry points and simulation window activation."""
from __future__ import annotations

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
from .workspace_runtime import (
    _qt,
)
from .part_session import (
    SelectionWarning,
    is_sheetmetal_unfold,
    resolve_selected_unfold,
)
from .workspace_windows import (
    _workspace_is_live,
    get_workspace_widget,
    _selection_snapshot,
    show_workspace_controls,
)


def _has_loaded_part():
    """Enable part-dependent commands only after a session is committed."""
    workspace = get_workspace_widget()
    return bool(workspace is not None and workspace.session is not None)


class PressBrake2DCommand:
    def GetResources(self):
        return {
            "Pixmap": str(_smbs_icon_path("btn_simulation.svg")),
            "MenuText": tr("simulation"),
            "ToolTip": tr("open_the_coin3d_simulation_and_freecad_tasks_panel"),
        }

    def IsActive(self):
        return True

    def Activated(self, *, document=None, selection=None):
        import FreeCADGui as Gui
        if document is None:
            doc, selected = _selection_snapshot()
        else:
            doc = document
            selected = list(selection) if selection is not None else []
        # A toolbar click must never guess from a shape, a previous session
        # or SMBS_Data. Automatic restore passes its verified unfold explicitly.
        if (doc is None or len(selected) != 1
                or not is_sheetmetal_unfold(selected[0])
                or getattr(selected[0], "Document", doc) != doc):
            _, _, widgets = _qt()
            widgets.QMessageBox.warning(
                Gui.getMainWindow(), tr("simulation"),
                tr("select_a_sheetmetal_unfold").rstrip(" :：") + ".",
            )
            return
        self._show(doc, selected)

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
            self._open(mdi, main, QtCore, QtWidgets, doc, selected, active)
        finally:
            if (active is not None and mdi.activeSubWindow() is not active
                    and active in mdi.subWindowList()):
                mdi.setActiveSubWindow(active)

    @staticmethod
    def _load_selected(workspace, doc, selected, main, widgets):
        if not selected:  # Independent library or DXF bootstrap.
            return True
        source = (doc.Name, selected[0].Name)
        if workspace.session is not None and getattr(workspace, "_simulation_source", None) == source:
            return True
        if workspace._task_progress_busy:
            message = tr("stop_the_simulation_or_wait_for_the_check_to")
        else:
            workspace.load_part(selection=selected, document=doc)
            # A failed load deliberately retains the last valid session. Do
            # not present that part as the newly selected unfold.
            if workspace.session is not None and workspace._simulation_source == source:
                return True
            message = workspace.status.text()
        widgets.QMessageBox.warning(main, tr("simulation"), message)
        return False

    def _open(self, mdi, main, QtCore, QtWidgets, doc, selected, active):
        name = "SMBS_PressBrake2D_Workspace"
        existing = next(
            (win for win in mdi.subWindowList() if win.objectName() == name),
            None,
        )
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
                mdi.removeSubWindow(existing)
                existing.hide()
                existing.deleteLater()
                existing = None
        if existing is not None:
            # A hidden-but-live MDI workspace can be brought back without
            # discarding the operator's unsaved order and per-operation poses.
            if active is None:
                existing.show()
                mdi.setActiveSubWindow(existing)
            if not self._load_selected(workspace, doc, selected, main, QtWidgets):
                return
            # Leave an in-progress specialist form (e.g. pre-bend) intact.
            show_workspace_controls(workspace, tab=None if workspace._task_stack.currentIndex() >= 2 else 1)
            if active is not None:
                workspace._update_3d_preview(force=True)
            else:
                workspace._open_coin_preview()
            return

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
        widget._mdi_lifetime_guard = WorkspaceLifetimeGuard(main)
        window.installEventFilter(widget._mdi_lifetime_guard)
        widget.installEventFilter(widget._mdi_lifetime_guard)
        widget._mdi_window = window
        window.setWidget(widget)
        mdi.addSubWindow(window)
        window.resize(1000, 720)
        window.show()
        if active is None:
            mdi.setActiveSubWindow(window)
        # A valid selected part must be loaded BEFORE handing the control
        # widgets to the native Tasks pane. Previously the empty-state
        # panel could appear first and remain visually blank on macOS.
        if not self._load_selected(widget, doc, selected, main, QtWidgets):
            window.close()
            return
        show_workspace_controls(widget, tab=1)
        if active is None:
            widget._open_coin_preview()
        else:
            widget._update_3d_preview(force=True)


class LoadPartCommand:
    def GetResources(self):
        return {
            "Pixmap": str(_smbs_icon_path("btn_part.svg")),
            "MenuText": tr("part"),
            "ToolTip": tr("load_the_selected_sheetmetal_unfold"),
        }

    def IsActive(self):
        # The Detail section must remain accessible before a part is selected.
        return True

    def Activated(self):
        import FreeCAD as App
        import FreeCADGui as Gui
        doc, selection = _selection_snapshot()
        try:
            unfold = resolve_selected_unfold(doc, selection)
        except (SelectionWarning, AttributeError, TypeError, ValueError) as exc:
            message = tr("select_a_sheetmetal_unfold") + str(exc)
            App.Console.PrintWarning(message + "\\n")
            # Feedback must remain visible with FreeCAD's Report View hidden.
            _QtCore, _QtGui, QtWidgets = _qt()
            QtWidgets.QMessageBox.information(
                Gui.getMainWindow(), tr("smbs_part"), message
            )
            workspace = get_workspace_widget()
            if workspace is not None:
                workspace.status.setText(message)
            return

        workspace = get_workspace_widget()
        if workspace is None:
            # Bootstrap the viewer only AFTER validating the selection.
            # PressBrake2DCommand loads this same valid selection once.
            PressBrake2DCommand().Activated(document=doc, selection=[doc.getObject(unfold)])
            workspace = get_workspace_widget()
        else:
            workspace.load_part(selection=selection, document=doc)
        if workspace is None or workspace.session is None:
            App.Console.PrintWarning(tr("smbs_no_part_loaded_n"))
            return
        show_workspace_controls(workspace, tab=1)
        Gui.updateGui()


def _open_or_reuse_workspace():
    """Only commands that can open a missing workspace use this path."""
    workspace = get_workspace_widget()
    if workspace is None:
        PressBrake2DCommand().Activated()
        workspace = get_workspace_widget()
    return workspace


class ToolingTabCommand:
    def GetResources(self):
        return {
            "Pixmap": str(_smbs_icon_path("btn_tooling.svg")),
            "MenuText": tr("tooling_ab652d22"),
            "ToolTip": tr("open_simulator_tooling"),
        }

    def IsActive(self):
        return _has_loaded_part()

    def Activated(self):
        workspace = _open_or_reuse_workspace()
        if workspace is not None and workspace.session is not None:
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
        return _has_loaded_part()

    def Activated(self):
        workspace = _open_or_reuse_workspace()
        if workspace is not None:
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
        workspace = _open_or_reuse_workspace()
        if workspace is not None:
            workspace.open_sequence_catalog_dialog()


class ManualCommand:
    """Enable manual bend-line ordering only after SheetMetal loading."""

    def GetResources(self):
        return {
            "Pixmap": str(_smbs_icon_path("btn_sequence_checks.svg")),
            "MenuText": tr("sequence_and_checks"),
            "ToolTip": tr("set_the_bend_order_manually_simulate_or_check_collisions"),
        }

    def IsActive(self):
        workspace = get_workspace_widget()
        return bool(workspace is not None and workspace.session is not None)

    def Activated(self):
        workspace = get_workspace_widget()
        if workspace is None or workspace.session is None:
            return
        workspace.activate_manual_mode()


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
        workspace = get_workspace_widget()
        if workspace is None or workspace.session is None:
            return
        getattr(workspace, self.method)()


class FastSearchCommand(_WorkspaceActionCommand):
    label = "fast_find_sequences_up_to_30_s"
    method = "_run_fast_sequence_search"
    icon = "btn_fast.svg"

    def IsActive(self):
        return is_fast_search_enabled() and super().IsActive()

    def Activated(self):
        if is_fast_search_enabled():
            return super().Activated()


class BendInformationCommand(_WorkspaceActionCommand):
    label = "information"
    method = "_show_bend_information"
    icon = "btn_information.svg"


class BendInstructionsPdfCommand(_WorkspaceActionCommand):
    label = "bend_plan_pdf"
    method = "_save_bend_instructions_pdf"
    icon = "btn_bend_plan_pdf.svg"


class AutoToolingCommand(_WorkspaceActionCommand):
    label = "auto_tooling"
    method = "_run_auto_tooling"
    icon = "btn_tool_layout.svg"


class MeshCheckCommand(_WorkspaceActionCommand):
    label = "collision_check"
    method = "_open_mesh_menu"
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
        workspace = _open_or_reuse_workspace()
        if workspace is not None:
            workspace.open_settings_dialog()
