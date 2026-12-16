"""OCC evidence, physical feedback and collision inspection."""
from __future__ import annotations

import traceback
from freecad.bendseq.ui.localization import tr, tr_message
from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event,
)
from freecad.bendseq.core.kinematics2d.fold_sequence import PlaybackStatus, SequenceError
from freecad.bendseq.core.kinematics2d.press_cycle import CycleExecutionMode, PressCycleError


def occ_review_mixin(QtWidgets, _error):
    class OCCReview:
        def _prompt_end_zone_conditional_dialog(self, bend_id: str, ez_analysis) -> bool:
            """Confirm an END_ZONE_ONLY punch collision in the selected UI language.
                Return True when the operator accepts the warning, False on cancellation.
                """
            side_str = str(getattr(ez_analysis, "affected_side", "UNKNOWN"))
            vol_mm3 = float(getattr(ez_analysis, "total_overlap_volume_mm3", 0.0))
            ez_mm = float(getattr(ez_analysis, "end_zone_length_mm", self.tooling_setup.end_zone_length_mm))

            self._highlighted_end_zone_info = {
                "bend_id": str(bend_id),
                "affected_side": side_str,
                "overlap_volume_mm3": vol_mm3,
                "end_zone_length_mm": ez_mm,
            }
            self.draw()
            QtWidgets.QApplication.processEvents()

            custom_handler = getattr(self, "_end_zone_dialog_handler", None)
            if callable(custom_handler):
                return bool(custom_handler(bend_id, ez_analysis))

            msg_box = QtWidgets.QMessageBox(self)
            msg_box.setIcon(QtWidgets.QMessageBox.Warning)
            msg_box.setWindowTitle(tr("punch_end_zone_overlap_conditional"))
            msg_box.setText(
                tr("the_part_overlaps_the_punch_end_zone_a_punch")
            )
            msg_box.setInformativeText(
                tr("operation_bend_punch_side_intersection_volume_mm_punch_end").format(
                    bend_id, side_str, vol_mm3, ez_mm
                )
            )
            btn_continue = msg_box.addButton(
                tr("continue_with_warning"), QtWidgets.QMessageBox.AcceptRole
            )
            set_action_icon(btn_continue, "btn_continue_with_warning.svg")
            set_action_icon(msg_box.addButton(tr("cancel_555ad1c0"), QtWidgets.QMessageBox.RejectRole), "btn_dialog_cancel.svg")
            msg_box.exec()
            return msg_box.clickedButton() == btn_continue

        def _clear_manual_check_feedback(self):
            """Invalidate LIVE validation display; never present stale PASS."""
            if not hasattr(self, "manual_check_summary"):
                return
            self.manual_simulate_btn.setText(tr("simulate_without_checking"))
            set_action_icon(self.manual_simulate_btn, "btn_simulate_without_checking.svg")
            self.manual_check_summary.setText(
                tr("the_current_sequence_has_not_been_checked")
            )
            self.manual_check_details.clear()
            self.manual_check_details.hide()
            self._collision_inspection = None
            self._alternate_retract_inspection = None
            self._last_assisted_lift_inspection = None
            self._last_assisted_lift_report = None
            if self.press_cycle is not None:
                self.press_cycle.assisted_retract_preview_bends.clear()
            if hasattr(self, "manual_lift_preview_btn"):
                self.manual_lift_preview_btn.setEnabled(False)
            if hasattr(self, "manual_release_probe_btn"):
                self.manual_release_probe_btn.setEnabled(False)
            self._collision_display_active = False
            if hasattr(self, "manual_show_collision_btn"):
                self.manual_show_collision_btn.setEnabled(False)
                self.manual_show_collision_btn.hide()
            if hasattr(self, "manual_exact_occ_btn"):
                self.manual_exact_occ_btn.setEnabled(False)
                self.manual_exact_occ_btn.hide()
            if hasattr(self, "manual_lift_probe_btn"):
                self.manual_lift_probe_btn.setEnabled(False)
                self.manual_lift_probe_hint.setText(
                    tr("assisted_lift_is_experimental_first_identify_a_punch_collision")
                )

        def _show_manual_check_feedback(self, status, summary, steps=()):
            """Show native check result in Manual, including the failed bend."""
            if not hasattr(self, "manual_check_summary"):
                return
            self.manual_check_summary.setText(str(summary))
            lines = []
            for item in steps or ():
                bend_id = str(item.get("bend_id", "?"))
                index = item.get("step_number", "?")
                verdict = str(item.get("status", "UNVERIFIED"))
                phase_evidence = str(item.get("reason", ""))
                tool_pair = item.get("punch_die_pair")
                retract = item.get("retract") or {}
                blocker = item.get("first_blocker") or {}
                orientation = "180°" if item.get("reverse_axis") else "0°"
                try:
                    angle_text = "{:+.2f}".format(float(item.get("angle_deg", 0.0)))
                except (TypeError, ValueError):
                    angle_text = "?"
                lines.append(
                    tr("orientation_bend_angle").format(
                        index, bend_id, verdict, orientation, angle_text,
                    )
                )
                for trial in item.get("orientation_trials", ()):
                    location = " / ".join(
                        value for value in (trial.get("phase"), trial.get("tool"))
                        if value not in (None, "NONE", "UNKNOWN")
                    )
                    lines.append("  {}: {}{}".format(
                        "180°" if trial["reverse_axis"] else "0°",
                        trial["status"], f" ({location})" if location else "",
                    ))
                lengths = item.get("tool_length_info") or {}
                if item.get("tool_setup_reason"):
                    lines.append(tr("tooling") + item["tool_setup_reason"])
                if lengths.get("punch_effective_length_mm") is not None:
                    lines.append(
                        tr("punch_length_source_mm_occ_mm_mode").format(
                            lengths.get("punch_source_length_mm"),
                            lengths.get("punch_effective_length_mm"),
                            tr("virtual") if lengths.get(
                                "is_virtual_tool_geometry"
                            ) else tr("real"),
                        )
                    )
                if blocker and blocker.get("phase") not in (
                        None, "NONE", "UNKNOWN"):
                    from freecad.bendseq.core.kinematics2d.native_assisted_retract import (
                        classify_punch_intersection_span,
                    )
                    length_diagnosis = classify_punch_intersection_span(
                        blocker, lengths,
                        float(self.tooling_setup.end_zone_length_mm),
                    )
                    if length_diagnosis["status"] == "CENTRAL_PUNCH_INTERFERENCE":
                        lines.append(
                            tr("central_intersection_reducing_the_allowed_end_zones_will_not").format(
                                ", ".join(length_diagnosis["central_hits"])
                            )
                        )
                    elif length_diagnosis["status"] == "END_ZONE_ONLY_BBOX_UNVERIFIED":
                        lines.append(
                            tr("end_intersection_bbox_actual_tool_relief_not_checked")
                            .format(", ".join(
                                length_diagnosis["end_zone_hits"]
                            ))
                        )
                    tool_label = {
                        "PUNCH": tr("punch_44f13e39"),
                        "DIE": tr("die_f5194d67"),
                        "PUNCH_AND_DIE": tr("punch_and_die"),
                    }.get(blocker.get("tool"), tr("unknown_source"))
                    lines.append(
                        tr("problem_phase_z_mm_punch_mm_die_mm").format(
                            blocker.get("phase", "?"), tool_label,
                            blocker.get("ram_z_mm")
                            if blocker.get("ram_z_mm") is not None else "—",
                            float(
                                blocker.get("first_sample_punch_overlap_mm3")
                                if blocker.get("first_sample_punch_overlap_mm3")
                                is not None else
                                blocker.get("punch_overlap_mm3") or 0.0
                            ),
                            float(
                                blocker.get("first_sample_die_overlap_mm3")
                                if blocker.get("first_sample_die_overlap_mm3")
                                is not None else
                                blocker.get("die_overlap_mm3") or 0.0
                            ),
                        )
                    )
                    lines.append(
                        tr("max_penetration_at_checked_positions_punch_mm_die_mm").format(
                            float(blocker.get("punch_overlap_mm3") or 0),
                            float(blocker.get("die_overlap_mm3") or 0),
                        )
                    )
                    bbox_dict = blocker.get("intersection_bbox_xyz_mm") or {}
                    for kind, coords in bbox_dict.items():
                        if isinstance(coords, dict):
                            lines.append(
                                tr("region_machine_xyz_mm_x_y_z").format(
                                    kind.upper(),
                                    coords["xmin"], coords["xmax"],
                                    coords["ymin"], coords["ymax"],
                                    coords["zmin"], coords["zmax"],
                                )
                            )
                    bracket = blocker.get("sampled_onset_bracket") or {}
                    if bracket:
                        lines.append(
                            tr("collision_onset_sampled_without_a_blocking_collision_with_a").format(
                                bracket.get(
                                    "last_sampled_nonblocking_angle_deg"
                                ),
                                bracket.get(
                                    "first_sampled_blocking_angle_deg"
                                ),
                                bracket.get("refinement_samples", 0),
                            )
                        )
                    attribution = blocker.get("component_attribution") or {}
                    if attribution:
                        names = attribution.get(
                            "hits", attribution.get("positive_overlap_components", [])
                        )
                        if names:
                            lines.append(
                                tr("intersecting_components_native_occ") +
                                ", ".join(
                                    tr("mm_f506aa9e").format(
                                        hit.get("component_id", "?"),
                                        float(hit.get("overlap_volume_mm3", 0.0)),
                                    )
                                    for hit in names[:8]
                                )
                            )
                        else:
                            lines.append(
                                tr("specific_panel_not_confirmed") +
                                str(attribution.get("status", "UNVERIFIED"))
                            )
                    lines.append(
                        tr("code").format(
                            blocker.get("phase_status", "UNVERIFIED"),
                            str(blocker.get("reason", ""))[:250],
                        )
                    )
                elif phase_evidence:
                    # Do not show the first 650 bytes of timings from
                    # APPROACH; they obscure later BENDING/BOTTOM failure.
                    if phase_evidence.startswith("native_d634_rejected:"):
                        lines.append(
                            tr("d6_rejected_the_trajectory_stage_and_cause_unknown_details")
                        )
                    else:
                        lines.append("  " + phase_evidence[:240])
                if isinstance(tool_pair, dict):
                    lines.append(
                        tr("punch_die_positions").format(
                            tool_pair.get("status", "UNVERIFIED"),
                            tool_pair.get("checked_ram_positions", 0),
                            (" | " + str(tool_pair.get("reason", "")))
                            if tool_pair.get("status") != "SAMPLED_CLEAR" else "",
                        )
                    )
                    if tool_pair.get("status") == "COLLISION":
                        lines.append(
                            tr("punch_die_phases_z_mm_mm").format(
                                ", ".join(tool_pair.get("phases", ())),
                                tool_pair.get("ram_z_mm", "—"),
                                tool_pair.get("overlap_volume_mm3", "—"),
                            )
                        )
                lines.append(
                    tr("retract_start_z_mm_end_z_mm_samples").format(
                        retract.get("status", "NOT_EVALUATED"),
                        (retract.get("start_z_mm") if
                         retract.get("start_z_mm") is not None else "—"),
                        (retract.get("end_z_mm") if
                         retract.get("end_z_mm") is not None else "—"),
                        retract.get("sample_count", 0),
                        str(retract.get("reason", ""))[:180],
                    )
                )
            if not lines:
                lines = [
                    tr("no_bend_has_been_verified_check_the_selected_fcstd")
                ]
            self.manual_check_details.setPlainText("\n".join(lines))
            self.manual_check_details.show()

        def _show_first_collision_in_3d(self):
            """Visualize true OCC hit bounding box in the native machine frame.

                A *separate* isolated FoldState recreates the native D6
                collision pose. Do not project machine coordinates onto the
                unverified live placement: its reverse axis may differ.
                """
            if not self._collision_inspection:
                self.status.setText(tr("there_is_no_saved_3d_collision_to_display"))
                return
            if self.session.playback_status == PlaybackStatus.PLAYING:
                self.pause()
            self._stop_timer()
            if self._mesh_collision_index is not None:
                self._mesh_collision_index = None
                self._collision_display_active = False
            self._collision_display_active = not self._collision_display_active
            if hasattr(self, "manual_show_collision_btn"):
                self.manual_show_collision_btn.setText(
                    tr("return_to_standard_3d_view")
                    if self._collision_display_active else
                    tr("show_collision_in_3d")
                )
                set_action_icon(self.manual_show_collision_btn, "btn_return_standard_3d.svg" if self._collision_display_active else "btn_show_collision_3d.svg")
            if not self._open_coin_preview():
                return False
            self._trace_event(
                "MANUAL_COLLISION_3D_INSPECTION",
                bend_id=self._collision_inspection.get("bend_id"),
                blocker=self._collision_inspection.get("first_blocker"),
            )
            self.status.setText(
                tr("collision_location_shown_in_machine_xyz_the_overview_geometry")
                if self._collision_display_active else
                tr("returning_to_normal_3d_view_the_collision_remains_in")
            )

        def _current_native_tooling_identity(self):
            """Capture the exact current inputs for on-demand OCC replay."""
            return {
                "punch_id": getattr(
                    getattr(self.tooling_setup, "punch", None),
                    "tool_id", None,
                ),
                "punch_reversed": bool(getattr(self.tooling_setup.punch, "punch_reversed", False)),
                "die_id": getattr(
                    getattr(self.tooling_setup, "die", None),
                    "tool_id", None,
                ),
                "match_active_bend_length": bool(
                    self.tooling_setup.match_active_bend_length
                ),
                "punch_sections": tuple(
                    self.tooling_setup.punch_section_offsets_xm or ()
                ),
                "die_sections": tuple(
                    self.tooling_setup.die_section_offsets_xm or ()
                ),
                "punch_section_spans_xm": getattr(self.tooling_setup, "punch_section_spans_xm", ()),
                "die_section_spans_xm": getattr(self.tooling_setup, "die_section_spans_xm", ()),
                "end_zone_allow": bool(
                    self.tooling_setup.allow_end_zone_collision
                ),
                "end_zone_mm": float(
                    self.tooling_setup.end_zone_length_mm
                ),
                "initial_clearance_mm": float(
                    self.cycle_config.initial_clearance_mm
                ),
                "orientation_by_bend": tuple(sorted(
                    self._manual_orientation_selection(self.session.bend_order).items()
                )),
                "bend_order": self.session.bend_order,
                "session_identity": id(self.session),
            }

        def _matching_manual_occ_report(self, order):
            """Return only LIVE native evidence for the identical setup.

                Embedded historic FCStd reports are deliberately excluded:
                they are NOT a fresh runtime clearance certificate.
                """
            report = self._last_manual_sequence_report
            if not isinstance(report, dict) or self.session is None:
                return None
            physical = report.get("manual_3d_validation") or {}
            identity = report.get("native_tooling_identity")
            if not identity or tuple(physical.get("requested_bends", ())) != tuple(order):
                return None
            if identity != self._current_native_tooling_identity():
                return None
            return report

        def _native_collision_for_playback(self):
            """Return the first proven native blocker for current inputs."""
            if self.session is None:
                return None
            selected = tuple(self._manual_sequence_prefix) or self.session.bend_order
            report = self._matching_manual_occ_report(selected)
            if report is None or report.get("status") != "COLLISION":
                return None
            inspection = self._collision_inspection
            if not inspection or not inspection.get("first_blocker"):
                return None
            # The already-captured source identity is the safety boundary.
            if inspection.get("tooling_identity") != self._current_native_tooling_identity():
                return None
            pose = (inspection["first_blocker"].get("sampled_machine_pose")
                    or {})
            if (pose.get("bend_id") != inspection.get("bend_id")
                    or pose.get("phase") !=
                    inspection["first_blocker"].get("phase")):
                return None
            return inspection

        def _native_collision_identity_matches(self, inspection):
            """Refuse a stale native pose after any tooling/orientation edit."""
            if self.session is None or inspection is None:
                return False
            expected = inspection.get("tooling_identity") or {}
            current = self._current_native_tooling_identity()
            if not expected or current != expected:
                self.status.setText(
                    tr("tooling_changed_after_the_3d_check_check_the_current")
                )
                _desktop_debug_event(
                    "MANUAL_EXACT_OCC_INSPECTION_STALE_TOOLING",
                    bend_id=inspection.get("bend_id"),
                    expected=expected, current=current,
                )
                return False
            return True

        def _inspect_assisted_retract(self):
            """Probe primary or preserved alternative native RETRACT."""
            from freecad.bendseq.core.kinematics2d.native_assisted_retract import (
                select_assisted_retract_inspection,
            )
            inspection = select_assisted_retract_inspection(
                self._collision_inspection,
                self._alternate_retract_inspection,
            )
            if not self._native_collision_identity_matches(inspection):
                self.status.setText(
                    tr("tooling_or_position_changed_run_the_3d_check_again")
                )
                return False
            self._stop_timer()
            self.status.setText(tr("occ_checking_assisted_lift_of_the_part_and_punch"))
            QtWidgets.QApplication.processEvents()
            from freecad.bendseq.core.kinematics2d.native_assisted_retract import (
                inspect_punch_assisted_retract, compare_preview_lift_bounds,
            )
            report = inspect_punch_assisted_retract(
                self.session, self.tooling_setup, inspection["bend_id"],
                inspection["first_blocker"], inspection["retract"],
            )
            sampled_lift = report["status"] in (
                "SAMPLED_LIFT_CONDITIONAL_UNVERIFIED",
                "SAMPLED_LIFT_WITHOUT_PENETRATION_UNVERIFIED",
            )
            # A 180-degree alternative is NOT the operator's currently
            # selected orientation. The probe may inspect it but cannot
            # silently animate the original 0-degree Full Cycle as though
            # the native evidence matched.
            active_orientation = self._manual_orientation_selection(
                self.session.bend_order
            )
            orientation_matches = (
                not inspection.get("alternative_only", False)
                and bool(active_orientation.get(inspection["bend_id"], False))
                == bool(inspection.get("reverse_axis",
                    active_orientation.get(inspection["bend_id"], False)))
            )
            can_preview = sampled_lift and orientation_matches
            if sampled_lift:
                from freecad.bendseq.core.kinematics2d.coupled_kinematics_2d import (
                    CoupledAirBendingKinematics,
                )
                bend_id = inspection["bend_id"]
                bend = self.session.fold_state.bends[bend_id]
                coupled = CoupledAirBendingKinematics.from_tooling_and_fold_state(
                    self.tooling_setup, self.session.fold_state, bend_id,
                )
                alignment = compare_preview_lift_bounds(
                    report, coupled, bend.angle_deg,
                    self.cycle_config.initial_clearance_mm,
                )
                report["preview_alignment"] = alignment
                can_preview = can_preview and alignment["matched"]
            pc = self._ensure_press_cycle_controller()
            if pc is not None:
                pc.assisted_retract_preview_bends.discard(inspection["bend_id"])
                if can_preview:
                    pc.assisted_retract_preview_bends.add(inspection["bend_id"])
            self.manual_lift_preview_btn.setEnabled(
                can_preview and pc is not None
            )
            self._last_assisted_lift_report = (
                report if sampled_lift else None
            )
            self._last_assisted_lift_inspection = (
                inspection if sampled_lift else None
            )
            self.manual_release_probe_btn.setEnabled(sampled_lift)
            _desktop_debug_event(
                "MANUAL_ASSISTED_RETRACT_EXPERIMENT", result=report,
                historical_replay=bool(inspection.get("historical", False)),
                alternative_orientation=bool(
                    inspection.get("alternative_only", False)
                ),
                native_reverse_axis=bool(inspection.get(
                    "reverse_axis", False
                )),
                preview_enabled=can_preview,
            )
            self.status.setText(
                tr("lift_positions_checked_the_original_collision_remains_engagement_and").format(
                    report["status"], len(report["samples"]),
                    tr("coupled_motion_is_shown_in_the_full_simulation")
                    if can_preview else
                    tr("the_experimental_pose_is_separate_from_the_current_sequence")
                    if inspection.get("alternative_only", False)
                    else tr("coupled_motion_is_disabled")
                )
            )
            self.manual_lift_probe_hint.setText(
                tr("this_is_a_conditional_preview_of_assumed_engagement_not")
                .format(tr("lift_simulation_enabled") if can_preview
                        else tr("lift_simulation_disabled"),
                        tr("the_2d_and_occ_bottom_positions_do_not_match")
                        if report.get("preview_alignment", {}).get("matched") is False
                        else "")
            )
            self.manual_check_details.appendPlainText(
                tr("lift_experiment_positions").format(
                    inspection["bend_id"], report["status"],
                    len(report["samples"]), report["reason"]
                )
            )
            self.manual_check_details.show()
            return report

        def _inspect_assisted_release(self):
            """Explore sampled lateral exit without promoting Manual COLLISION."""
            inspection = self._last_assisted_lift_inspection
            lift = self._last_assisted_lift_report
            if not self._native_collision_identity_matches(inspection) or not lift:
                self._clear_manual_check_feedback()
                return False
            self._stop_timer()
            self.status.setText(tr("occ_checking_lateral_withdrawal_of_the_lifted_part"))
            QtWidgets.QApplication.processEvents()
            from freecad.bendseq.core.kinematics2d.native_assisted_retract import (
                inspect_lateral_release,
            )
            report = inspect_lateral_release(
                self.session, self.tooling_setup, inspection["bend_id"],
                inspection["first_blocker"], lift,
            )
            _desktop_debug_event(
                "MANUAL_ASSISTED_RELEASE_EXPERIMENT", result=report,
            )
            directions = report.get("candidate_directions_y") or []
            message = (
                tr("occ_exit_checked_y_directions_the_original_collision_remains")
                .format(report["status"], directions or tr("none"))
            )
            self.status.setText(message)
            self.manual_check_details.appendPlainText(
                "\n{} — {}\n{}".format(
                    inspection["bend_id"], message,
                    "; ".join(
                        tr("y_mm_positions").format(
                            p["direction_y"], p["status"], p["travel_mm"],
                            len(p["samples"]),
                        ) for p in report.get("paths", ())
                    ) or report.get("reason", ""),
                )
            )
            self.manual_check_details.show()
            return report

        def _play_assisted_retract_preview(self):
            """Replay the entire selected order with the sampled lift assumption."""
            inspection = self._collision_inspection
            if not self._native_collision_identity_matches(inspection):
                self._clear_manual_check_feedback()
                return
            pc = self._ensure_press_cycle_controller()
            bend_id = inspection["bend_id"]
            if pc is None or bend_id not in pc.assisted_retract_preview_bends:
                self.status.setText(tr("check_assisted_lift_with_occ_first"))
                return
            self._stop_timer()
            self._machine_pose_fault = None
            try:
                self.set_cycle_mode(CycleExecutionMode.FULL_CYCLE)
                pc.reset()
                self.session.active_bend_index = pc.sequence.active_index
                self._configure_for_active_bend()
                self._collision_display_active = False
                self.manual_show_collision_btn.setText(tr("show_collision_in_3d"))
                set_action_icon(self.manual_show_collision_btn, "btn_return_standard_3d.svg" if self._collision_display_active else "btn_show_collision_3d.svg")
                self.play_all()
            except (PressCycleError, SequenceError, ValueError) as exc:
                self.status.setText(tr("lift_simulation_unavailable") + tr_message(exc))
                return
            _desktop_debug_event(
                "MANUAL_ASSISTED_RETRACT_PREVIEW_STARTED",
                bend_id=bend_id, existing_verdict="COLLISION",
                physical_certification="UNVERIFIED",
            )
            self.status.setText(
                tr("simulation_assumed_coupled_lift_on_retract_original_collision_remains")
                .format(bend_id)
            )

        def _open_exact_collision_inspector(self):
            """Open a separate native FreeCAD scene with actual OCC solids."""
            inspection = self._collision_inspection
            if not self._native_collision_identity_matches(inspection):
                self.status.setText(
                    tr("there_is_no_current_native_3d_overlap_to_inspect")
                )
                return False
            self._stop_timer()
            self.status.setText(
                tr("building_the_exact_occ_scene_in_a_separate_document")
            )
            QtWidgets.QApplication.processEvents()
            try:
                from freecad.bendseq.core.kinematics2d.native_collision_inspector import (
                    open_exact_collision_document,
                )
                report = open_exact_collision_document(
                    self.session, self.tooling_setup,
                    inspection["bend_id"],
                    inspection["first_blocker"],
                    translate=tr,
                )
            except Exception as exc:
                message = "{}: {}".format(type(exc).__name__, exc)
                self.status.setText(
                    tr("could_not_reproduce_the_occ_intersection_geometry_tolerances_were", error=message)
                )
                _desktop_debug_event(
                    "MANUAL_EXACT_OCC_INSPECTION_FAILED",
                    bend_id=inspection.get("bend_id"), error=message,
                )
                _error(
                    "Native OCC collision inspector failed: "
                    + traceback.format_exc()
                )
                return False
            _desktop_debug_event(
                "MANUAL_EXACT_OCC_INSPECTION_OPENED",
                result=report,
            )
            self.status.setText(
                tr("document_opened_red_solids_show_actual_occ_intersections_the")
                .format(report["document_name"])
            )
            return True

        def _record_manual_precheck_failure(self, selected, reason):
            """Fail visibly and save the UNVERIFIED reason in FCStd as well."""
            message = "UNVERIFIED: " + str(reason)
            _desktop_debug_event(
                "MANUAL_PRECHECK_REJECTED",
                selected_order=list(selected), reason=str(reason),
                session=self._debug_session_context(),
            )
            self._last_manual_sequence_report = {
                "schema_version": "smbs.manual_2d_and_native_3d.v2",
                "status": "UNVERIFIED",
                "planar_status": "NOT_RUN",
                "physical_certification": "NOT_CHECKED",
                "manual_3d_validation": {
                    "status": "UNVERIFIED",
                    "reason": str(reason),
                    "requested_bends": list(selected),
                    "checked_bends": 0,
                    "steps": [],
                },
            }
            self._show_manual_check_feedback("UNVERIFIED", reason)
            self.physical_check_result.setText(message)
            try:
                note = self._persist_manual_check_to_fcstd()
            except Exception as exc:
                note = tr("not_saved_to_fcstd") + str(exc)
                _error(
                    "Manual validation precheck could not be embedded: "
                    + traceback.format_exc()
                )
            self.manual_check_summary.setText(message + "\n" + note)
            self.status.setText(message)

    return OCCReview
