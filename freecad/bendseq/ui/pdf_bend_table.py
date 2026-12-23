"""Operator reference table for the bend instruction PDF."""
from html import escape
from freecad.bendseq.ui.localization import tr
from math import dist, isfinite
from colorsys import hls_to_rgb

from .pdf_folded_dimension import folded_length_text
from freecad.bendseq.ui.tool_section_preview import draw_tool_section


def _stop_cell(value):
    text = escape(value)
    if value.endswith("*"):
        return f'<b style="color:#844100">{text}<br>{escape(tr("pdf_calculated"))}</b>'
    return text


def bend_colors(operations):
    """Stable colors by first use. Multiple stages on a line share its color."""
    palette = ("#1261bd", "#b44109", "#007557", "#8536b2", "#ac245d", "#006e86",
               "#865b00", "#4149ac", "#57720b", "#a42c2c")
    colors = {}
    for op in operations:
        if op.bend_id in colors:
            continue
        i = len(colors)
        if i < len(palette):
            ink = palette[i]
        else:
            rgb = hls_to_rgb((i * 0.61803398875) % 1, .31, .75)
            ink = "#%02x%02x%02x" % tuple(round(c*255) for c in rgb)
        colors[op.bend_id] = ink
    return colors


def reference_columns(count, landscape, text_scale=100):
    """Fill the current strip before starting another on the same sheet."""
    return min(count, max(1,int((20 if landscape else 15)*min(1.,100/text_scale))))


def reference_width(columns, landscape):
    return max(960 if landscape else 670, 155 + 76*columns)


def _warning_icon(diagrams, core, gui):
    """Embed a high-contrast symbol independent of installed symbol fonts."""
    if gui is None:
        return "⚠"
    name = "schedule-clamp-warning.png"
    if not any(key == name for key, _ in diagrams):
        image = gui.QImage(64, 60, gui.QImage.Format_ARGB32)
        image.fill(0)
        painter = gui.QPainter(image)
        try:
            painter.setRenderHint(gui.QPainter.Antialiasing)
            painter.setBrush(gui.QColor("#ffcc24"))
            painter.setPen(gui.QPen(gui.QColor("#865600"), 3))
            painter.drawPolygon(gui.QPolygon([core.QPoint(32, 4), core.QPoint(61, 56),
                                              core.QPoint(3, 56)]))
            painter.setPen(core.Qt.NoPen)
            painter.setBrush(gui.QColor("#352700"))
            painter.drawRoundedRect(29, 21, 6, 19, 2, 2)
            painter.drawEllipse(29, 44, 6, 6)
        finally:
            painter.end()
        diagrams.append((name, image))
    return f'<img src="{name}" width="17" height="16">'


def _clamp_note(setup):
    if not getattr(setup, "station_unsupported", False):
        return ""
    count = getattr(setup, "preview_clamp_minimum", 0)
    return (tr("single_clamp_preview", count=count) if count
            else tr("no_punch_supported_by_the_specified_clamps"))


def _profile(setup, kind, number, diagrams, options, core, gui, colors, width, codes, legend):
    tool = getattr(setup, kind, None)
    if tool is None:
        return "—"
    name = str(tool.name or tool.tool_id)
    identity = (str(getattr(tool, "tool_id", "")), name)
    prefix = "P" if kind == "punch" else "D"
    code = codes.setdefault(identity, f"{prefix}{len(codes)+1:02d}")
    legend[code] = identity
    label = f"<b>{code}</b>"
    if kind == "punch":
        from ..core.kinematics2d.punch_orientation import punch_angle
        label += f" · {punch_angle(tool)}°"
    assembly = getattr(setup, "tool_assembly", None)
    if kind == "punch" and getattr(assembly, "punch_cutouts_mm", None) is not None:
        label += f"<br>X = {assembly.punch_center_xm:+.2f} {escape(tr('unit_mm'))}"
    elif getattr(setup, "station_xm_mm", 0.):
        label += f"<br>X = {setup.station_xm_mm:+.2f} {escape(tr('unit_mm'))}"
    try:
        outer, holes = getattr(setup, kind + "_polygons_machine")()
        if not outer:
            return label
        image = draw_tool_section((outer, *holes), gui.QColor(colors[kind]), core, gui,
                                  opacity=options.alpha(kind))
    except (AttributeError, TypeError, ValueError, RuntimeError):
        return label
    name = f"schedule-{number}-{kind}.png"
    diagrams.append((name, image.toImage()))
    return f'<img src="{name}" width="{width}" height="{round(width*145/220)}"><br>{label}'


def _stock_parts(setup, kind, axis):
    """Use nominal stock, never the stretched display spans or an unconfirmed proposal."""
    tool = getattr(setup, kind, None)
    if tool is None:
        return ()
    selected = getattr(setup, "virtual_segments", ())
    if getattr(setup, "match_active_bend_length", bool(selected)):
        if selected:
            return selected[0 if kind == "punch" else 1]
        from freecad.bendseq.core.kinematics2d.virtual_segments import layout
        try:
            return layout(tool, dist(*axis), punch=kind == "punch")
        except (OSError, ValueError, TypeError):
            return ()
    spans = getattr(setup, kind + "_section_spans_xm", ())
    return tuple((round(right-left, 6), "", 0) for left, right in sorted(spans))


