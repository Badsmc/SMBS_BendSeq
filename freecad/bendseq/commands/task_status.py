"""Task progress and status updates."""
from __future__ import annotations

from .machine_backend import backend
from freecad.bendseq.feature_flags import is_fast_search_enabled
from freecad.bendseq.ui.localization import tr, tr_message
from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.fold_sequence import PlaybackStatus


def task_status_mixin(QtCore, QtWidgets):
    class TaskStatus:
        def _on_task_status_change(self, message):
            """Refresh native Tasks severity when handlers call status.setText."""
            if not hasattr(self, "_task_status_chip"):
                return
            from freecad.bendseq.ui.pressbrake_theme import classify_status
            state, caption = classify_status(message)
            if getattr(self, "_task_progress_busy", False):
                state, caption = "running", "Running"
            badge = self._task_status_chip
            badge.setToolTip(message)
            if getattr(self, "_native_task_panel", None) is not None:
                simulation = self._task_stack.currentWidget() is self._page_simulation
                self.status.setVisible(not simulation or state in ("error", "warning", "unverified"))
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
            pending = getattr(self, "_pending_simulation_preferences", None)
            if pending and not busy and not self._closing:
                self.apply_simulation_preferences(*pending)
            if busy:
                self.task_progress.setRange(0, 0)
                self._task_progress_caption.clear()
            else:
                self.task_progress.setRange(0, 100)
                self._update_task_progress()
            self._on_task_status_change(self.status.text())
            sync = getattr(self, "_sync_collision_view_button", None)
            if sync is not None:
                sync()

        def _set_task_result(self, key, state, summary, details="", findings=""):
            if key == "FAST" and not is_fast_search_enabled():
                return
            summary, details, findings = (tr_message(value) for value in (summary, details, findings))
            button = self._task_result_buttons[key]
            prefix = "fast" if key == "FAST" else "mesh"
            filename = (f"btn_{prefix}_result_status.svg" if state == "idle"
                        else f"status_{prefix}_{state}.svg")
            set_action_icon(button, filename, compact=True)
            label = tr("collision_check") if key == "Mesh" else key
            button.setToolTip(f"{label} — {summary}")
            button.setAccessibleName(f"{label} — {summary}")
            self._task_results[key] = (summary, details, findings)
            if key == "Mesh" and state in ("idle", "running"):
                self._mesh_task_result_identity = None

        def _show_task_result(self, key):
            if key == "FAST" and not is_fast_search_enabled():
                return
            if (key == "Mesh" and self._mesh_task_result_identity is not None
                    and (self.session is None
                         or self._mesh_task_result_identity != self._mesh_collision_identity
                         or not getattr(self, "_current_mesh_evidence", lambda **kw: self._mesh_collision_identity == self._mesh_preview_identity())(content=True))):
                self._set_task_result(
                    "Mesh", "warning", tr("part_sequence_or_tooling_has_changed"),
                    tr("run_mesh_again_for_the_current_setup"),
                )
                self._mesh_task_result_identity = None
            summary, details, findings = self._task_results[key]
            box = QtWidgets.QMessageBox(self)
            box.setWindowTitle(tr("collision_check") if key == "Mesh" else key)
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
            mode=backend(self).mode
            if mode is not None:return mode.controls()
            session = self.session
            if session is None or not getattr(session, "bend_order", None):
                self.task_progress.setValue(0)
                self._task_progress_caption.setText("0%")
                return
            controller = getattr(session, "controller", None)
            n = getattr(controller, "total_steps", len(session.bend_order))
            idx = min(n, max(0, int(session.active_bend_index)))
            try:
                angle = float(session.current_angle_deg)
                start = controller.operation_start_deg(idx) if getattr(controller, "has_stages", False) and idx < n else 0.
                angle -= start
                target = abs(float(session.target_angle_deg) - start)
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

    return TaskStatus
