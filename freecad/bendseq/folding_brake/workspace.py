"""Machine-mode adapter for the existing BendSeq workspace.

The common committed sequence, native Tasks, Coin3D viewer, playback buttons
and timer remain owned by the original panel. Only folding kinematics and
finger setup are machine-specific; no modal simulation or second timer.
"""
from dataclasses import replace
from bisect import bisect_right
from collections import deque
from time import monotonic, perf_counter
from ..commands.operation_state import common_prefix, discard_after, metrics, source_key

from ..ui.localization import tr
from ..icon_theme import set_action_icon
from ..core.kinematics2d.fold_sequence import PlaybackStatus
from ..core.kinematics2d.preview_mesh_3d import build_sheet_preview_faces, IDENTITY_PLACEMENT
from ..core.kinematics2d.workpiece_pose_2d import WorkpiecePose2D
from ..commands.coin_preview import _preview_segments
from ..commands.machine_profile_catalog import Catalogue
from .models.reference import REFERENCE_NAME,profile as reference_profile,neutral_reference_name,LEGACY_IDS
from .kinematics import Pose,cycle,bend_length
from .geometry import Geometry
from .segments import FingerLayout,candidates,validate_layout
from .tool_library import ToolLibrary
from .validation import Report,Finding,ScreenCheckpoint,screen,auto_layout
from .program import bound,pending_tools
from ..commands.machine_backend import Folding
from .storage import read,stage,import_file,export_file,recovery_program,PROP
from .labels import status,details
from .coin_scene import FoldingScene
from .diagnostics import enabled, emit, pose_data, layout_data, report_data, operation_data


from .preferences import (simulation_settings, collision_settings, side_transparency,
                          save_side_transparency)


def timed_cycle(poses,rate,return_rate=None,clamp_rate=60.):
    """Time the original sampled cycle and interpolate only display poses."""
    stamps=[0.]
    for a,b in zip(poses,poses[1:]):
        angular_rate=return_rate if b.phase=="RETURN" and return_rate is not None else rate
        seconds=max(abs(b.leaf_angle_deg-a.leaf_angle_deg)/max(1.,angular_rate),
                    abs(b.clamp_lift_mm-a.clamp_lift_mm)/clamp_rate,.015)
        stamps.append(stamps[-1]+seconds)
    return tuple(stamps)


def interpolated_pose(poses,stamps,t):
    index=max(0,min(len(poses)-1,bisect_right(stamps,t)-1))
    a=poses[index]
    if index==len(poses)-1 or t==stamps[index]:return a
    b=poses[index+1];f=(t-stamps[index])/(stamps[index+1]-stamps[index])
    return Pose(b.phase,*(getattr(a,k)+(getattr(b,k)-getattr(a,k))*f
                           for k in ("angle_deg","leaf_angle_deg","clamp_lift_mm")))


def pose_time(poses,stamps,target):
    """Locate a refined sample on the original playback clock."""
    for i,b in enumerate(poses):
        if b==target:
            return stamps[i]
        if not i or b.phase!=target.phase:
            continue
        a=poses[i-1]
        axes=("angle_deg","leaf_angle_deg","clamp_lift_mm")
        delta=[getattr(b,k)-getattr(a,k) for k in axes]
        k=max(range(len(axes)),key=lambda j:abs(delta[j]))
        if not delta[k]:
            continue
        f=(getattr(target,axes[k])-getattr(a,axes[k]))/delta[k]
        if 0<=f<=1 and all(abs(getattr(a,key)+f*v-getattr(target,key))<1e-8
                           for key,v in zip(axes,delta)):
            return stamps[i-1]+f*(stamps[i]-stamps[i-1])
    return None


