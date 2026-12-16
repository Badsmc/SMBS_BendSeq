"""PressBrakeSim manual SheetMetal simulation in Coin3D.

Uses the existing SheetMetal extraction and FoldState geometry:
  sheetmetal_unfold_reader.read_unfold
  -> panel_builder.build_panels
  -> panel_graph.graph_from_panel_build
  -> panel_kinematics.FoldState (with explicit BendZone)
"""
from __future__ import annotations

from freecad.bendseq.feature_flags import is_fast_search_enabled

import sys
import traceback
import weakref
from dataclasses import replace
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

from freecad.bendseq.paths import ICONS as _ICON_ROOT

# Preserve existing imports used by the workbench and external macros.
from .workspace_runtime import (
    _pressbrake_user_data_directory,
    _qt,
    _qt_validity_check,
    _log,
    _warn,
    _error,
)
from .part_session import (
    SelectionWarning,
    validate_selection_preconditions,
    execute_load_part,
    LoadedPartSession,
    resolve_selected_unfold,
    build_part_session,
)
from .workspace_windows import (
    _SMBSNativeTaskPanel,
    _workspace_is_live,
    get_workspace_widget,
    _selection_snapshot,
    saved_session_unfold_selection,
    show_workspace_controls,
    activate_task_dialog,
    _PART_TASK_KEYS,
    retire_part_tasks,
    embed_task_dialog,
    _hide_closed_workspace,
    close_workspace_controls,
)
from .workspace_commands import (
    _has_loaded_part,
    PressBrake2DCommand,
    LoadPartCommand,
    ToolingTabCommand,
    BackgaugeCommand,
    SequenceCatalogCommand,
    ManualCommand,
    _WorkspaceActionCommand,
    FastSearchCommand,
    BendInformationCommand,
    BendInstructionsPdfCommand,
    AutoToolingCommand,
    MeshCheckCommand,
    SettingsCommand,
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
