"""Debug signals and motion tracing."""
from __future__ import annotations

import hashlib
import sys
import time
import traceback
from pathlib import Path
from freecad.bendseq.ui.localization import tr
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event, is_debug_log_enabled,
)
from freecad.bendseq.core.kinematics2d.workpiece_pose_2d import WorkpiecePose2D


def workspace_diagnostics_mixin(QtCore, QtGui, QtWidgets, workspace_file, _log, _warn):
    class WorkspaceDiagnostics:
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
                module_path = Path(workspace_file).resolve()
                try:
                    source_digest = hashlib.sha256(
                        module_path.read_bytes()
                    ).hexdigest()
                except OSError as exc:
                    source_digest = "READ_ERROR: {}".format(exc)
                from ..core.kinematics2d.motion_trace import MotionTraceRecorder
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
                from ..core.kinematics2d.machine_section_3d import compute_machine_cutting_plane_section
                from ..core.kinematics2d.motion_trace import make_frame_record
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

    return WorkspaceDiagnostics
