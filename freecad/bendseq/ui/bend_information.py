"""Bend schedule and flat-pattern geometry for a FreeCAD drawing."""
from __future__ import annotations
from freecad.bendseq.ui.item_views import click_only_rows
from freecad.bendseq.ui.localization import tr

from collections import Counter
from dataclasses import replace
from math import cos, dist, radians, sin
from freecad.bendseq.paths import TEMPLATES
from string import ascii_uppercase
from traceback import format_exc

from freecad.bendseq.core.kinematics2d.developer_debug_log import debug_event

from freecad.bendseq.integration.document_group import group_document_objects
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampValidatorError
from freecad.bendseq.core.kinematics2d.segment_assembly_planner import plan_pair_for_bend

HEADERS = ("operation_no", "line", "operation", "stage", "gauge_s_mm",
           "flat_flange_mm", "target_angle",
           "punch_mm_qty", "die_mm_qty")
OPERATION_NAMES = {"SINGLE": "bend", "PREBEND": "prebend", "FINISH": "finish_bend"}


def _format_segments(lengths):
    counts = Counter(round(length, 6) for length in lengths)
    return " + ".join(f"{length:g}×{count}" for length, count in counts.items())


def bend_rows(workspace, *, include_gauge=True):
    session = workspace.session
    controller = session.controller
    setup = workspace.tooling_setup
    from ..bcode.workspace import assignments
    assigned = assignments(workspace)
    dimensions = None
    if include_gauge and hasattr(workspace, "_effective_operation_orientation_map") and hasattr(session, "graph"):
        from .operation_dimensions import planned_dimensions
        dimensions = planned_dimensions(workspace, workspace._effective_operation_orientation_map(), assigned)
    applied = (setup.punch_section_spans_xm, setup.die_section_spans_xm)
    inputs = None
    error = "—"
    if setup.punch is not None and setup.die is not None and not all(applied):
        try:
            punch_stock, die_stock, config = workspace._tool_assembly_inputs(require_pair=False)
            machine = getattr(getattr(workspace, "_preview_3d", None), "_machine", None)
            if not config.centres_mm and machine is not None:
                config = replace(config, positions_mm=tuple(
                    (left + right) / 2 for left, right in machine.clamp_spans
                ))
            inputs = punch_stock, die_stock, config
        except (OSError, ValueError, ClampValidatorError) as exc:
            error = str(exc)
    layouts = {}
    rows = []
    for index, operation in enumerate(controller.operation_steps):
        bend_id = operation.bend_id
        bend = session.fold_state.bends[bend_id]
        if dimensions is not None:
            reading = dimensions.get(operation.operation_id)
            stop_text = reading.gauge.table_value() if reading is not None else "—"
        else:
            gauge = workspace._backgauge_preview_position(index) if include_gauge else None
            stop = gauge[0] if gauge else None
            stop_text = f"{stop.s_mm:.2f}" if stop is not None else "—"
        flange = session.local_bend_dimensions_mm.get(bend_id)
        plan = {}
        active = assigned.get(operation.operation_id, setup)
        # Inventory suggestions belong only to the base setup. A manual or
        # automatic pass carries its own actual spans or virtual segments.
        if inputs is not None and active is setup:
            length = dist(*bend.axis_xyz)
            if length not in layouts:
                punch_stock, die_stock, config = inputs
                layouts[length] = plan_pair_for_bend(punch_stock, die_stock, length, config)
            plan = layouts[length]
        tools = []
        parts = active.virtual_segments
        for num, kind in enumerate(("punch", "die")):
            spans = getattr(active, kind + "_section_spans_xm")
            if parts and parts[num]:
                tools.append(_format_segments(length for length, _, _ in parts[num]))
                continue
            if spans:
                tools.append(_format_segments(right - left for left, right in spans))
                continue
            section_plan = plan.get("punch_preview", plan) if kind == "punch" else plan
            segments = section_plan.get(kind + "_segments", ())
            if segments:
                tools.append(_format_segments(segment["length_mm"] for segment in segments))
            elif active is not setup or getattr(active, kind) is None:
                tools.append("—")
            else:
                tools.append(tr("no_layout") if inputs is not None else error)
        rows.append((str(index + 1), bend_id, operation.operation_id,
                     tr(OPERATION_NAMES[operation.kind]),
                     stop_text,
                     f"{flange:.2f}" if flange is not None else "—",
                     f"{operation.target_angle_deg:+.2f}", *tools))
    return rows


