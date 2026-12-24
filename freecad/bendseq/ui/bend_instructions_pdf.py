"""Standalone operator sheets for the current SMBS bend sequence."""
from collections import OrderedDict
from dataclasses import replace
from html import escape
from .operator_view import project as _project, depth
from .pdf_surfaces import flat_surfaces
from .pdf_appearance import PDF_STYLE as _PDF_STYLE, css_for, html_for, ink, image_for, font_pixels, page_bands
from math import dist
from functools import lru_cache
from time import perf_counter
from pathlib import Path
from tempfile import TemporaryDirectory

from freecad.bendseq.ui.pdf_bend_table import bend_colors, bend_tables, reference_columns, reference_width
from freecad.bendseq.ui.pdf_export_options import (
    PdfOptions, face_layer, visible_faces, current_collision_hits, collision_box_faces,
)
from freecad.bendseq.ui.pdf_cross_section import draw_section, section_x
from freecad.bendseq.ui.tool_segment_display import profile_faces, marked_sections, mark_label, punch_marks, segment_color, suggested_sections
from freecad.bendseq.ui.coin3d_machine import CLAMP_HEIGHT_MM, load_frame_meshes, load_gauge_mesh
from freecad.bendseq.ui.localization import phase_label, tr, tr_message
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampValidatorError, load_clamp_config
from freecad.bendseq.core.kinematics2d.coupled_kinematics_2d import CoupledAirBendingKinematics
from .pdf_backgauge import PdfGauge, gauge_for_pdf
from .pdf_dimensions import dimension_image, flange_section, stop_section
from .pdf_folded_dimension import folded_length_text
from .operation_dimensions import approach_placement, post_operation_dimension
from freecad.bendseq.core.kinematics2d.machine_pose_contract import bend_support_plane_zm, compute_machine_pose
from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import native_tool_meshes
from freecad.bendseq.core.kinematics2d.physical_validation_25d import _source_path
from freecad.bendseq.core.kinematics2d.ram_cycle_geometry import ram_cycle_positions
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState
from freecad.bendseq.core.kinematics2d.preview_mesh_3d import (
    PreviewFace3D, build_sheet_preview_faces, build_tool_preview_faces,
)
from freecad.bendseq.core.kinematics2d.staged_orientation import reverse_axis_for_operation


def _stage_name(operation):
    return tr({"SINGLE": "bend", "PREBEND": "prebend", "FINISH": "finish_bend"}[operation.kind])


def _tool_name(value):
    return tr(value) if value in ("punch", "die", "clamps") else str(value)


def _counts(confirmed, total):
    return f"{tr('pdf_confirmed')}: {confirmed} · {tr('pdf_conditional')}: {total-confirmed}"


