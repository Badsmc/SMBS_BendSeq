"""Native contextual shortlist with bounded FAST/2D review and local diagnostics."""
from dataclasses import asdict, replace
from math import dist
from queue import Queue, Empty
from threading import Event, Thread
from time import monotonic
from uuid import uuid4
import traceback

from freecad.bendseq.core.geometry_backend.io.tooling_library import ToolingLibrary
from freecad.bendseq.core.kinematics2d.auto_tool_selection import BendRequirement, shortlist
from freecad.bendseq.core.kinematics2d.auto_tool_fast_review import review_pair, PairFastReview, SAMPLED_CLEAR
from freecad.bendseq.core.kinematics2d.auto_tool_apply import pinned_orientations, verify_candidate_layout
from freecad.bendseq.core.kinematics2d.bending_technology import Material, TechnologyInputs, assess_technology
from freecad.bendseq.ui.native_preferences import NativePreferences
from freecad.bendseq.core.kinematics2d.auto_tool_orientation import (variant_key, orientation_variants, oriented_punch)
from freecad.bendseq.core.kinematics2d.auto_tool_retry import (attempt_order, mesh_outcome, next_action, TOTAL_MESH_BUDGET_S)
from freecad.bendseq.core.kinematics2d.developer_debug_log import debug_event
from freecad.bendseq.core.kinematics2d.shared_strokes import stroke_axis
from freecad.bendseq.core.kinematics2d.tooling_assembly import ToolAssembly
from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
    BendToolAssignmentBook, ToolAssignmentMode, ToolAssignmentStatus,
)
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

    def fail(message, exc=None):
        if exc is not None:
            log("ERROR", error=str(exc), traceback=traceback.format_exc())
        progress.setText(str(message))
        stop.setEnabled(False)
        close_button.setText(tr("close"))
        log("FINISHED", outcome="ERROR" if exc is not None else "BLOCKED")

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
            from freecad.bendseq.core.kinematics2d.bend_tool_assignments import (
                BendToolAssignmentBook,
            )
            from freecad.bendseq.core.kinematics2d.operation_tool_candidate_inventory import (
                build_operation_candidate_inventory,
            )
            from freecad.bendseq.core.kinematics2d.operation_tooling_optimizer import (
                apply_operation_tool_plan,
            )
            from freecad.bendseq.core.kinematics2d.auto_tool_fast_review import (
                optimize_and_review_operation_tooling, SAMPLED_CLEAR,
            )
            from freecad.bendseq.core.kinematics2d.operation_tooling_cycle import (
                operation_tooling_identity,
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
            state["requirements_by_bend"] = requirements_by_bend
            state["continuous_lengths"] = continuous_lengths
            state["continuous_mode"] = continuous_mode
            state["inventory_builder"] = build_operation_candidate_inventory
            state["optimizer"] = optimize_and_review_operation_tooling
            state["apply_plan"] = apply_operation_tool_plan
            state["identity_builder"] = operation_tooling_identity
            state["assignment_book_type"] = BendToolAssignmentBook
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
                        max_candidates_per_operation=6,
                        max_pairs_per_operation=250,
                        budget_s_per_operation=3.0,
                        cancelled=cancel.is_set,
                        trace=lambda event, **data: debug_event(
                            "AUTO_TOOL_PER_OPERATION_" + event,
                            run_id=state["run_id"], **data,
                        ),
                    )
                    state["queue"].put((inventory, None))
                except Exception as exc:
                    state["queue"].put((None, (str(exc), traceback.format_exc())))
            Thread(target=worker, daemon=True, name="BendSeqPerOperationInventory").start()
            state["timer"].start()
            log("INVENTORY_STARTED", operation_count=len(operations),
                auto_count=sum(not book.get(op.operation_id).is_manual for op in operations),
                manual_count=sum(book.get(op.operation_id).is_manual for op in operations),
                tool_count=len(catalog.all_tools()), ignore_segments=bool(ignore_segments))
        except Exception as exc:
            fail(str(exc), exc)

    def review_and_apply(inventory):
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
            result = state["optimizer"](
                state["snapshot"][0].fold_state,
                state["operations"],
                state["snapshot"][0].panel_vertices_xy,
                workspace.tooling_setup,
                book,
                state["profiles"],
                inventory.candidates_by_operation,
                pinned=state["pinned"],
                weights=dict(state["snapshot"][10]),
                backgauge_model=workspace.backgauge_model,
                clearance_mm=float(workspace.cycle_config.initial_clearance_mm),
                fast_s=5.0,
                screen_s=1.5,
                max_results=10,
                beam_width=8,
                budget_s=55.0,
                seed_candidates=seed_candidates,
                cancelled=state["cancel"].is_set,
                trace=log,
            )
            if state["cancel"].is_set():
                fail(tr("auto_tool_stop"))
                return
            if not snapshot_is_current():
                raise ValueError(tr("auto_tool_stale"))
            selected = next((
                (index, plan) for index, plan in enumerate(result.search_result.plans)
                if plan.status in SAMPLED_CLEAR
                and getattr(plan.report, "candidate", None) is not None
            ), None)
            if selected is None:
                statuses = [
                    f"{plan.status}: {plan.score:.3f}"
                    for plan in result.search_result.plans
                ]
                fail(
                    "No complete per-operation tooling map received sampled-clear "
                    "FAST/2D evidence. Nothing was changed. "
                    + ("; ".join(statuses) if statuses else result.search_result.reason)
                )
                log("NO_APPLICABLE_PLAN", complete=result.search_result.complete,
                    examined=result.search_result.examined,
                    rejected=inventory.rejected_operations)
                return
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
                evidence="SAMPLED_2D_ONLY_NATIVE_MESH_NOT_RUN")
            fail(
                "Per-operation punch/die assignments and segment plans were applied. "
                "FAST/2D evidence is sampled only; native Mesh review remains required."
            )
            log("FINISHED", outcome="APPLIED_SAMPLED_CLEAR")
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
            inventory, failure = state["queue"].get_nowait()
        except Empty:
            return
        state["timer"].stop()
        if failure is not None:
            fail(failure[0])
            log("INVENTORY_ERROR", error=failure[0], traceback=failure[1])
            return
        if state["cancel"].is_set():
            fail(tr("auto_tool_stop"))
            return
        try:
            review_and_apply(inventory)
        except Exception as exc:
            fail(str(exc), exc)

    state["timer"] = QtCore.QTimer(dialog)
    state["timer"].setInterval(100)
    state["timer"].timeout.connect(poll)
    stop.clicked.connect(lambda: state["cancel"].set())
    close_button.clicked.connect(dialog.reject)
    dialog.finished.connect(close)
    dialog.destroyed.connect(close)
    embed(workspace, dialog, tr("auto_tool_title"), "auto_tool_selection")
    QtCore.QTimer.singleShot(0, start)


