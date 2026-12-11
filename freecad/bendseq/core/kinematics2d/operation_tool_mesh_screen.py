"""Per-operation Mesh/OCC screening using the same tooling as playback."""
from math import isfinite
from time import perf_counter
import traceback

from .mesh_sequence_screen import (
    MeshBudgetExpired, native_tool_meshes, screen_mesh_sequence,
)
from .operation_tooling_cycle import (
    build_operation_cross_sections, build_operation_tool_cycle,
)


def screen_operation_tool_sequence(session, base_tooling, assignment_book, profiles,
                                   orientations, config, *, budget_seconds=60.0,
                                   min_overlap_mm3=1e-4, progress=None,
                                   on_collision=None, trace=lambda *a, **k: None,
                                   operation_ids=None, clamps=None,
                                   library_root=None, preview_cycle=None):
    """Prepare exact assigned native tool meshes and screen the requested operations."""
    started = perf_counter()
    all_operations = tuple(session.controller.operation_steps)
    all_order = tuple(op.operation_id for op in all_operations)
    order = all_order if operation_ids is None else tuple(str(value) for value in operation_ids)
    if len(set(order)) != len(order) or any(value not in all_order for value in order):
        raise ValueError("Requested Mesh operations must be unique members of the active sequence")
    selected = set(order)

    def check_budget():
        if perf_counter() - started >= budget_seconds:
            raise MeshBudgetExpired

    try:
        if not order:
            raise ValueError("No operations to check")
        # Prefer the exact cycle already used by the live simulation. Rebuilding
        # it here used a different rear-frame input (panel_vertices_xy instead of
        # the simulation's rear-frame provider), which could rotate the workpiece
        # differently in Mesh. It also repeated cross-section/OCC preparation.
        if preview_cycle is None:
            # Compatibility path for callers without a live simulation cycle.
            sections, zones = build_operation_cross_sections(
                session.fold_state, all_operations, session.panel_vertices_xy,
                segments=16,
            )
            cycle, identities = build_operation_tool_cycle(
                session.controller, base_tooling, assignment_book, profiles,
                orientations, session.panel_vertices_xy, config,
                cross_sections_by_operation=sections,
                clearance_mm=float(config.initial_clearance_mm),
                bend_zones_by_operation=zones,
            )
        else:
            cycle = preview_cycle
            if getattr(cycle, "sequence", None) is not session.controller:
                raise ValueError("Mesh cycle does not belong to the active simulation sequence")
            cycle.loading_orientation_by_bend = dict(orientations or {})
            identities = dict(
                getattr(cycle, "operation_tooling_identities", {}) or {}
            )
        if cycle.operation_setup is None or len(cycle.operation_setup) != len(all_order):
            raise ValueError("Per-operation cycle layout does not cover every operation")
        check_budget()
        meshes = {}
        for operation_id, (tooling, _midpoint) in zip(all_order, cycle.operation_setup):
            if operation_id not in selected:
                continue
            check_budget()
            operation = next(
                op for op in session.controller.operation_steps
                if op.operation_id == operation_id
            )
            bend = session.fold_state.bends[operation.bend_id]
            points = bend.axis_xyz
            length_mm = sum(
                (float(a) - float(b)) ** 2 for a, b in zip(*points)
            ) ** 0.5
            virtual_length = (
                length_mm if tooling.match_active_bend_length else None
            )
            pair = {}
            for kind, tool, triangles in native_tool_meshes(
                tooling, virtual_length, check_budget
            ):
                check_budget()
                if kind in pair or not triangles:
                    raise ValueError(
                        f"{operation_id}: missing or duplicate {kind} native mesh"
                    )
                pair[kind] = (tool, triangles)
            if set(pair) != {"punch", "die"}:
                raise ValueError(
                    f"{operation_id}: both assigned punch and die require native CAD meshes"
                )
            meshes[operation_id] = pair
            trace(
                "OPERATION_TOOLS_READY", operation=operation_id,
                punch_tool_id=tooling.punch.tool_id,
                die_tool_id=tooling.die.tool_id,
                tooling_identity=identities.get(operation_id, ""),
                virtual_length_mm=virtual_length,
                facets={kind: len(value[1]) for kind, value in pair.items()},
            )
        check_budget()
        native_scene = None
        if clamps is not None and library_root is not None:
            from .operation_machine_scene import OperationMachineSceneSampler
            native_scene = OperationMachineSceneSampler(
                session, meshes, clamps, library_root, check_budget, trace,
            )
        report = screen_mesh_sequence(
            session, cycle, order,
            budget_seconds=max(0.001, budget_seconds - (perf_counter() - started)),
            min_overlap_mm3=min_overlap_mm3,
            progress=progress, on_collision=on_collision,
            operation_tool_meshes=meshes, trace=trace,
            native_scene=native_scene,
        )
        report.setdefault("scope", "PER_OPERATION_TOOLING_SAMPLED")
        if native_scene is not None:
            report["native_machine_scene_checked"] = True
            report["machine_scene_unchecked"] = list(native_scene.unchecked)
        else:
            report["native_machine_scene_checked"] = False
            report["machine_scene_unchecked"] = [
                "MACHINE_BODY_CAD_NOT_REQUESTED", "CLAMPS_NOT_CHECKED",
            ]
        report["tooling_assignments"] = {
            operation_id: {
                "punch_tool_id": assignment_book.get(operation_id).punch_tool_id,
                "die_tool_id": assignment_book.get(operation_id).die_tool_id,
                "mode": assignment_book.get(operation_id).mode.value,
                "identity": identities.get(operation_id, ""),
            }
            for operation_id in order
        }
    except Exception as exc:
        reason = "TIME_BUDGET" if isinstance(exc, MeshBudgetExpired) else (
            f"{type(exc).__name__}: {exc}"
        )
        trace("PREPARATION_ERROR", error=reason, traceback=traceback.format_exc())
        report = dict(
            completed=[], pending=list(order), findings=[], unresolved=[],
            conditional_findings=[], forming_contact_slivers=[], samples=0,
            reason=reason, scope="PER_OPERATION_TOOLING_NOT_COMPLETED",
            tooling_assignments={},
        )
    report["elapsed_seconds"] = perf_counter() - started
    trace("FINISHED", report=report)
    return report