def _flat_techdraw_views(document, drawing):
    """Reuse top views of this source, or make a dedicated TechDraw page."""
    import FreeCAD as App
    import TechDraw  # Registers native TechDraw document types.

    views = [
        (page, view)
        for page in document.Objects if page.TypeId == "TechDraw::DrawPage"
        for view in page.Views
        if (view.TypeId == "TechDraw::DrawViewPart"
            and list(view.Source) == [drawing] and not view.Perspective
            and view.Direction.z > 0
            and abs(view.Direction.x) + abs(view.Direction.y) < 1e-7
            and view.XDirection.x > 0 and abs(view.XDirection.y) < 1e-7)
    ]
    if views:
        return views

    page = document.addObject("TechDraw::DrawPage", "SMBS_BendPage")
    page.Label = tr("smbs_bend_drawing")
    template = document.addObject("TechDraw::DrawSVGTemplate", "SMBS_BendTemplate")
    template.Template = str(TEMPLATES / "SMBS_A3_Landscape.svg")
    page.Template = template
    view = document.addObject("TechDraw::DrawViewPart", "SMBS_BendView")
    view.Label = tr("flat_pattern_with_bend_lines")
    view.Direction = App.Vector(0, 0, 1)
    view.XDirection = App.Vector(1, 0, 0)
    view.Source = [drawing]
    view.ScaleType = "Custom"
    bounds = drawing.Shape.BoundBox
    view.Scale = min(1.0, 290 / max(1.0, bounds.XLength),
                     230 / max(1.0, bounds.YLength))
    page.addView(view)
    view.X, view.Y = 210, 148.5
    return [(page, view)]


def _update_bend_callouts(document, page, view, session, center):
    """Anchor native text callouts to the view without adding OCC edges."""
    prefix = f"SMBS_Callout_{view.Name}_"
    old = {obj.Name: obj for obj in page.Views
           if obj.TypeId == "TechDraw::DrawViewBalloon"
           and obj.Name.startswith(prefix) and obj.SourceView == view}
    rotation = radians(view.Rotation.Value)
    c, s = cos(rotation), sin(rotation)
    scale = max(float(view.Scale), 1e-9)
    pitch = 4.0 / scale
    boxes = []
    for index, op in enumerate(session.controller.operation_steps, 1):
        start, end = session.fold_state.bends[op.bend_id].axis_xyz
        dx = (start[0] + end[0]) / 2 - center.x
        dy = (start[1] + end[1]) / 2 - center.y
        x, y = c * dx - s * dy, s * dx + c * dy
        direction = "Down" if op.target_angle_deg < 0 else "Up"
        label = f"{index}. {tr(OPERATION_NAMES[op.kind])} {op.target_angle_deg:+.2f}° {direction}"
        # Reserve generous text extents in view coordinates, with a leader
        # back to the bend midpoint when a label is moved to avoid overlap.
        width = len(label) * 1.6 / scale
        left, baseline = x + pitch, y + pitch
        while any(left < r and left + width > l and abs(baseline - b) < pitch
                  for l, r, b in boxes):
            baseline += pitch
        boxes.append((left, left + width, baseline))

        stem = prefix + op.operation_id.replace(".", "_")
        callout = old.pop(stem, None)
        if callout is None:
            callout = document.addObject("TechDraw::DrawViewBalloon", stem)
            callout.SourceView = view
            page.addView(callout)
        callout.Label = label
        callout.Text = label
        callout.BubbleShape = "None"
        callout.EndType = "Dot"
        callout.TextWrapLen = -1
        callout.ViewObject.Fontsize = 2.5
        callout.OriginX, callout.OriginY = x, y
        callout.X, callout.Y = left + width / 2, baseline
    for callout in old.values():
        page.removeView(callout)
        document.removeObject(callout.Name)


