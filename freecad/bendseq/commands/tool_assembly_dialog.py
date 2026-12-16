"""Section assembly planning, inventory changes and preview."""
from __future__ import annotations

from dataclasses import replace
import math
from pathlib import Path

from ..core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event
from ..icon_theme import set_action_icon
from ..ui.localization import tr, tr_message


def tool_assembly_mixin(QtWidgets, _warn, embed_task_dialog):
    class ToolAssemblyControls:
        def _tool_assembly_inputs(self, *, require_pair=True):
            from freecad.bendseq.core.kinematics2d.segment_assembly_planner import read_inventory

            punch, die = self.tooling_setup.punch, self.tooling_setup.die
            if require_pair and (punch is None or die is None):
                raise ValueError(tr("select_a_punch_and_die_first"))

            def stock(tool):
                if tool is None:
                    return ()
                from freecad.bendseq.user_data_migration import relocated_path
                path = Path(relocated_path(tool.source_file))
                if path.suffix.lower() != ".fcstd" or not path.is_file():
                    return ()
                return read_inventory(path)

            p_inventory, d_inventory = stock(punch), stock(die)
            if require_pair and (not p_inventory or not d_inventory):
                raise ValueError(tr("set_punch_and_die_inventory_using_segments_and_quantities"))
            clamp_config = self._current_clamp_config()
            return p_inventory, d_inventory, clamp_config

        def _tool_assembly_order(self):
            return tuple(self._manual_sequence_prefix) or self.session.bend_order

        def _calculate_common_tool_assembly(self, order):
            from freecad.bendseq.core.kinematics2d.segment_assembly_planner import plan_pair_for_bend
            from freecad.bendseq.core.kinematics2d.tooling_assembly import ToolAssembly

            p_inventory, d_inventory, cfg = self._tool_assembly_inputs()
            if not cfg.centres_mm:
                raise ValueError(tr("set_clamp_centres_or_their_count_in_the_clamps"))
            bends = self.session.fold_state.bends
            required = max(math.dist(*bends[bend_id].axis_xyz) for bend_id in order)
            plan = plan_pair_for_bend(p_inventory, d_inventory, required, cfg)
            return ToolAssembly.from_plan(plan)

        def _verify_tool_assembly_geometry(self, assembly):
            from freecad.bendseq.core.kinematics2d.verified_tool_spans import verified_fixed_tool_spans

            candidate = replace(
                self.tooling_setup, tool_assembly=assembly,
                match_active_bend_length=False,
                punch_section_offsets_xm=(), die_section_offsets_xm=(),
            )
            verified_fixed_tool_spans(candidate)

        def _close_tool_assembly_report(self):
            report = getattr(self, "_task_dialogs", {}).get("tool_assembly")
            if report is not None:
                report.reject()

        def _apply_tool_assembly(self, assembly):
            if self.tooling_setup.tool_assembly == assembly:
                return
            if self.timer.isActive() or self.playing:
                self.pause()
            if assembly is not None:
                self.tooling_setup.set_match_active_bend_length(False)
            self.tooling_setup.set_tool_assembly(assembly)
            if assembly is None:
                self.tooling_setup.set_match_active_bend_length(True, self._active_bend_length_mm())
            self._machine_pose_fault = None
            self._last_manual_sequence_report = None
            self._manual_3d_verdicts.clear()
            self._manual_retract_verdicts.clear()
            self._conditional_bends_status.clear()
            self._clear_manual_check_feedback()
            prefix_count = len(self._manual_sequence_prefix)
            self._partial_preview_limit = (
                prefix_count if 0 < prefix_count < len(self.session.bend_order) else None
            )
            self._highlighted_end_zone_info = None
            self.physical_check_result.setText(tr("tooling_changed_check_the_current_setup"))
            self._manual_preview_notice.setText(tr("manual_preview_collisions_unchecked"))
            self._sync_tooling_to_active_bend()
            self._update_operations_visual_state()
            self.draw()

        def _simulation_tool_sections(self, bend_id):
            from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampValidatorError
            from freecad.bendseq.core.kinematics2d.segment_assembly_planner import plan_pair_for_bend

            tooling = self.tooling_setup
            key = (id(self.session), id(tooling.punch), id(tooling.die),
                   self.tool_library.library_root)
            if self._simulation_layout_key != key:
                self._simulation_layout_key = key
                self._simulation_layouts.clear()
            length = math.dist(*self.session.fold_state.bends[bend_id].axis_xyz)
            if length not in self._simulation_layouts:
                sections = {}
                try:
                    punch, die, config = self._tool_assembly_inputs(require_pair=False)
                    machine = getattr(self._preview_3d, "_machine", None)
                    if not config.centres_mm and machine is not None:
                        config = replace(config, positions_mm=tuple(
                            (left + right) / 2 for left, right in machine.clamp_spans
                        ))
                    plan = plan_pair_for_bend(punch, die, length, config)
                    punch_plan = plan.get("punch_preview", plan)
                    if not punch_plan.get("clamps", {}).get("proposed_reposition"):
                        for kind, source in (("punch", punch_plan), ("die", plan)):
                            spans = tuple((item["start_x_mm"], item["end_x_mm"])
                                          for item in source.get(kind + "_segments", ()))
                            if spans:
                                sections[kind] = spans
                except (OSError, ValueError, ClampValidatorError) as exc:
                    _warn(tr("simulation_segment_layout", error=exc))
                self._simulation_layouts[length] = sections or None
            return self._simulation_layouts[length]

        def _on_punch_orientation_changed(self, punch):
            selected = self.tooling_setup.punch
            if selected is None or selected.tool_id != punch.tool_id:
                return
            if self.timer.isActive() or self.playing:
                self.pause()
            # Segment positions and lengths do not change when the tool turns.
            self.tooling_setup.punch = punch
            self._last_manual_sequence_report = None
            self._manual_3d_verdicts.clear()
            self._manual_retract_verdicts.clear()
            self._conditional_bends_status.clear()
            self._latest_mesh_collision = None
            self._collision_preview_tools = {}
            self._mesh_collision_hits = ()
            self._mesh_collision_index = None
            self._mesh_collision_identity = None
            self.mesh_show_collision_btn.hide()
            self._clear_manual_check_feedback()
            self._sync_tooling_to_active_bend()
            self.draw()

        def _on_tool_inventory_changed(self, kind=None, tool_id=None):
            from ..core.kinematics2d.virtual_segments import clear_cache
            clear_cache()
            self._virtual_stock_key = None
            self._mark_key = None
            # A changed stock list must not leave pinned layouts pointing at removed pieces.
            from ..ui.operation_tooling import operation_setup
            for op, setup in list(self._operation_overrides.items()):
                try:
                    self._operation_overrides[op] = operation_setup(
                        setup, setup.punch, setup.die, setup.active_bend_length_mm, setup.length_override_mm,
                        self._virtual_clamps())
                except (OSError, ValueError, TypeError):
                    self._operation_overrides.pop(op)
            self._auto_plan = None
            self._latest_mesh_collision = None
            self._clear_manual_check_feedback()
            if self.session is not None:
                self._set_collision_views(())
                self._set_task_result("Mesh", "idle", tr("this_part_has_not_been_checked_yet"))
            self._simulation_layout_key = None
            if kind is not None:
                key = str(getattr(kind, "value", kind)).lower()
                selected = getattr(self.tooling_setup, key, None)
                if selected is None or selected.tool_id != tool_id:
                    return
            self._close_tool_assembly_report()
            if self.tooling_setup.tool_assembly is not None:
                self._apply_tool_assembly(None)
                self.status.setText(tr("stock_or_clamps_changed_calculate_the_layout_again"))
            elif self.session is not None:
                self._update_3d_preview(force=True)

        def _on_clamp_config_changed(self):
            """Invalidate layout proposals and refresh the visible machine immediately."""
            self._segment_display_cache = None
            self._on_tool_inventory_changed()
            if self.session is not None:
                self._update_3d_preview(force=True)

        def _show_manual_tooling_assembly(self):
            """Show per-bend proposals and an explicit common layout for native OCC."""
            from collections import Counter
            from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampValidatorError
            from freecad.bendseq.core.kinematics2d.segment_assembly_planner import plan_pair_for_bend
            from freecad.bendseq.core.kinematics2d.tooling_assembly import (
                clamp_spans_for_centres, punch_segment_supports,
            )

            if self.session is None:
                self.status.setText(tr("load_a_part_before_calculating_a_layout"))
                return
            if self._task_progress_busy or self.timer.isActive() or self.playing:
                self.status.setText(tr("stop_the_simulation_or_wait_for_the_check_to"))
                return
            if not self._apply_typed_manual_order():
                return
            try:
                p_inventory, d_inventory, cfg = self._tool_assembly_inputs(require_pair=False)
                order = self._tool_assembly_order()
                machine = getattr(self._preview_3d, "_machine", None)
                nominal_clamps = not cfg.centres_mm
                if nominal_clamps and machine is not None:
                    cfg = replace(cfg, positions_mm=tuple(
                        (left + right) / 2 for left, right in machine.clamp_spans
                    ))
                bends = self.session.fold_state.bends
                reports = []
                by_length = {}
                for bend_id in order:
                    length = math.dist(*bends[bend_id].axis_xyz)
                    if length not in by_length:
                        by_length[length] = plan_pair_for_bend(
                            p_inventory, d_inventory, length, cfg,
                        )
                    reports.append((bend_id, by_length[length]))
            except (OSError, ValueError, KeyError, ClampValidatorError) as exc:
                self.status.setText(str(exc))
                return

            def describe_sections(label, spans, clamp_spans=()):
                lengths = [round(hi - lo, 6) for lo, hi in spans]
                counts = Counter(lengths)
                stock = ", ".join(tr("mm_b6bfc67c", length=length, count=count) for length, count in counts.items())
                lines = [tr("mm", label=label, total=sum(lengths), stock=stock)]
                if clamp_spans:
                    center = (spans[0][0] + spans[-1][1]) / 2.0
                    lines.append(tr("punch_center_at_x_mm", center=center))
                support = punch_segment_supports(spans, clamp_spans)
                for index, ((lo, hi), length, contacts) in enumerate(zip(spans, lengths, support), 1):
                    entry = tr("mm_x", index=index, length=length, lo=lo, hi=hi)
                    if contacts:
                        overlaps = ", ".join(tr("no_mm", number=number, overlap=overlap)
                                             for number, overlap in contacts)
                        entry += tr("supported_by_clamps", overlaps=overlaps)
                    lines.append(entry)
                return lines

            def describe_shortfall(required, punch_length):
                missing = required - punch_length
                if missing > 1e-6:
                    return [tr("punch_is_mm_shorter_than_the_bend_line_occ", missing=missing)]
                return []

            def spans_for(plan, kind):
                return tuple((item["start_x_mm"], item["end_x_mm"])
                             for item in plan.get(kind + "_segments", ()))

            def describe(plan):
                punch_plan = plan.get("punch_preview", plan)
                lines = []
                if "punch_preview" in plan:
                    if not d_inventory:
                        lines.append(tr("set_the_selected_die_inventory_to_calculate_its_segments"))
                    else:
                        lines.append(tr("no_suitable_set_found_in_the_die_inventory"))
                status = punch_plan["status"]
                if status == "NO_INVENTORY_COMBINATION":
                    reason = (tr("the_punch_inventory_cannot_provide_the_required_length")
                              if p_inventory else tr("set_the_selected_punch_inventory"))
                    return lines + [f"  {reason}"]
                if status == "ASSEMBLY_SEARCH_LIMIT":
                    return lines + [tr("punch_segment_search_limit_reached")]
                if status != "ASSEMBLY_CANDIDATE_UNVERIFIED":
                    return lines + [tr("no_punch_configuration_supported_by_the_specified_clamps_was")]
                clamps = punch_plan["clamps"]
                zones = clamp_spans_for_centres(clamps["centers_mm"], clamps["width_mm"])
                lines.extend(describe_sections(tr("punch"), spans_for(punch_plan, "punch"), zones))
                if spans_for(plan, "die"):
                    lines.extend(describe_sections(tr("die"), spans_for(plan, "die")))
                lines.extend(describe_shortfall(plan["required_mm"], punch_plan["punch_total_mm"]))
                centres = ", ".join(f"{x:+.3f}" for x in clamps["centers_mm"])
                lines.append(tr("clamp_centers_along_x_mm", centres=centres))
                if clamps["proposed_reposition"]:
                    lines.append(tr("suggested_clamp_positions_verify_them_against_the_machine"))
                return lines

            punch, die = self.tooling_setup.punch, self.tooling_setup.die
            titles = [
                tr("punch_380adcf7", tool=punch.tool_id if punch else '—'),
                tr("die_e6fa66a4", tool=die.tool_id if die else '—'),
                tr("clamps_mm_along_x_clearance_from_mm", width=cfg.width_mm, gap=cfg.gap_between_mm),
                tr("x_0_at_machine_center_segments_are_listed_from"),
            ]
            if nominal_clamps:
                titles.append(tr("a_cad_crossbeam_row_is_shown_for_calculation_set"))
            lines = [tr("segment_layout_by_bend"), ""]
            for bend_id, plan in reports:
                lines.append(tr("bend_line_mm", bend=bend_id, length=plan['required_mm']))
                lines.extend(describe(plan))
                lines.append("")
            per_bend = "\n".join(lines)

            self._close_tool_assembly_report()
            dialog = QtWidgets.QDialog(self)
            layout = QtWidgets.QVBoxLayout(dialog)
            bend_picker = QtWidgets.QComboBox()
            bend_picker.setAccessibleName(tr("bend_for_section_preview"))
            for bend_id, plan in reports:
                bend_picker.addItem(tr("mm_df291b2a", bend=bend_id, length=plan['required_mm']), bend_id)
            current = bend_picker.findData(self.session.active_bend_id)
            bend_picker.setCurrentIndex(max(0, current))
            layout.addWidget(bend_picker)
            edit = QtWidgets.QPlainTextEdit(dialog)
            edit.setObjectName("SMBS_ToolAssemblyReport")
            edit.setReadOnly(True)
            layout.addWidget(edit, 1)
            feedback = QtWidgets.QLabel()
            feedback.setWordWrap(True)
            layout.addWidget(feedback)
            apply_btn = QtWidgets.QPushButton(tr("apply_common_layout"))
            set_action_icon(apply_btn, "btn_layout_apply.svg")
            apply_btn.setObjectName("SMBS_ApplyCommonToolAssembly")
            apply_btn.setToolTip(tr("use_one_layout_sized_for_the_longest_bend_in"))
            layout.addWidget(apply_btn)
            clear_btn = QtWidgets.QPushButton(tr("clear_common_layout"))
            set_action_icon(clear_btn, "btn_layout_clear.svg")
            layout.addWidget(clear_btn)

            plans_by_bend = dict(reports)
            _desktop_debug_event(
                "TOOL_ASSEMBLY_CALCULATED", bend_order=order,
                punch_stock=p_inventory, die_stock=d_inventory,
                plans=plans_by_bend,
            )

            def preview_bend():
                bend_id = bend_picker.currentData()
                plan = plans_by_bend[bend_id]
                punch_plan = plan.get("punch_preview", plan)
                sections = {"punch": spans_for(punch_plan, "punch"),
                            "die": spans_for(plan, "die")}
                if punch_plan.get("clamps", {}).get("proposed_reposition"):
                    sections = {}
                    feedback.setText(tr("set_clamp_positions_or_the_clamp_count_for_the"))
                elif sections["punch"]:
                    lengths = " + ".join(f"{hi - lo:g}" for lo, hi in sections["punch"])
                    feedback.setText(tr("punch_mm_in_coin3d_apply_the_shared_set_for", bend=bend_id, lengths=lengths))
                else:
                    feedback.setText(tr("no_suitable_segments_for_preview", bend=bend_id))
                self._tooling_sections_preview = (bend_id, sections) if any(sections.values()) else None
                if self._tooling_sections_preview is not None:
                    row = self.session.bend_order.index(bend_id)
                    self.operations.setCurrentItem(self.operations.topLevelItem(row))
                    self._open_coin_preview()
                else:
                    self.draw()

            def end_preview():
                if self._tooling_sections_preview is not None:
                    self._tooling_sections_preview = None
                    self.draw()

            def update_report():
                assembly = self.tooling_setup.tool_assembly
                clear_btn.setEnabled(assembly is not None)
                header = list(titles)
                if assembly is not None:
                    header.extend(["", tr("shared_set_active_in_coin3d_and_occ_mm", length=assembly.bend_length_mm)])
                    header.extend(describe_sections(
                        tr("punch"), assembly.punch_spans_xm, assembly.clamp_spans_xm,
                    ))
                    header.extend(describe_sections(tr("die"), assembly.die_spans_xm))
                    header.extend(describe_shortfall(
                        assembly.bend_length_mm,
                        sum(hi - lo for lo, hi in assembly.punch_spans_xm),
                    ))
                    centres = ", ".join(f"{(lo + hi) / 2:+.3f}" for lo, hi in assembly.clamp_spans_xm)
                    header.append(tr("clamp_centers_along_x_mm", centres=centres))
                edit.setPlainText("\n".join(header) + "\n\n" + per_bend)

            def apply_common():
                if self._task_progress_busy or self.timer.isActive() or self.playing:
                    feedback.setText(tr("stop_the_simulation_or_wait_for_the_check_to"))
                    return
                try:
                    order = self._tool_assembly_order()
                    assembly = self._calculate_common_tool_assembly(order)
                    self._verify_tool_assembly_geometry(assembly)
                except Exception as exc:
                    feedback.setText(tr_message(exc))
                    return
                end_preview()
                self._apply_tool_assembly(assembly)
                _desktop_debug_event(
                    "TOOL_ASSEMBLY_APPLIED", bend_order=order,
                    punch_sections=assembly.punch_spans_xm, die_sections=assembly.die_spans_xm,
                    clamp_zones=assembly.clamp_spans_xm,
                )
                feedback.setText(tr("common_layout_applied_run_mesh_to_check_for_collisions"))
                update_report()

            def clear_common():
                end_preview()
                self._apply_tool_assembly(None)
                feedback.setText(tr("original_tooling_restored"))
                update_report()

            update_report()
            apply_btn.clicked.connect(apply_common)
            clear_btn.clicked.connect(clear_common)
            embed_task_dialog(self, dialog, tr("tool_layout"), "tool_assembly")
            dialog.finished.connect(end_preview)
            bend_picker.currentIndexChanged.connect(preview_bend)
            preview_bend()

        def _active_bend_length_mm(self) -> float:
            if self.session is None or getattr(self.session, "fold_state", None) is None:
                return 0.0
            try:
                bend = self.session.fold_state.bends[self.session.active_bend_id]
                axis = getattr(bend, "axis_xyz", None)
                if axis is not None:
                    return float(math.dist(axis[0], axis[1]))
            except Exception:
                pass
            return 0.0

    return ToolAssemblyControls
