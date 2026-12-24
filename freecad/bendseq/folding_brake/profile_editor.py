"""Explicit editing of measured machine dimensions; same named catalogue."""
from dataclasses import fields
from .profile import FoldingProfile,FingerStock
from ..ui.localization import tr
from ..ui.pressbrake_theme import style_surface


def edit(parent,qt,profile,name):
    dlg=qt.QDialog(parent);dlg.setWindowTitle(tr("folding_profile_edit"))
    outer=qt.QVBoxLayout(dlg)
    notice=qt.QLabel(tr("folding_profile_notice"));notice.setWordWrap(True);outer.addWidget(notice)
    scroll=qt.QScrollArea(dlg);scroll.setWidgetResizable(True)
    body=qt.QWidget();form=qt.QFormLayout(body);scroll.setWidget(body);outer.addWidget(scroll)
    name_box=qt.QLineEdit(name);form.addRow(tr("name"),name_box)
    controls={}
    for f in fields(FoldingProfile):
        if f.name in ("visual_model","geometry_estimated"):continue
        val=getattr(profile,f.name)
        if f.name=="stock":
            box=qt.QLineEdit("; ".join(f"{r.length_mm:g}x{r.count}" for r in val))
        else:
            box=qt.QLineEdit(str(val))
        controls[f.name]=box
        form.addRow(tr("folding_field_"+f.name),box)
    buttons=qt.QDialogButtonBox(qt.QDialogButtonBox.Save|qt.QDialogButtonBox.Cancel);outer.addWidget(buttons)
    result=[]
    def accept():
        try:
            values={}
            for key,box in controls.items():
                text=box.text().strip()
                if key=="stock":
                    rows=[]
                    for item in text.replace("×","x").split(";"):
                        length,count=item.strip().lower().split("x")
                        rows.append(FingerStock(float(length.replace(",",".")),int(count)))
                    values[key]=tuple(rows)
                elif key=="capacity_material":values[key]=text
                else:values[key]=float(text.replace(",","."))
            result.append((name_box.text().strip(),FoldingProfile(**dict(values,visual_model=profile.visual_model,geometry_estimated=profile.geometry_estimated))))
            dlg.accept()
        except (ValueError,TypeError) as exc:
            qt.QMessageBox.warning(dlg,tr("invalid_configuration"),tr("folding_invalid_profile")+"\n"+str(exc))
    buttons.accepted.connect(accept);buttons.rejected.connect(dlg.reject)
    style_surface(qt,dlg,primary=buttons.button(qt.QDialogButtonBox.Save))
    dlg.resize(500,660)
    (getattr(dlg,"exec",None) or dlg.exec_)()
    return result[0] if result else None
