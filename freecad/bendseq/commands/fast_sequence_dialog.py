"""Optional FAST search dialog and candidate application."""
from __future__ import annotations

import time
import traceback

from ..core.kinematics2d.developer_debug_log import debug_event as _desktop_debug_event
from ..icon_theme import set_action_icon
from ..feature_flags import is_fast_search_enabled
from freecad.bendseq.ui.item_views import click_only_rows
from ..ui.localization import tr, tr_message


def run_search(self, QtCore, QtWidgets, activate_task_dialog, embed_task_dialog):
    """Opt-in bounded shortlist; NEVER claim 3D clearance."""
    if not is_fast_search_enabled():
        return
    import FreeCADGui as Gui
    if self.session is None:
        self.status.setText(tr("fast_load_a_sheetmetal_unfold_first"))
        return
    if (self._task_progress_busy or self.playing or self.timer.isActive()
            or not self.session.can_reorder()):
        self.status.setText(
            tr("fast_stop_and_reset_the_simulation_before_changing_or")
        )
        return
    if activate_task_dialog(self, "fast_results"):
        return
    self._set_task_result("FAST", "running", tr("searching_for_a_sequence"))
    from freecad.bendseq.core.kinematics2d.fast_bfm_beam_search import (
        search_fast_candidates, FastSearchError,
    )
    controller = self.session.controller
    operations = tuple(controller.operation_steps)
    pinned = {}
    for step in operations:
        if step.operation_id in self._fast_advisory_orientation_keys:
            # FAST-generated checkbox values are not user locks.
            continue
        if step.operation_id in self._manual_operation_orientation_overrides:
            pinned[step.operation_id] = self._manual_operation_orientation_overrides[
                step.operation_id
            ]
        elif step.bend_id in self._manual_orientation_overrides:
            pinned[step.operation_id] = self._manual_orientation_overrides[
                step.bend_id
            ]
    # An operator-recorded recipe is a high-priority search
    # SEED only for the exact canonical geometry. It never
    # bypasses the independent selected-tool Stage B pass.
    template_hits = ()
    try:
        from freecad.bendseq.core.kinematics2d.fast_bend_templates import (
            find_operator_templates, BendTemplateError,
        )
        template_hits = find_operator_templates(
            self.session.fold_state, operations,
            getattr(self.session.panel_build,
                    "outline_vertices_xy", ()),
            self.session.panel_vertices_xy,
        )
    except (BendTemplateError, OSError, ValueError) as exc:
        _desktop_debug_event(
            "FAST_TEMPLATE_MATCH_SKIPPED",
            reason=type(exc).__name__ + ":" + str(exc),
        )
    # Never override operator-locked 0/180 poses.
    template_hits = tuple(
        hit for hit in template_hits
        if all(hit.candidate.orientations().get(k) == v
               for k,v in pinned.items())
    )
    _desktop_debug_event(
        "FAST_TEMPLATE_MATCH",
        matched_count=len(template_hits),
        titles=[hit.title for hit in template_hits],
        evidence="GEOMETRY_MATCH_REQUIRES_NEW_2D_3D_CHECKS",
    )
    try:
        report = search_fast_candidates(
            self.session.fold_state, operations,
            fixed_orientations=pinned,
            panel_vertices_xy=self.session.panel_vertices_xy,
            weights=self._selected_operation_weights().to_dict(),
            screen_tool_center_axis=True,
            axis_clearance_mm=1.0,
            tooling_setup=self.tooling_setup,
            backgauge_model=self.backgauge_model,
            limit_seconds=30.0,
            beam_width=32,
            max_candidates=5,
        )
    except (FastSearchError, ValueError, TypeError) as exc:
        self.status.setText(tr("fast_search_failed", error=exc))
        self._set_task_result("FAST", "error", tr("search_failed"), str(exc))
        _desktop_debug_event("FAST_SEARCH_REJECTED", reason=str(exc))
        return
    self._last_fast_candidates_report = report
    _desktop_debug_event(
        "FAST_SEARCH_RESULT", report=report.to_dict()
    )
    _desktop_debug_event(
        "FAST_PROXY_TOOL_SUMMARY",
        available=report.proxy_tool_available,
        tool_ids={
            "punch": str(getattr(
                getattr(self.tooling_setup,"punch",None),
                "tool_id","",
            )),
            "die": str(getattr(
                getattr(self.tooling_setup,"die",None),
                "tool_id","",
            )),
        },
        checked_transitions=report.proxy_tool_checks,
        penalized_transitions=report.proxy_tool_penalized,
        findings=list(report.proxy_tool_findings),
        scope="SIMPLIFIED_SELECTED_2D_PROFILES_SOFT_ONLY",
    )
    count = len(report.candidates)
    fast_details = tr("search_took_s_use_mesh_to_check_for_3d", seconds=report.elapsed_seconds)
    if count or template_hits:
        self._set_task_result(
            "FAST", "done", tr("sequences_found_templates", count=count, templates=len(template_hits)),
            fast_details + "\n" + tr("select_a_sequence_in_the_fast_window"),
        )
    else:
        self._set_task_result(
            "FAST", "warning", tr("search_finished_no_sequences_found"), fast_details,
        )
    if not report.candidates and not template_hits:
        self.status.setText(
            tr("fast_no_candidates_found_in_s_this_does_not", seconds=report.elapsed_seconds)
        )
        return

    # The native Tasks host owns this contextual results page.
    # Keep the MDI view available for inspecting candidate poses.
    dialog = QtWidgets.QDialog(self)
    dialog.setObjectName("SMBS_FAST_ResultsDialog")
    dialog.setWindowTitle(tr("fast_candidate_sequences_unverified"))
    layout = QtWidgets.QVBoxLayout(dialog)
    hint = QtWidgets.QLabel(tr(
        "fast_s_states_transitions_2d_axis_checks_penalized_inconclusive",
        seconds=report.elapsed_seconds, states=report.explored_states,
        transitions=report.expanded_transitions, checks=report.axis_screen_checks,
        penalized=report.axis_screen_penalized, unknown=report.axis_screen_unknown,
    ))
    hint.setWordWrap(True)
    layout.addWidget(hint)
    # Use a native sortable QTableWidget, not a flattened
    # sentence per candidate. Column 0 stores the original
    # candidate index independently of visual sorting.
    choices = click_only_rows(QtWidgets.QTableWidget(dialog), QtCore)
    choices.setObjectName("SMBS_FastCandidateTable")
    choices.setColumnCount(11)
    choices.setHorizontalHeaderLabels((
        "№", "2D", tr("cost"), tr("2d_bends"), tr("start"),
        tr("first_bend"), "180°", tr("axis"), tr("2d_penalty"),
        tr("sequence"), tr("reason"),
    ))
    choices.setSelectionBehavior(
        QtWidgets.QAbstractItemView.SelectRows
    )
    choices.setSelectionMode(
        QtWidgets.QAbstractItemView.SingleSelection
    )
    choices.setEditTriggers(
        QtWidgets.QAbstractItemView.NoEditTriggers
    )
    choices.setAlternatingRowColors(True)
    choices.verticalHeader().setVisible(False)
    choices.setWordWrap(False)
    choices.horizontalHeader().setStretchLastSection(True)
    for column, width in enumerate(
            (48, 48, 90, 85, 110, 72, 115, 100, 85, 340, 250)):
        choices.setColumnWidth(column, width)
    choices.setMinimumHeight(310)
    dialog.setMinimumWidth(1010)
    dialog.setMinimumHeight(470)

    class _FastSortableItem(QtWidgets.QTableWidgetItem):
        """Numeric UserRole makes '23,55' sort before '1593'."""
        def __lt__(self, other):
            left = self.data(QtCore.Qt.UserRole)
            right = other.data(QtCore.Qt.UserRole)
            if (isinstance(left, (float, int))
                    and isinstance(right, (float, int))):
                return left < right
            return super().__lt__(other)

    def selected_source_index():
        row = choices.currentRow()
        item = choices.item(row, 0) if row >= 0 else None
        if item is None:
            return -1
        value = item.data(int(QtCore.Qt.UserRole) + 1)
        return int(value) if value is not None else -1

    all_candidates = []
    candidate_sources = []
    known_keys = set()
    current_tools = {
        "punch":str(getattr(
            getattr(self.tooling_setup,"punch",None),
            "tool_id",""
        )),
        "die":str(getattr(
            getattr(self.tooling_setup,"die",None),
            "tool_id",""
        )),
    }
    for hit in template_hits:
        candidate = hit.candidate
        key = (
            candidate.operation_ids,
            candidate.orientation_by_operation,
        )
        if key in known_keys:
            continue
        known_keys.add(key)
        all_candidates.append(candidate)
        changed_tools = any(
            hit.source_tooling.get(kind)
            and hit.source_tooling[kind] != current_tools[kind]
            for kind in ("punch","die")
        )
        candidate_sources.append(
            "template: " + (tr("template") if tr_message(hit.title, language="en") == "Template" else hit.title) +
            (" (different tooling)" if changed_tools else "")
        )
    for candidate in report.candidates:
        key = (
            candidate.operation_ids,
            candidate.orientation_by_operation,
        )
        if key in known_keys:
            continue
        known_keys.add(key)
        all_candidates.append(candidate)
        candidate_sources.append("FAST")
    self._last_fast_shortlist_screen_report = None
    screen_cache = {}
    forced_sides_done = [False]
    feedback_rounds = [0]
    ranked_once = [False]
    show_rejected = QtWidgets.QCheckBox(
        tr("show_candidates_excluded_by_the_coarse_2d_check"),
        dialog,
    )
    show_rejected.setObjectName(
        "SMBS_FastShowCoarseRejected"
    )
    show_rejected.setChecked(False)
    coarse_status = QtWidgets.QLabel(dialog)
    coarse_status.setObjectName("SMBS_FastCoarseGateStatus")
    coarse_status.setWordWrap(True)

    def populate_fast_choices(screen_report=None):
        previous = selected_source_index()
        previous_sort_column = (
            choices.horizontalHeader().sortIndicatorSection()
            if choices.isSortingEnabled() else 0
        )
        previous_sort_order = (
            choices.horizontalHeader().sortIndicatorOrder()
            if choices.isSortingEnabled()
            else QtCore.Qt.AscendingOrder
        )
        order = (
            screen_report.ranked_indices
            if screen_report is not None
            else tuple(range(len(all_candidates)))
        )
        if screen_report is not None and not show_rejected.isChecked():
            from freecad.bendseq.core.kinematics2d.fast_collision_gate import (
                coarse_tool_gate,
            )
            blocked = set(
                coarse_tool_gate(screen_report).forbidden_transitions
            )
            order = tuple(
                index for index in order
                if (candidate_sources[index].startswith("template:")
                    or screen_report.checks[index].failed_transition
                    not in blocked)
            )
        choices.setSortingEnabled(False)
        choices.setRowCount(len(order))
        if screen_report is None:
            coarse_status.setText(
                tr("punch_and_die_have_not_been_checked_yet")
            )
        elif not order and not show_rejected.isChecked():
            coarse_status.setText(
                tr("every_candidate_had_a_possible_coarse_2d_obstruction_review")
            )
        else:
            coarse_status.setText(
                tr("showing_of_candidates_screening_is_preliminary_3d_not_checked").format(
                    len(order), len(all_candidates)
                )
            )
        for row, source_index in enumerate(order):
            candidate = all_candidates[source_index]
            check = (
                screen_report.checks[source_index]
                if screen_report is not None else None
            )
            status = check.status if check is not None else "NOT_CHECKED"
            # These symbols refer only to SAMPLED 2D evidence;
            # even green does NOT certify real machine clearance.
            if status.startswith("SAMPLED_2D_TOOLS"):
                marker, marker_rank = "✅", 0
                verdict = (
                    tr("no_intersections_found_in_the_selected_2d_sections_this")
                )
            elif status in (
                    "POTENTIAL_2D_INTERFERENCE",
                    "STATIC_TOOLING_BLOCK"):
                marker, marker_rank = "❌", 2
                verdict = (
                    tr("preliminary_obstacle_possible_collision_or_tooling_mismatch_this_does")
                )
            else:
                marker, marker_rank = "⚠️", 1
                verdict = (
                    tr("the_check_is_incomplete_or_exceeded_its_budget_neither")
                )
            reversed_ids = [
                op_id for op_id, reverse
                in candidate.orientation_by_operation if reverse
            ]
            axis_label = (
                "{:.0f}".format(candidate.axis_penalty)
                if candidate_sources[source_index] == "FAST"
                else "—"
            )
            is_template = candidate_sources[
                source_index
            ].startswith("template:")
            if is_template:
                verdict += tr("ntemplate_cost_was_not_calculated_the_saved_plan_has")
            details = (
                verdict + "\\n" + tr("status_156979c7") + status +
                tr("npunch_die_profiles_approximate_2d").format(
                    candidate.proxy_tool_penalty
                ) +
                (tr("nreason") + check.first_issue
                 if check and check.first_issue else "") +
                tr("n3d_not_checked")
            )
            values = (
                str(row+1),
                marker,
                "—" if is_template else "{:.2f}".format(
                    candidate.estimated_cost
                ).replace(".", ","),
                "{}/{}".format(
                    check.clear_prefix_steps if check else 0,
                    len(candidate.operation_ids)
                ),
                (candidate_sources[source_index].replace("template: ", tr("template_e69f50ad"), 1)
                 .replace(" (different tooling)", tr("different_tooling")) if is_template
                 else candidate_sources[source_index]),
                candidate.operation_ids[0],
                ", ".join(reversed_ids) if reversed_ids else "—",
                axis_label,
                "{:.0f}".format(
                    candidate.feedback_penalty +
                    candidate.proxy_tool_penalty
                ),
                " → ".join(candidate.operation_ids),
                check.first_issue if check and check.first_issue
                else "—",
            )
            keys = (
                row+1,
                marker_rank,
                (float("inf") if is_template
                 else float(candidate.estimated_cost)),
                (check.clear_prefix_steps if check else 0),
                candidate_sources[source_index],
                candidate.operation_ids[0],
                len(reversed_ids),
                (float(candidate.axis_penalty)
                 if candidate_sources[source_index] == "FAST"
                 else -1.0),
                float(
                    candidate.feedback_penalty +
                    candidate.proxy_tool_penalty
                ),
                values[9],
                values[10],
            )
            for column, (value, sort_key) in enumerate(zip(values, keys)):
                item = _FastSortableItem(value)
                item.setData(QtCore.Qt.UserRole, sort_key)
                item.setToolTip(details)
                if column == 0:
                    item.setData(
                        int(QtCore.Qt.UserRole) + 1, source_index
                    )
                choices.setItem(row, column, item)
        choices.setSortingEnabled(True)
        choices.sortItems(
            previous_sort_column, previous_sort_order
        )
        if screen_report is not None and not ranked_once[0]:
            # Initial row was a provisional FAST default.
            desired = order[0] if order else -1
            ranked_once[0] = True
        else:
            desired = previous if previous >= 0 else (
                order[0] if order else -1
            )
        for row in range(choices.rowCount()):
            cell = choices.item(row, 0)
            if (cell is not None
                    and cell.data(int(QtCore.Qt.UserRole) + 1) == desired):
                choices.selectRow(row)
                break
        choices.resizeRowsToContents()

    legend = QtWidgets.QLabel(
        tr("sampled_2d_sections_clear_unchecked_time_limit_possible_2d")
    )
    legend.setWordWrap(True)
    layout.addWidget(legend)
    layout.addWidget(coarse_status)
    layout.addWidget(show_rejected)
    show_rejected.toggled.connect(
        lambda *_: populate_fast_choices(
            self._last_fast_shortlist_screen_report
        )
    )
    populate_fast_choices()
    layout.addWidget(choices)
    screen_button = QtWidgets.QPushButton(
        tr("check_again_find_more_sequences"), dialog
    )
    screen_button.setObjectName("SMBS_FastShortlist2DScreen")
    set_action_icon(screen_button, "btn_fast_retry.svg")
    layout.addWidget(screen_button)

    def log_template_2d_replay(stage, current_screen):
        # Diagnostic only. An operator-recorded template is
        # NEVER assumed to have passed machine collision tests.
        findings = []
        for idx, source in enumerate(candidate_sources):
            if (not source.startswith("template:")
                    or idx >= len(current_screen.checks)):
                continue
            template_candidate = all_candidates[idx]
            check = current_screen.checks[idx]
            findings.append({
                "candidate_index": idx,
                "source": source,
                "operation_ids": list(
                    template_candidate.operation_ids
                ),
                "orientation_by_operation": (
                    template_candidate.orientations()
                ),
                "2d_status": check.status,
                "sampled_clear_prefix": (
                    check.clear_prefix_steps
                ),
                "total_operations": len(
                    template_candidate.operation_ids
                ),
                "first_issue": check.first_issue,
                "failed_transition": (
                    list(check.failed_transition)
                    if check.failed_transition else None
                ),
                "evidence": (
                    "OPERATOR_RECIPE_2D_ADVISORY_3D_UNVERIFIED"
                ),
            })
        if findings:
            _desktop_debug_event(
                "FAST_TEMPLATE_2D_REPLAY",
                stage=stage,
                current_tooling=dict(current_tools),
                findings=findings,
            )

    def check_fast_shortlist_2d():
        # Start after the native Tasks page is shown; Stage B
        # ranking remains separate from the initial FAST search.
        if (not self._qt_is_valid(dialog)
                or not self._playback_alive()
                or self._fast_result_dialog is not dialog):
            return
        if (self.session is None or
                self.session.controller is not controller or
                tuple(controller.operation_steps) != operations):
            hint.setText(
                tr("2d_the_operation_list_changed_run_fast_again")
            )
            return
        from freecad.bendseq.core.kinematics2d.fast_shortlist_screening import (
            screen_fast_shortlist,
        )
        screen_button.setEnabled(False)
        postprocess_started = time.perf_counter()
        _desktop_debug_event(
            "FAST_SHORTLIST_2D_STARTED",
            candidate_count=len(all_candidates),
            operation_count=len(operations),
            budget_seconds=3.0,
        )
        hint.setText(
            tr("fast_search_finished_a_separate_preliminary_2d_check_is")
        )
        try:
            screen = screen_fast_shortlist(
                self.session.fold_state, operations,
                tuple(all_candidates), self.session.panel_vertices_xy,
                self.tooling_setup,
                backgauge_model=self.backgauge_model,
                budget_seconds=3.0,
                transition_cache=screen_cache,
            )
            _desktop_debug_event(
                "FAST_SHORTLIST_2D_SCREEN_INITIAL",
                report=screen.to_dict(),
            )
            log_template_2d_replay("INITIAL", screen)
            side_report = None
            if not forced_sides_done[0]:
                from freecad.bendseq.core.kinematics2d.fast_multiside_feedback import (
                    search_all_outer_sides,
                )
                # The complete unfolded outer contour is authoritative.
                # Panel hulls / BBoxes are not real exterior sides.
                outer_outline = getattr(
                    self.session.panel_build,
                    "outline_vertices_xy", (),
                )
                outer_cad_edges = getattr(
                    self.session.panel_build,
                    "outline_edge_polylines_xy", (),
                )
                side_report = search_all_outer_sides(
                    self.session.fold_state, operations,
                    tuple(all_candidates), outer_outline,
                    self.session.panel_vertices_xy,
                    outer_edge_polylines_xy=outer_cad_edges,
                    fixed_orientations=pinned,
                    weights=self._selected_operation_weights().to_dict(),
                    backgauge_model=self.backgauge_model,
                    screen=screen,
                    tooling_setup=self.tooling_setup,
                    budget_seconds=2.5,
                )
                forced_sides_done[0] = True
                _desktop_debug_event(
                    "FAST_FORCED_ALL_SIDES_RESULT",
                    report=side_report.to_dict(),
                )
                for found in side_report.new_candidates:
                    all_candidates.append(found.candidate)
                    side_display = {
                        "LEFT": tr("left"),
                        "RIGHT": tr("right"),
                        "TOP": tr("above"),
                        "BOTTOM": tr("below"),
                    }.get(
                        found.side_name,
                        found.side_name.replace("SIDE_", tr("side")),
                    )
                    candidate_sources.append(
                        side_display + (
                            "" if found.axis_aligned
                            else tr("approximate_orientation")
                        )
                    )
                if side_report.new_candidates:
                    # Give novel side starts the first chance to
                    # use remaining Stage B sample budget.
                    side_begin = len(all_candidates) - len(
                        side_report.new_candidates
                    )
                    screen = screen_fast_shortlist(
                        self.session.fold_state, operations,
                        tuple(all_candidates),
                        self.session.panel_vertices_xy,
                        self.tooling_setup,
                        backgauge_model=self.backgauge_model,
                        budget_seconds=3.0,
                        transition_cache=screen_cache,
                        priority_candidate_indices=range(
                            side_begin, len(all_candidates)
                        ),
                    )
            # Real selected-tool profiles have now been sampled
            # by Stage B. Before generating yet more variants,
            # restart FAST under STRICT *state-specific* 2D
            # punch/die penetration exclusions. This never
            # forbids a whole bend or claims physical 3D proof.
            from freecad.bendseq.core.kinematics2d.fast_collision_gate import (
                rerun_fast_avoiding_tool_collisions,
            )
            coarse_rerun = rerun_fast_avoiding_tool_collisions(
                self.session.fold_state, operations,
                tuple(all_candidates),
                self.session.panel_vertices_xy, screen,
                weights=self._selected_operation_weights().to_dict(),
                backgauge_model=self.backgauge_model,
                fixed_orientations=pinned,
                tooling_setup=self.tooling_setup,
                limit_seconds=1.5,
                max_candidates=8,
            )
            _desktop_debug_event(
                "FAST_COARSE_TOOL_RERUN",
                report=coarse_rerun.to_dict(),
            )
            if coarse_rerun.candidates:
                coarse_begin = len(all_candidates)
                for candidate in coarse_rerun.candidates:
                    all_candidates.append(candidate)
                    candidate_sources.append(
                        tr("without_known_2d_intersections")
                    )
                screen = screen_fast_shortlist(
                    self.session.fold_state, operations,
                    tuple(all_candidates),
                    self.session.panel_vertices_xy,
                    self.tooling_setup,
                    backgauge_model=self.backgauge_model,
                    budget_seconds=3.0,
                    transition_cache=screen_cache,
                    priority_candidate_indices=range(
                        coarse_begin, len(all_candidates)
                    ),
                )
            # Next, retry the problematic bend with opposite
            # 0/180 orientations, preserving manual pins.
            # At most three rounds per result dialog.
            from freecad.bendseq.core.kinematics2d.fast_collision_gate import (
                coarse_tool_gate,
            )
            current_gate = coarse_tool_gate(screen)
            _desktop_debug_event(
                "FAST_COARSE_TOOL_GATE_INITIAL",
                report=current_gate.to_dict(),
            )
            feedback_report = None
            # NO_TOOLING and wholly indeterminate sample passes
            # provide no collision evidence. Do not consume
            # limited feedback search rounds on those cases.
            has_feedback = any(
                check.failed_transition is not None
                for check in screen.checks
            )
            if feedback_rounds[0] < 3 and has_feedback:
                from freecad.bendseq.core.kinematics2d.fast_multiside_feedback import (
                    search_feedback_recovery,
                )
                feedback_report = search_feedback_recovery(
                    self.session.fold_state, operations,
                    tuple(all_candidates),
                    self.session.panel_vertices_xy,
                    screen,
                    coarse_gate=current_gate,
                    fixed_orientations=pinned,
                    weights=self._selected_operation_weights().to_dict(),
                    tooling_setup=self.tooling_setup,
                    backgauge_model=self.backgauge_model,
                    budget_seconds=1.5,
                    max_cases=8,
                )
                feedback_rounds[0] += 1
                _desktop_debug_event(
                    "FAST_FEEDBACK_RECOVERY_RESULT",
                    round=feedback_rounds[0],
                    report=feedback_report.to_dict(),
                )
                if feedback_report.new_candidates:
                    feedback_begin = len(all_candidates)
                    for found in feedback_report.new_candidates:
                        all_candidates.append(found.candidate)
                        flipped_ids = found.side_name.replace(
                            "FLIP_", ""
                        ).split("+")
                        candidate_flags = (
                            found.candidate.orientations()
                        )
                        candidate_sources.append(
                            tr("change") + ", ".join(
                                operation + " → " +
                                ("180°" if candidate_flags.get(
                                    operation, False
                                ) else "0°")
                                for operation in flipped_ids
                            )
                        )
                    screen = screen_fast_shortlist(
                        self.session.fold_state, operations,
                        tuple(all_candidates),
                        self.session.panel_vertices_xy,
                        self.tooling_setup,
                        backgauge_model=self.backgauge_model,
                        budget_seconds=3.0,
                        transition_cache=screen_cache,
                        priority_candidate_indices=range(
                            feedback_begin, len(all_candidates)
                        ),
                    )
            final_gate = coarse_tool_gate(screen)
            _desktop_debug_event(
                "FAST_COARSE_TOOL_GATE_FINAL",
                report=final_gate.to_dict(),
                excluded_rows=sum(
                    item.failed_transition in set(
                        final_gate.forbidden_transitions
                    ) for item in screen.checks
                ),
            )
            # The Stage-B shortlist can detect B01/P11 even
            # when the FAST beam's best proxy candidate was clear.
            # Diagnose those exact failed transitions in all four
            # legacy 2.5D presentations, without accepting a
            # reversed signed punch face as a feasible setup.
            try:
                from freecad.bendseq.core.kinematics2d.fast_proxy_tool_screen import (
                    diagnose_shortlist_obstructions_25d,
                )
                orientation_study = diagnose_shortlist_obstructions_25d(
                    self.session.fold_state, self.session.panel_vertices_xy,
                    operations, screen, self.tooling_setup,
                    max_transitions=5, budget_seconds=1.5,
                )
                _desktop_debug_event(
                    "FAST_25D_ORIENTATION_STAGE_B_DIAGNOSTIC",
                    report=orientation_study,
                )
            except Exception as study_exc:
                _desktop_debug_event(
                    "FAST_25D_ORIENTATION_STAGE_B_ERROR",
                    error=type(study_exc).__name__ + ":" + str(study_exc),
                    traceback=traceback.format_exc(),
                )
            self._last_fast_shortlist_screen_report = screen
            postprocess_elapsed = (
                time.perf_counter() - postprocess_started
            )
            _desktop_debug_event(
                "FAST_SHORTLIST_2D_SCREEN", report=screen.to_dict()
            )
            log_template_2d_replay("FINAL", screen)
            clear = sum(entry.status.startswith("SAMPLED_2D_TOOLS") for entry in screen.checks)
            blocked = sum(entry.status in ("POTENTIAL_2D_INTERFERENCE", "STATIC_TOOLING_BLOCK")
                          for entry in screen.checks)
            self._set_task_result(
                "FAST", "warning" if blocked or clear < len(all_candidates) else "done",
                tr("preliminary_2d_check_finished_sequences", count=len(all_candidates)),
                tr("no_issues_found_in_2d_obstructions_inconclusive",
                   clear=clear, blocked=blocked, unknown=len(all_candidates) - clear - blocked)
                + "\n" + fast_details,
            )
            _desktop_debug_event(
                "FAST_POSTPROCESS_SUMMARY",
                fast_seconds=report.elapsed_seconds,
                additional_seconds=postprocess_elapsed,
                total_seconds=report.elapsed_seconds +
                              postprocess_elapsed,
                candidate_count=len(all_candidates),
                preliminary_clear=sum(
                    entry.status.startswith("SAMPLED_2D_TOOLS")
                    for entry in screen.checks
                ),
                preliminary_obstructions=sum(
                    entry.status in (
                        "POTENTIAL_2D_INTERFERENCE",
                        "STATIC_TOOLING_BLOCK")
                    for entry in screen.checks
                ),
                unverified=sum(
                    not entry.status.startswith("SAMPLED_2D_TOOLS")
                    and entry.status not in (
                        "POTENTIAL_2D_INTERFERENCE",
                        "STATIC_TOOLING_BLOCK")
                    for entry in screen.checks
                ),
            )
            if not self._qt_is_valid(choices):
                return
            populate_fast_choices(screen)
            clear = sum(
                entry.status.startswith("SAMPLED_2D_TOOLS")
                for entry in screen.checks
            )
            interferences = sum(
                entry.status == "POTENTIAL_2D_INTERFERENCE"
                for entry in screen.checks
            )
            hint.setText(
                tr("fast_s_additional_stages_s_last_2d_s_probes")
                .format(
                    report.elapsed_seconds, postprocess_elapsed,
                    screen.elapsed_seconds,
                    screen.actual_probes, screen.cache_hits,
                    clear, interferences,
                    len(side_report.side_findings) if side_report is not None
                    else tr("unchanged"),
                    sum(item.get("status") not in (
                        "BUDGET_EXCEEDED", "REUSED_EQUIVALENT_START",
                        "NO_FIRST_BEND_AVAILABLE")
                        for item in side_report.side_findings)
                    if side_report is not None else tr("unchanged"),
                    sum(item.get("status") == "REUSED_EQUIVALENT_START"
                        for item in side_report.side_findings)
                    if side_report is not None else tr("unchanged"),
                    sum(item.get("status") == "BUDGET_EXCEEDED"
                        for item in side_report.side_findings)
                    if side_report is not None else tr("unchanged"),
                    len(coarse_rerun.candidates),
                    (len(feedback_report.new_candidates)
                     if feedback_report is not None else 0),
                    len(final_gate.forbidden_transitions),
                    sum(
                        item.failed_transition in set(
                            final_gate.forbidden_transitions
                        ) for item in screen.checks
                    ),
                    len(all_candidates),
                    choices.rowCount(),
                )
            )
        except Exception as exc:
            _desktop_debug_event(
                "FAST_SHORTLIST_2D_ERROR",
                error=type(exc).__name__ + ":" + str(exc),
                traceback=traceback.format_exc(),
            )
            if self._playback_alive():
                self._set_task_result("FAST", "warning", tr("the_2d_check_failed"), str(exc))
            if self._qt_is_valid(hint):
                hint.setText(
                    tr("2d_check_unavailable_fast_candidates_remain_unverified")
                    .format(str(exc))
                )
        finally:
            if self._qt_is_valid(screen_button):
                screen_button.setEnabled(True)

    screen_button.clicked.connect(check_fast_shortlist_2d)
    buttons = QtWidgets.QDialogButtonBox(
        QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
        dialog,
    )
    buttons.button(QtWidgets.QDialogButtonBox.Ok).setText(
        tr("apply_unverified_sequence")
    )
    buttons.button(QtWidgets.QDialogButtonBox.Cancel).setText(tr("close"))
    set_action_icon(buttons.button(QtWidgets.QDialogButtonBox.Ok), "btn_apply_unverified.svg")
    set_action_icon(buttons.button(QtWidgets.QDialogButtonBox.Cancel), "btn_dialog_cancel.svg")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)

    def on_finished(result):
        # A sorted row is NOT its original candidate
        # index. Read stable index from column 0 UserRole + 1
        # before Qt destroys the nonblocking result dialog.
        index = (
            selected_source_index()
            if self._qt_is_valid(choices) else -1
        )
        selected_item = (
            choices.item(choices.currentRow(), 0)
            if self._qt_is_valid(choices)
            and choices.currentRow() >= 0 else None
        )
        visible_number = (
            int(selected_item.text())
            if selected_item is not None else index + 1
        )
        self._fast_result_dialog = None
        _desktop_debug_event(
            "FAST_RESULT_DIALOG_FINISHED",
            accepted=bool(result == QtWidgets.QDialog.Accepted),
            selected_index=index,
            workspace_alive=self._playback_alive(),
        )
        if (result != QtWidgets.QDialog.Accepted
                or not 0 <= index < len(all_candidates)):
            return
        selected = all_candidates[index]
        # Apply AFTER the native dialog closes and FreeCAD
        # finishes its overlay/task bookkeeping.
        QtCore.QTimer.singleShot(
            0, lambda: self._apply_fast_sequence_candidate(
                selected, controller, operations, pinned, index,
                visible_number,
            )
        )

    dialog.finished.connect(on_finished)
    self._fast_result_dialog = dialog
    _desktop_debug_event("FAST_RESULT_DIALOG_OPENED")
    embed_task_dialog(
        self, dialog, tr("fast_candidate_sequences_unverified"),
        "fast_results", add_close_button=False,
    )
    # Separate bounded Stage B from the combinatorial search.
    QtCore.QTimer.singleShot(0, check_fast_shortlist_2d)


