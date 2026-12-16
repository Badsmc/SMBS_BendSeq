"""Press cycle configuration, timer and playback controls."""
from __future__ import annotations

import math
from freecad.bendseq.ui.localization import tr
from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.fold_sequence import PlaybackStatus
from freecad.bendseq.core.kinematics2d.press_cycle import (
    CycleConfig, CycleExecutionMode, PressCycleController, PressCycleError,
)


def press_cycle_controls_mixin(QtWidgets, activate_task_dialog, embed_task_dialog):
    class PressCycleControls:
        def _ensure_press_cycle_controller(self) -> PressCycleController | None:
            if self.session is None:
                self.press_cycle = None
                return None
            if self.press_cycle is not None:
                ctrl = getattr(self.session, "controller", None)
                if ctrl is None or getattr(self.press_cycle, "sequence", None) is ctrl:
                    self.press_cycle.loading_rear_frame_for_step = self._rear_frame_for_preview
                    self.press_cycle.loading_orientation_by_bend = (
                        self._effective_operation_orientation_map()
                    )
                    self.press_cycle.initial_feed_preview_mm = (
                        self.backgauge_model.initial_feed_preview_mm
                        if self.backgauge_model is not None else 0.0
                    )
                    self.press_cycle.bind_operation_tools(self._operation_tools(playback=True))
                    return self.press_cycle
            ctrl = getattr(self.session, "controller", None)
            if ctrl is None:
                return self.press_cycle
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
            self.press_cycle.bind_operation_tools(self._operation_tools(playback=True))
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
            idx = 1 if resolved == CycleExecutionMode.FULL_CYCLE else 0
            if self.cycle_mode_combo.currentIndex() != idx:
                self.cycle_mode_combo.blockSignals(True)
                self.cycle_mode_combo.setCurrentIndex(idx)
                self.cycle_mode_combo.blockSignals(False)
            self._update_press_cycle_labels()
            self.draw()

        def _on_cycle_mode_combo_changed(self, _index: int):
            data = self.cycle_mode_combo.currentData()
            if data in (CycleExecutionMode.BEND_ONLY.value, CycleExecutionMode.FULL_CYCLE.value):
                self.set_cycle_mode(CycleExecutionMode(data))

        def set_cycle_config(self, config: CycleConfig) -> None:
            self.cycle_config = config
            if self.session is not None:
                self.session.controller.speed_deg_per_sec = float(config.bend_rate_deg_s)
            if self.press_cycle is not None:
                self.press_cycle.set_config(config)
            self._update_press_cycle_labels()
            self.draw()

        def _on_cycle_speed_changed(self, val: float):
            try:
                fval = float(val)
            except (TypeError, ValueError):
                return
            if not math.isfinite(fval) or fval <= 0.0:
                return
            new_cfg = CycleConfig(
                approach_speed_mm_s=self.cycle_config.approach_speed_mm_s,
                retract_speed_mm_s=self.cycle_config.retract_speed_mm_s,
                bend_rate_deg_s=fval,
                bend_duration_s=self.cycle_config.bend_duration_s,
                initial_clearance_mm=self.cycle_config.initial_clearance_mm,
                preview_stroke_mm=self.cycle_config.preview_stroke_mm,
                bottom_dwell_s=self.cycle_config.bottom_dwell_s,
            )
            self.set_cycle_config(new_cfg)

        def open_cycle_config_dialog(self):
            if activate_task_dialog(self, "cycle_config"):
                return
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle(tr("press_cycle_settings_kinematic_preview"))
            vbox = QtWidgets.QVBoxLayout(dlg)

            note = QtWidgets.QLabel(
                tr("these_settings_control_punch_movement_and_angle_change_in")
            )
            note.setWordWrap(True)
            vbox.addWidget(note)

            form = QtWidgets.QFormLayout()
            sp_app = QtWidgets.QDoubleSpinBox()
            sp_app.setRange(0.5, 500.0)
            sp_app.setValue(self.cycle_config.approach_speed_mm_s)
            form.addRow(tr("approach_speed_mm_s"), sp_app)

            sp_ret = QtWidgets.QDoubleSpinBox()
            sp_ret.setRange(0.5, 500.0)
            sp_ret.setValue(self.cycle_config.retract_speed_mm_s)
            form.addRow(tr("retract_speed_mm_s"), sp_ret)

            sp_rate = QtWidgets.QDoubleSpinBox()
            sp_rate.setRange(1.0, 720.0)
            sp_rate.setValue(self.cycle_config.bend_rate_deg_s)
            form.addRow(tr("bend_rate_s"), sp_rate)

            sp_clr = QtWidgets.QDoubleSpinBox()
            sp_clr.setRange(0.5, 200.0)
            sp_clr.setValue(self.cycle_config.initial_clearance_mm)
            form.addRow(tr("initial_clearance_mm"), sp_clr)

            sp_strk = QtWidgets.QDoubleSpinBox()
            sp_strk.setRange(0.5, 150.0)
            sp_strk.setValue(self.cycle_config.preview_stroke_mm)
            form.addRow(tr("preview_stroke_mm"), sp_strk)

            sp_dwell = QtWidgets.QDoubleSpinBox()
            sp_dwell.setRange(0.0, 30.0)
            sp_dwell.setSingleStep(0.05)
            sp_dwell.setValue(self.cycle_config.bottom_dwell_s)
            form.addRow(tr("bottom_dwell_s"), sp_dwell)
            vbox.addLayout(form)

            btn_row = QtWidgets.QHBoxLayout()
            btn_ok = QtWidgets.QPushButton(tr("apply"))
            btn_cancel = QtWidgets.QPushButton(tr("cancel"))
            set_action_icon(btn_ok, "btn_apply.svg")
            set_action_icon(btn_cancel, "btn_dialog_cancel.svg")
            btn_row.addWidget(btn_ok)
            btn_row.addWidget(btn_cancel)
            vbox.addLayout(btn_row)

            def on_apply():
                try:
                    cfg = CycleConfig(
                        approach_speed_mm_s=float(sp_app.value()),
                        retract_speed_mm_s=float(sp_ret.value()),
                        bend_rate_deg_s=float(sp_rate.value()),
                        initial_clearance_mm=float(sp_clr.value()),
                        preview_stroke_mm=float(sp_strk.value()),
                        bottom_dwell_s=float(sp_dwell.value()),
                    )
                    self.cycle_speed_spin.blockSignals(True)
                    self.cycle_speed_spin.setValue(cfg.bend_rate_deg_s)
                    self.cycle_speed_spin.blockSignals(False)
                    self.set_cycle_config(cfg)
                    dlg.accept()
                except PressCycleError as exc:
                    self.status.setText(str(exc))

            btn_ok.clicked.connect(on_apply)
            btn_cancel.clicked.connect(dlg.reject)
            embed_task_dialog(self, dlg, tr("cycle_settings"), "cycle_config")

        def _playback_alive(self):
            return (not self._closing and self._qt_is_valid(self)
                    and self._qt_is_valid(self.timer))

        def _stop_timer(self):
            if not self._playback_alive():
                return
            self.timer.stop()
            self.playing = False
            self._last_tick_monotonic = None
            self._sync_playback_buttons()

        def _sync_playback_buttons(self):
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
            can_edit_order = can_reorder_val and len(bend_order) > 1
            idx = getattr(self.session, "active_bend_index", 0)
            total = len(bend_order)
            canonical = getattr(self.session, "canonical_order", bend_order)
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
