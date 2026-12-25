"""MDI workspace lookup, native Tasks ownership and dialog lifecycle."""
from __future__ import annotations

from freecad.bendseq.ui.localization import (
    tr,
)
from freecad.bendseq.icon_theme import (
    set_action_icon,
)
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event,
)
from .workspace_runtime import (
    _qt,
    _warn,
)


class _SMBSNativeTaskPanel:
    """FreeCAD-native Tasks adapter; NOT a custom QDockWidget.

    The authoritative controls, signal connections and press-cycle timer are
    owned by the MDI workspace. Every native Tasks activation gets a fresh
    disposable form which temporarily hosts the *existing* control widgets.
    When FreeCAD closes or replaces this task, we detach those widgets
    BEFORE it can destroy the form; reopening cannot lose the simulation.
    """

    def __init__(self, workspace, form):
        self.workspace = workspace
        self.form = form
        self._form_ref = form
        self._attached = True
        QtCore, _QtGui, _QtWidgets = _qt()
        panel = self

        class LifetimeGuard(QtCore.QObject):
            def eventFilter(self, watched, event):
                # Hide/HideToParent is normal on minimise, tab changes,
                # overlay collapse and document activation. It is NOT close.
                if event.type() == QtCore.QEvent.DeferredDelete:
                    panel._detach(reason="deferred_delete")
                return False

        # FreeCAD may replace Tasks without calling reject()/closed().
        # Rescue reusable controls before their disposable parent is deleted.
        self._lifetime_guard = LifetimeGuard(workspace)
        form.installEventFilter(self._lifetime_guard)
        # TaskDialogPython can synchronously delete its TaskBox (rather than
        # post DeferredDelete). QWidget emits destroyed before deleting its
        # children. Rescue the reusable widgets without touching the dying
        # parent's layout in that callback.
        form.destroyed.connect(self._form_destroyed)
        workspace.destroyed.connect(self._owner_destroyed)

    def _owner_destroyed(self, *_args):
        # The native task may outlive its MDI owner. Do not call back into
        # the dying workspace or retain a live callback to its controls.
        self._attached = False
        self.workspace = None
        try:
            self._form_ref.setEnabled(False)
            self._form_ref.hide()
        except (RuntimeError, ReferenceError):
            pass

    def _form_destroyed(self, *_args):
        self._detach(destroying=True, reason="form_destroyed")

    def owns_active_dialog(self, control):
        """Use FreeCAD 1.1's native TaskDialog content, not mere activeDialog."""
        if not self._attached or self.workspace is None:
            return False
        form = self._form_ref
        if not self.workspace._qt_is_valid(form):
            return False
        try:
            active = control.activeTaskDialog()
            return active is not None and any(
                self.workspace._qt_is_valid(box) and
                (box is form or box.isAncestorOf(form))
                for box in active.getDialogContent()
            )
        except (AttributeError, RuntimeError, ReferenceError):
            return False

    def autoClosedOnTransactionChange(self):
        self._detach(reason="transaction_changed")

    def autoClosedOnDeletedDocument(self):
        self._detach(reason="source_document_deleted")

    @staticmethod
    def bind_native_document(native_dialog, document_name):
        """Associate Tasks with the source FCStd, never the animation view."""
        if native_dialog is None:
            return
        name = str(document_name or "")
        native_dialog.setDocumentName(name)
        native_dialog.setAutoCloseOnTransactionChange(False)
        native_dialog.setAutoCloseOnDeletedDocument(bool(name))

    def getStandardButtons(self):
        # Native Close button: FreeCAD supplies the label, icon and layout.
        _QtCore, _QtGui, QtWidgets = _qt()
        close = QtWidgets.QDialogButtonBox.StandardButton.Close
        return int(getattr(close, "value", close))

    def isAllowedAlterDocument(self):
        return True

    def isAllowedAlterSelection(self):
        # SheetMetal's original unfold may be selected while Tasks is open.
        return True

    def isAllowedAlterView(self):
        return True

    def _detach(self, *, destroying=False, reason="external_close"):
        if not self._attached:
            return
        _desktop_debug_event("TASKS_CLOSE_DETACH", panel="SMBS_NativeTasksRoot",
                             reason=reason, document=getattr(self.workspace, "_smbs_document_name", None))
        self._attached = False
        workspace = self.workspace
        self.workspace = None
        if workspace is None or not workspace._qt_is_valid(workspace):
            return
        # Disconnect the old owner callback and retire its event filter.
        # The workspace can survive many native task open/close cycles.
        try:
            workspace.destroyed.disconnect(self._owner_destroyed)
        except (RuntimeError, ReferenceError, TypeError):
            pass
        guard = self._lifetime_guard
        if workspace._qt_is_valid(guard):
            if not destroying and workspace._qt_is_valid(self._form_ref):
                self._form_ref.removeEventFilter(guard)
            guard.deleteLater()
        # Native FreeCAD owns self.form. Detach all *reusable* children
        # before the TaskDialogPython releases that Qt form.
        # Hidden widgets do not auto-show when reparented on Tasks reopen.
        # Explicitly remove them from the disposable FreeCAD form layout.
        for child in (
            workspace._task_stack, workspace.status,
            workspace.task_progress, workspace._task_status_chip,
            workspace._task_progress_caption, workspace._task_result_icons,
            workspace.mesh_show_collision_btn,
        ):
            if not workspace._qt_is_valid(child):
                continue
            if not destroying:
                old_parent = child.parentWidget()
                old_layout = old_parent.layout() if old_parent is not None and workspace._qt_is_valid(old_parent) else None
                if old_layout is not None:
                    old_layout.removeWidget(child)
            child.setParent(workspace)
            child.hide()
        if getattr(workspace, "_native_task_panel", None) is self:
            workspace._native_task_panel = None
            workspace._task_section_label = None
            if workspace._qt_is_valid(workspace.show_task_panel_btn) and not getattr(workspace,"_closing",False):
                workspace.show_task_panel_btn.show()

    def closed(self):
        # FreeCAD can close Tasks externally when another edit begins.
        self._detach()

    def accept(self):
        self._detach(reason="accepted")
        return True

    def reject(self):
        # FreeCAD TaskView removes the dialog after a successful reject.
        # Avoid a second, re-entrant closeDialog during native teardown.
        self._detach(reason="rejected")
        return True