def show_auto_tool_selection(workspace, qt, embed, tool_kind, *, seed_candidates=(), fallback_reason=None, ignore_segments=False):
    return show_operation_auto_tool_selection(
        workspace, qt, embed, tool_kind, seed_candidates=seed_candidates,
        fallback_reason=fallback_reason, ignore_segments=ignore_segments,
    )
    QtCore, _, widgets = qt()
    dialog = widgets.QDialog(workspace)
    layout = widgets.QVBoxLayout(dialog)
    note = widgets.QLabel(tr("auto_tool_fallback_note" if fallback_reason else "auto_tool_simple_note"))
    note.setWordWrap(True)
    layout.addWidget(note)
    material_box = widgets.QGroupBox(tr("auto_tool_materials"))
    form = widgets.QFormLayout(material_box)
    preferences = NativePreferences(QtCore)
    materials = {}
    for row in preferences.value("materials/Profiles", [], type=list):
        try:
            item = Material(**row)
            materials[item.name] = item
        except (TypeError, ValueError) as exc:
            debug_event("AUTO_TOOL_MATERIAL_INVALID", error=str(exc), record=row)
    material = widgets.QComboBox()
    material.addItem(tr("auto_tool_material_unknown"), None)
    for name in sorted(materials):
        material.addItem(name, name)
    name_edit = widgets.QLineEdit()
    source_edit = widgets.QLineEdit()
    tensile = widgets.QDoubleSpinBox()
    tensile.setRange(0, 10000)
    tensile.setDecimals(1)
    tensile.setSuffix(" MPa")
    machine = widgets.QDoubleSpinBox()
    machine.setRange(0, 1000000)
    machine.setDecimals(1)
    machine.setSuffix(" kN")
    machine.setSpecialValueText(tr("auto_tool_material_unknown"))
    save_material = widgets.QPushButton(tr("auto_tool_save_material"))
    form.addRow(tr("auto_tool_materials"), material)
    form.addRow(tr("auto_tool_material_name"), name_edit)
    form.addRow(tr("auto_tool_tensile"), tensile)
    form.addRow(tr("auto_tool_data_source"), source_edit)
    form.addRow(save_material)
    form.addRow(tr("auto_tool_machine_limit"), machine)
    advanced = widgets.QCheckBox(tr("advanced"))
    layout.addWidget(advanced)
    layout.addWidget(material_box)
    # FAST auto mode is intentionally operator-input-free. Technology limits
    # remain unknown unless supplied by the machine/project model; they must
    # never be guessed from a popup form during an automatic tooling search.
    material_box.hide()
    advanced.hide()
    material_box.show()
    material_box.setTitle(tr("auto_tool_search_settings"))
    # Only the FAST time-budget control is exposed; material and machine
    # technology inputs remain hidden unless the advanced workflow is enabled.
    def review_budget_s():
        return max(TOTAL_REVIEW_BUDGET_S,
                   fast_pair_budget.value() * 5 + PAIR_SCREEN_BUDGET_S * 5 + 30.0)

    def pick_material(*_):
        item = materials.get(material.currentData())
        name_edit.setText(item.name if item else "")
        source_edit.setText(item.source if item else "")
        tensile.setValue(item.tensile_mpa if item else 0)

    def read_technology():
        name, source, strength = name_edit.text().strip(), source_edit.text().strip(), tensile.value()
        selected_material = Material(name, strength, source) if (name or source or strength) else None
        return TechnologyInputs(selected_material, machine.value() or None)

    def store_material(*_):
        try:
            item = read_technology().material
            if item is None:
                raise ValueError("Material requires name, tensile strength and source")
            updated = dict(materials, **{item.name: item})
            preferences.setValue("materials/Profiles", [asdict(v) for v in updated.values()])
            materials[item.name] = item
            index = material.findData(item.name)
            if index < 0:
                material.addItem(item.name, item.name)
                index = material.count()-1
            material.setCurrentIndex(index)
            debug_event("AUTO_TOOL_MATERIAL_SAVED", material=asdict(item))
        except Exception as exc:
            debug_event("AUTO_TOOL_MATERIAL_SAVE_ERROR", error=str(exc), traceback=traceback.format_exc())
            widgets.QMessageBox.warning(dialog, tr("error"), str(exc))

    material.currentIndexChanged.connect(pick_material)
    save_material.clicked.connect(store_material)
    fast_pair_budget = widgets.QSpinBox()
    fast_pair_budget.setRange(PAIR_FAST_BUDGET_MIN_S, int(PAIR_FAST_BUDGET_S))
    fast_pair_budget.setSingleStep(5)
    fast_pair_budget.setSuffix(" s")
    stored_fast_pair_budget = preferences.value(
        "auto_tool/fast_pair_budget_seconds", int(PAIR_FAST_BUDGET_S), type=int)
    fast_pair_budget.setValue(_clamp_fast_pair_budget_seconds(stored_fast_pair_budget))
    fast_pair_budget_label = widgets.QLabel(tr("auto_tool_fast_pair_budget"))
    form.addRow(fast_pair_budget_label, fast_pair_budget)
    # Hide the advanced material/machine fields only after the FAST budget
    # widgets exist; otherwise the exclusion check raises UnboundLocalError.
    for row_index in range(form.rowCount()):
        label_item = form.itemAt(row_index, widgets.QFormLayout.LabelRole)
        field_item = form.itemAt(row_index, widgets.QFormLayout.FieldRole)
        for item in (label_item, field_item):
            widget = item.widget() if item is not None else None
            if widget is not None and widget not in (fast_pair_budget, fast_pair_budget_label):
                widget.hide()
    fast_pair_budget.valueChanged.connect(
        lambda value: preferences.setValue("auto_tool/fast_pair_budget_seconds", int(value))
    )
    # Older builds exposed 120 s even though FAST itself rejects values above
    # 30 s. Persist the clamped value so the invalid preference is corrected.
    if int(stored_fast_pair_budget) != fast_pair_budget.value():
        preferences.setValue(
            "auto_tool/fast_pair_budget_seconds", int(fast_pair_budget.value())
        )
        debug_event(
            "AUTO_TOOL_FAST_BUDGET_CLAMPED",
            stored_seconds=stored_fast_pair_budget,
            effective_seconds=fast_pair_budget.value(),
            maximum_seconds=int(PAIR_FAST_BUDGET_S),
        )
    search = widgets.QPushButton(tr("auto_tool_search"))
    stop = widgets.QPushButton(tr("auto_tool_stop"))
    stop.setEnabled(False)
    layout.addWidget(search)
    layout.addWidget(stop)
    # The inventory search starts automatically after FAST's Search button.
    # Do not expose a second form asking the operator to choose candidates.
    search.hide()
    both_orientations = widgets.QCheckBox(tr("auto_tool_both_orientations"))
    both_orientations.setChecked(False)
    layout.addWidget(both_orientations)
    choices = widgets.QComboBox()
    layout.addWidget(choices)
    choices.hide()
    details = widgets.QPlainTextEdit()
    details.setReadOnly(True)
    layout.addWidget(details)
    apply = widgets.QPushButton(tr("auto_tool_apply") + " + " + tr("apply_unverified_sequence"))
    apply.setEnabled(False)
    layout.addWidget(apply)
    apply.hide()
    run_mesh = widgets.QCheckBox(tr("run_mesh"))
    run_mesh.setChecked(False)
    layout.addWidget(run_mesh)
    retry_mesh = widgets.QCheckBox(tr("auto_tool_retry_collision"))
    retry_mesh.setChecked(False)
    run_mesh.toggled.connect(retry_mesh.setEnabled)
    layout.addWidget(retry_mesh)
    for control in (both_orientations, run_mesh, retry_mesh):
        control.hide()
    retry_mesh.setEnabled(False)
    def show_advanced(checked):
        for control in (material_box, both_orientations, run_mesh, retry_mesh):
            control.setVisible(checked)
    advanced.toggled.connect(show_advanced)
    timer = QtCore.QTimer(dialog)
    timer.setInterval(100)
    state = {"snapshot": None, "result": None, "cancel": None, "queue": None,
             "run": None, "reviews": {}, "rows": [], "pending": [],
             "reviewing": False, "closed": False, "started": 0.0,
             "variants": [], "both_orientations": False, "technology": None, "technology_reports": {},
             # FAST passes this option to the task factory. Keep it in task state
             # because start() and the inventory worker both consume the value.
             "ignore_segments": bool(ignore_segments), "continuous_lengths": {}}

    def log(event, **data):
        debug_event("AUTO_TOOL_" + event, run_id=state["run"], **data)

    def error(event, exc):
        log(event, error=str(exc), exception_type=type(exc).__name__,
            traceback=traceback.format_exc())

    def selected():
        index = choices.currentIndex()
        return state["rows"][index] if 0 <= index < len(state["rows"]) else None

    def key(c):
        return variant_key(c)

    def mode_label(c):
        if c.punch_reversed is None:
            return tr("auto_tool_library_orientation")
        return tr("auto_tool_reversed") if c.punch_reversed else tr("auto_tool_normal")

    def busy():
        return timer.isActive() or state["reviewing"]

    def valid_snapshot():
        previous = state["snapshot"]
        current = _snapshot(workspace)
        if (previous is None or current[0] is not previous[0] or current[1:] != previous[1:]
                or not workspace.session.can_reorder() or workspace._task_progress_busy
                or workspace.timer.isActive() or workspace.playing):
            raise ValueError(tr("auto_tool_stale"))
        return current

    def refresh(*_):
        candidate = selected()
        result = state["result"]
        review = state["reviews"].get(key(candidate)) if candidate else None
        apply.setEnabled(candidate is not None and not busy()
                         and review is not None and review.candidate is not None
                         and (advanced.isChecked() or review.status in SAMPLED_CLEAR))
        if result is None:
            return
        lines = [tr("auto_tool_examined") + ": " + str(result.examined),
                 tr("auto_tool_complete") if result.complete else tr("auto_tool_limited")]
        if candidate is not None:
            lines += [candidate.status, mode_label(candidate), *candidate.warnings]
            tech = state["technology_reports"].get(key(candidate), candidate.technology)
            if tech is not None:
                lines.append(tr("auto_tool_force_reference") + ": " + tech["status"])
                for stroke in tech["strokes"]:
                    force = stroke["total_reference_kn"]
                    lines.append(", ".join(b["bend_id"] for b in stroke["bends"]) + ": "
                                 + ("?" if force is None else f"{force:.1f} kN"))
                lines.extend(tech["blocked"])
            for kind in ("punch", "die"):
                segments = candidate.plan[kind + "_segments"]
                lines.append(tr(kind) + ": " + " + ".join(
                    f"{seg['length_mm']:g}" for seg in segments) + " mm")
            if review:
                lines.append("FAST / 2D: " + review.status)
                if review.candidate:
                    lines += [" -> ".join(review.candidate.operation_ids),
                              "Weight: " + str(round(review.candidate.estimated_cost, 3))]
        lines += ["", tr("auto_tool_rejected")]
        lines += [" / ".join(filter(None, (p, d))) + ": " + reason
                  for p, d, reason in result.rejected[:100]]
        if not advanced.isChecked():
            simple_lines = lines[:2]
            if (not any(r.status in SAMPLED_CLEAR and r.candidate is not None
                        for r in state["reviews"].values()) and not busy()):
                simple_lines.append(tr("auto_tool_simple_no_clear"))
            if candidate is not None:
                simple_lines += [tr("punch") + ": " + candidate.punch_id,
                                 tr("die") + ": " + candidate.die_id,
                                 "FAST / 2D: " + (review.status if review else "NOT_CHECKED"),
                                 " → ".join(review.candidate.operation_ids)
                                 if review and review.candidate else ""]
            # Keep inventory rejection reasons visible in the simple workflow.
            # Operators need to know whether stock data, segment lengths or
            # clamp support prevented a candidate from reaching FAST/2D.
            if result is not None and result.rejected:
                simple_lines += ["", tr("auto_tool_rejected")]
                simple_lines += [" / ".join(filter(None, (p, d))) + ": " + reason
                                 for p, d, reason in result.rejected[:100]]
            lines = simple_lines
        details.setPlainText("\n".join(lines))

    def finish_reviews(reason):
        state["reviewing"] = False
        search.setEnabled(True)
        both_orientations.setEnabled(True)
        material_box.setEnabled(True)
        stop.setEnabled(False)
        rows = sorted(state["variants"],
                      key=lambda c: (state["reviews"].get(key(c), PairFastReview("NOT_CHECKED")).rank(),
                                     c.score))
        state["rows"] = rows
        choices.clear()
        for c in rows:
            opening = "?" if c.opening_mm is None else f"{c.opening_mm:g}"
            review = state["reviews"].get(key(c))
            choices.addItem(f"{c.punch_id} / {c.die_id} | V {opening} mm | "
                            + mode_label(c) + " | " + (review.status if review else "NOT_CHECKED"))
        log("FINISHED", reason=reason, elapsed_s=monotonic()-state["started"],
            total_review_budget_s=review_budget_s(),
            pair_fast_budget_s=float(fast_pair_budget.value()),
            pair_screen_budget_s=PAIR_SCREEN_BUDGET_S,
            reviewed=len(state["reviews"]), total_candidates=len(rows),
            ranking=[dict(punch=c.punch_id, die=c.die_id, punch_reversed=c.punch_reversed,
                          status=state["reviews"][key(c)].status if key(c) in state["reviews"] else "NOT_CHECKED")
                     for c in rows])
        refresh()
        # The normal operator workflow is one click: choose the highest-ranked
        # candidate with positive sampled 2D evidence and apply it through the
        # same verified FAST lifecycle. Never auto-apply an inconclusive row.
        for index, row in enumerate(rows):
            review = state["reviews"].get(key(row))
            if review is not None and review.candidate is not None and review.status in SAMPLED_CLEAR:
                choices.setCurrentIndex(index)
                log("AUTO_APPLY_SELECTED", punch=row.punch_id, die=row.die_id,
                    status=review.status, candidate=review.candidate.to_dict())
                QtCore.QTimer.singleShot(0, apply_pair)
                return
        # Keep inventory success distinct from an unsuccessful or
        # time-limited sequence search. A populated shortlist is not
        # "no tooling"; FAST timeout is also not proof of impossibility.
        if rows and not any(
                review is not None and review.candidate is not None
                for review in state["reviews"].values()):
            statuses = {review.status for review in state["reviews"].values()}
            if "TIME_BUDGET_UNVERIFIED" in statuses or "BUDGET_EXCEEDED" in statuses:
                details.appendPlainText(tr("auto_tool_fast_pair_budget_exceeded"))
            elif "NO_FAST_CANDIDATE" in statuses:
                details.appendPlainText(tr("auto_tool_fast_no_sequence"))

    def review_next():
        if state["closed"]:
            return
        if (state["cancel"].is_set()
                or monotonic()-state["started"] >= review_budget_s()
                or not state["pending"]):
            finish_reviews("CANCELLED" if state["cancel"].is_set() else
                           "LIMIT" if state["pending"] else "REVIEWED_SHORTLIST")
            return
        try:
            snap = valid_snapshot()
        except Exception as exc:
            error("STALE", exc)
            state["reviews"].clear()
            finish_reviews("STALE")
            return
        c = state["pending"].pop(0)
        pair = key(c)
        started = monotonic()
        log("REVIEW_STARTED", punch=pair[0], die=pair[1], orientation_requested=pair[2], plan=c.plan, warnings=c.warnings)
        def pair_log(event, **data):
            log(event, punch=pair[0], die=pair[1], orientation_requested=pair[2], **data)
        try:
            pair_log("PROFILE_LOAD_STARTED")
            library_punch = workspace.tool_library.load_tool(c.punch_id, tool_kind.PUNCH, use_cache=False)
            punch = oriented_punch(library_punch, c.punch_reversed)
            die = workspace.tool_library.load_tool(c.die_id, tool_kind.DIE, use_cache=False)
            pair_log("ORIENTATION_PROFILE", library_default=library_punch.punch_reversed,
                     actual=punch.punch_reversed, library_written=False)
            virtual_mode = bool(snap[-1])
            setup = replace(workspace.tooling_setup, tool_assembly=None,
                            match_active_bend_length=virtual_mode, punch_section_offsets_xm=(),
                            die_section_offsets_xm=())
            setup.select_punch(punch)
            setup.select_die(die)
            assembly = ToolAssembly.from_plan(c.plan)
            if not virtual_mode:
                setup.set_tool_assembly(assembly)
            else:
                setup.set_match_active_bend_length(
                    True, workspace._active_bend_length_mm())
            setup.align_to_cross_section(workspace.session.cross_section(segments=16),
                clearance_mm=workspace.cycle_config.initial_clearance_mm,
                bend_id=workspace.session.active_bend_id)
            pair_log("PROFILE_LOADED", punch_file=punch.source_file, die_file=die.source_file,
                     punch_reversed=getattr(punch, "punch_reversed", False),
                     punch_validation=str(punch.validation_status), die_validation=str(die.validation_status),
                     assembly=None if virtual_mode else asdict(assembly),
                     tool_length_mode="VIRTUAL_ACTIVE_BEND" if virtual_mode else "PHYSICAL_CONTINUOUS")
            operations = snap[6]
            pinned = pinned_orientations(operations, dict(snap[7]), dict(snap[8]), set(snap[9]))
            review = review_pair(snap[0].fold_state, operations, snap[0].panel_vertices_xy,
                                 setup, pinned=pinned, weights=dict(snap[10]),
                                 backgauge_model=workspace.backgauge_model,
                                 fast_s=float(fast_pair_budget.value()), screen_s=PAIR_SCREEN_BUDGET_S,
                                 trace=pair_log, seed_candidates=seed_candidates)
            if review.candidate is not None:
                try:
                    strokes = verify_candidate_layout(review.candidate, operations,
                                                     snap[0].fold_state.bends, assembly, pinned)
                    pair_log("FAST_LAYOUT_COVERAGE", strokes=strokes)
                    punch_meta = next(t.metadata for t in snap[3].punches if t.tool_id == c.punch_id)
                    die_meta = next(t.metadata for t in snap[3].dies if t.tool_id == c.die_id)
                    # Staged bend force is not estimated from a final 90-degree
                    # target as if it were a single forming stroke.
                    requirements = snap[1]
                    if any(op.kind != "SINGLE" for op in operations):
                        requirements = tuple(replace(b, angle_deg=None) for b in requirements)
                    technology_report = assess_technology(requirements, c.opening_mm, punch_meta, die_meta,
                        state["technology"], groups=[g for g, _ in strokes])
                    state["technology_reports"][pair] = technology_report
                    pair_log("TECHNOLOGY_FAST_STROKES", report=technology_report)
                    if technology_report["blocked"]:
                        pair_log("TECHNOLOGY_REJECTED", reasons=technology_report["blocked"],
                                 candidate=review.candidate.to_dict())
                        review = PairFastReview("ESTIMATED_LIMIT_EXCEEDED", fast_report=review.fast_report,
                                                screen_report=review.screen_report)
                except ValueError as exc:
                    pair_log("FAST_LAYOUT_REJECTED", error=str(exc), candidate=review.candidate.to_dict())
                    review = PairFastReview("ERROR", fast_report=review.fast_report,
                                            screen_report=review.screen_report)
            state["reviews"][pair] = review
            pair_log("REVIEW_RESULT", status=review.status,
                     candidate=review.candidate.to_dict() if review.candidate else None,
                     elapsed_s=monotonic()-started)
        except Exception as exc:
            state["reviews"][pair] = PairFastReview("ERROR")
            pair_log("REVIEW_ERROR", error=str(exc), traceback=traceback.format_exc(),
                     elapsed_s=monotonic()-started)
        details.setPlainText(tr("auto_tool_reviewing") + ": " + str(len(state["reviews"])))
        QtCore.QTimer.singleShot(0, review_next)

    def poll():
        try:
            result, failure = state["queue"].get_nowait()
        except Empty:
            return
        timer.stop()
        if failure:
            search.setEnabled(True)
            both_orientations.setEnabled(True)
            material_box.setEnabled(True)
            stop.setEnabled(False)
            details.setPlainText(failure)
            return
        state["result"] = result
        variants = orientation_variants(result.candidates[:5],
                        state["snapshot"][3].punches,
                        enabled=state["both_orientations"], trace=log)
        # Preserve unreviewed inventory rows without mislabelling their orientation.
        state["variants"] = list(variants) + list(result.candidates[5:])
        state["pending"] = list(variants)
        state["reviewing"] = True
        log("SHORTLIST", candidates=[asdict(c) for c in result.candidates],
            rejected=result.rejected, complete=result.complete, examined=result.examined)
        QtCore.QTimer.singleShot(0, review_next)

    def start(*_):
        if busy():
            return
        state.update(result=None, reviews={}, rows=[], pending=[], variants=[], technology_reports={}, run=uuid4().hex,
                     both_orientations=False,
                     started=monotonic())
        choices.clear()
        apply.setEnabled(False)
        try:
            snap = _snapshot(workspace)
            if snap[-1] and not state["ignore_segments"]:
                raise ValueError(
                    "Virtual active-bend tool length is incompatible with segment assembly. "
                    "Enable the FAST option to ignore segments before automatic tooling selection."
                )
            state["technology"] = TechnologyInputs(None, None)
            continuous_lengths = {}
            if state["ignore_segments"]:
                # FreeCAD/OCC source loading is deliberately performed on the
                # GUI thread. The worker receives only measured scalar lengths.
                from freecad.bendseq.core.kinematics2d.native_tool_loader import (
                    load_native_punch, load_native_die,
                )
                virtual_mode = bool(snap[-1])
                if virtual_mode:
                    # Validate that each source FCStd has a usable, uniform
                    # cross-section and that the existing virtual-prism builder
                    # can construct the requested working length. The source
                    # file remains untouched; its physical length is diagnostic
                    # metadata only and is never treated as stock coverage.
                    for tool in snap[3].all_tools():
                        try:
                            loaded = (load_native_punch(
                                tool.fcstd_path, library_root=snap[3].library_root,
                                virtual_length_mm=float(snap[2]),
                                tool_length_mode="ACTIVE_BEND_LENGTH")
                                if tool.kind == "punch" else
                                load_native_die(
                                    tool.fcstd_path, library_root=snap[3].library_root,
                                    virtual_length_mm=float(snap[2]),
                                    tool_length_mode="ACTIVE_BEND_LENGTH"))
                            continuous_lengths[(tool.kind, tool.tool_id)] = float(snap[2])
                            log("CONTINUOUS_TOOL_LENGTH", tool_id=tool.tool_id, kind=tool.kind,
                                mode="VIRTUAL_ACTIVE_BEND", physical_source_length_mm=loaded.source_length_mm,
                                planning_length_mm=float(snap[2]),
                                geometry="VIRTUAL_PRISM_CROSS_SECTION_VALIDATED")
                        except Exception as length_error:
                            log("CONTINUOUS_TOOL_LENGTH_UNAVAILABLE", tool_id=tool.tool_id,
                                kind=tool.kind, mode="VIRTUAL_ACTIVE_BEND", error=str(length_error))
                else:
                    from freecad.bendseq.core.kinematics2d.verified_tool_spans import span_from_native_shape
                    for tool in snap[3].all_tools():
                        try:
                            loaded = (load_native_punch(tool.fcstd_path, library_root=snap[3].library_root)
                                      if tool.kind == "punch" else
                                      load_native_die(tool.fcstd_path, library_root=snap[3].library_root))
                            span = span_from_native_shape(loaded, tool.kind.upper())
                            continuous_lengths[(tool.kind, tool.tool_id)] = span[1] - span[0]
                            log("CONTINUOUS_TOOL_LENGTH", tool_id=tool.tool_id, kind=tool.kind,
                                mode="PHYSICAL", length_mm=span[1] - span[0],
                                source="verified_native_fcstd_shape")
                        except Exception as length_error:
                            log("CONTINUOUS_TOOL_LENGTH_UNAVAILABLE", tool_id=tool.tool_id,
                                kind=tool.kind, mode="PHYSICAL", error=str(length_error))
                state["continuous_lengths"] = continuous_lengths
            log("SIMPLE_ENTRY", fallback_reason=fallback_reason, seed_count=len(seed_candidates),
                advanced=False, operator_inputs=False, ignore_segments=state["ignore_segments"])
            if not snap[4].centres_mm:
                raise ValueError(
                    "Automatic tooling search cannot determine clamp positions. "
                    "Load a press-brake model with clamp geometry or define the clamp "
                    "layout once in the tooling-library configuration. FAST will not "
                    "invent machine clamp positions."
                )
            if not snap[0].can_reorder():
                raise ValueError(tr("auto_tool_stale"))
            log("STARTED", part=snap[0].part_label, bends=[asdict(b) for b in snap[1]],
                span_mm=snap[2], order=snap[5], operations=[asdict(o) for o in snap[6]],
                clamps=asdict(snap[4]), tool_count=len(snap[3].all_tools()),
                tools=[dict(id=t.tool_id, kind=t.kind, path=str(t.fcstd_path), metadata=t.metadata)
                       for t in snap[3].all_tools()], weights=dict(snap[10]),
                fast_pair_limit=5, pair_fast_budget_s=float(fast_pair_budget.value()),
                pair_screen_budget_s=PAIR_SCREEN_BUDGET_S,
                total_review_budget_s=review_budget_s(),
                fast_beam_width=32, fast_max_candidates=5,
                both_punch_orientations=state["both_orientations"], technology=asdict(state["technology"]),
                ignore_segments=state["ignore_segments"], continuous_lengths=continuous_lengths,
                continuous_length_mode=("VIRTUAL_ACTIVE_BEND" if snap[-1] else "PHYSICAL"))
        except Exception as exc:
            error("START_ERROR", exc)
            details.setPlainText(str(exc))
            return
        state["snapshot"] = snap
        cancel, queue = Event(), Queue()
        state["cancel"], state["queue"] = cancel, queue
        run_id = state["run"]
        _, bends, span, catalog, clamps = snap[:5]
        technology = state["technology"]
        if any(op.kind != "SINGLE" for op in snap[6]):
            bends = tuple(replace(b, angle_deg=None) for b in bends)
        def worker():
            def trace(event, **data):
                debug_event("AUTO_TOOL_" + event, run_id=run_id, **data)
            try:
                result = shortlist(catalog, bends, clamps, required_span_mm=span,
                                   cancelled=cancel.is_set, trace=trace, technology_inputs=technology,
                                   ignore_segments=state["ignore_segments"],
                                   continuous_lengths=continuous_lengths,
                                   continuous_length_mode=("VIRTUAL_ACTIVE_BEND" if snap[-1] else "PHYSICAL"))
                queue.put((result, None))
            except Exception as exc:
                trace("INVENTORY_ERROR", error=str(exc), traceback=traceback.format_exc())
                queue.put((None, str(exc)))
        search.setEnabled(False)
        both_orientations.setEnabled(False)
        material_box.setEnabled(False)
        stop.setEnabled(True)
        details.setPlainText(tr("auto_tool_searching"))
        timer.start()
        Thread(target=worker, daemon=True, name="BendSeqToolSelection").start()

    def cancel_search(*_):
        if state["cancel"] is not None and busy():
            state["cancel"].set()
            log("CANCEL_REQUESTED")

    def close(*_):
        state["closed"] = True
        cancel_search()

    def apply_pair(*_):
        c = selected()
        if c is None or busy():
            return
        review = state["reviews"].get(key(c))
        if (review is None or review.candidate is None
                or (not advanced.isChecked() and review.status not in SAMPLED_CLEAR)):
            return
        try:
            snap = valid_snapshot()
            if read_technology() != state["technology"]:
                raise ValueError(tr("auto_tool_stale"))
        except Exception as exc:
            error("APPLY_ERROR", exc)
            details.appendPlainText(str(exc))
            return
        candidate = review.candidate
        check_mesh = run_mesh.isChecked()
        run_id = state["run"]
        retry = check_mesh and retry_mesh.isChecked()
        ranked = [(row, state["reviews"][key(row)].candidate)
                  for row in state["rows"] if key(row) in state["reviews"]
                  and state["reviews"][key(row)].candidate is not None]
        attempts = attempt_order((c, candidate), ranked, retry=retry)
        # Carry the precise material/rating/actual-stroke assessment into
        # every retry, rather than only logging the originally selected pair.
        attempts = tuple((replace(row, technology=state["technology_reports"].get(key(row), row.technology)), seq)
                         for row, seq in attempts)
        log("APPLY_REQUESTED", punch=c.punch_id, die=c.die_id,
            candidate=candidate.to_dict(), mesh_requested=check_mesh,
            retry_enabled=retry, punch_reversed=c.punch_reversed,
            technology=state["technology_reports"].get(key(c), c.technology),
            attempts=[variant_key(x) for x, _ in attempts])
        dialog.accept()
        # Follow native FAST lifecycle: never mutate the CAD scene from a
        # contextual dialog's completion callback.
        QtCore.QTimer.singleShot(0, lambda: _start_attempts(
            workspace, tool_kind, snap, attempts, run_id, check_mesh, retry, QtCore))

    timer.timeout.connect(poll)
    search.clicked.connect(start)
    stop.clicked.connect(cancel_search)
    choices.currentIndexChanged.connect(refresh)
    advanced.toggled.connect(refresh)
    apply.clicked.connect(apply_pair)
    dialog.finished.connect(close)
    dialog.destroyed.connect(close)
    embed(workspace, dialog, tr("auto_tool_title"), "auto_tool_selection")
    QtCore.QTimer.singleShot(0, lambda: start() if not state["closed"] else None)


