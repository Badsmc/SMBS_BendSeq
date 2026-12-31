"""Translate diagnostic codes using the existing BendSeq catalogue."""
from ..ui.localization import tr


def status(report):
    if report is None:return tr("folding_status_unchecked")
    return tr("folding_status_"+report.status.lower())


def finding_text(f):
    if f.code == "INTERRUPTED_BEND_GEOMETRY":
        return tr("folding_finding_geometry_unverified") + " · " + tr(
            "a_hole_intersects_the_bend_zone", bend=f.component)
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


def _trial_line(trial):
    side=tr("folding_opposite" if trial.opposite else "folding_normal")
    name=trial.tool_name or tr("folding_profile_fingers")
    segments=" + ".join(f"{n:g}" for n in trial.lengths_mm)
    prefix=f"{name} · {side}"+(f" · {segments} mm" if segments else "")
    parts=[prefix, "; ".join(finding_text(f) for f in trial.findings) or status(trial)]
    samples=_sample_text(trial)
    if samples:parts.append(samples)
    if not trial.finished:parts.append(tr("folding_auto_family_incomplete"))
    return " — ".join(parts)


def details(report, *, diagnostic=False):
    if report is None:return ""
    if diagnostic and getattr(report,"trials",()):
        return tr("folding_auto_trial_examples")+"\n"+"\n".join(_trial_line(t) for t in report.trials)
    parts=[finding_text(f) for f in report.findings]
    samples=_sample_text(report) if diagnostic else ""
    if samples:parts.insert(0,samples)
    return "\n".join(parts)
