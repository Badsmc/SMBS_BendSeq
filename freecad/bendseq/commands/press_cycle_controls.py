"""Press cycle configuration, timer and playback controls."""
from __future__ import annotations

from freecad.bendseq.ui.localization import tr
from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.fold_sequence import PlaybackStatus
from freecad.bendseq.core.kinematics2d.press_cycle import (
    CycleConfig, CycleExecutionMode, PressCycleController,
)


def press_cycle_controls_mixin(QtWidgets, activate_task_dialog, embed_task_dialog):
    class PressCycleControls:
        def _ensure_press_cycle_controller(self) -> PressCycleController | None:
            if vars(self).get("_folding_mode") is not None:return None
            if self.session is None:
                self.press_cycle = None
                return None
            ctrl = getattr(self.session, "controller", None)
            if ctrl is None and self.press_cycle is None:
                return None
            create = self.press_cycle is None or (
                ctrl is not None and getattr(self.press_cycle, "sequence", None) is not ctrl
            )
            if create:
                self.press_cycle = PressCycleController(
                    sequence_controller=ctrl,
                    tooling_setup=self.tooling_setup,
                    config=self.cycle_config,
                    cross_section_provider=lambda: (
                        self.session.cross_section(segments=16) if self.session is not None and hasattr(self.session, "cross_section") else None
                    ),
                    follow_sheet_contact_preview=True,
                    animate_workpiece_transfer=True,
                )
            self.press_cycle.loading_rear_frame_for_step = self._rear_frame_for_preview
            self.press_cycle.loading_orientation_by_bend = (
                self._effective_operation_orientation_map()
            )
            self.press_cycle.initial_feed_preview_mm = (
                self.backgauge_model.initial_feed_preview_mm
                if self.backgauge_model is not None else 0.0
            )
            self.press_cycle.bind_operation_tools(getattr(self, "_station_tools", self._operation_tools)())
            if create:
                self.press_cycle.set_execution_mode(self.execution_mode)
            return self.press_cycle

        def set_cycle_mode(self, mode: CycleExecutionMode | str) -> None:
            resolved = CycleExecutionMode(mode) if isinstance(mode, str) else mode
            if self.timer.isActive() or self.playing:
                self._stop_timer()
            self.execution_mode = resolved
            self._machine_pose_fault = None
            if self.press_cycle is not None:
                self.press_cycle.set_execution_mode(resolved)
            self.draw()

        def set_cycle_config(self, config: CycleConfig) -> None:
            self.cycle_config = config
            if self.session is not None:
                self.session.controller.speed_deg_per_sec = float(config.bend_rate_deg_s)
            if self.press_cycle is not None:
                self.press_cycle.set_config(config)
            self.draw()

        def apply_simulation_preferences(self, mode, config):
            if self._task_progress_busy:
                self._pending_simulation_preferences = (mode, config)
                return
            self._pending_simulation_preferences = None
            if self.session is None or vars(self).get("_folding_mode") is not None:
                # The manual preview has its own persistent cycle settings.
                # Store CNC defaults without altering the active manual cycle.
                self.execution_mode, self.cycle_config = mode, config
                return
            if self.timer.isActive() or self.playing:
                self.pause()
            self.set_cycle_config(config)
            self.set_cycle_mode(mode)

        def _playback_alive(self):
            return (not self._closing and self._qt_is_valid(self)
                    and self._qt_is_valid(self.timer))

        def _stop_timer(self):
            mode=vars(self).get("_folding_mode")
            if mode is not None:return mode.pause(render=False)
            if not self._playback_alive():
                return
            self.timer.stop()
            self.playing = False
            self._last_tick_monotonic = None
            self._sync_playback_buttons()

        def _sync_playback_buttons(self):
            mode=vars(self).get("_folding_mode")
            if mode is not None:return mode.controls()
            if self.session is None:
                self._update_task_progress()
                self.play_btn.setText(tr("play"))
                set_action_icon(self.play_btn, "btn_play.svg", compact=True)
                self.move_up_btn.setEnabled(False)
                self.move_down_btn.setEnabled(False)
                self.restore_order_btn.setEnabled(False)
                return
            st = self.session.playback_status
            self._update_task_progress()
            self.playing = st == PlaybackStatus.PLAYING
            bend_order = getattr(self.session, "bend_order", [])
            if st == PlaybackStatus.PLAYING:
                self.play_btn.setText(tr("pause"))
                icon_name = "btn_pause.svg"
            elif st == PlaybackStatus.PAUSED:
                self.play_btn.setText(tr("resume"))
                icon_name = "btn_resume.svg"
            else:
                self.play_btn.setText(tr("play"))
                icon_name = "btn_play.svg"
            set_action_icon(self.play_btn, icon_name, compact=True)
            self.play_btn.setAccessibleName(self.play_btn.text())

            can_reorder_fn = getattr(self.session, "can_reorder", None)
            can_reorder_val = can_reorder_fn() if callable(can_reorder_fn) else False
            canonical = getattr(self.session, "canonical_order", bend_order)
            controller = getattr(self.session, "controller", None)
            if getattr(controller, "has_stages", False):
                bend_order = tuple(op.bend_id for op in controller.operation_steps)
                canonical = tuple(sorted(bend_order, key=canonical.index))
            can_edit_order = can_reorder_val and len(bend_order) > 1
            idx = getattr(self.session, "active_bend_index", 0)
            total = len(bend_order)
            self.move_up_btn.setEnabled(can_edit_order and idx > 0)
            self.move_down_btn.setEnabled(can_edit_order and 0 <= idx < total - 1)
            self.restore_order_btn.setEnabled(
                can_edit_order and bend_order != canonical
            )

        def _set_playback_controls_enabled(self, enabled: bool):
            for w in (
                self.reset_btn,
                self.play_btn,
                self.slider,
                self.prev_step_btn,
                self.next_step_btn,
            ):
                w.setEnabled(enabled)
            self.fit_btn.setEnabled(
                enabled or self.tooling_setup.punch is not None or self.tooling_setup.die is not None
            )
            self._sync_playback_buttons()

    return PressCycleControls
