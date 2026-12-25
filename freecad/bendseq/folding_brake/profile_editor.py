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

def show_profiles(mode):
    """Native Tasks page; browsing names does not modify the active project."""
    from ..commands.workspace_windows import activate_task_dialog, embed_task_dialog
    from ..ui.pressbrake_theme import style_action
    panel, W = mode.panel, mode.qt
    key = "folding_machine_profiles"
    if getattr(panel,"_task_progress_busy",False) or getattr(mode,"busy",False):
        return
    if activate_task_dialog(panel, key):
        # Keep the existing uncommitted selection on repeated activation.
        return
    mode.pause()
    dialog = W.QDialog(panel)
    layout = W.QVBoxLayout(dialog)
    active = W.QLabel(dialog)
    active.setTextFormat(mode.core.Qt.PlainText)
    layout.addWidget(active)
    notice = W.QLabel(tr("folding_profile_notice"), dialog)
    notice.setWordWrap(True)
    layout.addWidget(notice)
    combo = W.QComboBox(dialog)
    combo.setObjectName("SMBS_FoldingProfileSelection")
    layout.addWidget(combo)
    apply_button = style_action(W.QPushButton(tr("apply"), dialog), primary=True)
    edit_button = style_action(W.QPushButton(tr("folding_profile_edit"), dialog))
    apply_button.setObjectName("SMBS_FoldingProfileApply")
    edit_button.setObjectName("SMBS_FoldingProfileEdit")
    layout.addWidget(apply_button)
    layout.addWidget(edit_button)

    def update_buttons():
        apply_button.setEnabled(combo.currentIndex() >= 0
                                and combo.currentData() != "embedded"
                                and combo.currentData() != mode.profile_box.currentData())
        edit_button.setEnabled(combo.currentData() == mode.profile_box.currentData())

    def refresh():
        try:
            mode.refresh_profile_box()
        except (ValueError, OSError) as exc:
            mode.fail(exc)
            return
        old = combo.blockSignals(True)
        try:
            combo.clear()
            for i in range(mode.profile_box.count()):
                combo.addItem(mode.profile_box.itemText(i), mode.profile_box.itemData(i))
            combo.setCurrentIndex(mode.profile_box.currentIndex())
            active.setText(tr("machine") + (mode.display_name() if hasattr(mode,"display_name") else mode.name))
        finally:
            combo.blockSignals(old)
        update_buttons()

    def live():
        return (vars(panel).get("_folding_mode") is mode and not getattr(mode, "busy", False)
                and not getattr(panel,"_task_progress_busy",False)
                and not getattr(panel,"_manual_selection_enabled",False))

    def apply():
        if not live():
            return
        index = mode.profile_box.findData(combo.currentData())
        if index < 0 or index == mode.profile_box.currentIndex():
            return
        # The existing signal owns profile validation, layout invalidation,
        # preview updates and project persistence. Do not duplicate it.
        mode.profile_box.setCurrentIndex(index)
        refresh()

    def edit_active():
        if not live():
            return
        mode.edit_profile()
        refresh()

    combo.currentIndexChanged.connect(update_buttons)
    apply_button.clicked.connect(apply)
    edit_button.clicked.connect(edit_active)
    dialog.refresh_profiles = refresh
    refresh()
    embed_task_dialog(panel, dialog, tr("machine_profiles"), key)
