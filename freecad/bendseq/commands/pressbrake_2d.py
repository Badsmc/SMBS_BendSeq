"""PressBrakeSim manual SheetMetal simulation in Coin3D.

Uses the existing SheetMetal extraction and FoldState geometry:
  sheetmetal_unfold_reader.read_unfold
  -> panel_builder.build_panels
  -> panel_graph.graph_from_panel_build
  -> panel_kinematics.FoldState (with explicit BendZone)
"""
from __future__ import annotations

from freecad.bendseq.feature_flags import is_fast_search_enabled

import hashlib
import importlib
import os
import sys
import time
import traceback
import weakref
from dataclasses import dataclass, field, replace
from pathlib import Path

from freecad.bendseq.ui.native_preferences import NativePreferences
from freecad.bendseq.ui.localization import interface_language, tr, tr_message
from freecad.bendseq.icon_theme import icon_path as _smbs_icon_path
from freecad.bendseq.icon_theme import set_action_icon

from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event,
    is_debug_log_enabled,
)
from freecad.bendseq.core.kinematics2d.fold_sequence import (
    BendSequenceController,
    PlaybackStatus,
    SequenceError,
)
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
from freecad.bendseq.core.kinematics2d.staged_orientation import (
    expanded_operation_orientations, reverse_axis_for_operation,
)
from freecad.bendseq.core.kinematics2d.panel_graph import PanelGraph, graph_from_panel_build
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState, KinematicsError
from freecad.bendseq.core.kinematics2d.press_cycle import (
    ContactBoundaryKind,
    CycleConfig,
    CycleExecutionMode,
    CyclePhase,
    PressCycleController,
    PressCycleError,
    WorkpieceOrientationStatus,
)
from freecad.bendseq.core.kinematics2d.tooling_assembly import has_native_sections
from freecad.bendseq.core.kinematics2d.workpiece_placement_3d import WorkpiecePlacement3D
from freecad.bendseq.core.kinematics2d.machine_pose_contract import compute_machine_pose
from freecad.bendseq.core.kinematics2d.workpiece_pose_2d import WorkpiecePoseError
from freecad.bendseq.core.kinematics2d.tooling_25d import (
    DEFAULT_INITIAL_PUNCH_CLEARANCE_MM,
    NOT_SPECIFIED,
    ToolingSetup2D,
    ToolLibrary25D,
)

_SLIDER_SCALE = 10  # 0.1 degree slider resolution
_LOADING_ORIENTATION_COLUMN = 2


class _SMBSFCStdSaveObserver:
    """Watch Ctrl+S on the bound document, without a second save path.

    FreeCAD's slotStartSaveDocument runs before the native FCStd serializer.
    This observer MUST NOT call document.save(), or it would recurse.
    """

    def __init__(self, workspace):
        self._panel_ref = weakref.ref(workspace)

    def slotStartSaveDocument(self, document, filename):
        panel = self._panel_ref()
        if panel is None or panel.session is None:
            return
        if str(getattr(document, "Name", "")) != str(
            getattr(panel, "_smbs_document_name", "")
        ):
            return
        if not getattr(panel, "_smbs_allow_auto_embed", False):
            reason = getattr(panel, "_smbs_auto_embed_error", "")
            if reason:
                message = tr("smbs_json_was_not_embedded_in_the_fcstd", error=reason)
                _warn(message)
                panel.status.setText(message)
            return
        try:
            panel._write_embedded_smbs_json(document)
        except Exception as exc:
            # Never corrupt or abort the user's CAD document save.
            message = tr("smbs_json_was_not_embedded_in_the_fcstd", error=exc)
            _error(message + "\n" + traceback.format_exc())
            panel.status.setText(message)



def _tooling_status_text(setup):
    """Present headless tooling status in the FreeCAD interface language."""
    geometry = {
        "NONE": tr("none_selected"),
        "INVALID": tr("invalid"),
        "NEEDS_ALIGNMENT": tr("needs_alignment"),
        "IMPORTED": tr("imported"),
        "VERIFIED": tr("verified"),
    }.get(setup.geometry_status_summary(), setup.geometry_status_summary())
    result = tr(
        "punch_die_geometry_collision_not_checked",
        punch=setup.punch.name if setup.punch is not None else "—",
        die=setup.die.name if setup.die is not None else "—",
        geometry=geometry,
    )
    if setup.match_active_bend_length:
        length = (tr("mm_94cbf584", length=setup.active_bend_length_mm)
                  if setup.active_bend_length_mm else tr("active_bend"))
        result += tr("tool_length_virtual", length=length)
    return result


def _pressbrake_user_data_directory():
    """Platform-specific writable diagnostics home, not the plugin checkout.

    FreeCAD installations may be under Program Files, a read-only AppImage,
    or a macOS .app bundle. Traces must never depend on repository permissions.
    """
    from freecad.bendseq.paths import freecad_user_directory
    return freecad_user_directory()


def _qt():
    """Return QtCore, QtGui, QtWidgets for FreeCAD-supported bindings."""
    try:
        # FreeCAD 1.x exposes a PySide compatibility shim. On Qt6 it has
        # QtWidgets separately; on older PySide/Qt4 widgets live in QtGui.
        from PySide import QtCore, QtGui
        try:
            from PySide import QtWidgets
        except ImportError:
            QtWidgets = QtGui
        return QtCore, QtGui, QtWidgets
    except ImportError:
        try:
            from PySide2 import QtCore, QtGui, QtWidgets
            return QtCore, QtGui, QtWidgets
        except ImportError:
            from PySide6 import QtCore, QtGui, QtWidgets
            return QtCore, QtGui, QtWidgets


def _qt_validity_check(qt_core):
    """Resolve the binding from the Qt runtime, including FreeCAD's PySide alias."""
    qt_major = qt_core.qVersion().partition(".")[0]
    module = {"5": "shiboken2", "6": "shiboken6"}.get(qt_major)
    if module:
        try:
            return importlib.import_module(module).isValid
        except (ImportError, AttributeError):
            pass

    def is_valid(obj):
        if obj is None:
            return False
        try:
            obj.signalsBlocked()
        except RuntimeError:
            return False
        return True

    return is_valid


def _log(message):
    """Write normal diagnostics to the ONE Desktop JSON, not a second .log."""
    _desktop_debug_event("FREECAD_INFO", message=str(message))


def _warn(message):
    """Log warning without FreeCAD's potentially reentrant NotificationArea."""
    _desktop_debug_event("FREECAD_WARNING", message=str(message))


def _error(message):
    """Log traceback or error in the ONE Desktop debug JSON."""
    _desktop_debug_event("FREECAD_ERROR", message=str(message))