def _segment_rows(session, operations, manual, assigned, options, *, combine=True):
    """Keep shades stable across all strips and distinguish handed end pieces."""
    kinds = [k for k in ("punch", "die") if options.shows(k)]
    if not kinds or not options.includes("segment_text"):
        return [], []
    shades = {}
    fills = []
    values = {k: [] for k in kinds}
    for op in operations:
        setup = assigned.get(op.operation_id, manual)
        axis = session.fold_state.bends[op.bend_id].axis_xyz
        key = []
        for kind in kinds:
            parts = _stock_parts(setup, kind, axis)
            text = " + ".join(f"{size:g}" + (f" ({tr(side)} {width:g})" if side and not combine else "")
                              for size, side, width in parts)
            values[kind].append(text or "—")
            tool = getattr(setup, kind, None)
            key.append((getattr(tool, "tool_id", getattr(tool, "name", "")), tuple(parts)))
        if not any(parts for _, parts in key):
            fills.append(None)
            continue
        signature = tuple(key)
        if signature not in shades:
            hue = (.58 + len(shades)*.61803398875) % 1
            rgb = hls_to_rgb(hue, .89, .78)
            shades[signature] = "#%02x%02x%02x" % tuple(round(c*255) for c in rgb)
        fills.append(shades[signature])
    if not shades:
        return [], []
    if combine and len(kinds) == 2 and values["punch"] == values["die"]:
        return [(tr("segments") + ", " + tr("unit_mm"), values["punch"])], fills
    return [(tr(kind) + "<br>" + tr("segments") + ", " + tr("unit_mm"), values[kind]) for kind in kinds], fills