def _workspace_is_live(workspace):
    """A closed Qt workspace may still exist inside QMdiArea's window list.

    Qt keeps QMdiSubWindow instances when WA_DeleteOnClose is disabled.  A
    previously closed workspace has released its Coin3D viewer and timer, so
    it must never be reused even if its Python wrapper is still accessible.
    """
    if workspace is None or getattr(workspace, "_closing", True):
        return False
    valid = getattr(workspace, "_qt_is_valid", None)
    if not callable(valid):
        return False
    try:
        return bool(valid(workspace))
    except (RuntimeError, ReferenceError):
        return False


def get_workspace_widget():
    """Return an open, valid viewer; ignore Qt MDI windows already closing."""
    import FreeCADGui as Gui
    _QtCore, _QtGui, QtWidgets = _qt()
    main = Gui.getMainWindow()
    mdi = main.findChild(QtWidgets.QMdiArea)
    if mdi is None:
        return None
    for subwindow in main.findChildren(QtWidgets.QMdiSubWindow, "SMBS_PressBrake2D_Workspace"):
        if subwindow.objectName() == "SMBS_PressBrake2D_Workspace":
            try:
                workspace = subwindow.widget()
            except (RuntimeError, ReferenceError):
                continue
            if _workspace_is_live(workspace):
                return workspace
    return None


def _selection_snapshot():
    """Capture active model selection before changing FreeCAD MDI focus."""
    import FreeCAD as App
    import FreeCADGui as Gui
    return getattr(App, "ActiveDocument", None), list(Gui.Selection.getSelection())


