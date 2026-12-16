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
from freecad.bendseq.core.kinematics2d.motion_trace import MotionTraceRecorder, make_frame_record
from freecad.bendseq.core.kinematics2d.machine_section_3d import compute_machine_cutting_plane_section
from freecad.bendseq.core.kinematics2d.tooling_assembly import has_native_sections
from freecad.bendseq.core.kinematics2d.workpiece_placement_3d import WorkpiecePlacement3D
from freecad.bendseq.core.kinematics2d.machine_pose_contract import compute_machine_pose
from freecad.bendseq.core.kinematics2d.workpiece_pose_2d import WorkpiecePose2D, WorkpiecePoseError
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

        class Panel(
            QtWidgets.QWidget, ManualSequence, FlatPattern, OperationTable,
            ToolSelection, ToolAssemblyControls, MeshReview,
            CoinPreview, BackgaugePreview, ProjectStorage, PressCycleControls,
            Playback, OCCReview, OCCValidation,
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

            def _debug_session_context(self):
                """Snapshot actual operator state, without Qt or OCC objects."""
                if not is_debug_log_enabled():
                    return {}
                session = self.session
                tooling = self.tooling_setup
                return {
                    "part": session.part_label if session is not None else None,
                    "document": self._smbs_document_name,
                    "active_bend": session.active_bend_id if session is not None else None,
                    "bend_order": list(session.bend_order) if session is not None else [],
                    "manual_prefix": list(self._manual_sequence_prefix),
                    "fold_angles_deg": dict(session.fold_state.angles)
                    if session is not None else {},
                    "punch": getattr(getattr(tooling, "punch", None), "tool_id", None),
                    "die": getattr(getattr(tooling, "die", None), "tool_id", None),
                    "tool_length_virtual": bool(getattr(
                        tooling, "match_active_bend_length", False,
                    )),
                    "end_zone_allowed": bool(getattr(
                        tooling, "allow_end_zone_collision", False,
                    )),
                    "end_zone_mm": getattr(tooling, "end_zone_length_mm", None),
                    "cycle_mode": self.execution_mode.value,
                    "initial_clearance_mm": self.cycle_config.initial_clearance_mm,
                    "running": bool(self.timer.isActive()),
                    "manual_orientation_by_bend": (
                        self._manual_orientation_selection(session.bend_order)
                        if session is not None else {}
                    ),
                }

            def _debug_ui_action(self, widget, action, value=None):
                if not is_debug_log_enabled():
                    return
                try:
                    widget_name = str(widget.objectName() or "")
                    caption = (
                        widget.text() if hasattr(widget, "text") and
                        callable(widget.text) else ""
                    )
                    _desktop_debug_event(
                        "OPERATOR_UI_ACTION",
                        action=str(action),
                        widget=widget_name or type(widget).__name__,
                        widget_class=type(widget).__name__,
                        label=str(caption)[:200],
                        value=value,
                        session=self._debug_session_context(),
                    )
                except Exception:
                    # An unavailable UI log must never block input in FreeCAD.
                    pass

            def _install_automatic_debug_ui_signals(self, QtWidgets, root=None):
                """Capture user actions automatically without duplicating handlers.

                Includes controls inside the standard FreeCAD Tasks stack and
                the MDI; newly embedded specialist settings are wired too.
                No keyboard passwords or arbitrary document text is collected.
                """
                if not is_debug_log_enabled():
                    return
                for widget in (root or self).findChildren(QtWidgets.QWidget):
                    if widget.property("_smbs_debug_wired"):
                        continue
                    widget.setProperty("_smbs_debug_wired", True)
                    if isinstance(widget, QtWidgets.QAbstractButton):
                        widget.clicked.connect(
                            lambda checked=False, w=widget:
                                self._debug_ui_action(w, "CLICK", bool(checked))
                        )
                    elif isinstance(widget, QtWidgets.QComboBox):
                        widget.currentIndexChanged.connect(
                            lambda index, w=widget:
                                self._debug_ui_action(
                                    w, "SELECT", {
                                        "index": int(index),
                                        "text": str(w.currentText())[:200],
                                    },
                                )
                        )
                    elif isinstance(widget, QtWidgets.QAbstractSlider):
                        widget.sliderReleased.connect(
                            lambda w=widget:
                                self._debug_ui_action(w, "SLIDER_RELEASE", w.value())
                        )
                    elif isinstance(widget, (
                            QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox)):
                        widget.valueChanged.connect(
                            lambda val, w=widget:
                                self._debug_ui_action(w, "VALUE", val)
                        )
                    elif isinstance(widget, QtWidgets.QLineEdit):
                        widget.editingFinished.connect(
                            lambda w=widget:
                                self._debug_ui_action(w, "EDIT_FINISHED")
                        )
                    elif isinstance(widget, QtWidgets.QTabWidget):
                        widget.currentChanged.connect(
                            lambda index, w=widget:
                                self._debug_ui_action(w, "VIEW_TAB", index)
                        )

            def _install_workspace_layout(self, root, QtCore, QtWidgets):
                """Rearrange existing controls without rebuilding the simulation engine.

                Preserve all initialized widgets, signals, scene and the single QTimer.
                """
                # The existing constructor builds these items in a known order.
                entries = [root.takeAt(0) for _ in range(root.count())]
                if len(entries) != 10:
                    raise RuntimeError(
                        "Unexpected PressBrakeSim layout: {} items".format(len(entries))
                    )

                def insert(layout, item, stretch=0):
                    widget = item.widget()
                    if widget is not None:
                        layout.addWidget(widget, stretch)
                    elif item.layout() is not None:
                        nested = item.layout()
                        # QLayout taken out of the original root still has an
                        # QObject parent in some Qt/PySide versions.
                        nested.setParent(None)
                        layout.addLayout(nested, stretch)

                # MDI contains only the heading and CAD views.
                # The original status QLabel is reparented into FreeCAD Tasks.
                insert(root, entries[0])
                self._task_progress_busy = False
                self.task_progress = QtWidgets.QProgressBar(self)
                self.task_progress.setObjectName("SMBS_TaskProgress")
                self.task_progress.setTextVisible(False)
                self.task_progress.setFixedHeight(max(5, self.fontMetrics().height() // 3))
                self.task_progress.setStyleSheet(
                    "QProgressBar {background: palette(midlight); border: none; border-radius: 2px;}"
                    "QProgressBar::chunk {background: palette(highlight); border-radius: 2px;}"
                )
                self.task_progress.setRange(0, 100)
                self.task_progress.setValue(0)
                self._task_status_chip = QtWidgets.QLabel(tr("ready"), self)
                self._task_status_chip.setObjectName("SMBS_StatusChip")
                self._task_status_chip.setWordWrap(True)
                self._task_status_chip.setProperty("state", "ready")
                self._task_status_chip.setStyleSheet(
                    "QLabel#SMBS_StatusChip {padding: 3px 7px; border-radius: 6px;"
                    "border: 1px solid palette(mid);}"
                    'QLabel#SMBS_StatusChip[state="running"] {border: 1px solid palette(highlight);}'
                    'QLabel#SMBS_StatusChip[state="warning"], QLabel#SMBS_StatusChip[state="unverified"]'
                    ' {border: 1px solid #d99014;}'
                    'QLabel#SMBS_StatusChip[state="error"] {border: 1px solid #e45449;}'
                )
                self._task_progress_caption = QtWidgets.QLabel("0%", self)
                self._task_progress_caption.setObjectName("SMBS_SectionCaption")
                self._task_progress_caption.setWordWrap(True)
                self._task_result_icons = QtWidgets.QWidget(self)
                icons_layout = QtWidgets.QHBoxLayout(self._task_result_icons)
                icons_layout.setContentsMargins(0, 0, 0, 0)
                icons_layout.setSpacing(3)
                self._task_result_buttons = {}
                self._task_results = {}
                self._mesh_task_result_identity = None
                for key in (("FAST", "Mesh") if is_fast_search_enabled() else ("Mesh",)):
                    button = QtWidgets.QToolButton(self._task_result_icons)
                    button.setObjectName("SMBS_Result" + key)
                    button.setAutoRaise(True)
                    button.setIcon(QtGui.QIcon(str(_smbs_icon_path(
                        "btn_fast_result_status.svg" if key == "FAST" else "btn_mesh_result_status.svg"
                    ))))
                    button.clicked.connect(
                        lambda _checked=False, name=key: self._show_task_result(name)
                    )
                    icons_layout.addWidget(button)
                    self._task_result_buttons[key] = button
                    self._set_task_result(key, "idle", tr("check_has_not_run_yet")
                                          if key == "Mesh" else tr("search_has_not_run_yet"))
                status_font = self._task_status_chip.font()
                status_font.setBold(True)
                self._task_status_chip.setFont(status_font)

                views = QtWidgets.QTabWidget(self)
                views.setObjectName("SMBS_ViewerTabs")
                from freecad.bendseq.ui.pressbrake_theme import style_tabs
                style_tabs(views)
                self._last_3d_frame_at = -1.0
                self._last_3d_debug_at = -1.0
                self._last_3d_rendered_bend = None
                self._coin_fold_mesh_key = None
                self._coin_fold_mesh_faces = ()
                self._coin_last_error = None
                if self._preview_3d._native:
                    self._preview_3d.hide()
                else:
                    views.addTab(self._preview_3d, QtGui.QIcon(str(
                        _smbs_icon_path("btn_coin3d_tab.svg")
                    )), "Coin3D")
                self._flat_view = Canvas(bend_click_callback=self._select_flat_bend)
                self._flat_view.setObjectName("SMBS_FlatPattern_ManualOrder")
                self._create_flat_scene()
                views.addTab(self._flat_view, QtGui.QIcon(str(
                    _smbs_icon_path("btn_flat_sequence_tab.svg")
                )), tr("flat_pattern_sequence"))
                views.currentChanged.connect(self._on_view_changed)

                class CurrentTaskStack(QtWidgets.QStackedWidget):
                    """Native scroll height is determined by the visible page."""
                    def sizeHint(self):
                        page = self.currentWidget()
                        return page.sizeHint() if page is not None else super().sizeHint()

                    def minimumSizeHint(self):
                        page = self.currentWidget()
                        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()

                controls = CurrentTaskStack()
                controls.setObjectName("SMBS_TaskStack")
                controls.setSizePolicy(QtWidgets.QSizePolicy.Preferred,
                                       QtWidgets.QSizePolicy.Preferred)
                controls.currentChanged.connect(lambda *_: controls.updateGeometry())

                from freecad.bendseq.ui.pressbrake_theme import (
                    OUTER_MARGIN, SECTION_GAP, section_card, style_action,
                )

                def card(title):
                    return section_card(QtCore, QtWidgets, title)

                def scroll_task_page(content, name):
                    # Scroll the CONTENT of each task tab (not the tab bar).
                    # A minimum-size layout prevents Qt from compressing the
                    # controls into the viewport and overlapping them.
                    content.setObjectName("SMBS_TaskContent")
                    content.layout().setContentsMargins(
                        OUTER_MARGIN, OUTER_MARGIN,
                        OUTER_MARGIN, OUTER_MARGIN,
                    )
                    content.layout().setSpacing(SECTION_GAP)
                    # The page must be able to shrink with the FreeCAD dock.
                    content.layout().setSizeConstraint(
                        QtWidgets.QLayout.SetDefaultConstraint
                    )
                    # FreeCAD's native Tasks dock already provides its own
                    # scrolling. A nested QScrollArea creates the unwanted
                    # second scrollbar and steals wheel events from controls.
                    content.setObjectName(name)
                    content.setMinimumSize(0, 0)
                    content.setSizePolicy(
                        QtWidgets.QSizePolicy.Preferred,
                        QtWidgets.QSizePolicy.Minimum
                    )
                    return content

                # Main Task Panel uses the same 20/16px engineering card grid
                # as the preview design. No duplicate playback/controller widgets.
                simulation = QtWidgets.QWidget()
                sim_layout = QtWidgets.QVBoxLayout(simulation)
                # The native Tasks header already says "Simulation": no duplicate
                # section title or large diagnostic card above playback.
                playback = QtWidgets.QWidget(simulation)
                playback.setObjectName("SMBS_FixedPlayback")
                playback_layout = QtWidgets.QVBoxLayout(playback)
                playback_layout.setContentsMargins(0, 0, 0, 0)
                playback_layout.setSpacing(SECTION_GAP)
                sim_layout.addWidget(playback)
                body = QtWidgets.QWidget()
                sim_body = QtWidgets.QVBoxLayout(body)
                sim_body.setContentsMargins(0, 0, 0, 0)
                # Same native TaskView scrolling as SheetMetal and CAM.
                sim_layout.addWidget(body)
                for btn in (
                    self.add_part_btn, self.reset_btn, self.prev_step_btn, self.next_step_btn,
                    self.fit_btn,
                ):
                    style_action(btn, compact=True)
                self.add_part_btn.setObjectName("SMBS_AddPart")
                style_action(self.play_btn, primary=True, compact=True)
                insert(playback_layout, entries[5])  # Reset / Prev / Play-Pause / Next / Fit
                self.slider.setToolTip(
                    tr("drag_the_slider_to_preview_the_active_operation_between")
                )
                insert(playback_layout, entries[6])  # angle slider
                self._manual_preview_notice = QtWidgets.QLabel(
                    tr("manual_preview_collisions_unchecked")
                )
                self._manual_preview_notice.setWordWrap(True)
                self._manual_preview_notice.hide()
                sim_body.addWidget(self._manual_preview_notice)

                sim_body.setSpacing(SECTION_GAP)
                self._coin_frame_status = QtWidgets.QLabel()
                self._coin_frame_status.setWordWrap(True)
                sim_body.addWidget(self._coin_frame_status)
                self.machine_preview_checkbox = QtWidgets.QCheckBox(tr("show_machine"))
                self.machine_preview_checkbox.setChecked(True)
                self.machine_preview_checkbox.toggled.connect(lambda: self.draw())
                sim_body.addWidget(self.machine_preview_checkbox)
                self._page_simulation = scroll_task_page(
                    simulation, "SMBS_SimulationScroll"
                )
                order_card, order_body = card(tr("manual_bend_order_and_checks"))
                self.manual_order_input = QtWidgets.QLineEdit()
                self.manual_order_input.setObjectName("SMBS_ManualOrderInput")
                self.manual_order_input.setAccessibleName(tr("bend_sequence"))
                self.manual_order_input.setPlaceholderText(tr("order_for_example_2_1_3_4"))
                self.manual_order_input.setToolTip(
                    tr("enter_the_flat_pattern_bend_labels_such_as_2")
                )
                self.manual_order_input.returnPressed.connect(self._apply_typed_manual_order)
                order_body.addWidget(self.manual_order_input)
                select_lines = QtWidgets.QToolButton()
                select_lines.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
                order_body.addWidget(style_action(select_lines, compact=True))
                # Sequence guidance belongs in tooltips, not a permanent
                # multi-line paragraph above operator controls.
                for btn in (
                    self.move_up_btn, self.move_down_btn, self.restore_order_btn,
                ):
                    style_action(btn, compact=True)
                insert(order_body, entries[7])  # move up/down/restore grid

                undo_row = QtWidgets.QVBoxLayout()
                undo_row.setSpacing(SECTION_GAP)
                self.manual_undo_btn = style_action(
                    QtWidgets.QPushButton(tr("undo_line"))
                )
                self.manual_undo_btn.clicked.connect(self._undo_manual_bend)
                self.manual_clear_btn = style_action(
                    QtWidgets.QPushButton(tr("clear"))
                )
                self.manual_clear_btn.clicked.connect(self._clear_manual_order)
                undo_row.addWidget(self.manual_undo_btn)
                undo_row.addWidget(self.manual_clear_btn)
                order_body.addLayout(undo_row)
                self.saved_sequences_btn = style_action(
                    QtWidgets.QPushButton(tr("saved_sequences")), compact=True
                )
                self.saved_sequences_btn.setToolTip(
                    tr("load_a_manual_sequence_saved_in_this_fcstd_document")
                )
                self.saved_sequences_btn.clicked.connect(
                    self._select_saved_sequence
                )
                order_body.addWidget(self.saved_sequences_btn)
                self.auto_orientation_checkbox = QtWidgets.QCheckBox(
                    tr("select_workpiece_orientation_0_180")
                )
                self.auto_orientation_checkbox.setChecked(True)
                self.auto_orientation_checkbox.setToolTip(
                    tr("occ_can_try_the_opposite_orientation_for_automatically_placed")
                )
                self.auto_orientation_checkbox.setParent(self)
                self.auto_orientation_checkbox.hide()
                self.operations.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
                self.operations.header().setResizeContentsPrecision(24)
                self.operations.header().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
                self.operations.header().setStretchLastSection(True)
                self.operations.setStyleSheet(
                    "QTreeWidget#SMBS_Operations {border: 1px solid palette(mid); border-radius: 8px;}"
                    "QTreeWidget#SMBS_Operations::item {padding: 4px 2px;}"
                    "QHeaderView::section {padding: 4px; border: none;"
                    " border-bottom: 1px solid palette(mid);}"
                )
                self.operations.setMaximumHeight(16777215)
                self.operations.setSizePolicy(
                    QtWidgets.QSizePolicy.Expanding,
                    QtWidgets.QSizePolicy.Expanding,
                )
                insert(order_body, entries[8], 1)  # actual sequence table
                self.manual_simulate_btn = style_action(
                    QtWidgets.QPushButton(tr("simulate_without_checking")), compact=True
                )
                self.manual_simulate_btn.setToolTip(
                    tr("preview_the_manual_sequence_using_the_latest_valid_3d")
                )
                self.manual_simulate_btn.clicked.connect(
                    lambda: self.simulate_manual_order_unverified()
                )
                # Orientation evidence remains in the status and tooltips.
                self.manual_validate_3d_btn = style_action(
                    QtWidgets.QPushButton(tr("check_and_show")), primary=True
                )
                self.manual_validate_3d_btn.setObjectName(
                    "SMBS_ManualNative3DCheck"
                )
                self.manual_validate_3d_btn.setToolTip(
                    tr("check_selected_bends_with_the_fcstd_punch_and_die")
                )
                self.manual_validate_3d_btn.clicked.connect(
                    lambda: self._validate_export_manual_order(show_preview=True)
                )
                self.manual_lift_probe_btn = style_action(
                    QtWidgets.QPushButton(tr("check_occ_lift_and_show_movement")),
                    compact=True,
                )
                self.manual_lift_probe_btn.setObjectName("SMBS_ManualAssistedRetractProbe")
                self.manual_lift_probe_btn.setToolTip(
                    tr("available_after_a_confirmed_punch_collision_during_retract_tests")
                )
                self.manual_lift_probe_btn.clicked.connect(self._inspect_assisted_retract)
                self.manual_lift_probe_btn.setEnabled(False)
                self.manual_lift_preview_btn = style_action(
                    QtWidgets.QPushButton(tr("preview_assisted_lift_in_simulation")),
                    compact=True,
                )
                self.manual_lift_preview_btn.setObjectName("SMBS_ManualAssistedRetractPreview")
                self.manual_lift_preview_btn.setToolTip(
                    tr("play_the_full_cycle_and_preview_the_proposed_lift")
                )
                self.manual_lift_preview_btn.clicked.connect(self._play_assisted_retract_preview)
                self.manual_lift_preview_btn.setEnabled(False)
                self.manual_release_probe_btn = style_action(
                    QtWidgets.QPushButton(tr("check_lateral_withdrawal_with_occ")),
                    compact=True,
                )
                self.manual_release_probe_btn.setObjectName("SMBS_ManualAssistedReleaseProbe")
                self.manual_release_probe_btn.setToolTip(
                    tr("explore_lateral_withdrawal_in_both_machine_y_directions_after")
                )
                self.manual_release_probe_btn.clicked.connect(self._inspect_assisted_release)
                self.manual_release_probe_btn.setEnabled(False)
                self.manual_validate_3d_btn.setParent(self)
                self.manual_validate_3d_btn.hide()
                self.manual_lift_probe_btn.setParent(self)
                self.manual_lift_probe_btn.hide()
                self.manual_lift_preview_btn.setParent(self)
                self.manual_lift_preview_btn.hide()
                self.manual_release_probe_btn.setParent(self)
                self.manual_release_probe_btn.hide()
                self.manual_lift_probe_hint = QtWidgets.QLabel(
                    tr("assisted_lift_is_experimental_first_identify_a_punch_collision")
                )
                self.manual_lift_probe_hint.setWordWrap(True)
                self.manual_lift_probe_hint.hide()
                # Verification must have a visible result in the Manual
                # workspace, not a file-save dialog as its only feedback.
                self.manual_check_summary = QtWidgets.QLabel(
                    tr("select_bends_and_start_the_check")
                )
                self.manual_check_summary.setWordWrap(True)
                self.manual_check_summary.setObjectName("SMBS_ManualCheckSummary")
                order_body.insertWidget(2, self.manual_check_summary)
                order_body.insertWidget(3, self.manual_simulate_btn)
                self.manual_check_details = QtWidgets.QPlainTextEdit()
                self.manual_check_details.setObjectName("SMBS_ManualCheckDetails")
                self.manual_check_details.setReadOnly(True)
                self.manual_check_details.setMaximumHeight(160)
                self.manual_check_details.setPlaceholderText(
                    tr("results_for_each_checked_bend_will_appear_here")
                )
                self.manual_check_details.hide()
                order_body.addWidget(self.manual_check_details)
                self.manual_show_collision_btn = style_action(
                    QtWidgets.QPushButton(tr("show_collision_in_3d"))
                )
                self.manual_show_collision_btn.setObjectName(
                    "SMBS_ShowNativeCollision"
                )
                self.manual_show_collision_btn.setToolTip(
                    tr("open_the_3d_viewer_at_the_collision_pose_red")
                )
                self.manual_show_collision_btn.clicked.connect(
                    self._show_first_collision_in_3d
                )
                self.manual_show_collision_btn.setEnabled(False)
                self.manual_show_collision_btn.hide()
                self.manual_exact_occ_btn = style_action(
                    QtWidgets.QPushButton(tr("open_exact_occ_overlap")),
                    compact=True,
                )
                self.manual_exact_occ_btn.setObjectName(
                    "SMBS_OpenExactNativeOCCCollision"
                )
                self.manual_exact_occ_btn.setToolTip(
                    tr("open_an_unsaved_freecad_document_with_the_actual_tools")
                )
                self.manual_exact_occ_btn.clicked.connect(
                    self._open_exact_collision_inspector
                )
                self.manual_exact_occ_btn.setEnabled(False)
                self.manual_exact_occ_btn.hide()
                order_body.addWidget(self.manual_show_collision_btn)
                order_body.addWidget(self.manual_exact_occ_btn)
                sim_body.addWidget(order_card, 1)
                # Keep the live sequence directly beneath the fixed controls.
                playback_layout.addWidget(self.operations, 1)
                self.fast_save_template_btn = style_action(
                    QtWidgets.QPushButton(tr("save_verified_bend_template")),
                    compact=True,
                )
                self.fast_save_template_btn.setObjectName(
                    "SMBS_SaveOperatorBendTemplate"
                )
                self.fast_save_template_btn.setToolTip(
                    tr("save_the_known_sequence_and_orientations_as_a_template")
                )
                self.fast_save_template_btn.clicked.connect(
                    self._save_operator_bend_template
                )
                playback_layout.addWidget(self.fast_save_template_btn)
                self.fast_save_template_btn.setVisible(is_fast_search_enabled())
                order_card.hide()
                for widget in (self.manual_order_input, self.manual_simulate_btn,
                               self.saved_sequences_btn, self.manual_check_summary):
                    widget.hide()
                select_lines.setAccessibleName(tr("select_bend_lines_edit_order"))
                set_action_icon(select_lines, "btn_select_bend_lines.svg")
                select_lines.setToolTip(tr("select_bend_lines_edit_order"))
                fit_layout = self._playback_button_grid
                index = fit_layout.indexOf(self.fit_btn)
                row, column, _rs, _cs = fit_layout.getItemPosition(index)
                fit_layout.addWidget(select_lines, row, column + 1)
                edit_controls = QtWidgets.QWidget()
                edit_layout = QtWidgets.QHBoxLayout(edit_controls)
                edit_layout.setContentsMargins(0, 0, 0, 0)
                edit_layout.setSpacing(3)
                for button in (self.move_up_btn, self.move_down_btn,
                               self.restore_order_btn, self.manual_undo_btn):
                    edit_layout.addWidget(button)
                cancel_edit = QtWidgets.QPushButton(tr("cancel"))
                set_action_icon(cancel_edit, "btn_cancel_editing.svg")
                edit_layout.addWidget(cancel_edit)
                for button, hint in (
                    (self.move_up_btn, tr("move_up")),
                    (self.move_down_btn, tr("move_down")),
                    (self.restore_order_btn, tr("restore_order")),
                    (self.manual_undo_btn, tr("undo_last_line")),
                    (cancel_edit, tr("cancel_editing")),
                ):
                    style_action(button, compact=True)
                    button.setText("")
                    button.setAccessibleName(hint)
                    button.setToolTip(hint)
                    button.setMinimumWidth(24)
                    button.setMaximumWidth(16777215)
                    button.setSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                         QtWidgets.QSizePolicy.Fixed)
                    edit_layout.setStretch(edit_layout.indexOf(button), 1)
                playback_layout.insertWidget(0, edit_controls)
                edit_controls.hide()
                playback_buttons = (self.reset_btn, self.prev_step_btn,
                                    self.play_btn, self.next_step_btn)

                def close_sequence_edit_controls():
                    # Only lightweight widget state, safe during FAST commit.
                    self._manual_selection_enabled = False
                    edit_controls.hide()
                    select_lines.setAccessibleName(tr("select_bend_lines_edit_order"))
                    set_action_icon(select_lines, "btn_select_bend_lines.svg")
                    select_lines.setToolTip(tr("select_bend_lines_edit_order"))
                    for button in playback_buttons:
                        button.show()

                self._close_sequence_edit_controls = close_sequence_edit_controls

                def finish_sequence(*, cancel):
                    if self.session is not None and cancel:
                        self._apply_manual_order(self._sequence_before_edit)
                        self._manual_sequence_prefix = list(self._prefix_before_edit)
                        self._sync_manual_order_input()
                    close_sequence_edit_controls()
                    if self.session is not None:
                        self._configure_for_active_bend()
                        self._draw_flat_pattern(reset_camera=False)

                def toggle_sequence():
                    if self.session is None:
                        self.activate_manual_mode()
                    elif not edit_controls.isHidden():
                        finish_sequence(cancel=False)
                    else:
                        self._sequence_before_edit = list(self.session.bend_order)
                        self._prefix_before_edit = list(self._manual_sequence_prefix)
                        self.activate_manual_mode()
                        edit_controls.show()
                        select_lines.setAccessibleName(tr("apply_bend_sequence"))
                        set_action_icon(select_lines, "btn_apply.svg")
                        select_lines.setToolTip(tr("apply_bend_sequence"))
                        for button in playback_buttons:
                            button.hide()
                        self._update_operations_visual_state()

                select_lines.clicked.connect(toggle_sequence)
                cancel_edit.clicked.connect(lambda: finish_sequence(cancel=True))
                # One shared collision navigator follows the Mesh result across pages.
                self.mesh_show_collision_btn = style_action(
                    QtWidgets.QPushButton(tr("show_collision_in_3d"), self), compact=True,
                )
                self.mesh_show_collision_btn.setToolTip(
                    tr("show_the_next_confirmed_collision_return_to_the_standard")
                )
                self.mesh_show_collision_btn.clicked.connect(self._show_next_mesh_collision)
                self.mesh_show_collision_btn.hide()
                self.mesh_show_collision_btn.setAccessibleName(tr("mesh_next_view"))

                # RETRACT warning belongs to Settings, not Simulation.
                self.retract_warning_checkbox = QtWidgets.QCheckBox(
                    tr("retract_continue_2d_search_with_a_warning")
                )
                self.retract_warning_checkbox.setChecked(False)
                self.retract_warning_checkbox.setToolTip(
                    tr("diagnostic_only_approach_bending_bottom_and_backgauge_intersections_block")
                )

                tooling = QtWidgets.QWidget()
                td_layout = QtWidgets.QVBoxLayout(tooling)
                tooling_card, tooling_body = card("")
                # One tooling context from the native toolbar, with exactly
                # two internal pages requested by the operator.
                tool_main = QtWidgets.QWidget()
                tool_main_layout = QtWidgets.QFormLayout(tool_main)
                tool_main_layout.setContentsMargins(0, 0, 0, 0)
                tool_main_layout.setSpacing(SECTION_GAP)
                tool_main_layout.setFieldGrowthPolicy(
                    QtWidgets.QFormLayout.AllNonFixedFieldsGrow
                )
                # Wrap long translated field names when the dock is narrow.
                tool_main_layout.setRowWrapPolicy(
                    QtWidgets.QFormLayout.WrapLongRows
                )
                tool_main_layout.setLabelAlignment(
                    QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter
                )
                for combo in (self.select_punch_combo, self.select_die_combo):
                    combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
                    combo.setMinimumContentsLength(8)
                self.select_punch_combo.setMinimumWidth(0)
                self.select_die_combo.setMinimumWidth(0)
                self.select_punch_combo.setSizePolicy(
                    QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed
                )
                self.select_die_combo.setSizePolicy(
                    QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed
                )
                tool_main_layout.addRow(tr("punch"), self.select_punch_combo)
                tool_main_layout.addRow(tr("die"), self.select_die_combo)
                # Keep diagnostics in the shared task status area, not
                # as an extra paragraph below the two selectors.
                self.tooling_status.setParent(self)
                self.tooling_status.hide()
                tooling_body.addWidget(tool_main)
                self.tool_library_btn = style_action(
                    QtWidgets.QPushButton(tr("tooling_library"))
                )
                self.tool_library_btn.clicked.connect(self.open_full_tooling_library)
                tooling_body.addWidget(self.tool_library_btn)
                td_layout.addWidget(tooling_card)
                td_layout.setAlignment(QtCore.Qt.AlignTop)
                self._page_tooling = scroll_task_page(
                    tooling, "SMBS_ToolingScroll"
                )
                # All active tooling widgets have been reparented.
                self.tooling_group.deleteLater()

                settings = QtWidgets.QWidget()
                settings_layout = QtWidgets.QVBoxLayout(settings)
                advanced = QtWidgets.QWidget(settings)
                advanced_layout = QtWidgets.QVBoxLayout(advanced)
                advanced_layout.setContentsMargins(0, 0, 0, 0)
                advanced_layout.setSpacing(SECTION_GAP)

                cycle_card, cycle_body = card(tr("simulation_mode"))
                style_action(self.cycle_config_btn)
                insert(cycle_body, entries[3])  # Mode / Full Cycle / Speed
                # Only used by automatic search: deliberately hidden in ManualMode.
                self.retract_warning_checkbox.hide()
                settings_layout.addWidget(cycle_card)

                from freecad.bendseq.core.kinematics2d.operation_cost import OperationWeights
                preferences = NativePreferences(QtCore)
                self._operation_weights = {
                    key: float(preferences.value("operation_weights/" + key, default, type=float))
                    for key, default in OperationWeights().to_dict().items()
                }

                diagnostics_card, diagnostics_body = card(
                    tr("results_diagnostics")
                )
                diagnostics_body.addWidget(self.physical_check_result)
                insert(diagnostics_body, entries[9])
                advanced_layout.addWidget(diagnostics_card)

                if is_debug_log_enabled():
                    self.trace_checkbox = QtWidgets.QCheckBox(self)
                    self.trace_checkbox.hide()
                    self.trace_status = QtWidgets.QLabel(self)
                    self.trace_status.hide()

                advanced_toggle = style_action(
                    QtWidgets.QPushButton(tr("advanced")), compact=True
                )
                advanced_toggle.setCheckable(True)
                set_action_icon(advanced_toggle, "btn_advanced.svg")
                advanced_toggle.setChecked(False)
                advanced_toggle.setToolTip(
                    tr("tooling_parameters_additional_occ_checks_and_diagnostics")
                )
                advanced_toggle.toggled.connect(advanced.setVisible)
                settings_layout.addWidget(advanced_toggle)
                settings_layout.addWidget(advanced)
                advanced.hide()
                settings_layout.addStretch(1)
                self._page_settings = scroll_task_page(
                    settings, "SMBS_SettingsScroll"
                )

                # Core pages match the operator toolbar actions.
                # Only the selected page is shown. Specialist QDialogs may be
                # temporarily added and removed without creating tabs.
                page_specs = (
                    (tr("tooling_ab652d22"), self._page_tooling),
                    (tr("simulation"), self._page_simulation),
                    (tr("settings"), self._page_settings),
                )
                self._task_page_titles = {}
                for name, page in page_specs:
                    controls.addWidget(page)
                    self._task_page_titles[page] = name
                root.addWidget(views, 1)
                self._viewer_tabs = views
                self._task_stack = controls
                self._native_task_panel = None
                self.show_task_panel_btn = QtWidgets.QPushButton(tr("show_controls"))
                self.show_task_panel_btn.setObjectName("SMBS_ShowTaskPanel")
                self.show_task_panel_btn.clicked.connect(
                    lambda: show_workspace_controls(self)
                )
                root.addWidget(self.show_task_panel_btn)
                self.show_task_panel_btn.hide()
                self._apply_svg_button_icons()
                self._task_stack.installEventFilter(self)
                self._apply_context_width(360)

            def _apply_context_width(self, width):
                """Keep operator information useful at narrow Tasks widths."""
                compact = int(width) < 590
                # Keep orientation and verdicts visible in the narrow Tasks pane.
                for col in (3, 4, 5, 6):
                    self.operations.setColumnHidden(col, compact)

            def eventFilter(self, watched, event):
                if (getattr(self, "_task_stack", None) is watched
                        and event.type() == QtCore.QEvent.Resize):
                    self._apply_context_width(event.size().width())
                return super().eventFilter(watched, event)

            def _on_task_status_change(self, message):
                """Refresh native Tasks severity when handlers call status.setText."""
                if not hasattr(self, "_task_status_chip"):
                    return
                from freecad.bendseq.ui.pressbrake_theme import classify_status
                state, caption = classify_status(message)
                if getattr(self, "_task_progress_busy", False):
                    state, caption = "running", "Running"
                badge = self._task_status_chip
                if badge.property("state") != state:
                    badge.setProperty("state", state)
                    badge.style().unpolish(badge)
                    badge.style().polish(badge)
                badge.setText(tr({
                    "Ready": "ready", "Running": "working",
                    "Warning": "warning", "Error": "error",
                    "Unverified": "unverified_5f496335",
                }.get(caption, caption)))

            def _on_physical_result_change(self, message):
                # Status-bar reports the last actual validation outcome,
                # never a synthetic success badge.
                if hasattr(self, "status") and not getattr(
                    self, "_task_progress_busy", False
                ):
                    self.status.setText(str(message))

            def _set_task_busy(self, busy):
                """Use indeterminate progress for unbounded DFS/OCC searches."""
                self._task_progress_busy = bool(busy)
                if busy:
                    self.task_progress.setRange(0, 0)
                    self._task_progress_caption.clear()
                else:
                    self.task_progress.setRange(0, 100)
                    self._update_task_progress()
                self._on_task_status_change(self.status.text())

            def _set_task_result(self, key, state, summary, details="", findings=""):
                if key == "FAST" and not is_fast_search_enabled():
                    return
                summary, details, findings = (tr_message(value) for value in (summary, details, findings))
                button = self._task_result_buttons[key]
                prefix = "fast" if key == "FAST" else "mesh"
                filename = (f"btn_{prefix}_result_status.svg" if state == "idle"
                            else f"status_{prefix}_{state}.svg")
                set_action_icon(button, filename, compact=True)
                button.setToolTip(f"{key} — {summary}")
                button.setAccessibleName(f"{key} — {summary}")
                self._task_results[key] = (summary, details, findings)
                if key == "Mesh" and state in ("idle", "running"):
                    self._mesh_task_result_identity = None

            def _show_task_result(self, key):
                if key == "FAST" and not is_fast_search_enabled():
                    return
                if (key == "Mesh" and self._mesh_task_result_identity is not None
                        and (self.session is None
                             or self._mesh_task_result_identity != self._mesh_preview_identity())):
                    self._set_task_result(
                        "Mesh", "warning", tr("part_sequence_or_tooling_has_changed"),
                        tr("run_mesh_again_for_the_current_setup"),
                    )
                    self._mesh_task_result_identity = None
                summary, details, findings = self._task_results[key]
                box = QtWidgets.QMessageBox(self)
                box.setWindowTitle(key)
                box.setTextFormat(QtCore.Qt.PlainText)
                box.setText(summary)
                if details:
                    box.setInformativeText(details)
                if findings:
                    box.setDetailedText(findings)
                (getattr(box, "exec", None) or box.exec_)()

            def _update_task_progress(self):
                """Known geometric bend progress, never DFS search percentage."""
                if getattr(self, "_task_progress_busy", False):
                    return
                session = self.session
                if session is None or not getattr(session, "bend_order", None):
                    self.task_progress.setValue(0)
                    self._task_progress_caption.setText("0%")
                    return
                n = len(session.bend_order)
                idx = min(n, max(0, int(session.active_bend_index)))
                try:
                    angle = float(session.current_angle_deg)
                    target = abs(float(session.target_angle_deg))
                    fraction = (
                        min(1.0, abs(angle) / target) if target > 1e-8 else 0.0
                    )
                except (ValueError, TypeError, AttributeError, ZeroDivisionError):
                    fraction = 0.0
                if session.playback_status == PlaybackStatus.COMPLETED:
                    idx, fraction = n, 0.0
                value = min(100, max(0, int(
                    round(100.0 * (idx + fraction) / n)
                )))
                if self.task_progress.value() != value:
                    self.task_progress.setValue(value)
                caption = tr("bends_5f815307").format(value)
                if self._task_progress_caption.text() != caption:
                    self._task_progress_caption.setText(caption)

            def open_tooling_settings_dialog(self):
                """Show the single tooling page, without nested tabs."""
                show_workspace_controls(self, tab=0)

            def open_settings_dialog(self):
                """Show all configuration controls on one contextual page."""
                show_workspace_controls(self, tab=2)

            def _apply_svg_button_icons(self):
                """Use the same industrial SVG family in task controls.

                Only the visual presentation is modified. The existing
                QPushButton instances, signals and enabled states are retained.
                QtSvg renders the assets in FreeCAD's bundled Qt runtime.
                """
                icon_pairs = (
                    (self.play_btn, "btn_play.svg"),
                    (self.prev_step_btn, "btn_previous_step.svg"),
                    (self.next_step_btn, "btn_next_step.svg"),
                    (self.reset_btn, "btn_simulation_reset.svg"),
                    (self.fit_btn, "btn_fit_view.svg"),
                    (self.move_up_btn, "btn_move_up.svg"),
                    (self.move_down_btn, "btn_move_down.svg"),
                    (self.saved_sequences_btn, "btn_saved_sequences.svg"),
                    (self.manual_simulate_btn, "btn_simulate_without_checking.svg"),
                    (self.manual_validate_3d_btn, "btn_check_and_show.svg"),
                    (self.manual_lift_probe_btn, "btn_occ_lift.svg"),
                    (self.manual_lift_preview_btn, "btn_lift_preview.svg"),
                    (self.manual_release_probe_btn, "btn_occ_withdraw.svg"),
                    (self.manual_show_collision_btn, "btn_show_collision_3d.svg"),
                    (self.manual_exact_occ_btn, "btn_occ_overlap.svg"),
                    (self.fast_save_template_btn, "btn_save_bend_template.svg"),
                    (self.mesh_show_collision_btn, "btn_mesh_collisions.svg"),
                    (self.restore_order_btn, "btn_restore_order.svg"),
                    (self.manual_undo_btn, "btn_undo_last_line.svg"),
                    (self.manual_clear_btn, "btn_clear_order.svg"),
                    (self.show_task_panel_btn, "btn_show_controls.svg"),
                    (self.tool_library_btn, "btn_simulation_tool_library.svg"),
                    (self.cycle_config_btn, "btn_cycle_settings.svg"),
                )
                for widget, icon_name in icon_pairs:
                    set_action_icon(widget, icon_name)
                for widget in (self.reset_btn, self.prev_step_btn, self.play_btn,
                               self.next_step_btn, self.fit_btn):
                    widget.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
                    if not widget.accessibleName():
                        widget.setAccessibleName(widget.toolTip() or widget.text())

            def _on_trace_checkbox_toggled(self, enabled):
                if not is_debug_log_enabled():
                    return
                if enabled:
                    if self.session is not None:
                        self._start_motion_trace(manual=True)
                    else:
                        self.trace_status.setText(
                            tr("load_a_part_first_recording_will_start_with_play").format(self._trace_directory)
                        )
                else:
                    self._finish_motion_trace("RECORDING_DISABLED")

            def _choose_trace_directory(self):
                if not is_debug_log_enabled():
                    return
                if self.motion_trace is not None and self.motion_trace.is_open:
                    self.trace_status.setText(
                        tr("finish_the_current_recording_before_changing_folders")
                    )
                    return
                chosen = QtWidgets.QFileDialog.getExistingDirectory(
                    self, tr("select_a_folder_for_jsonl_and_json_recording"),
                    str(self._trace_directory.parent)
                )
                if not chosen:
                    return
                try:
                    target = Path(chosen).expanduser().resolve()
                    target.mkdir(parents=True, exist_ok=True)
                    self._trace_directory = target
                    self.trace_status.setText(
                        tr("recording_folder_click_start_jsonl_recording").format(
                            self._trace_directory
                        )
                    )
                except OSError as exc:
                    self.trace_status.setText(
                        tr("could_not_access_directory").format(chosen, exc)
                    )

            def _open_trace_directory(self):
                if not is_debug_log_enabled():
                    return
                try:
                    self._trace_directory.mkdir(parents=True, exist_ok=True)
                    target = QtCore.QUrl.fromLocalFile(
                        str(self._trace_directory.resolve())
                    )
                    if not QtGui.QDesktopServices.openUrl(target):
                        raise OSError("System file manager refused to open the folder")
                except Exception as exc:
                    message = tr("could_not_open_recording_folder").format(
                        self._trace_directory, exc
                    )
                    self.trace_status.setText(message)
                    _warn(message)

            def _start_motion_trace(self, manual=False):
                if not is_debug_log_enabled():
                    return
                if self.session is None:
                    if manual:
                        self.trace_status.setText(
                            tr("load_a_part_before_starting_the_recording")
                        )
                    return
                if not hasattr(self, "trace_checkbox") or (not manual and not self.trace_checkbox.isChecked()):
                    return
                if self.motion_trace is not None and self.motion_trace.is_open:
                    self.trace_status.setText(
                        tr("recording_continues").format(self.motion_trace.path)
                    )
                    return
                try:
                    self._trace_directory.mkdir(parents=True, exist_ok=True)
                    # The human project version is the one published by
                    # the FreeCAD add-on. The fingerprint identifies this
                    # *exact* GUI source even without a .git directory.
                    from freecad.bendseq import __version__ as project_version
                    module_path = Path(__file__).resolve()
                    try:
                        source_digest = hashlib.sha256(
                            module_path.read_bytes()
                        ).hexdigest()
                    except OSError as exc:
                        source_digest = "READ_ERROR: {}".format(exc)
                    trace = MotionTraceRecorder(
                        self._trace_directory,
                        project_version=project_version,
                        project_channel="2D",
                        build_id=source_digest,
                    )
                    filename = trace.start()
                    self.motion_trace = trace
                    if manual and not self.trace_checkbox.isChecked():
                        self.trace_checkbox.blockSignals(True)
                        self.trace_checkbox.setChecked(True)
                        self.trace_checkbox.blockSignals(False)
                    bend_graph_data = None
                    if getattr(self.session, "fold_state", None) is not None:
                        fs = self.session.fold_state
                        bend_graph_data = {
                            bid: {
                                "fixed_panel": getattr(bend, "fixed_panel", None),
                                "moving_panel": getattr(bend, "moving_panel", None),
                                "angle_deg": getattr(bend, "angle_deg", None),
                            }
                            for bid, bend in getattr(fs, "bends", {}).items()
                        }
                    trace.event(
                        "RECORDING_STARTED",
                        active_bend=str(self.session.active_bend_id),
                        order=list(self.session.bend_order),
                        part_label=str(self.session.part_label),
                        mode=self.execution_mode.value,
                        bends_topology=bend_graph_data,
                        loading_orientation_by_bend=(
                            self._effective_loading_orientation_map()
                        ),
                        loading_orientation_status=(
                            self._ergonomic_loading_status
                        ),
                        selected_planar_prefix=list(
                            self._selected_planar_gauge_order
                        ),
                    )
                    # Runtime evidence: distinguishes actual executed Python
                    # module from a checkout path, without guessing from the
                    # FreeCAD menu or the user-selected git branch.
                    trace.event(
                        "RUNTIME_MODULE",
                        module_path=str(module_path),
                        sha256=source_digest,
                        python_version=sys.version.split()[0],
                        mode=self.execution_mode.value,
                        project_version=project_version,
                        project_channel="2D",
                        build_id=source_digest,
                    )
                    # Requirement 10: Log versions and SHAs of kinematic modules
                    import freecad.bendseq.core.kinematics2d.press_cycle as _mod_pc
                    import freecad.bendseq.core.kinematics2d.workpiece_placement_3d as _mod_wp3d
                    import freecad.bendseq.core.kinematics2d.workpiece_transfer_3d as _mod_wt3d
                    import freecad.bendseq.core.kinematics2d.machine_section_3d as _mod_ms3d

                    def _module_digest(mod):
                        try:
                            return hashlib.sha256(Path(mod.__file__).resolve().read_bytes()).hexdigest()
                        except Exception as e:
                            return f"ERROR: {e}"

                    trace.event(
                        "KINEMATICS_MODULES_INFO",
                        press_cycle_sha=_module_digest(_mod_pc),
                        workpiece_placement_3d_sha=_module_digest(_mod_wp3d),
                        workpiece_transfer_3d_sha=_module_digest(_mod_wt3d),
                        machine_section_3d_sha=_module_digest(_mod_ms3d),
                        collision_validated=False,
                        support_validated=False,
                    )
                    # Make the directory and its first valid JSONL record
                    # visible immediately, not only after buffered frames.
                    trace.flush()
                    self.trace_status.setText(
                        tr("version_2d_build_recording_file").format(
                            project_version, source_digest[:12],
                            self._trace_directory.resolve(), filename
                        )
                    )
                    _log("Motion trace START: {}".format(filename))
                except Exception as exc:
                    message = tr("could_not_create_jsonl_in").format(
                        self._trace_directory, exc
                    )
                    _warn(message)
                    self.trace_status.setText(message)
                    self.status.setText(message)
                    self.motion_trace = None

            def _finish_motion_trace(self, reason="MANUAL_STOP"):
                if not is_debug_log_enabled() and self.motion_trace is None:
                    return
                # Reset is a state change, not a request to discard logs.
                # Enforce the recording contract at the finalization boundary,
                # even if another controller/GUI path requests reason=RESET.
                if str(reason) == "RESET":
                    self._trace_event(
                        "RESET_TRACE_RETAINED",
                        caller="".join(traceback.format_stack(limit=5)[-3:-1]),
                    )
                    return
                trace = self.motion_trace
                if trace is None or not trace.is_open:
                    self.trace_status.setText(
                        tr("no_active_recording_folder").format(
                            self._trace_directory.resolve()
                        )
                    )
                    return
                try:
                    # Record exactly which code path requested finalization.
                    # Essential when Qt signal wiring re-enters an old callback.
                    trace.event(
                        "RECORDING_STOP_REQUEST",
                        reason=str(reason),
                        caller="".join(
                            traceback.format_stack(limit=5)[-3:-1]
                        ),
                    )
                    summary = trace.stop(str(reason))
                    self.trace_status.setText(
                        tr("version_build_recording_completed_jsonl_json").format(
                            trace.project_version, trace.project_channel,
                            trace.build_id[:12], trace.path, summary
                        )
                    )
                    _log("Motion trace SUMMARY: {}".format(summary))
                    if reason in ("USER_STOP", "PLAYBACK_COMPLETED",
                                  "WORKSPACE_CLOSED", "RECORDING_DISABLED",
                                  "KINEMATIC_POSE_HALT"):
                        self.trace_checkbox.blockSignals(True)
                        self.trace_checkbox.setChecked(False)
                        self.trace_checkbox.blockSignals(False)
                except Exception as exc:
                    message = tr("could_not_create_json_report").format(exc)
                    _warn(message)
                    self.trace_status.setText(message)
                    self.status.setText(message)

            def _trace_event(self, name, **fields):
                if not is_debug_log_enabled():
                    return
                _desktop_debug_event(str(name), **fields)
                if self.motion_trace is not None and self.motion_trace.is_open:
                    try:
                        self.motion_trace.event(name, **fields)
                    except Exception as exc:
                        _warn("Motion trace event failed: {}".format(exc))

            def _trace_drawn_frame(self, placement, ram_z, gauge_stations=(), gauge_contact=None):
                """Sample diagnostics from the same placement sent to Coin3D."""
                if not is_debug_log_enabled():
                    return
                if not self._playback_alive():
                    return
                trace = self.motion_trace
                tracing = trace is not None and trace.is_open
                now = time.monotonic()
                pc = self.press_cycle
                bend_id = self.session.active_bend_id
                signature = (bend_id, getattr(pc, "phase", None))
                interval = 1.0 if (self.timer.isActive()
                                   and getattr(self.session.unfold_data, "dxf_manual", False)) else 0.2
                full_debug = (
                    signature != self._last_debug_frame_signature
                    or now - self._last_debug_frame_at >= interval
                )
                if not tracing and not full_debug:
                    return
                try:
                    section = compute_machine_cutting_plane_section(
                        self.session.fold_state, self.session.panel_vertices_xy,
                        placement, active_bend_id=bend_id, segments=32,
                    )
                    frame = make_frame_record(
                        session=self.session, press_cycle=pc, execution_mode=self.execution_mode,
                        section=section, pose=WorkpiecePose2D(), tooling=pc.tooling if pc else self.tooling_setup,
                        dt_s=self._trace_frame_dt, view="Coin3D",
                    )
                    frame["rendered_machine_rotation"] = placement.rotation
                    frame["rendered_machine_translation_mm"] = placement.translation
                    frame["rendered_ram_z_mm"] = ram_z
                    if pc is not None:
                        frame["punch_id"] = getattr(pc.tooling.punch, "tool_id", None)
                        frame["die_id"] = getattr(pc.tooling.die, "tool_id", None)
                        frame["die_opening_mm"] = getattr(pc.coupled_kinematics, "die_opening_v_mm", None)
                    if gauge_contact is not None:
                        frame["rendered_backgauge"] = {
                            "stations_xm_mm": gauge_stations, "stop_face_sz_mm": gauge_contact,
                        }
                    if full_debug:
                        self._last_debug_frame_at = now
                        self._last_debug_frame_signature = signature
                        _desktop_debug_event("PREVIEW_GEOMETRY_FRAME", frame=frame)
                    if tracing:
                        trace.record(frame)
                        self._trace_frame_dt = None
                except Exception as exc:
                    _desktop_debug_event("PREVIEW_FRAME_ERROR", error=str(exc), bend_id=bend_id)
                    if tracing:
                        self.trace_status.setText(tr("trace_error", error=exc))
                        self._finish_motion_trace("TRACE_FRAME_ERROR")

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

            def _rear_frame_for_preview(self, index=None):
                """FAST flags are relative to the fixed-panel rear frame."""
                if self.session is None:
                    return None
                controller = self.session.controller
                if index is None:
                    index = controller.active_index
                step = controller.operation_steps[index]
                if step.operation_id in self._fast_advisory_orientation_keys:
                    return self.session.panel_vertices_xy
                return None

            def _on_operation_orientation_changed(self, item, column):
                if column != _LOADING_ORIENTATION_COLUMN:
                    return
                self._set_manual_loading_override(
                    item, item.checkState(column) == QtCore.Qt.Checked
                )

            def _show_operation_orientation_menu(self, pos):
                if self.operations.columnAt(pos.x()) != _LOADING_ORIENTATION_COLUMN:
                    return
                item = self.operations.itemAt(pos)
                if item is None or self.session is None:
                    return
                bend_id = item.data(0, QtCore.Qt.UserRole)
                operation_id = item.data(0, int(QtCore.Qt.UserRole) + 1) or bend_id
                if self.session.controller.has_stages and operation_id != bend_id:
                    explicitly_set = (
                        operation_id in self._manual_operation_orientation_overrides
                    )
                else:
                    explicitly_set = bend_id in self._manual_orientation_overrides
                if not explicitly_set:
                    return
                menu = QtWidgets.QMenu(self.operations)
                automatic = menu.addAction(tr("choose_orientation_automatically"))
                set_action_icon(automatic, "btn_orientation_auto.svg")
                run_menu = getattr(menu, "exec", None) or menu.exec_
                if run_menu(self.operations.viewport().mapToGlobal(pos)) == automatic:
                    self._set_manual_loading_override(item, None)

            def _set_manual_loading_override(self, item, reverse_axis):
                """Set 0°/180° independently for one operation, or restore auto."""
                if self.session is None:
                    return
                bend_id = item.data(0, QtCore.Qt.UserRole)
                operation_id = item.data(0, int(QtCore.Qt.UserRole) + 1) or bend_id
                if bend_id not in self.session.bend_order:
                    return
                if (self._task_progress_busy or self.timer.isActive()
                        or self.session.playback_status == PlaybackStatus.PLAYING):
                    self._update_operations_visual_state()
                    self.status.setText(
                        tr("stop_the_simulation_or_wait_for_the_check_to")
                    )
                    return
                order = tuple(self.session.bend_order)
                # Clicking a checkbox makes this a deliberate user choice,
                # not a disposable orientation from the FAST shortlist.
                self._fast_advisory_orientation_keys.discard(operation_id)
                if self.session.controller.has_stages and operation_id != bend_id:
                    # Partial and finish operations each have their own override.
                    # A plain SINGLE step retains legacy bend-ID persistence.
                    # B03.1 and B03.2 never write to the same dictionary key.
                    if reverse_axis is None:
                        self._manual_operation_orientation_overrides.pop(
                            operation_id, None
                        )
                    else:
                        self._manual_operation_orientation_overrides[
                            operation_id
                        ] = bool(reverse_axis)
                elif reverse_axis is None:
                    self._manual_orientation_overrides.pop(bend_id, None)
                else:
                    self._manual_orientation_overrides[bend_id] = bool(reverse_axis)

                self._machine_pose_fault = None
                self._highlighted_end_zone_info = None
                self._manual_3d_verdicts.clear()
                self._manual_retract_verdicts.clear()
                self._conditional_bends_status.clear()
                self._last_manual_sequence_report = None
                self._backgauge_preview_cache.clear()
                prefix_size = len(self._manual_sequence_prefix)
                self._partial_preview_limit = (
                    prefix_size if 0 < prefix_size < len(order) else None
                )
                self._clear_manual_check_feedback()
                self._manual_preview_notice.setText(
                    tr("prebend_finish_stage_collisions_not_checked")
                    if self.session.controller.has_stages else
                    tr("manual_preview_collisions_unchecked")
                )
                self.physical_check_result.setText(
                    tr("workpiece_orientation_has_changed_run_the_collision_check_again")
                )
                if self.session.controller.active_operation_id != operation_id:
                    # Checkbox changes do not automatically select the row.
                    self.operations.setCurrentItem(
                        item, _LOADING_ORIENTATION_COLUMN
                    )
                else:
                    cycle = self._ensure_press_cycle_controller()
                    if cycle is not None and cycle.phase == CyclePhase.TRANSFER:
                        cycle.select_operation(self.session.active_bend_index)
                    self._update_operations_visual_state()
                    self._update_tooling_status_label()
                    self.draw()
                choices = self._effective_operation_orientation_map()
                selected_reverse = reverse_axis_for_operation(
                    choices, bend_id, operation_id
                )
                _desktop_debug_event(
                    "MANUAL_LOADING_180_CHANGED",
                    bend_id=bend_id,
                    operation_id=operation_id,
                    operator_side="-s_LEFT",
                    machine_rear_side="+s_RIGHT",
                    reverse_axis=selected_reverse,
                    manual_override=reverse_axis is not None,
                    selected_order=list(order),
                    orientation_by_bend=self._effective_loading_orientation_map(),
                    orientation_by_operation=choices,
                    physical_status="UNVERIFIED",
                )
                pose = "180°" if selected_reverse else "0°"
                source = tr("automatic_orientation") if reverse_axis is None else tr("manual")
                self.status.setText(
                    tr("orientation_collisions_in_this_orientation_have_not_been_checked",
                       operation=operation_id, pose=pose, source=source)
                )

            def _manual_orientation_selection(self, bend_ids):
                """Select from the single map used by both previews and OCC."""
                choices = self._effective_loading_orientation_map()
                return {bid: bool(choices[bid]) for bid in bend_ids if bid in choices}

            def _effective_operation_orientation_map(self):
                """Physical defaults + stage-specific 180° values for Coin3D.

                Only staged operations use separate keys; plain ManualMode
                retains exactly the same single-per-bend orientation contract.
                """
                choices = self._effective_loading_orientation_map()
                if self.session is None or not self.session.controller.has_stages:
                    return choices
                return expanded_operation_orientations(
                    choices,
                    self.session.controller.operation_steps,
                    self._manual_operation_orientation_overrides,
                )

            def _effective_loading_orientation_map(self):
                """Use the same per-bend placement for Coin3D and validation."""
                if self.session is None:
                    self._ergonomic_loading_status = "NO_PART"
                    return {}
                order = tuple(self.session.bend_order)
                # Reuse explicit FAST/manual orientations without running
                # the expensive CAD ergonomic suggestion generator. An
                # already chosen machine pose is authoritative for previews;
                # recomputing its default needlessly opens native documents.
                known = dict(self._manual_orientation_overrides)
                for step in self.session.controller.operation_steps:
                    if (step.operation_id in self._manual_operation_orientation_overrides
                            and step.bend_id not in known):
                        known[step.bend_id] = bool(
                            self._manual_operation_orientation_overrides[
                                step.operation_id
                            ]
                        )
                if all(bend_id in known for bend_id in order):
                    self._ergonomic_loading_status = (
                        "FAST_OR_MANUAL_ORIENTATION_UNVERIFIED"
                    )
                    return {bend_id: bool(known[bend_id]) for bend_id in order}
                if (self._manual_orientation_order == order
                        and set(self._manual_orientation_by_bend) == set(order)):
                    self._ergonomic_loading_status = (
                        "MANUAL_180_OVERRIDE_UNVERIFIED"
                    )
                    choices = self._manual_orientation_by_bend
                else:
                    choices = self._default_loading_orientation_map(order)
                return {
                    bend_id: self._manual_orientation_overrides.get(bend_id, reverse_axis)
                    for bend_id, reverse_axis in choices.items()
                }

            def _use_short_rear_orientation(self):
                if self.session is None:
                    return
                item = self.operations.topLevelItem(self.session.active_bend_index)
                if item is not None:
                    order = tuple(self.session.bend_order)
                    orientations = self._default_loading_orientation_map(order)
                    self._set_manual_loading_override(item, orientations[self.session.active_bend_id])

            def _default_loading_orientation_map(self, order):
                """Prefer the shorter reach towards the rear gauge."""
                model = self.backgauge_model
                finger_count = len(self._backgauge_stations()) if (
                    model is not None and model.automatic and model.cad_geometry_enabled
                ) else 0
                key = (id(self.session), id(self.session.fold_state), order, finger_count,
                       model.fixed_spacing_mm if finger_count else 0.0)
                if key == self._ergonomic_loading_cache_key:
                    self._ergonomic_loading_status = self._ergonomic_loading_cache_status
                    return self._ergonomic_loading_cache
                from freecad.bendseq.core.kinematics2d.loading_orientation_preview import (
                    plan_preview_loading_orientations,
                )
                try:
                    suggestions = plan_preview_loading_orientations(
                        self.session.fold_state,
                        self.session.panel_vertices_xy,
                        order,
                        deadband_mm=0.0,
                        centered_finger_count=finger_count,
                        spacing_mm=model.fixed_spacing_mm if finger_count else 0.0,
                    )
                    choices = {
                        item.bend_id: item.reverse_axis
                        for item in suggestions
                    }
                    unavailable = [
                        item.bend_id for item in suggestions
                        if item.status != "ERGONOMIC_ONLY_NOT_CAD_VALIDATED"
                    ]
                    self._ergonomic_loading_status = (
                        "AUTO_SHORT_REAR_UNVERIFIED"
                        if not unavailable else
                        "AUTO_SHORT_REAR_INCOMPLETE:" + ",".join(unavailable)
                    )
                except (ValueError, TypeError, KeyError, AttributeError) as exc:
                    _warn(
                        "Operator-side loading preview unavailable: "
                        + type(exc).__name__ + ":" + str(exc)
                    )
                    self._ergonomic_loading_status = (
                        "AUTO_SHORT_REAR_UNAVAILABLE:" + type(exc).__name__
                    )
                    choices = {}
                # Native placement can still evaluate canonical 0° and the
                # opposite pose when the ergonomic preference is unavailable.
                for bend_id in order:
                    choices.setdefault(bend_id, False)
                self._ergonomic_loading_cache_key = key
                self._ergonomic_loading_cache = choices
                self._ergonomic_loading_cache_status = self._ergonomic_loading_status
                return choices

            def _current_preview_machine_placement(self):
                """Return common machine-space sheet pose for 2D and 3D views."""
                if self.session is None:
                    raise WorkpiecePoseError("No part loaded")
                if self.session.active_bend_id not in self._effective_loading_orientation_map():
                    raise WorkpiecePoseError(
                        "AUTO_SHORT_REAR_ORIENTATION_UNVERIFIED:"
                        + str(self.session.active_bend_id)
                    )
                pc = self._ensure_press_cycle_controller()
                if (pc is not None
                        and self.execution_mode == CycleExecutionMode.FULL_CYCLE):
                    return pc.current_workpiece_placement_3d()
                from freecad.bendseq.core.kinematics2d.workpiece_placement_3d import (
                    WorkpiecePlacement3D,
                )
                fs = self.session.fold_state
                bid = self.session.active_bend_id
                zone = fs.bends[bid].bend_zone
                if zone is None:
                    raise WorkpiecePoseError(
                        "BEND_ONLY_MACHINE_POSE_REQUIRES_BEND_ZONE:" + bid
                    )
                # Bend Only also uses the real coupled stroke. The previous
                # constant outer_radius placement rotated the sheet in place
                # while only the punch descended: visually impossible.
                if pc is None:
                    raise WorkpiecePoseError(
                        "BEND_ONLY_REQUIRES_PRESS_CYCLE"
                    )
                try:
                    if getattr(self.session.unfold_data, "dxf_manual", False) and pc.coupled_kinematics is None:
                        sheet_support_z = zone.outer_radius_mm
                    else:
                        sheet_support_z = pc.preview_workpiece_support_zm()
                except (PressCycleError, ValueError, TypeError) as exc:
                    raise WorkpiecePoseError(
                        "BEND_ONLY_COUPLED_SHEET_PLACEMENT_FAILED:" + str(exc)
                    ) from exc
                orientations = self._effective_operation_orientation_map()
                return compute_machine_pose(
                    fs, bid,
                    phase="BEND_ONLY",
                    support_plane_zm=float(sheet_support_z),
                    reverse_axis=bool(reverse_axis_for_operation(
                        orientations, bid, self.session.controller.active_operation_id
                    )),
                    rear_panel_vertices_xy=self._rear_frame_for_preview(),
                )

            def _update_loading_orientation_label(self):
                """Expose the actual machine direction, never CAD-certify a hint."""
                if self.session is None:
                    self.loading_orientation_status.setText(
                        tr("operator_backgauge_no_part_loaded")
                    )
                    return
                choices = self._effective_operation_orientation_map()
                bend_id = str(self.session.active_bend_id)
                op_id = self.session.controller.active_operation_id
                reversed_pose = reverse_axis_for_operation(choices, bend_id, op_id)
                source = self._ergonomic_loading_status
                if (
                    op_id in self._manual_operation_orientation_overrides
                    or bend_id in self._manual_orientation_overrides
                ):
                    evidence = tr("position_set_manually_93ea2627")
                elif source.startswith("SELECTED_2D"):
                    evidence = tr("selected_from_2d_search_3d_not_checked")
                elif source == "AUTO_SHORT_REAR_UNVERIFIED":
                    evidence = tr("short_side_toward_the_backgauge_contact_not_checked")
                else:
                    evidence = source
                self.loading_orientation_status.setText(
                    tr("operator_s_backgauge_s")
                    .format(
                        op_id,
                        (tr("undetermined") if bend_id not in choices else
                         tr("rotate_180") if reversed_pose else tr("normally_0")),
                        evidence,
                    )
                )

            def load_part(self, selection=None, document=None, *, prepared_session=None):
                """Load selected SheetMetal object captured before viewer focus."""
                import FreeCAD as App
                import FreeCADGui as Gui

                doc = document if document is not None else getattr(App, "ActiveDocument", None)
                if selection is None:
                    selection = Gui.Selection.getSelection() if hasattr(Gui, "Selection") else []

                # Early precondition check BEFORE touching timer, session, controls, or scene
                _desktop_debug_event(
                    "PART_LOAD_REQUEST",
                    document_name=getattr(doc, "Name", None),
                    document_path=getattr(doc, "FileName", None),
                    selection=[
                        {"name": getattr(item, "Name", None),
                         "label": getattr(item, "Label", None),
                         "type": getattr(item, "TypeId", None)}
                        for item in selection
                    ],
                )
                if prepared_session is None:
                    outcome, new_session, msg = execute_load_part(self.session, doc, selection)
                else:
                    outcome, new_session, msg = "loaded", prepared_session, tr("dxf_flat_pattern_calculated")
                _desktop_debug_event(
                    "PART_LOAD_OUTCOME", outcome=outcome, message=msg,
                )
                if outcome == "warning":
                    self.status.setText(msg)
                    return
                if outcome != "loaded":
                    self.status.setText(msg)
                    self.check_result.setText(msg)
                    return

                # Retire all part-specific pages, not just the FAST chooser.
                # Failed loads above leave the existing workspace untouched.
                retire_part_tasks(self)
                self._set_task_result("FAST", "idle", tr("search_has_not_run_for_this_part"))
                self._set_task_result("Mesh", "idle", tr("this_part_has_not_been_checked_yet"))
                self._finish_motion_trace("NEW_PART_LOADED")
                self._stop_timer()
                # 3D surface preview uses this session's FoldState directly;
                # never read or mutate the original source document again.
                self._machine_pose_fault = None
                self._last_3d_frame_at = -1.0
                self.tooling_setup.set_tool_assembly(None)
                self.tooling_setup.set_match_active_bend_length(True)
                self._close_tool_assembly_report()
                self._simulation_source = None
                if prepared_session is None:
                    unfold = resolve_selected_unfold(doc, selection)
                    self._simulation_source = (doc.Name, unfold)
                self._operation_overrides.clear()
                self.session = new_session
                self._preview_3d.clear_preview()
                self._coin_fold_mesh_key = None
                self._coin_fold_mesh_faces = ()
                if is_debug_log_enabled():
                    _desktop_debug_event(
                        "PART_GEOMETRY_LOADED",
                        document_name=str(doc.Name),
                        document_path=str(getattr(doc, "FileName", "") or ""),
                        part_label=new_session.part_label,
                        fixed_panel=new_session.fixed_panel,
                        panel_vertices=new_session.panel_vertices_xy,
                        bends=[
                            {
                                "id": bend.bend_id,
                                "angle_deg": bend.angle_deg,
                                "fixed_panel": bend.fixed_panel,
                                "moving_panel": bend.moving_panel,
                                "axis_xyz": bend.axis_xyz,
                                "thickness_mm": bend.bend_zone.thickness_mm
                                if bend.bend_zone else None,
                                "inner_radius_mm": bend.bend_zone.inner_radius_mm
                                if bend.bend_zone else None,
                                "bend_allowance_mm": bend.bend_zone.bend_allowance_mm
                                if bend.bend_zone else None,
                            }
                            for bend in new_session.ordered_bends
                        ],
                    )
                self._smbs_document_name = str(doc.Name)
                panel = getattr(self, "_native_task_panel", None)
                if panel is not None and panel.owns_active_dialog(Gui.Control):
                    panel.bind_native_document(
                        Gui.Control.activeTaskDialog(), self._smbs_document_name
                    )
                self._smbs_allow_auto_embed = False
                self._smbs_auto_embed_error = ""
                self._saved_full_sequences = []
                self._last_manual_sequence_report = None
                self._manual_3d_verdicts.clear()
                self._manual_retract_verdicts.clear()
                self._clear_manual_check_feedback()
                self._preview_only_planar_order = None
                self._partial_preview_limit = None
                self._selected_planar_gauge_order = ()
                self._selected_planar_gauge_positions = {}
                self._selected_planar_gauge_model_id = None
                self._backgauge_preview_cache.clear()
                self._auto_plan = None
                self._manual_sequence_prefix = (
                    list(new_session.bend_order)
                    if getattr(new_session.unfold_data, "dxf_manual", False)
                    else []
                )
                self._manual_orientation_order = ()
                self._manual_orientation_by_bend = {}
                self._manual_orientation_overrides.clear()
                self._manual_operation_orientation_overrides.clear()
                self._fast_advisory_orientation_keys.clear()
                self._project_clamp_config = None
                self._manual_preview_unverified = False
                self._manual_selection_enabled = False
                self._manual_preview_notice.hide()
                self._ensure_press_cycle_controller()
                self._sync_tooling_to_active_bend()
                self._populate_operations()
                self._configure_for_active_bend()
                self._set_playback_controls_enabled(True)
                self._update_tooling_status_label()
                restore_message = ""
                try:
                    restore_message = self._restore_embedded_smbs_json(doc)
                except Exception as exc:
                    # Changed geometry, wrong schema or damaged JSON must
                    # never overwrite the successfully loaded live session.
                    _warn("Embedded SMBS state not restored: " + str(exc))
                    self._smbs_auto_embed_error = str(exc)
                    restore_message = (tr("could_not_read_json", error=exc)
                                       + tr("automatic_json_saving_is_unavailable", error=exc))
                    self._smbs_allow_auto_embed = False
                self._sync_manual_order_input()
                try:
                    self._register_embedded_smbs_observer()
                except Exception as exc:
                    _warn("SMBS save observer not registered: " + str(exc))
                    restore_message += tr("automatic_json_saving_is_unavailable", error=exc)
                self.status.setText(
                    msg + (" | " + restore_message if restore_message else "")
                )
                self.check_result.setText(msg)
                self._update_task_progress()
                # Refresh native FreeCAD command availability once a real
                # SheetMetal part is committed, not on mere selection.
                Gui.updateGui()
                self.draw()
                self._draw_flat_pattern(reset_camera=True)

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

            def _qt_debug_state(self):
                if not is_debug_log_enabled():
                    return {}
                objects = ("timer", "_flat_view", "_flat_scene", "_viewer_tabs", "play_btn")
                return {
                    "closing": self._closing,
                    "workspace_valid": self._qt_is_valid(self),
                    "objects_valid": {
                        name: obj is not None and self._qt_is_valid(obj)
                        for name in objects if (obj := getattr(self, name, None)) is not None
                    },
                    "playing": self.playing,
                    "playback_status": self.session.playback_status if self.session else None,
                    "active_bend_id": self.session.active_bend_id if self.session else None,
                }

            def _remove_prebend(self, bend_id, *, parent=None):
                """Undo the split for only this physical bend.

                Keep the final angle and the positions of all other operations.
                The controller selects the existing FINISH position as the
                restored ordinary bend. Confirmation prevents an accidental
                click in the operations table from changing the plan.
                """
                if self.session is None or self._task_progress_busy:
                    return False
                controller = self.session.controller
                prebend = next((
                    step for step in controller.operation_steps
                    if step.bend_id == bend_id and step.kind == "PREBEND"
                ), None)
                if prebend is None:
                    self.status.setText(tr("no_pre_bend_is_defined_for", bend=bend_id))
                    return False
                if (self.timer.isActive() or self.playing
                        or not self.session.can_reorder()):
                    self.status.setText(
                        tr("stop_and_reset_the_simulation_before_removing_the_prebend")
                    )
                    return False
                final = controller.target_for(bend_id)
                decision = QtWidgets.QMessageBox.question(
                    parent or self,
                    tr("remove_prebend"),
                    tr("remove_intermediate_angle_finish_bend_will_become_a_regular",
                       prebend=bend_id + ".1", intermediate=prebend.target_angle_deg,
                       finish=bend_id + ".2", bend=bend_id, final=final),
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                    QtWidgets.QMessageBox.No,
                )
                if decision != QtWidgets.QMessageBox.Yes:
                    return False
                previous = controller.operation_snapshot()
                try:
                    controller.remove_prebend(bend_id)
                except SequenceError as exc:
                    # A failed removal must leave the previous plan intact.
                    try:
                        controller.restore_operation_snapshot(previous)
                    except SequenceError:
                        pass
                    self.status.setText(tr("could_not_remove_pre_bend", error=exc))
                    return False
                _desktop_debug_event(
                    "STAGED_PREBEND_REMOVED",
                    bend_id=bend_id,
                    removed_operation_id=prebend.operation_id,
                    restored_operation_id=bend_id,
                    final_angle_deg=final,
                    steps=controller.operation_snapshot(),
                )
                self._on_staged_plan_changed(
                    tr("pre_bend_removed_regular_bend_restored_to",
                       bend=bend_id, angle=final)
                )
                return True

            def _edit_prebend_dialog(self, bend_id):
                """Choose a pre-bend angle and drag ONLY that step among locked steps."""
                if self.session is None or self._task_progress_busy:
                    return
                if not self.session.can_reorder():
                    self.status.setText(tr("reset_the_simulation_before_adding_or_editing_the_prebend"))
                    return
                if activate_task_dialog(self, "prebend"):
                    return
                controller = self.session.controller
                source_steps = tuple(controller.operation_steps)
                final = controller.target_for(bend_id)
                current = next((
                    step for step in controller.operation_steps
                    if step.bend_id == bend_id and step.kind == "PREBEND"
                ), None)
                dialog = QtWidgets.QDialog(self)
                dialog.setWindowTitle(tr("pre_bend_finish_bend", bend=bend_id))
                layout = QtWidgets.QVBoxLayout(dialog)
                explanation = QtWidgets.QLabel(
                    tr("physical_bend_nfinal_angle_unchanged_nset_an_intermediate_absolute",
                       bend=bend_id, angle=final)
                )
                explanation.setWordWrap(True)
                layout.addWidget(explanation)
                row = QtWidgets.QFormLayout()
                spin = QtWidgets.QDoubleSpinBox(dialog)
                spin.setObjectName("SMBS_PreBendAngle")
                spin.setDecimals(2)
                spin.setSingleStep(1.0)
                if final > 0:
                    spin.setRange(0.01, max(0.01, final - 0.01))
                else:
                    spin.setRange(min(-0.01, final + 0.01), -0.01)
                spin.setValue(current.target_angle_deg if current else final / 2.0)
                spin.setSuffix("°")
                row.addRow(tr("intermediate_angle"), spin)
                layout.addLayout(row)

                # Contextual placement preview. All existing operations are locked;
                # the newly selected PREBEND is the sole draggable item.
                preview = QtWidgets.QListWidget(dialog)
                preview.setObjectName("SMBS_PreBendPlacement")
                preview.setDragDropMode(QtWidgets.QAbstractItemView.InternalMove)
                preview.setDefaultDropAction(QtCore.Qt.MoveAction)
                preview.setDropIndicatorShown(True)
                preview.setMinimumHeight(200)
                pre_id = bend_id + ".1"
                finish_id = bend_id + ".2"
                stages = []
                for step in controller.operation_steps:
                    if step.bend_id == bend_id and step.kind == "SINGLE":
                        stages.append((pre_id, bend_id, spin.value(), "PREBEND"))
                        stages.append((finish_id, bend_id, final, "FINISH"))
                    else:
                        stages.append((
                            step.operation_id, step.bend_id,
                            step.target_angle_deg, step.kind,
                        ))
                for op_id, physical_id, angle, kind in stages:
                    label = (
                        tr("pre_bend_drag", operation=op_id)
                        if op_id == pre_id else
                        tr("finish_to_fixed", operation=op_id, angle=angle)
                        if op_id == finish_id else
                        tr("fixed", operation=op_id, angle=angle)
                    )
                    item = QtWidgets.QListWidgetItem(label)
                    item.setData(QtCore.Qt.UserRole, op_id)
                    flags = QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable
                    flags |= QtCore.Qt.ItemIsDropEnabled
                    if op_id == pre_id:
                        flags |= QtCore.Qt.ItemIsDragEnabled
                    item.setFlags(flags)
                    preview.addItem(item)
                    if op_id == pre_id:
                        preview.setCurrentItem(item)
                layout.addWidget(preview)
                hint = QtWidgets.QLabel(
                    tr("keep_the_finish_bend_after_its_prebend_the_flat")
                )
                hint.setWordWrap(True)
                layout.addWidget(hint)

                buttons = QtWidgets.QDialogButtonBox(
                    QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
                    dialog,
                )
                def is_current_plan():
                    return (
                        self._playback_alive()
                        and not self._task_progress_busy
                        and self.session is not None
                        and self.session.controller is controller
                        and self.session.can_reorder()
                        and tuple(controller.operation_steps) == source_steps
                    )

                def apply_dialog_order():
                    if not is_current_plan():
                        hint.setText(tr("part_sequence_or_tooling_has_changed") + " " + tr("close_section"))
                        return
                    ids = tuple(
                        preview.item(i).data(QtCore.Qt.UserRole)
                        for i in range(preview.count())
                    )
                    if (pre_id not in ids or finish_id not in ids
                            or ids.index(pre_id) >= ids.index(finish_id)):
                        hint.setText(
                            tr("the_prebend_must_precede_its_finish_bend")
                        )
                        return
                    original = controller.operation_snapshot()
                    try:
                        controller.add_prebend(bend_id, spin.value())
                        controller.reorder_operations(ids)
                    except SequenceError as exc:
                        controller.restore_operation_snapshot(original)
                        hint.setText(tr_message(exc))
                        return
                    operation = tr("prebend_finish_at").format(
                        bend_id, spin.value(), final
                    )
                    _desktop_debug_event(
                        "STAGED_BEND_PLAN_CHANGED",
                        bend_id=bend_id,
                        steps=controller.operation_snapshot(),
                    )
                    dialog.accept()
                    self._on_staged_plan_changed(operation)
                buttons.accepted.connect(apply_dialog_order)
                set_action_icon(buttons.button(QtWidgets.QDialogButtonBox.Ok), "btn_dialog_ok.svg")
                set_action_icon(buttons.button(QtWidgets.QDialogButtonBox.Cancel), "btn_dialog_cancel.svg")
                buttons.rejected.connect(dialog.reject)
                if current is not None:
                    # Keep this action obvious and separate from Save/Cancel.
                    # The old destructive-role button at the bottom of the
                    # button box was easy to overlook in the modal dialog.
                    delete_button = QtWidgets.QPushButton(
                        tr("remove_prebend_and_restore_single_bend"), dialog
                    )
                    delete_button.setObjectName("SMBS_DeletePrebend")
                    set_action_icon(delete_button, "btn_prebend_restore_single.svg")
                    delete_button.setToolTip(
                        tr("remove_1_replace_2_with_the_original_bend_and").format(
                            bend_id, bend_id, bend_id
                        )
                    )
                    def remove_from_dialog():
                        if not is_current_plan():
                            hint.setText(tr("part_sequence_or_tooling_has_changed") + " " + tr("close_section"))
                            return
                        if self._remove_prebend(bend_id, parent=dialog):
                            dialog.reject()
                    delete_button.clicked.connect(remove_from_dialog)
                    layout.addWidget(delete_button)
                layout.addWidget(buttons)
                embed_task_dialog(
                    self, dialog, tr("pre_bend_finish_bend", bend=bend_id),
                    "prebend", add_close_button=False,
                )

            def _on_staged_operations_dropped(self, *_args):
                """Commit the Qt row move only after the native event settles."""
                if (self._closing or self._staged_dnd_pending
                        or self._staged_dnd_in_progress):
                    return
                self._staged_dnd_pending = True
                # Zero-delay callbacks may run in a nested FreeCAD event loop
                # before the native tree item widgets finish their move.
                QtCore.QTimer.singleShot(50, self._apply_staged_drop)

            def _apply_staged_drop(self):
                self._staged_dnd_pending = False
                if self._closing or not self._qt_is_valid(self.operations):
                    return
                if self.session is None or not self.session.controller.has_stages:
                    self._populate_operations()
                    return
                if (self.timer.isActive() or self.playing
                        or not self.session.can_reorder()):
                    self.status.setText(
                        tr("reset_the_simulation_before_reordering_stages")
                    )
                    self._populate_operations()
                    return
                operation_ids = tuple(
                    self.operations.topLevelItem(idx).data(
                        0, int(QtCore.Qt.UserRole) + 1
                    )
                    for idx in range(self.operations.topLevelItemCount())
                )
                expected = tuple(
                    step.operation_id
                    for step in self.session.controller.operation_steps
                )
                _desktop_debug_event(
                    "STAGED_DROP_COMMIT_STARTED",
                    operation_ids=operation_ids,
                    previous_order=expected,
                )
                if (len(operation_ids) != len(expected)
                        or len(set(operation_ids)) != len(expected)
                        or set(operation_ids) != set(expected)):
                    _desktop_debug_event(
                        "STAGED_DROP_REJECTED",
                        reason="missing_or_duplicate_operation_id",
                        operation_ids=operation_ids,
                    )
                    self.status.setText(tr("invalid_stage_move_the_original_order_was_restored"))
                    self._populate_operations()
                    return
                try:
                    self.session.controller.reorder_operations(operation_ids)
                    self.session.active_bend_index = self.session.controller.active_index
                except SequenceError as exc:
                    _desktop_debug_event(
                        "STAGED_DROP_REJECTED",
                        reason=str(exc),
                        operation_ids=operation_ids,
                    )
                    self.status.setText(str(exc))
                    self._populate_operations()
                    return
                _desktop_debug_event(
                    "STAGED_BEND_STEPS_REORDERED", operation_ids=operation_ids,
                )
                self._on_staged_plan_changed(
                    tr("stage_order") + " → ".join(operation_ids)
                )

            def _on_staged_plan_changed(self, message, *, fast_apply=False):
                """Invalidate prior OCC evidence: split operations are NOT verified."""
                if (not self._playback_alive()
                        or not self._qt_is_valid(self.operations)
                        or not self._qt_is_valid(self.tooling_status)):
                    _desktop_debug_event(
                        "STAGED_REFRESH_SKIPPED_HOST_DESTROYED", step="entry",
                    )
                    return
                self._stop_timer()
                self._machine_pose_fault = None
                self._manual_sequence_prefix = []
                self._partial_preview_limit = None
                self._preview_only_planar_order = None
                if fast_apply:
                    self._close_sequence_edit_controls()
                    self._selected_planar_gauge_order = ()
                    self._selected_planar_gauge_positions = {}
                    self._selected_planar_gauge_model_id = None
                    self._machine_gauge_envelope_cache = None
                    self._ergonomic_loading_cache_key = None
                self._manual_orientation_order = ()
                self._manual_orientation_by_bend = {}
                valid_ops = {
                    step.operation_id for step in self.session.controller.operation_steps
                }
                self._manual_operation_orientation_overrides = {
                    op_id: value
                    for op_id, value in self._manual_operation_orientation_overrides.items()
                    if op_id in valid_ops and op_id not in self.session.canonical_order
                }
                self._fast_advisory_orientation_keys.intersection_update(valid_ops)
                self._manual_3d_verdicts.clear()
                self._manual_retract_verdicts.clear()
                self._last_manual_sequence_report = None
                self._embedded_diagnostics_history = None
                self._clear_manual_check_feedback()
                self._backgauge_preview_cache.clear()
                self._manual_preview_unverified = self.session.controller.has_stages
                self._manual_preview_notice.setText(
                    tr("prebend_finish_kinematic_simulation_sequence_collision_check_not_performed")
                    if self.session.controller.has_stages else
                    tr("manual_preview_collisions_unchecked")
                )
                self._manual_preview_notice.setVisible(
                    self.session.controller.has_stages
                )
                self._sync_manual_order_input()
                if fast_apply:
                    # Old press cycle may retain the previous active operation
                    # even though its sequence-controller identity is unchanged.
                    # Rebuild on the next explicit preview/simulation action.
                    self.press_cycle = None
                    # FAST changes operation metadata only. Do not enter
                    # FreeCAD native document/3D preview work from the Qt
                    # result-dialog completion callback. On macOS this can
                    # destroy the task host while the operation table updates.
                    self._populate_operations_fast()
                    if not self._playback_alive() or not self._qt_is_valid(self._flat_view):
                        return
                    # QGraphicsScene is independent of native OCC/Coin3D.
                    # Do not skip this redraw even if the flat tab is already
                    # selected: currentChanged will not fire in that case.
                    self._draw_flat_pattern(reset_camera=False)
                    if self._playback_alive() and self._qt_is_valid(self.status):
                        self.status.setText(message + " | 3D preview requires refresh")
                    _desktop_debug_event(
                        "FAST_APPLY_LIGHTWEIGHT_REFRESH",
                        workspace_alive=self._playback_alive(),
                        operation_count=len(self.session.controller.operation_steps),
                        operation_ids=tuple(op.operation_id for op in self.session.controller.operation_steps),
                        flat_operation_ids=getattr(self,"_flat_drawn_operation_ids",()),
                    )
                    return
                self._populate_operations()
                if (not self._playback_alive()
                        or not self._qt_is_valid(self.operations)):
                    _desktop_debug_event(
                        "STAGED_REFRESH_SKIPPED_HOST_DESTROYED",
                        step="after_operation_table",
                    )
                    return
                pc = self._ensure_press_cycle_controller()
                if pc is not None:
                    pc.select_operation(self.session.controller.active_index)
                self.session.active_bend_index = self.session.controller.active_index
                self._configure_for_active_bend()
                if not self._playback_alive():
                    return
                self._draw_flat_pattern(reset_camera=False)
                if (not self._playback_alive()
                        or not self._qt_is_valid(self.tooling_status)):
                    _desktop_debug_event(
                        "STAGED_REFRESH_SKIPPED_HOST_DESTROYED",
                        step="after_flat_pattern",
                    )
                    return
                self._update_tooling_status_label()
                if not self._playback_alive():
                    return
                self.draw()
                if self._playback_alive() and self._qt_is_valid(self.status):
                    self.status.setText(message + " | UNVERIFIED")

            def _apply_reorder(self, action_fn):
                if self.session is None:
                    return
                try:
                    action_fn()
                except SequenceError as exc:
                    self.status.setText(str(exc))
                    self._sync_playback_buttons()
                    return
                # Move Up/Down and Restore replace the manually numbered prefix.
                self._manual_sequence_prefix = []
                self._partial_preview_limit = None
                self._preview_only_planar_order = None
                self._close_sequence_edit_controls()
                self._sync_manual_order_input()
                self._manual_3d_verdicts.clear()
                self._manual_retract_verdicts.clear()
                self._last_manual_sequence_report = None
                self._clear_manual_check_feedback()
                self._manual_preview_unverified = bool(self.session.controller.has_stages)
                self._manual_preview_notice.setText(
                    tr("prebend_finish_preliminary_simulation_collisions_not_checked")
                    if self.session.controller.has_stages else
                    tr("manual_preview_collisions_unchecked")
                )
                self._manual_preview_notice.setVisible(self.session.controller.has_stages)
                self._draw_flat_pattern()
                self._update_manual_hint()
                self._configure_for_active_bend()
                if self.tooling_setup.aligned and not self._manual_selection_enabled:
                    self._sync_tooling_to_active_bend()
                    self.draw()
                self.status.setText(
                    tr("bend_sequence_kinematically_simulated").format(
                        " → ".join(self.session.bend_order)
                    )
                )

            def move_selected_up(self):
                if self.session is None:
                    return
                self._apply_reorder(lambda: self.session.move_up())

            def move_selected_down(self):
                if self.session is None:
                    return
                self._apply_reorder(lambda: self.session.move_down())

            def restore_order(self):
                if self.session is None:
                    return
                self._apply_reorder(lambda: self.session.restore_canonical_order())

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
