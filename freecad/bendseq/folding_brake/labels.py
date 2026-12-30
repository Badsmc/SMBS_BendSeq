"""Manual-folding result presentation. Sampling and machine limits are distinct."""
from ..ui.localization import tr

_LIMITS = frozenset(("GRIP_LIMIT", "FLANGE_LIMIT", "ANGLE_LIMIT", "RADIUS_LIMIT",
                     "THICKNESS_LIMIT", "PREBEND_SIDE", "MOUNTING_LIMIT", "LAYOUT_INVALID"))
_ADVISORIES = frozenset(("VIRTUAL_TOOLING", "PREBEND_UNVERIFIED", "REFERENCE_GEOMETRY"))
_NO_SETUP = frozenset(("NO_FINGERS", "UNASSIGNED", "PREVIEW_LAYOUT"))


def _status(report):
    if report is None:
        return tr("folding_status_unchecked")
    codes = {f.code for f in report.findings}
    if report.status == "BLOCKED":
        if codes & _LIMITS:
            return tr("folding_status_limits")
        if codes & _NO_SETUP:
            return tr("folding_finding_no_fingers" if "NO_FINGERS" in codes else "folding_finding_unassigned")
    if report.status == "UNVERIFIED" and report.samples and codes <= _ADVISORIES:
        return tr("folding_status_sampled_clear") + " · " + tr("folding_status_unverified")
    return tr("folding_status_" + report.status.lower())


def status(report):
    if getattr(report, "trials", ()):
        # Never present a rejected candidate as a collision of the assigned setup.
        label = tr("folding_auto_no_layout")
        if report.status in ("TIME_LIMIT", "CANCELLED"):
            label += " · " + _status(report)
        return label
    return _status(report)


def badge_state(report, *, assigned=True):
    if report is None:
        return "idle"
    if getattr(report, "trials", ()):
        return "conditional" if report.status == "BLOCKED" else "warning"
    codes = {f.code for f in report.findings}
    if report.status == "COLLISION":
        return "collision"
    if report.status == "SAMPLED_CLEAR" and assigned:
        return "clear"
    if report.status == "BLOCKED" and codes & _LIMITS:
        return "conditional"
    if report.status == "BLOCKED" and codes & _NO_SETUP:
        return "idle"
    return "warning"


def badge(gui, core, state):
    from ..ui.operation_checks import badge as shared_badge
    if state != "warning":
        return shared_badge(gui, core, state)
    # Yellow is a non-clear warning, not a red collision or a green clearance.
    pix = gui.QPixmap(40, 40)
    pix.fill(core.Qt.transparent)
    painter = gui.QPainter(pix)
    try:
        painter.setRenderHint(gui.QPainter.Antialiasing)
        painter.scale(2, 2)
        painter.setPen(gui.QPen(gui.QColor("#a47b10"), 1.5))
        painter.setBrush(gui.QColor("#e8b82e"))
        painter.drawEllipse(2, 2, 16, 16)
        painter.setPen(gui.QPen(gui.QColor("#352900"), 2.2, core.Qt.SolidLine, core.Qt.RoundCap))
        painter.drawLine(10, 5, 10, 11)
        painter.drawPoint(10, 15)
    finally:
        painter.end()
    return gui.QIcon(pix)


def finding_text(f):
    label = tr("suggested_segment_layout_visual_only" if f.code == "PREVIEW_LAYOUT" else
               "folding_finding_" + f.code.lower())
    if f.phase:
        label += f" · {tr('folding_phase_' + f.phase.lower())} {f.angle_deg:.1f}°"
    if f.component:
        label += " · " + f.component
    if f.available_mm is not None and f.required_mm is not None:
        label += f" · {f.available_mm:.2f} < {f.required_mm:.2f} mm"
    if f.volume_mm3:
        label += f" · {f.volume_mm3:.3g} mm³"
    return label


def _sample_text(report):
    if report.samples:
        return tr("folding_samples_checked", count=report.samples)
    if report.status == "BLOCKED":
        return tr("folding_geometry_not_checked")
    return ""


def _reasons(report):
    return tuple(f for f in report.findings if f.code not in _ADVISORIES)


def _trial_line(trial, *, compact=False):
    side = tr("folding_opposite" if trial.opposite else "folding_normal")
    name = trial.tool_name or tr("folding_profile_fingers")
    segments = " + ".join(f"{n:g}" for n in trial.lengths_mm)
    prefix = f"{name} · {side}" + (f" · {segments} mm" if segments else "")
    reasons = _reasons(trial)
    parts = [prefix, "; ".join(finding_text(f) for f in reasons) or _status(trial)]
    if not compact:
        parts.extend(finding_text(f) for f in trial.findings if f.code in _ADVISORIES)
    samples = _sample_text(trial)
    if samples:
        parts.append(samples)
    if not trial.finished:
        parts.append(tr("folding_auto_family_incomplete"))
    return " — ".join(parts)


def compact(report):
    """Short, actionable result for one table row, not a generic status."""
    if report is None:
        return status(None)
    if getattr(report, "trials", ()):
        # Show both sides in the summary, regardless of inventory size. The
        # scrollable report contains every named tool's representative trial.
        rows=[]
        for side in (False,True):
            options=[t for t in report.trials if t.opposite==side]
            # A real candidate with matching segments is more informative than
            # an unrelated profile whose stock is too short.
            if options:
                rows.append(max(options,key=lambda t:(bool(t.lengths_mm),bool(_reasons(t)),t.finished)))
        return status(report) + "\n" + "\n".join(_trial_line(t, compact=True) for t in rows if t is not None)
    reasons = _reasons(report)
    extra = [finding_text(f) for f in reasons]
    if not extra and report.findings:
        extra.append(finding_text(report.findings[0]))
    samples = _sample_text(report)
    return " · ".join([status(report), *extra, *([samples] if samples else [])])


def details(report, *, all_trials=False):
    if report is None:
        return ""
    if getattr(report, "trials", ()):
        if not all_trials:
            return compact(report)
        return tr("folding_auto_trial_examples") + "\n" + "\n".join(_trial_line(t) for t in report.trials)
    parts = [finding_text(f) for f in report.findings]
    samples = _sample_text(report)
    if samples:
        parts.insert(0, samples)
    return "\n".join(parts)
