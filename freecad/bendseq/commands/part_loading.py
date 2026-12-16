"""Load a prepared session or selected part."""
from __future__ import annotations

from freecad.bendseq.ui.localization import tr
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event, is_debug_log_enabled,
)


def part_loading_mixin(_warn, execute_load_part, resolve_selected_unfold, retire_part_tasks):
    class PartLoading:
        def _release_part_results(self):
            """Drop CAD evidence and preview caches before binding another part."""
            self._flat_render_cache = None
            self._latest_mesh_collision = None
            self._mesh_collision_hits = ()
            self._mesh_collision_identity = None
            self._mesh_collision_index = None
            self._collision_preview_tools = {}
            self._collision_display_active = False
            self.mesh_show_collision_btn.hide()
            self._machine_gauge_envelope_cache = None
            self._ergonomic_loading_cache_key = None
            self._ergonomic_loading_cache = {}
            self._ergonomic_loading_cache_status = "NO_PART"
            self._conditional_bends_status.clear()
            self._embedded_diagnostics_history = None
            self._auto_plan = None
            self._backgauge_preview_cache.clear()
            self._operation_overrides.clear()

        def load_part(self, selection=None, document=None, *, prepared_session=None):
            """Load selected SheetMetal object captured before viewer focus."""
            import FreeCAD as App
            import FreeCADGui as Gui

            doc = document if document is not None else getattr(App, "ActiveDocument", None)
            if selection is None:
                selection = Gui.Selection.getSelection() if hasattr(Gui, "Selection") else []

            # Early precondition check BEFORE touching timer, session, controls, or scene
            if is_debug_log_enabled():
                _desktop_debug_event(
                    "PART_LOAD_REQUEST",
                    document_name=getattr(doc, "Name", None),
                    document_path=getattr(doc, "FileName", None),
                    selection=[
                        {"name": getattr(item, "Name", None),
                         "label": getattr(item, "Label", None),
                         "type": getattr(item, "TypeId", None)}
                        for item in selection
                    ],
                )
            if prepared_session is None:
                outcome, new_session, msg = execute_load_part(self.session, doc, selection)
            else:
                outcome, new_session, msg = "loaded", prepared_session, tr("dxf_flat_pattern_calculated")
            _desktop_debug_event(
                "PART_LOAD_OUTCOME", outcome=outcome, message=msg,
            )
            if outcome == "warning":
                self.status.setText(msg)
                return
            if outcome != "loaded":
                self.status.setText(msg)
                self.check_result.setText(msg)
                return

            # Retire all part-specific pages, not just the FAST chooser.
            # Failed loads above leave the existing workspace untouched.
            retire_part_tasks(self)
            self._set_task_result("FAST", "idle", tr("search_has_not_run_for_this_part"))
            self._set_task_result("Mesh", "idle", tr("this_part_has_not_been_checked_yet"))
            self._finish_motion_trace("NEW_PART_LOADED")
            self._stop_timer()
            # 3D surface preview uses this session's FoldState directly;
            # never read or mutate the original source document again.
            self._machine_pose_fault = None
            self._last_3d_frame_at = -1.0
            self.tooling_setup.set_tool_assembly(None)
            self.tooling_setup.set_match_active_bend_length(True)
            self._close_tool_assembly_report()
            self._simulation_source = None
            if prepared_session is None:
                unfold = resolve_selected_unfold(doc, selection)
                self._simulation_source = (doc.Name, unfold)
            self._release_part_results()
            self.session = new_session
            self._preview_3d.clear_preview()
            self._coin_fold_mesh_key = None
            self._coin_fold_mesh_faces = ()
            if is_debug_log_enabled():
                _desktop_debug_event(
                    "PART_GEOMETRY_LOADED",
                    document_name=str(doc.Name),
                    document_path=str(getattr(doc, "FileName", "") or ""),
                    part_label=new_session.part_label,
                    fixed_panel=new_session.fixed_panel,
                    panel_vertices=new_session.panel_vertices_xy,
                    bends=[
                        {
                            "id": bend.bend_id,
                            "angle_deg": bend.angle_deg,
                            "fixed_panel": bend.fixed_panel,
                            "moving_panel": bend.moving_panel,
                            "axis_xyz": bend.axis_xyz,
                            "thickness_mm": bend.bend_zone.thickness_mm
                            if bend.bend_zone else None,
                            "inner_radius_mm": bend.bend_zone.inner_radius_mm
                            if bend.bend_zone else None,
                            "bend_allowance_mm": bend.bend_zone.bend_allowance_mm
                            if bend.bend_zone else None,
                        }
                        for bend in new_session.ordered_bends
                    ],
                )
            self._smbs_document_name = str(doc.Name)
            panel = getattr(self, "_native_task_panel", None)
            if panel is not None and panel.owns_active_dialog(Gui.Control):
                panel.bind_native_document(
                    Gui.Control.activeTaskDialog(), self._smbs_document_name
                )
            self._smbs_allow_auto_embed = False
            self._smbs_auto_embed_error = ""
            self._saved_full_sequences = []
            self._last_manual_sequence_report = None
            self._manual_3d_verdicts.clear()
            self._manual_retract_verdicts.clear()
            self._clear_manual_check_feedback()
            self._preview_only_planar_order = None
            self._partial_preview_limit = None
            self._selected_planar_gauge_order = ()
            self._selected_planar_gauge_positions = {}
            self._selected_planar_gauge_model_id = None
            self._manual_sequence_prefix = (
                list(new_session.bend_order)
                if getattr(new_session.unfold_data, "dxf_manual", False)
                else []
            )
            self._manual_orientation_order = ()
            self._manual_orientation_by_bend = {}
            self._manual_orientation_overrides.clear()
            self._manual_operation_orientation_overrides.clear()
            self._fast_advisory_orientation_keys.clear()
            self._project_clamp_config = None
            self._manual_preview_unverified = False
            self._manual_selection_enabled = False
            self._manual_preview_notice.hide()
            self._ensure_press_cycle_controller()
            self._sync_tooling_to_active_bend()
            self._populate_operations()
            self._configure_for_active_bend()
            self._set_playback_controls_enabled(True)
            self._update_tooling_status_label()
            from ..integration.fcstd_session_store import StaleGeometryError
            restore_message = ""
            try:
                restore_message = self._restore_embedded_smbs_json(doc)
            except StaleGeometryError as exc:
                from ..ui.localization import interface_language
                from PySide import QtWidgets
                _warn("Embedded SMBS state not restored: " + str(exc))
                ru = interface_language() == "ru"
                prompt = (
                    "Геометрия изменилась. Старый план не применён. Разрешить замену "
                    "старого плана новым при сохранении FCStd? При ответе «Нет» "
                    "старый план останется в файле, новый план не сохранится."
                    if ru else
                    "Geometry changed. The previous plan was not applied. Replace it "
                    "with the new plan when saving the FCStd? No keeps the old plan "
                    "and prevents saving the new one."
                )
                box = QtWidgets.QMessageBox
                allowed = box.question(self, "PressBrakeSim", prompt + "\n" + str(exc),
                                       box.Yes | box.No, box.No) == box.Yes
                self._smbs_allow_auto_embed = allowed
                self._smbs_auto_embed_error = "" if allowed else str(exc)
                restore_message = (("Новый план будет записан при сохранении FCStd."
                                    if ru else "Save the FCStd to store the new plan.")
                                   if allowed else tr("automatic_json_saving_is_unavailable", error=exc))
                _desktop_debug_event("FCSTD_STALE_PLAN", reason=str(exc), replace_on_save=allowed)
            except Exception as exc:
                # Changed geometry, wrong schema or damaged JSON must
                # never overwrite the successfully loaded live session.
                _warn("Embedded SMBS state not restored: " + str(exc))
                self._smbs_auto_embed_error = str(exc)
                restore_message = (tr("could_not_read_json", error=exc)
                                   + tr("automatic_json_saving_is_unavailable", error=exc))
                self._smbs_allow_auto_embed = False
            self._sync_manual_order_input()
            try:
                self._register_embedded_smbs_observer()
            except Exception as exc:
                _warn("SMBS save observer not registered: " + str(exc))
                restore_message += tr("automatic_json_saving_is_unavailable", error=exc)
            self.status.setText(
                msg + (" | " + restore_message if restore_message else "")
            )
            self.check_result.setText(msg)
            self._update_task_progress()
            # Refresh native FreeCAD command availability once a real
            # SheetMetal part is committed, not on mere selection.
            Gui.updateGui()
            self.draw()
            self._draw_flat_pattern(reset_camera=True)

    return PartLoading