def suggested_pdf_path(workspace):
    """Use the bound FCStd filename, or the part label for an unsaved document."""
    import re

    document = workspace._bound_smbs_document()
    filename = getattr(document, "FileName", "") if document is not None else ""
    if filename:
        return str(Path(filename).with_suffix(".pdf"))
    label = str(getattr(workspace.session, "part_label", "") or "SMBS-Bend-Plan")
    label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", label).strip().rstrip(". ")
    if not label:
        label = "SMBS-Bend-Plan"
    if label.split(".", 1)[0].upper() in {
        "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        label = "_" + label
    return label + ".pdf"


def _operation_faces(session, state, bend_id, phase, reverse, rear_frame, support_z, station=0., *, placements=None):
    placement = compute_machine_pose(
        state, bend_id, phase=phase, desired_midpoint_xm=station,
        support_plane_zm=support_z,
        reverse_axis=reverse, rear_panel_vertices_xy=rear_frame,
    )
    if placements is not None:
        placements.append(placement)
    return build_sheet_preview_faces(
        state, session.panel_vertices_xy, bend_id, None,
        machine_placement=placement,
        panel_meshes=getattr(session.unfold_data, "panel_meshes", None),
    )


_COLORS = {
    "punch": "#ab6855", "die": "#598b7c", "gauge": "#d58a39", "frame": "#a1a9b5",
    "clamps": "#9aa6b9", "collision": "#e12c2c",
}
_CAD_ERRORS = (OSError, ValueError, RuntimeError, TypeError, AttributeError, KeyError)


def _extent(faces, axis):
    points = [_project(v) for v in axis]
    points.extend(_project(v) for face in faces for v in face.vertices)
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def _diagram(core, gui, faces, extent, part_extent, axis, *, sheet_faces, active_bend, options, section=None):
    image = gui.QImage(1200, 540, gui.QImage.Format_RGB32)
    image.fill(gui.QColor("#f3f6fa"))
    painter = gui.QPainter(image)
    try:
        painter.setRenderHint(gui.QPainter.Antialiasing)
        painter.scale(2, 2)
        section_inset = options.includes("part_inset") and options.right_view == "section"
        inset = options.includes("part_inset") and options.shows("part") and bool(sheet_faces)
        ordered = sorted(flat_surfaces(visible_faces(faces, options)),
                         key=lambda f: sum(depth(v) for v in f.vertices) / len(f.vertices))
        views = [(0, 350 if section_inset else 420 if inset else 600, extent, ordered)]
        if inset and not section_inset:
            # All part faces in an export scene come from this sheet. The
            # surface join is layer-local, so its depth order is unchanged.
            views.append((428, 172, _extent(sheet_faces,axis), [f for f in ordered if face_layer(f) == "part"]))
        styles = {}
        for offset, width, bounds, visible in views:
            left, top, right, bottom = bounds
            scale = min((width - 24) / max(1, right - left), 246 / max(1, bottom - top))

            def point(vertex):
                x, y = _project(vertex)
                return core.QPointF(offset + width / 2 + (x - (left + right) / 2) * scale,
                                    135 + (y - (top + bottom) / 2) * scale)

            painter.setClipRect(offset, 0, width, 270)
            # Draw reported overlap boxes last so their outline stays visible.
            visible = sorted(visible, key=lambda face: face_layer(face) == "collision")
            for face in visible:
                layer = face_layer(face)
                if face.kind.endswith("_seam") and not getattr(options, layer + "_segments", True):
                    continue
                path = gui.QPainterPath()
                path.setFillRule(core.Qt.OddEvenFill)
                for ring in (face.vertices, *face.holes):
                    path.addPolygon(gui.QPolygonF([point(v) for v in ring]))
                    path.closeSubpath()
                kind = face.kind.split("_", 1)[0]
                highlighted = offset > 0 and face.identifier == active_bend
                key = (face.kind, face.section_index if kind in ("punch", "die") else None, highlighted)
                if key not in styles:
                    color = _COLORS.get(kind)
                    if kind in ("punch", "die") and getattr(options, kind + "_segments"):
                        color = gui.QColor.fromRgbF(*segment_color(kind, face.section_index)).name()
                    if face.kind == "collision_conditional":
                        color = "#ef8c32"
                    fill = gui.QColor("#ee9850" if highlighted and layer != "collision" else color or "#bdd2ea")
                    if face.kind == "punch_conditional":
                        fill = gui.QColor("#ef990c")
                        fill.setAlpha(round(options.alpha(layer) * 0.28))
                    else:
                        fill.setAlpha(options.alpha(layer))
                    ink = gui.QColor(("#b96510" if face.kind == "collision_conditional" else "#bb1111") if layer == "collision" else "#283748" if color else "#476389")
                    if face.kind == "punch_conditional":
                        ink = gui.QColor("#bd7908")
                    ink.setAlpha(round(options.alpha(layer) * (0.32 if face.kind == "punch_conditional" else 1)))
                    outline = (layer in ("part", "collision") or
                               layer in ("punch", "die") and getattr(options, layer + "_segments"))
                    pen = gui.QPen(ink, 1.2 if layer == "collision" else 0.6) if outline else core.Qt.NoPen
                    styles[key] = (fill, pen)
                fill, pen = styles[key]
                painter.setBrush(fill)
                painter.setPen(pen)
                painter.drawPath(path)
            if offset == 0 and options.includes("bend_axis"):
                painter.setPen(gui.QPen(gui.QColor("#147363"), 1.4, core.Qt.DashLine))
                painter.drawLine(*(point(v) for v in axis))
            elif offset > 0:
                painter.setPen(gui.QColor("#914418"))
                painter.drawText(core.QRectF(offset, 2, width, 20), core.Qt.AlignCenter, active_bend)
        if section_inset:
            painter.setClipping(False)
            draw_section(painter, core, gui, *(section or (faces, 0.0, tr("pdf_nominal"), "")),
                         options=options, left=354, width=246)
    finally:
        painter.end()
    return image


def _mesh_faces(mesh, kind, offset):
    points, indices = mesh
    s, x, z = offset
    return tuple(PreviewFace3D(
        tuple((s + points[j][0], x + points[j][1], z + points[j][2])
              for j in indices[i:i + 3]),
        kind, kind,
    ) for i in range(0, len(indices), 4))


def _cached_meshes(cache, tooling, length):
    virtual = length if tooling.match_active_bend_length else None
    key = (id(tooling.punch), id(tooling.die), getattr(tooling, "station_layout", None), getattr(tooling, "station_xm_mm", 0.), tooling.punch_section_spans_xm,
           getattr(tooling, "virtual_segments", ()),
           tooling.die_section_spans_xm, virtual, getattr(tooling, "die_length_override_mm", None),
           tuple(tooling.punch_section_offsets_xm or ()),
           tuple(tooling.die_section_offsets_xm or ()),
           bool(getattr(tooling.punch, "punch_reversed", False)))
    if key not in cache:
        cache[key] = ()
        if _source_path(tooling.punch) is not None and _source_path(tooling.die) is not None:
            try:
                cache[key] = tuple(native_tool_meshes(tooling, virtual))
            except _CAD_ERRORS:
                if getattr(tooling, "station_layout", None):
                    del cache[key]
                    raise
        elif getattr(tooling, "station_layout", None):
            del cache[key]
            raise ValueError(tr("stock_or_clamps_changed_calculate_the_layout_again"))
    result = cache[key]
    # The export may contain hundreds of different lengths/stations. Native
    # tessellations need not outlive the last few cards; exact results are
    # recreated on an eviction. Existing callers may supply a plain dict.
    if isinstance(cache, OrderedDict):
        cache.move_to_end(key)
        while cache and (len(cache) > 8 or
                         sum(len(triangles) for meshes in cache.values()
                             for _, _, triangles in meshes) > 180000):
            cache.popitem(last=False)
    return result


def _card_tool_meshes(cache, tooling, length, options):
    # Hidden ordinary tools need no tessellation. Explicit station assemblies
    # still validate native stock; collision samples use the independent
    # complete evidence renderer below.
    if options.shows("punch") or options.shows("die") or getattr(tooling, "station_layout", None):
        return _cached_meshes(cache, tooling, length)
    return ()


def _tools_for_diagram(tooling, length, ram_z, native_meshes):
    from ..core.kinematics2d.virtual_segments import preview_spans
    parts = getattr(tooling, "virtual_segments", ())
    die_length = getattr(tooling, "die_length_override_mm", None) or length
    spans = {kind: preview_spans(rows, die_length if kind == "die" else length, getattr(tooling, "station_xm_mm", 0.)) for kind, rows in zip(("punch", "die"), parts) if rows}
    if native_meshes:
        marks = punch_marks(tooling, length)
        return tuple(PreviewFace3D(
            tuple((-y, x, z + (ram_z if kind == "punch" else 0)) for x, y, z in triangle),
            "punch_conditional" if marked else kind + "_side", kind, section_index=section_index,
        ) for kind, tool, triangles in native_meshes
            for section_index, _, facets, marked in marked_sections(
                tool, triangles, spans.get(kind), marks if kind == "punch" else None)
            for triangle in facets)
    return profile_faces(tooling, length, punch_marks(tooling, length), sections=spans, ram_z=ram_z)


def _has_pair(tooling):
    return tooling.punch is not None and tooling.die is not None


def _tooling_positions(tooling, state, bid, angle, clearance):
    model = CoupledAirBendingKinematics.from_tooling_and_fold_state(tooling, state, bid)
    stroke = model.stroke_for_angle(abs(angle))
    positions = ram_cycle_positions(model.contact_z_mm, model.contact_z_mm - stroke, clearance)
    return positions["retract_end_z_mm"], positions["bottom_z_mm"], stroke


def _tool_line(setup, kind, segments, *, segment_text=True):
    tool = getattr(setup, kind)
    if tool is None:
        return "—"
    stack = getattr(setup, "station_layout", None)
    if stack:
        layout = stack.layout
        parts = [f"{p.tool} × {p.length:g} @ {p.x:+g}" + (f" · {180 if p.reverse else 0}°" if kind == "punch" else "")
                 + (f" {tr(p.side)} {p.cut:g}" if p.side else "") for p in layout.row(kind)]
        return f"{layout.name} · X={layout.origin:+g} · " + " / ".join(parts)
    title = tool.name if tool.name == tool.tool_id else f"{tool.name} ({tool.tool_id})"
    if getattr(setup, "die_length_override_mm", None) is not None and kind == "die":
        title += f" · {setup.die_length_override_mm:g} {tr('unit_mm')}"
    if kind == "punch" and hasattr(tool, "punch_reversed"):
        from ..core.kinematics2d.punch_orientation import punch_angle
        title += f" · {punch_angle(tool)}°"
    assembly = getattr(setup, "tool_assembly", None)
    if kind == "punch" and getattr(assembly, "punch_cutouts_mm", None) is not None:
        title += f" · X = {assembly.punch_center_xm:+.2f} {tr('unit_mm')}"
    elif getattr(setup, "station_xm_mm", 0.):
        title += f" · X = {setup.station_xm_mm:+.2f} {tr('unit_mm')}"
    if not segment_text or (segments in ("", "—") and not getattr(setup, "virtual_segments", ())):
        return title
    spans = getattr(setup, f"{kind}_section_spans_xm")
    selected = getattr(setup, "virtual_segments", ())
    if selected:
        parts = selected[0 if kind == "punch" else 1]
        segments = " + ".join(f"{size:g} {tr('unit_mm')}" + (f" ({tr(side)} {width:g})" if side else "")
                              for size, side, width in parts) or tr("virtual")
    status = tr("applied_layout") if spans else tr("suggested_segments")
    return f"{title} · {status} — {tr(segments)}"


def operation_page_slots(count, width, height, *, large_first=False):
    """Fill a page in reading order, with an optional full-width first operation."""
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 10:
        raise ValueError("count must be an integer from 1 to 10")
    if count == 1:
        return ((0., 0., width, height),)
    if count == 2 and height > width and not large_first:
        half = (height - 12) / 2
        return ((0., 0., width, half), (0., half + 12, width, half))
    slots = []
    top = 0.
    remaining = count
    if large_first:
        top = height * 0.45
        slots.append((0., 0., width, top))
        remaining -= 1
    rows = (remaining + 1) // 2
    row_height = (height - top) / rows
    for index in range(remaining):
        row, column = divmod(index, 2)
        columns = 1 if index == remaining - 1 and remaining % 2 else 2
        slot_width = width / columns
        slots.append((column * slot_width, top + row * row_height, slot_width, row_height))
    return tuple(slots)


def _bend_direction(angle):
    if angle > 0:
        return "↑ " + tr("up")
    if angle < 0:
        return "↓ " + tr("down")
    return "—"


def _flat_pattern_image(session, operations, core, gui, *, include_legend=True):
    """Draw the same unfolded contours and bend axes used by TechDraw export."""
    contours = getattr(session.unfold_data, "flat_contours", None)
    if contours is not None:
        rings = [tuple((v.x, v.y) for v in edge.discretize(Deflection=0.05))
                 for edge in contours.Edges]
    else:
        outline = tuple(session.panel_build.outline_vertices_xy)
        rings = [(*outline, outline[0])] if outline else []
    axes = {op.bend_id: session.fold_state.bends[op.bend_id].axis_xyz for op in operations}
    points = [p for ring in rings for p in ring]
    points.extend((p[0], p[1]) for axis in axes.values() for p in axis)
    if points and not include_legend:
        xx,yy=zip(*points)
        span=sorted((max(xx)-min(xx),max(yy)-min(yy)))
        height=max(300,min(760,round(1300*span[0]/max(1.,span[1])+110)))
    else:
        height=max(610,len(operations)*54+50) if include_legend else 560
    image = gui.QImage(1400, height, gui.QImage.Format_RGB32)
    image.fill(gui.QColor("white"))
    if not points:
        return image
    xs, ys = zip(*points)
    # Rotate only the printed projection, not the model or bend sequence.
    if max(ys)-min(ys) > max(xs)-min(xs):
        def rotate(p):
            return (-p[1],p[0])
        rings=[tuple(rotate(p) for p in ring) for ring in rings]
        axes={bid:tuple(rotate(p) for p in axis) for bid,axis in axes.items()}
        points=[rotate(p) for p in points]
        xs,ys=zip(*points)
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    scale = min((900 if include_legend else 1300) / max(1, max(xs) - min(xs)), (height - 110) / max(1, max(ys) - min(ys)))

    def point(p):
        return core.QPointF((510 if include_legend else 700) + (p[0] - cx)*scale, height/2 - (p[1] - cy)*scale)

    colors = bend_colors(operations)
    painter = gui.QPainter(image)
    try:
        painter.setRenderHint(gui.QPainter.Antialiasing)
        painter.setPen(gui.QPen(gui.QColor("#24374b"), 3))
        for ring in rings:
            painter.drawPolyline(gui.QPolygonF([point(p) for p in ring]))
        for bid, axis in axes.items():
            painter.setPen(gui.QPen(gui.QColor(colors[bid]), 4, core.Qt.DashLine))
            painter.drawLine(point(axis[0]), point(axis[1]))
        if include_legend:
            painter.setPen(gui.QPen(gui.QColor("#d6e0ec"), 2))
            painter.drawLine(1020, 20, 1020, height-20)
        font = painter.font()
        font.setPixelSize(25)
        font.setBold(True)
        painter.setFont(font)
        placed = []
        for number, op in enumerate(operations, 1):
            ink = gui.QColor(colors[op.bend_id])
            a, b = map(point, axes[op.bend_id])
            # Try several locations along each axis before moving a badge off it.
            candidates = [a + (b-a)*t for t in (.5, .25, .75, .1, .9, .35, .65)]
            def available(pos):
                return all((pos.x()-q.x())**2 + (pos.y()-q.y())**2 >= 52**2 for q in placed)
            pos = next((q for q in candidates if available(q)), None)
            if pos is None:
                anchor = candidates[0]
                pos = min((core.QPointF(x, y) for x in range(30, 995 if include_legend else 1370, 54)
                           for y in range(30, height-25, 54) if available(core.QPointF(x, y))),
                          key=lambda q: (q.x()-anchor.x())**2 + (q.y()-anchor.y())**2,
                          default=anchor)
                painter.setPen(gui.QPen(ink, 2))
                painter.drawLine(anchor, pos)
            placed.append(pos)
            y = 52 + (number-1)*54
            for center in ((pos, core.QPointF(1064, y)) if include_legend else (pos,)):
                painter.setPen(gui.QPen(gui.QColor("white"), 3))
                painter.setBrush(ink)
                painter.drawEllipse(center, 25, 25)
                painter.drawText(core.QRectF(center.x()-25, center.y()-25, 50, 50),
                                 core.Qt.AlignCenter, str(number))
            if include_legend:
                painter.setPen(ink)
                painter.drawText(core.QRectF(1100, y-24, 292, 48), core.Qt.AlignVCenter | core.Qt.AlignLeft,
                                 f"{op.operation_id}   {op.target_angle_deg:+.2f}°   {_bend_direction(op.target_angle_deg)}")
    finally:
        painter.end()
    return image


def _flat_html(session, operations, core, gui, diagrams, *, include_legend=True):
    image = _flat_pattern_image(session, operations, core, gui, include_legend=include_legend)
    diagrams.append(("smbs-flat.png", image))
    title=(f'<h1>{tr("pdf_content_flat_pattern")} · {tr("pdf_operations")}: {len(operations)}</h1>'
           if include_legend else f'<h2>{tr("pdf_content_flat_pattern")}</h2>')
    return title+f'<p align="center"><img width="650" height="{image.height()*650/image.width():.0f}" src="smbs-flat.png"></p>'





def _notice(message, *, confirmed=False):
    bg, ink = ("#ffebe8", "#a12419") if confirmed else ("#fff2d6", "#804500")
    return (f'<table width="100%" cellspacing="0" cellpadding="2" bgcolor="{bg}">'
            f'<tr><td style="color:{ink}"><b>{escape(message)}</b></td></tr></table>')


def _dense_operation_html(index, total, operation, initial_angle, reverse, details, options,
                          *, notices, dimension_name, tooling_layout, section_note):
    """Fixed-width print strip: data, axial tooling map, and three parallel views."""
    target = operation.target_angle_deg
    header = (f'<table width="100%" cellspacing="0" cellpadding="3" bgcolor="#EAF3FF"><tr>'
              f'<td style="font-size:17px;color:#105fb7"><b>{index+1:02d}/{total:02d} · {escape(operation.operation_id)}</b></td>'
              f'<td>{escape(_stage_name(operation))}</td>'
              f'<td style="font-size:16px"><b>{initial_angle:+.2f}° → {target:+.2f}°</b></td>'
              f'<td><b>{escape(_bend_direction(target))}</b></td>'
              f'<td>{escape(tr("part_rotation"))}: <b>{180 if reverse else 0}°</b></td></tr></table>')
    html = header
    metrics = [(label, value) for label,value in details if label.startswith(("F · ", "S · ", "L · "))]
    tools = [(label,value) for label,value in details if (label,value) not in metrics]
    if metrics:
        short = [(label,value) for label,value in metrics if not label.startswith("S · ")]
        stop = [(label,value) for label,value in metrics if label.startswith("S · ")]
        if short:
            html += '<p bgcolor="#F4F7FA">' + ' &nbsp; · &nbsp; '.join(
                f'<span class="muted">{escape(label)}</span>: <b style="font-size:15px">{escape(value)}</b>'
                for label,value in short) + '</p>'
        for label,value in stop:
            html += f'<p><span class="muted">{escape(label)}</span>: <b style="font-size:14px">{escape(value)}</b></p>'
    if tools:
        html += '<p>' + ' &nbsp; | &nbsp; '.join(f'<b>{escape(label)}:</b> {escape(value)}' for label,value in tools) + '</p>'
    html += notices
    axial = ""
    if options.includes("tool_layout") and tooling_layout is not None:
        name, width, height, note, positions = tooling_layout
        axial = (f'<b>{escape(tr("tool_layout"))}</b> · <span class="muted">{escape(note)}</span><br>'
                 f'<img width="{width}" height="{height}" src="{name}"><br>'
                 '<span class="muted">' + '<br>'.join(escape(row) for row in positions) + '</span>')
    pictures = [(tr(title), f"smbs-{index}-{key}.png")
                for key,title in (("before","pdf_content_before"),("after","pdf_content_after"))
                if options.includes(key)]
    if axial and (pictures or dimension_name):
        html += '<table width="100%" cellspacing="2" cellpadding="0"><tr><td width="55%" valign="top">' + axial + '</td>'
        html += '<td width="45%" valign="middle" align="center">'
        if pictures:
            w = 145 if len(pictures)==2 else 290
            html += '<table cellspacing="1" cellpadding="0"><tr>'
            for title,name in pictures:
                html += (f'<td align="center"><b>{escape(title)}</b><br>'
                         f'<img width="{w}" height="{w*9//20}" src="{name}"></td>')
            html += '</tr></table>'
        if dimension_name:
            html += f'<img width="290" height="82" src="{dimension_name}">'
        html += '</td></tr></table>'
    else:
        html += axial
        if pictures or dimension_name:
            html += '<table width="100%" cellspacing="2" cellpadding="0"><tr>'
            for title,name in pictures:
                html += (f'<td align="center"><b>{escape(title)}</b><br>'
                         f'<img width="220" height="99" src="{name}"></td>')
            if dimension_name:
                html += f'<td align="center"><img width="220" height="62" src="{dimension_name}"></td>'
            html += '</tr></table>'
    if section_note:
        html += f'<p class="muted">{escape(section_note)}</p>'
    return html


def _dense_card_layout(cards, width, height, document, maximum, note):
    """Use measured translated content, not a fixed count or arbitrary tiny font.
    Keep each operation whole. A complex card may reduce the count on that page.
    """
    text_width = width - 12
    def measure(html):
        document.setTextWidth(text_width)
        document.setHtml("<html><body>" + html + "</body></html>")
        return max(1., document.size().height())
    footer_height = measure(note) + 10 if note else 0
    sizes = [measure(html) for html, _, _ in cards]
    start = 0
    while start < len(cards):
        count = min(maximum, len(cards)-start)
        # 0.86 is the lowest accepted common scale for a multi-card page:
        # 13px body ~= 8.4pt in the printed A4, with larger critical values.
        while count > 1 and sum(sizes[start:start+count])*.86 + count*10 + footer_height > height:
            count -= 1
        heights = sizes[start:start+count]
        scale = min(1., (height-footer_height-count*10)/sum(heights))
        y, sheet = 0., []
        for (html, _, _), h in zip(cards[start:start+count], heights):
            slot_h = h*scale + 10
            sheet.append((html,(0.,y,width,slot_h),text_width))
            y += slot_h
        if note:
            sheet.append((note,(0.,height-footer_height,width,footer_height),text_width))
        yield sheet
        start += count


def _operation_html(index, total, operation, initial_angle, reverse, details, options,
                    *, conditional="", hits=(), rejected_tool=False, section_note="", warnings=(), wide=False, dimension_name=None, tooling_layout=None, dense=False):
    notices = ""
    if conditional:
        notices += _notice(conditional + " · " + tr("pdf_amber"))
    if hits:
        count = sum(not hit.get("conditional") for hit in hits)
        source = tr("collision_check") + (" · " + tr("pdf_rejected") if rejected_tool else "")
        if any(h.get("phase") == "APPROACH" and h.get("fraction") == 0 for h in hits):
            source += " · " + tr("pdf_initial_overlap")
        notices += _notice(" · ".join((source, _counts(count, len(hits)), tr("pdf_evidence"))),
                        confirmed=bool(count))
    if warnings:
        notices += _notice(" ".join(warnings))
    if dense:
        return _dense_operation_html(index,total,operation,initial_angle,reverse,details,options,
                                     notices=notices,dimension_name=dimension_name,
                                     tooling_layout=tooling_layout,section_note=section_note)
    target = operation.target_angle_deg
    compact = options.positions_per_page == 2 and wide
    if compact:
        title = f"{escape(operation.operation_id)} · {escape(_stage_name(operation))}"
        angle = f"{initial_angle:+.2f}° → {target:+.2f}°"
        rotation = "180°" if reverse else "0°"
        html = (f'<table width="100%" cellspacing="0" cellpadding="7" bgcolor="#F5F5F7"><tr>'
                f'<td style="color:#0071E3;font-size:21px"><b>{index+1:02d} / {total:02d}</b></td>'
                f'<td style="font-size:19px"><b>{title}</b></td>'
                f'<td style="font-family:monospace;font-size:18px"><b>{angle}</b></td>'
                f'<td><b>{escape(_bend_direction(target))}</b></td>'
                f'<td>{escape(tr("part_rotation"))} <b>{rotation}</b></td></tr></table>')
        tools, dimensions = [], []
        for label, value in details:
            if label.startswith(("F · ", "S · ", "L · ")):
                dimensions.append(f'<td><span class="muted">{escape(label)}</span><br>'
                                  f'<b style="font-family:monospace;font-size:16px;color:#0071E3">{escape(value)}</b></td>')
            else:
                tools.append(f'<td><b>{escape(label)}</b> · {escape(value)}</td>')
        for cells, bg in ((tools, "#FFFFFF"), (dimensions, "#EFF6FF")):
            if cells:
                html += f'<table width="100%" cellspacing="0" cellpadding="5" bgcolor="{bg}"><tr>' + "".join(cells) + '</tr></table>'
    else:
        html = (f'<table width="100%" cellspacing="0" cellpadding="8"><tr>'
                f'<td bgcolor="#105fb7" width="22%" align="center" style="color:white;font-size:21px">'
                f'<b style="font-size:21px">{index+1:02d} / {total:02d}</b></td>'
                f'<td bgcolor="#eaf3ff" style="font-size:21px"><b style="font-size:21px">{escape(operation.operation_id)}</b>'
                f' · {escape(_stage_name(operation))}</td></tr></table>')
        metrics = ((tr("bend_angle"), f"{initial_angle:+.2f}° → {target:+.2f}°", 46),
                   (tr("bend_direction"), _bend_direction(target), 26),
                   (tr("part_rotation"), "180°" if reverse else "0°", 28))
        html += '<table width="100%" cellpadding="7" cellspacing="0"><tr>'
        for title, value, width in metrics:
            html += (f'<td width="{width}%"><span class="muted">{escape(title)}</span><br>'
                     f'<b style="font-size:20px">{escape(value)}</b></td>')
        html += '</tr></table>'
        if details:
            html += '<table width="100%" cellspacing="0" cellpadding="5">'
            for i, (label, value) in enumerate(details):
                color = "#f1f5f9" if i % 2 == 0 else "#fafbfd"
                html += (f'<tr bgcolor="{color}"><td width="20%"><b>{escape(label)}</b></td>'
                         f'<td>{escape(value)}</td></tr>')
            html += '</table>'
        if dimension_name:
            html += f'<p align="center"><img width="640" height="144" src="{dimension_name}"></p>'
    if compact and dimension_name:
        html += (f'<table width="100%" cellspacing="2"><tr><td width="66%">'
                 f'<img width="640" height="144" src="{dimension_name}"></td>'
                 f'<td valign="middle">{notices}</td></tr></table>')
    else:
        html += notices
    if options.includes("tool_layout") and tooling_layout is not None:
        name, width, height, note, positions = tooling_layout
        html += f'<h2>{escape(tr("tool_layout"))}</h2><p class="muted">{escape(note)}</p>'
        html += f'<p align="center"><img width="{width}" height="{height}" src="{name}"></p>'
        html += '<p class="muted">' + '<br>'.join(escape(row) for row in positions) + '</p>'
    views = [(key, tr(title)) for key, title in (("before", "setup_before_bending"),
                                                 ("after", "shape_after_bending")) if options.includes(key)]
    paired = wide and len(views) == 2
    width = 480 if paired else 640
    if paired:
        html += '<table width="100%" cellspacing="6" cellpadding="0"><tr>'
    for key, title in views:
        if paired:
            html += '<td width="50%">'
        html += (f'<h2>{escape(title)}</h2><p align="center"><img width="{width}" '
                 f'height="{width*9//20}" src="smbs-{index}-{key}.png"></p>')
        if paired:
            html += '</td>'
    if paired:
        html += '</tr></table>'
    if options.includes("folded_edge_length"):
        html += f'<p class="muted">{escape(tr("pdf_flange_note"))}</p>'
    if section_note:
        html += f'<p class="muted">{escape(section_note)}</p>'
    return html + f'<p class="muted">{escape(tr("the_diagrams_show_part_orientation_and_shape_verify_collisions"))}</p>'


def _operation_clamps(tooling, spans, height, depth, beam_z):
    stack = getattr(tooling, "station_layout", None)
    if stack:
        spans = tooling.tool_assembly.clamp_spans_xm
        height, depth = stack.config.height_mm, stack.config.depth_mm
    return _clamp_faces(spans, height, depth, beam_z)


def _clamp_faces(spans, height, depth, beam_z):
    faces = []
    for left,right in spans:
        bounds = dict(xmin=left,xmax=right,ymin=-depth/2,ymax=depth/2,
                      zmin=beam_z-height,zmax=beam_z)
        faces.extend(replace(face,kind="clamps",identifier="clamp") for face in collision_box_faces(bounds))
    return tuple(faces)


def _scene_extent(scenes, sheets, axis, options):
    # Keep the working-area crop by default, but fit every enabled layer
    # including the full machine when explicitly requested.
    visible = tuple(f for scene in scenes for f in visible_faces(scene,options))
    # The default focuses on the part/bending area, not a full-length
    # machine or clamp row. Fit full machine includes every visible layer.
    if options.fit_machine:
        faces = visible
    else:
        faces = tuple(f for f in visible if face_layer(f) in ("part","gauge","collision"))
        if not faces:
            faces = tuple(f for f in visible if face_layer(f) in ("punch","die"))
        if not faces:
            faces = visible
    return _extent(faces,axis)


def _sample_phase(hit):
    if hit.get("phase") == "APPROACH" and hit.get("fraction") == 0:
        return tr("pdf_start")
    return phase_label(hit.get("phase", ""))


def _operation_orientation(workspace, orientations, index, operation):
    reverse = reverse_axis_for_operation(orientations, operation.bend_id, operation.operation_id)
    return reverse, workspace._rear_frame_for_preview(index)


def _sample_caption(hit):
    status = tr("pdf_conditional") if hit.get("conditional") else tr("collision_951bdd0b")
    return f"{status}: {_sample_phase(hit)} {float(hit.get('angle_deg', 0)):.1f}°"


def _sample_evidence_label(box):
    if not box:
        return tr("pdf_no_geometry")
    return tr("pdf_solid") if box[0].identifier == "overlap_solid" else tr("pdf_bounds")


def _collision_sample_scene(workspace, hit, tooling, options,
                            *, bed_faces, beam, bed_z, rest_z, punch_outline, punch_top,
                            clamp_spans, clamp_height, clamp_depth, native_by_length):
    from freecad.bendseq.core.kinematics2d.workpiece_placement_3d import PlacementTransform3D
    session = workspace.session
    pose = hit["sampled_machine_pose"]
    bid = hit["bend"]
    state = FoldState(session.graph,session.fixed_panel)
    state.restore_angles(pose["angles_deg"])
    placement = PlacementTransform3D(rotation=tuple(tuple(row) for row in pose["rotation"]),
                                     translation=tuple(pose["translation"]))
    sheet = build_sheet_preview_faces(state,session.panel_vertices_xy,bid,None,
        machine_placement=placement,panel_meshes=getattr(session.unfold_data,"panel_meshes",None))
    length = dist(*state.bends[bid].axis_xyz)
    station = getattr(tooling, "station_xm_mm", 0.)
    axis = ((0,station-length/2,0),(0,station+length/2,0))
    length = tooling.length_override_mm or length
    ram_z = float(hit["ram_z_mm"])
    meshes = _cached_meshes(native_by_length, tooling, length)
    tools = _tools_for_diagram(tooling,length,ram_z,meshes)
    beam_z = ram_z+punch_top+clamp_height if punch_outline else bed_z+rest_z
    mounts = _mesh_faces(beam,"frame",(0,0,beam_z)) if beam else ()
    clamps = _operation_clamps(tooling,clamp_spans,clamp_height,clamp_depth,beam_z) if options.shows("clamps") else ()
    box = collision_box_faces(hit.get("overlap_bbox_xyz_mm"))
    # Use the actual confirmed intersection solid when it is retained for
    # this exact sample. Other findings retain only the reported AABB.
    overlap_label = tr("pdf_red_bounds")
    latest = getattr(workspace,"_latest_mesh_collision",None)
    if latest and latest[0] == hit:
        try:
            vertices,triangles = latest[3].tessellate(0.2)
            exact = tuple(PreviewFace3D(tuple((-vertices[i].y,vertices[i].x,vertices[i].z) for i in triangle),
                                        "collision","overlap_solid") for triangle in triangles)
            if exact:
                box = exact
                overlap_label = tr("pdf_red_solid")
        except _CAD_ERRORS:
            pass
    if not box:
        overlap_label = tr("pdf_no_geometry")
    if hit.get("conditional"):
        box = tuple(replace(face,kind="collision_conditional") for face in box)
    return sheet, axis, (*bed_faces, *mounts, *clamps, *tools), box, overlap_label


def _collision_sheets(workspace, hit, tooling, options, core, gui, diagrams, index,
                    *, bed_faces, beam, bed_z, rest_z, punch_outline, punch_top,
                    clamp_spans, clamp_height, clamp_depth, native_by_length, group=()):
    from freecad.bendseq.core.kinematics2d.collision_groups import projected_zones, component_colors, BOX_FACES
    session = workspace.session
    bid = hit["bend"]
    sheet, axis, machine, box, overlap_label = _collision_sample_scene(
        workspace, hit, tooling, options, bed_faces=bed_faces, beam=beam,
        bed_z=bed_z, rest_z=rest_z, punch_outline=punch_outline, punch_top=punch_top,
        clamp_spans=clamp_spans, clamp_height=clamp_height, clamp_depth=clamp_depth,
        native_by_length=native_by_length)
    # The right section always depicts an actual recorded sample, not a
    # material-attached map of non-simultaneous intersections.
    section = ((*machine, *sheet, *box), section_x(hit, box),
               _sample_caption(hit), _sample_evidence_label(box))
    if options.group_collisions and group:
        zones = projected_zones(session.graph,session.fixed_panel,group,hit)
        box = []
        marks = component_colors(zones)
        for zone in zones:
            kind = "collision_conditional" if zone["conditional"] else "collision"
            corners = tuple((-y,x,z) for x,y,z in zone["corners_xyz"])
            if corners:
                box.extend(PreviewFace3D(tuple(corners[i] for i in ids),kind,zone["component"])
                           for ids in BOX_FACES)
        for face in sheet:
            if face.identifier in marks:
                box.append(replace(face,kind="collision" if marks[face.identifier]==1 else "collision_conditional"))
        box = tuple(box)
        overlap_label = tr("pdf_map_note")
    faces = (*machine,*sheet,*box)
    name = f"smbs-collision-{index}.png"
    diagrams.append((name,_diagram(core,gui,faces,_scene_extent((faces,),(sheet,),axis,options),
                                   _extent(sheet,axis),axis,sheet_faces=sheet,active_bend=bid,options=options,section=section)))
    marks = punch_marks(tooling, tooling.length_override_mm or dist(*session.fold_state.bends[bid].axis_xyz)) if options.shows("punch") else None
    if marks:
        overlap_label += " · " + mark_label(marks, tr, tooling)
    if hit["operation"] in getattr(workspace, "_collision_preview_tools", {}):
        overlap_label += " · " + tr("pdf_rejected")
    status = tr("pdf_conditional") if hit.get("conditional") else tr("pdf_confirmed")
    if options.group_collisions and group:
        return _finding_tables(group, hit, name, overlap_label,
                               compact=options.positions_per_page == 2 and not options.landscape)
    return [f'<h1>{tr("pdf_evidence")} · {escape(str(hit["operation"]))}</h1>'
            + _notice(status, confirmed=not hit.get("conditional")) +
            f'<p>{escape(_sample_phase(hit))} · {escape(_tool_name(hit["tool"]))} · {escape(str(hit["component"]))}</p>'
            f'<p>{tr("pdf_overlap")}: {float(hit["occ_overlap_volume_mm3"]):.6g} {tr("unit_mm")}³ · {tr("pdf_ram")}: {float(hit["ram_z_mm"]):.3f} {tr("unit_mm")}</p>'
            f'<p><img width="600" height="270" src="{name}"></p>'
            f'<p>{escape(overlap_label)} {escape(tr("pdf_sample_note"))} '
            f'{escape(tr("pdf_clearance_note"))}</p>']


def _finding_tables(group, hit, name, overlap_label, *, compact=False):
    """Repeat the combined map and distinguish totals from each page's findings."""
    count = sum(not h.get("conditional") for h in group)
    summary = _notice(tr("pdf_all_samples") + " · " + _counts(count, len(group)), confirmed=bool(count))
    sheets = []
    for start in range(0, len(group), 10):
        end = min(start+10, len(group))
        # Qt can collapse the first column of a nested percentage table
        # beside a fixed-width bitmap. Keep all prose in full-width blocks.
        image_width = 480 if compact else 640
        html = (f'<h1>{tr("pdf_map")} · {escape(str(hit["operation"]))}</h1>' + summary +
                f'<p>{tr("pdf_reference_pose")} · {escape(_sample_phase(hit))} · {float(hit["angle_deg"]):.2f}°</p>'
                f'<p align="center"><img width="{image_width}" height="{image_width*9//20}" src="{name}"></p>'
                f'<p class="muted">{escape(overlap_label)}</p>')
        html += (
                f'<h2>{tr("pdf_findings")} {start+1}–{end} / {len(group)}</h2>'
                f'<table cellspacing="0" cellpadding="5" width="100%"><tr><th>№</th><th>{tr("pdf_phase")}</th>'
                f'<th>{tr("tool")}</th><th>{tr("pdf_component")}</th><th>{tr("pdf_finding")}</th><th>{tr("unit_mm")}³</th></tr>')
        for i, sample in enumerate(group[start:end], start+1):
            color = "#f2f5f9" if i % 2 else "#ffffff"
            finding, ink = (tr("pdf_conditional"), "#804500") if sample.get("conditional") else (tr("pdf_confirmed"), "#a12419")
            html += (f'<tr bgcolor="{color}"><td>{i}</td><td>{escape(_sample_phase(sample))}</td>'
                     f'<td>{escape(_tool_name(sample["tool"]))}</td><td>{escape(str(sample["component"]))}</td>'
                     f'<td style="color:{ink}"><b>{finding}</b></td>'
                     f'<td>{float(sample["occ_overlap_volume_mm3"]):.6g}</td></tr>')
        sheets.append(html + f'</table><p class="muted">{escape(tr("pdf_clearance_note"))}</p>')
    return sheets


def _collision_layout(cards, width, height, document):
    """Measure translated cards in Qt, keeping long findings on a single sheet."""
    sizes = []
    for html in cards:
        document.setTextWidth(900)
        document.setHtml("<html><body>" + html + "</body></html>")
        size = document.size()
        sizes.append(max(size.height(), 1))
    start = 0
    while start < len(cards):
        count = min(3, len(cards)-start)
        while count > 1 and sum(sizes[start:start+count]) * .67 + count*12 > height:
            count -= 1
        group = sizes[start:start+count]
        scale = (height - 12*count) / sum(group)
        y, sheet = 0., []
        for html, size in zip(cards[start:start+count], group):
            h = size*scale + 10
            sheet.append((html, (0, y, width, h), 670 if count == 1 else 900))
            y += h + 2
        yield sheet
        start += count


def _draw_sheet(painter, document, sheet, part, number, total, width, height, core, gui, options=None):
    options=options or PdfOptions()
    header,_ = page_bands(options)
    painter.save()
    try:
        font = gui.QFont(options.font_family)
        font.setPixelSize(font_pixels(13,options))
        font.setBold(True)
        painter.setFont(font)
        brand_width = painter.fontMetrics().horizontalAdvance("PressBrakeSim") + 12
        baseline = font_pixels(20,options)
        font.setPixelSize(font_pixels(17,options))
        painter.setFont(font)
        painter.setPen(gui.QColor(ink("#172638",options)))
        painter.drawText(4, baseline, painter.fontMetrics().elidedText(part, core.Qt.ElideMiddle, max(1,width-brand_width-20)))
        font.setPixelSize(font_pixels(13,options))
        painter.setFont(font)
        painter.setPen(gui.QColor(ink("#105fb7",options)))
        painter.drawText(width-brand_width, baseline, "PressBrakeSim")
        painter.setPen(gui.QColor(ink("#ced9e5",options)))
        painter.drawLine(4, header-font_pixels(6,options), width-4, header-font_pixels(6,options))
        painter.drawLine(4, height+header+font_pixels(6,options), width-4, height+header+font_pixels(6,options))
        painter.setPen(gui.QColor(ink("#485e72",options)))
        bottom = height+header+font_pixels(24,options)
        painter.drawText(4, bottom, tr("bend_instructions"))
        footer = f"{tr('pdf_page')} {number} / {total}"
        painter.drawText(width-painter.fontMetrics().boundingRect(footer).width()-6, bottom, footer)
        painter.translate(0, header)
        from .pdf_frames import draw_card_frame, draw_framed_document
        for html, (x, y, w, h), text_width in sheet:
            document.setTextWidth(text_width)
            document.setHtml("<html><body>" + html + "</body></html>")
            size = document.size()
            scale = min((w-10)/size.width(), (h-10)/size.height())
            left, top = x+(w-size.width()*scale)/2, y+4
            # Keep the existing slot measurements. The frame fits in the
            # existing inter-card gutter, preserving the four-up A4 packing.
            frame = core.QRectF(left-2,top-2,size.width()*scale+4,size.height()*scale+4)
            frame = frame.intersected(core.QRectF(x+1,y+1,w-2,h-2))
            painter.save()
            try:
                painter.translate(left, top)
                painter.scale(scale, scale)
                draw_framed_document(painter, document, core, gui, options)
            finally:
                painter.restore()
            if not html.startswith('<p id="pdf-page-note"'):
                draw_card_frame(painter,frame,core,gui,options)
    finally:
        painter.restore()


def export_bend_instructions_pdf(workspace, path, qt_core, gui, rows, *, positions_per_page=2, large_first=False, options=None):
    """Export one setup page per operation without modifying the active document."""
    from ..core.kinematics2d.developer_debug_log import debug_event, is_debug_log_enabled
    started = perf_counter()
    timing = {}
    checkpoint = started

    def mark(name):
        nonlocal checkpoint
        now = perf_counter()
        timing[name] = round(now - checkpoint, 5)
        checkpoint = now

    options = options or PdfOptions(positions_per_page=positions_per_page,large_first=large_first)
    if not options.has_content():
        raise ValueError(tr("pdf_select_section"))
    positions_per_page,large_first = options.positions_per_page,options.large_first
    revised = not large_first and (options.includes("reference") or options.includes("cards"))
    dense = revised or (positions_per_page >= 3 and not options.landscape and not large_first)
    if isinstance(positions_per_page, bool) or not isinstance(positions_per_page, int) or not 1 <= positions_per_page <= 10:
        raise ValueError("positions_per_page must be an integer from 1 to 10")
    session = workspace.session
    operations = session.controller.operation_steps
    prefix = tuple(workspace._manual_sequence_prefix)
    if prefix and not session.controller.has_stages:
        operations = operations[:len(prefix)]
    if not operations:
        raise ValueError(tr("no_bends_selected"))

    orientations = workspace._effective_operation_orientation_map()
    state = FoldState(session.graph, session.fixed_panel)
    document = gui.QTextDocument()
    document.setDefaultStyleSheet(css_for(_PDF_STYLE,options))
    font=gui.QFont(options.font_family)
    font.setPixelSize(font_pixels(13,options))
    document.setDefaultFont(font)
    text_options = document.defaultTextOption()
    text_options.setWrapMode(gui.QTextOption.WrapAtWordBoundaryOrAnywhere)
    document.setDefaultTextOption(text_options)
    manual = replace(workspace.tooling_setup, visible=True)
    from ..bcode.workspace import assignments
    assigned = dict(assignments(workspace, verify=True))
    rejected = getattr(workspace, "_collision_preview_tools", {})
    warnings = []
    frame = beam = None
    rest_z = ram_width = 0.0
    model = workspace.backgauge_model
    gauge = None
    clamp_height, clamp_depth, clamp_spans = CLAMP_HEIGHT_MM, 50.0, ()
    needs_machine = any(_has_pair(assigned.get(op.operation_id) or manual) for op in operations)
    if options.shows("collision"):
        needs_machine = needs_machine or any(_has_pair(t) for t in rejected.values() if t)
    if needs_machine and (options.includes("cards") or options.shows("collision")):
        library = workspace.tool_library.library_root
        if options.shows("frame") or options.shows("clamps"):
            try:
                frame, beam, rest_z, ram_width = load_frame_meshes(library)
            except _CAD_ERRORS:
                if options.shows("frame"):
                    warnings.append(tr("machine_frame_model_unavailable"))
        if options.shows("gauge") and model is not None and model.cad_geometry_enabled:
            try:
                gauge = load_gauge_mesh(library)
            except _CAD_ERRORS:
                warnings.append(tr("backgauge_model_unavailable"))
        try:
            config = getattr(workspace,"_project_clamp_config",None) or load_clamp_config(library)
            if not config.centres_mm and ram_width > 0:
                config = replace(config,clamp_count=int((ram_width+config.gap_between_mm)/(config.width_mm+config.gap_between_mm)))
            from freecad.bendseq.core.kinematics2d.tooling_assembly import clamp_spans_for_centres
            clamp_spans = clamp_spans_for_centres(config.centres_mm,config.width_mm)
            clamp_height,clamp_depth = config.height_mm,config.depth_mm
        except (OSError, ValueError, ClampValidatorError):
            if options.shows("clamps"):
                warnings.append(tr("pdf_missing_clamps"))

    # Resolve global virtual stock once per operation, even for table-only exports.
    if manual.match_active_bend_length and (manual.punch or manual.die):
        from ..core.kinematics2d.virtual_segments import layout as stock_layout, stationed_punch
        from ..core.geometry_backend.io.clamp_validator import ClampConfig
        try:
            supports = workspace._virtual_clamps()
        except (AttributeError, OSError, ValueError, ClampValidatorError):
            supports = ClampConfig.from_defaults()
        if not supports.centres_mm and clamp_spans:
            supports = replace(supports, positions_mm=tuple((a+b)/2 for a,b in clamp_spans))
        for op in operations:
            if op.operation_id in assigned:
                continue
            span = manual.length_override_mm or dist(*state.bends[op.bend_id].axis_xyz)
            x, valid = 0., True
            try:
                x, upper, valid = stationed_punch(manual.punch, span, supports)
                parts = (upper, stock_layout(manual.die, manual.die_length_override_mm or span, punch=False))
            except (OSError, ValueError, TypeError):
                parts = ((), ())
            assigned[op.operation_id] = replace(manual, virtual_segments=parts, active_bend_length_mm=span,
                                                station_xm_mm=x, station_unsupported=not valid)

    # Scope the caches to one export. Never retain a previous machine or
    # substitute another height for an exact recorded position.
    @lru_cache(maxsize=2)
    def bed_at(z):
        return _mesh_faces(frame, "frame", (0, 0, z)) if frame else ()

    @lru_cache(maxsize=2)
    def beam_at(z):
        return _mesh_faces(beam, "frame", (0, 0, z)) if beam else ()

    def machine_for(tooling):
        die_outline, _ = tooling.die_polygons_machine() if tooling.die is not None else ((), ())
        punch_outline, _ = tooling.punch_polygons_machine() if tooling.punch is not None else ((), ())
        bed_z = min((z for _, z in die_outline), default=0.0)
        punch_top = max((z for _, z in punch_outline), default=0.0) - tooling.ram_z_mm
        bed_faces = bed_at(bed_z)
        return bed_faces, bed_z, punch_outline, punch_top

    native_by_length = OrderedDict()
    layout = gui.QPageLayout(
        gui.QPageSize(gui.QPageSize.A4), gui.QPageLayout.Landscape if options.landscape else gui.QPageLayout.Portrait,
        qt_core.QMarginsF(*((9, 9, 9, 9) if dense else (12, 12, 12, 12))), gui.QPageLayout.Millimeter)
    available = layout.paintRectPixels(96)
    available_width, available_height = available.width(), available.height() - sum(page_bands(options))
    pages = []
    diagrams = []
    from freecad.bendseq.core.kinematics2d.collision_groups import representative_hit
    hits_by_operation = {}
    if options.shows("collision"):
        for hit in current_collision_hits(workspace):
            hits_by_operation.setdefault(hit.get("operation"), []).append(hit)
    flat_lengths = []
    gauges = []
    folded_lengths = []
    include_flange = options.includes("folded_edge_length")
    if revised:
        from .pdf_operator_sheet import (PrintOperation, WarningRegistry, LayoutRegistry, ToolLegend,
            metadata_html, build_summary_table, operator_card, summary_overview_sheets, append_notes)
        print_records=[]
        warning_registry=WarningRegistry()
        layout_registry=LayoutRegistry()
        def add_warnings(record, messages):
            entries=list(record.warnings)
            for msg,confirmed in messages:
                item=warning_registry.add(record.op.operation_id,msg,confirmed)
                if item is not None and item not in entries:
                    entries.append(item)
            record.warnings=tuple(entries)
    mark("setup")
    for index, (operation, row) in enumerate(zip(operations, rows[:len(operations)], strict=True)):
        bid = operation.bend_id
        tooling = replace(assigned.get(operation.operation_id) or manual, visible=True)
        paired = _has_pair(tooling)
        length = dist(*state.bends[bid].axis_xyz)
        reverse, rear_frame = _operation_orientation(workspace, orientations, index, operation)
        initial_angle = state.angles[bid]
        outer_radius = state.bends[bid].bend_zone.outer_radius_mm
        station = getattr(tooling, "station_xm_mm", 0.)
        try:
            placement = approach_placement(state, bid, tooling, reverse, rear_frame, station,
                                           solver=compute_machine_pose)
            before = build_sheet_preview_faces(
                state, session.panel_vertices_xy, bid, None, machine_placement=placement,
                panel_meshes=getattr(session.unfold_data, "panel_meshes", None))
            stop_info = gauge_for_pdf(workspace, index, operation, before, station,
                                      bend_length=length, ram_width=ram_width)
        except _CAD_ERRORS as exc:
            if options.includes("cards"):
                raise
            stop_info = PdfGauge(note=tr("gauge_limit_geometry_unavailable", error=str(exc)))
        gauges.append(stop_info.table_value())
        flange = getattr(session, "local_flanges", {}).get(bid)
        # Same local pitch as the die check, independent of prior folds and stop travel.
        flat = getattr(session, "local_bend_dimensions_mm", {}).get(bid)
        flat_lengths.append(flat)
        if is_debug_log_enabled():
            debug_event("PDF_BACKGAUGE_DISTANCE", flat_mm=flat, operation=operation.operation_id,
                        punch_reversed=bool(getattr(tooling.punch, "punch_reversed", False)),
                        reverse_axis=reverse, station_xm=station,
                        s_mm=stop_info.stop.s_mm if stop_info.stop is not None else None,
                        z_mm=stop_info.stop.z_mm if stop_info.stop is not None else None,
                        stations_xm=stop_info.stations, previous_angle_deg=initial_angle,
                        target_angle_deg=operation.target_angle_deg, nominal=stop_info.nominal,
                        note=stop_info.note)
        # Keep the real preceding angles, including pre-bends, even when
        # only a table (no 3D diagrams or tooling) is being exported.
        cards = options.includes("cards")
        if cards and paired:
            bed_faces, bed_z, punch_outline, punch_top = machine_for(tooling)
            upper_z, bottom_z, stroke = _tooling_positions(
                tooling, state, bid, operation.target_angle_deg,
                workspace.cycle_config.initial_clearance_mm,
            )
        else:
            stroke = 0.0
        state.set_angle(bid, operation.target_angle_deg)
        folded_length, reference = (post_operation_dimension(session, state, operation)
                                    if include_flange else (None, None))
        folded_lengths.append(folded_length)
        if include_flange and is_debug_log_enabled():
            debug_event("PDF_FOLDED_EDGE_LENGTH", operation=operation.operation_id, length_mm=folded_length,
                        panel=flange.panel if flange else None,
                        neighbour=flange.neighbour if flange else None,
                        variable=flange.variable if flange else None)
        if revised:
            record=PrintOperation(operation,tooling,stop_info,flat,folded_length,reverse,initial_angle,
                                  options=options,axis=state.bends[bid].axis_xyz)
            print_records.append(record)
            if stop_info.note:
                add_warnings(record,[(stop_info.note,False)])
            evidence=hits_by_operation.get(operation.operation_id,())
            if evidence:
                confirmed=sum(not h.get("conditional") for h in evidence)
                rejected_label=(" · "+tr("pdf_rejected")) if operation.operation_id in rejected else ""
                record.hit_label=(tr("collision") if confirmed else tr("pdf_conditional"))+rejected_label
                source=tr("collision_check")+rejected_label
                if any(h.get("phase")=="APPROACH" and h.get("fraction")==0 for h in evidence):
                    source+=" · "+tr("pdf_initial_overlap")
                add_warnings(record,[(" · ".join((source,_counts(confirmed,len(evidence)),tr("pdf_evidence"))),bool(confirmed))])
            if not cards:
                from .pdf_bend_table import _clamp_note
                add_warnings(record,[(_clamp_note(tooling),False)])
                if not paired:
                    add_warnings(record,[(tr("pdf_missing_tools"),False)])
        if not cards:
            continue
        placements = []
        after = _operation_faces(session, state, bid, "BOTTOM", reverse, rear_frame,
                                 bend_support_plane_zm(outer_radius, stroke), station, placements=placements)
        dimension_name = None
        if include_flange and options.shows("part"):
            setup_view = stop_section(before, stop_info) if stop_info.stop is not None else None
            folded_view = None
            if reference and placements and folded_length is not None:
                folded_view = flange_section(after, placements[0], reference, folded_length)
            if is_debug_log_enabled():
                debug_event("PDF_DIMENSION_SECTIONS", operation=operation.operation_id,
                            stop_section=bool(setup_view), folded_section=bool(folded_view),
                            reverse_axis=reverse, neighbour_angle=(
                                state.angles[flange.neighbour] if flange and flange.neighbour else None))
            if setup_view or folded_view:
                dimension_name = f"smbs-dim-{index}.png"
                diagrams.append((dimension_name, dimension_image(
                    qt_core, gui, setup_view, folded_view, stop_info.nominal, compact=dense)))
        stations, stop = stop_info.stations, stop_info.stop
        axis = ((0, station-length/2, 0), (0, station+length/2, 0))
        length = tooling.length_override_mm or length
        meshes = ()
        if not paired:
            scenes = (before, after)
            marks = None
        else:
            show_tools = options.shows("punch") or options.shows("die")
            meshes = _card_tool_meshes(native_by_length, tooling, length, options)
            marks = punch_marks(tooling, length) if options.shows("punch") else None
            section_preview = (suggested_sections(workspace, length)
                               if show_tools and not assigned and not marks
                               and not tooling.match_active_bend_length else None)
            gauge_faces = tuple(face for x in stations
                                for face in _mesh_faces(gauge, "gauge", (stop.s_mm, x, stop.z_mm))
                                ) if gauge and stop_info.draw_cad and stop is not None else ()
            scenes = []
            for sheet, ram_z in ((before, upper_z), (after, bottom_z)):
                beam_z = ram_z + punch_top + clamp_height if punch_outline else bed_z + rest_z
                mounts = beam_at(beam_z)
                clamps = _operation_clamps(tooling,clamp_spans,clamp_height,clamp_depth,beam_z) if options.shows("clamps") else ()
                tools = ()
                if show_tools:
                    tools = (build_tool_preview_faces(
                        tooling, active_bend_length_mm=length, punch_ram_z_mm=ram_z,
                        section_preview=section_preview,
                    ) if section_preview else _tools_for_diagram(tooling, length, ram_z, meshes))
                scenes.append((*bed_faces, *mounts, *clamps, *tools, *gauge_faces, *sheet))
        extent = _scene_extent(scenes,(before,after),axis,options)
        part_extent = _extent((*before, *after), axis)
        operation_hits = hits_by_operation.get(operation.operation_id, ())
        section_note = ""
        sample_section = None
        if paired and options.right_view == "section" and options.includes("part_inset") and operation_hits:
            hit = representative_hit(operation_hits)
            try:
                # A rejected alternative can differ from the assigned tool.
                sample_tool = rejected.get(operation.operation_id, tooling)
                sample_bed, sample_z, sample_outline, sample_top = machine_for(sample_tool)
                sample_sheet, _, sample_machine, box, _ = _collision_sample_scene(
                    workspace, hit, sample_tool, options, bed_faces=sample_bed, beam=beam,
                    bed_z=sample_z, rest_z=rest_z, punch_outline=sample_outline, punch_top=sample_top,
                    clamp_spans=clamp_spans, clamp_height=clamp_height, clamp_depth=clamp_depth,
                    native_by_length=native_by_length)
                sample_section = ((*sample_machine, *sample_sheet, *box), section_x(hit, box),
                                  _sample_caption(hit), _sample_evidence_label(box))
                section_note = (f"{tr('pdf_section_note')} {_sample_caption(hit)} · "
                                f"{tr('pdf_findings')}: {len(operation_hits)}")
            except _CAD_ERRORS as exc:
                section_note = f"{tr('section_unavailable')}: {tr_message(exc)}. {tr('pdf_evidence')}"
        card_options = options
        card_warnings = warnings
        stack = getattr(tooling, "station_layout", None)
        if stack and max(stack.shortfall) > 1e-6:
            card_warnings = [*warnings, tr("shortfall_warning")]
        if paired and tooling.match_active_bend_length:
            axis_length = dist(*state.bends[operation.bend_id].axis_xyz)
            die_size = getattr(tooling, "die_length_override_mm", None) or length
            if min(length, die_size) < axis_length - 1e-6:
                card_warnings = [*warnings, tr("shortfall_warning")]
        if getattr(tooling, "station_unsupported", False):
            card_warnings = [*card_warnings, (tr("single_clamp_preview", count=tooling.preview_clamp_minimum)
                if getattr(tooling, "preview_clamp_minimum", 0) else tr("no_punch_supported_by_the_specified_clamps"))]
        if not paired:
            card_warnings = [tr("pdf_missing_tools") + ". " + tr("pdf_sheet_only")]
            content = options.content.copy()
            if not options.shows("part"):
                content.update(before=False, after=False)
            if options.right_view == "3d":
                content["part_inset"] = False
            card_options = replace(options, content=content)
        for label, faces, sheet in zip(("before", "after"), scenes, (before, after)):
            if not card_options.includes(label):
                continue
            name = f"smbs-{index}-{label}.png"
            section = (faces, station, tr("pdf_setup") if label == "before" else tr("pdf_bottom"),
                       tr("pdf_nominal"))
            # Prefer the after panel, or before if after has been disabled.
            if sample_section is not None and (label == "after" or not options.includes("after")):
                section = sample_section
            diagrams.append((name, _diagram(qt_core, gui, faces, extent, part_extent, axis,
                                             sheet_faces=sheet, active_bend=bid, options=card_options,
                                             section=section)))

        details = []
        if options.includes("tool_details"):
            if tooling.length_override_mm is not None:
                details.append((tr("punch") if getattr(tooling, "die_length_override_mm", None) else tr("pdf_tool_length"), f"{tooling.length_override_mm:g} {tr('unit_mm')} · {tr('virtual')}"))
            for kind, column in (("punch", -2), ("die", -1)):
                if options.shows(kind):
                    details.append((tr(kind), _tool_line(tooling, kind, row[column],
                                                        segment_text=options.includes("segment_text"))))
        if include_flange:
            details.append(("F · " + tr("flat_flange_mm"), folded_length_text(flat)))
        details.append(("S · " + tr("pdf_stop_distance"), stop_info.card_value()))
        if include_flange:
            value = folded_length_text(folded_length)
            details.append(("L · " + tr("pdf_outside"), f"L = {value} {tr('unit_mm')}" if folded_length is not None else value))
        start = index - index % positions_per_page
        slots = operation_page_slots(min(positions_per_page, len(operations)-start),
                                     available_width, available_height, large_first=large_first)
        x, y, width, height = slots[index-start]
        wide = width > height and options.includes("before") and options.includes("after")
        tooling_layout = None
        if card_options.includes("tool_layout"):
            from .pdf_tooling_layout import collect_layout, layout_image, layout_text, layout_notes
            try:
                layout_data = collect_layout(tooling, dist(*state.bends[bid].axis_xyz),
                                             clamp_spans, ram_width, meshes)
                if revised:
                    record.group=layout_registry.add(operation.operation_id,layout_data)
                else:
                    image_width = 355 if dense else 960 if wide else 640
                    layout_resource = f"smbs-layout-{index}.png"
                    layout_view, image_height = layout_image(qt_core, gui, layout_data, image_width, compact=dense)
                    diagrams.append((layout_resource, layout_view))
                    tooling_layout = (layout_resource, image_width, image_height,
                                      layout_notes(layout_data), layout_text(layout_data, include_ids=not card_options.includes("tool_details")))
                if dense and stack and card_options.includes("tool_details") and tooling.length_override_mm is None:
                    identities = {tr(kind): stack.layout.name + " · " + " / ".join(dict.fromkeys(
                        p.tool for p in stack.layout.active(kind))) for kind in ("punch", "die")}
                    details = [(label, identities.get(label, value)) for label,value in details]
            except (ValueError, TypeError, AttributeError, ArithmeticError, RuntimeError) as exc:
                # Never turn invalid machine positions into a plausible drawing.
                card_warnings = [*card_warnings, tr("tool_layout") + " · " + tr("pdf_unavailable")]
                debug_event("PDF_TOOL_LAYOUT_UNAVAILABLE", operation=operation.operation_id, reason=str(exc))
        if revised:
            record.options=card_options
            record.dimension_name=dimension_name
            record.section_note=section_note
            record.tool_details=tuple((label,value) for label,value in details
                                      if not label.startswith(("F · ","S · ","L · ")))
            if record.group:
                # The map already prints active segment coordinates and IDs.
                # Add descriptive profile names only when they differ from those IDs.
                record.tool_details=tuple((tr(kind),profile.name) for kind in ("punch","die")
                    if card_options.includes("tool_details") and card_options.shows(kind)
                    and (profile:=getattr(tooling,kind,None)) is not None
                    and profile.name!=profile.tool_id)
            messages=[(msg,False) for msg in card_warnings]
            conditional=mark_label(marks,tr,tooling) if marks else ""
            if conditional:
                messages.append((conditional+" · "+tr("pdf_amber"),False))
            add_warnings(record,messages)
        else:
            html = _operation_html(index, len(operations), operation, initial_angle, reverse, details, card_options,
                                   conditional=mark_label(marks, tr, tooling) if marks else "", hits=operation_hits,
                                   rejected_tool=operation.operation_id in rejected,
                                   section_note=section_note, warnings=card_warnings, wide=wide,
                                   dimension_name=dimension_name, tooling_layout=tooling_layout, dense=dense)
            pages.append((html, (x, y, width, height), 1000 if wide else 670))
    if revised:
        from .pdf_tooling_layout import layout_image
        legend=ToolLegend(diagrams,options,qt_core,gui,_COLORS)
        for record in print_records:
            record.tool_codes=legend.for_operation(record)
        for group in layout_registry.groups:
            resource=f"smbs-layout-{group.code}.png"
            map_height=90 if positions_per_page >= 4 and not options.landscape else 120
            image,h=layout_image(qt_core,gui,group.data,700,height=map_height)
            diagrams.append((resource,image))
            group.image=(resource,700,h)
        if options.includes("cards"):
            colors=bend_colors(operations)
            for i,record in enumerate(print_records,1):
                html=operator_card(i,len(print_records),record,colors,_bend_direction,warning_registry)
                pages.append((html,None,available_width-12))
    mark("operation_cards")
    collision_pages = []
    if options.shows("collision"):
        from freecad.bendseq.core.kinematics2d.collision_groups import collision_groups, representative_hit
        selected_ids = tuple(op.operation_id for op in operations)
        hits = tuple(h for h in current_collision_hits(workspace) if h.get("operation") in selected_ids)
        groups = collision_groups(hits,grouped=options.group_collisions,operation_order=selected_ids)
        for index, group in enumerate(groups):
            hit = representative_hit(group)
            op = hit["operation"]
            tooling = replace(rejected.get(op) or assigned.get(op, manual), visible=True)
            if not _has_pair(tooling):
                collision_pages.append(f'<h1>{tr("pdf_evidence")} · {escape(str(op))}</h1>'
                                       f'<p>{tr("pdf_missing_tools")}. {tr("pdf_unavailable")}.</p>')
                continue
            bed_faces, bed_z, punch_outline, punch_top = machine_for(tooling)
            try:
                collision_pages.extend(_collision_sheets(workspace,hit,tooling,options,qt_core,gui,diagrams,index,
                    bed_faces=bed_faces,beam=beam,bed_z=bed_z,rest_z=rest_z,
                    punch_outline=punch_outline,punch_top=punch_top,clamp_spans=clamp_spans,
                    clamp_height=clamp_height,clamp_depth=clamp_depth,native_by_length=native_by_length,group=group))
            except _CAD_ERRORS as exc:
                collision_pages.append(f'<h1>{tr("pdf_evidence")} · {escape(str(hit.get("operation","")))}</h1>'
                                       f'<p>{tr("pdf_unavailable")}: {escape(tr_message(exc))}</p>')
        if not collision_pages and pages and (positions_per_page == 2 or dense):
            html, slot, tw = pages[-1]
            pages[-1] = (html + _notice(tr("pdf_no_findings")), slot, tw)
        elif not collision_pages:
            collision_pages.append(f'<h1>{tr("pdf_evidence")}</h1><p>{tr("pdf_no_findings")}</p>')

    reference = []
    mark("collision_pages")
    flat = _flat_html(session, operations, qt_core, gui, diagrams, include_legend=not revised) if options.includes("flat_pattern") else ""
    overview=[]
    summary=None
    print_notes=[]
    if revised:
        drawing=Path(suggested_pdf_path(workspace)).stem
        heading=metadata_html(session,drawing,len(operations))
        heading+=f'<p class="muted">{escape(tr("pdf_print_see_summary"))}</p>'
        if options.includes("reference") or flat:
            overview.append(heading+flat)
        if options.includes("reference"):
            summary=build_summary_table(print_records,options,_bend_direction,warning_registry,legend)
        note=[]
        if any(r.gauge.nominal and r.gauge.stop is not None for r in print_records):
            note.append("* — "+tr("pdf_contact_unconfirmed"))
        note.append("— — "+tr("pdf_print_missing_value"))
        if include_flange:
            note.append(tr("pdf_flange_note"))
        if layout_registry.groups and positions_per_page >= 4 and not options.landscape:
            note.append(tr("pdf_layout_operator"))
        note.append(tr("the_diagrams_show_part_orientation_and_shape_verify_collisions"))
        print_notes.append('<p class="muted">'+" · ".join(escape(n) for n in note)+'</p>')
        print_notes.extend(warning_registry.blocks([r.op.operation_id for r in print_records]))
        flat=""
    elif options.includes("reference"):
        drawing = Path(suggested_pdf_path(workspace)).stem
        reference.extend(bend_tables(session, drawing, operations, gauges, manual, assigned,
                                    diagrams, options, qt_core, gui, _COLORS, _bend_direction,
                                     folded_lengths=folded_lengths, flat_lengths=flat_lengths))

    if not revised and not reference and not pages:
        from .pdf_bend_table import gauge_only_tables
        gauge_pages = list(gauge_only_tables(operations, gauges, folded_lengths if include_flange else (),
                                              flat_lengths if include_flange else ()))
    else:
        gauge_pages = []
    document.setHtml("<html><body></body></html>")
    for name, image in diagrams:
        document.addResource(gui.QTextDocument.ImageResource, qt_core.QUrl(name), image_for(image, gui, options))
    # All rich text is styled before measuring, so larger type triggers the
    # adaptive page pack rather than overflow or silently losing warning rows.
    pages=[(html_for(html,options),slot,tw) for html,slot,tw in pages]
    collision_pages=[html_for(html,options) for html in collision_pages]
    reference=[html_for(html,options) for html in reference]
    gauge_pages=[html_for(html,options) for html in gauge_pages]
    flat=html_for(flat,options)
    overview=[html_for(html,options) for html in overview]
    print_notes=[html_for(html,options) for html in print_notes]
    mark("overview_and_resources")
    destination = Path(path).absolute()
    with TemporaryDirectory(dir=destination.parent) as tmp:
        output = Path(tmp) / "bend-instructions.pdf"
        writer = gui.QPdfWriter(str(output))
        writer.setResolution(96)
        writer.setPageLayout(layout)
        writer.setTitle(tr("bend_instructions") + " · " + session.part_label)
        full = (0, 0, available_width, available_height)
        sheets = []
        if revised:
            sheets.extend(summary_overview_sheets(overview,summary,available_width,available_height,document,
                                                  lambda html: html_for(html,options)))
        elif reference:
            cols = reference_columns(len(operations), options.landscape, options.text_scale)
            text_width = reference_width(cols, options.landscape)
            table = "".join(reference)
            combined = None
            if flat and len(reference) == 1 and (not options.landscape or cols <= 4):
                if options.landscape:
                    split = available_width * .43
                    combined = [(flat, (0, 0, split, available_height), 670),
                                (table, (split, 0, available_width-split, available_height), text_width)]
                else:
                    half = available_height / 2
                    combined = [(flat, (0, 0, available_width, half), 670),
                                (table, (0, half, available_width, half), text_width)]
                if options.text_scale > 100:
                    # Do not shrink larger requested type back to tiny text,
                    # but keep the compact overview if the enlarged table fits.
                    _, (_,_,w,h), tw = combined[1]
                    document.setTextWidth(tw)
                    document.setHtml("<html><body>"+table+"</body></html>")
                    size=document.size()
                    if min((w-10)/max(1,size.width()),(h-10)/max(1,size.height())) < .9:
                        combined=None
            if combined:
                sheets.append(combined)
            else:
                if flat:
                    sheets.append([(flat, full, 670)])
                if options.text_scale > 100:
                    sheets.extend([(html,full,text_width)] for html in reference)
                else:
                    sheets.append([(table, full, text_width)])
        elif flat:
            sheets.append([(flat, full, 670)])
        sheets.extend([(html, full, 670)] for html in gauge_pages)
        if dense and pages:
            if revised:
                page_note='<p id="pdf-page-note" class="muted">'+escape(tr("pdf_print_see_summary"))+'</p>'
            else:
                page_note = '<p class="muted">' + escape(tr("the_diagrams_show_part_orientation_and_shape_verify_collisions"))
                if include_flange:
                    page_note += ' · ' + escape(tr("pdf_flange_note"))
                page_note += '</p>'
            sheets.extend(_dense_card_layout(pages, available_width, available_height, document, positions_per_page, html_for(page_note,options)))
        else:
            sheets.extend(pages[i:i+positions_per_page] for i in range(0, len(pages), positions_per_page))
        if (positions_per_page == 2 or dense) and not options.landscape and options.group_collisions:
            sheets.extend(_collision_layout(collision_pages, available_width, available_height, document))
        else:
            sheets.extend([(html, full, 670)] for html in collision_pages)
        if revised:
            footer=html_for('<p id="pdf-page-note" class="muted">'+escape(tr("pdf_print_see_summary"))+'</p>',options)
            append_notes(sheets,print_notes,available_width,available_height,document,replace_footer=footer)
        painter = gui.QPainter(writer)
        if not painter.isActive():
            raise OSError(tr("could_not_save_the_pdf"))
        try:
            for number, sheet in enumerate(sheets, 1):
                if number > 1 and not writer.newPage():
                    raise OSError(tr("could_not_save_the_pdf"))
                _draw_sheet(painter, document, sheet, session.part_label, number, len(sheets),
                            available_width, available_height, qt_core, gui, options)
        finally:
            painter.end()
        del writer
        if not output.is_file() or output.stat().st_size == 0:
            raise OSError(tr("could_not_save_the_pdf"))
        # Validate the temporary file before replacing an existing PDF.
        with output.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise OSError(tr("could_not_save_the_pdf"))
        assignments(workspace, verify=True)
        output.replace(destination)
    mark("write_pdf")
    if is_debug_log_enabled():
        debug_event("PDF_EXPORT_TIMING", seconds=timing, operations=len(operations),
                    diagrams=len(diagrams), pages=len(sheets), bed_reuses=bed_at.cache_info().hits,
                    beam_reuses=beam_at.cache_info().hits)
