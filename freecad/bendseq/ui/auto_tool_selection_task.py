"""Native contextual shortlist with bounded FAST/2D review and local diagnostics."""
from dataclasses import replace
from math import dist
from queue import Queue, Empty
from threading import Event, Thread
from uuid import uuid4
import traceback

from freecad.bendseq.core.geometry_backend.io.tooling_library import ToolingLibrary
from freecad.bendseq.core.kinematics2d.auto_tool_selection import BendRequirement
from freecad.bendseq.core.kinematics2d.auto_tool_apply import pinned_orientations
from freecad.bendseq.core.kinematics2d.auto_tool_fast_review import (
    NEEDS_3D_REVIEW, SAMPLED_CLEAR,
)
from freecad.bendseq.core.kinematics2d.bending_technology import TechnologyInputs
from freecad.bendseq.core.kinematics2d.developer_debug_log import debug_event
from freecad.bendseq.core.kinematics2d.shared_strokes import stroke_axis
from freecad.bendseq.core.kinematics2d.tooling_assembly import ToolAssembly
from freecad.bendseq.ui.localization import tr


PAIR_FAST_BUDGET_S = 30.0
PAIR_FAST_BUDGET_MIN_S = 5
PAIR_SCREEN_BUDGET_S = 5.0
TOTAL_REVIEW_BUDGET_S = 180.0


def _clamp_fast_pair_budget_seconds(value):
    """Keep the per-pair budget within the FAST engine's supported range."""
    try:
        seconds = int(float(value))
    except (TypeError, ValueError, OverflowError):
        seconds = int(PAIR_FAST_BUDGET_S)
    return max(PAIR_FAST_BUDGET_MIN_S, min(int(PAIR_FAST_BUDGET_S), seconds))


def native_mesh_candidate_accepted(report, expected_operations):
    """Require complete sampled tool + machine-frame evidence before FAST activation."""
    if not isinstance(report, dict):
        return False, "MESH_REPORT_MISSING"
    expected = tuple(str(value) for value in expected_operations)
    completed = tuple(str(value) for value in report.get("completed", ()))
    if completed != expected or report.get("pending"):
        return False, "MESH_SEQUENCE_INCOMPLETE"
    if report.get("reason"):
        return False, "MESH_CHECK_ERROR_OR_BUDGET"
    if report.get("findings"):
        return False, "MESH_COLLISION_FOUND"
    if report.get("unresolved"):
        return False, "MESH_COLLISION_UNRESOLVED"
    if report.get("conditional_findings"):
        return False, "MESH_CONDITIONAL_OVERLAP"
    if int(report.get("samples", 0) or 0) <= 0:
        return False, "MESH_NO_SAMPLES"
    if report.get("native_machine_scene_checked") is not True:
        return False, "MACHINE_FRAME_CHECK_NOT_RUN"
    unavailable = set(report.get("machine_scene_unchecked", ()) or ())
    required = {"MACHINE_BODY_CAD_UNAVAILABLE", "CLAMPS_NOT_CONFIGURED"}
    if unavailable & required:
        return False, "MACHINE_FRAME_OR_CLAMPS_UNAVAILABLE"
    return True, "SAMPLED_NATIVE_MACHINE_SCENE_CLEAR"


def _snapshot(workspace):
    session = workspace.session
    if session is None:
        raise ValueError(tr("auto_tool_stale"))
    if session.station_draft is not None and session.station_draft.stations:
        raise ValueError(tr("auto_station_single_blocked"))
    bends = session.fold_state.bends
    requirements = tuple(BendRequirement(bid, dist(*bends[bid].axis_xyz),
                         session.local_bend_dimensions_mm.get(bid),
                         getattr(bends[bid].bend_zone, "thickness_mm", None),
                         bends[bid].angle_deg)
                         for bid in session.canonical_order)
    if session.controller.has_stages:
        # Separate pre-bend/finish operations share their physical bend length.
        span = max(b.length_mm for b in requirements)
    else:
        strokes = workspace._continuous_tool_strokes(workspace._tool_assembly_order())
        span = max(dist(*stroke_axis(group, bends)) for group in strokes)
    catalog = ToolingLibrary(workspace.tool_library.library_root).list_tools()
    clamps = workspace._current_clamp_config()
    # Prefer the actual clamp spans already loaded with the press-brake model.
    # This is the same source used by the bend-information/segment preview;
    # it avoids asking the operator to re-enter machine clamp positions.
    if not clamps.centres_mm:
        machine = getattr(getattr(workspace, "_preview_3d", None), "_machine", None)
        clamp_spans = tuple(getattr(machine, "clamp_spans", ()) or ())
        if clamp_spans:
            centres = tuple(sorted(
                (float(left) + float(right)) / 2.0 for left, right in clamp_spans
            ))
            if centres:
                clamps = replace(clamps, positions_mm=centres)
                debug_event("AUTO_TOOL_CLAMPS_FROM_MACHINE", centres_mm=centres)
    # File changes may not alter the parsed sidecar metadata. Record source
    # and sidecar stat identity to invalidate stale candidates before reuse.
    def stamp(path):
        if path is None:
            return None
        info = path.stat()
        return (str(path), info.st_size, info.st_mtime_ns)
    def profile_stamp(tool):
        path = workspace.tool_library.profile_path(tool.tool_id, tool.kind)
        return stamp(path) if path.is_file() else (str(path), None, None)
    files = tuple((stamp(tool.fcstd_path), stamp(tool.sidecar_path), profile_stamp(tool))
                  for tool in catalog.all_tools())
    from freecad.bendseq.ui.mesh_preferences import mesh_defaults
    return (session, requirements, span, catalog, clamps,
            tuple(session.bend_order), tuple(session.controller.operation_steps),
            tuple(sorted(workspace._manual_operation_orientation_overrides.items())),
            tuple(sorted(workspace._manual_orientation_overrides.items())),
            tuple(sorted(workspace._fast_advisory_orientation_keys)),
            tuple(sorted(workspace._selected_operation_weights().to_dict().items())),
            repr(workspace.backgauge_model), files, repr(workspace.cycle_config),
            bool(workspace.tooling_setup.allow_end_zone_collision),
            float(workspace.tooling_setup.end_zone_length_mm), tuple(mesh_defaults()),
            workspace._current_native_tooling_identity(),
            bool(workspace.tooling_setup.match_active_bend_length))


