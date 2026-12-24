"""Simulation stepping, preview limits and playback."""
from __future__ import annotations

import time
import traceback
from freecad.bendseq.ui.localization import evidence_label, phase_label, tr, tr_message
from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event,
)
from freecad.bendseq.core.kinematics2d.fold_sequence import PlaybackStatus, SequenceError
from freecad.bendseq.core.kinematics2d.press_cycle import (
    CycleExecutionMode, CyclePhase, PressCycleError, PressCycleController,
)


def playback_mixin(_SLIDER_SCALE, _error, _log, _warn, show_workspace_controls):
    class Playback:
        def simulate_manual_order_unverified(self, *, autoplay=True, show_controls=True):
            """Prepare playback of the manual selection with live OCC evidence if available."""
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.play() if autoplay else mode.select(0)
            if self.session is None:
                self.status.setText(tr("load_the_part_s_flat_pattern_first"))
                return
            if self._task_progress_busy or not self._apply_typed_manual_order():
                return
            order = tuple(self.session.bend_order)
            if not order:
                self.status.setText(tr("there_are_no_bends_to_simulate"))
                return
            staged = self.session.controller.has_stages
            prefix = () if staged else tuple(self._manual_sequence_prefix)
            if prefix and order[:len(prefix)] != prefix:
                self.status.setText(
                    tr("the_manual_order_changed_review_the_selected_bend_lines")
                )
                return
            self._stop_timer()
            self._manual_selection_enabled = False
            self._manual_preview_unverified = True
            selected = prefix or order
            preview_count = len(selected)
            self._preview_only_planar_order = None
            # A replay must NOT discard actual OCC evidence. Retain it
            # only while the explicit order and selected native tooling
            # configuration still match the check that produced it.
            matched_occ_report = None if staged else self._matching_manual_occ_report(selected)
            if matched_occ_report is None:
                self._last_manual_sequence_report = None
                self._manual_3d_verdicts.clear()
                self._manual_retract_verdicts.clear()
                self._clear_manual_check_feedback()
                self._conditional_bends_status.clear()
            else:
                steps = matched_occ_report["manual_3d_validation"]["steps"]
                preview_count = len(steps)
                if steps:
                    last_status = steps[-1]["status"]
                    if (last_status in ("UNVERIFIED", "SECTION_CLEAR_3D_UNVERIFIED")
                            or (last_status == "COLLISION"
                                and self._native_collision_for_playback() is None)):
                        preview_count -= 1
            self._partial_preview_limit = preview_count if preview_count < len(order) else None
            self._machine_pose_fault = None
            # The last inspection still exists for OCC replay, but the
            # normal animation must remain LIVE until the failing phase.
            self._collision_display_active = False
            sync_collisions = getattr(self, "_sync_collision_view_button", None)
            if sync_collisions is not None:
                sync_collisions()
            if hasattr(self, "manual_show_collision_btn"):
                self.manual_show_collision_btn.setText(
                    tr("show_collision_in_3d")
                )
                set_action_icon(self.manual_show_collision_btn, "btn_return_standard_3d.svg" if self._collision_display_active else "btn_show_collision_3d.svg")
            if show_controls:
                show_workspace_controls(self, tab=1)
            try:
                # Recorded OCC samples require the full ram trajectory.
                if matched_occ_report is not None:
                    self.set_cycle_mode(CycleExecutionMode.FULL_CYCLE)
                pc = self._ensure_press_cycle_controller()
                if pc is not None:
                    pc.reset()
                    self.session.active_bend_index = (
                        self.session.controller.active_index
                    )
                else:
                    self.session.reset_all_bends()
                if tuple(self.session.bend_order) != order:
                    raise RuntimeError(tr("reset_changed_the_selected_bend_sequence"))
            except Exception as exc:
                self._manual_preview_unverified = False
                self.status.setText(
                    tr("could_not_prepare_manual_simulation") + str(exc)
                )
                return
            self._configure_for_active_bend()
            self._update_tooling_status_label()
            self._manual_preview_notice.setText(
                self.manual_check_summary.text().splitlines()[0]
                if matched_occ_report is not None else
                tr("manual_preview_collisions_unchecked")
            )
            self._manual_preview_notice.show()
            if matched_occ_report is None:
                self.physical_check_result.setText(
                    tr("unverified_manual_simulation_tool_backgauge_and_machine_collisions_have")
                )
            self._open_coin_preview()
            if not autoplay:
                return
            # Camera stays fixed; use the explicit Fit control to reframe.
            self.play_all()
            if self.session.playback_status == PlaybackStatus.PLAYING:
                scope = (
                    tr("first_bends").format(
                        preview_count, len(order)
                    ) if preview_count < len(order) else
                    tr("all_bends").format(self.session.controller.total_steps)
                )
                self.status.setText(
                    tr("manual_simulation").format(
                        scope,
                        tr("saved_sampled_occ_results")
                        if matched_occ_report is not None
                        else tr("collisions_not_checked"),
                    )
                )
                self._trace_event(
                    "MANUAL_UNVERIFIED_PREVIEW_STARTED",
                    bend_order=list(order),
                    explicit_prefix=list(prefix),
                    preview_count=preview_count,
                    collision_validated=False,
                    physical_status="UNVERIFIED",
                )

        def _configure_for_active_bend(self, *, angle_only=False):
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.sync_from_session()
            if self.session is None:
                return
            target_mag = abs(self.session.target_angle_deg)
            max_steps = max(1, int(round(target_mag * _SLIDER_SCALE)))
            self.angle = self.session.current_angle_deg
            slider_pos = int(round(abs(self.angle) * _SLIDER_SCALE))
            self.slider.blockSignals(True)
            start_angle = (
                self.session.controller.operation_start_deg(self.session.active_bend_index)
                if self.session.controller.has_stages else 0.0
            )
            min_steps = int(round(abs(start_angle) * _SLIDER_SCALE))
            self.slider.setRange(min_steps, max_steps)
            self.slider.setValue(slider_pos)
            self.slider.blockSignals(False)
            if angle_only:
                row = self.operations.topLevelItem(self.session.active_bend_index)
                if row is not None:
                    row.setText(4, f"{self.angle:+.1f}°")
            else:
                self._update_operations_visual_state()
                self._sync_playback_buttons()
                if self._viewer_tabs.currentWidget() is self._flat_view:
                    self._draw_flat_pattern(reset_camera=False)

        def _on_operation_selected(self, current, _column=None):
            """Seek on an explicit row click or a requested setup preview."""
            if (self.session is None or current is None
                    or self._closing or self._staged_dnd_pending
                    or self._staged_dnd_in_progress):
                return
            idx = self.operations.indexOfTopLevelItem(current)
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                if idx>=0 and idx!=mode.index and not self._manual_selection_enabled:
                    mode.select(idx)
                return
            if idx < 0 or idx == self.session.active_bend_index:
                return
            self._stop_timer()
            self._machine_pose_fault = None
            # A row jump starts that operation. Pausing or scrubbing the same
            # row bypasses this path and retains its intermediate angle.
            self.session.controller.seek_staged_operation_start(idx)
            self.session.active_bend_index = idx
            pc = self._ensure_press_cycle_controller()
            if pc is not None:
                pc.select_operation(idx)
                self.session.active_bend_index = self.session.controller.active_index
            else:
                self.session.select_bend_index(idx)
            self._configure_for_active_bend()
            self._update_tooling_status_label()
            self.draw()
            # Camera stays fixed; use the explicit Fit control to reframe.

        def _on_slider_changed(self, slider_val: int):
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.seek(slider_val)
            if self.session is None:
                return
            target = self.session.target_angle_deg
            sign = 1.0 if target >= 0 else -1.0
            start = (
                self.session.controller.operation_start_deg(self.session.active_bend_index)
                if self.session.controller.has_stages else 0.0
            )
            mag = min(abs(target), max(abs(start), float(slider_val) / _SLIDER_SCALE))
            signed_angle = 0.0 if mag < 1e-9 else sign * mag
            if slider_val == self.slider.minimum():
                signed_angle = start
            elif slider_val == self.slider.maximum():
                signed_angle = target
            self.set_angle(signed_angle)

        def set_angle(self, signed_angle_deg: float):
            """Set the active bend to a signed angle manually (stops auto-playback if active)."""
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.set_angle(signed_angle_deg)
            if self.session is None:
                return
            self._machine_pose_fault = None
            if self.timer.isActive() or self.playing:
                self._stop_timer()
            try:
                controller = self.session.controller
                if (controller.has_stages
                        and controller.active_index != controller.completed_step_count):
                    controller.seek_staged_operation_start(controller.active_index)
                pc = self._ensure_press_cycle_controller()
                if pc is not None:
                    pc.set_manual_preview_angle(float(signed_angle_deg))
                    self.session.active_bend_index = self.session.controller.active_index
                else:
                    self.session.set_active_angle(float(signed_angle_deg))
            except Exception as exc:
                _error(tr("invalid_angle_change_rejected").format(exc))
                raise
            self.angle = self.session.current_angle_deg
            slider_pos = int(round(abs(self.angle) * _SLIDER_SCALE))
            if self.slider.value() != slider_pos:
                self.slider.blockSignals(True)
                self.slider.setValue(slider_pos)
                self.slider.blockSignals(False)
            self._update_operations_visual_state()
            self._sync_playback_buttons()
            self._update_tooling_status_label()
            self.draw()

        def reset(self):
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.select(0)
            self._machine_pose_fault = None
            # Reset is preparation for a new playback, not an explicit
            # request to stop recording. Keep the JSONL stream open so
            # the following Play All and its FRAME events are captured.
            self._trace_event("RESET")
            self._stop_timer()
            if self.session is not None:
                pc = self._ensure_press_cycle_controller()
                if pc is not None:
                    pc.reset()
                    self.session.active_bend_index = self.session.controller.active_index
                else:
                    self.session.reset_all_bends()
                self._configure_for_active_bend()
                self._update_tooling_status_label()
                self.draw()

        def play_all(self):
            """Start or restart full bend-sequence playback across all bends."""
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.play()
            if self.session is None:
                return
            if self._limited_preview_complete():
                self._show_preview_limit()
                return
            self._collision_display_active = False
            sync_collisions = getattr(self, "_sync_collision_view_button", None)
            if sync_collisions is not None:
                sync_collisions()
            if (self._machine_pose_fault and
                    self.execution_mode == CycleExecutionMode.FULL_CYCLE):
                self.status.setText(tr(
                    "full_cycle_stopped_due_to_geometry_switch_to_bend",
                    reason=self._machine_pose_fault))
                return
            try:
                pc = self._ensure_press_cycle_controller()
                if isinstance(pc, PressCycleController):
                    from ..bcode.runtime import prepare_playback
                    if not prepare_playback(self,pc):
                        return
                if pc is not None and self.execution_mode == CycleExecutionMode.FULL_CYCLE:
                    pc.play_all()
                    self.session.active_bend_index = self.session.controller.active_index
                else:
                    self.session.play_all()
                    if pc is not None:
                        pc.phase = CyclePhase.BENDING
                        pc.on_tooling_changed()
            except (SequenceError, PressCycleError) as exc:
                # Fail closed: never start an automatic timer after an
                # invalid sequence or transfer/machine state.
                if self.execution_mode == CycleExecutionMode.FULL_CYCLE:
                    self._machine_pose_fault = str(exc)
                if self.press_cycle is not None:
                    self.press_cycle.pause()
                else:
                    self.session.pause()
                self._stop_timer()
                self.status.setText(tr_message(exc))
                return
            self._configure_for_active_bend()
            self._update_tooling_status_label()
            self._start_motion_trace()
            self.playing = True
            self._last_tick_monotonic = time.monotonic()
            self._sync_playback_buttons()
            if not self.timer.isActive():
                self.timer.start()
            if not self._open_coin_preview():
                return
            if self.session.playback_status == PlaybackStatus.PLAYING:
                if not self.timer.isActive():
                    self.timer.start()
                from ..ui.program_window import draft_notice
                notice = draft_notice(self)
                self.status.setText(tr("auto_play_bend_timer_ms",
                                       mode=phase_label(self.execution_mode.value),
                                       bend=self.session.active_bend_id,
                                       timer=self.timer.interval()) + (" · " + notice if notice else ""))
            else:
                self.status.setText(tr("auto_play_did_not_start_status",
                                       status=phase_label(self.session.playback_status.value),
                                       reason=self._machine_pose_fault or tr("check_the_sequence_state")))
            _log("Play All started at bend {}".format(self.session.active_bend_id))

        def pause(self):
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.pause()
            if self.session is None:
                return
            self._trace_event("USER_PAUSE")
            pc = self._ensure_press_cycle_controller()
            if pc is not None and self.execution_mode == CycleExecutionMode.FULL_CYCLE:
                pc.pause()
            else:
                self.session.pause()
            self._stop_timer()
            self._update_tooling_status_label()
            self.draw()
            _log("Playback paused at {:+.1f} deg".format(self.angle))

        def resume(self):
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.play()
            if self.session is None:
                return
            if self._machine_pose_fault and (
                self.execution_mode == CycleExecutionMode.FULL_CYCLE
            ):
                self.status.setText(
                    tr("cannot_continue_this_full_cycle_choose_bend_only_in").format(
                        self._machine_pose_fault
                    )
                )
                return
            self._trace_event("USER_RESUME")
            try:
                pc = self._ensure_press_cycle_controller()
                if isinstance(pc, PressCycleController):
                    from ..bcode.runtime import prepare_playback
                    if not prepare_playback(self,pc):
                        return
                if pc is not None and self.execution_mode == CycleExecutionMode.FULL_CYCLE:
                    pc.resume()
                    self.session.active_bend_index = self.session.controller.active_index
                else:
                    self.session.resume()
                    if pc is not None:
                        pc.phase = CyclePhase.BENDING
            except (SequenceError, PressCycleError) as exc:
                # Fail closed: never start an automatic timer after an
                # invalid sequence or transfer/machine state.
                if self.execution_mode == CycleExecutionMode.FULL_CYCLE:
                    self._machine_pose_fault = str(exc)
                if self.press_cycle is not None:
                    self.press_cycle.pause()
                else:
                    self.session.pause()
                self._stop_timer()
                self.status.setText(tr_message(exc))
                return
            self._configure_for_active_bend()
            self._update_tooling_status_label()
            self.playing = True
            self._last_tick_monotonic = time.monotonic()
            self._sync_playback_buttons()
            if not self.timer.isActive():
                self.timer.start()
            if self._open_coin_preview():
                _log("Playback resumed at bend {}".format(self.session.active_bend_id))

        def _toggle_play_pause(self):
            """Single task-panel control for start, pause and resume."""
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.toggle()
            if self.session is None:
                return
            st = self.session.playback_status
            if st == PlaybackStatus.PLAYING:
                self.pause()
            elif st == PlaybackStatus.PAUSED:
                self.resume()
            else:
                self.play_all()

        def next_step(self):
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.select(mode.index+1)
            if self.session is None:
                return
            if self._limited_preview_complete():
                self._show_preview_limit()
                return
            native_hit = self._native_collision_for_playback()
            if native_hit is not None:
                valid, next_index = self.session.controller.is_valid_sequential_prefix()
                hit_index = self.session.bend_order.index(native_hit["bend_id"])
                if valid and next_index >= hit_index:
                    if not self._collision_display_active:
                        self._show_first_collision_in_3d()
                    return
            self._collision_display_active = False
            sync_collisions = getattr(self, "_sync_collision_view_button", None)
            if sync_collisions is not None:
                sync_collisions()
            self._stop_timer()
            self._machine_pose_fault = None
            try:
                pc = self._ensure_press_cycle_controller()
                if pc is not None:
                    pc.next_step()
                    self.session.active_bend_index = self.session.controller.active_index
                else:
                    self.session.next_step()
            except SequenceError as exc:
                self.status.setText(tr_message(exc))
                return
            self._configure_for_active_bend()
            self._update_tooling_status_label()
            self.draw()
            # Camera stays fixed; use the explicit Fit control to reframe.

        def previous_step(self):
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.select(mode.index-1)
            if self.session is None:
                return
            self._stop_timer()
            self._collision_display_active = False
            sync_collisions = getattr(self, "_sync_collision_view_button", None)
            if sync_collisions is not None:
                sync_collisions()
            self._machine_pose_fault = None
            try:
                pc = self._ensure_press_cycle_controller()
                if pc is not None:
                    pc.previous_step()
                    self.session.active_bend_index = self.session.controller.active_index
                else:
                    self.session.previous_step()
            except SequenceError as exc:
                self.status.setText(tr_message(exc))
                return
            self._configure_for_active_bend()
            self._update_tooling_status_label()
            self.draw()
            # Camera stays fixed; use the explicit Fit control to reframe.

        def _limited_preview_complete(self):
            limit = self._partial_preview_limit
            return limit is not None and all(
                self.session.controller.is_bend_completed(bid)
                for bid in self.session.bend_order[:limit]
            )

        def _show_preview_limit(self):
            self.status.setText(
                tr("playback_reached_the_check_boundary_bends")
                .format(self._partial_preview_limit, len(self.session.bend_order))
            )

        def advance(self):
            """One Qt tick drives exactly one sequencer/cycle advance."""
            mode=vars(self).get("_folding_mode")
            if mode is not None:
                return mode.advance()
            if not self._playback_alive():
                return
            if self.session is None:
                self._stop_timer()
                return
            # A partial candidate must finish retracting the final
            # punch before stopping. Otherwise the last sampled geometry
            # freezes at BOTTOM/BENDING and looks like an illegal setup.
            partial_safe_to_stop = (
                self.execution_mode != CycleExecutionMode.FULL_CYCLE
                or self.press_cycle is None
                or self.press_cycle.phase in (
                    CyclePhase.STEP_COMPLETE, CyclePhase.COMPLETED,
                    CyclePhase.IDLE,
                )
            )
            if partial_safe_to_stop and self._limited_preview_complete():
                self.session.pause()
                if self.press_cycle is not None:
                    self.press_cycle.pause()
                self._stop_timer()
                # The last permitted pose is a stationary review frame.
                # Restore its full display tessellation after adaptive playback.
                self._update_3d_preview(force=True)
                self._finish_motion_trace("PARTIAL_PREVIEW_FINISHED")
                self._show_preview_limit()
                return
            if self.session.playback_status != PlaybackStatus.PLAYING:
                self._stop_timer()
                self.status.setText(
                    tr("auto_play_stopped", status=phase_label(self.session.playback_status.value))
                )
                return
            now = time.monotonic()
            dt = (
                0.035 if self._last_tick_monotonic is None
                else max(0.005, now - self._last_tick_monotonic)
            )
            self._last_tick_monotonic = now
            self._trace_frame_dt = dt

            try:
                previous_bend = self.session.active_bend_index
                pc = self._ensure_press_cycle_controller()
                phase_before = pc.phase.value if pc is not None else None
                if (pc is not None and
                        self.execution_mode == CycleExecutionMode.FULL_CYCLE):
                    pc.advance_time(dt)
                    self.session.active_bend_index = (
                        self.session.controller.active_index
                    )
                else:
                    # Bend Only is genuine TIMER-driven automatic playback,
                    # even if machine pose is unsupported for nonparallel bends.
                    self.session.advance_time(dt)
                    if (self.session.active_bend_index != previous_bend
                            and self.tooling_setup.aligned):
                        self._sync_tooling_to_active_bend()
                    elif pc is not None:
                        # Exactly the same coupled stroke model as the
                        # manual slider. Do not leave the punch parked
                        # while the sheet is bending in Bend Only mode.
                        pc.preview_punch_at_current_angle()
                angle_only = (
                    getattr(self.session.unfold_data, "dxf_manual", False)
                    and self.session.active_bend_index == previous_bend
                    and self.session.playback_status == PlaybackStatus.PLAYING
                )
                self._configure_for_active_bend(angle_only=angle_only)
                if not angle_only:
                    self._update_tooling_status_label()
                # A real OCC collision was recorded at this exact bend
                # and phase. Do not animate through it as if it passed:
                # stop playback and display the native sampled XYZ pose,
                # including all previously formed panels.
                native_hit = self._native_collision_for_playback()
                native_pose = (
                    (native_hit["first_blocker"].get("sampled_machine_pose")
                     or {}) if native_hit is not None else {}
                )
                phase_now = (
                    pc.phase.value if pc is not None
                    and self.execution_mode == CycleExecutionMode.FULL_CYCLE
                    else "BEND_ONLY"
                )
                hit_phase = native_pose.get("phase")
                if (native_hit is not None
                        and ((self.session.active_bend_id == native_hit["bend_id"]
                              and phase_now == hit_phase)
                             or (self.session.controller.operation_at(previous_bend).bend_id == native_hit["bend_id"]
                                 and phase_before == hit_phase))):
                    if pc is not None:
                        pc.pause()
                    else:
                        self.session.pause()
                    self._stop_timer()
                    self._collision_display_active = True
                    if hasattr(self, "manual_show_collision_btn"):
                        self.manual_show_collision_btn.setText(
                            tr("return_to_standard_3d_view")
                        )
                        set_action_icon(self.manual_show_collision_btn, "btn_return_standard_3d.svg" if self._collision_display_active else "btn_show_collision_3d.svg")
                    rendered = self._open_coin_preview()
                    reason = (
                        tr("occ_collision_angle_ram_z_mm")
                    ).format(
                        native_hit["bend_id"], phase_label(hit_phase),
                        float(native_pose["signed_angle_deg"]),
                        float(native_pose["ram_z_mm"]),
                        tr("saved_occ_frame_displayed_in_coin3d")
                        if rendered else self._coin_frame_status.text(),
                    )
                    self.physical_check_result.setText(reason)
                    self.status.setText(reason)
                    self._trace_event(
                        "MANUAL_PLAYBACK_HALTED_AT_NATIVE_COLLISION",
                        bend_id=native_hit["bend_id"],
                        sampled_machine_pose=native_pose,
                        phase=hit_phase,
                    )
                    self._finish_motion_trace("NATIVE_COLLISION")
                    return
                if not self.draw() or not self._playback_alive():
                    return
                if self.session.playback_status == PlaybackStatus.COMPLETED:
                    self._stop_timer()
                    self._last_3d_frame_at = -1.0
                    self._update_3d_preview(force=True)
                    self._finish_motion_trace("PLAYBACK_COMPLETED")
                    self.status.setText(tr("auto_play_completed_bends",
                                           mode=phase_label(self.execution_mode.value),
                                           count=self.session.controller.total_steps,
                                           warning=(tr("manual_preview_without_collision_checks")
                                                    if self._manual_preview_unverified else "")))
                    _log("Sequence playback completed")
                else:
                    phase = (
                        pc.phase.value
                        if pc is not None and
                        self.execution_mode == CycleExecutionMode.FULL_CYCLE
                        else "BEND_ONLY"
                    )
                    self.status.setText(
                        tr("auto_play_bend_angle_ms",
                            mode=phase_label(self.execution_mode.value),
                            phase=phase_label(phase),
                            bend=self.session.active_bend_id,
                            angle=self.session.current_angle_deg,
                            timer=self.timer.interval(),
                            check=(" | OCC: " + evidence_label(
                                self._manual_3d_verdicts.get(
                                    self.session.active_bend_id,
                                    "UNVERIFIED",
                                )
                            ) + tr("sampled_check")
                             if self._matching_manual_occ_report(
                                 tuple(self.session.bend_order)
                             ) is not None else
                             " | " + tr("unverified_5f496335")))
                    )
            except Exception as exc:
                _desktop_debug_event("PLAYBACK_STEP_ERROR", error=str(exc),
                                     traceback=traceback.format_exc(),
                                     qt_state=self._qt_debug_state())
                # A failed controller step must not leave a logically PLAYING
                # FoldState after stopping the Qt timer. The last valid
                # angles remain observable; resuming Full Cycle requires
                # an explicit reset or mode change, never silent replay.
                if not self._playback_alive():
                    return
                reason = "AUTO PLAY ERROR: {}".format(exc)
                _error(reason + "\n" + traceback.format_exc())
                if self.execution_mode == CycleExecutionMode.FULL_CYCLE:
                    self._machine_pose_fault = reason
                try:
                    if self.press_cycle is not None:
                        self.press_cycle.pause()
                    else:
                        self.session.pause()
                except Exception:
                    _error("Failed to pause controller after automatic playback error")
                self._stop_timer()
                self._trace_event("AUTOPLAY_ERROR", reason=reason)
                self._finish_motion_trace("AUTOPLAY_ERROR")
                self._sync_playback_buttons()
                self.status.setText(reason + tr("state_frozen_use_reset_or_change_mode_to_restart"))

        def fit(self):
            if not self._preview_3d._native and self._viewer_tabs.currentWidget() is self._flat_view:
                self._flat_view.reset_camera()
            else:
                self._preview_3d.reset_camera(whole_scene=self.machine_preview_checkbox.isChecked())

        def _halt_unsupported_machine_pose(self, reason):
            """Pause Coin3D playback at the last rendered machine pose.

                The FoldState is never rolled back: the display is explicitly
                the LAST VERIFIED FRAME, not a claim that current bend is valid.
                """
            reason = str(reason)
            if self._machine_pose_fault == reason:
                return
            self._machine_pose_fault = reason
            self._trace_event(
                "KINEMATIC_POSE_HALT",
                bend=str(self.session.active_bend_id) if self.session else "",
                reason=reason,
            )
            _warn("Coin3D machine pose HALT: {}".format(reason))
            if self.press_cycle is not None:
                self.press_cycle.pause()
            elif self.session is not None:
                self.session.pause()
            self._stop_timer()
            # A diagnostic halt is terminal for this recording. Persist
            # both JSONL and the summary immediately; do not leave a
            # buffered trace open waiting for a separate user action.
            self._finish_motion_trace("KINEMATIC_POSE_HALT")
            self.status.setText(tr("simulation_stopped_b76a8926", reason=reason))

    return Playback
