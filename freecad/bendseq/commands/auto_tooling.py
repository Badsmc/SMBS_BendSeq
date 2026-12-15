"""On-demand library selection for the fixed manual operation timeline."""
from dataclasses import replace
from math import dist

from ..core.kinematics2d.flange_die_check import assess_flanges
from ..core.kinematics2d.mesh_sequence_screen import screen_mesh_sequence
from ..core.kinematics2d.tooling_25d import ToolKind, ValidationStatus
from ..core.kinematics2d.verified_tool_spans import verified_fixed_tool_spans
from ..ui.localization import tr, tr_message


def candidate_setup(base, punch, die, length, clamps=None):
    same = all(getattr(base, kind) == tool for kind, tool in
               (("punch", punch), ("die", die)))
    setup = replace(base, punch=punch, die=die, active_bend_length_mm=length)
    if not same:
        setup.tool_assembly = None
        setup.punch_section_offsets_xm = setup.die_section_offsets_xm = ()
    if not setup.match_active_bend_length:
        if clamps is not None and clamps.centres_mm and not setup.tool_assembly:
            from ..core.kinematics2d.segment_assembly_planner import read_inventory, plan_pair_for_bend
            from ..core.kinematics2d.tooling_assembly import ToolAssembly
            from ..user_data_migration import relocated_path
            stock = [read_inventory(relocated_path(t.source_file)) for t in (punch, die)]
            if all(stock):
                plan = plan_pair_for_bend(*stock, length, clamps)
                if plan["status"] == "NO_INVENTORY_COMBINATION":
                    return None
                setup.set_tool_assembly(ToolAssembly.from_plan(plan))
        spans = verified_fixed_tool_spans(setup)
        for low, high in (spans.punch_span_xm, spans.die_span_xm):
            if low > -length / 2 + 1e-6 or high < length / 2 - 1e-6:
                return None
    return setup


def select_tools(session, cycle, steps, tools, budget, overlap, progress, clamps=None, *, previews=None):
    valid = [t for t in tools if t.validation_status != ValidationStatus.INVALID]
    punches = [t for t in valid if t.kind == ToolKind.PUNCH]
    dies = [t for t in valid if t.kind == ToolKind.DIE]
    short = {d.tool_id: dict(assess_flanges(session, d)["short_bends"]) for d in dies}
    chosen, blocked, incomplete = {}, [], {}
    preferred = cycle.tooling
    for index, step in enumerate(steps):
        op = step.operation_id
        length = dist(*session.fold_state.bends[step.bend_id].axis_xyz)
        # Keep the die if possible, then prefer the last successful punch.
        dies.sort(key=lambda d: d.tool_id != getattr(preferred.die, "tool_id", None))
        punches.sort(key=lambda p: p.tool_id != getattr(preferred.punch, "tool_id", None))
        error = None
        example = None
        for die in dies:
            if step.bend_id in short[die.tool_id]:
                continue
            for punch in punches:
                progress(index, op, punch, die)
                try:
                    setup = candidate_setup(cycle.tooling, punch, die, length, clamps)
                    if setup is None:
                        continue
                    report = screen_mesh_sequence(
                        session, cycle, (op,), start_index=index, operation_tools={op: setup},
                        budget_seconds=budget, min_overlap_mm3=overlap)
                except Exception as exc:
                    error = tr_message(exc) or type(exc).__name__
                    continue
                if previews is not None:
                    # Keep one coherent tool pose per operation, preferring
                    # confirmed interference to conditional end-zone overlap.
                    hits = tuple(report["findings"]) + tuple(
                        dict(hit, conditional=True) for hit in report["conditional_findings"])
                    if hits and (example is None or
                                 (example[1][0].get("conditional") and report["findings"])):
                        example = (setup, hits)
                if report["pending"] or report["unresolved"] or not report["samples"]:
                    error = (tr("auto_tooling_timeout") if report["reason"] == "TIME_BUDGET"
                             else tr_message(report["reason"]) or tr("the_check_is_incomplete"))
                    continue
                if not report["findings"] and not report["conditional_findings"]:
                    chosen[op] = preferred = setup
                    break
            if op in chosen:
                break
        if op not in chosen:
            if example is not None:
                previews[op] = example
            if error:
                incomplete[op] = error
            else:
                blocked.append(op)
    return chosen, blocked, incomplete


def run(panel, QtCore, QtWidgets):
    if panel._task_progress_busy or panel.timer.isActive():
        return
    box = QtWidgets.QMessageBox
    title = tr("auto_tooling")
    steps = panel.session.controller.operation_steps
    prefix = tuple(panel._manual_sequence_prefix)
    if not steps or prefix != tuple(panel.session.bend_order):
        box.warning(panel, title, tr("auto_tooling_order"))
        return
    from ..ui.mesh_preferences import mesh_defaults

    def progress(index, op, punch, die):
        panel.status.setText(f"{title} {index+1}/{len(steps)} · {op} · {punch.name} / {die.name}")
        QtWidgets.QApplication.processEvents(QtCore.QEventLoop.ExcludeUserInputEvents)

    panel._set_task_busy(True)
    try:
        cycle = panel._ensure_press_cycle_controller()
        key = panel._tool_plan_key()
        previews = {}
        chosen, blocked, incomplete = select_tools(
            panel.session, cycle, steps, panel.tool_library.list_tools(), *mesh_defaults(), progress,
            None if cycle.tooling.match_active_bend_length else panel._current_clamp_config(),
            previews=previews)
        if key != panel._tool_plan_key():
            raise ValueError(tr("part_sequence_or_tooling_has_changed"))
        panel._auto_plan = (key, chosen)
        panel._latest_mesh_collision = None
        panel._set_collision_views(
            tuple(hit for _, hits in previews.values() for hit in hits),
            {op: setup for op, (setup, _) in previews.items()},
        )
        panel._set_task_result("Mesh", "idle", tr("this_part_has_not_been_checked_yet"))
        panel._update_3d_preview(force=True)
        lines = []
        if blocked:
            lines.append(tr("auto_tooling_failed") + " " + ", ".join(blocked))
        if incomplete:
            lines.append(tr("the_check_is_incomplete") + " " +
                         ", ".join(f"{op} ({reason})" for op, reason in incomplete.items()))
        success = not lines
        if success:
            lines.append(tr("auto_tooling_ok"))
        else:
            lines.append(tr("auto_tooling_fallback"))
        panel.status.setText(lines[0])
        lines.extend(f"{op} · {s.punch.name} / {s.die.name}" for op, s in chosen.items())
        if previews:
            lines.append("\n" + tr("show_collision_in_3d"))
            lines.extend(f"{op} · {s.punch.name} / {s.die.name}" for op, (s, _) in previews.items())
        (box.information if success else box.warning)(panel, title, "\n".join(lines))
    except Exception as exc:
        box.warning(panel, title, tr_message(exc))
    finally:
        panel._set_task_busy(False)