def show_operation_auto_tool_selection(
    workspace, qt, embed, tool_kind, *, seed_candidates=(), fallback_reason=None,
    ignore_segments=False,
):
    """Run FAST's independent AUTO assignment workflow from the existing button."""
    QtCore, _, widgets = qt()
    # Search status and result selection live in the existing Simulation task
    # page, immediately below the operation table. No modal, oversized chooser.
    dialog = widgets.QWidget(workspace)
    dialog.setObjectName("SMBS_AutoToolingInlineResults")
    layout = widgets.QVBoxLayout(dialog)
    layout.setContentsMargins(2, 2, 2, 2)
    layout.setSpacing(3)
    status_row = widgets.QWidget(dialog)
    status_layout = widgets.QHBoxLayout(status_row)
    status_layout.setContentsMargins(0, 0, 0, 0)
    status_layout.setSpacing(6)
    progress = widgets.QLabel(tr("auto_tool_searching"))
    progress.setWordWrap(True)
    progress.setMaximumHeight(34)
    status_layout.addWidget(progress, 1)
    stop = widgets.QPushButton(tr("auto_tool_stop"))
    stop.setEnabled(False)
    status_layout.addWidget(stop)
    close_button = widgets.QPushButton(tr("close"))
    status_layout.addWidget(close_button)
    layout.addWidget(status_row)
    result_row = widgets.QWidget(dialog)
    result_layout = widgets.QHBoxLayout(result_row)
    result_layout.setContentsMargins(0, 0, 0, 0)
    result_layout.setSpacing(6)
    selector = widgets.QComboBox(result_row)
    selector.setObjectName("SMBS_AutoToolingResultRow")
    selector.setMinimumWidth(240)
    selector.setMaximumWidth(460)
    result_layout.addWidget(selector, 0)
    weights_label = widgets.QLabel()
    weights_label.setWordWrap(False)
    weights_label.setMaximumWidth(420)
    result_layout.addWidget(weights_label, 1)
    apply_button = widgets.QPushButton("Apply selected")
    apply_button.hide()  # Variants activate directly from the selector.
    result_layout.addWidget(apply_button)
    layout.addWidget(result_row)
    details = widgets.QPlainTextEdit(dialog)
    details.setObjectName("SMBS_AutoToolingResultDetails")
    details.setReadOnly(True)
    details.setMaximumHeight(210)
    details.setPlaceholderText("Select a result to inspect sequence, tooling changes and score.")
    layout.addWidget(details)
    details.hide()
    result_row.hide()
    playback_layout = getattr(workspace, "_simulation_playback_layout", None)
    if playback_layout is None:
        raise RuntimeError("The Simulation task page does not expose its inline results slot.")
    table_index = playback_layout.indexOf(workspace.operations)
    if table_index < 0:
        raise RuntimeError("The live operation table is not attached to the Simulation task page.")
    previous_panel = getattr(workspace, "_auto_tool_selection_panel", None)
    if previous_panel is not None:
        playback_layout.removeWidget(previous_panel)
        previous_panel.deleteLater()
    playback_layout.insertWidget(table_index + 1, dialog, 0)
    workspace._auto_tool_selection_panel = dialog
    stack = getattr(workspace, "_task_stack", None)
    page = getattr(workspace, "_page_simulation", None)
    if stack is not None and page is not None and stack.indexOf(page) >= 0:
        stack.setCurrentWidget(page)
    state = {"closed": False, "cancel": Event(), "queue": Queue(), "timer": None,
             "snapshot": None, "run_id": uuid4().hex, "live_assignment_mutated": False,
             "selection_ready": False, "prepared_result": None,
             "populating": False, "applying": False, "active_index": None}

    def log(event, **data):
        debug_event("AUTO_TOOL_PER_OPERATION_" + event, run_id=state["run_id"], **data)

    def close(*_):
        state["closed"] = True
        state["cancel"].set()
        timer = state.get("timer")
        if timer is not None and timer.isActive():
            timer.stop()

    def close_panel():
        close()
        panel_layout = getattr(workspace, "_simulation_playback_layout", None)
        if panel_layout is not None:
            panel_layout.removeWidget(dialog)
        if getattr(workspace, "_auto_tool_selection_panel", None) is dialog:
            workspace._auto_tool_selection_panel = None
        dialog.deleteLater()

    def finish(message, outcome):
        timer = state.get("timer")
        if timer is not None and timer.isActive():
            timer.stop()
        progress.setText(str(message))
        stop.setEnabled(False)
        apply_button.setEnabled(False)
        close_button.setText(tr("close"))
        log("FINISHED", outcome=outcome)

    def fail(message, exc=None):
        if exc is not None:
            log("ERROR", error=str(exc), traceback=traceback.format_exc())
        finish(message, "ERROR" if exc is not None else "BLOCKED")

    def snapshot_is_current():
        current = _snapshot(workspace)
        previous = state["snapshot"]
        return (
            previous is not None and current[0] is previous[0]
            and current[1:] == previous[1:]
            and workspace.session is not None
            and workspace.session.can_reorder()
            and not workspace._task_progress_busy
            and not workspace.timer.isActive() and not workspace.playing
        )

    def restore_base_selection():
        """Restore the exact pre-search order, orientation and tooling before switching variants."""
        if not state.get("live_assignment_mutated"):
            return
        session = workspace.session
        if session is None or session.controller is None:
            raise RuntimeError("The simulation session disappeared while switching variants.")
        from freecad.bendseq.core.kinematics2d.fast_bfm_beam_search import FastCandidate
        snapshot = state["snapshot"]
        operations = tuple(state["operations"])
        original_ids = tuple(operation.operation_id for operation in operations)
        original_order = tuple(snapshot[5])
        controller = session.controller
        # Return the controller to the original operation order first. The
        # normal FAST apply path then restores its dependent UI and orientation.
        if controller.has_stages:
            controller.reorder_operations(original_ids)
        else:
            session.set_bend_order(original_order)
        original_operation_orientations = dict(snapshot[7])
        original_bend_orientations = dict(snapshot[8])
        orientations = {
            operation.operation_id: bool(
                original_operation_orientations.get(
                    operation.operation_id,
                    original_bend_orientations.get(operation.bend_id, False),
                )
            )
            for operation in operations
        }
        restore_candidate = FastCandidate(
            operation_ids=original_ids,
            orientation_by_operation=tuple(sorted(orientations.items())),
            estimated_cost=0.0,
            proximity_risk=0.0,
        )
        if workspace._apply_fast_sequence_candidate(
            restore_candidate, controller, operations, state["pinned"], 0,
        ) is not True:
            raise RuntimeError("Could not restore the original sequence before switching variants.")
        workspace._manual_operation_orientation_overrides = original_operation_orientations
        workspace._manual_orientation_overrides = original_bend_orientations
        workspace._fast_advisory_orientation_keys = set(snapshot[9])
        from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
            BendToolAssignmentBook,
        )
        workspace.session.tool_assignments = BendToolAssignmentBook.from_dict(
            state["book_snapshot"]
        )
        workspace.press_cycle = None
        workspace._press_cycle_tool_assignment_signature = None
        cycle = workspace._ensure_press_cycle_controller()
        if cycle is None or len(getattr(cycle, "operation_setup", ())) != len(operations):
            raise RuntimeError("Could not restore the original per-operation tooling cycle.")
        workspace._update_operation_tooling_columns()
        workspace._update_tooling_status_label()
        workspace.draw()
        state["live_assignment_mutated"] = False
        state["sequence_applied"] = False
        state["active_index"] = None
        log("ORIGINAL_PLAN_RESTORED_FOR_VARIANT_SWITCH")

    def start():
        try:
            if (workspace.session is None or workspace._task_progress_busy
                    or workspace.timer.isActive() or workspace.playing
                    or not workspace.session.can_reorder()):
                raise ValueError(tr("auto_tool_stale"))
            log("BUDGETS", pair_fast_budget_s=PAIR_FAST_BUDGET_S,
                pair_fast_budget_min_s=PAIR_FAST_BUDGET_MIN_S,
                pair_screen_budget_s=PAIR_SCREEN_BUDGET_S,
                total_review_budget_s=TOTAL_REVIEW_BUDGET_S,
                inventory_budget_s_per_operation=3.0)
            # Ensure the authoritative assignment book exists and has one row
            # for every stable operation ID before inventory generation.
            workspace._ensure_press_cycle_controller()
            snap = _snapshot(workspace)
            state["snapshot"] = snap
            operations = tuple(snap[6])
            book = getattr(workspace.session, "tool_assignments", None)
            if book is None:
                raise ValueError("The operation tooling assignment table is unavailable.")
            book.reconcile(operations)
            if len(book) != len(operations):
                raise ValueError("The tooling assignment table does not cover every FAST operation.")
            if not snap[4].centres_mm:
                raise ValueError(
                    "Automatic per-bend tooling selection requires known clamp positions."
                )
            profiles = {}
            for tool in snap[3].all_tools():
                kind = str(tool.kind).lower()
                try:
                    profiles[(kind, tool.tool_id)] = workspace.tool_library.load_tool(
                        tool.tool_id,
                        tool_kind.PUNCH if kind == "punch" else tool_kind.DIE,
                        use_cache=False,
                    )
                except Exception as profile_error:
                    log("PROFILE_UNAVAILABLE", tool_id=tool.tool_id,
                        kind=kind, error=str(profile_error))
            continuous_lengths = {}
            continuous_mode = (
                "VIRTUAL_ACTIVE_BEND" if ignore_segments and snap[-1] else "PHYSICAL"
            )
            if ignore_segments:
                from freecad.bendseq.core.kinematics2d.native_tool_loader import (
                    load_native_punch, load_native_die,
                )
                if snap[-1]:
                    for tool in snap[3].all_tools():
                        loaded = (
                            load_native_punch(
                                tool.fcstd_path, library_root=snap[3].library_root,
                                virtual_length_mm=float(snap[2]),
                                tool_length_mode="ACTIVE_BEND_LENGTH",
                            ) if tool.kind == "punch" else
                            load_native_die(
                                tool.fcstd_path, library_root=snap[3].library_root,
                                virtual_length_mm=float(snap[2]),
                                tool_length_mode="ACTIVE_BEND_LENGTH",
                            )
                        )
                        continuous_lengths[(tool.kind, tool.tool_id)] = float(snap[2])
                        log("VIRTUAL_TOOL_LENGTH_VALIDATED", tool_id=tool.tool_id,
                            kind=tool.kind, source_length_mm=loaded.source_length_mm,
                            source_span_xm=list(loaded.span_xm),
                            planning_length_mm=float(snap[2]),
                            source_fcstd=str(tool.fcstd_path))
                else:
                    from freecad.bendseq.core.kinematics2d.verified_tool_spans import span_from_native_shape
                    for tool in snap[3].all_tools():
                        loaded = (
                            load_native_punch(tool.fcstd_path, library_root=snap[3].library_root)
                            if tool.kind == "punch" else
                            load_native_die(tool.fcstd_path, library_root=snap[3].library_root)
                        )
                        span = span_from_native_shape(loaded, tool.kind.upper())
                        measured_length = float(span[1] - span[0])
                        continuous_lengths[(tool.kind, tool.tool_id)] = measured_length
                        log("PHYSICAL_TOOL_LENGTH_MEASURED",
                            tool_id=tool.tool_id, kind=tool.kind,
                            source_fcstd=str(tool.fcstd_path),
                            source_cad_length_mm=float(loaded.source_length_mm),
                            loader_length_mm=float(loaded.length_mm),
                            measured_length_mm=measured_length,
                            span_xm=list(span))
            from freecad.bendseq.core.kinematics2d.operation_tool_candidate_inventory import (
                build_operation_candidate_inventory,
            )
            from freecad.bendseq.core.kinematics2d.auto_tool_fast_review import (
                optimize_and_review_operation_tooling,
            )
            pinned = pinned_orientations(
                operations, dict(snap[7]), dict(snap[8]), set(snap[9])
            )
            requirements_by_bend = {item.bend_id: item for item in snap[1]}
            assignment_snapshot = book.to_dict()
            cancel = state["cancel"]
            state["profiles"] = profiles
            state["book_snapshot"] = assignment_snapshot
            state["operations"] = operations
            state["pinned"] = pinned
            state["optimizer"] = optimize_and_review_operation_tooling
            catalog, clamps = snap[3], snap[4]
            technology = TechnologyInputs(None, None)
            progress.setText("Preparing a separate punch/die shortlist for each operation…")
            stop.setEnabled(True)
            def worker():
                try:
                    inventory = build_operation_candidate_inventory(
                        catalog, operations, requirements_by_bend, book, clamps,
                        technology_inputs=technology,
                        ignore_segments=bool(ignore_segments),
                        continuous_lengths=continuous_lengths,
                        continuous_length_mode=continuous_mode,
                        punch_orientation_defaults={
                            tool_id: bool(profile.punch_reversed)
                            for (kind, tool_id), profile in profiles.items()
                            if kind == "punch"
                        },
                        # Preserve at least one candidate per library die.
                        # Search the full punch/die inventory rather than a
                        # fixed first-N pair window.
                        max_candidates_per_operation=max(10, len(catalog.dies) * 2),
                        max_pairs_per_operation=max(
                            250, len(catalog.punches) * len(catalog.dies)
                        ),
                        budget_s_per_operation=4.0,
                        cancelled=cancel.is_set,
                        trace=lambda event, **data: debug_event(
                            "AUTO_TOOL_PER_OPERATION_" + event,
                            run_id=state["run_id"], **data,
                        ),
                    )
                    state["queue"].put(("inventory", inventory, None))
                except Exception as exc:
                    state["queue"].put(("inventory", None, (str(exc), traceback.format_exc())))
            Thread(target=worker, daemon=True, name="BendSeqPerOperationInventory").start()
            state["timer"].start()
            log("INVENTORY_STARTED", operation_count=len(operations),
                auto_count=sum(not book.get(op.operation_id).is_manual for op in operations),
                manual_count=sum(book.get(op.operation_id).is_manual for op in operations),
                tool_count=len(catalog.all_tools()), ignore_segments=bool(ignore_segments))
        except Exception as exc:
            fail(str(exc), exc)

    def start_review(inventory):
        try:
            if not snapshot_is_current():
                raise ValueError(tr("auto_tool_stale"))
            if not inventory.complete:
                log(
                    "INVENTORY_INCOMPLETE",
                    rejected=inventory.rejected_operations,
                    reason="The bounded inventory did not examine every library punch/die pair.",
                )
                fail(
                    "The tooling inventory is incomplete. Not all library punch/die "
                    "combinations were examined, so a globally preferred die cannot be "
                    "selected reliably. Increase the available search time or reduce the "
                    "inventory size and run the search again. Nothing was changed."
                )
                return
            if inventory.rejected_operations:
                log("INVENTORY_REJECTED_OPERATIONS",
                    operations=inventory.rejected_operations,
                    complete=inventory.complete)
            progress.setText("Reviewing complete FAST sequences with operation-specific tooling…")
            from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
                BendToolAssignmentBook,
            )
            book = BendToolAssignmentBook.from_dict(state["book_snapshot"])
            base_tooling = replace(workspace.tooling_setup)
            backgauge_model = workspace.backgauge_model
            clearance_mm = float(workspace.cycle_config.initial_clearance_mm)
            fold_state = state["snapshot"][0].fold_state
            outlines = state["snapshot"][0].panel_vertices_xy
            # The catalog is part of the immutable search snapshot. Capture it
            # here so the background review worker never reads an undefined
            # start()-local variable.
            catalog = state["snapshot"][3]
            def review_worker():
                try:
                    result = state["optimizer"](
                        fold_state,
                        state["operations"],
                        outlines,
                        base_tooling,
                        book,
                        state["profiles"],
                        inventory.candidates_by_operation,
                        pinned=state["pinned"],
                        weights=dict(state["snapshot"][10]),
                        backgauge_model=backgauge_model,
                        clearance_mm=clearance_mm,
                        fast_s=8.0,
                        screen_s=PAIR_SCREEN_BUDGET_S,
                        max_results=10,
                        beam_width=min(128, max(30, len(catalog.dies) * 2)),
                        budget_s=TOTAL_REVIEW_BUDGET_S,
                        seed_candidates=seed_candidates,
                        cancelled=state["cancel"].is_set,
                        trace=log,
                    )
                    state["queue"].put(("review", (inventory, result), None))
                except Exception as exc:
                    state["queue"].put(("review", None, (str(exc), traceback.format_exc())))
            Thread(
                target=review_worker, daemon=True,
                name="BendSeqPerOperationFASTReview",
            ).start()
        except Exception as exc:
            fail(str(exc), exc)

    def refresh_active_variant_preview():
        """Refresh Coin3D after the selection callback has returned to Qt."""
        if not workspace._playback_alive() or workspace.session is None:
            return
        if workspace.timer.isActive() or workspace.playing:
            log("VARIANT_PREVIEW_REFRESH_SKIPPED", reason="playback_active")
            return
        try:
            controller = workspace.session.controller
            cycle = workspace._ensure_press_cycle_controller()
            if cycle is None:
                raise RuntimeError("The selected operation tooling cycle is unavailable.")
            cycle.select_operation(controller.active_index)
            workspace.session.active_bend_index = controller.active_index
            workspace._configure_for_active_bend()
            workspace._update_tooling_status_label()
            rendered = workspace._update_3d_preview(force=True)
            active = controller.operation_at(controller.active_index)
            log("VARIANT_PREVIEW_REFRESHED",
                active_index=controller.active_index,
                active_operation=active.operation_id,
                rendered=bool(rendered))
        except Exception as exc:
            log("VARIANT_PREVIEW_REFRESH_ERROR", error=str(exc),
                traceback=traceback.format_exc())
            if workspace._playback_alive():
                workspace.status.setText(
                    "The selected sequence is active, but the 3D preview could not refresh: "
                    + str(exc)
                )

    def apply_review_result(inventory, result):
        try:
            if state["cancel"].is_set():
                fail(tr("auto_tool_stop"))
                return
            # Confirm a newly selected unverified row before restoring the
            # previous active variant. Declining must leave the current setup intact.
            if state.get("selection_ready") and state.get("live_assignment_mutated"):
                requested_index = selector.currentIndex()
                rows = state.get("selectable", ())
                if (0 <= requested_index < len(rows)
                        and rows[requested_index][4] not in SAMPLED_CLEAR
                        and state.get("confirmed_unverified_index") != requested_index):
                    answer = widgets.QMessageBox.question(
                        dialog,
                        "Apply unverified solution?",
                        "This candidate is not sampled-clear in 2D and requires native Mesh review. "
                        "It will be saved as UNVERIFIED. This is not a confirmed 3D collision "
                        "and is not proof of clearance. Activate this sequence and tooling?",
                        widgets.QMessageBox.Yes | widgets.QMessageBox.No,
                        widgets.QMessageBox.No,
                    )
                    if answer != widgets.QMessageBox.Yes:
                        previous_index = state.get("active_index")
                        if previous_index is not None:
                            selector.blockSignals(True)
                            selector.setCurrentIndex(previous_index)
                            selector.blockSignals(False)
                        state["selection_ready"] = False
                        progress.setText(
                            "The unverified variant was not activated. The previous active variant remains in use."
                        )
                        return
                    state["confirmed_unverified_index"] = requested_index
            # A different row always starts from the immutable pre-search state;
            # never stack a new candidate on top of the previously selected one.
            restore_base_selection()
            if not snapshot_is_current():
                raise ValueError(tr("auto_tool_stale"))
            from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
                BendToolAssignmentBook,
            )
            from freecad.bendseq.core.kinematics2d.operation_tooling_optimizer import (
                apply_operation_tool_plan,
            )
            selected = next((
                (index, plan) for index, plan in enumerate(result.search_result.plans)
                if plan.status in SAMPLED_CLEAR
                and getattr(plan.report, "candidate", None) is not None
            ), None)
            allow_unverified = False
            if selected is None:
                unverified = next((
                    (index, plan)
                    for index, plan in enumerate(result.search_result.plans)
                    if (
                        str(plan.status).upper() in NEEDS_3D_REVIEW
                        or str(plan.status).upper() == "POTENTIAL_2D_INTERFERENCE"
                    )
                    and getattr(plan.report, "candidate", None) is not None
                ), None)
                if unverified is not None:
                    selected = unverified
                if selected is None:
                    statuses = [
                        f"{plan.status}: {plan.score:.3f}"
                        for plan in result.search_result.plans
                    ]
                    budget_exhausted = (
                        not result.search_result.complete
                        and not state["cancel"].is_set()
                    ) or any(
                        str(plan.status) == "TIME_BUDGET_UNVERIFIED"
                        for plan in result.search_result.plans
                    )
                    detail = ("; ".join(statuses)
                              if statuses else result.search_result.reason)
                    log("NO_APPLICABLE_PLAN", complete=result.search_result.complete,
                        examined=result.search_result.examined,
                        rejected=inventory.rejected_operations,
                        time_budget_exhausted=budget_exhausted)
                    if budget_exhausted:
                        finish(
                            tr("auto_tool_fast_pair_budget_exceeded")
                            + " Nothing was changed. " + detail,
                            "TIME_BUDGET_UNVERIFIED",
                        )
                    else:
                        fail(
                            "No complete per-operation tooling map received sampled-clear "
                            "FAST/2D evidence or an explicitly approved 3D-review candidate. "
                            "Nothing was changed. " + detail
                        )
                    return
            # Expand each reviewed tooling map into its individually screened
            # FAST sequence candidates. A single tooling map can therefore
            # contribute several distinct complete bend-order solutions.
            selected_status = str(selected[1].status).upper()
            target_statuses = (
                set(SAMPLED_CLEAR) if selected_status in SAMPLED_CLEAR
                else set(NEEDS_3D_REVIEW) | {"POTENTIAL_2D_INTERFERENCE"}
            )
            selectable = []
            seen_solutions = set()
            for plan_index, base_plan in enumerate(result.search_result.plans):
                review = base_plan.report
                screen = getattr(review, "screen_report", None)
                fast_report = getattr(review, "fast_report", None)
                if screen is None or fast_report is None:
                    continue
                fast_candidates = tuple(getattr(fast_report, "candidates", ()) or ())
                checks = tuple(getattr(screen, "checks", ()) or ())
                for candidate_index in getattr(screen, "ranked_indices", ()):
                    if (type(candidate_index) is not int
                            or candidate_index < 0
                            or candidate_index >= len(checks)
                            or candidate_index >= len(fast_candidates)):
                        continue
                    check = checks[candidate_index]
                    check_status = str(getattr(check, "status", "")).upper()
                    if check_status not in target_statuses:
                        continue
                    sequence = fast_candidates[candidate_index]
                    solution_key = (
                        tuple(getattr(sequence, "operation_ids", ())),
                        tuple(sorted(sequence.orientations().items())),
                        tuple(
                            (item.operation_id, item.pair_key,
                             repr(getattr(getattr(item.payload, "plan", None), "items", None))
                             if not isinstance(getattr(item.payload, "plan", None), dict)
                             else repr(sorted(item.payload.plan.items())))
                            for item in base_plan.assignments
                        ),
                    )
                    if solution_key in seen_solutions:
                        continue
                    seen_solutions.add(solution_key)
                    selectable.append((
                        plan_index, base_plan, sequence, check, check_status,
                    ))
            if not selectable:
                # Preserve compatibility with a review result that contains
                # only one candidate and no shortlist report.
                selectable = [(
                    selected[0], selected[1], selected[1].report.candidate,
                    None, str(selected[1].status).upper(),
                )]

            def solution_rank(row):
                _plan_index, candidate_plan, sequence, check, check_status = row
                clear_prefix = int(getattr(check, "clear_prefix_steps", 0)) if check else 0
                return (
                    0 if check_status in SAMPLED_CLEAR else 1,
                    -clear_prefix,
                    float(getattr(sequence, "estimated_cost", 0.0)),
                    float(candidate_plan.score),
                    float(getattr(sequence, "proximity_risk", 0.0)),
                )

            selectable.sort(key=solution_rank)
            # Do not let the first tooling map monopolize the 10-row shortlist.
            # Prefer different loading sides (first operation), then different
            # complete bend orders, then distinct per-operation tool maps.
            ranked_selectable = list(selectable)
            diverse_selectable = []
            diversity_keys = (
                lambda row: tuple(getattr(row[2], "operation_ids", ()))[:1],
                lambda row: tuple(getattr(row[2], "operation_ids", ())),
                lambda row: tuple(
                    (item.operation_id, item.pair_key,
                     bool(item.punch_reversed),
                     repr(getattr(getattr(item.payload, "plan", None), "items", None))
                     if not isinstance(getattr(item.payload, "plan", None), dict)
                     else repr(sorted(item.payload.plan.items())))
                    for item in row[1].assignments
                ),
            )
            for key_function in diversity_keys:
                seen_diversity = set()
                for row in tuple(ranked_selectable):
                    key = key_function(row)
                    if key in seen_diversity:
                        continue
                    seen_diversity.add(key)
                    diverse_selectable.append(row)
                    ranked_selectable.remove(row)
                    if len(diverse_selectable) >= 10:
                        break
                if len(diverse_selectable) >= 10:
                    break
            diverse_selectable.extend(ranked_selectable)
            # Each row remains a complete sequence + per-operation tooling map.
            selectable = diverse_selectable[:10]
            state["selectable"] = tuple(selectable)
            active_weights = dict(state["snapshot"][10])
            weights_text = ", ".join(
                f"{name}={value:g}" for name, value in sorted(active_weights.items())
            )

            def describe_solution(row, rank):
                _plan_index, candidate_plan, sequence, check, check_status = row
                original_rows = {
                    item.get("operation_id"): item
                    for item in state["book_snapshot"].get("assignments", ())
                }
                orientations = sequence.orientations()
                original_order = tuple(op.operation_id for op in state["operations"])
                new_order = tuple(sequence.operation_ids)
                old_positions = {op_id: i + 1 for i, op_id in enumerate(original_order)}
                lines = [
                    f"Variant #{rank} — {check_status}",
                    f"FAST cost: {float(getattr(sequence, 'estimated_cost', 0.0)):.3f}",
                    f"Proximity risk: {float(getattr(sequence, 'proximity_risk', 0.0)):.3f}",
                    f"Tooling-map score: {float(candidate_plan.score):.3f}",
                    f"Order changed: {'yes' if new_order != original_order else 'no'}",
                    "",
                    "BEND ORDER / ORIENTATION",
                ]
                for position, operation_id in enumerate(new_order, 1):
                    reverse = bool(orientations.get(operation_id, False))
                    old_position = old_positions.get(operation_id)
                    moved = old_position != position
                    lines.append(
                        f"{position:>2}. {operation_id}  |  {'180°' if reverse else '0°'}"
                        + (f"  | was #{old_position}" if moved else "  | unchanged position")
                    )
                lines.extend(("", "PUNCH / DIE ASSIGNMENTS"))
                for candidate in candidate_plan.assignments:
                    old = original_rows.get(candidate.operation_id, {})
                    punch = str(candidate.punch_tool_id)
                    die = str(candidate.die_tool_id)
                    old_punch = old.get("punch_tool_id")
                    old_die = old.get("die_tool_id")
                    old_reverse = bool(old.get("punch_reversed", False))
                    changed = (
                        punch != old_punch or die != old_die
                        or bool(candidate.punch_reversed) != old_reverse
                    )
                    mode = str(old.get("mode", "AUTO"))
                    marker = "CHANGED" if changed else "unchanged"
                    lines.append(
                        f"{candidate.operation_id}: P={punch} | V={die} | "
                        f"punch flip={'180°' if candidate.punch_reversed else '0°'} "
                        f"| {mode} | {marker}"
                    )
                lines.extend(("", "FAST COST COMPONENTS"))
                fast_components = (
                    ("Ergonomic", "ergonomic_penalty"),
                    ("Nested folds", "nested_fold_penalty"),
                    ("Axis screening", "axis_penalty"),
                    ("2D feedback", "feedback_penalty"),
                    ("Proxy tooling", "proxy_tool_penalty"),
                    ("Backgauge", "gauge_penalty"),
                )
                known_penalties = 0.0
                for label, attribute in fast_components:
                    value = float(getattr(sequence, attribute, 0.0))
                    known_penalties += value
                    lines.append(f"{label}: {value:.3f}")
                base_cost = float(getattr(sequence, "estimated_cost", 0.0)) - known_penalties
                lines.append(f"Turn / length / transition base: {base_cost:.3f}")
                local_tool_score = sum(float(getattr(item, "local_score", 0.0))
                                       for item in candidate_plan.assignments)
                tool_changes = sum(
                    left.pair_key != right.pair_key
                    for left, right in zip(candidate_plan.assignments,
                                           candidate_plan.assignments[1:])
                )
                punch_flips = sum(bool(item.punch_reversed)
                                  for item in candidate_plan.assignments)
                lines.extend(("", "TOOLING-MAP SCORE COMPONENTS"))
                lines.append(f"Per-operation candidate scores: {local_tool_score:.3f}")
                lines.append(f"Tool changes: {tool_changes}")
                lines.append(f"Punch flips: {punch_flips}")
                lines.extend(("", "POSITION SCORE BREAKDOWN"))
                breakdown = dict(getattr(check, "score_breakdown", ()) or ())
                if breakdown:
                    for name, value in breakdown.items():
                        lines.append(f"{name}: {float(value):.3f}")
                else:
                    lines.append("No per-position score breakdown was returned by the 2D screen.")
                lines.extend(("", "ACTIVE SEARCH WEIGHTS"))
                for name, value in sorted(active_weights.items()):
                    lines.append(f"{name}: {float(value):g}")
                lines.extend((
                    "",
                    "Evidence: sampled 2D only; native Mesh review is still required.",
                ))
                return "\n".join(lines)

            def refresh_solution_details(index):
                if not selectable:
                    details.setPlainText("No reviewed variants are available.")
                    return
                index = max(0, min(int(index), len(selectable) - 1))
                row = selectable[index]
                _plan_index, candidate_plan, sequence, check, check_status = row
                score = float(getattr(sequence, "estimated_cost", 0.0))
                risk = float(getattr(sequence, "proximity_risk", 0.0))
                selector.setItemText(
                    index, f"#{index + 1}  {check_status}  |  cost {score:.1f}  |  risk {risk:.1f}"
                )
                details.setPlainText(describe_solution(row, index + 1))

            if not state.get("selection_ready"):
                state["prepared_result"] = (inventory, result)
                state["populating"] = True
                selector.clear()
                for rank, row in enumerate(selectable, 1):
                    sequence = row[2]
                    status = row[4]
                    first_bend = (
                        str(sequence.operation_ids[0])
                        if getattr(sequence, "operation_ids", ()) else "—"
                    )
                    risk = float(getattr(sequence, "proximity_risk", 0.0))
                    selector.addItem(
                        f"#{rank}  {status}  |  start {first_bend}  |  "
                        f"cost {float(getattr(sequence, 'estimated_cost', 0.0)):.1f}  "
                        f"| risk {risk:.3f}"
                    )
                selector.currentIndexChanged.connect(refresh_solution_details)
                if selectable:
                    selector.setCurrentIndex(0)
                    refresh_solution_details(0)
                state["populating"] = False
                weights_label.setText("Active weights: " + weights_text)
                weights_label.setToolTip(
                    "The detailed view shows the score contribution for each selected sequence."
                )
                result_row.show()
                details.show()
                apply_button.setEnabled(False)
                apply_button.hide()
                selector.setEnabled(bool(selectable))
                progress.setText(
                    f"{len(selectable)} distinct reviewed variants. Selecting a row activates "
                    "its sequence and tooling in the unfold view and simulation."
                )
                log("INLINE_SHORTLIST_READY", result_count=len(selectable),
                    weights=active_weights)
                if selectable:
                    QtCore.QTimer.singleShot(0, apply_selected_row)
                return
            chosen_index = selector.currentIndex()
            state["selection_ready"] = False
            plan_index, base_plan, sequence_candidate, selected_check, selected_status = selectable[chosen_index]
            # Keep the selected sequence candidate and its exact evidence
            # attached to the same immutable tooling plan.
            if selected_check is not None:
                plan = replace(
                    base_plan,
                    status=selected_status,
                    report=replace(base_plan.report, candidate=sequence_candidate),
                )
            else:
                plan = base_plan
            index = plan_index
            allow_unverified = selected_status not in SAMPLED_CLEAR
            if allow_unverified and state.get("confirmed_unverified_index") != chosen_index:
                answer = widgets.QMessageBox.question(
                    dialog,
                    "Apply unverified solution?",
                    "This candidate is not sampled-clear in 2D and requires native Mesh review. "
                    "It will be saved as UNVERIFIED. This is not a confirmed 3D collision "
                    "and is not proof of clearance. Apply the selected sequence and tooling?",
                    widgets.QMessageBox.Yes | widgets.QMessageBox.No,
                    widgets.QMessageBox.No,
                )
                if answer != widgets.QMessageBox.Yes:
                    previous_index = state.get("active_index")
                    if previous_index is not None:
                        selector.blockSignals(True)
                        selector.setCurrentIndex(previous_index)
                        selector.blockSignals(False)
                    state["selection_ready"] = False
                    progress.setText(
                        "The unverified variant was not activated. The previous active variant remains in use."
                    )
                    return
                state["confirmed_unverified_index"] = chosen_index
            log(
                "SOLUTION_SELECTED",
                rank=chosen_index + 1,
                plan_index=index,
                status=selected_status,
                tooling_score=plan.score,
                fast_cost=float(getattr(sequence_candidate, "estimated_cost", 0.0)),
                proximity_risk=float(getattr(sequence_candidate, "proximity_risk", 0.0)),
                sequence=list(getattr(sequence_candidate, "operation_ids", ())),
                assignments={item.operation_id: item.pair_key for item in plan.assignments},
                score_breakdown=(dict(getattr(selected_check, "score_breakdown", ()) or ())
                                 if selected_check is not None else {}),
            )
            # sequence_candidate is the exact FAST candidate represented by the selected row.
            live_book = workspace.session.tool_assignments
            if live_book.to_dict() != state["book_snapshot"]:
                raise ValueError("Operation tooling assignments changed during FAST review.")
            proposed_book = BendToolAssignmentBook.from_dict(state["book_snapshot"])
            apply_operation_tool_plan(
                proposed_book,
                plan,
                tooling_identities=result.tooling_identities_by_plan[index],
                accepted_statuses=(
                    {str(plan.status).upper()} if allow_unverified else SAMPLED_CLEAR
                ),
            )
            # Validate the exact saved pairs and segment plans by constructing
            # the operation setup map before mutating the live assignment book.
            from freecad.bendseq.core.kinematics2d.operation_tooling_cycle import (
                build_candidate_tooling_map,
            )
            candidate_map = plan.as_mapping()
            build_candidate_tooling_map(
                state["operations"], candidate_map, live_book,
                workspace.tooling_setup, state["profiles"],
                cross_sections_by_operation=result.cross_sections_by_operation,
                clearance_mm=float(workspace.cycle_config.initial_clearance_mm),
                bend_zones_by_operation=result.bend_zones_by_operation,
            )
            old_orientation_map = workspace._effective_operation_orientation_map()
            original_orientations = {
                operation.operation_id: bool(old_orientation_map.get(
                    operation.operation_id,
                    old_orientation_map.get(operation.bend_id, False),
                ))
                for operation in state["operations"]
            }
            state["original_sequence"] = (
                tuple(operation.operation_id for operation in state["operations"]),
                original_orientations,
            )
            state["live_assignment_mutated"] = True
            if workspace._apply_fast_sequence_candidate(
                sequence_candidate, state["snapshot"][0].controller,
                state["operations"], state["pinned"], 0,
            ) is not True:
                raise RuntimeError("FAST sequence application did not complete.")
            state["sequence_applied"] = True
            actual_order = tuple(
                operation.operation_id
                for operation in workspace.session.controller.operation_steps
            )
            actual_orientations = workspace._effective_operation_orientation_map()
            if (
                actual_order != tuple(sequence_candidate.operation_ids)
                or any(
                    actual_orientations.get(operation_id) != reverse
                    for operation_id, reverse in sequence_candidate.orientations().items()
                )
            ):
                raise RuntimeError("Applied FAST order or orientation differs from the reviewed candidate.")
            state["live_assignment_mutated"] = True
            workspace.session.tool_assignments = proposed_book
            workspace.press_cycle = None
            workspace._press_cycle_tool_assignment_signature = None
            cycle = workspace._ensure_press_cycle_controller()
            if cycle is None or len(getattr(cycle, "operation_setup", ())) != len(state["operations"]):
                raise RuntimeError("Per-operation press-cycle tooling could not be activated.")
            active_operations = tuple(workspace.session.controller.operation_steps)
            for step, (setup, _offset) in zip(active_operations, cycle.operation_setup):
                assignment = proposed_book.get(step.operation_id)
                if (
                    getattr(getattr(setup, "punch", None), "tool_id", None) != assignment.punch_tool_id
                    or getattr(getattr(setup, "die", None), "tool_id", None) != assignment.die_tool_id
                    or bool(getattr(setup.punch, "punch_reversed", False)) != assignment.punch_reversed
                ):
                    raise RuntimeError(
                        f"{step.operation_id}: active simulation tooling differs from the assignment table."
                    )
                segment_plan = assignment.segment_plan
                if segment_plan is not None:
                    if segment_plan.get("continuous_length_mode") == "VIRTUAL_ACTIVE_BEND":
                        if setup.tool_assembly is not None or not setup.match_active_bend_length:
                            raise RuntimeError(
                                f"{step.operation_id}: virtual tool-length mode differs from the saved plan."
                            )
                    else:
                        expected_assembly = ToolAssembly.from_plan(segment_plan)
                        if setup.tool_assembly != expected_assembly:
                            raise RuntimeError(
                                f"{step.operation_id}: active segment assembly differs from the saved plan."
                            )
            workspace._update_operation_tooling_columns()
            workspace._update_tooling_status_label()
            # Refresh the flat/manual-order view now; defer native Coin3D/OCC
            # work until this Qt selection callback has returned.
            workspace._configure_for_active_bend()
            log("PER_OPERATION_PLAN_APPLIED",
                status=plan.status, score=plan.score,
                assignments={item.operation_id: item.pair_key for item in plan.assignments},
                sequence=sequence_candidate.to_dict(),
                evidence=("2D_INTERFERENCE_REQUIRES_NATIVE_MESH"
                          if allow_unverified else "SAMPLED_2D_ONLY_NATIVE_MESH_NOT_RUN"))
            state["active_index"] = chosen_index
            # draw() skips a hidden 3D tab. Force one deferred refresh so the
            # chosen order and tooling are ready in both simulation viewers.
            QtCore.QTimer.singleShot(0, refresh_active_variant_preview)
            selector.setEnabled(True)
            apply_button.setEnabled(False)
            apply_button.hide()
            stop.setEnabled(False)
            progress.setText(
                f"Active variant #{chosen_index + 1}: {selected_status}. "
                "Choose another row to switch the unfold view and simulation. "
                "Native Mesh review is still required."
            )
            log("VARIANT_ACTIVATED", rank=chosen_index + 1,
                evidence="PENDING_NATIVE_MACHINE_SCENE_MESH")
            # FAST/2D is candidate generation only. Before accepting a row,
            # run native per-operation Mesh against the actual frame, moving
            # beam, configured clamps, punch and die. Any collision, unresolved
            # pair, incomplete run, or missing machine CAD rejects this row.
            mesh_report = workspace._run_mesh_sequence_check(
                auto_tool_run_id=state["run_id"],
                auto_tool_attempt=chosen_index + 1,
                clamp_config=state["snapshot"][4],
            )
            mesh_ok, mesh_reason = native_mesh_candidate_accepted(
                mesh_report,
                tuple(step.operation_id for step in workspace.session.controller.operation_steps),
            )
            log("FAST_NATIVE_MACHINE_MESH_GATE", accepted=mesh_ok,
                reason=mesh_reason, report=mesh_report)
            if not mesh_ok:
                restore_base_selection()
                next_index = chosen_index + 1
                if next_index < len(selectable):
                    progress.setText(
                        f"Variant #{chosen_index + 1} rejected by native Mesh "
                        f"({mesh_reason}); testing variant #{next_index + 1}…"
                    )
                    selector.setCurrentIndex(next_index)
                    QtCore.QTimer.singleShot(0, apply_selected_row)
                else:
                    finish(
                        "No FAST candidate passed the native sampled machine-frame "
                        "collision check. Nothing was accepted. Last rejection: "
                        + mesh_reason,
                        "NO_NATIVE_MESH_CANDIDATE",
                    )
                return
            progress.setText(
                f"Variant #{chosen_index + 1} passed sampled native checks of the "
                "workpiece against the machine frame, moving beam, clamps and tools. "
                "Continuous transfer and swept-volume clearance remain unverified."
            )
            log("FAST_NATIVE_MACHINE_MESH_ACCEPTED", rank=chosen_index + 1,
                evidence="SAMPLED_NATIVE_MACHINE_SCENE_CLEAR_CONTINUOUS_MOTION_UNVERIFIED")
        except Exception as exc:
            # Any failed switch returns to the immutable pre-search plan.
            if workspace.session is not None and state.get("live_assignment_mutated"):
                try:
                    restore_base_selection()
                    log("VARIANT_SWITCH_ROLLBACK")
                except Exception as rollback_error:
                    log("VARIANT_SWITCH_ROLLBACK_ERROR", error=str(rollback_error),
                        traceback=traceback.format_exc())
            fail(str(exc), exc)

    def poll():
        if state["closed"]:
            return
        try:
            stage, payload, failure = state["queue"].get_nowait()
        except Empty:
            return
        if failure is not None:
            state["timer"].stop()
            fail(failure[0])
            log(stage.upper() + "_ERROR", error=failure[0], traceback=failure[1])
            return
        if state["cancel"].is_set():
            state["timer"].stop()
            fail(tr("auto_tool_stop"))
            return
        if stage == "inventory":
            start_review(payload)
            return
        state["timer"].stop()
        inventory, result = payload
        apply_review_result(inventory, result)

    state["timer"] = QtCore.QTimer(dialog)
    state["timer"].setInterval(100)
    state["timer"].timeout.connect(poll)
    def apply_selected_row():
        if (state.get("prepared_result") is None or selector.currentIndex() < 0
                or state.get("populating") or state.get("applying")):
            return
        state["applying"] = True
        state["selection_ready"] = True
        apply_button.setEnabled(False)
        try:
            apply_review_result(*state["prepared_result"])
        finally:
            state["applying"] = False

    stop.clicked.connect(lambda: state["cancel"].set())
    selector.currentIndexChanged.connect(lambda _index: apply_selected_row())
    close_button.clicked.connect(close_panel)
    dialog.destroyed.connect(close)
    QtCore.QTimer.singleShot(0, start)


def show_auto_tool_selection(
    workspace, qt, embed, tool_kind, *, seed_candidates=(),
    fallback_reason=None, ignore_segments=False,
):
    """FAST entry point: use the operation-keyed tooling optimizer."""
    return show_operation_auto_tool_selection(
        workspace, qt, embed, tool_kind,
        seed_candidates=seed_candidates,
        fallback_reason=fallback_reason,
        ignore_segments=ignore_segments,
    )
