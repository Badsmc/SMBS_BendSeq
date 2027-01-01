"""Load a prepared session or selected part."""
from __future__ import annotations

from .machine_backend import backend
from freecad.bendseq.ui.localization import tr
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event, is_debug_log_enabled,
)


def part_loading_mixin(_warn, execute_load_part, resolve_selected_unfold, retire_part_tasks):
    class PartLoading:
        def _release_part_results(self):
            """Drop CAD evidence and preview caches before binding another part."""
            if getattr(self, "_program_window", None) is not None:
                self._program_window.close()
            assets = getattr(self, "_portable_assets", None)
            if assets is not None:
                assets.close()
            self._portable_assets = None
            self._embed_portable_tools = False
            self._compiled_bcode = self._bcode_seen = self._timeline_digest = None
            self._bcode_profile_bindings = (None, {}, None)
            self._sequence_backup = None
            self._press_reviews = self._checked_rows = (None,{})
            self._path_results = {}
            self._review_history = {}
            self._operation_checks = {}
            self._check_gauge = None
            self._flat_render_cache = None
            self._operator_dimensions_cache = None
            self._latest_mesh_collision = None
            self._mesh_collision_hits = ()
            self._mesh_collision_identity = None
            self._mesh_collision_content_identity = None
            self._mesh_collision_index = None
            self._collision_preview_tools = {}
            self._collision_display_active = False
            getattr(self, "_sync_collision_view_button", self.mesh_show_collision_btn.hide)()
            self._machine_gauge_envelope_cache = None
            self._gauge_projection_cache = None
            self._ergonomic_loading_cache_key = None
            self._ergonomic_loading_cache = {}
            self._ergonomic_loading_cache_status = "NO_PART"
            self._conditional_bends_status.clear()
            self._embedded_diagnostics_history = None
            self._auto_plan = None
            self._automatic_loading = {}
            self._backgauge_preview_cache.clear()
            self._operation_overrides.clear()
            self._program_meta = {}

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
            from ..ui.program_window import confirm_discard_draft
            if not confirm_discard_draft(self):
                return
            if getattr(self, "_recovery_ready", False):
                if self._autosave_plan() is False:
                    # Keep unsaved work open when the recovery file cannot be written.
                    return
                self._recovery_timer.stop()
                self._recovery_ready = False
            mode=backend(self).mode
            if mode is not None and not mode.exit(redraw=False):return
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
            if self.session is not None:
                # A new unfold without a plan starts with the same defaults as
                # a fresh workspace, never the previous project's stored tools.
                from ..core.kinematics2d.tooling_25d import ToolingSetup2D
                self.tooling_setup = ToolingSetup2D(match_active_bend_length=True)
                self._auto_select_default_tooling()
                self._refresh_tooling_combos()
                self.backgauge_model = self._default_backgauge
                self._operation_weights = self._default_operation_weights.copy()
                self.retract_warning_checkbox.setChecked(False)
                self._close_sequence_edit_controls()
            self._activated_unfold = None
            self._simulation_source = None
            unfold = (resolve_selected_unfold(doc, selection) if prepared_session is None
                      else getattr(new_session.unfold_data, "unfold_object", None))
            if unfold:
                self._simulation_source = (doc.Name, unfold)
                self._activated_unfold = doc.getObject(unfold)
            self._release_part_results()
            self.session = new_session
            # Recovery for the two machines is independent, even when both
            # are embedded in the same FreeCAD document.
            from ..folding_brake import storage as folding_storage
            self._folding_recovery_base=folding_storage.revision(self._activated_unfold)
            self._folding_recovery=None
            self._folding_recovery_key=None
            if self._activated_unfold is not None:
                try:
                    record=folding_storage.read_recovery(folding_storage.recovery_path(doc,unfold))
                    if record and record["base"]==self._folding_recovery_base:
                        self._folding_recovery=record
                except (ValueError,OSError,RuntimeError,TypeError) as exc:
                    _desktop_debug_event("FOLDING_RECOVERY_INVALID",error=str(exc))
            # Preserve the existing restoration code, but defer the native
            # machine preview until the operator explicitly chooses a machine.
            self._machine_mode=None
            from .collision_identity import source_stamp
            self._loaded_collision_source_stamp = source_stamp(self)
            # A saved project may override these defaults during restoration below.
            from ..ui.workbench_preferences import simulation_defaults
            self.execution_mode, self.cycle_config = simulation_defaults()
            self.session.controller.speed_deg_per_sec = self.cycle_config.bend_rate_deg_s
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
            self._recovery_error = None
            self._plan_origin = "plan_new"
            self._pending_embed = None
            self._restore_warning = ""
            try:
                restore_message = self._restore_embedded_smbs_json(doc)
            except StaleGeometryError as exc:
                from PySide import QtWidgets
                _warn("Embedded SMBS state not restored: " + str(exc))
                prompt = tr("stale_plan_prompt")
                box = QtWidgets.QMessageBox
                allowed = box.question(self, "PressBrakeSim", prompt + "\n" + str(exc),
                                       box.Yes | box.No, box.No) == box.Yes
                self._smbs_allow_auto_embed = allowed
                self._smbs_auto_embed_error = "" if allowed else str(exc)
                restore_message = (tr("stale_plan_save")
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
                _desktop_debug_event("PLAN_RESTORE_FAILED", error=str(exc))
                self._restore_warning = restore_message
            self._sync_manual_order_input()
            if hasattr(self, "_program_pages"):
                self._viewer_tabs.setCurrentWidget(self._flat_view)
                for page in self._program_pages:
                    page.reset_session()
            try:
                self._register_embedded_smbs_observer()
            except Exception as exc:
                _warn("SMBS save observer not registered: " + str(exc))
                issue = tr("automatic_json_saving_is_unavailable", error=exc)
                restore_message += issue
                self._restore_warning += issue
            self.status.setText(
                msg + (" | " + restore_message if restore_message else "")
            )
            self.check_result.setText(msg)
            self._update_task_progress()
            if (self._activated_unfold is not None and self._smbs_allow_auto_embed
                    and hasattr(self, "_recovery_timer")):
                from .plan_recovery import edit_key
                self._recovery_key = edit_key(self)
                self._recovery_ready = True
                from ..ui.workbench_preferences import recovery_settings
                settings = recovery_settings()
                self.apply_recovery_settings(*settings)
                _desktop_debug_event("PLAN_RECOVERY_READY", enabled=settings[0],
                                     timed=settings[1], seconds=settings[2], origin=self._plan_origin)
            # Refresh native FreeCAD command availability once a real
            # SheetMetal part is committed, not on mere selection.
            self._machine_mode=None
            if hasattr(self,"_task_page_titles"):
                self._task_page_titles[self._page_simulation]=tr("choose_bending_machine")
            from ..folding_brake.command import machine_ready
            machine_ready(self,False)
            self.status.setText(str(self.status.text())+" · "+tr("choose_bending_machine"))
            Gui.updateGui()
            self.draw()
            self._draw_flat_pattern(reset_camera=True)

    return PartLoading
