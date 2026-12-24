"""A separate modal folding workspace over the committed BendSeq operation list."""
from ..commands.machine_profile_catalog import Catalogue
from ..ui.localization import tr
from time import monotonic
from ..ui.pressbrake_theme import style_surface
from .profile import FoldingProfile,is_folding_record
from .segments import FingerLayout,candidates,validate_layout
from .kinematics import bend_length,cycle,folding_graph
from .validation import screen,auto_layout
from .geometry import Geometry
from .preview import widget,rows_for_geometry
from .program import generate,bound
from .storage import read,stage,export_file,import_file
from .profile_editor import edit
from .models.xws070 import REFERENCE_NAME,profile as xws070_profile
from .labels import status,details


def create(panel,core,gui,qt,catalogue=None):
    catalogue=catalogue or Catalogue()
    session=panel.session
    obj=panel._activated_unfold
    steps=tuple(session.controller.operation_steps)
    graph=folding_graph(session.graph)
    class FoldingDialog(qt.QDialog):
        close_callback=None
        def reject(self):
            if self.close_callback:self.close_callback()
            else:super().reject()
    dlg=FoldingDialog(panel)
    dlg.setWindowTitle(tr("folding_title"))
    dlg.resize(1000,690)
    outer=qt.QVBoxLayout(dlg)
    notice=qt.QLabel(tr("folding_warning")+"\n"+tr("folding_transfer_unchecked"))
    notice.setWordWrap(True);outer.addWidget(notice)
    bar=qt.QHBoxLayout();outer.addLayout(bar)
    profile_box=qt.QComboBox();bar.addWidget(profile_box,1)
    profile_edit=qt.QPushButton(tr("folding_profile_edit"));bar.addWidget(profile_edit)
    material=qt.QLineEdit(str(getattr(panel,"_program_meta",{}).get("material","")))
    material.setPlaceholderText(tr("program_material"));bar.addWidget(material,1)
    body=qt.QSplitter(core.Qt.Horizontal,dlg);outer.addWidget(body,1)
    sidebar=qt.QWidget();left=qt.QVBoxLayout(sidebar);left.setContentsMargins(0,0,0,0)
    table=qt.QTableWidget(len(steps),4);table.setHorizontalHeaderLabels([
        tr("bend"),tr("bend_angle"),tr("segments"),tr("status")])
    table.setSelectionBehavior(qt.QAbstractItemView.SelectRows)
    table.setSelectionMode(qt.QAbstractItemView.SingleSelection)
    table.setEditTriggers(qt.QAbstractItemView.NoEditTriggers)
    table.verticalHeader().hide();table.horizontalHeader().setSectionResizeMode(qt.QHeaderView.Stretch)
    table.horizontalHeader().setSectionResizeMode(0,qt.QHeaderView.ResizeToContents)
    table.horizontalHeader().setSectionResizeMode(1,qt.QHeaderView.ResizeToContents)
    left.addWidget(table,1)
    form=qt.QFormLayout();left.addLayout(form)
    lengths=qt.QLineEdit();lengths.setPlaceholderText("50 + 25 + 25")
    row_x=qt.QDoubleSpinBox();part_x=qt.QDoubleSpinBox()
    for box in (row_x,part_x):box.setRange(-10000,10000);box.setDecimals(2);box.setSuffix(" mm")
    side=qt.QComboBox();side.addItems([tr("folding_normal"),tr("folding_opposite")])
    form.addRow(tr("folding_fingers"),lengths)
    form.addRow(tr("folding_segment_start"),row_x)
    form.addRow(tr("folding_part_x"),part_x)
    form.addRow(tr("folding_clamped_side"),side)
    layout_btn=qt.QPushButton(tr("apply"));auto=qt.QPushButton(tr("folding_auto"))
    check=qt.QPushButton(tr("folding_check"));check_all=qt.QPushButton(tr("folding_check_all"))
    auto_all=qt.QPushButton(tr("folding_auto_all"))
    grid=qt.QGridLayout();left.addLayout(grid)
    for i,b in enumerate((layout_btn,auto,check,check_all)):grid.addWidget(b,i//2,i%2)
    grid.addWidget(auto_all,2,0,1,2)
    body.addWidget(sidebar)
    view=qt.QWidget();right=qt.QVBoxLayout(view);right.setContentsMargins(0,0,0,0)
    scene=widget(core,gui,qt);right.addWidget(scene,1)
    fit_machine=qt.QCheckBox(tr("pdf_fit_machine"));right.addWidget(fit_machine)
    def set_fit(value):
        scene.focus=not value;scene.zoom=1.;scene.update()
    fit_machine.toggled.connect(set_fit)
    phase=qt.QLabel();right.addWidget(phase)
    slider=qt.QSlider(core.Qt.Horizontal);right.addWidget(slider)
    playback=qt.QPushButton(tr("play"));right.addWidget(playback)
    detail=qt.QLabel();detail.setWordWrap(True);right.addWidget(detail)
    body.addWidget(view);body.setSizes([420,580])
    buttons=qt.QHBoxLayout();outer.addLayout(buttons)
    save=qt.QPushButton(tr("folding_save_fcstd"));load=qt.QPushButton(tr("folding_import_bcode"))
    export=qt.QPushButton(tr("folding_export_bcode"));pdf=qt.QPushButton(tr("folding_export_pdf"))
    close=qt.QPushButton(tr("close"))
    for b in (save,load,export,pdf,close):buttons.addWidget(b)
    timer=core.QTimer(dlg);timer.setInterval(160)
    profile=FoldingProfile();name="Folding example (unmeasured)"
    profiles={};layouts={};reports={};current_geom=None;poses=();busy=False;dirty=False

    def warn(exc):
        qt.QMessageBox.warning(dlg,tr("folding_title"),str(exc))
    def index():
        return max(0,table.currentRow())
    def require_current():
        if (panel.session is not session or getattr(panel,"_activated_unfold",None) is not obj or
                tuple(session.controller.operation_steps)!=steps or obj.Document is None):
            raise ValueError(tr("folding_program_changed"))
    def refresh_profile_box():
        profile_box.blockSignals(True)
        profile_box.clear()
        profile_box.addItem(tr("folding_example"),None)
        profile_box.addItem(tr("folding_xws070_reference"),1)
        profiles.clear()
        profiles.update({k:v for k,v in catalogue.read().items() if is_folding_record(v)})
        for key in sorted(profiles,key=str.casefold):profile_box.addItem(key,key)
        if name in profiles and FoldingProfile.from_record(profiles[name])==profile:
            profile_box.setCurrentIndex(profile_box.findData(name))
        elif name==REFERENCE_NAME and profile==xws070_profile():
            profile_box.setCurrentIndex(1)
        elif name!="Folding example (unmeasured)":
            profile_box.addItem(name+" · "+tr("folding_embedded_profile"),"embedded")
            profile_box.setCurrentIndex(profile_box.count()-1)
        profile_box.blockSignals(False)
    def refresh_table():
        for i,op in enumerate(steps):
            selected=layouts.get(op.operation_id)
            cells=(op.operation_id,f"{op.target_angle_deg:+.2f}°",
                   " + ".join(f"{n:g}" for n in selected.lengths_mm) if selected else "—",
                   status(reports.get(op.operation_id)))
            for col,value in enumerate(cells):
                cell=qt.QTableWidgetItem(value)
                if col==3:cell.setToolTip(details(reports.get(op.operation_id)))
                table.setItem(i,col,cell)
    def refresh_status():
        op=steps[index()]
        detail.setText(status(reports.get(op.operation_id))+"\n"+details(reports.get(op.operation_id)))
    def show_pose():
        if current_geom is None or not poses:return
        pose=poses[min(slider.value(),len(poses)-1)]
        phase.setText(tr("folding_phase_"+pose.phase.lower())+f" · {pose.angle_deg:+.1f}° · α {pose.leaf_angle_deg:.1f}°")
        try:
            scene.set_rows(rows_for_geometry(current_geom,pose))
        except (ValueError,RuntimeError,AttributeError,TypeError):
            scene.set_rows(());phase.setText(tr("folding_finding_geometry_unverified"))
            timer.stop()
    def select():
        nonlocal current_geom,poses
        timer.stop();current_geom=None;poses=()
        i=index();op=steps[i]
        chosen=layouts.get(op.operation_id)
        preview=chosen
        if preview is None:
            try:preview=next(candidates(profile,bend_length(session,op.bend_id)),None)
            except ValueError:preview=None
        if preview:
            lengths.setText(" + ".join(f"{n:g}" for n in preview.lengths_mm))
            row_x.setValue(preview.start_x_mm);part_x.setValue(preview.part_x_mm)
            side.setCurrentIndex(int(preview.opposite))
        else:
            lengths.clear();row_x.setValue(0);part_x.setValue(0)
        if preview is not None:
            try:
                current_geom=Geometry(session,steps,i,profile,preview,graph,layouts)
                poses=cycle(current_geom.start,current_geom.target,profile.clamp_opening_mm)
            except (ValueError,RuntimeError,TypeError):current_geom=None
        slider.blockSignals(True);slider.setRange(0,max(0,len(poses)-1));slider.setValue(0);slider.blockSignals(False)
        scene.set_rows(())
        phase.setText(tr("folding_finding_no_fingers"))
        refresh_status();show_pose()
    def changed():
        nonlocal dirty
        reports.clear();dirty=True;refresh_table();refresh_status()
    def profile_changed():
        nonlocal profile,name
        key=profile_box.currentData()
        if key=="embedded":return
        if key is None:profile=FoldingProfile();name="Folding example (unmeasured)"
        elif key==1:
            profile=xws070_profile();name=REFERENCE_NAME;fit_machine.setChecked(True)
        else:profile=FoldingProfile.from_record(profiles[key]);name=key
        layouts.clear();changed();select()
    def edit_selected():
        nonlocal profile,name
        result=edit(dlg,qt,profile,"" if name=="Folding example (unmeasured)" else name)
        if not result:return
        key,new=result
        try:
            found=next((k for k in catalogue.read() if k.casefold()==key.casefold()),None)
            if found:
                if not is_folding_record(catalogue.read()[found]):
                    raise ValueError(tr("machine_profile_exists"))
                if qt.QMessageBox.question(dlg,tr("machine_profiles"),tr("machine_profile_exists"),
                    qt.QMessageBox.Yes|qt.QMessageBox.No,qt.QMessageBox.No)!=qt.QMessageBox.Yes:return
            catalogue.save(key,new.record(),overwrite=bool(found))
            profile,name=new,key;layouts.clear();changed();refresh_profile_box();select()
        except (ValueError,OSError) as exc:warn(exc)
    def apply():
        nonlocal dirty
        try:
            require_current();i=index();op=steps[i]
            ls=tuple(float(s.strip().replace(",",".")) for s in lengths.text().split("+") if s.strip())
            layout=FingerLayout(ls,row_x.value(),part_x.value(),bool(side.currentIndex()))
            layouts[op.operation_id]=validate_layout(profile,layout,bend_length(session,op.bend_id))
            for following in steps[i:]:reports.pop(following.operation_id,None)
            dirty=True;refresh_table();select()
        except (ValueError,TypeError) as exc:warn(exc)
    def run(mode):
        nonlocal busy,dirty
        if busy:return
        try:require_current()
        except ValueError as exc:warn(exc);return
        timer.stop();busy=True
        elements=(profile_box,profile_edit,material,table,lengths,row_x,part_x,side,
                  layout_btn,auto,auto_all,check,check_all,save,load,export,pdf,close,playback,slider)
        for e in elements:e.setEnabled(False)
        progress=qt.QProgressDialog(tr("folding_check"),tr("cancel"),0,100,dlg)
        progress.setWindowModality(core.Qt.WindowModal);progress.setMinimumDuration(0);progress.setAutoClose(False)
        progress.show()
        def update(n,total):
            progress.setValue(min(99,round(n*99/max(1,total))))
            qt.QApplication.processEvents()
        try:
            from ..ui.mesh_preferences import mesh_defaults
            seconds,_=mesh_defaults()
            end=monotonic()+seconds
            selected=range(len(steps)) if mode in ("all","auto_all") else (index(),)
            for i in selected:
                if progress.wasCanceled() or monotonic()>=end:
                    from .validation import Report
                    reports[steps[i].operation_id]=Report("CANCELLED" if progress.wasCanceled() else "TIME_LIMIT")
                    break
                op=steps[i];progress.setLabelText(tr("folding_check")+" · "+op.operation_id);progress.setValue(0)
                if mode in ("auto","auto_all"):
                    layout,report=auto_layout(session,steps,i,profile,material.text(),
                                             seconds=max(.01,end-monotonic()),cancelled=progress.wasCanceled,progress=update,prior_layouts=layouts)
                    if layout is not None:
                        if layout!=layouts.get(op.operation_id):
                            for following in steps[i:]:reports.pop(following.operation_id,None)
                        layouts[op.operation_id]=layout;dirty=True
                    elif op.operation_id in layouts:
                        # Keep a prior valid manual assignment on failure.
                        # Failed search evidence belongs to a trial, not it.
                        reports.pop(op.operation_id,None)
                        if mode=="auto":warn(status(report)+"\n"+details(report))
                        continue
                elif op.operation_id in layouts:
                    report=screen(session,steps,i,profile,layouts[op.operation_id],material.text(),
                                  deadline=end,cancelled=progress.wasCanceled,progress=update,prior_layouts=layouts)
                else:
                    from .validation import Report,Finding
                    report=Report("BLOCKED",(Finding("NO_FINGERS"),))
                reports[op.operation_id]=report
                refresh_table()
        except (RuntimeError,ValueError,TypeError) as exc:warn(exc)
        finally:
            busy=False;progress.close()
            for e in elements:e.setEnabled(True)
            refresh_table();select()
    def save_current():
        nonlocal dirty
        try:
            require_current()
            program=generate(session,name,profile,layouts,material.text())
            stage(obj,session,program)
            # Native File -> Save persists both machine programs; do not
            # silently save other pending CAD edits.
            dirty=False;qt.QMessageBox.information(dlg,tr("folding_title"),tr("folding_saved"))
        except (RuntimeError,ValueError,OSError,AttributeError) as exc:warn(exc)
    def restore(program):
        nonlocal profile,name,dirty
        p,ls=bound(session,program)
        profile,name=p,program.machine;layouts.clear();layouts.update(ls);reports.clear()
        material.blockSignals(True);material.setText(program.material);material.blockSignals(False)
        dirty=False;refresh_profile_box();refresh_table()
        if profile.visual_model=="xws070":fit_machine.setChecked(True)
        select()
    def load_file():
        path,_=qt.QFileDialog.getOpenFileName(dlg,tr("folding_import_bcode"),"", "B-Code (*.bcode *.json);;All files (*)")
        if not path:return
        try:
            require_current();restore(import_file(path,session));nonlocal_dirty()
        except (RuntimeError,ValueError,OSError) as exc:warn(exc)
    def nonlocal_dirty():
        nonlocal dirty
        dirty=True
    def export_bcode():
        path,_=qt.QFileDialog.getSaveFileName(dlg,tr("folding_export_bcode"),"folding.bcode","B-Code (*.bcode)")
        if not path:return
        try:require_current();export_file(path,generate(session,name,profile,layouts,material.text()))
        except (RuntimeError,ValueError,OSError) as exc:warn(exc)
    def export_pdf():
        path,_=qt.QFileDialog.getSaveFileName(dlg,tr("folding_export_pdf"),"folding.pdf","PDF (*.pdf)")
        if not path:return
        try:
            require_current()
            from ..ui.pdf_export_task import pdf_options
            from ..ui.native_preferences import NativePreferences
            from .report import export as write_pdf
            write_pdf(path,session,steps,profile,name,material.text(),layouts,reports,pdf_options(NativePreferences(core)),core,gui)
        except (RuntimeError,ValueError,OSError,TypeError,AttributeError) as exc:warn(exc)
    def tick():
        if slider.value()>=slider.maximum():timer.stop()
        else:slider.setValue(slider.value()+1)
    def play():
        if timer.isActive():timer.stop()
        elif poses:
            if slider.value()>=slider.maximum():slider.setValue(0)
            timer.start()
    def close_check():
        timer.stop()
        if busy:return
        if dirty and qt.QMessageBox.question(dlg,tr("folding_title"),tr("folding_discard"),
              qt.QMessageBox.Yes|qt.QMessageBox.No,qt.QMessageBox.No)!=qt.QMessageBox.Yes:return
        dlg.accept()
    # Modal dialog is bound to the committed part. Protect window-manager close
    # while a sampled check is running; no background geometry mutates FreeCAD.
    class Guard(core.QObject):
        def eventFilter(self,target,event):
            if event.type()==core.QEvent.Close and (busy or dirty):
                event.ignore()
                close_check()
                return True
            return False
    guard=Guard(dlg);dlg.installEventFilter(guard);dlg.close_callback=close_check
    profile_box.currentIndexChanged.connect(profile_changed)
    profile_edit.clicked.connect(edit_selected);material.textChanged.connect(changed)
    table.currentCellChanged.connect(lambda *_:select())
    layout_btn.clicked.connect(apply);auto.clicked.connect(lambda:run("auto"))
    check.clicked.connect(lambda:run("one"));check_all.clicked.connect(lambda:run("all"));auto_all.clicked.connect(lambda:run("auto_all"))
    slider.valueChanged.connect(show_pose);playback.clicked.connect(play);timer.timeout.connect(tick)
    save.clicked.connect(save_current);load.clicked.connect(load_file);export.clicked.connect(export_bcode)
    pdf.clicked.connect(export_pdf);close.clicked.connect(close_check);dlg.finished.connect(lambda *_:timer.stop())
    refresh_profile_box();refresh_table();table.selectRow(0)
    try:
        try:stored=read(obj,session)
        except ValueError:
            stored=read(obj,session,allow_rebase=True)
            if stored is not None:
                restore(stored);nonlocal_dirty()
                qt.QMessageBox.information(dlg,tr("folding_title"),tr("folding_rebased"))
                stored=None
        if stored is not None:restore(stored)
    except (ValueError,RuntimeError,OSError) as exc:warn(str(exc)+"\n"+tr("folding_preserved"))
    select()
    style_surface(qt,dlg,primary=auto)
    return dlg
