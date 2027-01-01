"""Per-operation evidence shared by the selection report and the operation tree."""
from .localization import component_label, phase_label, tr, tr_message


def unrepresented_zone_warning(session):
    """A complete motion sample is not a verified part if its zone is not represented."""
    zones = getattr(getattr(session, "panel_build", None), "unrepresented_bend_zones", ())
    if not zones:
        return ""
    return " · ".join((tr("folding_finding_geometry_unverified"),
                       *(tr("a_hole_intersects_the_bend_zone", bend=bid) for bid in zones)))


def annotate_mesh_geometry(report, session):
    """Record incomplete evidence without changing the sampled CNC results.

    Called after the actual check, before caching/publishing its verdict.
    Every operation sees the whole workpiece, so the warning is not limited
    to the operation which bends the interrupted strip. Keep all hits.
    """
    warning = unrepresented_zone_warning(session)
    if warning:
        zones = getattr(session.panel_build, "unrepresented_bend_zones", ())
        ops = dict.fromkeys((*report["completed"], *(hit["operation"]
                             for field in ("findings", "conditional_findings")
                             for hit in report[field])))
        report["unresolved"].extend({"operation": op, "tool": "", "component": ", ".join(zones),
                                     "phase": "", "reason": warning,
                                     "geometry_warning": True} for op in ops)
    return report


def failure_text(code, length, detail):
    if code == "NO_SUPPORTED_PUNCH_LAYOUT":
        code = detail.get("cause", code)
    if code in ("NO_SUPPORTED_PUNCH_LAYOUT", "NO_CLAMP_COMPATIBLE_ASSEMBLY"):
        return tr("no_punch_supported_by_the_specified_clamps")
    if code == "INVALID":
        return tr("segments") + " · " + tr("invalid_configuration")
    if code in ("PUNCH_COVERAGE", "DIE_COVERAGE"):
        a, b = detail["span_mm"]
        return (f"{tr(code.split('_')[0].lower())} · {a:g} … {b:g} {tr('unit_mm')} · "
                + tr("stock_for_length_missing", length=length))
    if code == "NATIVE_STOCK_COVERAGE" and "shortfall_ends_mm" in detail:
        failures = []
        for kind, ends, limit in zip(("punch", "die"), detail["shortfall_ends_mm"], detail["limit_per_side_mm"]):
            if max(ends) > limit + 1e-6:
                failures.append(f"{tr(kind)} · {ends[0]:g} / {ends[1]:g} {tr('unit_mm')} · "
                                f"{tr('shortfall_per_side')}: {limit:g} {tr('unit_mm')}")
        return tr("stock_for_length_missing", length=length) + " · " + " · ".join(failures)
    if code in ("NO_INVENTORY_COMBINATION", "NATIVE_STOCK_COVERAGE", "PUNCH_STOCK"):
        prefix = tr("punch") + " · " if code == "PUNCH_STOCK" else ""
        return prefix + tr("stock_for_length_missing", length=length)
    return ""


def trajectory_contact_text(hit):
    """Use identical phase, position and volume in the table and review."""
    from .operation_editor import label
    angle = hit.get("angle_deg")
    position = f"{100*hit['fraction']:.2f} %"
    if angle is not None:
        position += f" · {angle:+.3f}°"
    return " · ".join((label(hit["phase"]),position,hit["component"],label(hit["tool"]),
                       f"{hit['occ_overlap_volume_mm3']:.4g} mm³"))


def verdict(hits=(), *, complete=False, notes=()):
    hard = [h for h in hits if not h.get("conditional")]
    state = "collision" if hard else "conditional" if hits else "warning" if notes else "clear" if complete else "idle"
    lines = []
    for hit in hits:
        kind = hit.get("tool")
        label = tr("conditional" if hit.get("conditional") else "collision_951bdd0b")
        if hit.get("trajectory"):
            lines.append(label+" · "+trajectory_contact_text(hit))
            continue
        tool = tr(kind) if kind in ("punch", "die", "clamps") else kind
        if hit.get("formed_bend_depth_mm") is not None:
            tool += f" · {hit['formed_bend_angle_deg']:+g}° · ΔZ = {hit['formed_bend_depth_mm']:.4f} mm"
        lines.append(" · ".join(str(x) for x in (label, tool, component_label(hit.get("component")), phase_label(hit.get("phase", ""))) if x))
    if not hits and complete:
        lines.append(tr("no_collisions_found_at_the_checked_positions"))
    lines.extend(tr_message(note) for note in notes)
    return state, "\n".join(dict.fromkeys(lines)) or tr("not_checked")


def mesh_verdicts(report, tools):
    groups = {}
    for key in ("findings", "conditional_findings"):
        for hit in report[key]:
            groups.setdefault(hit["operation"], []).append(dict(hit, conditional=key == "conditional_findings"))
    notes = {}
    for row in report["unresolved"]:
        notes.setdefault(row["operation"], []).append(row.get("reason") or tr("could_not_verify"))
    for op in report["pending"]:
        notes.setdefault(op, [tr("the_check_is_incomplete")])
    for op in report.get("unassigned", ()):
        unsupported = getattr(tools.get(op), "station_unsupported", False)
        notes[op] = [tr("no_punch_supported_by_the_specified_clamps" if unsupported else "select_a_punch_and_die_first")]
    done = set(report["completed"])
    for op in done:
        stack = getattr(tools.get(op), "station_layout", None)
        if stack and max(stack.shortfall)>1e-6:
            notes.setdefault(op, []).append(tr("shortfall_warning"))
        minimum = getattr(tools.get(op), "preview_clamp_minimum", 0)
        if minimum:
            notes.setdefault(op, []).append(tr("single_clamp_preview", count=minimum))
    return {op: verdict(groups.get(op, ()), complete=op in done and op not in notes, notes=notes.get(op, ()))
            for op in done | groups.keys() | notes.keys()}


def badge(gui, core, state):
    """Shape and colour both encode the result. Draw once per tree and status."""
    color, paths = {
        "collision": ("#c52b36", ((6, 6, 14, 14), (6, 14, 14, 6))),
        "conditional": ("#b96700", ((10, 5, 10, 11), (10, 15, 10, 15))),
        "warning": ("#7653aa", ((5, 10, 15, 10),)),
        "clear": ("#14804a", ((5, 10, 9, 14), (9, 14, 15, 6))),
        "idle": ("#78828c", ()),
    }[state]
    pix = gui.QPixmap(40, 40)
    pix.fill(core.Qt.transparent)
    painter = gui.QPainter(pix)
    try:
        painter.setRenderHint(gui.QPainter.Antialiasing)
        painter.scale(2, 2)
        painter.setPen(gui.QPen(gui.QColor(color), 1.8))
        if paths:
            painter.setBrush(gui.QColor(color))
        painter.drawEllipse(2, 2, 16, 16)
        painter.setPen(gui.QPen(gui.QColor("white"), 2.4, core.Qt.SolidLine, core.Qt.RoundCap))
        for line in paths:
            painter.drawLine(*line)
    finally:
        painter.end()
    return gui.QIcon(pix)
