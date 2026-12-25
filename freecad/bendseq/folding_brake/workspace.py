"""Machine-mode adapter for the existing BendSeq workspace.

The common committed sequence, native Tasks, Coin3D viewer, playback buttons
and timer remain owned by the original panel. Only folding kinematics and
finger setup are machine-specific; no modal simulation or second timer.
"""
from dataclasses import replace
from bisect import bisect_right
from time import monotonic

from ..ui.localization import tr
from ..icon_theme import set_action_icon
from ..ui.pressbrake_theme import section_card, style_action, style_tabs
from ..core.kinematics2d.fold_sequence import PlaybackStatus
from ..core.kinematics2d.preview_mesh_3d import build_sheet_preview_faces, IDENTITY_PLACEMENT
from ..core.kinematics2d.workpiece_pose_2d import WorkpiecePose2D
from ..commands.coin_preview import _preview_segments
from ..commands.machine_profile_catalog import Catalogue
from .profile import FoldingProfile,is_folding_record
from .models.xws070 import REFERENCE_NAME,profile as reference_profile,neutral_reference_name
from .kinematics import Pose,cycle,bend_length
from .geometry import Geometry
from .segments import FingerLayout,candidates,validate_layout
from .tool_library import ToolLibrary
from .validation import Report,Finding,screen,auto_layout
from .program import generate,bound
from .storage import read,stage,import_file,export_file
from .labels import status,details
from .coin_scene import FoldingScene
from .diagnostics import enabled, emit, pose_data, layout_data, report_data, operation_data


def timed_cycle(poses,rate):
    """Time the original sampled cycle and interpolate only display poses."""
    stamps=[0.]
    for a,b in zip(poses,poses[1:]):
        seconds=max(abs(b.leaf_angle_deg-a.leaf_angle_deg)/max(1.,rate),
                    abs(b.clamp_lift_mm-a.clamp_lift_mm)/60.,.015)
        stamps.append(stamps[-1]+seconds)
    return tuple(stamps)


def interpolated_pose(poses,stamps,t):
    index=max(0,min(len(poses)-1,bisect_right(stamps,t)-1))
    a=poses[index]
    if index==len(poses)-1:return a
    b=poses[index+1];f=(t-stamps[index])/(stamps[index+1]-stamps[index])
    return Pose(b.phase,*(getattr(a,k)+(getattr(b,k)-getattr(a,k))*f
                           for k in ("angle_deg","leaf_angle_deg","clamp_lift_mm")))