def _apply_selection(workspace, tool_kind, snap, c, candidate, run_id, check_mesh):
    def log(event, **data):
        debug_event("AUTO_TOOL_" + event, run_id=run_id, **data)

    old_setup = None
    old_assignments = None
    assignment_book = None
    changed = False
    sequence_applied = False
    try:
        if not workspace._playback_alive():
            log("APPLY_SKIPPED", reason="workspace_destroyed")
            return
        current = _snapshot(workspace)
        if (current[0] is not snap[0] or current[1:] != snap[1:]
                or not workspace.session.can_reorder() or workspace._task_progress_busy
                or workspace.timer.isActive() or workspace.playing):
            raise ValueError(tr("auto_tool_stale"))
        operations = snap[6]
        pinned = pinned_orientations(operations, dict(snap[7]), dict(snap[8]), set(snap[9]))
        assembly = ToolAssembly.from_plan(c.plan)
        strokes = verify_candidate_layout(candidate, operations, snap[0].fold_state.bends,
                                         assembly, pinned)
        if c.technology is not None:
            saved = c.technology
            material = Material(**saved["material"]) if saved["material"] is not None else None
            requirements = snap[1]
            if any(op.kind != "SINGLE" for op in operations):
                requirements = tuple(replace(b, angle_deg=None) for b in requirements)
            punch_meta = next(t.metadata for t in snap[3].punches if t.tool_id == c.punch_id)
            die_meta = next(t.metadata for t in snap[3].dies if t.tool_id == c.die_id)
            current_technology = assess_technology(requirements, c.opening_mm, punch_meta, die_meta,
                TechnologyInputs(material, saved["machine_limit_kn"]), groups=[g for g, _ in strokes])
            log("TECHNOLOGY_APPLY_RECHECK", report=current_technology)
            if current_technology != saved or current_technology["blocked"]:
                raise ValueError("Technology assessment changed or estimated load limit exceeded")
        log("APPLY_STARTED", punch=c.punch_id, die=c.die_id, candidate=candidate.to_dict(),
            strokes=strokes, mesh_requested=check_mesh, technology=c.technology)
        library_punch = workspace.tool_library.load_tool(c.punch_id, tool_kind.PUNCH, use_cache=False)
        punch = oriented_punch(library_punch, c.punch_reversed)
        die = workspace.tool_library.load_tool(c.die_id, tool_kind.DIE, use_cache=False)
        log("APPLY_ORIENTATION", punch=c.punch_id, library_default=library_punch.punch_reversed,
            actual=punch.punch_reversed, library_written=False)
        virtual_mode = bool(snap[-1])
        assignment_book = getattr(workspace.session, "tool_assignments", None)
        if assignment_book is not None:
            old_assignments = assignment_book.to_dict()
            incomplete_manual = [
                item.operation_id for item in assignment_book
                if item.mode is ToolAssignmentMode.MANUAL and not item.has_pair
            ]
            if incomplete_manual:
                raise ValueError(
                    "Complete the manual punch/die pair for: "
                    + ", ".join(incomplete_manual)
                )
            manual_pairs = {
                (item.punch_tool_id, item.die_tool_id, item.punch_reversed)
                for item in assignment_book
                if item.mode is ToolAssignmentMode.MANUAL and item.has_pair
            }
            selected_pair = (c.punch_id, c.die_id, bool(punch.punch_reversed))
            if manual_pairs and any(pair != selected_pair for pair in manual_pairs):
                raise ValueError(
                    "Auto Tool Selection uses one pair for AUTO rows. "
                    "A different MANUAL operation pair is pinned; use FAST with the per-operation assignments."
                )
        setup = replace(workspace.tooling_setup, tool_assembly=None,
                        match_active_bend_length=virtual_mode, punch_section_offsets_xm=(),
                        die_section_offsets_xm=())
        setup.select_punch(punch)
        setup.select_die(die)
        if not virtual_mode:
            setup.set_tool_assembly(assembly)
            from freecad.bendseq.core.kinematics2d.verified_tool_spans import verified_fixed_tool_spans
            log("APPLY_SOURCE_CAD_VERIFY_STARTED", assembly=asdict(assembly))
            verified = verified_fixed_tool_spans(setup)
            log("APPLY_SOURCE_CAD_VERIFY_RESULT", report=verified.to_dict())
        else:
            setup.set_match_active_bend_length(True, workspace._active_bend_length_mm())
            log("APPLY_VIRTUAL_LENGTH_MODE", mode="ACTIVE_BEND_LENGTH",
                physical_source_lengths_are_not_stock=True,
                active_bend_length_mm=workspace._active_bend_length_mm())
        old_setup = replace(workspace.tooling_setup)
        changed = True
        workspace.select_punch(punch)
        workspace.select_die(die)
        if (getattr(workspace.tooling_setup.punch, "tool_id", None) != c.punch_id
                or getattr(workspace.tooling_setup.die, "tool_id", None) != c.die_id
                or workspace.tooling_setup.punch.punch_reversed != punch.punch_reversed):
            raise ValueError(tr("auto_tool_apply_error"))
        log("APPLY_LAYOUT_STARTED", assembly=None if virtual_mode else asdict(assembly),
            tool_length_mode="VIRTUAL_ACTIVE_BEND" if virtual_mode else "PHYSICAL_CONTINUOUS")
        if virtual_mode:
            workspace._apply_tool_assembly(None)
            blocked = workspace.virtual_tool_len_checkbox.blockSignals(True)
            try:
                workspace.virtual_tool_len_checkbox.setChecked(True)
            finally:
                workspace.virtual_tool_len_checkbox.blockSignals(blocked)
            workspace._on_virtual_tool_length_toggled(True)
            if not workspace.tooling_setup.match_active_bend_length:
                raise RuntimeError("Virtual active-bend tool length was not enabled")
        else:
            workspace._apply_tool_assembly(assembly)
            if workspace.tooling_setup.tool_assembly != assembly:
                raise RuntimeError("Selected assembly was not applied")
        if assignment_book is not None:
            operations_for_assignment = tuple(workspace.session.controller.operation_steps)
            assignment_book.reconcile(operations_for_assignment)
            for operation in operations_for_assignment:
                assignment = assignment_book.get(operation.operation_id)
                if assignment is not None and assignment.mode is ToolAssignmentMode.AUTO:
                    assignment_book.set(replace(
                        assignment,
                        punch_tool_id=c.punch_id,
                        die_tool_id=c.die_id,
                        punch_reversed=bool(punch.punch_reversed),
                        status=ToolAssignmentStatus.PENDING,
                        reason="Auto Tool Selection pair applied; Mesh collision review required.",
                        tooling_identity="",
                    ))
            workspace.press_cycle = None
            workspace._press_cycle_tool_assignment_signature = None
            workspace._update_operation_tooling_columns()
        log("APPLY_SEQUENCE_STARTED", candidate=candidate.to_dict(), pinned=pinned)
        # Use the same code path as the normal FAST result dialog.
        workspace._set_task_result("FAST", "running", tr("apply_unverified_sequence"))
        if workspace._apply_fast_sequence_candidate(candidate, snap[0].controller,
                                                     operations, pinned, 0) is not True:
            raise RuntimeError("Existing FAST sequence application did not complete")
        sequence_applied = True
        actual = tuple(op.operation_id for op in workspace.session.controller.operation_steps)
        actual_orientations = workspace._effective_operation_orientation_map()
        if (actual != tuple(candidate.operation_ids)
                or any(actual_orientations.get(k) != v for k, v in candidate.orientations().items())
                or (not virtual_mode and workspace.tooling_setup.tool_assembly != assembly)
                or (virtual_mode and not workspace.tooling_setup.match_active_bend_length)
                or workspace.tooling_setup.punch.punch_reversed != punch.punch_reversed):
            raise RuntimeError("Applied order, orientation or layout differs from FAST candidate")
        log("APPLY_RESULT", punch=c.punch_id, die=c.die_id, order=actual,
            orientations=actual_orientations,
            assembly=None if virtual_mode else asdict(assembly),
            tool_length_mode="VIRTUAL_ACTIVE_BEND" if virtual_mode else "PHYSICAL_CONTINUOUS",
            punch_reversed=punch.punch_reversed,
            evidence="APPLIED_UNVERIFIED_3D", mesh_requested=check_mesh)
        return workspace._mesh_preview_identity(), _snapshot(workspace)
    except Exception as exc:
        log("APPLY_ERROR", error=str(exc), traceback=traceback.format_exc(),
            changed_tooling=changed, sequence_applied=sequence_applied)
        if changed and not sequence_applied and old_setup is not None and workspace._playback_alive():
            try:
                # Preserve object identity; the press-cycle controller may refer to it.
                workspace.tooling_setup.__dict__.update(old_setup.__dict__)
                blocked = workspace.virtual_tool_len_checkbox.blockSignals(True)
                try:
                    workspace.virtual_tool_len_checkbox.setChecked(old_setup.match_active_bend_length)
                finally:
                    workspace.virtual_tool_len_checkbox.blockSignals(blocked)
                if old_assignments is not None and workspace.session is not None:
                    workspace.session.tool_assignments = BendToolAssignmentBook.from_dict(
                        old_assignments
                    )
                    workspace._press_cycle_tool_assignment_signature = None
                    workspace._update_operation_tooling_columns()
                workspace.press_cycle = None
                workspace._refresh_tooling_combos()
                workspace._update_tooling_status_label()
                workspace.draw()
                log("APPLY_TOOLING_ROLLBACK")
            except Exception as rollback:
                log("APPLY_ROLLBACK_ERROR", error=str(rollback), traceback=traceback.format_exc())
        if workspace._playback_alive():
            workspace.status.setText("Auto Tool Selection: " + str(exc))


