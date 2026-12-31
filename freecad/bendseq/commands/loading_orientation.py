"""Loading orientation and preview placement."""
from __future__ import annotations

from freecad.bendseq.ui.localization import tr
from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event,
)
from freecad.bendseq.core.kinematics2d.fold_sequence import PlaybackStatus
from freecad.bendseq.core.kinematics2d.staged_orientation import (
    expanded_operation_orientations, reverse_axis_for_operation,
)
from freecad.bendseq.core.kinematics2d.press_cycle import (
    CycleExecutionMode, CyclePhase, PressCycleError,
)
from freecad.bendseq.core.kinematics2d.machine_pose_contract import compute_machine_pose
from freecad.bendseq.core.kinematics2d.workpiece_pose_2d import WorkpiecePoseError


def _pin_current_pair(panel, operation_id, bend_id):
    """Snapshot the assigned tools before changing the auto plan identity."""
    from dataclasses import replace
    from math import dist

    if operation_id in panel._operation_overrides:
        return
    setup = panel._operation_tools().get(operation_id, panel.tooling_setup)
    if setup.punch is None or setup.die is None:
        from .operation_storage import UnavailablePair
        panel._operation_overrides[operation_id] = UnavailablePair(
            match_active_bend_length=setup.match_active_bend_length)
        return
    length = dist(*panel.session.fold_state.bends[bend_id].axis_xyz)
    panel._operation_overrides[operation_id] = replace(
        setup, active_bend_length_mm=setup.length_override_mm or length)