class FoldingWorkspace:
    def __init__(self,panel,core,gui,qt,catalogue=None,tool_library=None):
        self.panel=panel;self.core=core;self.gui=gui;self.qt=qt
        self.session=panel.session;self.obj=panel._activated_unfold
        self.catalogue=catalogue or Catalogue(folding=True)
        self.tool_library=tool_library or ToolLibrary()
        self.profile=reference_profile();self.name=REFERENCE_NAME
        self.layouts={};self.reports={};self.rejected={}
        self.steps=tuple(self.session.controller.operation_steps)
        self.index=0;self.pose=None;self.geometry=None;self.poses=();self.stamps=()
        self.elapsed=0.;self.last_tick=None;self.state=PlaybackStatus.IDLE
        self.scene=FoldingScene(panel._preview_3d)
        self.timing=simulation_settings()
        self.collision_settings=collision_settings()
        self.side_transparency=side_transparency()
        self._pending_preview_preferences=None
        self._pending_collision_preferences=None
        self.face_key=None;self.faces=();self.dirty=False;self.busy=False
        self.hit_index=-1;self.reviewing=False;self.review_bounds=()
        self._debug_frame_key=None;self._debug_frame_time=0.
        self.virtual=False
        self.pending={}
        self.protected_snapshot=False
        self.migrated_profile=False
        try:
            stored=read(self.obj,self.session)
        except ValueError:
            try:stored=read(self.obj,self.session,allow_rebase=True)
            except ValueError:
                stored=None
                self.protected_snapshot=True
                panel.status.setText(tr("folding_preserved"))
        recovered=None
        if not self.protected_snapshot:
            try:recovered=recovery_program(self.obj,self.session,getattr(panel,"_folding_recovery",None))
            except (ValueError,TypeError,RuntimeError):pass
        if recovered is not None:stored=recovered
        if stored is not None:
            self.restore(stored)
            # Known legacy geometry/rebased timeline upgrades must be
            # staged on the next save, not forgotten after reopening.
            from ..bcode import dumps
            self.dirty=(recovered is not None or self.migrated_profile
                        or dumps(stored)!=str(getattr(self.obj,PROP)))

    def display_name(self):
        return tr("folding_xws070_reference") if self.name==REFERENCE_NAME else str(self.name)

    def diagnostic(self,event,**fields):
        if not enabled():return
        try:
            op=operation_data(self.steps,self.index) if self.steps else {}
            emit(event,part=self.session.part_label,profile_name=self.name,operation=op,**fields)
        except Exception:
            pass

    def start(self):
        p=self.panel
        p._preview_3d.clear_preview()
        priorities=getattr(p,"_task_dialogs",{}).get("tooling_priorities")
        if priorities is not None and p._qt_is_valid(priorities):priorities.reject()
        from .punch_selector import punch_selector
        from ..ui.pressbrake_theme import style_form, SECTION_GAP
        # The existing CNC tooling card, button, margins and layout remain.
        # A machine-specific form replaces only the two CNC selector rows.
        form_widget=self.qt.QWidget(p._tooling_forms)
        form=style_form(self.qt,self.qt.QFormLayout(form_widget))
        form.setContentsMargins(0,0,0,0)
        form.setSpacing(SECTION_GAP)
        self.ignore_quantity=self.qt.QCheckBox(tr("folding_ignore_quantity"),form_widget)
        self.ignore_quantity.setObjectName("SMBS_FoldingIgnoreQuantity")
        self.ignore_quantity.setChecked(self.virtual)
        self.ignore_quantity.setToolTip(tr("folding_virtual_hint"))
        self.punch_selector=punch_selector(self)
        self.punch_selector.setMinimumContentsLength(8)
        self.punch_selector.setMinimumWidth(0)
        self.ignore_quantity.clicked.connect(self.punch_selector.toggle_quantity)
        form.addRow(tr("punch"),self.punch_selector)
        form.addRow(self.ignore_quantity)
        self.tooling_form_widget=form_widget
        p._tooling_forms.addWidget(form_widget)
        p._tooling_forms.setCurrentWidget(form_widget)
        self.library_button=p.tool_library_btn
        p._folding_mode=self
        p._machine_mode="folding"
        self._add_side_transparency_control()
        if enabled():self.diagnostic("MODE_ENTER",profile=self.profile.record(),virtual=self.virtual,
                                    operations=[operation_data(self.steps,i) for i in range(len(self.steps))],
                                    layouts={k:layout_data(v) for k,v in self.layouts.items()})
        p.press_cycle=None
        p._task_page_titles[p._page_simulation]=tr("simulation")+" · "+tr("folding_title")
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
        if self.migrated_profile:p.status.setText(tr("folding_model_changed"))
        elif self.protected_snapshot:p.status.setText(tr("folding_preserved"))

    def _add_side_transparency_control(self):
        p=self.panel
        row=self.qt.QWidget(p._page_simulation)
        row.setObjectName("SMBS_FoldingSideTransparencyRow")
        layout=self.qt.QVBoxLayout(row)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(4)
        header=self.qt.QHBoxLayout()
        label=self.qt.QLabel(tr("folding_side_transparency"),row)
        header.addWidget(label)
        header.addStretch()
        self.side_transparency_value=self.qt.QLabel(f"{self.side_transparency}%",row)
        header.addWidget(self.side_transparency_value)
        layout.addLayout(header)
        slider=self.qt.QSlider(self.core.Qt.Horizontal,row)
        slider.setObjectName("SMBS_FoldingSideTransparency")
        slider.setRange(0,100);slider.setSingleStep(5);slider.setPageStep(20)
        slider.setValue(self.side_transparency)
        slider.setAccessibleName(label.text())
        tip=tr("folding_side_transparency_hint")
        slider.setToolTip(tip);label.setToolTip(tip)
        label.setBuddy(slider)
        slider.valueChanged.connect(self._change_side_transparency)
        layout.addWidget(slider)
        p._machine_preview_options.addWidget(row)
        self.side_transparency_row=row
        self.side_transparency_slider=slider

    def _change_side_transparency(self,value):
        if self.panel._folding_mode is not self:return
        save_side_transparency(value)
        self._set_side_transparency(value)

    def _set_side_transparency(self,value):
        self.side_transparency=value
        old=self.side_transparency_slider.blockSignals(True)
        try:self.side_transparency_slider.setValue(value)
        finally:self.side_transparency_slider.blockSignals(old)
        self.side_transparency_value.setText(f"{value}%")
        # A Coin material notification repaints the existing scene. No
        # geometry, playback pose, camera, or collision evidence changes.
        if self.panel._preview_3d._available:
            self.scene.set_view_options(self.panel.machine_preview_checkbox.isChecked(),value,
                                        self.panel._mesh_tool_transparency if self.reviewing else getattr(self.panel,'_preview_tool_alpha',0))

    def apply_preview_preferences(self,timing,side):
        if self.busy or self.panel._task_progress_busy:
            self._pending_preview_preferences=(timing,side)
            return
        self._pending_preview_preferences=None
        if timing!=self.timing:
            self.pause(render=False)
            old=self.stamps
            self.timing=timing
            if self.poses and old:
                i=max(0,min(len(old)-1,bisect_right(old,self.elapsed)-1))
                f=(self.elapsed-old[i])/(old[i+1]-old[i]) if i+1<len(old) else 0.
                self.stamps=timed_cycle(self.poses,timing.bend_rate,timing.return_rate,timing.clamp_rate)
                self.elapsed=self.stamps[i]
                if i+1<len(old):self.elapsed+=f*(self.stamps[i+1]-self.stamps[i])
                self.controls()
        if side!=self.side_transparency:self._set_side_transparency(side)

    def apply_collision_preferences(self,settings):
        if self.busy or self.panel._task_progress_busy:
            self._pending_collision_preferences=settings
            return
        self._pending_collision_preferences=None
        step_changed=settings.step_deg!=self.collision_settings.step_deg
        self.collision_settings=settings
        if step_changed:
            # Evidence is tied to the previous sampling schedule. Neither
            # assignment nor persisted program data is changed.
            self.reports.clear();self.rejected.clear();self.reviewing=False
            self.panel._set_task_result("Mesh","idle",tr("not_checked"))
            self.select(self.index)
            self.refresh_stations()
            self.panel.status.setText(tr("not_checked"))

    def show_simulation(self):
        from ..commands.workspace_windows import show_workspace_controls
        p=self.panel
        editor=getattr(p,"_program_window",None)
        if editor is not None and editor.isVisible():editor.close()
        show_workspace_controls(p,tab=1);p._open_coin_preview()

    def show_tooling(self):
        from ..commands.workspace_windows import show_workspace_controls
        if self.busy or self.panel._task_progress_busy:return
        if self.panel.playing:self.pause()
        self.punch_selector.reload()
        show_workspace_controls(self.panel,tab=0)

    def open_library(self):
        from .tool_library_task import manage_library
        p=self.panel
        if p._folding_mode is not self or self.busy or p._task_progress_busy:return
        selector=self.punch_selector
        index=selector.currentIndex()
        current=selector.profiles[index] if index>=0 else None
        changes={}
        chosen=manage_library(p,self.qt,self.tool_library,current.id if current else None,
                              stock_updates=changes)
        if p._folding_mode is not self:return
        selector.reload()
        if chosen is not None and chosen in selector.profiles:
            selector.choose(selector.profiles.index(chosen))
        elif changes:
            selector.apply(virtual=self.virtual,stock_updates=changes)

    def fail(self,exc):
        self.panel.status.setText("⚠ "+str(exc))
        if enabled():
            from traceback import format_exc
            self.diagnostic("ERROR",error=str(exc),traceback=format_exc())

    def restore(self,program):
        self.profile,self.layouts=bound(self.session,program)
        from ..bcode.review_history import read as read_history
        self._review_history=read_history(program)
        self.name=neutral_reference_name(program.machine,self.profile)
        self.pending=pending_tools(program)
        self.migrated_profile=False
        if self.profile.visual_model in LEGACY_IDS:
            # Preserve the selected punch snapshots, but the retired machine's
            # placements and collision evidence cannot authorize the new one.
            self.pending.update({key:row.tool for key,row in self.layouts.items()})
            self.layouts.clear()
            self.migrated_profile=True
            self.profile=reference_profile()
            self.name=REFERENCE_NAME
        self.virtual=any(op.virtual for op in program.operations)
        if hasattr(self,"ignore_quantity"):self.ignore_quantity.setChecked(self.virtual)
        self.reports.clear();self.rejected.clear();self.dirty=False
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
        self.pending={op.operation_id:self.pending[op.operation_id] for op in now
                      if prior.get(op.operation_id)==op and op.operation_id in self.pending}
        changed = common_prefix(self.steps,now)
        if changed and getattr(self.reports.get(now[changed-1].operation_id),"trajectory",None):
            self.reports.pop(now[changed-1].operation_id,None)
        discard_after((self.reports,self.rejected),now,changed)
        self.steps=now;self.index=min(self.index,max(0,len(now)-1))
        if enabled():self.diagnostic("SEQUENCE_CHANGED",operations=[operation_data(now,i) for i in range(len(now))])
        self.geometry=None;self.dirty=True;self.reviewing=False
        self.panel._set_task_result("Mesh","idle",tr("not_checked"))

    def shortage(self,key):
        report=self.rejected.get(key) or self.reports.get(key)
        if key in self.pending:return True
        if key in self.layouts:return False
        trials=getattr(report,"trials",())
        if trials:
            return all(t.finished and any(f.code=="NO_FINGERS" for f in t.findings) for t in trials)
        return any(f.code=="NO_FINGERS" for f in getattr(report,"findings",()))

    def layout(self):
        op=self.steps[self.index]
        if self.shortage(op.operation_id) or op.operation_id in self.rejected:return self.layouts.get(op.operation_id)
        # An unassigned operation may be previewed, but checks only use saved layouts.
        return self.layouts.get(op.operation_id) or next(candidates(
            self.profile,bend_length(self.session,op.bend_id),virtual=self.virtual),None)

    def tool_name(self,tool):
        return tool.name if tool is not None else tr("folding_profile_fingers")

    def prepare(self):
        self.sync_steps()
        if not self.steps:return
        chosen=self.layout()
        if chosen is None:
            # Show unassigned sheet and machine without inventing inventory.
            chosen=FingerLayout((),0.,0.)
        self.geometry=Geometry(self.session,self.steps,self.index,self.profile,chosen,prior_layouts=self.layouts)
        self.poses=cycle(self.geometry.start,self.geometry.target,self.profile.clamp_opening_mm,
                         self.collision_settings.step_deg)
        timing=self.timing
        self.stamps=timed_cycle(self.poses,timing.bend_rate,timing.return_rate,timing.clamp_rate)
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
        self.prepare();self.refresh_table();self.controls()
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

    def invalidate(self,index=None,prior=None):
        if index is None:
            self.reports.clear();self.rejected.clear()
        else:
            step=self.steps[index]
            key=step.operation_id
            if index:
                previous = self.steps[index-1].operation_id
                if getattr(self.reports.get(previous),"trajectory",None):
                    self.reports.pop(previous,None)
            # Only unfinished arcs retain the clamping side in timeline_state.
            if step.kind=="PREBEND" and (prior is None or prior.opposite!=self.layouts[key].opposite):
                discard_after((self.reports,self.rejected),self.steps,index)
            else:
                self.reports.pop(key,None);self.rejected.pop(key,None)
        self.reviewing=False
        self.dirty=True;self.geometry=None
        self.panel._set_task_result("Mesh","idle",tr("not_checked"))
        self.refresh_table()
        self.refresh_stations()

    def _apply_profile(self,name,profile):
        # A stock or machine setting change invalidates collision evidence,
        # not the operator's choice of punch. Preserve placements only for
        # the same model and layouts still valid under the updated profile.
        self.sync_steps()
        if (self.name,self.profile)==(name,profile):return
        pending=dict(self.pending)
        layouts={}
        for operation in self.steps:
            key=operation.operation_id
            row=self.layouts.get(key)
            if row is None:continue
            if profile.visual_model==self.profile.visual_model:
                try:
                    layouts[key]=validate_layout(profile,row,bend_length(self.session,operation.bend_id))
                    pending.pop(key,None)
                    continue
                except (ValueError,TypeError):pass
            pending[key]=row.tool
        self.name,self.profile=name,profile
        self.pending,self.layouts=pending,layouts
        self.invalidate();self.select(self.index);self.save(quiet=True)

    def assign(self,index,layout):
        from ..ui.operation_editor import remember
        remember(self.panel)
        self.pending.pop(self.steps[index].operation_id,None)
        prior=self.layouts.get(self.steps[index].operation_id)
        self.layouts[self.steps[index].operation_id]=layout
        if enabled():self.diagnostic("LAYOUT_APPLIED",layout=layout_data(layout))
        self.invalidate(index,prior)
        self.select(index)
        self.save(quiet=True)

    def refresh_stations(self):
        if self.panel._task_stack.currentWidget() is self.panel._page_tooling:
            self.punch_selector.reload()
        for page in getattr(self.panel,"_program_pages",()):
            if (getattr(page,"machine",None) is self and page.kind=="tool_stations" and page.isVisible()
                    and page.refresh is not None):
                page.refresh()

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
            from ..commands.operation_state import locks
            protected=locks(p)
            tree.setDragEnabled(not (editing or p.playing or self.busy))
            for i,op in enumerate(steps):
                item=tree.topLevelItem(i)
                flags=item.flags() & ~C.Qt.ItemIsDropEnabled
                editable=not (editing or p.playing or self.busy)
                item.setFlags(flags | C.Qt.ItemIsUserCheckable if editable else flags & ~C.Qt.ItemIsUserCheckable)
                shown=self.layouts.get(op.operation_id)
                opposite=bool(shown and shown.opposite)
                item.setCheckState(2,C.Qt.Checked if opposite else C.Qt.Unchecked)
                item.setToolTip(2,tr("folding_clamped_side")+" · "+tr("folding_opposite" if opposite else "folding_normal"))
                item.setData(0,C.Qt.UserRole,op.bend_id)
                item.setData(0,int(C.Qt.UserRole)+1,op.operation_id)
                layout=self.layouts.get(op.operation_id);report=self.reports.get(op.operation_id) or self.rejected.get(op.operation_id)
                cur=(self.pose.angle_deg if i==self.index and self.pose is not None else
                     op.target_angle_deg if i<self.index else self.session.controller.operation_start_deg(i))
                flat=self.session.local_bend_dimensions_mm.get(op.bend_id)
                missing=self.shortage(op.operation_id)
                note=tr("folding_finding_virtual_tooling") if layout and layout.virtual else ""
                if missing:note="⚠ "+tr("folding_finding_no_fingers")
                evaluation=status(report)
                if report and report.trajectory:
                    evaluation+=" · "+report.trajectory.summary()
                if op.operation_id in self.rejected:evaluation=tr("rejected")+" · "+evaluation
                if note:evaluation=note+" · "+evaluation
                vals=(str(i+1),op.operation_id,"",f"{op.target_angle_deg:+.1f}°",f"{cur:+.1f}°",
                      f"{flat:.2f}" if flat is not None else "—","",evaluation,"",""," + ".join(f"{n:g}" for n in layout.lengths_mm) if layout else "—")
                for col,val in enumerate(vals):item.setText(col,val)
                if op.operation_id in protected:item.setText(1,"🔒 "+op.operation_id)
                item.setText(12,layout.tool.name if layout and layout.tool else vals[10])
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
                if note:
                    tool.setToolTip(op.operation_id+" · "+note+"\n"+tool.toolTip())
                    tool.setText(("⚠ " if missing else "∞ ")+tool.text())
                action.setEnabled(editable);tool.setEnabled(editable)
                tool.setAccessibleName(op.operation_id+" · "+tr("punch")+" · "+tool.text())
                from ..ui.operation_checks import badge
                key=("idle" if report is None else "clear" if report.status=="SAMPLED_CLEAR" else
                     "collision" if report.status=="COLLISION" and op.operation_id not in self.rejected else "warning")
                if note and key!="collision":key="warning"
                icons=p.__dict__.setdefault("_operation_icons",{})
                if key not in icons:icons[key]=badge(self.gui,C,key)
                item.setIcon(1,icons[key])
                item.setToolTip(1,op.operation_id+" · "+vals[3]+" · "+vals[10]+"\n"+evaluation+"\n"+details(report,diagnostic=True))
                item.setToolTip(7,evaluation+"\n"+details(report,diagnostic=True))
                item.setToolTip(10,tool.toolTip() if layout or missing else tr("suggested_segment_layout_visual_only")+" · "+tr("apply")+" / "+tr("folding_auto"))
            if not editing and steps and len(tree.selectedItems())<2 and tree.currentItem() is not tree.topLevelItem(self.index):
                tree.setCurrentItem(tree.topLevelItem(self.index))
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
            if layout is None:
                self.refresh_table()
                return self.edit_layout(op.operation_id,opposite=opposite)
            changed=replace(layout,opposite=opposite)
            validated=validate_layout(self.profile,changed,bend_length(self.session,op.bend_id))
        except (ValueError,TypeError) as exc:
            self.refresh_table()
            return self.fail(exc)
        self.assign(index,validated)

    def edit_layout(self,operation,*,parent=None,opposite=None,browse=False):
        if self.panel.playing or self.busy or self.panel._manual_selection_enabled:return
        self.sync_steps()
        idx=next((i for i,op in enumerate(self.steps) if op.operation_id==operation),None)
        if idx is None:return
        from .stations import edit_station
        try:
            edit_station(self,idx,parent or self.panel,self.layouts.get(operation),opposite,browse=browse)
        except (ValueError,TypeError,OSError) as exc:self.fail(exc)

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
                              frame_visible=p.machine_preview_checkbox.isChecked(),
                              side_transparency=self.side_transparency,
                              tool_transparency=p._mesh_tool_transparency if self.reviewing else getattr(p,'_preview_tool_alpha',0))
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
            viewer.set_collision_boxes(self.review_bounds if self.reviewing else ())
            msg=tr("folding_phase_"+self.pose.phase.lower())+f" · {self.pose.angle_deg:+.1f}°"
            op=self.steps[self.index]
            msg+=" · "+(tr("rejected")+" · " if op.operation_id in self.rejected else "")+status(self.reports.get(op.operation_id) or self.rejected.get(op.operation_id))
            if self.geometry.layout.lengths_mm:
                msg+=" · "+" + ".join(f"{n:g}" for n in self.geometry.layout.lengths_mm)+" mm"
            if self.geometry.layout.virtual:msg+=" · "+tr("folding_finding_virtual_tooling")
            if self.layouts.get(op.operation_id)!=self.geometry.layout:
                msg+=" · "+tr("suggested_segment_layout_visual_only" if self.geometry.layout.lengths_mm else
                                    "folding_finding_no_fingers" if self.shortage(op.operation_id) else "folding_finding_unassigned")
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
        self.elapsed=pose_time(self.poses,self.stamps,self.pose) or 0.
        self.controls();self.render(force=True)

    def advance(self):
        if self.state!=PlaybackStatus.PLAYING:return
        now=monotonic();self.elapsed=min(self.stamps[-1],self.elapsed+min(.25,now-self.last_tick))
        self.last_tick=now;self.pose=interpolated_pose(self.poses,self.stamps,self.elapsed)
        hit=self._collision_pose(self.index)
        if hit is not None:
            report,finding=hit
            stop_at=pose_time(self.poses,self.stamps,finding.pose)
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
        self.elapsed=pose_time(self.poses,self.stamps,self.pose) or 0.
        self.review_bounds=()
        try:
            # Positive collision evidence already contains the exact Common
            # bounds. Do not highlight the intersection of full component
            # AABBs (which may be much bigger than the real penetration).
            box=finding.overlap_bbox_mm
            if box is None and finding.component:
                sheet,machine=self.geometry.at(self.pose)
                shapes=dict((*sheet,*machine))
                a,b=(shapes[name] for name in finding.component.split(" / "))
                if finding.volume_mm3>0:
                    from ..core.kinematics2d.native_collision_3d import _evaluate_common_volume
                    from .validation import _bbox_tuple
                    _,bound=_evaluate_common_volume(a,b,include_bbox=True)
                    box=_bbox_tuple(bound)
                elif finding.code=="FRAME_CONTACT":
                    lo=(max(a.BoundBox.XMin,b.BoundBox.XMin),max(a.BoundBox.YMin,b.BoundBox.YMin),max(a.BoundBox.ZMin,b.BoundBox.ZMin))
                    hi=(min(a.BoundBox.XMax,b.BoundBox.XMax),min(a.BoundBox.YMax,b.BoundBox.YMax),min(a.BoundBox.ZMax,b.BoundBox.ZMax))
                    if all(x<=y for x,y in zip(lo,hi)):box=(*lo,*hi)
            if box is not None:
                self.review_bounds=(dict(zip(("xmin","ymin","zmin","xmax","ymax","zmax"),box)),)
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
        if next_hit==len(hits):
            from ..ui.inspection import show_path_hits
            show_path_hits(self.panel,self.qt,{key:r.trajectory for key,r in self.reports.items()
                                               if r.trajectory and r.trajectory.hit})
        if next_hit>=len(hits):
            self.hit_index=-1;self.select(self.index);return
        i,(report,finding)=hits[next_hit]
        self.hit_index=next_hit;self._inspect_hit(i,report,finding)

    def check(self,automatic,all_steps=True,*,reference=False):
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
        started_at=perf_counter()
        from ..commands.operation_state import locks
        protected=locks(p)
        total=len(indices)
        from ..ui.mesh_preferences import trajectory_settings
        mode,lift=trajectory_settings()
        generation=(source_key(p),self.profile,self.collision_settings.step_deg,mode,lift,automatic)
        if generation!=getattr(self,"_review_generation",None):
            self.reports.clear();self.rejected.clear()
            self._review_generation=generation
        review=None
        if not automatic:
            from ..commands.review_cache import FoldReview
            review=FoldReview(self,indices,generation[:4],lift,reference=reference)
            review.start()
            indices=tuple(review.recheck)
        library_tools=()
        if automatic:
            try:library_tools=tuple(self.tool_library.read().values())
            except (ValueError,OSError) as exc:
                self.fail(exc);p._set_task_result("Mesh","warning",str(exc));return
        preview=dict(self.layouts)
        if automatic:
            from .priorities import load_weights
            weights=load_weights()
        for i in indices:
            key=self.steps[i].operation_id
            self.reports.pop(key,None);self.rejected.pop(key,None)
        self.reviewing=False;self.review_bounds=()
        self.busy=True;p._set_task_busy(True)
        p._set_playback_controls_enabled(False)
        p.operations.setEnabled(False);p._sequence_strip.setEnabled(False)
        progress=None;error=None;attempted=set();checkpoints={};numeric=None
        try:
            title=tr("auto_tooling" if automatic else "folding_check")
            if not automatic:
                from ..ui.operation_editor import label
                title+=" · "+label(mode.title())
                if reference:title+=" · "+label("Recheck without cache")
            progress=W.QProgressDialog(title,tr("cancel"),0,100,p)
            progress.setWindowModality(self.core.Qt.WindowModal);progress.setMinimumDuration(0)
            progress.setAutoClose(False);progress.setAutoReset(False)
            from ..core.kinematics2d.numeric_job import NumericJob
            from .numeric import FoldingWork
            settings=self.collision_settings
            steps = self.steps
            session = self.session
            expected = dict(self.layouts)
            last_event = monotonic()

            def unchanged():
                if (p.session is not session or p._folding_mode is not self or p._closing
                        or tuple(session.controller.operation_steps) != steps
                        or self.layouts != expected or generation != (source_key(p), self.profile, self.collision_settings.step_deg,*trajectory_settings(),automatic)):
                    raise ValueError(tr("part_sequence_or_tooling_has_changed"))

            def pulse():
                nonlocal last_event
                if monotonic()-last_event >= .025:
                    W.QApplication.processEvents()
                    last_event = monotonic()
                    unchanged()

            def cancelled():
                pulse()
                return progress.wasCanceled()

            numeric = NumericJob(pulse, progress.wasCanceled)
            work = FoldingWork(numeric)
            seconds=settings.seconds
            end=monotonic()+max(1.,seconds)
            if enabled():self.diagnostic("CHECK_STARTED",automatic=automatic,budget_s=seconds,sample_step_deg=settings.step_deg,
                                        operations=[self.steps[i].operation_id for i in indices])
            queue=deque(enumerate(indices))
            # The first pass remains fair, but a manual screen that yields at
            # its time slice is resumed, not restarted or marked final.
            # A bounded number of BRep continuations limits retained memory.
            max_live=12
            fractions={}
            auto_retry=False
            while queue:
                # After the first fair pass, finish the most advanced
                # suspended screens with the remaining GLOBAL budget. An
                # endless division of dwindling slices can leave every
                # expensive bend partially checked despite spare time.
                finishing=not automatic and len(attempted)==len(indices)
                if finishing:
                    def remaining(row):
                        k=self.steps[row[1]].operation_id
                        job=checkpoints.get(k)
                        return (job is not None, fractions.get(k,0.))
                    queue=deque(sorted(queue,key=remaining,reverse=True))
                ordinal,i=queue.popleft()
                op=self.steps[i]; key=op.operation_id
                now=monotonic()
                if progress.wasCanceled() or now>=end:
                    code="CANCELLED" if progress.wasCanceled() else "TIME_LIMIT"
                    target=self.rejected if automatic else self.reports
                    prior=target.get(key)
                    target[key]=replace(prior,status=code) if prior else Report(code)
                    if enabled():self.diagnostic("CHECK_OPERATION_SKIPPED",operation_id=key,reason=code)
                    continue
                operation_end=end if finishing else min(end,now+max(.25,(end-now)/(len(queue)+1)))
                progress.setLabelText(title+" · "+key)
                def update(n,total):
                    fractions[key]=max(fractions.get(key,0.),n/max(1,total))
                    progress.setValue(min(99,round(100*sum(fractions.values())/len(indices))))
                    W.QApplication.processEvents()
                attempted.add(key)
                if finishing and enabled():
                    self.diagnostic("CHECK_RESUMED",operation_id=key,samples=self.reports.get(key,Report("")).samples)
                if automatic and key in protected:
                    # Never substitute a different punch or forming side.
                    layout=self.layouts.get(key)
                    self.reports[key]=(screen(self.session,self.steps,i,self.profile,layout,
                        deadline=operation_end,cancelled=cancelled,progress=update,work=work,
                        prior_layouts=self.layouts,diagnose_geometry=True,step_deg=settings.step_deg)
                        if layout else Report("BLOCKED",(Finding("UNASSIGNED"),)))
                    fractions[key]=1.
                    continue
                if automatic:
                    layout,report=auto_layout(self.session,self.steps,i,self.profile,virtual=self.virtual,
                        seconds=max(.01,operation_end-monotonic()),cancelled=cancelled,progress=update,work=work,prior_layouts=self.layouts,
                        tools=library_tools,weights=weights,step_deg=settings.step_deg)
                    unchanged()
                    if progress.wasCanceled():
                        layout,report = None,Report("CANCELLED")
                    if layout is None:
                        self.reports.pop(key,None);self.rejected[key]=report
                        if enabled():self.diagnostic("CHECK_OPERATION_RESULT",operation_id=key,report=report_data(report),applied=False)
                    else:
                        changed=layout!=self.layouts.get(key)
                        if changed:
                            for later in self.steps[i:]:
                                self.reports.pop(later.operation_id,None)
                                self.rejected.pop(later.operation_id,None)
                            self.pending.pop(key,None)
                            self.layouts[key]=layout;expected[key]=layout;self.dirty=True
                            if auto_retry:
                                # Earlier forming sides can change subsequent
                                # pre-bend geometry. Recheck the entire affected
                                # suffix, never leave stale later verdicts.
                                queue=deque((j,k) for j,k in enumerate(indices) if k>i)
                        self.rejected.pop(key,None)
                        self.reports[key]=report
                        if enabled():self.diagnostic("CHECK_OPERATION_RESULT",operation_id=key,report=report_data(report),
                                                    layout=layout_data(layout),applied=True)
                    if report.status!="TIME_LIMIT":fractions[key]=1.
                    if not queue and not auto_retry and monotonic()<end and not progress.wasCanceled():
                        auto_retry=True
                        queue=deque((j,k) for j,k in enumerate(indices)
                                    if self.rejected.get(self.steps[k].operation_id,Report("")).status=="TIME_LIMIT")
                        if queue and enabled():self.diagnostic("CHECK_RETRY",operations=[self.steps[k].operation_id for _,k in queue])
                    continue
                layout=preview.get(key)
                if layout is None:
                    code="NO_FINGERS" if key in self.pending else "UNASSIGNED"
                    report=Report("BLOCKED",(Finding(code),))
                else:
                    job=checkpoints.get(key)
                    if job is None and len(checkpoints)<max_live:
                        job=checkpoints[key]=ScreenCheckpoint()
                    report=screen(self.session,self.steps,i,self.profile,layout,
                        deadline=operation_end,cancelled=cancelled,progress=update,work=work,
                        prior_layouts=preview,diagnose_geometry=True,checkpoint=job,step_deg=settings.step_deg,
                        mode=mode,reuse_static=not reference)
                    if report.status=="TIME_LIMIT" and monotonic()<end and not progress.wasCanceled():
                        if job is not None and job.iterator is not None:
                            queue.append((ordinal,i))
                            if enabled():self.diagnostic("CHECK_YIELDED",operation_id=key,samples=report.samples)
                        # If the bounded continuation pool is full, retry
                        # after another operation frees a slot, if time allows.
                        elif job is None:
                            queue.append((ordinal,i))
                    else:
                        saved=checkpoints.pop(key,None)
                        if saved is not None:saved.close()
                if report.status!="TIME_LIMIT":fractions[key]=1.
                self.reports[key]=report
                if enabled():self.diagnostic("CHECK_OPERATION_RESULT",operation_id=key,report=report_data(report),
                                            layout=layout_data(layout),applied=layout is not None and self.layouts.get(key)==layout)
            unchanged()
            if review:review.capture()
            if review and review.passages and mode in ("extended","diagnostic"):
                from ..commands.path_review import fold_review
                progress.setRange(0,0)
                progress.setLabelText(title+" · "+label("Transfer"))
                fold_review(p,review.passages,self.reports,lift,cancelled,end)
                unchanged()
        except Exception as exc:
            self.reports.clear();self.rejected.clear()
            error=str(exc);self.fail(exc)
            for i in indices:
                key=self.steps[i].operation_id
                if key not in self.reports and key not in self.rejected:
                    (self.rejected if automatic else self.reports)[key]=Report("UNVERIFIED",(Finding("GEOMETRY_UNVERIFIED"),))
        finally:
            if numeric is not None:numeric.close()
            for job in checkpoints.values():job.close()
            if progress is not None:progress.close()
            self.busy=False;p._set_task_busy(False);p._set_playback_controls_enabled(True)
            p.operations.setEnabled(True);p._sequence_strip.setEnabled(True)
            try:self.select(self.index,render=False)
            except Exception as exc:
                error=error or str(exc);self.fail(exc)
            metrics(p,"Folding",started_at,total,total-len(indices),reference=reference,
                    links=len(review.final) if review and mode in ("extended","diagnostic") else 0)
            try:verify_source(p)
            except ValueError as exc:
                self.reports.clear();self.rejected.clear();error=str(exc)
            if error:
                self._fold_reviews={}
            elif review:
                review.commit()
            reports={**self.reports,**self.rejected}
            complete=not error and len(self.reports)==len(self.steps) and all(r.status=="SAMPLED_CLEAR" for r in self.reports.values())
            rows=[]
            for op in self.steps:
                report=reports.get(op.operation_id)
                row=op.operation_id+" · "+status(report)
                if self.virtual and op.operation_id in self.layouts:row+=" · "+tr("folding_finding_virtual_tooling")
                if report and report.findings:
                    finding=next((f for f in report.findings if f.code in ("COLLISION","FRAME_CONTACT","GEOMETRY_UNVERIFIED","NO_FINGERS","LAYOUT_INVALID","GRIP_LIMIT","FLANGE_LIMIT","ANGLE_LIMIT","RADIUS_LIMIT","THICKNESS_LIMIT","PREBEND_SIDE","PREVIEW_LAYOUT")),report.findings[0])
                    if finding.code!="VIRTUAL_TOOLING":row+=" · "+details(Report(report.status,(finding,),report.samples))
                if report and report.trajectory:
                    row+=" · "+report.trajectory.summary()
                rows.append(row)
            summary="\n".join(rows)
            if error:summary="⚠ "+error+"\n"+summary
            elif not complete:summary="⚠ "+summary
            p._set_task_result("Mesh","done" if complete else "warning",summary,
                               "\n".join(details(r) for r in reports.values()),
                               "\n\n".join(k+" · "+details(r,diagnostic=True)
                                               for k,r in reports.items() if r is not None))
            if review and not error and mode in ("extended","diagnostic") and any(
                    r.trajectory or r.status=="COLLISION" for r in self.reports.values()):
                self.dirty=True
            if self.dirty:
                if not self.save(quiet=True) and self.dirty:summary+="\n"+tr("folding_preserved")
            # Leave an existing Tasks page alone. If it was closed, present
            # the already existing simulation page rather than another menu.
            if p._native_task_panel is None:self.show_simulation()
            else:self.render(force=True)
            self.refresh_stations()
            p.status.setText(summary)
            if enabled():self.diagnostic("CHECK_FINISHED",elapsed_s=monotonic()-started,automatic=automatic,
                                        complete=complete,error=error,attempted=len(attempted),
                                        results={k:report_data(v) for k,v in reports.items()})
            if self._pending_preview_preferences is not None:
                self.apply_preview_preferences(*self._pending_preview_preferences)
            if self._pending_collision_preferences is not None:
                self.apply_collision_preferences(self._pending_collision_preferences)

    def save(self,quiet=False):
        try:
            if self.panel._manual_selection_enabled:return False
            if self.protected_snapshot:
                if quiet:return False
                box=self.qt.QMessageBox
                if box.question(self.panel,tr("folding_title"),tr("folding_preserved")+"\n"+tr("apply")+"?",box.Yes|box.No,box.No)!=box.Yes:return False
                # Keep protection until a complete verified transaction
                # succeeds; a failed explicit Save must not unlock autosave.
            self.sync_steps()
            from ..commands.collision_identity import verify_source
            verify_source(self.panel)
            stage(self.obj,self.session,Folding(self).program())
            self.dirty=False
            self.protected_snapshot=False
            self.panel._folding_recovery=None
            if enabled():self.diagnostic("FCSTD_SAVED",embedded=True,disk_write=False,document=self.panel._smbs_document_name,layouts=list(self.layouts))
            if not quiet:self.panel.status.setText(tr("folding_saved"))
            return True
        except (ValueError,RuntimeError,OSError,AttributeError) as exc:self.fail(exc);return False

    def apply_program(self,program):
        # Shared import/raw-editor path. A failed stage leaves both the
        # visible setup and the prior native snapshot intact.
        if self.protected_snapshot:raise ValueError(tr("folding_preserved"))
        previous=Folding(self).program()
        reports,rejected,dirty_state=dict(self.reports),dict(self.rejected),self.dirty
        try:
            self.restore(program);self.invalidate();self.select(self.index)
            if not self.save(quiet=True):raise ValueError(tr("folding_preserved"))
        except (ValueError,RuntimeError,OSError,TypeError):
            self.restore(previous)
            self.reports,self.rejected,self.dirty=reports,rejected,dirty_state
            self.select(self.index)
            raise

    def load(self):
        path,_=self.qt.QFileDialog.getOpenFileName(self.panel,tr("folding_import_bcode"),"","B-Code (*.bcode *.json)")
        if not path:return
        try:
            self.apply_program(import_file(path,self.session))
            if enabled():self.diagnostic("BCODE_IMPORTED",file=path,layouts=list(self.layouts))
        except (RuntimeError,ValueError,OSError) as exc:self.fail(exc)

    def export_bcode(self):
        path,_=self.qt.QFileDialog.getSaveFileName(self.panel,tr("folding_export_bcode"),"folding.bcode","B-Code (*.bcode)")
        if path:
            try:
                from ..commands.collision_identity import verify_source
                verify_source(self.panel)
                export_file(path,Folding(self).program())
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
        host=getattr(p,"_program_window",None)
        if host is not None and host.isVisible():host.close()
        for key in ("folding_pdf_export","tooling_priorities"):
            dialog=getattr(p,"_task_dialogs",{}).get(key)
            if dialog is not None and p._qt_is_valid(dialog):dialog.reject()
        p._tooling_forms.setCurrentWidget(p._tooling_form_widget)
        p._tooling_forms.removeWidget(self.tooling_form_widget)
        self.tooling_form_widget.hide()
        self.tooling_form_widget.deleteLater()
        p._machine_preview_options.removeWidget(self.side_transparency_row)
        self.side_transparency_row.hide()
        self.side_transparency_row.setParent(None)
        self.side_transparency_row.deleteLater()
        p._cnc_tooling_card.show()
        for page in getattr(p,"_program_pages",()):
            if getattr(page,"machine",None) is self:page.reset_session()
        p._folding_mode=None;p._machine_mode="cnc"
        p._task_page_titles[p._page_simulation]=tr("simulation")+" · "+tr("cnc_brake")
        self.scene.clear();p._preview_3d.clear_preview()
        p.operations._folding_columns=False
        for col,(text,tip) in self.original_headers.items():
            p.operations.headerItem().setText(col,text)
            p.operations.headerItem().setToolTip(col,tip)
        p.operations._fit_columns()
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