def _start_attempts(workspace, tool_kind, snap, attempts, run_id, check_mesh, retry, QtCore):
    """Only the user-approved bounded shortlist; no hidden changes after errors."""
    started = monotonic()
    history = []
    initial_pins = pinned_orientations(snap[6], dict(snap[7]), dict(snap[8]), set(snap[9]))

    def log(event, **data):
        debug_event("AUTO_TOOL_" + event, run_id=run_id, **data)

    def finish(reason):
        log("RETRY_FINISHED", reason=reason, attempts=history,
            elapsed_s=monotonic()-started,
            evidence="SAMPLED_ONLY_NOT_CONTINUOUS_CERTIFICATION")
        if workspace._playback_alive() and check_mesh:
            workspace.status.setText(tr("auto_tool_retry_summary",
                outcome=reason, count=len(history)))
        # The last applied configuration remains visible with its own Mesh
        # evidence; never silently restore or label another candidate clear.

    def attempt(index, expected_snapshot, expected_identity=None):
        if not workspace._playback_alive():
            finish("WORKSPACE_DESTROYED")
            return
        try:
            if (workspace.session is None or workspace._task_progress_busy
                    or workspace.timer.isActive() or workspace.playing):
                finish("SETUP_CHANGED_OR_BUSY")
                return
            current = _snapshot(workspace)
            if (current[0] is not expected_snapshot[0] or current[1:] != expected_snapshot[1:]
                    or (expected_identity is not None and workspace._mesh_preview_identity() != expected_identity)):
                finish("SETUP_CHANGED_OR_BUSY")
                return
            if pinned_orientations(current[6], dict(current[7]), dict(current[8]), set(current[9])) != initial_pins:
                finish("OPERATOR_PINS_CHANGED")
                return
            remaining = TOTAL_MESH_BUDGET_S - (monotonic() - started)
            if retry and remaining <= 0:
                finish("TOTAL_BUDGET_EXCEEDED")
                return
            tool, candidate = attempts[index]
            record = dict(attempt=index+1, punch=tool.punch_id, die=tool.die_id,
                          order=list(candidate.operation_ids),
                          punch_reversed=getattr(tool, "punch_reversed", None))
            history.append(record)
            log("RETRY_ATTEMPT_STARTED", **record, remaining_budget_s=remaining if retry else None)
            applied = _apply_selection(workspace, tool_kind, current, tool, candidate, run_id, check_mesh)
            if applied is None:
                record["outcome"] = "APPLY_ERROR"
                finish("APPLY_ERROR")
                return
            identity, post_snapshot = applied
            if not check_mesh:
                record["outcome"] = "APPLIED_UNVERIFIED_3D"
                finish(record["outcome"])
                return
            def check():
                try:
                    if (not workspace._playback_alive() or workspace.session is None
                            or workspace._task_progress_busy or workspace.timer.isActive() or workspace.playing
                            or workspace._mesh_preview_identity() != identity):
                        log("MESH_SKIPPED", attempt=index+1, reason="setup_changed_or_busy")
                        finish("SETUP_CHANGED_OR_BUSY")
                        return
                    now = _snapshot(workspace)
                    if now[0] is not post_snapshot[0] or now[1:] != post_snapshot[1:]:
                        finish("SETUP_CHANGED_OR_BUSY")
                        return
                    remaining = TOTAL_MESH_BUDGET_S - (monotonic() - started)
                    if retry and remaining <= 0:
                        finish("TOTAL_BUDGET_EXCEEDED")
                        return
                    report = workspace._run_mesh_sequence_check(
                        auto_tool_run_id=run_id, auto_tool_attempt=index+1,
                        budget_cap_seconds=remaining if retry else None)
                    if not workspace._playback_alive():
                        finish("WORKSPACE_DESTROYED")
                        return
                    if workspace.session is None or workspace._mesh_preview_identity() != identity:
                        finish("SETUP_CHANGED_OR_BUSY")
                        return
                    outcome = mesh_outcome(report, candidate.operation_ids)
                    record.update(outcome=outcome,
                                  findings=len(report.get("findings", ())) if isinstance(report, dict) else None,
                                  elapsed_s=report.get("elapsed_seconds") if isinstance(report, dict) else None)
                    log("MESH_FINISHED", **record, returned_report=report is not None)
                    action = next_action(outcome, len(attempts)-index-1,
                                         TOTAL_MESH_BUDGET_S-(monotonic()-started)) if retry else outcome
                    log("RETRY_DECISION", attempt=index+1, outcome=outcome, action=action)
                    if action == "RETRY":
                        # Reuse the exact post-apply input snapshot. Any change
                        # while Mesh was running cancels the alternative.
                        QtCore.QTimer.singleShot(0, lambda: attempt(index+1, post_snapshot, identity))
                    else:
                        finish(action)
                except Exception as exc:
                    log("MESH_ERROR", attempt=index+1, error=str(exc), traceback=traceback.format_exc())
                    finish("ERROR")
            QtCore.QTimer.singleShot(0, check)
        except Exception as exc:
            log("RETRY_ERROR", attempt=index+1, error=str(exc), traceback=traceback.format_exc())
            finish("ERROR")

    attempt(0, snap)
