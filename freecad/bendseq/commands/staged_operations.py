"""Prebend editing, staged operations and reordering."""
from __future__ import annotations

from freecad.bendseq.ui.localization import tr, tr_message
from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event,
)
from freecad.bendseq.core.kinematics2d.fold_sequence import SequenceError


def staged_operations_mixin(QtCore, QtWidgets, activate_task_dialog, embed_task_dialog):
    class StagedOperations:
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
                self.status.setText(tr_message(exc))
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
                self.status.setText(tr_message(exc))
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

    return StagedOperations