def get_runtime_git_info() -> dict:
    """Return actual module path, repository root, git branch, and git commit hash."""
    import subprocess

    mod_path = Path(__file__).resolve()
    from freecad.bendseq.paths import REPOSITORY
    repo_root = REPOSITORY
    branch = "UNKNOWN"
    commit = "UNKNOWN"
    try:
        branch = subprocess.check_output(
            ["git", "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        ).strip()
        commit = subprocess.check_output(
            ["git", "-C", str(repo_root), "rev-parse", "--short=12", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        ).strip()
    except Exception:
        pass
    # ZIP installs lack .git, therefore git_commit=UNKNOWN is expected.
    # Hash the actual Mod tree and record an unambiguous identity of the
    # source implementation instead of guessing it matches GitHub HEAD.
    try:
        from freecad.bendseq.core.kinematics2d.runtime_build_identity import (
            runtime_source_fingerprint,
        )
        source_identity = runtime_source_fingerprint(repo_root)
    except Exception as exc:
        source_identity = {
            "schema_version": "smbs.runtime_source_sha256.v1",
            "error_type": type(exc).__name__,
            "required_source_files_present": False,
            "composite_source_sha256": None,
        }
    loaded_modules = {}
    for name in (
        "freecad.bendseq.core.kinematics2d.manual_physical_validation",
        "freecad.bendseq.core.kinematics2d.native_collision_3d",
        "freecad.bendseq.core.kinematics2d.motion_trajectory_3d",
    ):
        module = sys.modules.get(name)
        loaded_modules[name] = (
            str(Path(module.__file__).resolve())
            if module is not None and getattr(module, "__file__", None)
            else None
        )
    from freecad.bendseq.startup_diagnostics import startup_snapshot
    return {
        "startup": startup_snapshot(repo_root),
        "module_file": str(mod_path),
        "repo_root": str(repo_root),
        "git_branch": branch,
        "git_commit": commit,
        "installed_source_identity": source_identity,
        "loaded_native_module_origins_at_start": loaded_modules,
    }


class SelectionWarning(RuntimeError):
    """Expected user-selection or document precondition warning (no traceback)."""


def validate_selection_preconditions(doc, selection) -> list:
    """Validate that an active FreeCAD document and a non-empty selection exist.

    Raises SelectionWarning if preconditions are not met before any geometry
    pipeline, unfold reading, or scene update is invoked.
    """
    sel_list = list(selection) if selection else []
    if doc is None and sel_list:
        doc = getattr(sel_list[0], "Document", None)
    if doc is None:
        raise SelectionWarning(
            tr("no_freecad_document_is_open_open_a_sheet_metal")
        )
    if not sel_list:
        raise SelectionWarning(
            tr("no_part_selected_select_a_sheet_metal_body_bend")
        )
    return sel_list


def execute_load_part(
    current_session: LoadedPartSession | None,
    doc,
    selection,
    build_fn=None,
) -> tuple[str, LoadedPartSession | None, str]:
    """Execute part loading with early precondition checks and session preservation.

    Returns (outcome, session_after, message) where outcome is one of:
      - "warning": expected precondition issue (no doc / empty selection);
        current_session is preserved untouched and build_fn is NOT called.
      - "loaded": new LoadedPartSession built and returned.
      - "error": unexpected error during build; current_session is preserved.
    """
    try:
        sel_list = validate_selection_preconditions(doc, selection)
    except SelectionWarning as warn_exc:
        return "warning", current_session, str(warn_exc)

    if doc is None and sel_list:
        doc = getattr(sel_list[0], "Document", None)

    _log("load_part: enter")
    builder = build_part_session if build_fn is None else build_fn
    try:
        new_session = builder(doc, sel_list)
    except SelectionWarning as warn_exc:
        msg = str(warn_exc)
        _log("load_part: exit (selection warning, session preserved)")
        return "warning", current_session, msg
    except Exception as exc:
        msg = tr("could_not_load_the_part", error=exc)
        _error(msg + "\n" + traceback.format_exc())
        _log("load_part: exit (error, session preserved)")
        return "error", current_session, msg

    b = new_session.active_bend
    z = b.bend_zone
    msg = (
        tr("part_loaded_panels_bends_t_mm_inner_r_mm").format(
            new_session.part_label,
            len(new_session.graph.panels),
            len(new_session.ordered_bends),
            z.thickness_mm,
            z.inner_radius_mm,
            z.k_factor_ansi,
            z.bend_allowance_mm,
        )
    )
    _log(
        "Loaded part '{}': {} panels, {} bends; active={} target={:+.1f} deg".format(
            new_session.part_label,
            len(new_session.graph.panels),
            len(new_session.ordered_bends),
            b.bend_id,
            b.angle_deg,
        )
    )
    _log("load_part: exit (loaded)")
    return "loaded", new_session, msg


@dataclass
class LoadedPartSession:
    """Active 2.5D session bound to a real SheetMetal part and FoldState."""
    part_label: str
    unfold_data: object
    panel_build: object
    graph: PanelGraph
    panel_vertices_xy: dict
    fixed_panel: str
    fold_state: FoldState
    active_bend_index: int = 0
    local_bend_dimensions_mm: dict = field(default_factory=dict)
    controller: BendSequenceController = field(init=False)

    def __post_init__(self) -> None:
        self.controller = StagedBendSequenceController(self.fold_state)
        if self.active_bend_index != 0:
            self.controller.select_operation(self.active_bend_index)

    @property
    def ordered_bends(self):
        # Operations may visit one physical bend twice, but FoldState uses
        # the original physical bend ID for both geometric stages.
        return tuple(
            replace(self.controller.bend_for(op.bend_id), angle_deg=op.target_angle_deg)
            for op in self.controller.operation_steps
        )

    @property
    def bend_order(self) -> tuple[str, ...]:
        return self.controller.order

    @property
    def canonical_order(self) -> tuple[str, ...]:
        return self.controller.canonical_order

    def can_reorder(self) -> bool:
        return self.controller.can_reorder()

    def set_bend_order(self, order) -> None:
        self.controller.set_bend_order(order)
        self.active_bend_index = self.controller.active_index

    def move_up(self, index: int | None = None) -> int:
        new_idx = self.controller.move_up(index)
        self.active_bend_index = self.controller.active_index
        return new_idx

    def move_down(self, index: int | None = None) -> int:
        new_idx = self.controller.move_down(index)
        self.active_bend_index = self.controller.active_index
        return new_idx

    def restore_canonical_order(self) -> None:
        self.controller.restore_canonical_order()
        self.active_bend_index = self.controller.active_index

    @property
    def active_bend(self):
        return self.controller.active_bend

    @property
    def active_bend_id(self) -> str:
        return self.controller.active_bend_id

    @property
    def target_angle_deg(self) -> float:
        return self.controller.target_angle_deg

    @property
    def current_angle_deg(self) -> float:
        return self.controller.current_angle_deg

    @property
    def playback_status(self) -> PlaybackStatus:
        return self.controller.status

    def select_bend_index(self, index: int) -> None:
        if not 0 <= index < len(self.ordered_bends):
            raise KinematicsError("Bend index out of range: {}".format(index))
        self.controller.select_operation(int(index))
        self.active_bend_index = self.controller.active_index

    def set_active_angle(self, signed_angle_deg: float) -> None:
        """Atomically update active bend angle via controller & FoldState."""
        self.controller.set_manual_angle(float(signed_angle_deg))
        self.active_bend_index = self.controller.active_index

    def fold_all_to_target(self) -> None:
        """Set all bends in the rooted kinematic tree to their target fold angles."""
        for rb in self.ordered_bends:
            self.fold_state.set_angle(rb.bend_id, rb.angle_deg)
        self.controller._sync_status_when_stopped()
        self.active_bend_index = self.controller.active_index

    def reset_active_bend(self) -> None:
        """Reset the active bend to 0 deg."""
        self.controller.set_manual_angle(0.0)
        self.active_bend_index = self.controller.active_index

    def reset_all_bends(self) -> None:
        """Reset all bends to 0 deg (flat pattern) and return controller to IDLE."""
        self.controller.reset()
        self.active_bend_index = self.controller.active_index

    def play_all(self) -> None:
        self.controller.play_all()
        self.active_bend_index = self.controller.active_index

    def pause(self) -> None:
        self.controller.pause()
        self.active_bend_index = self.controller.active_index

    def resume(self) -> None:
        self.controller.resume()
        self.active_bend_index = self.controller.active_index

    def advance_time(self, dt_sec: float) -> bool:
        changed = self.controller.advance_time(dt_sec)
        self.active_bend_index = self.controller.active_index
        return changed

    def next_step(self) -> None:
        self.controller.next_step()
        self.active_bend_index = self.controller.active_index

    def previous_step(self) -> None:
        self.controller.previous_step()
        self.active_bend_index = self.controller.active_index

    def status_line(self) -> str:
        return self.controller.status_line()

    def cross_section(self, segments: int = 24) -> dict:
        return self.fold_state.cross_section_2d(
            self.active_bend_id, self.panel_vertices_xy, segments=segments
        )


def resolve_selected_unfold(doc, selection) -> str:
    """Resolve the SheetMetal unfold object name for the user's FreeCAD selection.

    Fails closed with a clear diagnostic message if no document is open, no
    object is selected, or no matching SheetMetal unfold object exists.
    Never modifies the FreeCAD document.
    """
    sel_list = validate_selection_preconditions(doc, selection)

    unfolds = [
        o for o in getattr(doc, "Objects", ())
        if hasattr(o, "baseObject") and o.Name.endswith("_Unfold")
    ]
    if not unfolds:
        raise SelectionWarning(
            tr("no_sheetmetal_unfold_object_unfold_was_found_create_an")
        )

    selected = sel_list[0]
    sel_name = getattr(selected, "Name", "")

    # 1. Direct selection of the unfold object itself
    for u in unfolds:
        if u.Name == sel_name:
            return u.Name

    # 2. Selection of the source object, parent Body, or associated unfold sketch
    matching = []
    for u in unfolds:
        try:
            linked, subs = u.baseObject
        except (AttributeError, TypeError, ValueError):
            continue
        linked_name = getattr(linked, "Name", "")
        sub_prefix = str(subs[0]).split(".", 1)[0] if subs else ""
        body_group = {getattr(g, "Name", "") for g in getattr(selected, "Group", ())}
        if (
            sel_name in (linked_name, sub_prefix)
            or linked_name in body_group
            or sub_prefix in body_group
            or sel_name.endswith("_Unfold_Sketch")
            or sel_name.endswith("_Unfold_Sketch_Bends")
        ):
            matching.append(u.Name)

    if len(matching) == 1:
        return matching[0]
    if len(unfolds) == 1 and hasattr(selected, "Shape"):
        return unfolds[0].Name
    raise SelectionWarning(
        tr("could_not_unambiguously_match_to_a_sheetmetal_unfold").format(
            getattr(selected, "Label", sel_name)
        )
    )


def build_part_session(doc, selection, fixed_panel: str | None = None) -> LoadedPartSession:
    """Build a LoadedPartSession from the active FreeCAD document and selection."""
    from freecad.bendseq.integration.panel_builder import build_panels
    from freecad.bendseq.integration.sheetmetal_unfold_reader import read_unfold

    unfold_name = resolve_selected_unfold(doc, selection)
    unfold_data = read_unfold(unfold_name, doc)
    panel_build = build_panels(unfold_name=unfold_name, document=doc)
    graph = graph_from_panel_build(panel_build)

    panel_vertices_xy = {}
    for panel, face in zip(panel_build.panels, panel_build.panel_faces):
        verts = getattr(face.OuterWire, "OrderedVertexes", None) or face.Vertexes
        panel_vertices_xy[panel.panel_id] = tuple(
            (float(v.Point.x), float(v.Point.y)) for v in verts
        )

    if fixed_panel is None or fixed_panel not in graph.panels:
        rc = getattr(unfold_data, "root_centroid_xy", None)
        if rc is not None and panel_build.panels:
            from math import hypot
            fixed_panel = min(
                panel_build.panels,
                key=lambda p: hypot(p.centroid_xy[0] - rc[0], p.centroid_xy[1] - rc[1]),
            ).panel_id
        else:
            fixed_panel = panel_build.connections[0].panel_a

    fold_state = FoldState(graph, fixed_panel)
    # Local bend-line distance is independent of the visual machine setup.
    # Flat development does not incorporate thickness or previous fold angles.
    from freecad.bendseq.core.kinematics2d.gauge_preview import (
        local_bend_dimension_mm,
    )
    outline_xy = getattr(panel_build, "outline_vertices_xy", ())
    local_bend_dimensions_mm = {}
    axes_xy = {
        bend.bend_id: tuple((p[0], p[1]) for p in bend.axis_xyz)
        for bend in fold_state.bends.values()
    }
    for bend in fold_state.bends.values():
        bid = bend.bend_id
        try:
            local_bend_dimensions_mm[bid] = local_bend_dimension_mm(
                axes_xy[bid], outline_xy,
                tuple(axis for other_id, axis in axes_xy.items() if other_id != bid),
            )
        except (ValueError, TypeError, KeyError) as exc:
            _warn("Local bend dimension unavailable for {}: {}".format(
                bid, exc,
            ))
    sel_label = getattr(selection[0], "Label", getattr(selection[0], "Name", unfold_name))
    return LoadedPartSession(
        part_label=str(sel_label),
        unfold_data=unfold_data,
        panel_build=panel_build,
        graph=graph,
        panel_vertices_xy=panel_vertices_xy,
        fixed_panel=fixed_panel,
        fold_state=fold_state,
        active_bend_index=0,
        local_bend_dimensions_mm=local_bend_dimensions_mm,
    )


from freecad.bendseq.paths import ICONS as _ICON_ROOT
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
    for subwindow in mdi.subWindowList():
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


def saved_session_unfold_selection(document):
    """Find a saved SheetMetal unfold without guessing from other open files.

    Only a valid embedded SMBS snapshot may trigger automatic reloading.
    The usual geometry fingerprint is checked again during load_part().
    """
    if document is None or document.getObject("SMBS_Data") is None:
        return ()
    from freecad.bendseq.integration.fcstd_session_store import read_included_json

    snapshot = read_included_json(document)
    if snapshot is None:
        return ()
    name = snapshot["geometry"]["data"].get("unfold_object")
    unfold = document.getObject(name) if isinstance(name, str) else None
    if (unfold is None or not getattr(unfold, "Name", "").endswith("_Unfold")
            or not hasattr(unfold, "baseObject")):
        return ()
    return (unfold,)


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
    if (cycle is not None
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
    layout.addWidget(workspace._task_stack)
    workspace._task_section_label = header

    footer = QtWidgets.QFrame(form)
    footer.setObjectName("SMBS_TaskFooter")
    footer_layout = QtWidgets.QVBoxLayout(footer)
    footer_layout.setContentsMargins(OUTER_MARGIN, 0, OUTER_MARGIN, 0)
    footer_layout.setSpacing(SECTION_GAP)
    row = QtWidgets.QHBoxLayout()
    row.addWidget(workspace._task_status_chip)
    row.addStretch(1)
    row.addWidget(workspace._task_result_icons)
    row.addWidget(workspace._task_progress_caption)
    footer_layout.addLayout(row)
    footer_layout.addWidget(workspace.task_progress)
    footer_layout.addWidget(workspace.mesh_show_collision_btn)
    workspace.mesh_show_collision_btn.setVisible(bool(
        workspace.session is not None and workspace._mesh_collision_hits
        and workspace._mesh_collision_identity == workspace._mesh_preview_identity()
    ))
    workspace.status.setObjectName("SMBS_StatusLabel")
    workspace.status.setWordWrap(True)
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

    panel = _SMBSNativeTaskPanel(workspace, form)
    workspace._native_task_panel = panel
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
    "fast_results", "bend_information", "pdf_export", "mesh",
    "tool_assembly", "backgauge", "cycle_config", "catalog", "prebend", "operation_tooling",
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
        OUTER_MARGIN, SECTION_GAP, style_action,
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
    original_layout = widget.layout()
    if original_layout is not None:
        original_layout.setContentsMargins(
            OUTER_MARGIN, OUTER_MARGIN, OUTER_MARGIN, OUTER_MARGIN
        )
        original_layout.setSpacing(SECTION_GAP)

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


def _has_loaded_part():
    """Single prerequisite for commands following the Detail action."""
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
        if doc is not None and not selected:
            try:
                selected = list(saved_session_unfold_selection(doc))
            except Exception as exc:
                # Corrupted / unrelated attachments must never silently bind
                # to a different CAD object.
                _warn("SMBS saved selection rejected: " + str(exc))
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
            if not existing.isVisible():
                existing.show()
            mdi.setActiveSubWindow(existing)
            if doc is not None and selected and not workspace._task_progress_busy:
                try:
                    unfold = resolve_selected_unfold(doc, selected)
                except (SelectionWarning, AttributeError, TypeError, ValueError):
                    pass
                else:
                    source = (doc.Name, unfold)
                    if getattr(workspace, "_simulation_source", None) != source:
                        workspace.load_part(selection=selected, document=doc)
            show_workspace_controls(workspace, tab=1)
            viewer = workspace._preview_3d
            if viewer._native and getattr(viewer, "_native_doc", None):
                workspace._update_3d_preview(force=True)
            else:
                workspace._open_coin_preview()
            return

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
        mdi.setActiveSubWindow(window)
        # A valid selected part must be loaded BEFORE handing the control
        # widgets to the native Tasks pane. Previously the empty-state
        # panel could appear first and remain visually blank on macOS.
        if doc is not None and selected:
            widget.load_part(selection=selected, document=doc)
        show_workspace_controls(widget, tab=1)
        widget._open_coin_preview()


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
            resolve_selected_unfold(doc, selection)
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
            PressBrake2DCommand().Activated(document=doc, selection=selection)
            workspace = get_workspace_widget()
        else:
            workspace.load_part(selection=selection, document=doc)
        if workspace is None or workspace.session is None:
            App.Console.PrintWarning(tr("smbs_no_part_loaded_n"))
            return
        show_workspace_controls(workspace, tab=1)
        Gui.updateGui()


class ToolingTabCommand:
    def GetResources(self):
        return {
            "Pixmap": str(_smbs_icon_path("btn_tooling.svg")),
            "MenuText": tr("tooling_ab652d22"),
            "ToolTip": tr("open_simulator_tooling"),
        }

    def IsActive(self):
        return True

    def Activated(self):
        workspace = get_workspace_widget()
        if workspace is None:
            PressBrake2DCommand().Activated()
            workspace = get_workspace_widget()
        if workspace is not None:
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
        workspace = get_workspace_widget()
        if workspace is None:
            PressBrake2DCommand().Activated()
            workspace = get_workspace_widget()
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
        workspace = get_workspace_widget()
        if workspace is None:
            PressBrake2DCommand().Activated()
            workspace = get_workspace_widget()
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
    label = "Mesh 3D"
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
        workspace = get_workspace_widget()
        if workspace is None:
            PressBrake2DCommand().Activated()
            workspace = get_workspace_widget()
        if workspace is not None:
            workspace.open_settings_dialog()


def _button(widgets, label, callback, enabled=True):
    btn = widgets.QPushButton(label)
    btn.setEnabled(enabled)
    btn.clicked.connect(callback)
    return btn


def _playback_button(QtCore, widgets, label, callback, enabled=True):
    """FreeCAD-style compact toolbar control; keep existing signal handlers."""
    btn = widgets.QToolButton()
    btn.setAutoRaise(True)
    btn.setToolButtonStyle(QtCore.Qt.ToolButtonTextOnly)
    btn.setText(label)
    btn.setEnabled(enabled)
    btn.clicked.connect(callback)
    return btn


class _PreviewPanel:
    """Lazy Qt widget factory to keep headless command import possible."""

    def __new__(cls, library_root: Path | str | None = None):
        QtCore, QtGui, QtWidgets = _qt()

        class Canvas(QtWidgets.QGraphicsView):
            """2D/3D zoomable viewer; optional 3D orbit controlled by parent Panel."""

            def __init__(self, parent=None, bend_click_callback=None):
                super().__init__(parent)
                self._bend_click_callback = bend_click_callback
                self.setRenderHint(QtGui.QPainter.Antialiasing, True)
                self.setDragMode(QtWidgets.QGraphicsView.ScrollHandDrag)
                self.setTransformationAnchor(QtWidgets.QGraphicsView.AnchorUnderMouse)
                self.setResizeAnchor(QtWidgets.QGraphicsView.AnchorViewCenter)
                self.setMinimumHeight(240)
                self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
                self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
                self._user_camera_modified = False
                self._zoom_steps = 0.0
                self._pan_last_pos = None
                self._pan_button = None
                self.setToolTip(
                    tr("scroll_to_zoom_drag_with_the_middle_button_or")
                )

            def reset_camera(self):
                scene = self.scene()
                if scene is None or scene.sceneRect().isEmpty():
                    return
                self._zoom_steps = 0.0
                self.resetTransform()
                self.fitInView(scene.sceneRect(), QtCore.Qt.KeepAspectRatio)
                # Explicit Fit establishes a new camera selected by the user.
                # Never auto-fit it again during bending or a viewport resize.
                self._user_camera_modified = True

            def update_scene_bounds(self, bounds):
                """Keep the operator's camera fixed across every render tick.

                QGraphicsView derives scroll ranges and pixel alignment from
                sceneRect. Calling setSceneRect() followed by centerOn() at
                30-40 Hz causes cumulative camera drift, even when the requested
                center is numerically unchanged. Once the user zooms, pans, or
                presses Fit, never touch sceneRect or camera here again.
                Geometry may move inside the fixed machine-coordinate view.
                Only explicit user navigation is allowed to change the camera.
                """
                scene = self.scene()
                if scene is None:
                    return
                if self._user_camera_modified:
                    return
                # Avoid redundant Qt scroll-range updates for unchanged bounds.
                if scene.sceneRect() != bounds:
                    scene.setSceneRect(bounds)

            def wheelEvent(self, event):
                delta = event.angleDelta().y()
                if delta == 0:
                    event.ignore()
                    return
                steps = delta / 120.0
                next_steps = self._zoom_steps + steps
                if not -35.0 <= next_steps <= 35.0:
                    event.accept()
                    return
                self.scale(1.15 ** steps, 1.15 ** steps)
                self._zoom_steps = next_steps
                self._user_camera_modified = True
                event.accept()

            def mousePressEvent(self, event):
                # Middle-drag or Ctrl+LMB pans without selecting bend lines.
                pan_button = (
                    event.button() == QtCore.Qt.MiddleButton
                    or (
                        event.button() == QtCore.Qt.LeftButton
                        and bool(event.modifiers() & QtCore.Qt.ControlModifier)
                    )
                )
                if pan_button:
                    self._pan_last_pos = event.pos()
                    self._pan_button = event.button()
                    self.setCursor(QtCore.Qt.ClosedHandCursor)
                    event.accept()
                    return
                if (self._bend_click_callback is not None
                        and event.button() == QtCore.Qt.LeftButton):
                    item = self.itemAt(event.pos())
                    while item is not None:
                        bend_id = item.data(0)
                        if isinstance(bend_id, str) and bend_id.startswith("B"):
                            self._bend_click_callback(bend_id)
                            event.accept()
                            return
                        item = item.parentItem()
                super().mousePressEvent(event)

            def mouseMoveEvent(self, event):
                if self._pan_last_pos is not None:
                    pos = event.pos()
                    delta = pos - self._pan_last_pos
                    self._pan_last_pos = pos
                    if delta.x() or delta.y():
                        tr = self.transform()
                        # Viewer transforms only scale; convert viewport
                        # pixels to scene units to make pan speed invariant
                        # under mouse-wheel zoom, in both axes.
                        sx, sy = float(tr.m11()), float(tr.m22())
                        if abs(sx) > 1e-10 and abs(sy) > 1e-10:
                            self.translate(delta.x() / sx, delta.y() / sy)
                            self._user_camera_modified = True
                    event.accept()
                    return
                super().mouseMoveEvent(event)

            def mouseReleaseEvent(self, event):
                if (self._pan_last_pos is not None
                        and event.button() == self._pan_button):
                    self._pan_last_pos = None
                    self._pan_button = None
                    self.unsetCursor()
                    event.accept()
                    return
                super().mouseReleaseEvent(event)

            def resizeEvent(self, event):
                super().resizeEvent(event)
                if not self._user_camera_modified and self.scene() is not None:
                    if not self.scene().sceneRect().isEmpty():
                        self.fitInView(self.scene().sceneRect(), QtCore.Qt.KeepAspectRatio)

        class TaskStatusLabel(QtWidgets.QLabel):
            """Existing application status, observed without polling the GUI."""

            def __init__(self, workspace, message):
                super().__init__(tr_message(message), workspace)
                self._workspace = workspace

            def setText(self, message):
                visible = tr_message(message)
                super().setText(visible)
                self.setToolTip(visible)
                if hasattr(self, "_workspace"):
                    self._workspace._on_task_status_change(visible)

        class TaskPhysicalResultLabel(QtWidgets.QLabel):
            """Mirror the actual validator output into the compact simulation card."""

            def __init__(self, workspace, message):
                super().__init__(tr_message(message), workspace)
                self._workspace = workspace

            def setText(self, message):
                visible = tr_message(message)
                super().setText(visible)
                self.setToolTip(visible)
                if hasattr(self, "_workspace"):
                    self._workspace._on_physical_result_change(visible)

        from ..ui.manual_sequence import manual_sequence_mixin
        from ..ui.flat_pattern import flat_pattern_mixin
        from ..ui.operation_table import operation_table_mixin

        ManualSequence = manual_sequence_mixin(QtWidgets, show_workspace_controls)
        FlatPattern = flat_pattern_mixin(QtCore, QtGui, QtWidgets)
        OperationTable = operation_table_mixin(
            QtCore, QtWidgets, set_action_icon, _LOADING_ORIENTATION_COLUMN
        )

        from .tool_selection import tool_selection_mixin
        from .tool_assembly_dialog import tool_assembly_mixin
        from .mesh_review import mesh_review_mixin

        ToolSelection = tool_selection_mixin(QtWidgets, _warn)
        ToolAssemblyControls = tool_assembly_mixin(QtWidgets, _warn, embed_task_dialog)
        MeshReview = mesh_review_mixin(
            QtCore, QtGui, QtWidgets, show_workspace_controls,
            activate_task_dialog, embed_task_dialog,
        )

        from .coin_preview import coin_preview_mixin
        from .backgauge_preview import backgauge_preview_mixin
        from .project_storage import project_storage_mixin
        from .press_cycle_controls import press_cycle_controls_mixin
        from .playback import playback_mixin
        from .occ_review import occ_review_mixin
        from .occ_validation import occ_validation_mixin

        CoinPreview = coin_preview_mixin(_warn)
        BackgaugePreview = backgauge_preview_mixin(_warn)
        ProjectStorage = project_storage_mixin(_SMBSFCStdSaveObserver)
        PressCycleControls = press_cycle_controls_mixin(QtWidgets, activate_task_dialog, embed_task_dialog)
        Playback = playback_mixin(_SLIDER_SCALE, _error, _log, _warn, show_workspace_controls)
        OCCReview = occ_review_mixin(QtWidgets, _error)
        OCCValidation = occ_validation_mixin(QtCore, QtWidgets, _error)

        from .workspace_layout import workspace_layout_mixin
        from .task_status import task_status_mixin
        from .workspace_diagnostics import workspace_diagnostics_mixin
        from .part_loading import part_loading_mixin
        from .staged_operations import staged_operations_mixin
        from .loading_orientation import loading_orientation_mixin

        WorkspaceLayout = workspace_layout_mixin(Canvas, QtCore, QtGui, show_workspace_controls)
        TaskStatus = task_status_mixin(QtCore, QtWidgets)
        WorkspaceDiagnostics = workspace_diagnostics_mixin(QtCore, QtGui, QtWidgets, __file__, _log, _warn)
        PartLoading = part_loading_mixin(_warn, execute_load_part, resolve_selected_unfold, retire_part_tasks)
        StagedOperations = staged_operations_mixin(QtCore, QtWidgets, activate_task_dialog, embed_task_dialog)
        LoadingOrientation = loading_orientation_mixin(QtCore, QtWidgets, _LOADING_ORIENTATION_COLUMN, _warn)

        class Panel(
            QtWidgets.QWidget, ManualSequence, FlatPattern, OperationTable,
            ToolSelection, ToolAssemblyControls, MeshReview,
            CoinPreview, BackgaugePreview, ProjectStorage, PressCycleControls,
            Playback, OCCReview, OCCValidation,
            WorkspaceLayout, TaskStatus, WorkspaceDiagnostics,
            PartLoading, StagedOperations, LoadingOrientation,
        ):
            def __init__(self, library_root: Path | str | None = None):
                super().__init__()
                self.session: LoadedPartSession | None = None
                self.tool_library = ToolLibrary25D(library_root=library_root)
                self._operation_overrides = {}
                self.tooling_setup = ToolingSetup2D(match_active_bend_length=True)
                self.cycle_config = CycleConfig()
                # Machine cycle is the primary simulation; legacy Bend Only remains selectable.
                self.execution_mode = CycleExecutionMode.FULL_CYCLE
                self.press_cycle: PressCycleController | None = None
                self._machine_pose_fault = None
                self.motion_trace = None
                self._trace_frame_dt = None
                self._trace_directory = (
                    _pressbrake_user_data_directory() / "pressbrake_traces"
                )
                self.runtime_git_info = get_runtime_git_info() if is_debug_log_enabled() else {}
                self._saved_full_sequences = []
                self._preview_only_planar_order = None
                self._partial_preview_limit = None
                self._manual_sequence_prefix: list[str] = []
                self._manual_orientation_order = ()
                self._manual_orientation_by_bend = {}
                self._manual_orientation_overrides: dict[str, bool] = {}
                # The staging timeline has separate 0°/180° choices for B03.1,
                # B03.2, etc. Never key these by the shared physical bend ID.
                self._manual_operation_orientation_overrides: dict[str, bool] = {}
                # Orientations proposed by FAST are shown in simulation,
                # but must NOT become immutable user pins on the next search.
                self._fast_advisory_orientation_keys: set[str] = set()
                self._last_manual_sequence_report = None
                self._latest_mesh_collision = None
                self._collision_preview_tools = {}
                self._mesh_collision_hits = ()
                self._mesh_collision_index = None
                self._mesh_collision_identity = None
                self._mesh_grouped = NativePreferences(QtCore).value("mesh/grouped_view",True,type=bool)
                self._mesh_sheet_transparency = 35
                self._mesh_tool_transparency = 55
                self._collision_inspection = None
                self._alternate_retract_inspection = None
                self._last_assisted_lift_inspection = None
                self._last_assisted_lift_report = None
                self._collision_display_active = False
                self._manual_3d_verdicts = {}
                self._manual_retract_verdicts = {}
                self._backgauge_settings = NativePreferences(QtCore)
                self.backgauge_model = None
                # FCStd-specific clamp settings override the shared tooling
                # library only for this loaded document; never mutate it on open.
                self._project_clamp_config = None
                self._backgauge_preview_cache = {}
                self._tooling_sections_preview = None
                self._simulation_layouts = {}
                self._simulation_layout_key = None
                self._machine_gauge_envelope_cache = None
                # Preserve the exact S/Z candidate accepted by the search.
                # Otherwise a GUI redraw would recompute the primary gauge
                # and depict a different setup from the chosen DFS branch.
                self._selected_planar_gauge_order = ()
                self._selected_planar_gauge_positions = {}
                self._selected_planar_gauge_model_id = None
                self._ergonomic_loading_cache_key = None
                self._ergonomic_loading_cache = {}
                self._ergonomic_loading_cache_status = "NO_PART"
                self._ergonomic_loading_status = "NO_REAR_GAUGE"
                if self._backgauge_settings.value(
                    "backgauge/enabled", False, type=bool
                ):
                    from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D
                    import json
                    raw_config = self._backgauge_settings.value(
                        "backgauge/config_json", "", type=str)
                    if raw_config:
                        try:
                            self.backgauge_model = BackgaugeModel2D.from_dict(
                                json.loads(raw_config)
                            )
                        except (ValueError, TypeError, KeyError) as exc:
                            _error("Backgauge configuration rejected: " + str(exc))
                self._manual_selection_enabled = False
                self._manual_preview_unverified = False
                self._smbs_document_name = None
                self._smbs_fcstd_observer = None
                self._smbs_allow_auto_embed = False
                self._embedded_diagnostics_history = None
                self._conditional_bends_status: dict[str, str] = {}
                self._highlighted_end_zone_info: dict | None = None
                self._staged_dnd_pending = False
                self._staged_dnd_in_progress = False
                if is_debug_log_enabled():
                    _log(
                        "PressBrakeSim startup: module={} | branch={} | commit={}".format(
                            self.runtime_git_info["module_file"],
                            self.runtime_git_info["git_branch"],
                            self.runtime_git_info["git_commit"],
                        )
                    )
                    _desktop_debug_event(
                        "SMBS_RUNTIME_READY",
                        runtime=self.runtime_git_info,
                        qt_version=QtCore.qVersion(),
                        qt_binding=QtCore.__name__,
                        cycle_config={
                            "initial_clearance_mm":
                                self.cycle_config.initial_clearance_mm,
                            "mode": self.execution_mode.value,
                        },
                    )
                self.angle = 0.0
                self.playing = False
                self._last_tick_monotonic: float | None = None
                self._closing = False
                self._qt_is_valid = _qt_validity_check(QtCore)
                self.timer = QtCore.QTimer(self)
                self.timer.setTimerType(QtCore.Qt.PreciseTimer)
                self.timer.setInterval(25)  # 40 Hz Qt playback; one timer only
                self.timer.timeout.connect(self.advance)
                self.setMinimumWidth(0)
                self.setObjectName("SMBS_ViewerRoot")
                # The host FreeCAD style paints the viewport and viewer tabs.
                # No colored borders, background fills or pseudo-native QSS.

                from freecad.bendseq.ui.pressbrake_theme import (
                    OUTER_MARGIN, SECTION_GAP,
                )
                root = QtWidgets.QVBoxLayout(self)
                root.setContentsMargins(
                    OUTER_MARGIN, OUTER_MARGIN,
                    OUTER_MARGIN, OUTER_MARGIN,
                )
                root.setSpacing(SECTION_GAP)
                title = QtWidgets.QLabel("PressBrakeSim")
                # Keep its layout slot (used by the original 11-item
                # reparenting contract), but the MDI title already names
                # the simulator. A second large heading wastes CAD space.
                title.hide()
                root.addWidget(title)

                self.status = TaskStatusLabel(
                    self, tr("select_a_sheet_metal_part_in_freecad_and_click")
                )
                self.status.setWordWrap(True)
                root.addWidget(self.status)


                # Phase 5A: Tooling section (Import / Select / Align / Reset / Hide-Show / Library)
                self.tooling_group = QtWidgets.QGroupBox(tr("tooling_punch_and_die"))
                t_layout = QtWidgets.QVBoxLayout(self.tooling_group)
                t_layout.setContentsMargins(16, 16, 16, 16)
                t_layout.setSpacing(16)

                t_row2 = QtWidgets.QHBoxLayout()
                t_row2.addWidget(QtWidgets.QLabel(tr("punch_ba8192e8")))
                self.select_punch_combo = QtWidgets.QComboBox()
                self.select_punch_combo.currentIndexChanged.connect(self._on_punch_combo_changed)
                t_row2.addWidget(self.select_punch_combo, 1)
                t_layout.addLayout(t_row2)

                t_row3 = QtWidgets.QHBoxLayout()
                t_row3.addWidget(QtWidgets.QLabel(tr("die_f845e0f8")))
                self.select_die_combo = QtWidgets.QComboBox()
                self.select_die_combo.currentIndexChanged.connect(self._on_die_combo_changed)
                t_row3.addWidget(self.select_die_combo, 1)
                t_layout.addLayout(t_row3)

                self.tooling_status = QtWidgets.QLabel(_tooling_status_text(self.tooling_setup))
                self.tooling_status.setWordWrap(True)
                t_layout.addWidget(self.tooling_status)
                self.physical_check_result = TaskPhysicalResultLabel(
                    self, tr("unverified_collision_check_has_not_been_run")
                )
                self.physical_check_result.setWordWrap(True)
                t_layout.addWidget(self.physical_check_result)
                root.addWidget(self.tooling_group)

                # Phase 5B: Press Cycle section (Bend Only / Full Cycle, Ram Position, Cycle Phase, Speed & Config)
                self.press_cycle_group = QtWidgets.QWidget()
                pc_layout = QtWidgets.QVBoxLayout(self.press_cycle_group)
                pc_layout.setContentsMargins(0, 0, 0, 0)
                pc_layout.setSpacing(SECTION_GAP)

                pc_row1 = QtWidgets.QGridLayout()
                pc_row1.setHorizontalSpacing(SECTION_GAP)
                pc_row1.setVerticalSpacing(SECTION_GAP)
                pc_row1.addWidget(QtWidgets.QLabel(tr("mode")), 0, 0)
                self.cycle_mode_combo = QtWidgets.QComboBox()
                self.cycle_mode_combo.addItem(tr("bend_only"), CycleExecutionMode.BEND_ONLY.value)
                self.cycle_mode_combo.addItem(tr("full_cycle"), CycleExecutionMode.FULL_CYCLE.value)
                self.cycle_mode_combo.setCurrentIndex(1)
                self.cycle_mode_combo.currentIndexChanged.connect(self._on_cycle_mode_combo_changed)
                pc_row1.addWidget(self.cycle_mode_combo, 0, 1)
                pc_row1.addWidget(QtWidgets.QLabel(tr("speed_s")), 1, 0)
                self.cycle_speed_spin = QtWidgets.QDoubleSpinBox()
                self.cycle_speed_spin.setRange(1.0, 720.0)
                self.cycle_speed_spin.setValue(self.cycle_config.bend_rate_deg_s)
                self.cycle_speed_spin.setSingleStep(15.0)
                self.cycle_speed_spin.valueChanged.connect(self._on_cycle_speed_changed)
                pc_row1.addWidget(self.cycle_speed_spin, 1, 1)

                self.cycle_config_btn = _button(QtWidgets, tr("cycle_settings_17d1b587"), self.open_cycle_config_dialog, True)
                pc_row1.addWidget(self.cycle_config_btn, 2, 0, 1, 2)
                pc_row1.setColumnStretch(0, 0)
                pc_row1.setColumnStretch(1, 1)
                pc_layout.addLayout(pc_row1)

                pc_row2 = QtWidgets.QVBoxLayout()
                self.cycle_phase_label = QtWidgets.QLabel(tr("cycle_phase_idle"))
                self.ram_position_label = QtWidgets.QLabel(
                    tr("ram_position_mm_stroke_mm",
                       height=self.tooling_setup.ram_z_mm, stroke=0.0)
                )
                pc_row2.addWidget(self.cycle_phase_label)
                pc_row2.addWidget(self.ram_position_label)
                pc_layout.addLayout(pc_row2)
                self.loading_orientation_status = QtWidgets.QLabel(
                    tr("operator_backgauge_feed_direction_pending")
                )
                self.loading_orientation_status.setWordWrap(True)
                self.cycle_phase_label.setWordWrap(True)
                self.ram_position_label.setWordWrap(True)
                pc_layout.addWidget(self.loading_orientation_status)
                root.addWidget(self.press_cycle_group)

                self._auto_select_default_tooling()
                self._refresh_tooling_combos()

                from freecad.bendseq.ui.coin3d_viewer import create_coin_viewer
                self._preview_3d = create_coin_viewer(self)
                _desktop_debug_event(
                    "COIN3D_RENDERER_SELECTED",
                    available=self._preview_3d._available,
                    native_document_view=self._preview_3d._native,
                )
                root.addWidget(self._preview_3d, 1)

                row = QtWidgets.QGridLayout()
                row.setHorizontalSpacing(3)
                row.setVerticalSpacing(3)
                # One playback button owns Play, Pause and Resume, with step
                # navigation immediately on either side.
                self.reset_btn = _playback_button(QtCore, QtWidgets, tr("reset"), self.reset, False)
                self.prev_step_btn = _playback_button(QtCore, QtWidgets, "|<<", self.previous_step, False)
                self.play_btn = _playback_button(
                    QtCore, QtWidgets, tr("play"), self._toggle_play_pause, False
                )
                self.play_btn.setToolTip(tr("play_pause_or_resume_the_selected_simulation_mode"))
                self.next_step_btn = _playback_button(QtCore, QtWidgets, ">>|", self.next_step, False)
                self.fit_btn = _playback_button(QtCore, QtWidgets, tr("fit"), self.fit, True)
                self.add_part_btn = _playback_button(QtCore, QtWidgets, "+", LoadPartCommand().Activated, True)
                set_action_icon(self.add_part_btn, "btn_add_selected_unfold.svg", compact=True)
                self.add_part_btn.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
                buttons = (
                    self.add_part_btn, self.reset_btn, self.prev_step_btn, self.play_btn,
                    self.next_step_btn, self.fit_btn,
                )
                captions = (tr("add_the_selected_sheetmetal_unfold"), tr("reset"),
                            "← " + tr("step_ee899dd5"), self.play_btn.toolTip(),
                            tr("step_ee899dd5") + " →", tr("fit"))
                row.setColumnMinimumWidth(0, 0)
                for col, (widget, caption) in enumerate(zip(buttons, captions)):
                    # Native compact controls: one row, no separate labels and
                    # no duplicate Pause button. Text updates in the original
                    # _sync_playback_buttons() callback.
                    widget.setToolTip(caption)
                    # The native Qt style supplies the size hint.
                    row.addWidget(widget, 0, col)
                    row.setColumnStretch(col, 0)
                root.addLayout(row)
                self._playback_button_grid = row

                self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
                self.slider.setRange(0, 90 * _SLIDER_SCALE)
                self.slider.setEnabled(False)
                self.slider.valueChanged.connect(self._on_slider_changed)
                root.addWidget(self.slider)


                order_row = QtWidgets.QGridLayout()
                order_row.setHorizontalSpacing(6)
                order_row.setVerticalSpacing(6)
                self.move_up_btn = _button(QtWidgets, tr("move_up_b7f3da21"), self.move_selected_up, False)
                self.move_down_btn = _button(QtWidgets, tr("move_down_89fe1ada"), self.move_selected_down, False)
                self.restore_order_btn = _button(QtWidgets, tr("restore_order_22643a41"), self.restore_order, False)
                order_row.addWidget(self.move_up_btn, 0, 0)
                order_row.addWidget(self.move_down_btn, 0, 1)
                order_row.addWidget(self.restore_order_btn, 1, 0, 1, 2)
                order_row.setColumnStretch(0, 0)
                order_row.setColumnStretch(1, 0)
                order_row.setColumnStretch(2, 1)
                root.addLayout(order_row)

                class StagedOperationsTree(QtWidgets.QTreeWidget):
                    def dropEvent(tree, event):
                        owner = getattr(tree, "stage_drop_owner", None)
                        if (owner is None or owner._closing
                                or owner.session is None
                                or owner._staged_dnd_pending
                                or owner._staged_dnd_in_progress
                                or owner.timer.isActive()
                                or owner.playing
                                or not owner.session.can_reorder()):
                            event.ignore()
                            return
                        # Ignore selection/redraw events while Qt owns the
                        # native move. Rebuilding QTreeWidget/QToolButton
                        # children inside dropEvent can invalidate C++ items.
                        owner._staged_dnd_in_progress = True
                        _desktop_debug_event(
                            "STAGED_DROP_BEGIN",
                            current_order=[
                                step.operation_id
                                for step in owner.session.controller.operation_steps
                            ],
                        )
                        try:
                            super().dropEvent(event)
                            accepted = event.isAccepted()
                        finally:
                            owner._staged_dnd_in_progress = False
                        if accepted:
                            owner._on_staged_operations_dropped()

                self.operations = StagedOperationsTree()
                self.operations.stage_drop_owner = self
                self.operations.setHeaderLabels([
                    tr("step_ee899dd5"), tr("bend"), "180°", tr("target"), tr("current_angle"), tr("before_bend_mm"),
                    tr("gauge_s_mm"), tr("status"), tr("retract"), tr("prebend"), tr("punch") + " / " + tr("die"),
                ])
                self.operations.setDragDropMode(QtWidgets.QAbstractItemView.InternalMove)
                self.operations.setDefaultDropAction(QtCore.Qt.MoveAction)
                self.operations.setDropIndicatorShown(True)
                self.operations.setDragEnabled(False)
                # Process a successful drop exactly once, *after* Qt exits
                # its native dropEvent. rowsMoved can arrive mid-drop when
                # embedded row widgets are still owned by Qt.
                self.operations.headerItem().setToolTip(
                    _LOADING_ORIENTATION_COLUMN,
                    tr("rotate_the_blank_180_around_the_vertical_axis_for"),
                )
                self.operations.setRootIsDecorated(False)
                self.operations.setHorizontalScrollBarPolicy(
                    QtCore.Qt.ScrollBarAsNeeded
                )
                self.operations.setObjectName("SMBS_Operations")
                self.operations.setToolTip(
                    tr("before_bend_gives_the_flat_pattern_distance_to_the")
                )
                self.operations.setAlternatingRowColors(True)
                self.operations.setMinimumHeight(max(168, self.operations.fontMetrics().height() * 10))
                self.operations.setToolTip(
                    self.operations.toolTip() + tr("drag_the_rows_after_adding_a_pre_bend_the")
                )
                self.operations.currentItemChanged.connect(self._on_operation_selected)
                self.operations.itemChanged.connect(self._on_operation_orientation_changed)
                self.operations.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
                self.operations.customContextMenuRequested.connect(
                    self._show_operation_orientation_menu
                )
                root.addWidget(self.operations)

                self.check_result = QtWidgets.QLabel()
                self.check_result.setWordWrap(True)
                root.addWidget(self.check_result)

                self._install_workspace_layout(root, QtCore, QtWidgets)
                self._flange_warning_banner = QtWidgets.QLabel(self)
                self._flange_warning_banner.setObjectName("SMBS_FlangeDieWarning")
                self._flange_warning_banner.setWordWrap(True)
                self._flange_warning_banner.setTextFormat(QtCore.Qt.PlainText)
                warning_font = self._flange_warning_banner.font()
                warning_font.setBold(True)
                self._flange_warning_banner.setFont(warning_font)
                self._flange_warning_banner.hide()
                root.insertWidget(1, self._flange_warning_banner)
                self._flange_warning_signature = None
                self._flange_warning_notified = None
                self._install_automatic_debug_ui_signals(QtWidgets)
                self._last_debug_frame_at = 0.0
                self._last_debug_frame_signature = None
                self.draw()

            def eventFilter(self, watched, event):
                if (getattr(self, "_task_stack", None) is watched
                        and event.type() == QtCore.QEvent.Resize):
                    self._apply_context_width(event.size().width())
                return super().eventFilter(watched, event)

            def _show_bend_information(self):
                if self.session is None:
                    self.status.setText(tr("load_a_flat_pattern_first"))
                    return
                if not self._apply_typed_manual_order():
                    return
                from freecad.bendseq.ui.bend_information import show_bend_information

                show_bend_information(self, embed_task_dialog)

            def _save_bend_instructions_pdf(self):
                if self.session is None or self._task_progress_busy:
                    return
                if activate_task_dialog(self, "pdf_export"):
                    return
                if not self._apply_typed_manual_order():
                    return
                from freecad.bendseq.ui.pdf_export_task import show_pdf_export_task
                show_pdf_export_task(self, embed_task_dialog)

            def _selected_operation_weights(self):
                from freecad.bendseq.core.kinematics2d.operation_cost import OperationWeights
                return OperationWeights(**self._operation_weights)

            def _save_operator_bend_template(self):
                """Explicitly record an operator-known full plan for later FAST."""
                from freecad.bendseq.core.kinematics2d.fast_bend_templates import (
                    store_operator_template, BendTemplateError,
                )
                if (self.session is None
                        or self._task_progress_busy
                        or self.playing
                        or self.timer.isActive()):
                    self.status.setText(
                        tr("stop_the_simulation_and_load_a_part_before_saving")
                    )
                    return
                controller = self.session.controller
                steps = tuple(controller.operation_steps)
                if not steps:
                    return
                title, accepted = QtWidgets.QInputDialog.getText(
                    self,
                    tr("save_bending_plan"),
                    tr("name_of_the_verified_bending_plan"),
                )
                if not accepted or not title.strip():
                    return
                reply = QtWidgets.QMessageBox.question(
                    self, tr("confirm_bending_plan"),
                    tr("do_you_already_know_the_correct_bend_sequence_and"),
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                    QtWidgets.QMessageBox.No,
                )
                if reply != QtWidgets.QMessageBox.Yes:
                    return
                reverse = {}
                for step in steps:
                    reverse[step.operation_id] = bool(
                        self._manual_operation_orientation_overrides.get(
                            step.operation_id,
                            self._manual_orientation_overrides.get(
                                step.bend_id, False
                            )
                        )
                    )
                tooling_info = {
                    "punch":str(getattr(
                        getattr(self.tooling_setup,"punch",None),
                        "tool_id",""
                    )),
                    "die":str(getattr(
                        getattr(self.tooling_setup,"die",None),
                        "tool_id",""
                    )),
                }
                try:
                    stored = store_operator_template(
                        self.session.fold_state, steps,
                        getattr(self.session.panel_build,
                                "outline_vertices_xy", ()),
                        self.session.panel_vertices_xy,
                        tuple(step.operation_id for step in steps),
                        reverse, title=title.strip(),
                        tooling=tooling_info,
                    )
                except (BendTemplateError, OSError, ValueError) as exc:
                    self.status.setText(tr("template_not_saved") + tr_message(exc))
                    _desktop_debug_event(
                        "FAST_TEMPLATE_SAVE_ERROR",
                        error=type(exc).__name__ + ":" + str(exc),
                    )
                    return
                self.status.setText(
                    tr("plan_saved_fast_will_suggest_it_when_the_geometry").format(
                        stored["title"]
                    )
                )
                _desktop_debug_event(
                    "FAST_TEMPLATE_SAVED", title=stored["title"],
                    template_id=stored["template_id"],
                    shape_sha256=stored["shape_sha256"],
                    path=stored["path"],
                )

            def _run_fast_sequence_search(self):
                if not is_fast_search_enabled():
                    return
                from .fast_sequence_dialog import run_search
                return run_search(self, QtCore, QtWidgets, activate_task_dialog,
                                  embed_task_dialog)

            def _apply_fast_sequence_candidate(
                    self, selected, controller, operations, pinned, index,
                    visible_number=None):
                from .fast_sequence_dialog import apply_candidate
                return apply_candidate(self, selected, controller, operations, pinned,
                                       index, visible_number, _error=_error)

            def open_sequence_catalog_dialog(self):
                from freecad.bendseq.commands.sequence_catalog_dialog import show_sequence_catalog
                show_sequence_catalog(self)

            def assign_catalog_sequence(self, entry):
                """Replay an imported order and bind it to the existing simulator."""
                from freecad.bendseq.core.kinematics2d.sequence_search_2d import (
                    validate_partial_planar_prefix,
                )
                if self.session is None:
                    raise ValueError(tr("load_a_sheetmetal_part_first_e8487563"))
                if self.timer.isActive() or self.session.playback_status == PlaybackStatus.PLAYING:
                    raise ValueError(tr("stop_playback_before_changing_the_sequence"))
                sequence = tuple(entry.sequence)
                current = tuple(self.session.canonical_order)
                if (not sequence or len(sequence) > len(current)
                        or len(set(sequence)) != len(sequence)
                        or any(b not in current for b in sequence)):
                    raise ValueError(tr("the_bends_in_json_do_not_match_the_current"))
                if (entry.origin == "MANUAL" and entry.model_label
                        and entry.model_label != self.session.part_label):
                    raise ValueError(
                        tr("manual_json_belongs_to_another_part") + entry.model_label
                    )
                has_sections = has_native_sections(self.tooling_setup)
                valid, reason = validate_partial_planar_prefix(
                    self.session, self.tooling_setup, sequence,
                    match_active_bend_length=not has_sections,
                    allow_retract_warning=self.retract_warning_checkbox.isChecked(),
                    backgauge_model=None,
                )
                if not valid:
                    raise ValueError(
                        tr("repeat_2d_check_failed") + reason
                    )
                self._stop_timer()
                self.session.reset_all_bends()
                remainder = [bend for bend in current if bend not in sequence]
                self.session.set_bend_order(list(sequence) + remainder)
                is_partial = len(sequence) < len(current)
                self._partial_preview_limit = len(sequence) if is_partial else None
                self._preview_only_planar_order = sequence
                self._manual_sequence_prefix = list(sequence)
                self._close_sequence_edit_controls()
                self._sync_manual_order_input()
                self._selected_planar_gauge_order = ()
                self._selected_planar_gauge_positions = {}
                self._selected_planar_gauge_model_id = None
                self._backgauge_preview_cache.clear()
                self._conditional_bends_status.clear()
                self._populate_operations()
                self._configure_for_active_bend()
                self._sync_tooling_to_active_bend()
                self.draw()
                self._draw_flat_pattern(reset_camera=False)
                self.status.setText(
                    tr("catalog_simulation")
                    .format(len(sequence), len(current), entry.origin, reason)
                )
                self.physical_check_result.setText(
                    tr("unverified_repeating_the_2d_check_does_not_certify_3d")
                    + reason
                )
                self._trace_event(
                    "CATALOG_SEQUENCE_SELECTED",
                    sequence=list(sequence), source=entry.source,
                    evidence=entry.evidence, recheck=reason,
                    physical_status="UNVERIFIED",
                )

            def _select_saved_sequence(self):
                """Use an archived order as UNVERIFIED, never as a collision pass."""
                if self.session is None:
                    self.status.setText(tr("load_a_part_first"))
                    return
                saved = tuple(self._saved_full_sequences)
                if not saved:
                    self.status.setText(
                        tr("no_complete_2d_sequences_have_been_saved_yet")
                    )
                    return
                labels = [
                    "{}. {}".format(i + 1, " → ".join(item["bend_ids"]))
                    for i, item in enumerate(saved)
                ]
                label, accepted = QtWidgets.QInputDialog.getItem(
                    self, tr("saved_sequences"), tr("sequence_5e891e6a"),
                    labels, 0, False
                )
                if not accepted or label not in labels:
                    return
                item = saved[labels.index(label)]
                order = tuple(item["bend_ids"])
                if (len(order) != len(self.session.canonical_order)
                        or set(order) != set(self.session.canonical_order)):
                    self.status.setText(
                        tr("this_sequence_does_not_match_the_current_part")
                    )
                    return
                self._stop_timer()
                self.session.reset_all_bends()
                self.session.set_bend_order(order)
                self._manual_orientation_overrides.clear()
                orientations = item.get("orientation_by_bend", {})
                if set(orientations) == set(order):
                    self._manual_orientation_order = order
                    self._manual_orientation_by_bend = dict(orientations)
                else:
                    self._manual_orientation_order = ()
                    self._manual_orientation_by_bend = {}
                self._manual_sequence_prefix = list(order)
                self._sync_manual_order_input()
                self._manual_preview_unverified = True
                self._manual_preview_notice.show()
                self._manual_3d_verdicts.clear()
                self._manual_retract_verdicts.clear()
                self._clear_manual_check_feedback()
                self._last_manual_sequence_report = None
                self._ensure_press_cycle_controller()
                self._sync_tooling_to_active_bend()
                self._populate_operations()
                self._configure_for_active_bend()
                self.draw()
                self._draw_flat_pattern(reset_camera=False)
                self.physical_check_result.setText(
                    tr("unverified_sequence_restored_from_fcstd_run_the_collision_check")
                )
                self.status.setText(
                    tr("saved_order_selected_unverified")
                    .format(" → ".join(order))
                )

            def _update_tooling_status_label(self):
                if not self._playback_alive() or not self._qt_is_valid(self.tooling_status):
                    _desktop_debug_event(
                        "TOOLING_STATUS_UPDATE_SKIPPED", reason="host_destroyed",
                    )
                    return
                self.tooling_status.setText(_tooling_status_text(self.tooling_setup))
                self._update_press_cycle_labels()

            def _update_press_cycle_labels(self):
                if self.press_cycle is not None:
                    phase_val = getattr(getattr(self.press_cycle, "phase", None), "value", "IDLE")
                    sim_val = getattr(getattr(self.press_cycle, "simulation_mode", None), "value", "NORMAL")
                    contact_val = getattr(getattr(self.press_cycle, "contact_kind", None), "value", "SURFACE")
                    ram_z = float(getattr(self.press_cycle, "ram_z_mm", 0.0) or 0.0)
                    ram_stroke = float(getattr(self.press_cycle, "ram_stroke_mm", 0.0) or 0.0)
                    lift = self.press_cycle.assisted_retract_lift_mm()
                    self.cycle_phase_label.setText(
                        tr("cycle_phase",
                           phase=phase_val, mode=sim_val, contact=contact_val)
                        + (tr("proposed_lift_mm_unverified", lift=lift)
                           if lift > 0.0 else "")
                    )
                    self.ram_position_label.setText(
                        tr("ram_position_mm_stroke_mm",
                           height=ram_z, stroke=ram_stroke)
                    )
                else:
                    sim_val = getattr(getattr(self.cycle_config, "simulation_mode", None), "value", "NORMAL")
                    ram_z = float(getattr(self.tooling_setup, "ram_z_mm", 0.0) or 0.0)
                    ram_stroke = float(getattr(self.tooling_setup, "ram_stroke_mm", 0.0) or 0.0)
                    self.cycle_phase_label.setText(
                        tr("cycle_phase_idle_ed82db72", mode=sim_val)
                    )
                    self.ram_position_label.setText(
                        tr("ram_position_mm_stroke_mm",
                           height=ram_z, stroke=ram_stroke)
                    )

            def _virtual_clamps(self):
                """Match the centered row displayed when no explicit positions are saved."""
                from ..core.geometry_backend.io.clamp_validator import ClampValidatorError
                try:
                    config = self._current_clamp_config()
                except ClampValidatorError as exc:
                    raise ValueError(str(exc)) from exc
                machine = getattr(getattr(self, "_preview_3d", None), "_machine", None)
                width = getattr(machine, "ram_mount_width", 0.0)
                if not config.centres_mm and width:
                    count = int((width + config.gap_between_mm) / (config.width_mm + config.gap_between_mm))
                    config = replace(config, clamp_count=count)
                return config

            def _current_clamp_config(self):
                """Use per-document clamps, otherwise current library defaults."""
                if self._project_clamp_config is not None:
                    return self._project_clamp_config
                from freecad.bendseq.core.geometry_backend.io.clamp_validator import (
                    load_clamp_config,
                )
                return load_clamp_config(self.tool_library.library_root)

            def closeEvent(self, event):
                if self._closing:
                    # Qt can deliver Close multiple times to a retained MDI
                    # subwindow. Finalisation is destructive and must run once.
                    _hide_closed_workspace(self)
                    event.accept()
                    return
                _desktop_debug_event("WORKSPACE_CLOSE_STARTED", qt_state=self._qt_debug_state())
                if self._playback_alive():
                    self.timer.stop()
                self._closing = True
                # Global diagnostics must not survive the workspace that
                # installed them; they are reinstalled on explicit reopening.
                if is_debug_log_enabled():
                    from freecad.bendseq.ui.lifecycle_debug import uninstall
                    uninstall()
                # A user may close the simulator first and press Ctrl+S in
                # FreeCAD afterwards. Stage the final live JSON before losing
                # this workspace's observer; the CAD file still requires a
                # native document save. Never overwrite a stale attachment.
                if self.session is not None and self._smbs_allow_auto_embed:
                    try:
                        self._write_embedded_smbs_json(
                            self._bound_smbs_document()
                        )
                    except Exception as exc:
                        _warn("FCStd SMBS stage on viewer close failed: " + str(exc))
                if self._smbs_fcstd_observer is not None:
                    try:
                        import FreeCAD as App
                        App.removeDocumentObserver(self._smbs_fcstd_observer)
                    except Exception as exc:
                        _warn("SMBS observer removal failed: " + str(exc))
                    self._smbs_fcstd_observer = None
                self._finish_motion_trace("WORKSPACE_CLOSED")
                self.playing = False
                close_workspace_controls(self)
                self._preview_3d.release()
                super().closeEvent(event)
                _hide_closed_workspace(self)
                event.accept()
                _desktop_debug_event("WORKSPACE_CLOSE_COMPLETED")

            def _refresh_flange_warning(self, *, notify=False):
                banner = getattr(self, "_flange_warning_banner", None)
                if banner is None:
                    return
                from freecad.bendseq.core.kinematics2d.flange_die_check import assess_flanges
                die = self.tooling_setup.die
                check = assess_flanges(self.session, die)
                warnings = [tr("flange_below_die_opening", bend=bid, flange=flange,
                               opening=check["opening_mm"], minimum=check["nominal_min_flange_mm"])
                            for bid, flange in check["short_bends"]]
                if die is not None and self.session is not None:
                    if check["opening_mm"] is None:
                        warnings.append(tr("die_opening_unknown_flange_check"))
                    if check["unknown_bends"]:
                        warnings.append(tr("flange_dimensions_unknown", bends=", ".join(check["unknown_bends"])))
                text = "\n".join(warnings)
                banner.setText(text)
                banner.setVisible(bool(text))
                signature = (id(self.session), getattr(die, "tool_id", None),
                             check["opening_mm"], check["nominal_min_flange_mm"], tuple(check["dimensions_mm"].items()))
                if signature != self._flange_warning_signature:
                    self._flange_warning_signature = signature
                    _desktop_debug_event("FLANGE_DIE_CHECK", die=getattr(die, "tool_id", None),
                                         **check)
                if not text:
                    self._flange_warning_notified = None
                elif notify and signature != self._flange_warning_notified:
                    self._flange_warning_notified = signature
                    _, _, widgets = _qt()
                    widgets.QMessageBox.warning(self, tr("die_flange_warning_title"), text)

            def draw(self):
                if not self._playback_alive():
                    return False
                self._refresh_flange_warning()
                self._update_task_progress()
                self._update_loading_orientation_label()
                return self._update_3d_preview()

        return Panel(library_root=library_root)
