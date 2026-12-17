"""Per-operation tooling, Mesh checks and collision navigation."""
from __future__ import annotations

from ..core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event
from ..icon_theme import set_action_icon
from ..core.kinematics2d.fold_sequence import PlaybackStatus
from ..ui.localization import interface_language, phase_label, tr, tr_message
from ..ui.native_preferences import NativePreferences


def mesh_review_mixin(QtCore, QtGui, QtWidgets, show_workspace_controls,
                      activate_task_dialog, embed_task_dialog):
    class MeshReview:
        def _run_auto_tooling(self):
            from .auto_tooling import run
            if self._native_task_panel is None:
                show_workspace_controls(self, tab=1)
            run(self, QtCore, QtWidgets)

        def _tool_plan_key(self):
            return (id(self.session), tuple(self._manual_sequence_prefix), self._mesh_preview_identity())

        def _operation_tools(self, *, playback=False):
            plan = getattr(self, "_auto_plan", None)
            if plan is not None and plan[0] != self._tool_plan_key():
                self._auto_plan = plan = None
            auto = plan[2 if playback else 1] if plan else {}
            return {**auto, **self._operation_overrides} if self._operation_overrides else auto

        def _edit_operation_tooling(self, op):
            if self.session is None or self.timer.isActive() or self._task_progress_busy:
                self.status.setText(tr("mesh_load_a_part_and_stop_the_simulation"))
                return
            step = next((s for s in self.session.controller.operation_steps if s.operation_id == op), None)
            if step is None:
                return
            previous = getattr(self, "_task_dialogs", {}).get("operation_tooling")
            if previous is not None:
                previous.reject()
            from ..ui.operation_tooling import show_editor
            show_editor(self, step, QtCore, QtGui, QtWidgets, embed_task_dialog)

        def _set_operation_tooling(self, op, setup):
            if setup is None:
                self._operation_overrides.pop(op, None)
            else:
                self._operation_overrides[op] = setup
            self._manual_3d_verdicts.clear()
            self._manual_retract_verdicts.clear()
            self._clear_manual_check_feedback()
            self._backgauge_preview_cache.clear()
            self._latest_mesh_collision = None
            self._set_collision_views(())
            self._set_task_result("Mesh", "idle", tr("this_part_has_not_been_checked_yet"))
            self._ensure_press_cycle_controller()
            self._update_operations_visual_state()
            self._update_3d_preview(force=True)
            self.status.setText(tr("run_mesh_again_for_the_current_part_and_tooling"))

        def _mesh_preview_identity(self):
            return (
                self._current_native_tooling_identity(),
                tuple(self.session.controller.operation_steps),
                self._effective_operation_orientation_map(),
                frozenset(self._fast_advisory_orientation_keys), interface_language(),
            )

        def _set_collision_views(self, hits, preview_tools=None):
            if self._mesh_collision_index is not None or hits:
                self._collision_display_active = False
            self._mesh_collision_index = None
            self._mesh_collision_hits = tuple(hits)
            self._collision_preview_tools = preview_tools or {}
            self._mesh_collision_identity = self._mesh_preview_identity()
            caption = tr("show_collision_in_3d")
            if preview_tools:
                caption += " · " + tr("rejected")
            self.mesh_show_collision_btn.setText(caption)
            self.mesh_show_collision_btn.setVisible(
                bool(hits) and self._native_task_panel is not None
            )

        def _mesh_view_groups(self):
            from freecad.bendseq.core.kinematics2d.collision_groups import collision_groups
            order = tuple(op.operation_id for op in self.session.controller.operation_steps) if self.session else ()
            return collision_groups(self._mesh_collision_hits,grouped=self._mesh_grouped,operation_order=order)

        def _show_next_mesh_collision(self):
            if self.session is None or self._mesh_collision_identity != self._mesh_preview_identity():
                self.mesh_show_collision_btn.hide()
                self.status.setText(tr("run_mesh_again_for_the_current_part_and_tooling"))
                return
            if not self._mesh_collision_hits:
                return
            if self.session.playback_status == PlaybackStatus.PLAYING:
                self.pause()
            self._stop_timer()
            index = self._mesh_collision_index if self._collision_display_active else None
            index = 0 if index is None else index + 1
            self._collision_display_active = index < len(self._mesh_view_groups())
            self._mesh_collision_index = index if self._collision_display_active else None
            self.mesh_show_collision_btn.setText(
                tr("mesh_next_view") if self._collision_display_active else tr("show_collision_in_3d")
            )
            self._open_coin_preview()

        def _open_mesh_menu(self):
            if self.session is None or self._task_progress_busy:
                return
            if activate_task_dialog(self, "mesh"):
                return
            from freecad.bendseq.ui.mesh_preferences import mesh_defaults, save_mesh_defaults
            preferences = NativePreferences(QtCore)
            default_budget, default_overlap = mesh_defaults()
            dialog = QtWidgets.QDialog(self)
            dialog.setWindowTitle(tr("collision_check"))
            from freecad.bendseq.ui.pressbrake_theme import style_action, SECTION_GAP
            form = QtWidgets.QFormLayout(dialog)
            form.setSpacing(SECTION_GAP)
            form.setRowWrapPolicy(QtWidgets.QFormLayout.WrapLongRows)
            def field(key, control):
                label = QtWidgets.QLabel(tr(key))
                label.setWordWrap(True)
                label.setBuddy(control)
                control.setAccessibleName(label.text())
                form.addRow(label, control)

            budget = QtWidgets.QSpinBox()
            budget.setRange(1, 3600)
            budget.setValue(default_budget)
            field("time_limit_s", budget)
            overlap = QtWidgets.QDoubleSpinBox()
            overlap.setDecimals(6)
            overlap.setRange(0.000001, 1000.0)
            overlap.setSingleStep(0.0001)
            overlap.setValue(default_overlap)
            field("minimum_penetration_volume_mm", overlap)
            from ..ui.mesh_preferences import SHORT_KEYS, shortfall_limits, shortfall_warning, _group
            caption = tr("shortfall_per_side")
            note = QtWidgets.QLabel(tr("auto_tooling") + " · " + tr("virtual") + "\n" + caption)
            note.setWordWrap(True)
            form.addRow(note)
            limits = []
            warning = QtWidgets.QLabel(shortfall_warning())
            warning.setWordWrap(True)
            def changed(value, key):
                _group().SetFloat(key, value)
                warning.setVisible(any(spin.value() > 0 for spin in limits))
            for kind, key, initial in zip(("punch", "die"), SHORT_KEYS, shortfall_limits()):
                limit = QtWidgets.QDoubleSpinBox()
                limit.setRange(0., 100000.)
                limit.setSuffix(" " + tr("unit_mm"))
                limit.setValue(initial)
                limit.valueChanged.connect(lambda value, k=key: changed(value, k))
                limits.append(limit)
                field(kind, limit)
            form.addRow(warning)
            warning.setVisible(any(spin.value() > 0 for spin in limits))
            mode = QtWidgets.QComboBox()
            mode.addItem(tr("mesh_grouped_mode"),True)
            mode.addItem(tr("mesh_exact_mode"),False)
            mode.setCurrentIndex(0 if self._mesh_grouped else 1)
            field("mesh_view_mode", mode)
            def view_changed(*_):
                previous = self._mesh_grouped
                self._mesh_grouped = bool(mode.currentData())
                preferences.setValue("mesh/grouped_view",self._mesh_grouped)
                if previous != self._mesh_grouped:
                    self._mesh_collision_index = None
                    self._collision_display_active = False
                    if self.session and self._mesh_collision_identity == self._mesh_preview_identity() and self._mesh_collision_hits:
                        self._show_next_mesh_collision()
                        return
                if self._collision_display_active:
                    self._update_3d_preview(force=True)
            mode.currentIndexChanged.connect(view_changed)
            run = style_action(QtWidgets.QPushButton(tr("run_mesh")), primary=True)
            set_action_icon(run, "btn_run_mesh.svg")
            form.addRow(run)

            # Auto tooling can be started without running this check first.
            def save_limits(*_):
                save_mesh_defaults(budget.value(), overlap.value())

            def reload_limits():
                for control, value in zip((budget, overlap), mesh_defaults()):
                    previous = control.blockSignals(True)
                    try:
                        control.setValue(value)
                    finally:
                        control.blockSignals(previous)

            dialog.reload_limits = reload_limits
            budget.valueChanged.connect(save_limits)
            overlap.valueChanged.connect(save_limits)

            run.clicked.connect(self._run_mesh_sequence_check)
            embed_task_dialog(self, dialog, tr("collision_check"), "mesh")

        def _run_mesh_sequence_check(self):
            if self.session is None or self.timer.isActive():
                self.status.setText(tr("mesh_load_a_part_and_stop_the_simulation"))
                return
            if self._task_progress_busy:
                return
            from .screen_job import start_screen_job
            start_screen_job(self, QtCore, QtWidgets, tr("collision_check"), len(self.session.controller.operation_steps),
                             self._mesh_check_steps)

        def _mesh_check_steps(self, job):
            from ..core.kinematics2d.mesh_sequence_screen import mesh_steps
            cycle = self._ensure_press_cycle_controller()
            operations = self.session.controller.operation_steps
            prefix = tuple(self._manual_sequence_prefix)
            if prefix and not self.session.controller.has_stages:
                operations = operations[:len(prefix)]

            def progress(index, count, operation):
                self.status.setText(f"{tr('collision_check')}: {index + 1}/{count} · {operation}")
                job.progress(index, self.status.text(), count)

            from freecad.bendseq.ui.mesh_preferences import mesh_defaults
            default_budget, default_overlap = mesh_defaults()
            latest_collision = None

            def capture_collision(hit, component, tool, common):
                nonlocal latest_collision
                latest_collision = (hit, component, tool, common)

            report = yield from mesh_steps(
                self.session, cycle,
                tuple(step.operation_id for step in operations),
                budget_seconds=default_budget,
                min_overlap_mm3=default_overlap,
                progress=progress, on_collision=capture_collision,
                operation_tools=self._operation_tools(), virtual_clamps=self._virtual_clamps(),
            )
            yield None  # Deliver any cancellation queued during the last CAD call.
            job.before_commit()
            self._latest_mesh_collision = latest_collision
            _desktop_debug_event("MESH_SEQUENCE_RESULT", **report)
            self._set_collision_views(
                tuple(report["findings"])
                + tuple({**hit, "conditional": True} for hit in report["conditional_findings"])
            )
            if self._mesh_collision_hits:
                self._collision_display_active = False
                self._show_next_mesh_collision()
            else:
                self._update_3d_preview(force=True)
            hits = len(report["findings"])
            conditional = len(report["conditional_findings"])
            unresolved = len(report["unresolved"])
            if hits:
                state, summary = "error", tr("confirmed_collisions", count=hits)
            elif report["pending"] or unresolved:
                state, summary = "warning", tr("the_check_is_incomplete")
            elif conditional:
                state, summary = "warning", tr("conditional_end_zone_overlaps", count=conditional)
            else:
                state, summary = "done", tr("no_collisions_found_at_the_checked_positions")
            tool_names = {"punch": tr("punch_44f13e39"), "die": tr("die_f5194d67")}
            findings = []
            for label, entries in (
                (tr("collision_951bdd0b"), report["findings"]),
                (tr("end_zone_overlap"), report["conditional_findings"]),
                (tr("could_not_verify"), report["unresolved"]),
            ):
                for item in entries:
                    finding = (
                        f"{tr(label)} — {item['operation']}, {tr(tool_names[item['tool']])}, "
                        f"{item['component']}, {phase_label(item['phase'])}"
                    )
                    if item.get("reason"):
                        finding += f" — {tr_message(item['reason'])}"
                    findings.append(finding)
            details = tr(
                "bends_checked_time_s",
                checked=len(report["completed"]), total=len(operations),
                seconds=report["elapsed_seconds"],
            )
            if report["pending"]:
                details += "\n" + tr("remaining", order=", ".join(report["pending"]))
                reason = report["reason"]
                if reason == "UNASSIGNED_TOOLING":
                    reason = tr("auto_tooling_failed") + " " + ", ".join(report["unassigned"])
                details += "\n" + (tr("time_limit_reached") if reason == "TIME_BUDGET" else reason)
            self._set_task_result("Mesh", state, summary, details, "\n".join(findings))
            self._mesh_task_result_identity = self._mesh_collision_identity
            message = f"{tr('collision_check')} · {summary} {details}"
            self.status.setText(message)
            self.manual_check_summary.setText(message)

    return MeshReview
