"""Coin3D preview updates and machine-space placement."""
from __future__ import annotations

from .machine_backend import backend
import math
import time
import traceback
from dataclasses import replace
from freecad.bendseq.ui.localization import evidence_label, tr, tr_message
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event, is_debug_log_enabled,
)
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState
from freecad.bendseq.core.kinematics2d.preview_mesh_3d import (
    build_sheet_preview_faces, IDENTITY_PLACEMENT, PreviewMeshError,
)
from freecad.bendseq.core.kinematics2d.workpiece_placement_3d import PlacementTransform3D
from freecad.bendseq.core.kinematics2d.machine_pose_contract import compute_machine_pose
from freecad.bendseq.core.kinematics2d.workpiece_pose_2d import WorkpiecePose2D


def _preview_segments(*, moving, collision_review, tooling_proposal):
    """Keep the mesh's nominal resolution whenever evidence is inspected."""
    return 4 if moving and not (collision_review or tooling_proposal) else 12


def coin_preview_mixin(_warn):
    class CoinPreview:
        def _on_view_changed(self, index):
            selected = self._viewer_tabs.widget(index)
            if selected is self._preview_3d:
                self.draw()
            elif selected is self._flat_view:
                self._draw_flat_pattern()

        def _open_coin_preview(self):
            if not self._preview_3d._native:
                self._viewer_tabs.setCurrentWidget(self._preview_3d)
            rendered = self._update_3d_preview(force=True)
            if rendered and self.session is not None:
                self._preview_3d.show_view()
            return rendered

        def _refresh_camera_detail(self):
            if self._playback_alive() and self.session is not None and not self.timer.isActive():
                self._update_3d_preview(force=True)

        def _update_3d_preview(self, force=False):
            """Send the shared FoldState, tooling and OCC pose to Coin3D."""
            # Restoring a plan updates many controls. Their draw callbacks
            # must not create an animation document during activation.
            if getattr(self, "_activating_part", False):
                return False
            if not self._playback_alive():
                return False
            if self.session is not None and getattr(self,"_machine_mode","cnc") is None:
                return False
            mode=backend(self).mode
            if mode is not None:return mode.render(force=force)
            viewer = self._preview_3d
            if self.session is None:
                viewer.clear_preview()
                self._coin_frame_status.setText(tr("load_a_sheetmetal_unfold"))
                return True
            if not viewer._available:
                message = tr("coin3d_unavailable_check_pivy_coin_in_freecad_python")
                if self.timer.isActive():
                    self.pause()
                self._coin_frame_status.setText(message)
                self.status.setText(message)
                return False
            if (not force and not viewer._native
                    and self._viewer_tabs.currentWidget() is not viewer):
                return True

            now = time.perf_counter()
            bend_id = self.session.active_bend_id
            if (not force and self.timer.isActive()
                    and not self._collision_display_active
                    and bend_id == self._last_3d_rendered_bend
                    and now - self._last_3d_frame_at < 0.015):
                return True
            proposal = self._tooling_sections_preview
            report = getattr(self, "_task_dialogs", {}).get("tool_assembly")
            show_proposal = (
                proposal is not None and proposal[0] == bend_id and report is not None
                and self._task_stack.currentWidget() is report._smbs_task_page
                and not self.timer.isActive()
            )
            mesh_hit = None
            mesh_group = ()
            if (self._collision_display_active and not show_proposal
                    and self._mesh_collision_index is not None):
                if getattr(self, "_current_mesh_evidence", lambda **kw: self._mesh_collision_identity == self._mesh_preview_identity())(throttle=True):
                    from freecad.bendseq.core.kinematics2d.collision_groups import representative_hit
                    groups = self._mesh_view_groups()
                    if 0 <= self._mesh_collision_index < len(groups):
                        mesh_group = groups[self._mesh_collision_index]
                        mesh_hit = representative_hit(mesh_group)
                    else:
                        self._mesh_collision_index = None
                        self._collision_display_active = False
                else:
                    self._mesh_collision_index = None
                    self._collision_display_active = False
                    self._invalidate_mesh_evidence()
            inspection = (self._collision_inspection
                          if self._collision_display_active and not show_proposal and mesh_hit is None
                          else None)
            try:
                viewer.attach_document(self._smbs_document_name)
                # The implicit clamp count needs the CAD ram width before the first pose.
                machine = getattr(viewer, "_machine", None)
                if machine is not None and machine.frame_key is None:
                    machine.update_frame(self.tool_library.library_root, self.tooling_setup,
                                         self.tooling_setup.ram_z_mm, self.machine_preview_checkbox.isChecked())
                highlighted = ()
                bounds = []
                inspected_length = None
                current_verdict = None
                if mesh_hit:
                    pose = mesh_hit["sampled_machine_pose"]
                    bend_id = mesh_hit["bend"]
                    ram_z = mesh_hit["ram_z_mm"]
                    fold_state = FoldState(self.session.fold_state.graph, self.session.fold_state.fixed_panel)
                    for previous, angle in pose["angles_deg"].items():
                        fold_state.set_angle(previous, angle)
                    placement = PlacementTransform3D(
                        rotation=tuple(tuple(row) for row in pose["rotation"]),
                        translation=tuple(pose["translation"]),
                    )
                    inspected_length = math.dist(*fold_state.bends[bend_id].axis_xyz)
                    from freecad.bendseq.core.kinematics2d.collision_groups import projected_zones, component_colors
                    zones = projected_zones(self.session.fold_state.graph,self.session.fold_state.fixed_panel,
                                            mesh_group,mesh_hit,grouped=self._mesh_grouped)
                    bounds = [zone for zone in zones if zone["corners_xyz"]]
                    highlighted = component_colors(zones,all_components=not self._mesh_grouped)
                    confirmed = sum(not h.get("conditional") for h in mesh_group)
                    message = (f"{tr('collision_check')} {self._mesh_collision_index+1}/{len(self._mesh_view_groups())} · "
                               + tr("mesh_group_summary",operation=mesh_hit["operation"],confirmed=confirmed,
                                    conditional=len(mesh_group)-confirmed))
                    if self._mesh_grouped:
                        message += " · " + tr("mesh_group_reference",phase=mesh_hit["phase"],
                                               angle=round(float(mesh_hit["angle_deg"]),2))
                    else:
                        message += f" · {mesh_hit['phase']} · {mesh_hit['tool']}" + tr(
                            "mm_4c0af55e",component=mesh_hit["component"],volume=mesh_hit["occ_overlap_volume_mm3"])
                    if any(zone["component_only"] for zone in zones):
                        message += " · " + tr("mesh_component_only")
                elif inspection:
                    from freecad.bendseq.core.kinematics2d.native_collision_attribution import collision_preview_boxes
                    from freecad.bendseq.core.kinematics2d.workpiece_placement_validation_3d import (
                        compare_native_placement_matrices,
                    )
                    blocker = inspection["first_blocker"]
                    actual = blocker["sampled_machine_pose"]
                    bend_id = inspection["bend_id"]
                    if actual.get("bend_id") != bend_id:
                        raise PreviewMeshError("missing_native_machine_frame_for_collision")
                    ram_z = float(actual["ram_z_mm"])
                    fold_state = FoldState(self.session.fold_state.graph, self.session.fold_state.fixed_panel)
                    for previous, angle in actual["completed_angles"].items():
                        fold_state.set_angle(previous, float(angle))
                    fold_state.set_angle(bend_id, float(actual["signed_angle_deg"]))
                    expected = compute_machine_pose(
                        fold_state, bend_id,
                        phase="NATIVE_SAMPLE",
                        support_plane_zm=float(actual["support_plane_zm"]),
                        reverse_axis=bool(self._effective_loading_orientation_map()[bend_id]),
                        # The native recorded pose was computed without
                        # the ergonomic rear-frame override; compare
                        # against the same authoritative frame here.
                    )
                    comparison = compare_native_placement_matrices(expected, actual)
                    _desktop_debug_event(
                        "MANUAL_NATIVE_PREVIEW_POSE_COMPARISON",
                        bend_id=bend_id, phase=actual["phase"], evidence=comparison,
                    )
                    if comparison["status"] != "MATCH":
                        raise PreviewMeshError("NATIVE_PREVIEW_POSE_MISMATCH:" + str(comparison))
                    placement = PlacementTransform3D(
                        rotation=tuple(tuple(row) for row in actual["rotation"]),
                        translation=tuple(actual["translation"]),
                    )
                    inspected_length = math.dist(*fold_state.bends[bend_id].axis_xyz)
                    attribution = blocker.get("component_attribution") or {}
                    highlighted = tuple(
                        hit["component_id"].split(":", 1)[1]
                        for hit in attribution.get("hits", ())
                        if hit.get("component_id", "").startswith("panel:")
                    )
                    bounds = [entry["bbox"] for entry in collision_preview_boxes(blocker)]
                    message = tr("z_mm_occ_collision", bend=bend_id, phase=actual['phase'], z=ram_z)
                else:
                    fold_state = self.session.fold_state
                    placement = self._current_preview_machine_placement()
                    ram_z = float(self.press_cycle.ram_z_mm)
                    current_verdict = self._manual_3d_verdicts.get(bend_id)
                    message = (
                        "OCC: " + evidence_label(current_verdict) + tr("sampled_check") if current_verdict
                        else tr("simulation_without_a_verified_occ_result")
                    )

                # Only the visual bend strips change tessellation. Exact
                # panel caps (including holes), machine tools, collision
                # inspection and PDF/OCC calculations retain full geometry.
                moving = (self.timer.isActive() or
                          getattr(viewer, "camera_motion_active", lambda: False)())
                segments = _preview_segments(
                    moving=moving,
                    collision_review=bool(self._collision_display_active or inspection or mesh_hit),
                    tooling_proposal=show_proposal,
                )
                reduced_detail = segments != 12
                if hasattr(viewer, "set_detail_refresh"):
                    viewer.set_detail_refresh(self._refresh_camera_detail)
                fold_signature = (id(self.session), bend_id, tuple(fold_state.angles.items()), segments)
                reused_fold_mesh = fold_signature == self._coin_fold_mesh_key
                if not reused_fold_mesh:
                    self._coin_fold_mesh_faces = build_sheet_preview_faces(
                        fold_state, self.session.panel_vertices_xy, bend_id,
                        WorkpiecePose2D(), segments=segments, machine_placement=IDENTITY_PLACEMENT,
                        panel_meshes=getattr(self.session.unfold_data, "panel_meshes", None),
                    )
                    self._coin_fold_mesh_key = fold_signature
                faces = self._coin_fold_mesh_faces
                viewer.set_sheet_faces(faces, placement=placement, highlighted=highlighted,
                                       transparency=self._mesh_sheet_transparency/100 if mesh_hit else 0.0)
                op = mesh_hit["operation"] if mesh_hit else self.session.controller.active_operation_id
                selected = None if inspection or show_proposal else self._station_tools().get(op)
                if mesh_hit and op in self._collision_preview_tools:
                    selected = self._collision_preview_tools[op]
                    message = tr("auto_tooling") + " · " + tr("rejected") + " · " + message
                tooling = selected or self.tooling_setup
                tool_length = (tooling.length_override_mm or inspected_length
                               or math.dist(*fold_state.bends[bend_id].axis_xyz))
                if selected and selected.die is None:
                    message = tr("auto_tooling_failed") + " " + op
                elif selected:
                    message += f" · {selected.punch.name} / {selected.die.name}"
                if getattr(tooling, "station_unsupported", False):
                    message += " · ⚠ " + (tr("single_clamp_preview", count=tooling.preview_clamp_minimum)
                if getattr(tooling, "preview_clamp_minimum", 0) else tr("no_punch_supported_by_the_specified_clamps"))
                controller = self.session.controller
                gauge_index = controller.active_index
                if mesh_hit or inspection:
                    gauge_index = next((i for i, step in enumerate(controller.operation_steps)
                                        if (step.operation_id == op if mesh_hit else step.bend_id == bend_id)), -1)
                stations, contact, gauge_note = self._coin_backgauge_positions(
                    gauge_index, at_collision=bool(inspection or mesh_hit),
                    tooling=tooling,
                )
                messages = viewer.update_machine(
                    self.tool_library.library_root, tooling, ram_z,
                    frame_visible=self.machine_preview_checkbox.isChecked(),
                    gauge_stations=stations, gauge_contact=contact,
                    project_clamp_config=self._project_clamp_config,
                )
                section_preview = proposal[1] if show_proposal else None
                if show_proposal:
                    message = tr("segment_layout_preview", bend=bend_id)
                    if not tooling.visible:
                        tooling = replace(tooling, visible=True)
                virtual_spans = None
                parts = None
                if (section_preview is None and not inspection
                        and tooling.match_active_bend_length and tooling.visible):
                    from ..core.kinematics2d.virtual_segments import layout, preview_spans
                    length = tool_length
                    die_length = getattr(tooling, "die_length_override_mm", None) or length
                    parts = tooling.virtual_segments
                    if not parts:
                        cache_key = (id(tooling.punch), id(tooling.die), length, die_length,
                                     getattr(viewer._machine, "clamp_config_key", None))
                        if getattr(self, "_virtual_stock_key", None) != cache_key:
                            try:
                                self._virtual_stock = (layout(tooling.punch, length, punch=True, clamps=self._virtual_clamps()),
                                                       layout(tooling.die, die_length, punch=False))
                            except (OSError, ValueError, TypeError) as exc:
                                _warn(str(exc))
                                self._virtual_stock = ((), ())
                            self._virtual_stock_key = cache_key
                        parts = self._virtual_stock
                    virtual_spans = {kind: preview_spans(rows, die_length if kind == "die" else length, getattr(tooling, "station_xm_mm", 0.))
                                       for kind, rows in zip(("punch", "die"), parts)
                                       if len(rows) > 1} or None
                    if any(parts):
                        from .auto_tooling import segment_summary
                        message += " · " + segment_summary(replace(
                            tooling, virtual_segments=parts, active_bend_length_mm=length))
                if selected is not None and not tooling.match_active_bend_length:
                    from .auto_tooling import segment_summary
                    summary = segment_summary(tooling)
                    if summary:
                        message += " · " + summary
                if (section_preview is None and not inspection and not mesh_hit and not selected
                        and not tooling.match_active_bend_length):
                    from freecad.bendseq.ui.tool_segment_display import suggested_sections
                    section_preview = suggested_sections(self, math.dist(*fold_state.bends[bend_id].axis_xyz))
                    if section_preview:
                        message += " · " + tr("suggested_segment_layout_visual_only")
                marks = None
                if not show_proposal and tooling.visible and tooling.punch is not None:
                    from ..ui.tool_segment_display import punch_marks, mark_label
                    mark_key = (id(tooling.punch), tooling.punch_section_spans_xm, parts, bend_id, tool_length,
                                tooling.match_active_bend_length)
                    if getattr(self, "_mark_key", None) != mark_key:
                        self._marks = punch_marks(tooling, tool_length,
                                                  parts[0] if parts else None)
                        self._mark_label = mark_label(self._marks, tr, tooling) if self._marks else ""
                        self._mark_key = mark_key
                    marks = self._marks
                    if marks:
                        message += " · " + self._mark_label
                viewer.update_tools(
                    tooling, ram_z, active_bend_length_mm=tool_length,
                    section_preview=section_preview, virtual_spans=virtual_spans, marks=marks,
                    transparency=(self._mesh_tool_transparency/100 if mesh_hit else
                                  getattr(self,"_preview_tool_alpha",0)/100),
                )
                viewer.set_collision_boxes(bounds)
                if reduced_detail:
                    message += " · " + tr("reduced_preview_detail_display_only")
                status = " · ".join(filter(None, (message, *messages, gauge_note, self._flange_die_warning(bend_id, tooling))))
                if self._coin_frame_status.text() != status:
                    self._coin_frame_status.setText(status)
                previous = self._last_3d_frame_at
                self._last_3d_frame_at = now
                self._last_3d_rendered_bend = bend_id
                self._coin_last_error = None
                if not self._playback_alive():
                    return False
                debug = is_debug_log_enabled()
                if debug and moving:
                    self._profile_render_frame((time.perf_counter() - now) * 1000, len(faces),
                                               detail="moving" if reduced_detail else "full")
                if debug and not inspection and not mesh_hit and not show_proposal:
                    self._trace_drawn_frame(placement, ram_z, stations, contact)
                if debug and self.timer.isActive() and now - self._last_3d_debug_at >= 0.5:
                    self._last_3d_debug_at = now
                    _desktop_debug_event(
                        "COIN3D_FRAME", bend_id=bend_id, face_count=len(faces),
                        fold_mesh_reused=reused_fold_mesh, preview_segments=segments,
                        frame_interval_ms=round((now - previous) * 1000, 2),
                        render_ms=round((time.perf_counter() - now) * 1000, 2),
                        renderer="FreeCAD Coin3D" if viewer._native else "Coin3D/Quarter",
                    )
                return True
            except (ValueError, KeyError, RuntimeError, TypeError, AttributeError, IndexError) as exc:
                if not self._playback_alive():
                    _desktop_debug_event("COIN3D_LIFETIME_ERROR", bend_id=bend_id,
                                         error=str(exc), traceback=traceback.format_exc(),
                                         qt_state=self._qt_debug_state())
                    return False
                message = "Coin3D: " + tr_message(exc)
                if message != self._coin_last_error:
                    _desktop_debug_event(
                        "COIN3D_PREVIEW_ERROR", bend_id=bend_id, message=message,
                        traceback=traceback.format_exc(),
                    )
                    self._coin_last_error = message
                if self.timer.isActive():
                    self._halt_unsupported_machine_pose(message)
                self._coin_frame_status.setText(message)
                self.status.setText(message)
                return False

    return CoinPreview