def show_workspace_controls(workspace, tab=None):
    """Display ALL SMBS control pages inside the standard FreeCAD Tasks view.

    One native Gui.Control.showDialog is active at a time. No independent dock
    or floating addon-owned dock is created. The MDI contains the Coin3D
    preview and the flat pattern used to select bends.
    """
    import FreeCADGui as Gui
    QtCore, _QtGui, QtWidgets = _qt()
    from freecad.bendseq.ui.pressbrake_theme import OUTER_MARGIN, SECTION_GAP

    if not _workspace_is_live(workspace):
        _desktop_debug_event("TASKS_OPEN_SKIPPED", reason="workspace_closed")
        return None

    if tab is not None and 0 <= int(tab) < workspace._task_stack.count():
        workspace._task_stack.setCurrentIndex(int(tab))
    section = workspace._task_stack.currentWidget()
    # Explicit Manual orientation must update the same live viewer pose.
    # Never borrow an unverified 2D heuristic for native 3D validation.
    cycle = getattr(workspace, "press_cycle", None)
    if (vars(workspace).get("_folding_mode") is None and cycle is not None
            and getattr(workspace, "session", None) is not None
            and hasattr(workspace, "_effective_loading_orientation_map")):
        cycle.loading_orientation_by_bend = (
            workspace._effective_operation_orientation_map()
        )
        if hasattr(workspace, "_rear_frame_for_preview"):
            cycle.loading_rear_frame_for_step = workspace._rear_frame_for_preview
    caption = workspace._task_page_titles.get(section, tr("tasks"))
    header = getattr(workspace, "_task_section_label", None)
    if header is not None:
        header.setText(caption)

    active = bool(Gui.Control.activeDialog())
    panel = getattr(workspace, "_native_task_panel", None)
    if panel is not None and active and panel.owns_active_dialog(Gui.Control):
        _desktop_debug_event(
            "TASKS_SWITCH_SECTION", section=str(caption), index=tab,
        )
        # FreeCAD Tasks already owns this form. Never call showDialog
        # twice or create an extra Qt window simply to switch SMBS pages.
        workspace.show_task_panel_btn.hide()
        workspace._sync_collision_view_button()
        Gui.Control.showTaskView()
        return panel
    if panel is not None and active:
        # Another native task owns the surface. Do not detach or close a
        # potentially suspended SMBS task while another document is active.
        workspace.status.setText(tr("finish_the_current_freecad_task_then_reopen_smbs"))
        return None
    if panel is not None:
        # The old native task disappeared (ESC, other command, Cancel).
        # Drop only its disposable form; preserve the live controls.
        panel.closed()

    if active:
        _desktop_debug_event(
            "TASKS_OPEN_BLOCKED", reason="another_freecad_task_active",
            requested_section=str(caption),
        )
        # Do not close an unrelated FreeCAD Sketcher/PartDesign task and
        # lose its pending edits merely because an SMBS toolbar was clicked.
        message = (
            tr("finish_the_current_freecad_task_then_reopen_smbs")
        )
        workspace.status.setText(message)
        workspace.show_task_panel_btn.show()
        _warn(message)
        return None

    form = QtWidgets.QWidget()
    form.setObjectName("SMBS_NativeTasksRoot")
    form.setWindowTitle("SMBS")
    layout = QtWidgets.QVBoxLayout(form)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)

    from freecad.bendseq.ui.pressbrake_theme import heading
    header = heading(QtWidgets.QLabel(caption, form), page=True)
    header.setObjectName("SMBS_TaskSection")
    header.setContentsMargins(OUTER_MARGIN, SECTION_GAP, OUTER_MARGIN, 0)
    layout.addWidget(header)
    from .plan_recovery import plan_status
    indicator = QtWidgets.QLabel(form)
    indicator.setObjectName("SMBS_PlanStatus")
    indicator.setTextFormat(QtCore.Qt.PlainText)
    indicator.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
    indicator.setContentsMargins(OUTER_MARGIN, 0, OUTER_MARGIN, 0)
    layout.addWidget(indicator)

    def refresh_plan():
        if timer.interval() != 2000:
            timer.setInterval(2000)
        if getattr(workspace, "_closing", False) or not workspace._qt_is_valid(indicator):
            return
        try:
            obj = getattr(workspace, "_activated_unfold", None)
            if obj is None:
                indicator.hide()
                return
            name = "{} / {}".format(obj.Document.Label, obj.Label)
            state = tr(plan_status(workspace))
            value = state + " · " + name
            issue = (getattr(workspace, "_recovery_error", None)
                     or getattr(workspace, "_restore_warning", ""))
            indicator.setToolTip(value + ("\n" + str(issue) if issue else ""))
            indicator.setAccessibleName(value)
            indicator.setText(indicator.fontMetrics().elidedText(
                value, QtCore.Qt.ElideMiddle, max(1, indicator.contentsRect().width())))
            indicator.show()
        except (RuntimeError, ReferenceError, AttributeError):
            indicator.hide()

    timer = QtCore.QTimer(indicator)
    timer.timeout.connect(refresh_plan)
    timer.start(1)
    layout.addWidget(workspace._task_stack)
    workspace._task_section_label = header

    footer = QtWidgets.QFrame(form)
    footer.setObjectName("SMBS_TaskFooter")
    footer_layout = QtWidgets.QVBoxLayout(footer)
    footer_layout.setContentsMargins(OUTER_MARGIN, SECTION_GAP, OUTER_MARGIN, SECTION_GAP)
    footer_layout.setSpacing(SECTION_GAP)
    row = QtWidgets.QHBoxLayout()
    row.addWidget(workspace._task_status_chip)
    row.addStretch(1)
    row.addWidget(workspace._task_result_icons)
    row.addWidget(workspace._task_progress_caption)
    footer_layout.addLayout(row)
    footer_layout.addWidget(workspace.task_progress)
    footer_layout.addWidget(workspace.mesh_show_collision_btn)
    workspace.status.setObjectName("SMBS_StatusLabel")
    workspace.status.setWordWrap(True)
    workspace.status.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
    workspace.status.setMaximumHeight(16777215)
    footer_layout.addWidget(workspace.status)
    layout.addWidget(footer)

    # Closing an earlier native task explicitly hid these live widgets.
    # Qt does not reverse that state when they join a new layout.
    for child in (
        workspace._task_stack, workspace.status,
        workspace.task_progress, workspace._task_status_chip,
        workspace._task_progress_caption, workspace._task_result_icons,
    ):
        child.show()

    from ..ui.pressbrake_theme import theme_surface
    theme_surface(form)
    panel = _SMBSNativeTaskPanel(workspace, form)
    workspace._native_task_panel = panel
    workspace._sync_collision_view_button()
    try:
        # This opens the actual native FreeCAD Tasks tab, not a new dock.
        native_dialog = Gui.Control.showDialog(panel)
        # FreeCAD 1.1 returns its native TaskDialog wrapper. A simulation is
        # not an edit transaction: visibility/undo changes must not close it.
        # Deleting its associated document does require teardown.
        panel.bind_native_document(
            native_dialog, getattr(workspace, "_smbs_document_name", None)
        )
        Gui.Control.showTaskView()
    except Exception:
        panel.closed()
        raise
    workspace._on_task_status_change(workspace.status.text())
    workspace.show_task_panel_btn.hide()
    _desktop_debug_event(
        "TASKS_OPENED", section=str(caption), selected_tab=tab,
        stacked_pages=workspace._task_stack.count(),
    )
    return panel