def loading_orientation_mixin(QtCore, QtWidgets, _LOADING_ORIENTATION_COLUMN, _warn):
    class LoadingOrientation:
        def _rear_frame_for_preview(self, index=None):
            """FAST flags are relative to the fixed-panel rear frame."""
            if self.session is None:
                return None
            controller = self.session.controller
            if index is None:
                index = controller.active_index
            step = controller.operation_steps[index]
            if step.operation_id in self._fast_advisory_orientation_keys:
                return self.session.panel_vertices_xy
            return None

        def _on_operation_orientation_changed(self, item, column):
            if column != _LOADING_ORIENTATION_COLUMN:
                return
            mode = vars(self).get("_folding_mode")
            if mode is not None:
                return mode.change_side(item, item.checkState(column) == QtCore.Qt.Checked)
            self._set_manual_loading_override(
                item, item.checkState(column) == QtCore.Qt.Checked
            )

        def _show_operation_orientation_menu(self, pos):
            if vars(self).get("_folding_mode") is not None:
                return
            if self.operations.columnAt(pos.x()) != _LOADING_ORIENTATION_COLUMN:
                return
            item = self.operations.itemAt(pos)
            if item is None or self.session is None:
                return
            bend_id = item.data(0, QtCore.Qt.UserRole)
            operation_id = item.data(0, int(QtCore.Qt.UserRole) + 1) or bend_id
            if self.session.controller.has_stages and operation_id != bend_id:
                explicitly_set = (
                    operation_id in self._manual_operation_orientation_overrides
                )
            else:
                explicitly_set = bend_id in self._manual_orientation_overrides
            if not explicitly_set:
                return
            menu = QtWidgets.QMenu(self.operations)
            automatic = menu.addAction(tr("choose_orientation_automatically"))
            set_action_icon(automatic, "btn_orientation_auto.svg")
            run_menu = getattr(menu, "exec", None) or menu.exec_
            if run_menu(self.operations.viewport().mapToGlobal(pos)) == automatic:
                self._set_manual_loading_override(item, None)

        def _set_manual_loading_override(self, item, reverse_axis):
            """Set 0°/180° independently for one operation, or restore auto."""
            if self.session is None:
                return
            bend_id = item.data(0, QtCore.Qt.UserRole)
            operation_id = item.data(0, int(QtCore.Qt.UserRole) + 1) or bend_id
            if bend_id not in self.session.bend_order:
                return
            if (self._task_progress_busy or self.timer.isActive()
                    or self.session.playback_status == PlaybackStatus.PLAYING):
                self._update_operations_visual_state()
                self.status.setText(
                    tr("stop_the_simulation_or_wait_for_the_check_to")
                )
                return
            from ..ui.operation_editor import remember
            remember(self)
            order = tuple(self.session.bend_order)
            if reverse_axis is not None:
                _pin_current_pair(self, operation_id, bend_id)
            # Clicking a checkbox makes this a deliberate user choice,
            # not a disposable orientation from the FAST shortlist.
            self._fast_advisory_orientation_keys.discard(operation_id)
            getattr(self, "_automatic_loading", {}).pop(operation_id, None)
            if self.session.controller.has_stages and operation_id != bend_id:
                # Partial and finish operations each have their own override.
                # A plain SINGLE step retains legacy bend-ID persistence.
                # B03.1 and B03.2 never write to the same dictionary key.
                if reverse_axis is None:
                    self._manual_operation_orientation_overrides.pop(
                        operation_id, None
                    )
                else:
                    self._manual_operation_orientation_overrides[
                        operation_id
                    ] = bool(reverse_axis)
            elif reverse_axis is None:
                self._manual_orientation_overrides.pop(bend_id, None)
            else:
                self._manual_orientation_overrides[bend_id] = bool(reverse_axis)

            self._machine_pose_fault = None
            self._manual_3d_verdicts.clear()
            self._manual_retract_verdicts.clear()
            self._conditional_bends_status.clear()
            self._last_manual_sequence_report = None
            self._backgauge_preview_cache.clear()
            prefix_size = len(self._manual_sequence_prefix)
            self._partial_preview_limit = (
                prefix_size if 0 < prefix_size < len(order) else None
            )
            self._clear_manual_check_feedback()
            self._manual_preview_notice.setText(
                tr("prebend_finish_stage_collisions_not_checked")
                if self.session.controller.has_stages else
                tr("manual_preview_collisions_unchecked")
            )
            self.physical_check_result.setText(
                tr("workpiece_orientation_has_changed_run_the_collision_check_again")
            )
            if self.session.controller.active_operation_id != operation_id:
                # Checkbox changes do not automatically select the row.
                self.operations.setCurrentItem(item, _LOADING_ORIENTATION_COLUMN)
                self._on_operation_selected(item)
            else:
                cycle = self._ensure_press_cycle_controller()
                if cycle is not None and cycle.phase == CyclePhase.TRANSFER:
                    cycle.select_operation(self.session.active_bend_index)
                self._update_operations_visual_state()
                self._update_tooling_status_label()
                self.draw()
            choices = self._effective_operation_orientation_map()
            selected_reverse = reverse_axis_for_operation(
                choices, bend_id, operation_id
            )
            _desktop_debug_event(
                "MANUAL_LOADING_180_CHANGED",
                bend_id=bend_id,
                operation_id=operation_id,
                operator_side="-s_LEFT",
                machine_rear_side="+s_RIGHT",
                reverse_axis=selected_reverse,
                manual_override=reverse_axis is not None,
                selected_order=list(order),
                orientation_by_bend=self._effective_loading_orientation_map(),
                orientation_by_operation=choices,
                physical_status="UNVERIFIED",
            )
            pose = "180°" if selected_reverse else "0°"
            source = tr("automatic_orientation") if reverse_axis is None else tr("manual")
            self.status.setText(
                tr("orientation_collisions_in_this_orientation_have_not_been_checked",
                   operation=operation_id, pose=pose, source=source)
            )

        def _manual_orientation_selection(self, bend_ids):
            """Select from the single map used by both previews and OCC."""
            choices = self._effective_loading_orientation_map()
            return {bid: bool(choices[bid]) for bid in bend_ids if bid in choices}

        def _effective_operation_orientation_map(self):
            """Physical defaults + stage-specific 180° values for Coin3D.

                Only staged operations use separate keys; plain ManualMode
                retains exactly the same single-per-bend orientation contract.
                """
            choices = self._effective_loading_orientation_map()
            if self.session is None or not self.session.controller.has_stages:
                return choices
            steps = self.session.controller.operation_steps
            overrides = {s.operation_id: value for s in steps
                         if s.bend_id not in self._manual_orientation_overrides
                         and (value := getattr(self, "_automatic_loading", {}).get(s.operation_id)) is not None}
            overrides.update(self._manual_operation_orientation_overrides)
            missing = [op.operation_id for op in steps if op.operation_id != op.bend_id
                       and op.operation_id not in overrides and op.bend_id not in self._manual_orientation_overrides]
            if missing:
                suggestions = self._default_loading_orientation_map(tuple(self.session.bend_order))
                overrides.update({key: suggestions[key] for key in missing if key in suggestions})
            return expanded_operation_orientations(choices, steps, overrides)

        def _effective_loading_orientation_map(self):
            """Use the same per-bend placement for Coin3D and validation."""
            if self.session is None:
                self._ergonomic_loading_status = "NO_PART"
                return {}
            order = tuple(self.session.bend_order)
            # Reuse explicit FAST/manual orientations without running
            # the expensive CAD ergonomic suggestion generator. An
            # already chosen machine pose is authoritative for previews;
            # recomputing its default needlessly opens native documents.
            known = dict(getattr(self, "_automatic_loading", {}))
            known.update(self._manual_orientation_overrides)
            if all(bend_id in known for bend_id in order):
                self._ergonomic_loading_status = (
                    "FAST_OR_MANUAL_ORIENTATION_UNVERIFIED"
                )
                return {bend_id: bool(known[bend_id]) for bend_id in order}
            if (self._manual_orientation_order == order
                    and set(self._manual_orientation_by_bend) == set(order)):
                self._ergonomic_loading_status = (
                    "MANUAL_180_OVERRIDE_UNVERIFIED"
                )
                choices = self._manual_orientation_by_bend
            else:
                choices = self._default_loading_orientation_map(order)
            return {
                bend_id: known.get(bend_id, reverse_axis)
                for bend_id, reverse_axis in choices.items() if bend_id in order
            }

        def _default_loading_orientation_map(self, order):
            """Prefer the shorter reach towards the rear gauge."""
            model = self.backgauge_model
            finger_count = len(self._backgauge_stations()) if (
                model is not None and model.automatic
            ) else 1 if model is None else 0
            controller = self.session.controller
            steps = controller.operation_steps if controller.has_stages else ()
            key = (id(self.session), id(self.session.fold_state), order, steps, finger_count,
                   model.fixed_spacing_mm if finger_count and model is not None else 0.0)
            if key == self._ergonomic_loading_cache_key:
                self._ergonomic_loading_status = self._ergonomic_loading_cache_status
                return self._ergonomic_loading_cache
            from freecad.bendseq.core.kinematics2d.loading_orientation_preview import (
                plan_preview_loading_orientations,
            )
            try:
                suggestions = plan_preview_loading_orientations(
                    self.session.fold_state,
                    self.session.panel_vertices_xy,
                    order,
                    deadband_mm=0.0, operations=steps,
                    centered_finger_count=finger_count,
                    panel_meshes=getattr(getattr(self.session, "unfold_data", None), "panel_meshes", None),
                    spacing_mm=model.fixed_spacing_mm if finger_count and model is not None else 0.0,
                )
                choices = {}
                for index, item in enumerate(suggestions):
                    choices.setdefault(item.bend_id, item.reverse_axis)
                    if steps:
                        choices[steps[index].operation_id] = item.reverse_axis
                unavailable = [
                    item.bend_id for item in suggestions
                    if item.status != "ERGONOMIC_ONLY_NOT_CAD_VALIDATED"
                ]
                self._ergonomic_loading_status = (
                    "AUTO_SHORT_REAR_UNVERIFIED"
                    if not unavailable else
                    "AUTO_SHORT_REAR_INCOMPLETE:" + ",".join(unavailable)
                )
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                _warn(
                    "Operator-side loading preview unavailable: "
                    + type(exc).__name__ + ":" + str(exc)
                )
                self._ergonomic_loading_status = (
                    "AUTO_SHORT_REAR_UNAVAILABLE:" + type(exc).__name__
                )
                choices = {}
            # Native placement can still evaluate canonical 0° and the
            # opposite pose when the ergonomic preference is unavailable.
            for bend_id in order:
                choices.setdefault(bend_id, False)
            self._ergonomic_loading_cache_key = key
            self._ergonomic_loading_cache = choices
            self._ergonomic_loading_cache_status = self._ergonomic_loading_status
            return choices

        def _current_preview_machine_placement(self):
            """Return common machine-space sheet pose for 2D and 3D views."""
            if self.session is None:
                raise WorkpiecePoseError("No part loaded")
            if self.session.active_bend_id not in self._effective_loading_orientation_map():
                raise WorkpiecePoseError(
                    "AUTO_SHORT_REAR_ORIENTATION_UNVERIFIED:"
                    + str(self.session.active_bend_id)
                )
            pc = self._ensure_press_cycle_controller()
            if (pc is not None
                    and self.execution_mode == CycleExecutionMode.FULL_CYCLE):
                return pc.current_workpiece_placement_3d()
            fs = self.session.fold_state
            bid = self.session.active_bend_id
            zone = fs.bends[bid].bend_zone
            if zone is None:
                raise WorkpiecePoseError(
                    "BEND_ONLY_MACHINE_POSE_REQUIRES_BEND_ZONE:" + bid
                )
            # Bend Only also uses the real coupled stroke. The previous
            # constant outer_radius placement rotated the sheet in place
            # while only the punch descended: visually impossible.
            if pc is None:
                raise WorkpiecePoseError(
                    "BEND_ONLY_REQUIRES_PRESS_CYCLE"
                )
            try:
                if getattr(self.session.unfold_data, "dxf_manual", False) and pc.coupled_kinematics is None:
                    sheet_support_z = zone.outer_radius_mm
                else:
                    sheet_support_z = pc.preview_workpiece_support_zm()
            except (PressCycleError, ValueError, TypeError) as exc:
                raise WorkpiecePoseError(
                    "BEND_ONLY_COUPLED_SHEET_PLACEMENT_FAILED:" + str(exc)
                ) from exc
            orientations = self._effective_operation_orientation_map()
            return compute_machine_pose(
                fs, bid,
                phase="BEND_ONLY",
                desired_midpoint_xm=getattr(getattr(pc, "tooling", None), "station_xm_mm", 0.),
                support_plane_zm=float(sheet_support_z),
                reverse_axis=bool(reverse_axis_for_operation(
                    orientations, bid, self.session.controller.active_operation_id
                )),
                rear_panel_vertices_xy=self._rear_frame_for_preview(),
            )

        def _update_loading_orientation_label(self):
            """Expose the actual machine direction, never CAD-certify a hint."""
            if self.session is None:
                self.loading_orientation_status.setText(
                    tr("operator_backgauge_no_part_loaded")
                )
                return
            choices = self._effective_operation_orientation_map()
            bend_id = str(self.session.active_bend_id)
            op_id = self.session.controller.active_operation_id
            reversed_pose = reverse_axis_for_operation(choices, bend_id, op_id)
            source = self._ergonomic_loading_status
            if (
                op_id in self._manual_operation_orientation_overrides
                or bend_id in self._manual_orientation_overrides
            ):
                evidence = tr("position_set_manually_93ea2627")
            elif source.startswith("SELECTED_2D"):
                evidence = tr("selected_from_2d_search_3d_not_checked")
            elif source == "AUTO_SHORT_REAR_UNVERIFIED":
                evidence = tr("short_side_toward_the_backgauge_contact_not_checked")
            else:
                evidence = source
            self.loading_orientation_status.setText(
                tr("operator_s_backgauge_s")
                .format(
                    op_id,
                    (tr("undetermined") if bend_id not in choices else
                     tr("rotate_180") if reversed_pose else tr("normally_0")),
                    evidence,
                )
            )

    return LoadingOrientation
