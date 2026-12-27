"""Translate public diagnostic codes using the existing BendSeq catalogue."""
from ..ui.localization import tr


def status(report):
    if report is None:return tr("folding_status_unchecked")
    return tr("folding_status_"+report.status.lower())


def details(report):
    if report is None:return ""
    out=[]
    for f in report.findings:
        label=tr("suggested_segment_layout_visual_only" if f.code=="PREVIEW_LAYOUT" else "folding_finding_"+f.code.lower())
        if f.phase:label+=f" · {tr('folding_phase_'+f.phase.lower())} {f.angle_deg:.1f}°"
        if f.component:label+=" · "+f.component
        if f.available_mm is not None and f.required_mm is not None:
            label+=f" · {f.available_mm:.2f} < {f.required_mm:.2f} mm"
        if f.volume_mm3:label+=f" · {f.volume_mm3:.3g} mm³"
        out.append(label)
    return "\n".join(out)
