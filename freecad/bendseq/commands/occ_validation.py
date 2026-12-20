"""Manual sequence validation and export checks."""
from __future__ import annotations

import traceback
from freecad.bendseq.ui.localization import tr
from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event,
)
from freecad.bendseq.core.kinematics2d.fold_sequence import PlaybackStatus
from freecad.bendseq.core.kinematics2d.tooling_assembly import has_native_sections


def occ_validation_mixin(QtCore, QtWidgets, _error):
    class OCCValidation:
        def _validate_export_manual_order(self, coarse_occ=False, *, show_preview=False):
            """Validate selected manual order: Stage A/B plus actual FCStd 3D.

                The backgauge stays visual-only. Simulation/slider retain
                their separate UNVERIFIED and nonblocking preview paths.
                """
            if self.session is None:
                self.status.setText(tr("load_a_part_first"))
                return
            if self.session.controller.has_stages:
                self.status.setText(
                    tr("occ_does_not_verify_staged_bends_the_result_is")
                )
                return
            if self._task_progress_busy or not self._apply_typed_manual_order():
                return
            prefix = tuple(self._manual_sequence_prefix)
            order = tuple(self.session.bend_order)
            if prefix and order[:len(prefix)] != prefix:
                self.status.setText(
                    tr("the_manual_order_changed_renumber_the_bend_lines")
                )
                return
            selected = prefix or order  # Move Up/Down is a valid full order.
            if not selected:
                self.status.setText(tr("no_bends_selected"))
                return
            if (self.timer.isActive()
                    or self.session.playback_status == PlaybackStatus.PLAYING):
                self.status.setText(
                    tr("stop_the_simulation_before_checking_the_manual_sequence")
                )
                return
            open_collision = False
            prepare_preview = False
            self._stop_timer()
            _desktop_debug_event(
                "MANUAL_VERIFY_REQUESTED",
                requested_bends=list(selected),
                all_bends=list(order),
                session=self._debug_session_context(),
            )
            # Qt event pumping keeps progress legible, but the operator
            # must not change tool identity, options or order mid-check.
            locked_controls = (
                self.manual_validate_3d_btn,
                self.manual_simulate_btn, self.manual_order_input,
                self.saved_sequences_btn,
                self.select_punch_combo, self.select_die_combo,
                self.tool_library_btn, self.move_up_btn,
                self.move_down_btn, self.restore_order_btn,
                self.manual_undo_btn, self.manual_clear_btn,
                self.operations, self.auto_orientation_checkbox,
            )
            old_control_states = tuple(
                (control, control.isEnabled())
                for control in locked_controls
            )
            for control, _enabled in old_control_states:
                control.setEnabled(False)
            self._set_task_busy(True)
            self._manual_3d_verdicts.clear()
            self._manual_retract_verdicts.clear()
            self._conditional_bends_status.clear()
            self._clear_manual_check_feedback()
            self._last_manual_sequence_report = None
            self.status.setText(
                tr("bends",
                    check=tr("quick_occ_check_5_angles") if coarse_occ
                    else tr("full_adaptive_3d_check"),
                    done=len(selected), total=len(order),
                )
            )
            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ExcludeUserInputEvents)
            try:
                from freecad.bendseq.core.kinematics2d.manual_sequence_replay import (
                    evaluate_manual_planar_order,
                )
                from freecad.bendseq.core.kinematics2d.manual_physical_validation import (
                    check_manual_3d_sequence,
                )
                from freecad.bendseq.core.kinematics2d.tooling_25d import ValidationStatus

                selected_punch = self.tooling_setup.punch
                selected_die = self.tooling_setup.die
                if (selected_punch is None or selected_die is None
                        or selected_punch.validation_status
                           != ValidationStatus.GEOMETRY_VERIFIED
                        or selected_die.validation_status
                           != ValidationStatus.GEOMETRY_VERIFIED):
                    self._record_manual_precheck_failure(
                        selected,
                        tr("select_a_valid_punch_and_die_with_verified_geometric"),
                    )
                    return

                self._sync_tooling_to_active_bend()
                if not self.tooling_setup.aligned:
                    self._record_manual_precheck_failure(
                        selected,
                        tr("the_selected_tooling_is_not_aligned_with_the_current"),
                    )
                    return
                match_length = bool(
                    self.tooling_setup.match_active_bend_length
                )
                allow_end_zone = bool(
                    self.tooling_setup.allow_end_zone_collision
                )
                end_zone_mm = float(
                    self.tooling_setup.end_zone_length_mm
                )
                has_sections = has_native_sections(self.tooling_setup)
                if has_sections and match_length:
                    self._record_manual_precheck_failure(
                        selected,
                        tr("virtual_length_is_incompatible_with_physical_tool_sections"),
                    )
                    return

                initial_orientation = self._manual_orientation_selection(selected)
                _desktop_debug_event(
                    "MANUAL_AUTO_ORIENTATION_SELECTED",
                    source=self._ergonomic_loading_status,
                    orientation_by_bend=initial_orientation,
                )

                def update_progress(label):
                    self.status.setText(label)
                    self.manual_check_summary.setText(label)
                    QtWidgets.QApplication.processEvents(
                        QtCore.QEventLoop.ExcludeUserInputEvents
                    )

                def on_progress(step_no, count, bend_id):
                    update_progress(
                        tr("3d_check_bend", step=step_no, total=count, bend=bend_id)
                    )

                def on_orientation_retry(bend_id, reverse_axis):
                    degrees = 180 if reverse_axis else 0
                    update_progress(
                        tr("checking_second_orientation", bend=bend_id, degrees=degrees)
                    )

                from freecad.bendseq.core.kinematics2d.motion_trajectory_3d import (
                    AdaptiveSamplingConfig,
                )

                physical = check_manual_3d_sequence(
                    self.session, self.tooling_setup, selected,
                    match_active_bend_length=match_length,
                    allow_end_zone_collision=allow_end_zone,
                    end_zone_length_mm=end_zone_mm,
                    config=AdaptiveSamplingConfig(
                        coarse_occ_screen=coarse_occ,
                        initial_clearance_mm=float(self.cycle_config.initial_clearance_mm),
                        max_phase_time_s=300.0,
                        max_evaluated_states_per_phase=64,
                    ),
                    progress_callback=on_progress,
                    reverse_axis_by_bend=initial_orientation,
                    auto_orientation=self.auto_orientation_checkbox.isChecked(),
                    locked_orientation_bends=self._manual_orientation_overrides.keys(),
                    orientation_retry_callback=on_orientation_retry,
                )
                reverse_selection = physical["reverse_axis_by_bend"]
                orientation_attempts = physical["orientation_attempts"]
                alternative_collision_reports = physical["alternative_orientation_blockers"]
                changed_orientation_bends = [
                    step["bend_id"] for step in physical["steps"]
                    if initial_orientation[step["bend_id"]] != step["reverse_axis"]
                ]
                physical["simulation_orientation_before_occ"] = initial_orientation
                physical["orientation_after_occ"] = dict(reverse_selection)
                physical["simulation_occ_orientation_mismatch_bends"] = (
                    changed_orientation_bends
                )
                if physical["steps"]:
                    current_orientation = self._effective_loading_orientation_map()
                    current_orientation.update(reverse_selection)
                    self._automatic_loading = {}
                    self._manual_orientation_order = tuple(self.session.bend_order)
                    self._manual_orientation_by_bend = current_orientation
                    self._ensure_press_cycle_controller()
                # 2D diagnostics must use the final same pose map as OCC.
                if coarse_occ or not physical["steps"]:
                    planar = {
                        "status": "NOT_RUN",
                        "steps": [], "first_blocker": None,
                    }
                else:
                    checked_order = selected[:physical["checked_bends"]]
                    try:
                        planar = evaluate_manual_planar_order(
                            self.session,
                            self.tooling_setup,
                            checked_order,
                            match_active_bend_length=match_length,
                            allow_retract_warning=self.retract_warning_checkbox.isChecked(),
                            weights=self._selected_operation_weights(),
                            backgauge_model=None,
                            reverse_axis_by_bend=reverse_selection,
                        )
                    except Exception as planar_exc:
                        # 2D diagnostics are advisory. Failure to build an
                        # approximated section must not prevent independent
                        # native 3D from checking the chosen tools.
                        planar = {
                            "schema_version": "smbs.manual_planar_replay.v1",
                            "status": "UNVERIFIED_2D",
                            "steps": [],
                            "first_blocker": {
                                "reason": "2d_exception:{}:{}".format(
                                    type(planar_exc).__name__, planar_exc,
                                ),
                            },
                            "plan_cost": None,
                        }
                    _desktop_debug_event(
                        "MANUAL_STAGE_AB_PLANAR_RESULT",
                        selected_order=list(checked_order),
                        entire_2d_report=planar,
                    )

                self._collision_inspection = None
                self._alternate_retract_inspection = None
                self._last_assisted_lift_inspection = None
                self._last_assisted_lift_report = None
                self._collision_display_active = False
                self.manual_lift_probe_btn.setEnabled(False)
                self.manual_lift_probe_hint.setText(
                    tr("checking_the_sequence_assisted_lift_becomes_available_if_a")
                )
                self.manual_show_collision_btn.setText(
                    tr("show_collision_in_3d")
                )
                set_action_icon(self.manual_show_collision_btn, "btn_return_standard_3d.svg" if self._collision_display_active else "btn_show_collision_3d.svg")
                native_tooling_identity = self._current_native_tooling_identity()
                for step in physical["steps"]:
                    if (self._collision_inspection is None
                            and step.get("status") == "COLLISION"
                            and (step.get("first_blocker") or {})
                                .get("sampled_machine_pose")):
                        self._collision_inspection = {
                            "bend_id": step["bend_id"],
                            "first_blocker": step["first_blocker"],
                            "retract": step.get("retract") or {},
                            "tooling_identity": native_tooling_identity,
                        }
                    self._manual_3d_verdicts[step["bend_id"]] = (
                        step["status"]
                    )
                    if step["status"] == "CONDITIONAL":
                        self._conditional_bends_status[step["bend_id"]] = tr("conditional_end_zone_allowance_physical_confirmation_of_tool_relief")
                    self._manual_retract_verdicts[step["bend_id"]] = (
                        (step.get("retract") or {}).get(
                            "status", "NOT_EVALUATED"
                        )
                    )
                # Keep a second OCC snapshot for a true 180-degree
                # RETRACT blocker. It is diagnostic only and never
                # replaces the current orientation or Manual COLLISION.
                for alt_step in alternative_collision_reports:
                    blocker = alt_step.get("first_blocker") or {}
                    if not blocker.get("sampled_machine_pose"):
                        continue
                    self._alternate_retract_inspection = {
                        "bend_id": alt_step["bend_id"],
                        "reverse_axis": alt_step["reverse_axis"],
                        "first_blocker": blocker,
                        "retract": alt_step.get("retract") or {},
                        "tooling_identity": native_tooling_identity,
                        "alternative_only": True,
                    }
                    _desktop_debug_event(
                        "MANUAL_ALTERNATIVE_COLLISION_RETAINED",
                        bend_id=alt_step["bend_id"],
                        reverse_axis=alt_step["reverse_axis"],
                        phase=blocker.get("phase"),
                        tool=blocker.get("tool"),
                    )
                if self._collision_inspection:
                    self.manual_show_collision_btn.setEnabled(True)
                    self.manual_show_collision_btn.show()
                    self.manual_exact_occ_btn.setEnabled(True)
                    self.manual_exact_occ_btn.show()
                    lift_hit = self._collision_inspection["first_blocker"]
                    from freecad.bendseq.core.kinematics2d.native_assisted_retract import (
                        select_assisted_retract_inspection,
                    )
                    lift_candidate = select_assisted_retract_inspection(
                        self._collision_inspection,
                        self._alternate_retract_inspection,
                    )
                    can_lift = lift_candidate is not None
                    is_alternate = bool(
                        lift_candidate and lift_candidate.get(
                            "alternative_only", False
                        )
                    )
                    self.manual_lift_probe_btn.setEnabled(can_lift)
                    self.manual_lift_probe_hint.setText(
                        (
                            tr("retract_blocked_by_the_punch_check_the_assumed_coupled")
                        ).format(
                            lift_candidate["bend_id"],
                            (tr("alternative_orientation").format(
                                180 if lift_candidate.get(
                                    "reverse_axis", False
                                ) else 0
                            ) if is_alternate else ""),
                        ) if can_lift else
                        tr("coupled_lift_check_is_available_when_the_workpiece_intersects")
                    )
                    _desktop_debug_event(
                        "MANUAL_ASSISTED_RETRACT_AVAILABILITY",
                        bend_id=self._collision_inspection["bend_id"],
                        phase=lift_hit.get("phase"), tool=lift_hit.get("tool"),
                        enabled=can_lift,
                    )
                else:
                    self.manual_show_collision_btn.setEnabled(False)
                    self.manual_show_collision_btn.hide()
                    self.manual_exact_occ_btn.setEnabled(False)
                    self.manual_exact_occ_btn.hide()
                    self.manual_lift_probe_btn.setEnabled(False)
                    self.manual_lift_probe_hint.setText(
                        tr("assisted_lift_no_confirmed_punch_collision_during_retract_yet")
                    )
                self._populate_operations()

                # Keep two independent geometric evidence streams and
                # explicitly record contradictions such as B03 at 180°:
                # 2D P09 interference while sampled native OCC is clear.
                from freecad.bendseq.core.kinematics2d.manual_sequence_replay import (
                    crosscheck_manual_planar_native_evidence,
                )
                crosscheck = (
                    [] if coarse_occ else
                    crosscheck_manual_planar_native_evidence(planar, physical)
                )
                physical["planar_native_discrepancies"] = crosscheck
                if crosscheck:
                    _desktop_debug_event(
                        "MANUAL_2D_NATIVE_EVIDENCE_DISAGREEMENT",
                        evidence=crosscheck,
                    )
                physical_status = physical["status"]
                disagreement = planar["status"] != "NOT_RUN" and (
                    planar.get("first_blocker") is not None
                    or planar.get("status") != "SAMPLED_2D_PREFIX_CLEAR_OR_TOUCH"
                )
                _desktop_debug_event(
                    "MANUAL_VERIFY_FINAL_RESULT",
                    verdict=physical_status,
                    entire_native_report=physical,
                    planar_status=planar.get("status"),
                    disagreement=disagreement,
                    discrepancies=crosscheck,
                )
                complete_steps = physical["checked_bends"]
                result = dict(planar)
                result["schema_version"] = "smbs.manual_2d_and_native_3d.v2"
                result["planar_status"] = planar["status"]
                result["manual_3d_validation"] = physical
                result["planar_native_discrepancies"] = crosscheck
                result["status"] = physical_status
                # Identical input identity is required before native
                # evidence may be shown during a later manual replay.
                result["native_tooling_identity"] = dict(
                    native_tooling_identity
                )
                result["physical_certification"] = "NOT_CONTINUOUSLY_CERTIFIED"
                result["tooling"] = {
                    "punch": selected_punch.name,
                    "punch_id": selected_punch.tool_id,
                    "die": selected_die.name,
                    "die_id": selected_die.tool_id,
                    "match_active_bend_length": match_length,
                    "allow_end_zone_collision_requested": allow_end_zone,
                    "end_zone_length_mm": end_zone_mm,
                    "end_zone_exemption_applied": any(
                        x.get("is_conditional", False)
                        for x in physical["steps"]
                    ),
                }
                result["model"] = {
                    "part_label": self.session.part_label,
                    "unfold_object": getattr(self.session.unfold_data, "unfold_object", ""),
                    "source_object": getattr(self.session.unfold_data, "source_object", ""),
                    "source_face": getattr(self.session.unfold_data, "source_face", ""),
                    "thickness_mm": getattr(self.session.unfold_data, "thickness_mm", None),
                    "fixed_panel": self.session.fixed_panel,
                }
                result["runtime"] = dict(self.runtime_git_info)
                result["bend_geometry"] = [
                    {
                        "bend_id": b.bend_id,
                        "angle_deg": float(b.angle_deg),
                        "fixed_panel": b.fixed_panel,
                        "moving_panel": b.moving_panel,
                        "axis_xy": [
                            [float(v) for v in pt]
                            for pt in next(
                                conn.axis_xy for conn
                                in self.session.panel_build.connections
                                if conn.bend_id == b.bend_id
                            )
                        ],
                    }
                    for b in self.session.ordered_bends
                ]
                self._last_manual_sequence_report = dict(result)
                if physical["steps"]:
                    self.manual_simulate_btn.setText(tr("simulate_result"))
                    set_action_icon(self.manual_simulate_btn, "btn_simulate_result.svg")
                reason = physical["reason"]
                last_step = physical["steps"][-1] if physical["steps"] else {}
                blocker = last_step.get("first_blocker") or {}
                last_bend = last_step.get("bend_id", "")
                tool_setup_issue = {
                    "INSUFFICIENT_PUNCH_COVERAGE": tr("punch_does_not_cover_the_bend_line"),
                    "INSUFFICIENT_DIE_COVERAGE": tr("die_does_not_cover_the_bend_line"),
                    "TOOL_ASSEMBLY_GAP": tr("gap_between_tool_segments_on_the_bend_line"),
                    "MISSING_TOOLING_EVIDENCE": tr("tool_dimensions_could_not_be_verified"),
                }.get(last_step.get("tool_setup_status"))
                if physical_status == "COLLISION":
                    pair = last_step.get("punch_die_pair") or {}
                    if pair.get("status") == "COLLISION":
                        message = tr("punch_collides_with_die", bend=last_bend)
                    else:
                        tool = {
                            "PUNCH": tr("punch_44f13e39"), "DIE": tr("die_f5194d67"),
                            "PUNCH_AND_DIE": tr("punch_and_die"),
                        }.get(blocker.get("tool"), tr("tooling_3285810a"))
                        phase = blocker.get("phase", "")
                        message = tr("workpiece_collision", bend=last_bend, tool=tool, phase=phase)
                elif physical_status == "SAMPLED_3D_CLEAR_NOT_CONTINUOUS":
                    message = tr("no_collisions_at_the_checked_3d_positions")
                elif physical_status == "CONDITIONAL":
                    message = tr("conditional_result_intersection_at_the_punch_end")
                elif reason == "coarse_OCC_samples_only_uninspected_intervals_and_tool_pair":
                    message = tr("quick_check_no_collisions_at_sampled_positions")
                elif reason == "selected_manual_prefix_only_remaining_bends_not_checked":
                    message = tr("no_blocking_collisions_in_the_selected_part_of_the")
                elif tool_setup_issue:
                    message = tr("message", bend=last_bend, issue=tool_setup_issue)
                elif last_bend:
                    message = tr("3d_check_incomplete", bend=last_bend)
                else:
                    message = tr("3d_check_unavailable_check_the_tooling_files")

                summary_lines = [
                    tr("bends_processed", message=message, complete=complete_steps, total=len(order)),
                ]
                if changed_orientation_bends:
                    summary_lines.append(tr("orientation_changed_by_180_for", bends=", ".join(changed_orientation_bends)))
                both_blocked = [
                    item["bend_id"] for item in orientation_attempts
                    if item["result"] == "BOTH_ORIENTATIONS_COLLIDE"
                ]
                if both_blocked:
                    summary_lines.append(tr("collision_in_both_orientations_b94aca3c", bends=", ".join(both_blocked)))
                if crosscheck:
                    summary_lines.append(
                        tr("2d_and_3d_results_disagree", bends=", ".join(item["bend_id"] for item in crosscheck))
                    )
                elif disagreement:
                    summary_lines.append(tr("2d_diagnostics_are_incomplete"))
                summary_lines.append(
                    tr("the_3d_check_samples_positions_with_the_punch_and")
                )
                summary = "\n".join(summary_lines)
                self.physical_check_result.setText(summary)
                self.status.setText(summary)
                self._trace_event(
                    "MANUAL_3D_CHECK_COMPLETED",
                    status=physical_status,
                    mode=physical["validation_mode"],
                    checked_bends=complete_steps,
                    selected_bends=list(selected),
                    punch_id=selected_punch.tool_id,
                    die_id=selected_die.tool_id,
                    virtual_length=match_length,
                    end_zone_conditional=allow_end_zone,
                )
                self._show_manual_check_feedback(
                    physical_status, summary, physical["steps"],
                )
                try:
                    saved_note = self._persist_manual_check_to_fcstd()
                except Exception as storage_exc:
                    saved_note = (
                        tr("not_saved_to_fcstd") + str(storage_exc)
                    )
                    _error(
                        "Manual 3D report could not be embedded: "
                        + traceback.format_exc()
                    )
                self.manual_check_summary.setText(
                    "{}\n{}".format(summary, saved_note)
                )
                self.status.setText(summary)
                open_collision = (physical_status == "COLLISION"
                                  and self._collision_inspection is not None)
                prepare_preview = show_preview and bool(physical["steps"])
            except Exception as exc:
                _error(
                    "Manual 3D tooling validation exception: "
                    + traceback.format_exc()
                )
                self._record_manual_precheck_failure(
                    selected,
                    tr("manual_sequence_check_failed", error=exc),
                )
            finally:
                self._set_task_busy(False)
                for control, enabled in old_control_states:
                    control.setEnabled(enabled)

            if prepare_preview:
                self.simulate_manual_order_unverified(autoplay=False, show_controls=False)
            if open_collision:
                # Show the exact sampled native pose in the integrated 3D
                # viewer first. The separate FreeCAD OCC document remains
                # available explicitly from its inspection button.
                self._show_first_collision_in_3d()

    return OCCValidation
