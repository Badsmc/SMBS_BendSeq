"""Save operator templates and apply catalog or archived sequences."""
from __future__ import annotations

from ..core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event
from ..core.kinematics2d.fold_sequence import PlaybackStatus
from ..core.kinematics2d.tooling_assembly import has_native_sections
from ..feature_flags import is_fast_search_enabled
from ..ui.localization import tr, tr_message


def sequence_catalog_mixin(QtWidgets):
    class SequenceCatalog:
        def _selected_operation_weights(self):
            from freecad.bendseq.core.kinematics2d.operation_cost import OperationWeights
            return OperationWeights(**self._operation_weights)

        def _save_operator_bend_template(self):
            """Explicitly record an operator-known full plan for later FAST."""
            if not is_fast_search_enabled():
                return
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
            self._automatic_loading = {}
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

    return SequenceCatalog
