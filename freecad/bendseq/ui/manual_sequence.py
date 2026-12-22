"""Manual bend order editing. The workspace owns session and widget state."""
import time
import traceback

from ..core.kinematics2d.fold_sequence import SequenceError, parse_manual_bend_order
from ..core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event, is_debug_log_enabled
from .localization import tr, tr_message


def manual_sequence_mixin(QtWidgets, show_workspace_controls):
    class ManualSequence:
        def activate_manual_mode(self):
            """Focus the flat pattern, including from a native Coin document."""
            if self.session is None:
                self.status.setText(tr("load_a_sheetmetal_unfold_first"))
                return
            if getattr(getattr(self, "_preview_3d", None), "_native", False):
                from .program_window import open_program
                from ..commands.workspace_runtime import _qt
                open_program(self, *_qt())
            if not self._manual_selection_enabled:
                self._start_sequence_selection()
            else:
                self._viewer_tabs.setCurrentWidget(self._flat_view)
                self._draw_flat_pattern(reset_camera=False)
            show_workspace_controls(self, tab=1)

        def _start_sequence_selection(self):
            """Start with an empty selection and one full-angle pass per bend."""
            from ..commands.staged_operations import _remap_passes
            from ..core.kinematics2d.staged_bends import BendOperation

            session = self.session
            ctrl = session.controller
            self._stop_timer()
            before = ctrl.operation_steps
            self._sequence_backup = (
                session, tuple(session.bend_order), ctrl.operation_snapshot(),
                list(self._manual_sequence_prefix), getattr(self, "_auto_plan", None), self.backgauge_model,
                dict(self._operation_overrides), dict(self._manual_orientation_overrides),
                dict(self._manual_operation_orientation_overrides),
                set(self._fast_advisory_orientation_keys),
                self._manual_orientation_order, dict(self._manual_orientation_by_bend),
                dict(getattr(self, "_automatic_loading", {})), getattr(self, "_program_meta", {}),
            )
            session.reset_all_bends()
            ctrl.restore_operation_snapshot([
                BendOperation(bid, bid, ctrl.target_for(bid)).to_dict()
                for bid in session.canonical_order
            ])
            for step in before:
                if step.kind == "FINISH":
                    _remap_passes(self, before, step.bend_id)
            session.active_bend_index = ctrl.active_index
            self.press_cycle = None
            self._auto_plan = None
            self._automatic_loading = {}
            self._manual_sequence_prefix = []
            self._preview_only_planar_order = None
            self._manual_orientation_order = ()
            self._manual_orientation_by_bend = {}
            self._fast_advisory_orientation_keys.clear()
            self._latest_mesh_collision = None
            self._embedded_diagnostics_history = None
            self._machine_pose_fault = None
            self._machine_gauge_envelope_cache = None
            self._ergonomic_loading_cache_key = None
            self._set_collision_views(())
            self._set_task_result("Mesh", "idle", tr("this_part_has_not_been_checked_yet"))
            self._viewer_tabs.setCurrentWidget(self._flat_view)
            self._manual_selection_enabled = True
            if not self._apply_manual_order(()):
                self._cancel_sequence_selection()
                self._close_sequence_edit_controls()
                return
            self._open_sequence_edit_controls()
            self._update_manual_hint()

        def _cancel_sequence_selection(self):
            backup = getattr(self, "_sequence_backup", None)
            if not backup or backup[0] is not self.session:
                return
            (session, order, steps, prefix, automatic, self.backgauge_model,
             self._operation_overrides, self._manual_orientation_overrides,
             self._manual_operation_orientation_overrides, self._fast_advisory_orientation_keys,
             orientation_order, orientation_map, self._automatic_loading, self._program_meta) = backup
            self._stop_timer()
            session.reset_all_bends()
            session.set_bend_order(order)
            session.controller.restore_operation_snapshot(steps)
            self._manual_selection_enabled = False
            self.press_cycle = None
            self._machine_gauge_envelope_cache = None
            self._backgauge_preview_cache.clear()
            self._ergonomic_loading_cache_key = None
            self._manual_preview_unverified = session.controller.has_stages
            if self._manual_preview_unverified:
                self._manual_preview_notice.setText(tr("prebend_finish_kinematic_simulation_sequence_collision_check_not_performed"))
            self._manual_preview_notice.setVisible(self._manual_preview_unverified)
            self.status.setText(tr("manual_preview_collisions_unchecked"))
            self._auto_plan = automatic
            self._manual_orientation_order = orientation_order
            self._manual_orientation_by_bend = orientation_map
            self._manual_sequence_prefix = prefix
            self._sync_manual_order_input()
            self._populate_operations()

        def _update_manual_hint(self):
            """Compact status instead of an instructional text panel."""
            if self._manual_selection_enabled:
                prefix = self._manual_sequence_prefix
                self.status.setText(
                    tr("order_collisions_not_checked").format(
                        len(prefix),
                        len(self.session.bend_order) if self.session else 0,
                        " → ".join(prefix) or tr("sequence_is_empty"),
                    )
                )

        def _sync_manual_order_input(self):
            selected = tuple(self._manual_sequence_prefix) or self.session.bend_order
            self.manual_order_input.setText(" ".join(selected))
            self.manual_order_input.setModified(False)

        def _apply_typed_manual_order(self):
            if not self.manual_order_input.isModified():
                return True
            if self.session is None:
                self.status.setText(tr("load_a_sheetmetal_unfold_first"))
                return False
            if self.session.controller.has_stages:
                self.status.setText(
                    tr("for_a_staged_bend_reorder_operations_by_dragging_table")
                )
                return False
            try:
                selected = parse_manual_bend_order(
                    self.manual_order_input.text(), self.session.canonical_order,
                )
            except SequenceError as exc:
                self.status.setText(tr_message(exc))
                return False
            if selected == tuple(self._manual_sequence_prefix):
                self._sync_manual_order_input()
                return True
            self._stop_timer()
            self.session.reset_all_bends()
            return self._apply_manual_order(selected)

        def _select_flat_bend(self, bend_id):
            if self._closing or not self._qt_is_valid(self):
                return
            if (self.session is None or not self._manual_selection_enabled
                    or self._task_progress_busy):
                return
            if is_debug_log_enabled():
                _desktop_debug_event(
                    "MANUAL_FLAT_BEND_CLICK",
                    bend_id=str(bend_id),
                    accepted_before=list(self._manual_sequence_prefix),
                    current_order=list(self.session.bend_order),
                )
            if bend_id in self._manual_sequence_prefix:
                self.status.setText(
                    tr("line_is_already_numbered").format(
                        bend_id, self._manual_sequence_prefix.index(bend_id) + 1)
                )
                return
            if bend_id not in self.session.fold_state.bends:
                self.status.setText(tr("unknown_line") + str(bend_id))
                return
            if not self.session.can_reorder():
                self.status.setText(
                    tr("stop_and_reset_the_simulation_before_changing_the_sequence")
                )
                return
            prefix = (*self._manual_sequence_prefix, bend_id)
            if not self._apply_manual_order(prefix):
                return
            if is_debug_log_enabled():
                _desktop_debug_event(
                    "MANUAL_FLAT_BEND_ACCEPTED",
                    bend_id=str(bend_id),
                    sequence=list(prefix),
                )

        def _apply_manual_order(self, prefix):
            if self._closing or not self._qt_is_valid(self):
                _desktop_debug_event("MANUAL_ORDER_IGNORED", reason="workspace_destroyed")
                return False
            prefix = tuple(prefix)
            if not is_debug_log_enabled():
                return self._apply_manual_order_steps(prefix, lambda stage: None)
            started = time.perf_counter()
            stage = "set_bend_order"

            stage_ms = {}
            log_seconds = 0.0

            def checkpoint(next_stage):
                nonlocal stage, last, log_seconds
                now = time.perf_counter()
                stage_ms[stage] = round((now - last) * 1000, 3)
                stage = next_stage
                _desktop_debug_event("MANUAL_ORDER_STAGE", stage=stage, prefix=prefix)
                last = time.perf_counter()
                log_seconds += last - now

            qt_state = self._qt_debug_state()
            before_log = time.perf_counter()
            _desktop_debug_event("MANUAL_ORDER_STARTED", prefix=prefix, qt_state=qt_state)
            last = time.perf_counter()
            log_seconds += last - before_log
            try:
                applied = self._apply_manual_order_steps(prefix, checkpoint)
            except Exception as exc:
                _desktop_debug_event("MANUAL_ORDER_ERROR", stage=stage, prefix=prefix,
                                     qt_state=self._qt_debug_state(), error=str(exc),
                                     traceback=traceback.format_exc())
                raise
            finished = time.perf_counter()
            stage_ms[stage] = round((finished - last) * 1000, 3)
            _desktop_debug_event("MANUAL_ORDER_COMPLETED" if applied else
                                 "MANUAL_ORDER_REJECTED", stage=stage, prefix=prefix,
                                 elapsed_ms=round((finished - started) * 1000, 2),
                                 stage_ms=stage_ms, checkpoint_log_ms=round(log_seconds * 1000, 3))
            return applied

        def _apply_manual_order_steps(self, prefix, checkpoint):
            if self.session is None:
                return False
            remainder = tuple(
                bend_id for bend_id in self.session.canonical_order
                if bend_id not in prefix
            )
            try:
                self.session.set_bend_order(prefix + remainder)
            except SequenceError as exc:
                _desktop_debug_event("MANUAL_ORDER_SEQUENCE_ERROR", error=str(exc),
                                     prefix=prefix, traceback=traceback.format_exc())
                self.status.setText(tr_message(exc))
                return False
            self._manual_sequence_prefix = list(prefix)
            self._manual_3d_verdicts.clear()
            self._manual_retract_verdicts.clear()
            self._last_manual_sequence_report = None
            checkpoint("reset_validation")
            self._clear_manual_check_feedback()
            if self._manual_orientation_order != tuple(self.session.bend_order):
                self._manual_orientation_order = ()
                self._manual_orientation_by_bend = {}
                self._ergonomic_loading_cache_key = None
            if prefix:
                self.session.select_bend_index(len(prefix) - 1)
            self._preview_only_planar_order = None
            self._manual_preview_unverified = False
            self._manual_preview_notice.hide()
            self._partial_preview_limit = None
            self._selected_planar_gauge_order = ()
            self._selected_planar_gauge_positions = {}
            self._selected_planar_gauge_model_id = None
            self._backgauge_preview_cache.clear()
            self._conditional_bends_status.clear()
            checkpoint("update_order_controls")
            self._sync_manual_order_input()
            # Reuse ordinary rows. Staged rows have different action widgets.
            if not self._playback_alive() or not self._qt_is_valid(self.operations):
                return False
            reuse = (self._manual_selection_enabled
                     and not self.session.controller.has_stages
                     and self.operations.topLevelItemCount() == len(self.session.ordered_bends)
                     and all(isinstance(self.operations.itemWidget(
                         self.operations.topLevelItem(i), 9), QtWidgets.QToolButton)
                         for i in range(self.operations.topLevelItemCount())))
            if reuse:
                self._update_operations_visual_state()
            else:
                self._populate_operations()
            if not self._qt_is_valid(self):
                return False
            checkpoint("configure_active_bend")
            # Rows already carry the current angle. Draw the flat view once below.
            self._configure_for_active_bend(angle_only=True)
            self._sync_playback_buttons()
            if not self._qt_is_valid(self):
                _desktop_debug_event("MANUAL_ORDER_INTERRUPTED", prefix=prefix)
                return False
            checkpoint("draw_flat_pattern")
            self._draw_flat_pattern()
            checkpoint("update_status")
            self._update_manual_hint()
            self.status.setText(
                tr("manual_order_not_checked").format(
                    len(prefix), len(self.session.bend_order),
                    " → ".join(prefix or self.session.bend_order)
                )
            )
            return True

        def _undo_manual_bend(self):
            if self.session is None or not self.session.can_reorder():
                return
            if self._manual_sequence_prefix:
                self._apply_manual_order(self._manual_sequence_prefix[:-1])

        def _clear_manual_order(self):
            if self.session is None:
                return
            self._stop_timer()
            self.session.reset_all_bends()
            self._manual_orientation_order = ()
            self._manual_orientation_by_bend = {}
            self._apply_manual_order(())

    return ManualSequence
