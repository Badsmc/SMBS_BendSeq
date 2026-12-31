"""Detached folding profile editor, using the CNC profile dialog pattern."""
from dataclasses import fields
from .profile import FoldingProfile,FingerStock
from ..ui.localization import tr
from ..ui.pressbrake_theme import style_surface, style_form, style_tabs
from ..ui.preference_layout import row


def edit_record(parent, qt, record):
    """Edit a detached snapshot. Only the common catalogue manager can save."""
    profile=FoldingProfile.from_record(record)
    dlg=qt.QDialog(parent)
    dlg.setObjectName("SMBS_MachineProfileEditor")
    dlg.setWindowTitle(tr("machine_profile_edit"))
    outer=qt.QVBoxLayout(dlg)
    notice=qt.QLabel(tr("folding_dimensions_notice"));notice.setWordWrap(True);outer.addWidget(notice)
    tabs=qt.QTabWidget(dlg);style_tabs(tabs);outer.addWidget(tabs)
    controls={}
    groups=(
        ("palette_frame",("width_mm","bed_depth_mm","bed_height_mm","frame_width_mm","frame_height_mm")),
        ("clamps",("beam_depth_mm","beam_height_mm","clamp_opening_mm","finger_depth_mm",
                   "finger_height_mm","finger_top_setback_mm","min_grip_mm")),
        ("palette_leaf",("leaf_depth_mm","leaf_height_mm","leaf_gap_mm","pivot_y_mm","pivot_z_mm",
                         "max_angle_deg","max_thickness_mm")),
        ("tooling_ab652d22",("stock","nose_radius_mm","min_flange_mm","end_overhang_mm")),
    )
    editable=("stock","nose_radius_mm","min_grip_mm","min_flange_mm","end_overhang_mm",
              "pivot_y_mm","pivot_z_mm","clamp_opening_mm","max_angle_deg","max_thickness_mm")
    for title,keys in groups:
        page=qt.QWidget(tabs)
        form=style_form(qt,qt.QFormLayout(page))
        for key in keys:
            value=getattr(profile,key)
            box=qt.QLineEdit("; ".join(f"{r.length_mm!r}x{r.count}" for r in value)
                             if key=="stock" else str(value))
            box.setObjectName("SMBS_FoldingProfile_"+key)
            if profile.visual_model=="native_reference" and key not in editable:
                box.setReadOnly(True)
            if key in ("min_grip_mm","min_flange_mm"):
                box.setToolTip(tr("folding_limit_straight_hint"))
            controls[key]=box
            row(qt,form,"folding_field_"+key,box)
        tabs.addTab(page,tr(title))
    expected={f.name for f in fields(FoldingProfile)}-{"visual_model","geometry_estimated"}
    assert set(controls)==expected
    buttons=qt.QDialogButtonBox(qt.QDialogButtonBox.Save|qt.QDialogButtonBox.Cancel)
    outer.addWidget(buttons)
    result=[]
    def accept():
        try:
            values={}
            for key,box in controls.items():
                text=box.text().strip()
                if key=="stock":
                    stock=[]
                    for item in text.replace("×","x").split(";"):
                        length,count=item.strip().lower().split("x")
                        stock.append(FingerStock(float(length.replace(",",".")),int(count)))
                    values[key]=tuple(stock)
                else:
                    values[key]=float(text.replace(",","."))
            candidate=FoldingProfile(**dict(values,visual_model=profile.visual_model,
                                             geometry_estimated=profile.geometry_estimated))
            # Validate reference geometry constraints as well as ranges.
            candidate=FoldingProfile.from_record(candidate.record())
            result.append(candidate.record())
            dlg.accept()
        except (ValueError,TypeError) as exc:
            qt.QMessageBox.warning(dlg,tr("invalid_configuration"),tr("folding_invalid_profile")+"\n"+str(exc))
    buttons.accepted.connect(accept);buttons.rejected.connect(dlg.reject)
    style_surface(qt,dlg,primary=buttons.button(qt.QDialogButtonBox.Save))
    dlg.resize(560,480)
    try:
        (getattr(dlg,"exec",None) or dlg.exec_)()
    finally:
        dlg.deleteLater()
    return result[0] if result else None
