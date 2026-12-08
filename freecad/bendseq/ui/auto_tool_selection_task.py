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
PAIR_SCREEN_BUDGET_S = 3.0
TOTAL_REVIEW_BUDGET_S = 180.0


def _clamp_fast_pair_budget_seconds(value):
    """Keep the per-pair budget within the FAST engine's supported range."""
    try:
        seconds = int(float(value))
    except (TypeError, ValueError, OverflowError):
        seconds = int(PAIR_FAST_BUDGET_S)
    return max(PAIR_FAST_BUDGET_MIN_S, min(int(PAIR_FAST_BUDGET_S), seconds))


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
    dialog = widgets.QDialog(workspace)
    dialog.setWindowTitle(tr("auto_tool_title"))
    layout = widgets.QVBoxLayout(dialog)
    note = widgets.QLabel(tr("auto_tool_fallback_note" if fallback_reason else "auto_tool_simple_note"))
    note.setWordWrap(True)
    layout.addWidget(note)
    progress = widgets.QLabel(tr("auto_tool_searching"))
    progress.setWordWrap(True)
    layout.addWidget(progress)
    stop = widgets.QPushButton(tr("auto_tool_stop"))
    stop.setEnabled(False)
    layout.addWidget(stop)
    close_button = widgets.QPushButton(tr("cancel"))
    layout.addWidget(close_button)
    state = {"closed": False, "cancel": Event(), "queue": Queue(), "timer": None,
             "snapshot": None, "run_id": uuid4().hex, "live_assignment_mutated": False}

    def log(event, **data):
        debug_event("AUTO_TOOL_PER_OPERATION_" + event, run_id=state["run_id"], **data)

    def close(*_):
        state["closed"] = True
        state["cancel"].set()
        timer = state.get("timer")
        if timer is not None and timer.isActive():
            timer.stop()

    def finish(message, outcome):
        timer = state.get("timer")
        if timer is not None and timer.isActive():
            timer.stop()
        progress.setText(str(message))
        stop.setEnabled(False)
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
            continuous_mode = "VIRTUAL_ACTIVE_BEND" if snap[-1] else "PHYSICAL"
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
                            planning_length_mm=float(snap[2]))
                else:
                    from freecad.bendseq.core.kinematics2d.verified_tool_spans import span_from_native_shape
                    for tool in snap[3].all_tools():
                        loaded = (
                            load_native_punch(tool.fcstd_path, library_root=snap[3].library_root)
                            if tool.kind == "punch" else
                            load_native_die(tool.fcstd_path, library_root=snap[3].library_root)
                        )
                        span = span_from_native_shape(loaded, tool.kind.upper())
                        continuous_lengths[(tool.kind, tool.tool_id)] = span[1] - span[0]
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
                        max_candidates_per_operation=10,
                        max_pairs_per_operation=250,
                        budget_s_per_operation=3.0,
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
                        beam_width=30,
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

    def apply_review_result(inventory, result):
        try:
            if state["cancel"].is_set():
                fail(tr("auto_tool_stop"))
                return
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
                    if plan.status in NEEDS_3D_REVIEW
                    and getattr(plan.report, "candidate", None) is not None
                ), None)
                if unverified is not None:
                    _index, candidate_plan = unverified
                    assignment_lines = [
                        "{}: {} / {}".format(
                            item.operation_id, item.punch_tool_id, item.die_tool_id,
                        )
                        for item in candidate_plan.assignments
                    ]
                    details = "\n".join(assignment_lines)
                    answer = widgets.QMessageBox.question(
                        dialog,
                        "Apply unverified per-operation tooling?",
                        "The 2D preview found possible section interference. "
                        "This is NOT a confirmed 3D collision and is NOT proof of clearance. "
                        "The selected map will be marked UNVERIFIED and must be checked with "
                        "native Mesh before relying on it.\n\n"
                        + details + "\n\nApply this tooling map and its FAST sequence?",
                        widgets.QMessageBox.Yes | widgets.QMessageBox.No,
                        widgets.QMessageBox.No,
                    )
                    if answer == widgets.QMessageBox.Yes:
                        selected = unverified
                        allow_unverified = True
                        log("UNVERIFIED_PLAN_CONFIRMED", status=candidate_plan.status,
                            assignments={item.operation_id: item.pair_key
                                         for item in candidate_plan.assignments})
                    else:
                        log("UNVERIFIED_PLAN_DECLINED", status=candidate_plan.status,
                            assignments={item.operation_id: item.pair_key
                                         for item in candidate_plan.assignments})
                        finish("No changes were made. The unverified tooling map was declined.",
                               "BLOCKED")
                        return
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
            # Show the ranked complete solutions instead of silently applying
            # the first result. Each row exposes the sequence, per-operation
            # tooling map, and the independent FAST/tooling score components.
            selected_status = str(selected[1].status).upper()
            if selected_status in SAMPLED_CLEAR:
                selectable = [
                    (i, candidate_plan)
                    for i, candidate_plan in enumerate(result.search_result.plans)
                    if str(candidate_plan.status).upper() in SAMPLED_CLEAR
                    and getattr(candidate_plan.report, "candidate", None) is not None
                ]
            else:
                selectable = [
                    (i, candidate_plan)
                    for i, candidate_plan in enumerate(result.search_result.plans)
                    if str(candidate_plan.status).upper() in NEEDS_3D_REVIEW
                    and getattr(candidate_plan.report, "candidate", None) is not None
                ]
            if selectable:
                labels = []
                for rank, (plan_index, candidate_plan) in enumerate(selectable, 1):
                    sequence = tuple(getattr(
                        candidate_plan.report.candidate, "operation_ids", (),
                    ))
                    assignment_text = " | ".join(
                        f"{item.operation_id}:{item.punch_tool_id}/{item.die_tool_id}"
                        for item in candidate_plan.assignments
                    )
                    sequence_text = " → ".join(sequence) if sequence else "sequence unavailable"
                    fast_candidate = candidate_plan.report.candidate
                    labels.append(
                        f"#{rank} [{candidate_plan.status}] "
                        f"tool={candidate_plan.score:.2f} · "
                        f"FAST={getattr(fast_candidate, 'estimated_cost', 0.0):.2f} · "
                        f"risk={getattr(fast_candidate, 'proximity_risk', 0.0):.2f} · "
                        f"{sequence_text} · {assignment_text}"
                    )
                chosen_label, accepted = widgets.QInputDialog.getItem(
                    dialog,
                    "Ranked bend solutions",
                    "Select a complete sequence and its per-bend tooling:",
                    labels, 0, False,
                )
                if not accepted:
                    finish("No changes were made. Solution selection was cancelled.", "CANCELLED")
                    return
                chosen_index = labels.index(chosen_label)
                selected = selectable[chosen_index]
                log(
                    "SOLUTION_SELECTED",
                    rank=chosen_index + 1,
                    plan_index=selected[0],
                    status=selected[1].status,
                    score=selected[1].score,
                    sequence=list(getattr(
                        selected[1].report.candidate, "operation_ids", (),
                    )),
                    assignments={
                        item.operation_id: item.pair_key
                        for item in selected[1].assignments
                    },
                )
            index, plan = selected
            sequence_candidate = plan.report.candidate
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
            workspace.draw()
            log("PER_OPERATION_PLAN_APPLIED",
                status=plan.status, score=plan.score,
                assignments={item.operation_id: item.pair_key for item in plan.assignments},
                sequence=sequence_candidate.to_dict(),
                evidence=("2D_INTERFERENCE_REQUIRES_NATIVE_MESH"
                          if allow_unverified else "SAMPLED_2D_ONLY_NATIVE_MESH_NOT_RUN"))
            if allow_unverified:
                finish(
                    "The per-operation tooling map and FAST sequence were applied as "
                    "UNVERIFIED. Run native Mesh now; do not treat this result as clear.",
                    "APPLIED_UNVERIFIED_NEEDS_MESH",
                )
            else:
                finish(
                    "Per-operation punch/die assignments and segment plans were applied. "
                    "FAST/2D evidence is sampled only; native Mesh review remains required.",
                    "APPLIED_SAMPLED_CLEAR",
                )
        except Exception as exc:
            # If activation failed after the sequence was applied, restore the
            # original assignment book and rebuild the previous tooling cycle.
            if workspace.session is not None and state.get("sequence_applied"):
                try:
                    from freecad.bendseq.core.kinematics2d.fast_bfm_beam_search import FastCandidate
                    original_ids, original_orientations = state["original_sequence"]
                    controller = workspace.session.controller
                    current_operations = tuple(controller.operation_steps)
                    restore_candidate = FastCandidate(
                        operation_ids=original_ids,
                        orientation_by_operation=tuple(sorted(original_orientations.items())),
                        estimated_cost=0.0,
                        proximity_risk=0.0,
                    )
                    if workspace._apply_fast_sequence_candidate(
                        restore_candidate, controller, current_operations,
                        state["pinned"], 0,
                    ) is not True:
                        raise RuntimeError("Could not restore the pre-FAST operation order.")
                    log("SEQUENCE_ROLLBACK")
                except Exception as rollback_error:
                    log("SEQUENCE_ROLLBACK_ERROR", error=str(rollback_error),
                        traceback=traceback.format_exc())
            if (workspace.session is not None and state.get("book_snapshot") is not None
                    and state.get("live_assignment_mutated")):
                try:
                    from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
                        BendToolAssignmentBook,
                    )
                    workspace.session.tool_assignments = BendToolAssignmentBook.from_dict(
                        state["book_snapshot"]
                    )
                    workspace.press_cycle = None
                    workspace._press_cycle_tool_assignment_signature = None
                    workspace._ensure_press_cycle_controller()
                    workspace._update_operation_tooling_columns()
                    workspace.draw()
                    log("ASSIGNMENT_ROLLBACK")
                except Exception as rollback_error:
                    log("ASSIGNMENT_ROLLBACK_ERROR", error=str(rollback_error),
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
    stop.clicked.connect(lambda: state["cancel"].set())
    close_button.clicked.connect(dialog.reject)
    dialog.finished.connect(close)
    dialog.destroyed.connect(close)
    embed(workspace, dialog, tr("auto_tool_title"), "auto_tool_selection")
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