def activate_task_dialog(workspace, key):
    """Select an existing specialist page, never spawn a second window."""
    widgets = getattr(workspace, "_task_dialogs", {})
    widget = widgets.get(key)
    if widget is None:
        return False
    page = getattr(widget, "_smbs_task_page", widget)
    index = workspace._task_stack.indexOf(page)
    if index < 0:
        widgets.pop(key, None)
        return False
    show_workspace_controls(workspace, tab=index)
    return True


# These pages contain data or callbacks tied to a particular source part.
_PART_TASK_KEYS = (
    "fast_results", "bend_information", "pdf_export", "folding_pdf_export", "folding_machine_profiles", "mesh",
    "tool_assembly", "tooling_priorities", "backgauge", "cycle_config", "catalog", "prebend", "search",
)


def retire_part_tasks(workspace):
    """Discard stale contextual forms after a successful new part load."""
    dialogs = getattr(workspace, "_task_dialogs", {})
    for key in _PART_TASK_KEYS:
        widget = dialogs.get(key)
        if widget is not None and workspace._qt_is_valid(widget):
            widget.reject()
            _desktop_debug_event("SPECIALIST_TASK_RETIRED", key=key)


def embed_task_dialog(workspace, widget, title, key, *, add_close_button=True):
    """Rehost a real QDialog inside the *single* contextual Tasks surface.

    No extra tabs or second simulation panel are created. QDialog signals,
    callbacks and cleanup remain bound to the original controls.
    """
    QtCore, _QtGui, QtWidgets = _qt()
    from freecad.bendseq.ui.pressbrake_theme import (
        OUTER_MARGIN, SECTION_GAP, style_action, style_surface,
    )
    if activate_task_dialog(workspace, key):
        widget.deleteLater()
        return
    stack = workspace._task_stack
    return_page = stack.currentWidget()
    dialogs = getattr(workspace, "_task_dialogs", None)
    if dialogs is None:
        dialogs = {}
        workspace._task_dialogs = dialogs

    widget.setWindowFlags(QtCore.Qt.Widget)
    widget.setMinimumWidth(0)
    widget.setObjectName("SMBS_Task_" + key)
    style_surface(QtWidgets, widget)

    page = QtWidgets.QWidget(stack)
    page.setObjectName("SMBS_EmbeddedPage_" + key)
    page_layout = QtWidgets.QVBoxLayout(page)
    page_layout.setContentsMargins(0, 0, 0, 0)
    page_layout.setSpacing(0)
    # TaskView provides the scroll surface. Keep specialist forms in that
    # native layout rather than creating a second, nested scrollbar.
    page_layout.addWidget(widget)

    close_btn = None
    if add_close_button:
        bottom = QtWidgets.QWidget(page)
        bottom_layout = QtWidgets.QHBoxLayout(bottom)
        bottom_layout.setContentsMargins(
            OUTER_MARGIN, SECTION_GAP // 2, OUTER_MARGIN, SECTION_GAP // 2
        )
        bottom_layout.addStretch(1)
        close_btn = style_action(QtWidgets.QPushButton(tr("close_section")))
        set_action_icon(close_btn, "btn_close_section.svg")
        bottom_layout.addWidget(close_btn)
        page_layout.addWidget(bottom, 0)

    widget._smbs_task_page = page
    index = stack.addWidget(page)
    workspace._task_page_titles[page] = title
    dialogs[key] = widget

    def on_finished(_result):
        i = stack.indexOf(page)
        if i < 0:
            return
        was_current = (stack.currentWidget() is page)
        stack.removeWidget(page)
        workspace._task_page_titles.pop(page, None)
        if dialogs.get(key) is widget:
            del dialogs[key]
        if was_current and not getattr(workspace, "_closing", False):
            fallback = (
                return_page if workspace._qt_is_valid(return_page)
                and stack.indexOf(return_page) >= 0 else stack.widget(0)
            )
            if (getattr(workspace, "_machine_mode", None) == "folding"
                    and fallback is workspace._page_tooling):
                fallback = workspace._page_simulation
            if fallback is not None:
                stack.setCurrentWidget(fallback)
                # Never reopen Tasks just because a hidden specialist form
                # was retired during a part change or workbench switch.
                panel = getattr(workspace, "_native_task_panel", None)
                if panel is not None and panel._attached:
                    import FreeCADGui as Gui
                    if panel.owns_active_dialog(Gui.Control):
                        header = getattr(workspace, "_task_section_label", None)
                        if header is not None and workspace._qt_is_valid(header):
                            header.setText(workspace._task_page_titles.get(fallback, tr("tasks")))
        _desktop_debug_event("SPECIALIST_TASK_CLOSED", key=key, result=int(_result))
        page.deleteLater()

    def on_close():
        # A form may veto closing. Do not delete it in that case.
        if widget.close() and stack.indexOf(page) >= 0:
            on_finished(0)

    widget.finished.connect(on_finished)
    if close_btn is not None:
        close_btn.clicked.connect(on_close)
    workspace._install_automatic_debug_ui_signals(QtWidgets, root=widget)
    _desktop_debug_event(
        "SPECIALIST_TASK_OPENED", key=str(key), title=str(title),
    )
    show_workspace_controls(workspace, tab=index)


def _hide_closed_workspace(workspace):
    """Hide the retained MDI shell after native document activation callbacks.

    Closing the animation document may activate another FreeCAD view while Qt
    is still dispatching Close, leaving our auxiliary MDI shell visible.
    Keep it alive for safe teardown; the next command replaces retired owners.
    """
    window = getattr(workspace, "_mdi_window", None)
    if window is not None and workspace._qt_is_valid(window):
        window.hide()
    workspace.hide()


def close_workspace_controls(workspace):
    """Close only our native Tasks dialog; retain the FCStd and CAD viewer."""
    import FreeCADGui as Gui
    panel = getattr(workspace, "_native_task_panel", None)
    if panel is None:
        return
    # FreeCAD may destroy a TaskPanel form when closing it. Reparent the
    # persistent controls first. The closed() callback is idempotent.
    owns = panel.owns_active_dialog(Gui.Control)
    panel.closed()
    if owns:
        Gui.Control.closeDialog()
    _desktop_debug_event("TASKS_CLOSE_REQUESTED")