def apply_candidate(
        self, selected, controller, operations, pinned, index,
        visible_number=None, *, _error):
    """Commit a shortlist candidate outside the Qt dialog loop."""
    if not self._playback_alive():
        _desktop_debug_event(
            "FAST_APPLY_SKIPPED", reason="workspace_destroyed"
        )
        return
    required_widgets = (
        self.operations, self.status, self.tooling_status,
        self._flat_view, self._task_stack,
    )
    if not all(self._qt_is_valid(w) for w in required_widgets):
        _desktop_debug_event(
            "FAST_APPLY_SKIPPED", reason="task_widgets_destroyed",
            qt_state=self._qt_debug_state(),
        )
        return
    if (self.session is None
            or self.session.controller is not controller
            or not self.session.can_reorder()
            or tuple(controller.operation_steps) != operations):
        self.status.setText(
            tr("fast_part_or_operations_changed_run_the_search_again")
        )
        return
    original_order = tuple(self.session.bend_order)
    old_operation_orientation = dict(
        self._manual_operation_orientation_overrides
    )
    old_bend_orientation = dict(self._manual_orientation_overrides)
    old_advisory = set(self._fast_advisory_orientation_keys)
    _desktop_debug_event(
        "FAST_APPLY_STARTED",
        selected=selected.to_dict(), qt_state=self._qt_debug_state(),
    )
    try:
        if controller.has_stages:
            controller.reorder_operations(selected.operation_ids)
        else:
            self.session.set_bend_order(selected.operation_ids)
        orientation = selected.orientations()
        self._manual_orientation_overrides = {
            step.bend_id: orientation[step.operation_id]
            for step in operations if step.kind == "SINGLE"
        }
        self._manual_operation_orientation_overrides = {
            step.operation_id: orientation[step.operation_id]
            for step in operations if step.kind != "SINGLE"
        }
        self._fast_advisory_orientation_keys = (
            set(selected.operation_ids) - set(pinned)
        )
        self.session.active_bend_index = (
            self.session.controller.active_index
        )
        # Updating a whole operation table synchronously
        # creates a heavy multi-bend CAD gauge preview; defer
        # that calculation until the next normal UI refresh.
        self._fast_apply_skip_table_gauge = True
        try:
            self._on_staged_plan_changed(
                tr("fast_unverified_candidate_applied_a_separate_physical_check_is", number=(
                    visible_number if visible_number is not None
                    else index + 1
                )),
                fast_apply=True,
            )
        finally:
            self._fast_apply_skip_table_gauge = False
        # If the normal 3D redraw already computed the new
        # automatic CAD-gauge envelopes, their cached values
        # are cheap to place back into the information table.
        # Never force a second expensive gauge computation
        # as part of the FAST dialog commit.
        cache = self._machine_gauge_envelope_cache
        if (self._playback_alive()
                and self._qt_is_valid(self.operations)
                and cache is not None
                and cache[0][1] == tuple(self.session.bend_order)):
            self._update_operations_visual_state()
        _, details, _ = self._task_results["FAST"]
        self._set_task_result(
            "FAST", "done", tr("bend_sequence_applied"),
            tr("sequence_d3eaa949", order=" → ".join(selected.operation_ids)) + "\n" + details,
        )
        _desktop_debug_event(
            "FAST_CANDIDATE_APPLIED",
            selected=selected.to_dict(),
            evidence="UNVERIFIED_3D_NOT_CHECKED",
        )
    except Exception as exc:
        if not self._playback_alive():
            # FreeCAD/Qt has destroyed the host: NEVER touch
            # labels, dialog, timer or native task controls now.
            _desktop_debug_event(
                "FAST_APPLY_HOST_DESTROYED",
                error=str(exc), traceback=traceback.format_exc(),
            )
            return
        try:
            if controller.has_stages:
                controller.reorder_operations(
                    [step.operation_id for step in operations]
                )
            else:
                self.session.set_bend_order(original_order)
        except Exception:
            _error("FAST rollback failed: " + traceback.format_exc())
        self._manual_operation_orientation_overrides = (
            old_operation_orientation
        )
        self._manual_orientation_overrides = old_bend_orientation
        self._fast_advisory_orientation_keys = old_advisory
        if self._qt_is_valid(self.status):
            self.status.setText(
                tr("fast_candidate_could_not_be_applied", error=exc)
            )
        self._set_task_result("FAST", "error", tr("sequence_could_not_be_applied"), str(exc))
        _error("FAST apply failed: " + traceback.format_exc())
