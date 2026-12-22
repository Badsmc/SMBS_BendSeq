"""A single-pass front editor sharing the program's stock and station compiler."""
from dataclasses import replace
from math import dist

from .localization import tr
from ..bcode.model import Station


def initial_layout(step, setup, cfg, stock):
    """Keep actual stock lengths, hands and existing machine coordinates."""
    bound = getattr(setup, "station_layout", None)
    if bound:
        return bound.layout
    x = setup.station_xm_mm
    pieces = []
    for index, kind in enumerate(("punch", "die")):
        tool = getattr(setup, kind)
        if not tool:
            continue
        row = setup.virtual_segments[index] if setup.virtual_segments else ()
        spans = getattr(setup, kind + "_section_spans_xm")
        if not spans and row:
            from ..core.kinematics2d.virtual_segments import preview_spans
            spans = preview_spans(row, sum(part[0] for part in row), x)
        if not spans and not setup.match_active_bend_length and tool.length_mm:
            spans = ((x-tool.length_mm/2, x+tool.length_mm/2),)
        for i, (left,right) in enumerate(spans):
            side = (row[i][1] or "") if i < len(row) else ""
            matches = [p for p in stock if p.kind == kind and p.tool == tool.tool_id
                       and abs(p.length-(right-left)) < 1e-6 and p.side == side
                       and (not side or abs(p.cut-row[i][2]) < 1e-6)]
            if len(matches) != 1:
                return None
            pieces.append(replace(matches[0], x=(left+right)/2,
                                  reverse=bool(getattr(tool,"punch_reversed",False)) if index == 0 else False))
    if not pieces:
        return None
    return Station(step.operation_id, x, tuple(cfg.centres_mm), tuple(pieces))


def open_station(parent, panel, step, setup, C, G, W):
    from .station_editor import build
    session = panel.session
    length = dist(*session.fold_state.bends[step.bend_id].axis_xyz)
    original = panel._operation_overrides.get(step.operation_id)

    class Editor(W.QDialog):
        def guard(self, task):
            try:
                if (panel.session is not session or step not in session.controller.operation_steps
                        or panel._operation_overrides.get(step.operation_id) is not original):
                    raise ValueError(tr("part_sequence_or_tooling_has_changed"))
                if panel._task_progress_busy or panel.timer.isActive() or panel._manual_selection_enabled:
                    raise ValueError(tr("finish_edit"))
                self.status.clear()
                task()
            except Exception as exc:
                self.status.setText("⚠ " + str(exc)[:700])

    page = Editor(parent)
    page.setObjectName("SMBS_OperationStation")
    page.setAttribute(C.Qt.WA_DeleteOnClose)
    page.setWindowTitle(f"{tr('tool_layout')} · {step.operation_id} · {length:.2f} mm")
    page.resize(980,540)
    page.dirty = False
    page.editor = W.QWidget(page)
    page.status = W.QLabel()
    page.status.setWordWrap(True)
    page.status.setTextFormat(C.Qt.PlainText)
    body = W.QVBoxLayout(page)
    body.addWidget(page.editor,1)
    body.addWidget(page.status)
    build(page,panel,C,G,W,operation=step,seed=setup)
    for button in page.findChildren(W.QPushButton):
        button.setAutoDefault(False)
    page.guard(page.refresh)
    page.accepted.connect(parent.accept)
    page.open()
    return page
