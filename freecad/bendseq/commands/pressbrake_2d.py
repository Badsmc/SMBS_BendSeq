"""PressBrakeSim manual SheetMetal simulation in Coin3D.

Uses the existing SheetMetal extraction and FoldState geometry:
  sheetmetal_unfold_reader.read_unfold
  -> panel_builder.build_panels
  -> panel_graph.graph_from_panel_build
  -> panel_kinematics.FoldState (with explicit BendZone)
"""
from __future__ import annotations

from freecad.bendseq.feature_flags import is_fast_search_enabled, is_debug_enabled

import sys
import traceback
import weakref
from dataclasses import replace
from pathlib import Path

from freecad.bendseq.ui.localization import tr
from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event, is_debug_log_enabled

from .workspace_setup import _tooling_status_text, initialize_workspace, build_controls
from ..ui.workspace_widgets import _button, _playback_button, workspace_widgets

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
    # Include the split workspace modules even when installed from a ZIP.
    from hashlib import sha256
    digest = sha256()
    package = mod_path.parents[1]
    for file in sorted(package.rglob("*.py"), key=lambda f: f.relative_to(package).as_posix()):
        try:
            content = file.read_bytes().replace(b"\r\n", b"\n")
        except OSError:
            build_id = "UNAVAILABLE"
            break
        digest.update(file.relative_to(package).as_posix().encode() + b"\0")
        digest.update(sha256(content).digest())
    else:
        build_id = "py-sha256:" + digest.hexdigest()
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
        "build_id": build_id,
        "git_branch": branch,
        "git_commit": commit,
        "installed_source_identity": source_identity,
        "loaded_native_module_origins_at_start": loaded_modules,
    }


class _DisabledDiagnostics:
    """The installation switch is fixed for the lifetime of the workspace."""

    def _qt_debug_state(self):
        return {}

    _debug_session_context = _qt_debug_state

    def _ignore(self, *args, **kwargs):
        pass

    _install_automatic_debug_ui_signals = _ignore
    _trace_event = _ignore
    _trace_drawn_frame = _ignore
    _start_motion_trace = _ignore
    _finish_motion_trace = _ignore


class _PreviewPanel:
    """Lazy Qt widget factory to keep headless command import possible."""

    def __new__(cls, library_root: Path | str | None = None):
        QtCore, QtGui, QtWidgets = _qt()

        from .sequence_catalog_actions import sequence_catalog_mixin

        widget_types = workspace_widgets(QtCore, QtGui, QtWidgets)
        Canvas = widget_types.canvas
        SequenceCatalog = sequence_catalog_mixin(QtWidgets)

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
        from .part_loading import part_loading_mixin
        from .staged_operations import staged_operations_mixin
        from .loading_orientation import loading_orientation_mixin

        WorkspaceLayout = workspace_layout_mixin(Canvas, QtCore, QtGui, show_workspace_controls)
        TaskStatus = task_status_mixin(QtCore, QtWidgets)
        if is_debug_enabled():
            from .workspace_diagnostics import workspace_diagnostics_mixin
            WorkspaceDiagnostics = workspace_diagnostics_mixin(
                QtCore, QtGui, QtWidgets, __file__, _log, _warn
            )
        else:
            WorkspaceDiagnostics = _DisabledDiagnostics
        PartLoading = part_loading_mixin(_warn, execute_load_part, resolve_selected_unfold, retire_part_tasks)
        StagedOperations = staged_operations_mixin(QtCore, QtWidgets, activate_task_dialog, embed_task_dialog)
        LoadingOrientation = loading_orientation_mixin(QtCore, QtWidgets, _LOADING_ORIENTATION_COLUMN, _warn)

        class Panel(
            QtWidgets.QWidget, ManualSequence, FlatPattern, OperationTable,
            ToolSelection, ToolAssemblyControls, MeshReview,
            CoinPreview, BackgaugePreview, ProjectStorage, PressCycleControls,
            Playback, OCCReview, OCCValidation,
            WorkspaceLayout, TaskStatus, WorkspaceDiagnostics,
            PartLoading, StagedOperations, LoadingOrientation, SequenceCatalog,
        ):
            def __init__(self, library_root: Path | str | None = None):
                super().__init__()
                initialize_workspace(self, library_root, QtCore, get_runtime_git_info)
                build_controls(self, QtCore, QtWidgets, widget_types,
                               _SLIDER_SCALE, _LOADING_ORIENTATION_COLUMN)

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

            def _run_fast_sequence_search(self):
                if not is_fast_search_enabled():
                    return
                from .fast_sequence_dialog import run_search
                return run_search(self, QtCore, QtWidgets, activate_task_dialog,
                                  embed_task_dialog)

            def _apply_fast_sequence_candidate(
                    self, selected, controller, operations, pinned, index,
                    visible_number=None):
                if not is_fast_search_enabled():
                    return
                from .fast_sequence_dialog import apply_candidate
                return apply_candidate(self, selected, controller, operations, pinned,
                                       index, visible_number, _error=_error)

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
                job = getattr(self, "_screen_job", None)
                if job is not None:
                    job.close()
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
