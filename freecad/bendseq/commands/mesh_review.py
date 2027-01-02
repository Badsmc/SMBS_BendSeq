"""Per-operation tooling, Mesh checks and collision navigation."""
from __future__ import annotations

from .machine_backend import machine_action
from ..core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event
from ..icon_theme import set_action_icon
from ..core.kinematics2d.fold_sequence import PlaybackStatus
from ..ui.localization import component_label, interface_language, phase_label, tr, tr_message


def mesh_review_mixin(QtCore, QtGui, QtWidgets, show_workspace_controls,
                      activate_task_dialog, embed_task_dialog):
    class MeshReview:
        def _open_tooling_priorities(self):
            if self.session is None or self._task_progress_busy:
                return
            if activate_task_dialog(self, "tooling_priorities"):
                return
            from ..ui.tooling_priorities import priorities_dialog
            dialog = priorities_dialog(self, QtCore, QtWidgets)
            embed_task_dialog(self, dialog, tr("tooling_priorities"), "tooling_priorities",
                              add_close_button=False)

        @machine_action
        def _run_auto_tooling(self):
            from ..ui.program_window import review_draft
            if review_draft(self):
                return
            from .auto_tooling import run
            if self._native_task_panel is None:
                show_workspace_controls(self, tab=1)
            run(self, QtCore, QtWidgets)

        def _tool_plan_key(self):
            return (id(self.session), tuple(self._manual_sequence_prefix), self._mesh_plan_identity())

        def _operation_tools(self, *, playback=False):
            plan = getattr(self, "_auto_plan", None)
            if plan is not None and plan[0] != self._tool_plan_key():
                self._auto_plan = plan = None
            auto = plan[2 if playback else 1] if plan else {}
            return {**auto, **self._operation_overrides} if self._operation_overrides else auto

        def _station_tools(self, *, playback=False):
            """Add temporary station placements without saving them as user overrides."""
            from dataclasses import replace
            from math import dist
            from ..core.kinematics2d.virtual_segments import fixed_station, layout, stationed_punch
            assigned = self._operation_tools(playback=playback)
            base = self.tooling_setup
            if not (base.punch and base.die and self.session):
                return assigned
            clamps = self._virtual_clamps()
            if not clamps.centres_mm:
                return assigned
            steps = self.session.controller.operation_steps
            key = (id(self.session), tuple(steps), clamps, id(base), id(base.punch), id(base.die),
                   base.length_override_mm, base.die_length_override_mm, base.visible,
                   base.match_active_bend_length, base.tool_assembly, base.punch_section_offsets_xm,
                   base.die_section_offsets_xm)
            if getattr(self, "_station_key", None) != key:
                defaults = {}
                native = (None if base.match_active_bend_length else
                          fixed_station(base, getattr(base.punch, "length_mm", None), clamps))
                for step in steps:
                    if native is not None:
                        if native is not base:
                            defaults[step.operation_id] = native
                        continue
                    length = base.length_override_mm or dist(*self.session.fold_state.bends[step.bend_id].axis_xyz)
                    x, upper, valid = stationed_punch(base.punch, length, clamps)
                    if not x and not any(hand for _, hand, _ in upper):
                        continue
                    lower = layout(base.die, base.die_length_override_mm or length, punch=False)
                    defaults[step.operation_id] = replace(
                        base, station_xm_mm=x, active_bend_length_mm=length,
                        virtual_segments=(upper, lower), station_unsupported=not valid)
                self._station_defaults = defaults
                self._station_key = key
            return {**self._station_defaults, **assigned}

        @machine_action
        def _edit_operation_tooling(self, op):
            if self.session is None or self.timer.isActive() or self._task_progress_busy:
                self.status.setText(tr("mesh_load_a_part_and_stop_the_simulation"))
                return
            step = next((s for s in self.session.controller.operation_steps if s.operation_id == op), None)
            if step is None:
                return
            from ..ui.operation_station import open_station
            setup = self._station_tools().get(op, self.tooling_setup)
            open_station(self.operations.window(), self, step, setup, QtCore, QtGui, QtWidgets)

        def _set_operation_setups(self, updates):
            from ..ui.operation_editor import remember
            remember(self)
            for op, setup in updates.items():
                if setup is None:
                    self._operation_overrides.pop(op, None)
                else:
                    self._operation_overrides[op] = setup
            # A temporary common-layout preview must not mask a committed station.
            self._tooling_sections_preview = None
            self._machine_gauge_envelope_cache = None
            self._station_key = None
            self._latest_native_collision = None
            self._collision_inspection = None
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

            # A committed edit can outlive the station window or the next timer tick.
            if getattr(self, "_recovery_ready", False):
                self._autosave_plan()

        def _mesh_plan_identity(self):
            """Legacy plan-retention inputs only; never resolve assigned tools here."""
            from .collision_identity import _frozen
            controller = getattr(self.session, "controller", None)
            return (
                _frozen(getattr(self, "_current_native_tooling_identity", lambda: None)()),
                tuple(getattr(controller, "operation_steps", ())),
                _frozen(getattr(self, "_effective_operation_orientation_map", dict)()),
                frozenset(getattr(self, "_fast_advisory_orientation_keys", ())), interface_language(),
            )

        def _mesh_preview_identity(self, *, content=False):
            from .collision_identity import evidence_identity
            return evidence_identity(self, self._mesh_plan_identity(), content=content)

        def _screen_input_identity(self):
            from .collision_identity import verify_source, _frozen
            verify_source(self)
            return (self._mesh_preview_identity(content=True),
                    _frozen(getattr(self, "_pending_simulation_preferences", None)))

        def _current_mesh_evidence(self, *, content=False, throttle=False):
            """Fail closed if a file, source object or other physical input changed."""
            identity = getattr(self, "_mesh_collision_identity", None)
            if identity is None or self.session is None:
                return False
            from time import monotonic
            now = monotonic()
            last = getattr(self, "_last_mesh_evidence_check", None)
            if (throttle and not content and last is not None and last[0] is identity
                    and now - last[1] < .5):
                return last[2]
            try:
                from .collision_identity import verify_source
                verify_source(self)
                valid = identity == self._mesh_preview_identity()
                if valid and content:
                    valid = getattr(self, "_mesh_collision_content_identity", None) == self._mesh_preview_identity(content=True)
            except (ValueError, OSError, RuntimeError, AttributeError, TypeError):
                valid = False
            self._last_mesh_evidence_check = (identity, now, valid)
            return valid

        def _refresh_mesh_evidence_if_stale(self):
            # Reuse the program sync timer but avoid expensive snapshots during
            # playback, manual editing, or a running job. Explicit review and
            # export paths still check immediately.
            if (getattr(self, "_machine_mode", "cnc") != "cnc"
                    or self.session is None or self._closing or self.playing
                    or self._task_progress_busy or self._manual_selection_enabled
                    or not (getattr(self, "_operation_checks", {}) or self._mesh_collision_hits)):
                return
            from time import monotonic
            now = monotonic()
            if now - getattr(self, "_last_mesh_evidence_poll", -1.) < 1.:
                return
            self._last_mesh_evidence_poll = now
            deep = now - getattr(self, "_last_mesh_content_poll", -10.) >= 5.
            if deep:
                self._last_mesh_content_poll = now
            if not self._current_mesh_evidence(content=deep):
                self._invalidate_mesh_evidence()
                self._update_operations_visual_state()

        @machine_action
        def _sync_collision_view_button(self):
            """Keep the navigator discoverable in Simulation, even without hits.

            Only published evidence can be viewed; the click handler additionally
            verifies live geometry and stock before showing a sampled pose.
            """
            button = getattr(self, "mesh_show_collision_btn", None)
            if button is None:
                return
            stack = getattr(self, "_task_stack", None)
            simulation = (stack is not None
                          and stack.currentWidget() is getattr(self, "_page_simulation", None))
            available = bool(getattr(self, "session", None) is not None
                             and (getattr(self, "_mesh_collision_hits", ()) or
                                  any(r.hit for r in getattr(self,"_path_results",{}).values()))
                             and getattr(self, "_mesh_collision_identity", None) is not None)
            navigating = (available and getattr(self, "_collision_display_active", False)
                          and getattr(self, "_mesh_collision_index", None) is not None)
            caption = tr("mesh_next_view" if navigating else "mesh_view_mode")
            if available and getattr(self, "_collision_preview_tools", None):
                caption += " · " + tr("rejected")
            button.setText(caption)
            button.setAccessibleName(caption)
            button.setEnabled(available and not getattr(self, "_task_progress_busy", False))
            button.setToolTip(tr(
                "show_the_next_confirmed_collision_return_to_the_standard" if available
                else "there_is_no_saved_3d_collision_to_display"
                if getattr(self, "_mesh_collision_identity", None) is not None
                else "run_mesh_again_for_the_current_part_and_tooling"
            ))
            if getattr(self, "_native_task_panel", None) is not None and (simulation or available):
                button.show()
            else:
                button.hide()

        def _invalidate_mesh_evidence(self):
            self._operation_checks = {}
            self._bcode_motion = {}
            self._path_results = {}
            self._mesh_collision_identity = None
            self._mesh_collision_content_identity = None
            self._mesh_collision_hits = ()
            self._latest_mesh_collision = None
            self._collision_preview_tools = {}
            self._mesh_collision_index = None
            self._collision_display_active = False
            self._sync_collision_view_button()
            if getattr(self, "_mesh_task_result_identity", None) is not None:
                self._set_task_result("Mesh", "idle", tr("run_mesh_again_for_the_current_part_and_tooling"))

        def _set_collision_views(self, hits, preview_tools=None):
            if self._mesh_collision_index is not None or hits:
                self._collision_display_active = False
            self._mesh_collision_index = None
            self._operation_checks = {}
            self._bcode_motion = {}
            self._path_results = {}
            self._check_order = tuple(self.session.bend_order)
            self._check_gauge = getattr(self, "backgauge_model", None)
            self._mesh_collision_hits = tuple(hits)
            self._collision_preview_tools = preview_tools or {}
            self._mesh_collision_identity = None
            self._mesh_collision_content_identity = None
            self._sync_collision_view_button()

        def _publish_mesh_evidence(self):
            self._mesh_collision_identity = self._mesh_preview_identity()
            self._mesh_collision_content_identity = self._mesh_preview_identity(content=True)
            if getattr(self, "_mesh_task_result_identity", None) is not None:
                self._mesh_task_result_identity = self._mesh_collision_identity
            self._sync_collision_view_button()

        def _mesh_view_groups(self):
            from freecad.bendseq.core.kinematics2d.collision_groups import collision_groups
            order = tuple(op.operation_id for op in self.session.controller.operation_steps) if self.session else ()
            return collision_groups(self._mesh_collision_hits,grouped=self._mesh_grouped,operation_order=order)

        @machine_action
        def _show_next_mesh_collision(self):
            if not self._current_mesh_evidence(content=True):
                self._invalidate_mesh_evidence()
                self.status.setText(tr("run_mesh_again_for_the_current_part_and_tooling"))
                return
            paths = {k:r for k,r in getattr(self,"_path_results",{}).items() if r.hit}
            if not paths and not self._mesh_collision_hits:
                return
            if self.session.playback_status == PlaybackStatus.PLAYING:
                self.pause()
            self._stop_timer()
            if not self._mesh_collision_hits:
                from ..ui.inspection import show_path_hits
                show_path_hits(self,QtWidgets,paths)
                return
            index = self._mesh_collision_index if self._collision_display_active else None
            index = 0 if index is None else index + 1
            self._collision_display_active = index < len(self._mesh_view_groups())
            if paths and not self._collision_display_active:
                from ..ui.inspection import show_path_hits
                show_path_hits(self,QtWidgets,paths)
            self._mesh_collision_index = index if self._collision_display_active else None
            self._sync_collision_view_button()
            self._open_coin_preview()

        def _open_mesh_menu(self):
            if self.session is None or self._task_progress_busy:
                return
            if activate_task_dialog(self, "mesh"):
                return
            from ..ui.pressbrake_theme import style_action, SECTION_GAP
            dialog = QtWidgets.QDialog(self)
            dialog.setWindowTitle(tr("collision_check"))
            layout = QtWidgets.QVBoxLayout(dialog)
            layout.setSpacing(SECTION_GAP)
            run = style_action(QtWidgets.QPushButton(tr("run_mesh")), primary=True)
            run.setToolTip(tr("mesh_current_tools_tip"))
            set_action_icon(run, "btn_run_mesh.svg")
            layout.addWidget(run)

            run.clicked.connect(self._run_mesh_sequence_check)
            embed_task_dialog(self, dialog, tr("collision_check"), "mesh")

        @machine_action
        def _run_mesh_sequence_check(self, *, reference=False):
            from ..ui.program_window import draft_notice
            if self.session is None or self.timer.isActive():
                self.status.setText(tr("mesh_load_a_part_and_stop_the_simulation"))
                return
            if self._task_progress_busy:
                return
            # Clear stale evidence before the job freezes its inputs, not
            # during the first step of a new check.
            if getattr(self, "_mesh_collision_identity", None) is not None and not self._current_mesh_evidence(content=True):
                self._invalidate_mesh_evidence()
            from .screen_job import start_screen_job
            from .operation_scope import prepare_operations
            from .collision_identity import verify_source
            try:
                verify_source(self)
                operations = prepare_operations(self)
            except (ValueError, OSError) as exc:
                self.status.setText(tr_message(exc))
                return
            if self._native_task_panel is None:
                show_workspace_controls(self, tab=1)
            notice = draft_notice(self)
            from ..ui.mesh_preferences import trajectory_settings
            from ..ui.operation_editor import label
            title = tr("collision_check")+" · "+label(trajectory_settings()[0].title())
            if notice:
                title += " · " + tr("applied_layout") + " · " + notice
            factory = self._mesh_check_steps
            if reference:
                from functools import partial
                title += " · "+label("Recheck without cache")
                factory = partial(factory,reference=True)
            start_screen_job(self, QtCore, QtWidgets, title, len(operations),factory)

        def _mesh_check_steps(self, job, *, reference=False):
            from ..core.kinematics2d.mesh_sequence_screen import mesh_steps
            from ..bcode.workspace import assignments
            from .collision_identity import verify_source
            if reference:
                self._press_reviews = self._checked_rows = (None,{})
            verify_source(self)
            tools = assignments(self, verify=True)
            cycle = self._ensure_press_cycle_controller()
            from .operation_scope import selected_operations, scope_notice
            operations = selected_operations(self.session, self._manual_sequence_prefix)
            if not operations:
                raise ValueError(tr("there_are_no_bends_to_simulate"))

            def progress(index, count, operation):
                self.status.setText(f"{tr('collision_check')}: {index + 1}/{count} · {operation}")
                job.progress(index, self.status.text(), count)

            from freecad.bendseq.ui.mesh_preferences import mesh_defaults
            default_budget, default_overlap = mesh_defaults()
            latest_collision = None

            def capture_collision(hit, component, tool, common):
                nonlocal latest_collision
                latest_collision = (hit, component, tool, common)

            from ..ui.program_window import draft_notice
            notice = draft_notice(self)
            from ..core.kinematics2d.developer_debug_log import is_debug_log_enabled
            if is_debug_log_enabled():
                _desktop_debug_event("MESH_SCOPE", operations=[s.operation_id for s in operations],
                                     total=len(self.session.controller.operation_steps))
                _desktop_debug_event("MESH_STATIONS", operations=[s.operation_id for s in operations],
                    stations={s.operation_id: tools[s.operation_id].station_layout.layout.to_dict()
                              for s in operations if getattr(tools.get(s.operation_id),"station_layout",None)})
            previous = getattr(self, "_operation_checks", {})
            if not self._current_mesh_evidence():
                previous = {}
            from .operation_state import cnc_keys, previous_rows, remember_rows, metrics
            from time import perf_counter
            started = perf_counter()
            keys = cnc_keys(self, cycle, operations, tools, default_overlap)
            reused = {} if reference else previous_rows(self, keys)
            from ..ui.mesh_preferences import trajectory_settings
            from .path_review import PressReview
            mode,lift = trajectory_settings()
            observer = None
            if mode in ("extended","diagnostic"):
                from .review_cache import matching
                reused = {}
                replay = {} if reference else matching(self,keys,lift)
                observer = PressReview(self,mode,lift,default_overlap,reuse=replay,reference=reference)
            report = None
            parallel_spent = 0.
            if observer is not None and not reference and not observer.reuse:
                from .parallel_cnc_review import review_steps
                attempt_started=perf_counter()
                report = yield from review_steps(
                    self,self.session,cycle,tuple(step.operation_id for step in operations),
                    tools,self._virtual_clamps(),observer,budget=default_budget,threshold=default_overlap,
                    cancelled=job.cancelled.is_set,progress=progress,capture=capture_collision,
                )
                parallel_spent=perf_counter()-attempt_started
            if report is None:
                # A failed/ineligible snapshot never contributes findings.
                # Preserve the original total time budget on serial fallback.
                remaining = max(0.,default_budget-parallel_spent)
                report = yield from mesh_steps(
                    self.session, cycle,
                    tuple(step.operation_id for step in operations),
                    budget_seconds=remaining,
                    min_overlap_mm3=default_overlap,
                    progress=progress, on_collision=capture_collision,
                    operation_tools=tools, virtual_clamps=self._virtual_clamps(), reviewed_rows=reused,
                    # capture_collision only retains the passed shapes for the
                    # final viewer; it never mutates them during the check.
                    mode=mode, observer=observer, observer_callback_readonly=True,
                )
                report["elapsed_seconds"]+=parallel_spent
            yield None  # Deliver any cancellation queued during the last CAD call.
            # Geometry or stock may be edited externally while a job runs.
            verify_source(self)
            assignments(self, verify=True)
            job.before_commit()
            if (mode,lift)!=trajectory_settings() or keys != cnc_keys(self, cycle, operations, tools, default_overlap):
                raise ValueError(tr("part_sequence_or_tooling_has_changed"))
            from ..ui.operation_checks import annotate_mesh_geometry
            annotate_mesh_geometry(report, self.session)
            paths = observer.results if observer else {}
            if observer:
                from .review_cache import remember
                remember(self,keys,observer,report)
            else:
                remember_rows(self,keys,report)
            stats = [getattr(row,"projection_stats",(0,0,0)) for k,row in paths.items()
                     if k not in observer.reuse or not observer.reuse[k][1]]
            metrics(self,"CNC",started,len(operations),len(observer.reuse) if observer else len(reused),
                    reference=reference,links=sum(int(v[1]) for v in observer.reuse.values()) if observer else 0,
                    projections=sum(r[0] for r in stats),separated=sum(r[1] for r in stats))
            self._latest_mesh_collision = latest_collision
            _desktop_debug_event("MESH_SEQUENCE_RESULT", **report)
            self._set_collision_views(
                tuple(hit for hit in report["findings"] if not hit.get("trajectory"))
                + tuple({**hit, "conditional": True} for hit in report["conditional_findings"])
            )
            from ..ui.operation_checks import mesh_verdicts, trajectory_contact_text
            self._operation_checks = mesh_verdicts(report, tools)
            self._path_results = paths
            for key,path in paths.items():
                state,note = self._operation_checks.get(key,("warning",""))
                if path.summary() not in note:
                    note += "\n"+path.summary()
                self._operation_checks[key] = state,note
            self._bcode_motion = report.get("motion_samples",{})
            for op in report.get("unassigned", ()):
                if op in previous and previous[op][0] != "clear":
                    self._operation_checks[op] = previous[op]
            self._publish_mesh_evidence()
            from ..bcode.checkpoint import checkpoint
            checkpoint(self)
            self._update_operations_visual_state()
            if self._mesh_collision_hits:
                self._collision_display_active = False
                self._show_next_mesh_collision()
            else:
                self._update_3d_preview(force=True)
            hits = len(report["findings"])
            conditional = len(report["conditional_findings"])
            unresolved = len(report["unresolved"])
            proposals = [op for op in report["completed"] if getattr(tools.get(op), "preview_clamp_minimum", 0)]
            short_stations = [op for op in report["completed"]
                              if getattr(tools.get(op), "station_layout", None)
                              and max(tools[op].station_layout.shortfall) > 1e-6]
            if hits:
                state, summary = "error", tr("confirmed_collisions", count=hits)
            elif report["pending"] or unresolved or proposals:
                state, summary = "warning", tr("the_check_is_incomplete")
            elif conditional:
                state, summary = "warning", tr("conditional_end_zone_overlaps", count=conditional)
            elif short_stations:
                state, summary = "warning", tr("no_collisions_found_at_the_checked_positions")
            else:
                state, summary = "done", tr("no_collisions_found_at_the_checked_positions")
            tool_names = {"punch": tr("punch_44f13e39"), "die": tr("die_f5194d67"), "clamps": tr("clamps")}
            findings = [key+" · "+path.summary() for key,path in paths.items()]
            for label, entries in (
                (tr("collision_951bdd0b"), report["findings"]),
                (tr("end_zone_overlap"), report["conditional_findings"]),
                (tr("could_not_verify"), report["unresolved"]),
            ):
                for item in entries:
                    if item.get("trajectory"):
                        if not item.get("geometry_warning"):
                            findings.append(item["operation"]+" · "+trajectory_contact_text(item))
                        continue
                    if item.get("geometry_warning"):
                        findings.append(item["operation"] + " · " + item["reason"])
                        continue
                    finding = (
                        f"{tr(label)} — {item['operation']}, {tool_names.get(item['tool'], item['tool'])}, "
                        f"{component_label(item['component'])}, {phase_label(item['phase'])}"
                    )
                    if item.get("reason"):
                        finding += f" — {tr_message(item['reason'])}"
                    findings.append(finding)
            details = tr(
                "bends_checked_time_s",
                checked=len(report["completed"]), total=len(operations),
                seconds=report["elapsed_seconds"],
            )
            for op in proposals:
                details += "\n" + op + " · " + tr("single_clamp_preview", count=tools[op].preview_clamp_minimum)
            if short_stations:
                details += "\n" + ", ".join(short_stations) + " · " + tr("shortfall_warning")
            if notice:
                details += "\n" + tr("applied_layout") + " · " + notice
                if state == "done":
                    state = "warning"
            scope = scope_notice(self.session, operations)
            if scope:
                details += "\n" + scope
                if state == "done":
                    state = "warning"
            if report["pending"]:
                details += "\n" + tr("remaining", order=", ".join(report["pending"]))
                reason = report["reason"]
                if reason == "UNASSIGNED_TOOLING":
                    reason = "\n".join(op + " · " + self._operation_checks[op][1]
                                       for op in report["unassigned"])
                details += "\n" + (tr("time_limit_reached") if reason == "TIME_BUDGET" else reason)
            self._set_task_result("Mesh", state, summary, details, "\n".join(findings))
            self._mesh_task_result_identity = self._mesh_collision_identity
            message = f"{tr('collision_check')} · {summary} {details}"
            self.status.setText(message)
            self.manual_check_summary.setText(message)

    return MeshReview