class FoldingWorkspace:
    def __init__(self,panel,core,gui,qt,catalogue=None,tool_library=None):
        self.panel=panel;self.core=core;self.gui=gui;self.qt=qt
        self.session=panel.session;self.obj=panel._activated_unfold
        self.catalogue=catalogue or Catalogue()
        self.tool_library=tool_library or ToolLibrary()
        self.tool_options=[]
        self._library_stamp=object();self._library_rows=[]
        self.profile=reference_profile();self.name=REFERENCE_NAME
        self.layouts={};self.reports={};self.rejected={};self.checked_layouts={}
        self._field_original=None;self._field_snapshot=None;self._precision_fields=None;self.current_check_buttons={}
        self.steps=tuple(self.session.controller.operation_steps)
        self.index=0;self.pose=None;self.geometry=None;self.poses=();self.stamps=()
        self.elapsed=0.;self.last_tick=None;self.state=PlaybackStatus.IDLE
        self.scene=FoldingScene(panel._preview_3d)
        self.face_key=None;self.faces=();self.dirty=False;self.busy=False
        self.hit_index=-1;self.reviewing=False;self.review_bounds=()
        self._debug_frame_key=None;self._debug_frame_time=0.
        self.material_value=str(getattr(panel,"_program_meta",{}).get("material",""))
        self.card=None
        self.protected_snapshot=False
        try:
            stored=read(self.obj,self.session)
        except ValueError:
            try:stored=read(self.obj,self.session,allow_rebase=True)
            except ValueError:
                stored=None
                self.protected_snapshot=True
                panel.status.setText(tr("folding_preserved"))
        if stored is not None:self.restore(stored)
        self.build_controls()

    def display_name(self):
        return tr("folding_xws070_reference") if self.name==REFERENCE_NAME else str(self.name)

    def diagnostic(self,event,**fields):
        if not enabled():return
        try:
            op=operation_data(self.steps,self.index) if self.steps else {}
            emit(event,part=self.session.part_label,profile_name=self.name,operation=op,**fields)
        except Exception:
            pass

    def build_controls(self):
        W=self.qt;C=self.core;p=self.panel
        self.card,body=section_card(C,W,tr("folding_title"))
        self.card.setObjectName("SMBS_FoldingTooling")
        # Keep the profile selector as the common model binding, but the
        # machine-profile command now has its own Tasks page. This tool card
        # displays only the selected machine and editable finger layout.
        self.profile_box=W.QComboBox(self.card)
        self.profile_box.hide()
        self.profile_box.addItem(tr("folding_xws070_reference"),1)
        self.profile_box.addItem(tr("folding_example"),0)
        self.profiles={k:v for k,v in self.catalogue.read().items() if is_folding_record(v)}
        for name in sorted(self.profiles,key=str.casefold):
            saved=FoldingProfile.from_record(self.profiles[name])
            label=neutral_reference_name(name,saved)
            if label==REFERENCE_NAME:
                if saved==reference_profile():continue
                label=tr("folding_xws070_reference")+" · "+tr("folding_embedded_profile")
            self.profile_box.addItem(label,name)
        self.profile_name_label=W.QLabel(self.display_name())
        self.profile_name_label.setWordWrap(True)
        body.addWidget(self.profile_name_label)
        self.material=W.QLineEdit(self.material_value);self.material.setPlaceholderText(tr("program_material"))
        body.addWidget(self.material)
        self.operation=W.QLabel()
        body.addWidget(self.operation)
        self.bend_tabs=W.QTabWidget(self.card)
        self.bend_tabs.setObjectName("SMBS_FoldingBendParameters")
        style_tabs(self.bend_tabs)
        parameters=W.QWidget(self.bend_tabs);form=W.QFormLayout(parameters)
        self.row_x=W.QDoubleSpinBox();self.part_x=W.QDoubleSpinBox()
        for box in (self.row_x,self.part_x):box.setRange(-10000,10000);box.setDecimals(4);box.setSuffix(" mm")
        self.side=W.QComboBox();self.side.addItems([tr("folding_normal"),tr("folding_opposite")])
        for key,w in (("folding_segment_start",self.row_x),("folding_part_x",self.part_x),
                      ("folding_clamped_side",self.side)):
            form.addRow(tr(key),w)
        tools=W.QWidget(self.bend_tabs);tool_layout=W.QVBoxLayout(tools)
        tool_form=W.QFormLayout()
        self.tool_box=W.QComboBox(tools);self.tool_box.setObjectName("SMBS_FoldingPunchForBend")
        self.tool_box.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.tool_box.setMinimumContentsLength(12)
        self.stock_label=W.QLabel();self.stock_label.setWordWrap(True)
        self.lengths=W.QLineEdit();self.lengths.setPlaceholderText("50 + 25 + 25")
        tool_form.addRow(tr("punch"),self.tool_box)
        tool_form.addRow(tr("segment_inventory"),self.stock_label)
        tool_form.addRow(tr("segments"),self.lengths)
        tool_layout.addLayout(tool_form)
        self.library_button=style_action(W.QPushButton(tr("folding_tool_library")),compact=True)
        self.library_button.clicked.connect(self.open_library);tool_layout.addWidget(self.library_button)
        self.bend_tabs.addTab(parameters,tr("folding_bend_parameters"))
        self.bend_tabs.addTab(tools,tr("tooling_ab652d22"))
        self.bend_tabs.setCurrentIndex(1)
        body.addWidget(self.bend_tabs)
        self.tool_box.currentIndexChanged.connect(self.tool_changed)
        set_action_icon(self.library_button,"btn_tooling_library.svg",compact=True)
        for key,fn,icon in (("apply",self.apply,"btn_apply.svg"),
                            ("folding_auto",lambda:self.check(True,False),"btn_tool_layout.svg"),
                            ("folding_check",lambda:self.check(False,False),"btn_mesh.svg")):
            button=style_action(W.QPushButton(tr(key)),compact=True)
            set_action_icon(button,icon,compact=True)
            button.clicked.connect(fn)
            body.addWidget(button)
            if key!="apply":self.current_check_buttons[key]=button
        program=style_action(W.QPushButton(tr("bend_program")),compact=True)
        set_action_icon(program,"btn_program.svg",compact=True)
        menu=W.QMenu(program)
        for key,fn in (("folding_save_fcstd",self.save),("folding_import_bcode",self.load),
                       ("folding_export_bcode",self.export_bcode)):
            menu.addAction(tr(key)).triggered.connect(lambda checked=False,call=fn:call())
        program.setMenu(menu)
        body.addWidget(program)
        warning=W.QLabel(tr("folding_warning")+"\n"+tr("folding_transfer_unchecked"))
        warning.setWordWrap(True);body.addWidget(warning)
        self.refresh_profile_box()
        self.profile_box.currentIndexChanged.connect(self.profile_changed)
        self.material.textChanged.connect(self.material_changed)
        self.material.editingFinished.connect(lambda:self.save(quiet=True))
        p._page_tooling.layout().addWidget(self.card)
        p._install_automatic_debug_ui_signals(W,root=self.card)
        self.press_widgets=[p._page_tooling.layout().itemAt(i).widget()
                            for i in range(p._page_tooling.layout().count()-1)]
        for w in self.press_widgets:
            if w is not None:w.hide()

    def refresh_profile_box(self):
        box=self.profile_box;old=box.blockSignals(True)
        box.clear();box.addItem(tr("folding_xws070_reference"),1);box.addItem(tr("folding_example"),0)
        self.profiles={k:v for k,v in self.catalogue.read().items() if is_folding_record(v)}
        for name in sorted(self.profiles,key=str.casefold):
            saved=FoldingProfile.from_record(self.profiles[name])
            label=neutral_reference_name(name,saved)
            if label==REFERENCE_NAME:
                if saved==reference_profile():continue
                label=tr("folding_xws070_reference")+" · "+tr("folding_embedded_profile")
            box.addItem(label,name)
        key=(1 if self.name==REFERENCE_NAME and self.profile==reference_profile() else
             0 if self.name=="Folding example (unmeasured)" and self.profile==FoldingProfile() else self.name)
        i=box.findData(key)
        if i<0:
            i=next((box.findData(name) for name,record in self.profiles.items()
                    if FoldingProfile.from_record(record)==self.profile and
                       neutral_reference_name(name,self.profile)==self.name and box.findData(name)>=0),-1)
        if i<0:box.addItem(self.display_name()+" · "+tr("folding_embedded_profile"),"embedded");i=box.count()-1
        box.setCurrentIndex(i);box.blockSignals(old)
        self.profile_name_label.setText(self.display_name())

    def start(self):
        p=self.panel
        p._preview_3d.clear_preview()
        p._folding_mode=self
        p._machine_mode="folding"
        if enabled():self.diagnostic("MODE_ENTER",profile=self.profile.record(),material=self.material_value,
                                    operations=[operation_data(self.steps,i) for i in range(len(self.steps))],
                                    layouts={k:layout_data(v) for k,v in self.layouts.items()})
        p.press_cycle=None
        p._task_page_titles[p._page_simulation]=tr("simulation")+" · "+tr("folding_title")
        p._task_page_titles[p._page_tooling]=tr("tooling_ab652d22")+" · "+tr("folding_title")
        p._manual_preview_notice.setText(tr("folding_warning"));p._manual_preview_notice.show()
        header=p.operations.headerItem()
        self.original_headers={i:(header.text(i),header.toolTip(i)) for i in (2,10)}
        header.setToolTip(2,tr("folding_clamped_side")+" · "+tr("folding_opposite"))
        p.operations._folding_columns=True;p.operations._fit_columns()
        p.operations.headerItem().setText(10,tr("punch"))
        p.operations.headerItem().setToolTip(10,tr("punch")+" / "+tr("segments"))
        p._invalidate_mesh_evidence()
        p._set_task_result("Mesh","idle",tr("not_checked"))
        p.status.setText(tr("folding_title")+" · "+tr("not_checked"))
        self.select(min(p.session.active_bend_index,len(self.steps)-1),render=False)
        self.show_simulation()

    def show_simulation(self):
        from ..commands.workspace_windows import show_workspace_controls
        p=self.panel
        editor=getattr(p,"_program_window",None)
        if editor is not None and editor.isVisible():editor.close()
        show_workspace_controls(p,tab=1);p._open_coin_preview()

    def show_tooling(self,*,tooling=False):
        from ..commands.workspace_windows import show_workspace_controls
        self.pause();show_workspace_controls(self.panel,tab=0)
        if tooling:self.bend_tabs.setCurrentIndex(1)

    def fail(self,exc):
        self.panel.status.setText("⚠ "+str(exc))
        if enabled():
            from traceback import format_exc
            self.diagnostic("ERROR",error=str(exc),traceback=format_exc())

    def restore(self,program):
        self.profile,self.layouts=bound(self.session,program)
        self.name=neutral_reference_name(program.machine,self.profile);self.material_value=program.material
        self.reports.clear();self.rejected.clear();self.checked_layouts.clear();self.dirty=False
        if enabled():self.diagnostic("PROGRAM_RESTORED",layouts={k:layout_data(v) for k,v in self.layouts.items()})

    def sync_steps(self):
        now=tuple(self.session.controller.operation_steps)
        if now==self.steps:return
        # While an order draft is edited, never persist or preview a partial
        # sequence. Rebase assignments only once it is committed.
        if self.panel._manual_selection_enabled:return
        prior={s.operation_id:s for s in self.steps}
        self.layouts={op.operation_id:self.layouts[op.operation_id] for op in now
                      if prior.get(op.operation_id)==op and op.operation_id in self.layouts}
        self.steps=now;self.index=min(self.index,max(0,len(now)-1))
        if enabled():self.diagnostic("SEQUENCE_CHANGED",operations=[operation_data(now,i) for i in range(len(now))])
        self.reports.clear();self.rejected.clear();self.checked_layouts.clear();self.geometry=None;self.dirty=True;self.reviewing=False
        self.panel._set_task_result("Mesh","idle",tr("not_checked"))

    def layout_for(self,index):
        op=self.steps[index]
        # An explicitly checked hypothetical pose stays tied to its exact
        # segment/side/X coordinates, but never becomes a committed layout.
        return self.checked_layouts.get(op.operation_id) or self.layouts.get(op.operation_id) or next(candidates(
            self.profile,bend_length(self.session,op.bend_id)),None)

    def layout(self):
        return self.layout_for(self.index)

    def effective_layouts(self):
        return {**self.layouts,**self.checked_layouts}

    def tool_name(self,tool):
        return tool.name if tool is not None else tr("folding_profile_fingers")

    def selected_tool(self):
        index=self.tool_box.currentIndex()
        return self.tool_options[index] if 0<=index<len(self.tool_options) else None

    def refresh_tool_choices(self,selected):
        box=self.tool_box;old=box.blockSignals(True)
        try:
            try:
                try:
                    stat=self.tool_library.path.stat();stamp=(stat.st_mtime_ns,stat.st_size)
                except FileNotFoundError:stamp=None
                if stamp!=self._library_stamp:
                    self._library_rows=sorted(self.tool_library.read().values(),key=lambda tool:(tool.name.casefold(),tool.id))
                    self._library_stamp=stamp
                rows=self._library_rows
            except (ValueError,OSError) as exc:
                rows=[];self._library_stamp=object();self.fail(exc)
            self.tool_options=[None,*rows]
            box.clear();box.addItem(self.tool_name(None))
            for tool in rows:box.addItem(tool.name)
            if selected is not None and selected not in self.tool_options:
                self.tool_options.append(selected)
                box.addItem(selected.name+" - "+tr("folding_embedded_profile"))
            box.setCurrentIndex(self.tool_options.index(selected))
        finally:box.blockSignals(old)
        self.show_stock()

    def show_stock(self):
        tool=self.selected_tool()
        stock=tool.stock if tool is not None else self.profile.stock
        self.stock_label.setText("; ".join(f"{a.length_mm:g} mm x {a.count}" for a in stock))

    def tool_changed(self,*_):
        if not self.steps or self.busy:return
        self.show_stock()
        # Selecting a library item edits only the active bend's draft.
        # No other operation is assigned or changed until explicit Apply.
        try:
            tool=self.selected_tool()
            length=bend_length(self.session,self.steps[self.index].bend_id)
            layout=next(candidates(self.profile,length,bool(self.side.currentIndex()),tool=tool),None)
            self.lengths.setText(" + ".join(f"{n:g}" for n in layout.lengths_mm) if layout else "")
            if layout:
                self.row_x.setValue(layout.start_x_mm);self.part_x.setValue(layout.part_x_mm)
                # Preserve the non-rounded geometry parameters from the candidate.
                self._field_original=layout
                self._precision_fields=self.field_snapshot()
                # _field_snapshot refers to the original displayed layout.
                # The candidate is a draft, not an assignment.
            else:
                self._field_original=None;self._precision_fields=None
                self.panel.status.setText(tr("folding_finding_no_fingers"))
        except (ValueError,TypeError) as exc:
            self.lengths.clear();self._field_original=None;self._precision_fields=None;self.fail(exc)

    def open_library(self,*_):
        if self.busy or self.panel.playing or self.panel._manual_selection_enabled:return
        from .tool_library_task import manage_library
        previous=self.selected_tool()
        try:
            selected=manage_library(self.panel,self.qt,self.tool_library,previous.id if previous else None)
            self._library_stamp=object()
            self.refresh_tool_choices(previous if selected is None else selected)
            if selected is not None and selected!=previous:self.tool_changed()
            self.bend_tabs.setCurrentIndex(1)
        except (ValueError,OSError,RuntimeError) as exc:self.fail(exc)

    def field_snapshot(self):
        return (self.lengths.text(),self.row_x.value(),self.part_x.value(),bool(self.side.currentIndex()),self.selected_tool())

    def field_layout(self):
        fields=self.field_snapshot()
        if self._field_original is not None and fields==self._precision_fields:
            # Do not lose measured precision just by displaying rounded values.
            return self._field_original
        lengths,x,part,opposite,tool=fields
        original=self._field_original
        precision=self._precision_fields
        if original is not None and precision is not None and original.tool==tool:
            if lengths==precision[0]:values=original.lengths_mm
            else:values=tuple(float(v.strip().replace(",",".")) for v in lengths.split("+"))
            if x==precision[1]:x=original.start_x_mm
            if part==precision[2]:part=original.part_x_mm
        else:values=tuple(float(v.strip().replace(",",".")) for v in lengths.split("+"))
        # Imported CAD retains the exact measured X length. A manually
        # entered value rounded to the visible precision identifies only
        # an unambiguous existing stock member, never a new virtual length.
        stock=tool.stock if tool is not None else self.profile.stock
        def resolve(value):
            match=[item.length_mm for item in stock if abs(value-item.length_mm)<=0.00005]
            return match[0] if len(match)==1 else value
        return FingerLayout(tuple(map(resolve,values)),x,part,opposite,tool)

    def prepare(self):
        self.sync_steps()
        if not self.steps:return
        chosen=self.layout()
        if chosen is None:
            # Show unassigned sheet and machine without inventing inventory.
            chosen=FingerLayout((),0.,0.)
        self.geometry=Geometry(self.session,self.steps,self.index,self.profile,chosen,prior_layouts=self.effective_layouts())
        self.poses=cycle(self.geometry.start,self.geometry.target,self.profile.clamp_opening_mm)
        rate=float(getattr(self.panel.cycle_config,"bend_rate_deg_s",30.))
        self.stamps=timed_cycle(self.poses,rate)
        self.elapsed=0.;self.pose=self.poses[0];self.face_key=None;self.reviewing=False
        if enabled():self.diagnostic("CYCLE_PREPARED",layout=layout_data(chosen),
                                    assigned=self.layouts.get(self.steps[self.index].operation_id)==chosen,
                                    thickness_mm=self.geometry.thickness,planned_samples=len(self.poses),
                                    duration_s=self.stamps[-1],start_deg=self.geometry.start,target_deg=self.geometry.target)

    def select(self,index,*,render=True):
        self.pause(render=False);self.sync_steps()
        if not self.steps:return
        self.index=max(0,min(index,len(self.steps)-1))
        self.session.controller.seek_staged_operation_start(self.index)
        self.session.active_bend_index=self.index
        self.state=PlaybackStatus.IDLE
        self.prepare();self.refresh_fields();self.refresh_table();self.controls()
        if render:self.render(force=True)

    def sync_from_session(self):
        if self.panel._manual_selection_enabled:return self.refresh_table()
        self.panel._manual_preview_notice.setText(tr("folding_warning"))
        self.panel._manual_preview_notice.show()
        self.sync_steps()
        desired=min(self.session.active_bend_index,max(0,len(self.steps)-1))
        if self.geometry is None or desired!=self.index:
            self.select(desired,render=True)
            if self.dirty:self.save(quiet=True)
        else:
            self.refresh_table();self.controls()

    def refresh_fields(self):
        if self.card is None or not self.steps:return
        layout=self.layout();op=self.steps[self.index];op_id=op.operation_id
        length=bend_length(self.session,op.bend_id)
        caption=op_id+" · "+tr("folding_bend_length")+f": {length:.2f} mm"
        if layout is None or self.layouts.get(op_id)!=layout:
            caption+=" · "+tr("suggested_segment_layout_visual_only")
        self.operation.setText(caption);self.operation.setWordWrap(True)
        self.refresh_tool_choices(layout.tool if layout else None)
        self.lengths.setText(" + ".join(f"{n:g}" for n in layout.lengths_mm) if layout else "")
        self.row_x.setValue(layout.start_x_mm if layout else 0.)
        self.part_x.setValue(layout.part_x_mm if layout else 0.)
        self.side.setCurrentIndex(int(layout.opposite) if layout else 0)
        self._field_original=layout;self._field_snapshot=self.field_snapshot();self._precision_fields=self._field_snapshot
        for key,button in self.current_check_buttons.items():button.setText(tr(key)+" · "+op_id)

    def invalidate(self):
        self.reports.clear();self.rejected.clear();self.checked_layouts.clear();self.reviewing=False
        self.dirty=True;self.geometry=None
        self.panel._set_task_result("Mesh","idle",tr("not_checked"))
        self.refresh_table()

    def profile_changed(self):
        key=self.profile_box.currentData()
        if key=="embedded":return
        self.pause(render=False)
        if key==1:self.profile=reference_profile();self.name=REFERENCE_NAME
        elif key==0:self.profile=FoldingProfile();self.name="Folding example (unmeasured)"
        else:self.profile=FoldingProfile.from_record(self.profiles[key]);self.name=neutral_reference_name(key,self.profile)
        self.profile_name_label.setText(self.display_name())
        self.layouts.clear();self.invalidate();self.select(self.index);self.save(quiet=True)
        if enabled():self.diagnostic("PROFILE_CHANGED",profile=self.profile.record())

    def edit_profile(self):
        from .profile_editor import edit
        result=edit(self.panel,self.qt,self.profile,self.name)
        if result is None:return
        name,p=result
        name=neutral_reference_name(name,p)
        try:
            existing=self.catalogue.read()
            found=next((k for k in existing if k.casefold()==name.casefold()),None)
            if found:
                if not is_folding_record(existing[found]):raise ValueError(tr("machine_profile_exists"))
                box=self.qt.QMessageBox
                if box.question(self.panel,tr("machine_profiles"),tr("machine_profile_exists"),box.Yes|box.No,box.No)!=box.Yes:return
            self.catalogue.save(name,p.record(),overwrite=bool(found))
            self.profile=p;self.name=name;self.layouts.clear();self.invalidate()
            self.refresh_profile_box();self.select(self.index);self.save(quiet=True)
        except (ValueError,OSError) as exc:self.fail(exc)

    def material_changed(self,value):
        self.material_value=value;self.invalidate()

    def apply(self):
        try:
            self.sync_steps()
            layout=self.field_layout()
            op=self.steps[self.index]
            self.layouts[op.operation_id]=validate_layout(self.profile,layout,bend_length(self.session,op.bend_id))
            if enabled():self.diagnostic("LAYOUT_APPLIED",layout=layout_data(layout))
            self.invalidate();self.select(self.index);self.save(quiet=True)
        except (ValueError,TypeError) as exc:self.fail(exc)

    def refresh_table(self):
        p=self.panel;tree=p.operations;C=self.core
        self.sync_steps()
        editing=p._manual_selection_enabled
        steps=tuple(self.session.controller.operation_steps) if editing else self.steps
        old=tree.blockSignals(True)
        try:
            if tree.topLevelItemCount()!=len(steps):
                tree.clear()
                for _ in steps:tree.addTopLevelItem(self.qt.QTreeWidgetItem())
            for i,op in enumerate(steps):
                item=tree.topLevelItem(i)
                flags=item.flags() & ~C.Qt.ItemIsDropEnabled
                editable=not (editing or p.playing or self.busy)
                item.setFlags(flags | C.Qt.ItemIsUserCheckable if editable else flags & ~C.Qt.ItemIsUserCheckable)
                shown=self.checked_layouts.get(op.operation_id) or self.layouts.get(op.operation_id)
                opposite=bool(shown and shown.opposite)
                item.setCheckState(2,C.Qt.Checked if opposite else C.Qt.Unchecked)
                item.setToolTip(2,tr("folding_clamped_side")+" · "+tr("folding_opposite" if opposite else "folding_normal"))
                item.setData(0,C.Qt.UserRole,op.bend_id)
                item.setData(0,int(C.Qt.UserRole)+1,op.operation_id)
                layout=self.layouts.get(op.operation_id);report=self.reports.get(op.operation_id) or self.rejected.get(op.operation_id)
                cur=(self.pose.angle_deg if i==self.index and self.pose is not None else
                     op.target_angle_deg if i<self.index else self.session.controller.operation_start_deg(i))
                flat=self.session.local_bend_dimensions_mm.get(op.bend_id)
                evaluation=status(report)
                if op.operation_id in self.rejected:evaluation=tr("rejected")+" · "+evaluation
                vals=(str(i+1),op.operation_id,"",f"{op.target_angle_deg:+.1f}°",f"{cur:+.1f}°",
                      f"{flat:.2f}" if flat is not None else "—","",evaluation,"",""," + ".join(f"{n:g}" for n in layout.lengths_mm) if layout else "—")
                for col,val in enumerate(vals):item.setText(col,val)
                # Reuse the same row actions and sequence editor. Only the
                # machine-specific orientation and tooling columns differ.
                action=p._bind_prebend_actions(item,op)
                tool=tree.itemWidget(item,10)
                if tool is None or tool.objectName()!="SMBS_FoldingFingerTool":
                    if tool is not None:tree.removeItemWidget(item,10)
                    tool=self.qt.QToolButton(tree);tool.setObjectName("SMBS_FoldingFingerTool")
                    set_action_icon(tool,"btn_tooling.svg",compact=True)
                    tool.clicked.connect(lambda _=False,b=tool:self.edit_layout(b.property("operation")))
                    tree.setItemWidget(item,10,tool)
                tool.setProperty("operation",op.operation_id)
                tool.setText(layout.tool.name if layout and layout.tool else vals[10])
                tool.setToolTip((self.tool_name(layout.tool)+"\n"+vals[10]) if layout else vals[10])
                action.setEnabled(editable);tool.setEnabled(editable)
                tool.setAccessibleName(op.operation_id+" · "+tr("punch")+" · "+tool.text())
                from ..ui.operation_checks import badge
                key=("idle" if report is None else "clear" if report.status=="SAMPLED_CLEAR" else
                     "collision" if report.status=="COLLISION" and op.operation_id not in self.rejected else "warning")
                icons=p.__dict__.setdefault("_operation_icons",{})
                if key not in icons:icons[key]=badge(self.gui,C,key)
                item.setIcon(1,icons[key])
                item.setToolTip(1,op.operation_id+" · "+vals[3]+" · "+vals[10]+"\n"+status(report)+"\n"+details(report))
                item.setToolTip(7,evaluation+"\n"+details(report));item.setToolTip(10,vals[10] if layout is not None else tr("suggested_segment_layout_visual_only")+" · "+tr("apply")+" / "+tr("folding_auto"))
            if not editing and steps:tree.setCurrentItem(tree.topLevelItem(self.index))
        finally:tree.blockSignals(old)
        self.collision_button()

    def change_side(self,item,opposite):
        tree=self.panel.operations
        index=tree.indexOfTopLevelItem(item)
        if self.busy or self.panel.playing or self.panel._manual_selection_enabled:
            return self.refresh_table()
        if not 0<=index<len(self.steps):return
        op=self.steps[index]
        if item.data(0,int(self.core.Qt.UserRole)+1)!=op.operation_id:return self.refresh_table()
        try:
            layout=self.layouts.get(op.operation_id)
            # Changing sides must never silently confirm suggested tooling.
            if layout is None or self.checked_layouts.get(op.operation_id,layout)!=layout:
                self.select(index)
                self.side.setCurrentIndex(int(opposite))
                self.show_tooling()
                self.bend_tabs.setCurrentIndex(0)
                return
            changed=replace(layout,opposite=opposite)
            self.layouts[op.operation_id]=validate_layout(
                self.profile,changed,bend_length(self.session,op.bend_id))
        except (ValueError,TypeError) as exc:
            self.refresh_table()
            return self.fail(exc)
        self.invalidate()
        self.select(index)
        self.save(quiet=True)

    def edit_layout(self,operation):
        if self.panel.playing or self.busy or self.panel._manual_selection_enabled:return
        idx=next((i for i,op in enumerate(self.steps) if op.operation_id==operation),None)
        if idx is not None:self.select(idx);self.show_tooling(tooling=True)

    def controls(self):
        p=self.panel
        if self.pose is None:return
        old=p.slider.blockSignals(True)
        p.slider.setRange(0,1000);p.slider.setValue(round(1000*self.elapsed/max(.001,self.stamps[-1])))
        p.slider.blockSignals(old)
        playing=self.state==PlaybackStatus.PLAYING
        changed=p.playing!=playing
        p.playing=playing;p.angle=self.pose.angle_deg
        if changed:self.refresh_table()
        if self.card is not None and not self.busy:self.card.setEnabled(not playing)
        caption="pause" if playing else "resume" if self.state==PlaybackStatus.PAUSED else "play"
        if p.play_btn.text()!=tr(caption):
            p.play_btn.setText(tr(caption));set_action_icon(p.play_btn,"btn_"+caption+".svg",compact=True)
            p.play_btn.setAccessibleName(p.play_btn.text())
        p.move_up_btn.setEnabled(not playing and self.index>0)
        p.move_down_btn.setEnabled(not playing and self.index+1<len(self.steps))
        p.restore_order_btn.setEnabled(not playing)
        progress=round(100*(self.index+self.elapsed/max(.001,self.stamps[-1]))/max(1,len(self.steps)))
        if not p._task_progress_busy:
            if p.task_progress.value()!=progress:p.task_progress.setValue(progress)
            if p._task_progress_caption.text()!=f"{progress}%":p._task_progress_caption.setText(f"{progress}%")

    def render(self,force=False):
        frame_started=monotonic() if enabled() else None
        p=self.panel
        if p._activating_part or p._manual_selection_enabled or p._closing:return True
        self.sync_steps()
        if self.geometry is None:self.prepare()
        if self.geometry is None:return False
        viewer=p._preview_3d
        if not viewer._available:
            self.pause(render=False);self.fail(tr("coin3d_unavailable_check_pivy_coin_in_freecad_python"));return False
        if not force and not viewer._native and p._viewer_tabs.currentWidget() is not viewer:return True
        try:
            viewer.attach_document(p._smbs_document_name)
            self.scene.update(self.profile,self.geometry.layout,self.geometry.thickness,self.pose,
                              frame_visible=p.machine_preview_checkbox.isChecked())
            segments=_preview_segments(moving=p.timer.isActive() or viewer.camera_motion_active(),
                                       collision_review=self.reviewing,tooling_proposal=False)
            key=(id(self.geometry),round(self.pose.angle_deg,7),segments)
            if key!=self.face_key:
                self.geometry.state.set_angle(self.geometry.bid,self.pose.angle_deg)
                self.faces=build_sheet_preview_faces(
                    self.geometry.state,self.session.panel_vertices_xy,self.geometry.bid,WorkpiecePose2D(),
                    segments=segments,machine_placement=IDENTITY_PLACEMENT,
                    panel_meshes=getattr(self.session.unfold_data,"panel_meshes",None))
                self.face_key=key
            viewer.set_detail_refresh(p._refresh_camera_detail)
            viewer.set_sheet_faces(self.faces,placement=self.geometry.pose_transform,
                                   transparency=p._mesh_sheet_transparency/100 if self.reviewing else 0.)
            if not self.reviewing:viewer.set_collision_boxes(())
            elif self.review_bounds:viewer.set_collision_boxes(self.review_bounds)
            msg=tr("folding_phase_"+self.pose.phase.lower())+f" · {self.pose.angle_deg:+.1f}°"
            op=self.steps[self.index]
            msg+=" · "+(tr("rejected")+" · " if op.operation_id in self.rejected else "")+status(self.reports.get(op.operation_id) or self.rejected.get(op.operation_id))
            if self.layouts.get(op.operation_id)!=self.geometry.layout:
                msg+=" · "+tr("suggested_segment_layout_visual_only" if self.geometry.layout.lengths_mm else "folding_finding_no_fingers")
            if p._coin_frame_status.text()!=msg:p._coin_frame_status.setText(msg)
            if enabled():
                now=monotonic();frame_key=(op.operation_id,self.pose.phase,self.state,self.reviewing)
                if frame_key!=self._debug_frame_key or now-self._debug_frame_time>=1.:
                    self._debug_frame_key=frame_key;self._debug_frame_time=now
                    self.diagnostic("PLAYBACK_POSE",pose=pose_data(self.pose),elapsed_s=self.elapsed,
                                    state=self.state.value,collision_review=self.reviewing,
                                    render_ms=(now-frame_started)*1000 if frame_started is not None else None)
            row=p.operations.topLevelItem(self.index)
            caption=f"{self.pose.angle_deg:+.1f}°"
            if row and row.text(4)!=caption:
                old=p.operations.blockSignals(True);row.setText(4,caption);p.operations.blockSignals(old)
            return True
        except (RuntimeError,ValueError,TypeError,AttributeError) as exc:
            self.pause(render=False);self.fail(exc);return False

    def play(self):
        if self.busy or self.panel._manual_selection_enabled:return
        self.sync_steps()
        if self.geometry is None:self.prepare()
        if self.state==PlaybackStatus.COMPLETED:self.select(0,render=False)
        if not self.poses:return
        self.reviewing=False;self.state=PlaybackStatus.PLAYING;self.last_tick=monotonic()
        self.controls();self.panel.timer.start();self.show_simulation()
        if enabled():self.diagnostic("PLAYBACK_STARTED",pose=pose_data(self.pose))

    def pause(self,render=True):
        p=self.panel
        if self.state==PlaybackStatus.PLAYING:
            self.state=PlaybackStatus.PAUSED
            if enabled():self.diagnostic("PLAYBACK_PAUSED",pose=pose_data(self.pose),elapsed_s=self.elapsed)
        p.timer.stop();self.last_tick=None
        if self.pose is None:p.playing=False
        if self.pose is not None:self.controls()
        if render and self.pose is not None:self.render(force=True)

    def toggle(self):
        if self.state==PlaybackStatus.PLAYING:self.pause()
        else:self.play()

    def seek(self,value):
        self.pause(render=False)
        if not self.poses:return
        self.reviewing=False;self.elapsed=self.stamps[-1]*value/1000
        self.pose=interpolated_pose(self.poses,self.stamps,self.elapsed)
        self.controls();self.render(force=True)

    def set_angle(self,angle):
        if not self.poses:return
        self.pause(render=False)
        target=self.geometry.target;start=self.geometry.start
        angle=(1 if target>=0 else -1)*max(abs(start),min(abs(target),abs(angle)))
        # Preview the actual working phase, not press ram motion.
        self.pose=Pose("FOLD",angle,abs(angle),0.)
        self.elapsed=next((t for t,q in zip(self.stamps,self.poses)
                           if q.phase=="FOLD" and abs(q.angle_deg)>=abs(angle)),0.)
        self.controls();self.render(force=True)

    def advance(self):
        if self.state!=PlaybackStatus.PLAYING:return
        now=monotonic();self.elapsed=min(self.stamps[-1],self.elapsed+min(.25,now-self.last_tick))
        self.last_tick=now;self.pose=interpolated_pose(self.poses,self.stamps,self.elapsed)
        hit=self._collision_pose(self.index)
        if hit is not None:
            report,finding=hit
            stop_at=next((t for t,q in zip(self.stamps,self.poses) if q==finding.pose),None)
            if stop_at is not None and self.elapsed>=stop_at:
                try:
                    from ..commands.collision_identity import verify_source
                    verify_source(self.panel)
                except (ValueError,OSError) as exc:
                    self.pause(render=False);self.invalidate();self.fail(exc);return
                self.hit_index=sum(self._collision_pose(i) is not None for i in range(self.index))
                self._inspect_hit(self.index,report,finding,navigate=False)
                return
        if self.elapsed>=self.stamps[-1]:
            if self.index+1<len(self.steps):
                self.select(self.index+1,render=False)
                self.state=PlaybackStatus.PLAYING;self.last_tick=now;self.panel.timer.start()
            else:self.state=PlaybackStatus.COMPLETED;self.pause(render=False)
        self.controls();self.render(force=self.state!=PlaybackStatus.PLAYING)

    def collision_button(self):
        p=self.panel;b=p.mesh_show_collision_btn
        hits=any(r.status=="COLLISION" for r in self.reports.values())
        b.setEnabled(hits and not self.busy)
        count=sum(r.status=="COLLISION" for r in self.reports.values())
        b.setText(tr("mesh_next_view" if self.reviewing and self.hit_index+1<count else
                     "return_to_standard_3d_view" if self.reviewing else "mesh_view_mode"))
        b.setToolTip(tr("show_collision_in_3d" if hits else "there_is_no_saved_3d_collision_to_display"))
        if p._native_task_panel is not None and p._task_stack.currentWidget() is p._page_simulation:b.show()

    def _collision_pose(self,index):
        op=self.steps[index]
        report=self.reports.get(op.operation_id)
        if report is None or report.status!="COLLISION":return None
        finding=next((f for f in report.findings if f.code in ("COLLISION","FRAME_CONTACT") and f.pose is not None),None)
        if finding is None:return None
        return report,finding

    def _inspect_hit(self,index,report,finding,*,navigate=True):
        self.select(index,render=False)
        self.pose=finding.pose;self.reviewing=True
        self.elapsed=next((t for t,q in zip(self.stamps,self.poses) if q==self.pose),0.)
        self.review_bounds=()
        try:
            # One exact OCC geometry read only for a deliberate collision
            # review; highlight the overlapping component bounds.
            sheet,machine=self.geometry.at(self.pose)
            shapes=dict((*sheet,*machine))
            a,b=(shapes[name] for name in finding.component.split(" / "))
            lo=(max(a.BoundBox.XMin,b.BoundBox.XMin),max(a.BoundBox.YMin,b.BoundBox.YMin),max(a.BoundBox.ZMin,b.BoundBox.ZMin))
            hi=(min(a.BoundBox.XMax,b.BoundBox.XMax),min(a.BoundBox.YMax,b.BoundBox.YMax),min(a.BoundBox.ZMax,b.BoundBox.ZMax))
            if all(x<=y for x,y in zip(lo,hi)):
                self.review_bounds=(dict(zip(("xmin","ymin","zmin","xmax","ymax","zmax"),(*lo,*hi))),)
        except (ValueError,RuntimeError,KeyError,AttributeError):pass
        self.controls()
        if navigate:self.show_simulation()
        else:self.render(force=True)
        self.collision_button()
        self.panel.status.setText(status(report)+" · "+details(report))
        if enabled():self.diagnostic("COLLISION_REVIEW",report=report_data(report),pose=pose_data(self.pose))

    def show_collision(self):
        try:
            from ..commands.collision_identity import verify_source
            verify_source(self.panel)
        except (ValueError,OSError) as exc:self.invalidate();self.fail(exc);return
        hits=[(i,hit) for i in range(len(self.steps)) if (hit:=self._collision_pose(i))]
        next_hit=self.hit_index+1 if self.reviewing else 0
        if next_hit>=len(hits):
            self.hit_index=-1;self.select(self.index);return
        i,(report,finding)=hits[next_hit]
        self.hit_index=next_hit;self._inspect_hit(i,report,finding)

    def check(self,automatic,all_steps=True):
        p=self.panel;W=self.qt
        started=monotonic()
        if enabled():self.diagnostic("CHECK_REQUESTED",automatic=automatic,all_steps=all_steps)
        if self.busy or p._task_progress_busy:
            if enabled():self.diagnostic("CHECK_BLOCKED",reason="BUSY")
            return
        if p._manual_selection_enabled:
            p.status.setText("⚠ "+tr("auto_tooling_order"))
            if enabled():self.diagnostic("CHECK_BLOCKED",reason="SEQUENCE_DRAFT")
            return
        self.pause(render=False);self.sync_steps()
        if not self.steps:
            p.status.setText(tr("there_are_no_bends_to_simulate"))
            if enabled():self.diagnostic("CHECK_BLOCKED",reason="NO_OPERATIONS")
            return
        try:
            from ..commands.collision_identity import verify_source
            verify_source(p)
        except (ValueError,OSError,RuntimeError,AttributeError) as exc:
            self.invalidate();self.fail(exc)
            p._set_task_result("Mesh","warning",str(exc))
            if enabled():self.diagnostic("CHECK_BLOCKED",reason="SOURCE",error=str(exc))
            return
        indices=tuple(range(len(self.steps))) if all_steps else (self.index,)
        library_tools=()
        if automatic:
            try:library_tools=tuple(self.tool_library.read().values())
            except (ValueError,OSError) as exc:
                self.fail(exc);p._set_task_result("Mesh","warning",str(exc));return
        # Capture the exact layouts that are displayed, not an independently
        # searched or silently applied substitute. A current-op draft can be
        # inspected provisionally, while an invalid draft stays in the editor.
        preview={}
        if not automatic:
            try:
                preview={op.operation_id:self.layout_for(i) for i,op in enumerate(self.steps)}
            except (ValueError,TypeError) as exc:
                self.fail(exc);p._set_task_result("Mesh","warning",str(exc));return
            if not all_steps and self.field_snapshot()!=self._field_snapshot:
                key=self.steps[self.index].operation_id
                try:
                    draft=validate_layout(self.profile,self.field_layout(),bend_length(self.session,self.steps[self.index].bend_id))
                except (ValueError,TypeError) as exc:
                    for later in self.steps[self.index:]:
                        self.reports.pop(later.operation_id,None);self.rejected.pop(later.operation_id,None)
                        self.checked_layouts.pop(later.operation_id,None)
                    self.reports[key]=Report("BLOCKED",(Finding("LAYOUT_INVALID"),))
                    self.refresh_table()
                    self.fail(exc);p._set_task_result("Mesh","warning",str(exc))
                    if enabled():self.diagnostic("CHECK_BLOCKED",reason="INVALID_DRAFT",error=str(exc))
                    return
                if draft!=preview.get(key):
                    # Downstream geometry depends on the preceding bends and
                    # their clamping side, so old findings must not survive.
                    for later in self.steps[self.index:]:
                        self.reports.pop(later.operation_id,None)
                        self.rejected.pop(later.operation_id,None)
                        self.checked_layouts.pop(later.operation_id,None)
                    preview[key]=draft
        if automatic and any(self.layouts.get(k)!=v for k,v in self.checked_layouts.items()):
            # Strict automatic checks cannot reuse preceding hypothetical
            # loading as if it were the confirmed program.
            self.reports.clear();self.rejected.clear();self.checked_layouts.clear()
        for i in indices:
            key=self.steps[i].operation_id
            self.reports.pop(key,None);self.rejected.pop(key,None);self.checked_layouts.pop(key,None)
        self.reviewing=False;self.review_bounds=()
        self.busy=True;p._set_task_busy(True)
        self.card.setEnabled(False);p._set_playback_controls_enabled(False)
        p.operations.setEnabled(False);p._sequence_strip.setEnabled(False)
        progress=None;error=None;attempted=set()
        try:
            progress=W.QProgressDialog(tr("folding_check"),tr("cancel"),0,100,p)
            progress.setWindowModality(self.core.Qt.WindowModal);progress.setMinimumDuration(0)
            progress.setAutoClose(False);progress.setAutoReset(False)
            from ..ui.mesh_preferences import mesh_defaults
            seconds,_=mesh_defaults()
            end=monotonic()+max(1.,seconds)
            if enabled():self.diagnostic("CHECK_STARTED",automatic=automatic,budget_s=seconds,
                                        operations=[self.steps[i].operation_id for i in indices])
            for ordinal,i in enumerate(indices):
                op=self.steps[i]; key=op.operation_id
                now=monotonic()
                if progress.wasCanceled() or now>=end:
                    code="CANCELLED" if progress.wasCanceled() else "TIME_LIMIT"
                    report=Report(code)
                    (self.rejected if automatic else self.reports)[key]=report
                    if enabled():self.diagnostic("CHECK_OPERATION_SKIPPED",operation_id=key,reason=code)
                    continue
                # One costly operation must not consume the entire plan budget.
                # Unused budget flows to the remaining operations; exact native
                # calls may overrun a soft deadline and are never called clear.
                operation_end=min(end,now+(end-now)/max(1,len(indices)-ordinal))
                progress.setLabelText(tr("folding_check")+" · "+key)
                def update(n,total):
                    progress.setValue(round(100*(ordinal+n/max(1,total))/len(indices)))
                    W.QApplication.processEvents()
                attempted.add(key)
                if automatic:
                    layout,report=auto_layout(self.session,self.steps,i,self.profile,self.material_value,
                        seconds=max(.01,operation_end-monotonic()),cancelled=progress.wasCanceled,progress=update,prior_layouts=self.layouts,tools=library_tools)
                    if layout is None:
                        self.reports.pop(key,None);self.rejected[key]=report
                        if enabled():self.diagnostic("CHECK_OPERATION_RESULT",operation_id=key,report=report_data(report),applied=False)
                        continue
                    if layout!=self.layouts.get(key):
                        for later in self.steps[i:]:
                            self.reports.pop(later.operation_id,None)
                            self.rejected.pop(later.operation_id,None)
                            self.checked_layouts.pop(later.operation_id,None)
                        self.layouts[key]=layout;self.dirty=True
                else:
                    layout=preview.get(key)
                    if layout is None:
                        report=Report("BLOCKED",(Finding("NO_FINGERS"),))
                    else:
                        report=screen(self.session,self.steps,i,self.profile,layout,self.material_value,
                            deadline=operation_end,cancelled=progress.wasCanceled,progress=update,
                            prior_layouts={k:v for k,v in preview.items() if v is not None},diagnose_geometry=True)
                        if self.layouts.get(key)!=layout:
                            # A diagnostic positive collision remains a collision;
                            # no clear result is authorized for unassigned tooling.
                            report=Report("UNVERIFIED" if report.status=="SAMPLED_CLEAR" else report.status,
                                          report.findings+(Finding("PREVIEW_LAYOUT"),),report.samples)
                    if layout is not None:self.checked_layouts[key]=layout
                self.reports[key]=report
                if enabled():self.diagnostic("CHECK_OPERATION_RESULT",operation_id=key,report=report_data(report),
                                            layout=layout_data(layout),applied=layout is not None and self.layouts.get(key)==layout)
        except Exception as exc:
            error=str(exc);self.fail(exc)
            for i in indices:
                key=self.steps[i].operation_id
                if key not in self.reports and key not in self.rejected:
                    (self.rejected if automatic else self.reports)[key]=Report("UNVERIFIED",(Finding("GEOMETRY_UNVERIFIED"),))
        finally:
            if progress is not None:progress.close()
            self.busy=False;p._set_task_busy(False);self.card.setEnabled(True);p._set_playback_controls_enabled(True)
            p.operations.setEnabled(True);p._sequence_strip.setEnabled(True)
            try:self.select(self.index,render=False)
            except Exception as exc:
                error=error or str(exc);self.fail(exc)
            reports={**self.reports,**self.rejected}
            complete=not error and len(self.reports)==len(self.steps) and all(r.status=="SAMPLED_CLEAR" for r in self.reports.values())
            rows=[]
            for op in self.steps:
                report=reports.get(op.operation_id)
                row=op.operation_id+" · "+status(report)
                if report and report.findings:
                    finding=next((f for f in report.findings if f.code in ("COLLISION","FRAME_CONTACT","GEOMETRY_UNVERIFIED","NO_FINGERS","LAYOUT_INVALID","GRIP_LIMIT","FLANGE_LIMIT","ANGLE_LIMIT","PREVIEW_LAYOUT")),report.findings[0])
                    row+=" · "+details(Report(report.status,(finding,),report.samples))
                rows.append(row)
            summary="\n".join(rows)
            if error:summary="⚠ "+error+"\n"+summary
            elif not complete:summary="⚠ "+summary
            p._set_task_result("Mesh","done" if complete else "warning",summary,
                               "\n".join(details(r) for r in reports.values()))
            if self.dirty:
                if not self.save(quiet=True) and self.dirty:summary+="\n"+tr("folding_preserved")
            # Leave an existing Tasks page alone. If it was closed, present
            # the already existing simulation page rather than another menu.
            if p._native_task_panel is None:self.show_simulation()
            else:self.render(force=True)
            p.status.setText(summary)
            if enabled():self.diagnostic("CHECK_FINISHED",elapsed_s=monotonic()-started,automatic=automatic,
                                        complete=complete,error=error,attempted=len(attempted),
                                        results={k:report_data(v) for k,v in reports.items()})

    def save(self,quiet=False):
        try:
            if self.panel._manual_selection_enabled:return False
            if self.protected_snapshot:
                if quiet:return False
                box=self.qt.QMessageBox
                if box.question(self.panel,tr("folding_title"),tr("folding_preserved")+"\n"+tr("apply")+"?",box.Yes|box.No,box.No)!=box.Yes:return False
                self.protected_snapshot=False
            self.sync_steps()
            from ..commands.collision_identity import verify_source
            verify_source(self.panel)
            stage(self.obj,self.session,generate(self.session,self.name,self.profile,self.layouts,self.material_value))
            self.dirty=False
            if enabled():self.diagnostic("FCSTD_SAVED",embedded=True,disk_write=False,document=self.panel._smbs_document_name,layouts=list(self.layouts))
            if not quiet:self.panel.status.setText(tr("folding_saved"))
            return True
        except (ValueError,RuntimeError,OSError,AttributeError) as exc:self.fail(exc);return False

    def load(self):
        path,_=self.qt.QFileDialog.getOpenFileName(self.panel,tr("folding_import_bcode"),"","B-Code (*.bcode *.json)")
        if not path:return
        try:
            self.restore(import_file(path,self.session));self.refresh_profile_box()
            self.material.blockSignals(True);self.material.setText(self.material_value);self.material.blockSignals(False)
            self.invalidate();self.select(self.index);self.save(quiet=True)
            if enabled():self.diagnostic("BCODE_IMPORTED",file=path,layouts=list(self.layouts))
        except (RuntimeError,ValueError,OSError) as exc:self.fail(exc)

    def export_bcode(self):
        path,_=self.qt.QFileDialog.getSaveFileName(self.panel,tr("folding_export_bcode"),"folding.bcode","B-Code (*.bcode)")
        if path:
            try:
                from ..commands.collision_identity import verify_source
                verify_source(self.panel)
                export_file(path,generate(self.session,self.name,self.profile,self.layouts,self.material_value))
                if enabled():self.diagnostic("BCODE_EXPORTED",file=path,layouts=list(self.layouts))
            except (RuntimeError,ValueError,OSError) as exc:self.fail(exc)

    def export_pdf(self):
        from .pdf_task import show_folding_pdf_task
        return show_folding_pdf_task(self)

    def exit(self,*,redraw=True,save=True):
        p=self.panel
        if enabled():self.diagnostic("MODE_EXIT",save_requested=save)
        self.pause(render=False)
        if save and self.dirty and not self.save(quiet=True):
            box=self.qt.QMessageBox
            if box.question(p,tr("folding_title"),tr("folding_discard"),box.Yes|box.No,box.No)!=box.Yes:return False
        for key in ("folding_pdf_export","folding_machine_profiles"):
            dialog=getattr(p,"_task_dialogs",{}).get(key)
            if dialog is not None and p._qt_is_valid(dialog):dialog.reject()
        p._folding_mode=None;p._machine_mode="cnc"
        p._task_page_titles[p._page_simulation]=tr("simulation")+" · "+tr("cnc_brake")
        p._task_page_titles[p._page_tooling]=tr("tooling_ab652d22")
        self.scene.clear();p._preview_3d.clear_preview()
        p.operations._folding_columns=False
        for col,(text,tip) in self.original_headers.items():
            p.operations.headerItem().setText(col,text)
            p.operations.headerItem().setToolTip(col,tip)
        p.operations._fit_columns()
        if self.card is not None:
            p._page_tooling.layout().removeWidget(self.card)
            self.card.hide();self.card.deleteLater()
        for w in self.press_widgets:
            if w is not None:w.show()
        p._manual_preview_notice.hide()
        # The result badge/status is shared, but evidence from different
        # machines must never be shown as the other machine’s validation.
        p._invalidate_mesh_evidence()
        p._set_task_result("Mesh","idle",tr("not_checked"))
        p.status.setText(tr("cnc_brake")+" · "+tr("not_checked"))
        if redraw:
            p._coin_fold_mesh_key=None;p._populate_operations()
            p._set_task_result("Mesh","idle",tr("not_checked"))
            p._ensure_press_cycle_controller();p._configure_for_active_bend()
            p._sync_collision_view_button();p._open_coin_preview()
        return True