def bend_tables(session, drawing, operations, gauges, manual, assigned, diagrams, options,
                core, gui, colors, direction, *, folded_lengths=(), flat_lengths=()):
    thickness = getattr(session.unfold_data, "thickness_mm", None)
    if not thickness:
        zone = getattr(session.fold_state.bends[operations[0].bend_id], "bend_zone", None)
        thickness = getattr(zone, "thickness_mm", None)
    metal = f"{thickness:.2f} {tr('unit_mm')}" if thickness and isfinite(thickness) and thickness > 0 else "—"
    capacity = reference_columns(len(operations), options.landscape, options.text_scale)
    text_width = reference_width(capacity, options.landscape)
    label_pct = min(26, 15000/text_width)
    cell_pct = (100-label_pct)/capacity
    width = min(100, int(text_width*cell_pct/100)-15)
    inks = bend_colors(operations)
    lengths = [getattr(assigned.get(op.operation_id, manual), "length_override_mm", None)
               for op in operations]
    segments, fills = _segment_rows(session, operations, manual, assigned, options, combine=False)
    include_flange = options.includes("folded_edge_length")
    if include_flange and not folded_lengths:
        folded_lengths = (None,) * len(operations)
    codes = {"punch": {}, "die": {}}
    for start in range(0, len(operations), capacity):
        ops = operations[start:start+capacity]
        numbers = range(start+1, start+1+len(ops))
        legend = {}
        notes = [_clamp_note(assigned.get(op.operation_id, manual)) for op in ops]
        warnings = list(dict.fromkeys(note for note in notes if note))
        icon = _warning_icon(diagrams, core, gui) if warnings else ""
        markers = {note: icon + (f"<sup>{i}</sup>" if len(warnings) > 1 else "")
                   for i, note in enumerate(warnings, 1)}
        rows = [
            (tr("pdf_bend_number"), [
                f'<b style="color:{inks[op.bend_id]}">{n:02d}</b>{markers.get(note, "")}<br>{escape(op.operation_id)}'
                for n, op, note in zip(numbers, ops, notes)]),
            (tr("bend_direction"), [escape(direction(op.target_angle_deg)) for op in ops]),
            (tr("bend_angle"), [f"<b>{abs(op.target_angle_deg):.2f}°</b>" for op in ops]),
        ]
        if include_flange and flat_lengths:
            rows.append(("F · " + tr("flat_flange_mm"),
                         [folded_length_text(flat_lengths[n-1]) for n in numbers]))
        rows.append((tr("pdf_stop_distance") + "<br>S, " + tr("unit_mm"), [_stop_cell(gauges[n-1]) for n in numbers]))
        if include_flange:
            rows.append((tr("pdf_outside") + "<br>L, " + tr("unit_mm"),
                         [folded_length_text(folded_lengths[n-1]) for n in numbers]))
        if options.includes("tool_details") and any(lengths):
            rows.append((tr("pdf_manual_length") + ", " + tr("unit_mm"), [
                f"{value:g}" if value else "—" for value in lengths[start:start+capacity]]))
        for kind in ("punch", "die"):
            if options.includes("tool_details") and options.shows(kind):
                rows.append((tr(kind), [
                    _profile(assigned.get(op.operation_id, manual), kind, n, diagrams, options,
                             core, gui, colors, width, codes[kind], legend) for n, op in zip(numbers, ops)]))
        segment_start = len(rows)
        kinds = [k for k in ("punch", "die") if options.shows(k)]
        for kind, (title, cells) in zip(kinds, segments):
            cells = cells[start:start+len(ops)]
            if len(kinds) == len(segments) and getattr(options, kind + "_segments", True):
                from .tool_segment_display import segment_strip
                cells = [segment_strip(kind, cell) for cell in cells]
            rows.append((title, cells))
        html = ""
        if not start:
            html = ('<table width="100%" cellspacing="0" cellpadding="6" bgcolor="#e6effc"><tr>'
                    f'<td width="65%">{escape(tr("pdf_drawing"))}<br><b style="font-size:18px">{escape(drawing)}</b></td>'
                    f'<td>{escape(tr("thickness_mm"))}<br><b style="font-size:18px">{metal}</b></td></tr></table>')
        html += '<table width="100%" cellspacing="2" cellpadding="4">'
        for i, (title, cells) in enumerate(rows):
            bg = "#dceafb" if not i else "#f0f4f9" if i%2 else "#f9fafc"
            html += f'<tr bgcolor="{bg}"><td width="{label_pct:.3f}%" valign="middle"><b>{title}</b></td>'
            for index, cell in enumerate(cells, start):
                shade = fills[index] if fills and (i == 0 or i >= segment_start) else None
                fill = f' bgcolor="{shade}"' if shade else ""
                html += f'<td{fill} width="{cell_pct:.3f}%" align="center" valign="middle">{cell}</td>'
            if len(ops) < capacity:
                html += f'<td bgcolor="#ffffff" width="{(capacity-len(ops))*cell_pct:.3f}%"></td>'
            html += "</tr>"
        html += "</table>"
        for note, marker in markers.items():
            html += f'<p style="color:#634100">{marker} <b>{escape(note)}</b></p>'
        for kind, prefix in (("punch", "P"), ("die", "D")):
            entries = []
            for code, (tool_id, name) in sorted(legend.items()):
                if code.startswith(prefix):
                    full = f"{name} ({tool_id})" if tool_id and name != tool_id else name
                    entries.append(f'<b style="color:#105fb7">{code}</b> {escape(full)}')
            if entries:
                html += f'<p><b>{escape(tr(kind))}</b> &nbsp; ' + " &nbsp; · &nbsp; ".join(entries) + "</p>"
        if include_flange:
            html += f'<p class="muted">{escape(tr("pdf_flange_note"))}</p>'
        if any(gauges[n-1].endswith("*") for n in numbers):
            html += f'<p class="muted">* {escape(tr("pdf_contact_unconfirmed"))}</p>'
        if any(gauges[n-1] == "—" for n in numbers):
            html += f'<p class="muted">— {escape(tr("no_rear_edge_was_found_for_automatic_backgauge_placement"))}</p>'
        yield html


def gauge_only_tables(operations, gauges, folded_lengths=(), flat_lengths=()):
    """Keep operator dimensions available even without cards or reference."""
    for start in range(0, len(operations), 16):
        limit = start + 16
        rows = zip(operations[start:limit], gauges[start:limit], strict=True)
        lengths = folded_lengths[start:limit]
        title = tr("pdf_stop_distance")
        html = (f'<h1>{escape(title)}</h1><table width="100%" cellspacing="2" cellpadding="5">'
                f'<tr bgcolor="#dceafb"><th>{escape(tr("operation"))}</th>'
                f'<th>{escape(title)}<br>S, {escape(tr("unit_mm"))}</th>')
        if flat_lengths:
            html += f'<th>F · {escape(tr("flat_flange_mm"))}</th>'
        if lengths:
            html += f'<th>{escape(tr("pdf_outside"))}<br>L, {escape(tr("unit_mm"))}</th>'
        html += "</tr>"
        for i, (op, value) in enumerate(rows):
            html += f'<tr bgcolor="#f0f4f9"><td>{escape(op.operation_id)}</td><td>{_stop_cell(value)}</td>'
            if flat_lengths:
                html += f'<td>{folded_length_text(flat_lengths[start+i])}</td>'
            if lengths:
                html += f'<td>{folded_length_text(lengths[i])}</td>'
            html += "</tr>"
        html += "</table>"
        values = gauges[start:limit]
        if lengths:
            html += f'<p class="muted">{escape(tr("pdf_flange_note"))}</p>'
        if any(value.endswith("*") for value in values):
            html += f'<p class="muted">* {escape(tr("pdf_contact_unconfirmed"))}</p>'
        if "—" in values:
            html += f'<p class="muted">— {escape(tr("no_rear_edge_was_found_for_automatic_backgauge_placement"))}</p>'
        yield html