def export_bend_information(document, session, rows, *, create_page=True):
    import FreeCAD as App
    import Part

    outline = tuple(getattr(session.panel_build, "outline_vertices_xy", ()))
    edges = []
    exact_contours = getattr(session.unfold_data, "flat_contours", None)
    if exact_contours is not None:
        edges.extend(exact_contours.Edges)
    elif len(outline) >= 3:
        points = [App.Vector(x, y, 0) for x, y in outline]
        for start, end in zip(points, (*points[1:], points[0])):
            if (end - start).Length > 1e-7:
                edges.append(Part.makeLine(start, end))
    for bend_id in dict.fromkeys(row[1] for row in rows):
        start, end = session.fold_state.bends[bend_id].axis_xyz
        edges.append(Part.makeLine(App.Vector(*start), App.Vector(*end)))
    shape = Part.makeCompound(edges)

    document.openTransaction(tr("smbs_bend_table_and_flat_pattern"))
    try:
        sheet = document.getObject("SMBS_BendSchedule")
        if sheet is None:
            sheet = document.addObject("Spreadsheet::Sheet", "SMBS_BendSchedule")
        else:
            sheet.clearAll()
        sheet.Label = tr("smbs_bend_table")
        columns = ascii_uppercase[:len(HEADERS)]
        for line, row in enumerate((tuple(tr(label) for label in HEADERS), *rows), 1):
            for column, value in zip(columns, row):
                sheet.set(f"{column}{line}", value)
        sheet.setStyle(f"A1:{columns[-1]}1", "bold", "add")
        for column in columns[-2:]:
            sheet.setColumnWidth(column, 200)
        drawing = document.getObject("SMBS_BendDrawing")
        if drawing is None:
            drawing = document.addObject("Part::Feature", "SMBS_BendDrawing")
        drawing.Label = tr("smbs_flat_pattern_with_bend_sequence")
        drawing.Shape = shape
        drawing.Visibility = True
        page = None
        if create_page:
            for page, view in _flat_techdraw_views(document, drawing):
                _update_bend_callouts(document, page, view, session, shape.BoundBox.Center)
        group_document_objects(document)
        document.recompute()
        document.commitTransaction()
        return page
    except Exception:
        document.abortTransaction()
        raise


def show_bend_information(workspace, embed):
    from freecad.bendseq.commands.pressbrake_2d import _qt

    existing = getattr(workspace, "_task_dialogs", {}).get("bend_information")
    if existing is not None:
        existing.reject()
    core, _, qt = _qt()
    dialog = qt.QDialog(workspace)
    layout = qt.QVBoxLayout(dialog)
    rows = bend_rows(workspace)
    table = click_only_rows(qt.QTableWidget(len(rows), len(HEADERS), dialog), core)
    table.setHorizontalHeaderLabels(tuple(tr(label) for label in HEADERS))
    table.setEditTriggers(qt.QAbstractItemView.NoEditTriggers)
    for row, values in enumerate(rows):
        for col, value in enumerate(values):
            table.setItem(row, col, qt.QTableWidgetItem(value))
    table.resizeColumnsToContents()
    layout.addWidget(table)
    prepare = qt.QPushButton(tr("prepare_flat_pattern_for_techdraw"))
    prepare.setToolTip(tr("create_the_outline_and_bend_lines_for_the_standard"))
    layout.addWidget(prepare)
    export = qt.QPushButton(tr("create_update_and_open_techdraw"))
    layout.addWidget(export)
    feedback = qt.QLabel()
    feedback.setWordWrap(True)
    layout.addWidget(feedback)

    def save(*, create_page=True):
        import FreeCAD as App
        import FreeCADGui as Gui

        export.setEnabled(False)
        prepare.setEnabled(False)
        debug_event("TECHDRAW_EXPORT_STARTED")
        try:
            document = workspace._bound_smbs_document()
            if document is None:
                raise ValueError(tr("the_part_document_is_closed_load_the_part_again"))
            page = export_bend_information(
                document, workspace.session, bend_rows(workspace), create_page=create_page
            )
            debug_event("TECHDRAW_EXPORT_COMPLETED", document=document.Name,
                        page=page.Name if page is not None else None,
                        edges=len(document.getObject("SMBS_BendDrawing").Shape.Edges))
        except Exception as exc:
            detail = str(exc) or type(exc).__name__
            debug_event("TECHDRAW_EXPORT_ERROR", error=detail, traceback=format_exc())
            App.Console.PrintError(format_exc())
            feedback.setText(detail)
            qt.QMessageBox.warning(dialog, tr("smbs_techdraw_export"), detail)
        else:
            if not create_page:
                App.setActiveDocument(document.Name)
                Gui.Selection.clearSelection()
                Gui.Selection.addSelection(document.getObject("SMBS_BendDrawing"))
                Gui.activateWorkbench("TechDrawWorkbench")
                feedback.setText(tr("the_flat_pattern_is_selected_in_techdraw_select_a"))
                return
            feedback.setText(tr("flat_pattern_table_and_labels_updated_on_the_techdraw"))
            try:
                App.setActiveDocument(document.Name)
                Gui.getDocument(document.Name).setEdit(page.Name)
            except Exception as exc:
                debug_event("TECHDRAW_OPEN_ERROR", error=str(exc), traceback=format_exc())
                feedback.setText(tr("page_created_double_click_it_in_the_smbs_folder"))
        finally:
            export.setEnabled(True)
            prepare.setEnabled(True)

    prepare.clicked.connect(lambda: save(create_page=False))
    export.clicked.connect(lambda: save())
    embed(workspace, dialog, tr("bend_information"), "bend_information")
