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
                                   on_collision=None, trace=lambda *a, **k: None):
    """Prepare exact assigned native tool meshes and screen the full operation list."""
    started = perf_counter()
    order = tuple(op.operation_id for op in session.controller.operation_steps)

    def check_budget():
        if perf_counter() - started >= budget_seconds:
            raise MeshBudgetExpired

    try:
        if not order:
            raise ValueError("No operations to check")
        operations = tuple(session.controller.operation_steps)
        sections, zones = build_operation_cross_sections(
            session.fold_state, operations, session.panel_vertices_xy,
            segments=16,
        )
        cycle, identities = build_operation_tool_cycle(
            session.controller, base_tooling, assignment_book, profiles,
            orientations, session.panel_vertices_xy, config,
            cross_sections_by_operation=sections,
            clearance_mm=float(config.initial_clearance_mm),
            bend_zones_by_operation=zones,
        )
        if cycle.operation_setup is None or len(cycle.operation_setup) != len(order):
            raise ValueError("Per-operation cycle layout does not cover every operation")
        check_budget()
        meshes = {}
        for operation_id, (tooling, _midpoint) in zip(order, cycle.operation_setup):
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
                tooling_identity=identities[operation_id],
                virtual_length_mm=virtual_length,
                facets={kind: len(value[1]) for kind, value in pair.items()},
            )
        check_budget()
        report = screen_mesh_sequence(
            session, cycle, order,
            budget_seconds=max(0.001, budget_seconds - (perf_counter() - started)),
            min_overlap_mm3=min_overlap_mm3,
            progress=progress, on_collision=on_collision,
            operation_tool_meshes=meshes, trace=trace,
        )
        report.setdefault("scope", "PER_OPERATION_TOOLING_SAMPLED")
        report["tooling_assignments"] = {
            operation_id: {
                "punch_tool_id": assignment_book.get(operation_id).punch_tool_id,
                "die_tool_id": assignment_book.get(operation_id).die_tool_id,
                "mode": assignment_book.get(operation_id).mode.value,
                "identity": identities[operation_id],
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
