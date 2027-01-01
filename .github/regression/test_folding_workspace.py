"""One real BendSeq control surface for CNC and folding modes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from freecad.bendseq import workbench as wb
from freecad.bendseq.folding_brake.kinematics import Pose,cycle
from freecad.bendseq.ui.localization import tr
from freecad.bendseq.folding_brake.workspace import timed_cycle,interpolated_pose


class FoldingWorkspaceTests(TestCase):
    def test_machine_selection_gate_and_localization(self):
        for command in wb._PART_ACTIONS:
            self.assertFalse(wb._part_command_active(command,None))
            self.assertEqual(wb._part_command_active(command,SimpleNamespace(_machine_mode=None)),
                             command in wb._MACHINE_SELECTORS)
            self.assertTrue(wb._part_command_active(command,SimpleNamespace(_machine_mode="cnc")))
            self.assertEqual(wb._part_command_active(command,SimpleNamespace(_machine_mode="folding")),
                             command not in wb._PRESS_ONLY)
        from freecad.bendseq.ui.localization import tr,_SUPPORTED
        for lang in _SUPPORTED:
            for key in ("cnc_brake","choose_bending_machine","folding_tip"):
                self.assertNotEqual(tr(key,language=lang),key)

    def test_interpolation_preserves_native_cycle_endpoints(self):
        for start,target in ((0.,90.),(-30.,-90.),(25.,65.)):
            path=cycle(start,target,46.)
            stamps=timed_cycle(path,90.)
            self.assertEqual(interpolated_pose(path,stamps,stamps[-1]),path[-1])
            for i,(a,b) in enumerate(zip(path,path[1:])):
                middle=interpolated_pose(path,stamps,(stamps[i]+stamps[i+1])/2)
                for key in ("angle_deg","leaf_angle_deg","clamp_lift_mm"):
                    self.assertAlmostEqual(getattr(middle,key),(getattr(a,key)+getattr(b,key))/2)
                self.assertEqual(middle.phase,b.phase)
                self.assertGreaterEqual(middle.leaf_angle_deg,0.)

    def test_profile_changes_keep_valid_layouts_or_pending_punches(self):
        from dataclasses import replace
        from unittest.mock import Mock
        from test_folding_brake import session
        from freecad.bendseq.folding_brake.workspace import FoldingWorkspace
        from freecad.bendseq.folding_brake.models.reference import profile
        from freecad.bendseq.folding_brake.profile import FoldingProfile,FingerStock
        from freecad.bendseq.folding_brake.segments import candidates
        from freecad.bendseq.folding_brake.tool_library import create_tool
        s=session();p=profile();steps=s.controller.operation_steps
        tool=create_tool("Native",(FingerStock(100,1),),section="reference")
        layout=next(candidates(p,100.,tool=tool))
        mode=SimpleNamespace(name="A",profile=p,session=s,steps=steps,index=0,
            pending={},layouts={"B01":layout},sync_steps=Mock(),invalidate=Mock(),
            select=Mock(),save=Mock())
        FoldingWorkspace._apply_profile(mode,"B",replace(p,clamp_opening_mm=45.))
        self.assertEqual(mode.layouts,{"B01":layout});self.assertFalse(mode.pending)
        mode.invalidate.assert_called_once()
        FoldingWorkspace._apply_profile(mode,"Generic",FoldingProfile())
        self.assertFalse(mode.layouts);self.assertEqual(mode.pending,{"B01":tool})
        self.assertEqual(mode.invalidate.call_count,2)
        # Applying the same profile does not discard state or save again.
        FoldingWorkspace._apply_profile(mode,"Generic",FoldingProfile())
        self.assertEqual(mode.invalidate.call_count,2)

    def test_native_collision_cache_matches_uncached_machine(self):
        try:import FreeCAD,Part
        except ImportError:self.skipTest("Native OCC unavailable")
        from test_folding_brake import session
        from freecad.bendseq.folding_brake.geometry import Geometry,machine_shapes
        from freecad.bendseq.folding_brake.models.reference import profile
        from freecad.bendseq.folding_brake.segments import candidates
        s=session(native=True);p=profile();layout=next(candidates(p,100))
        g=Geometry(s,s.controller.operation_steps,0,p,layout)
        for pose in (Pose("CLAMP",0,0,46),Pose("CLAMP",0,0,0),Pose("FOLD",45,45,0),Pose("FOLD",90,90,0),Pose("RELEASE",90,0,46)):
            _,cached=g.at(pose)
            raw=machine_shapes(p,layout,g.thickness,pose)
            for (name,a),(other,b) in zip(cached,raw):
                self.assertEqual(name,other)
                self.assertAlmostEqual(a.Volume,b.Volume,places=5)
                for field in ("XMin","XMax","YMin","YMax","ZMin","ZMax"):
                    self.assertAlmostEqual(getattr(a.BoundBox,field),getattr(b.BoundBox,field),places=6)

    def test_native_shared_controls_scene_and_persistence(self):
        try:
            import FreeCAD as App,Part
            from pivy import coin
            from freecad.bendseq.commands.workspace_runtime import _qt
            C,G,W=_qt()
        except (ImportError,OSError):self.skipTest("Native FreeCAD Qt/Coin unavailable")
        app=W.QApplication.instance()
        if app is None:self.skipTest("Qt host unavailable")
        from freecad.bendseq.commands.pressbrake_2d import _PreviewPanel
        from freecad.bendseq.commands.machine_profile_catalog import Catalogue
        from freecad.bendseq.integration.dxf_manual import build_session
        from freecad.bendseq.folding_brake.workspace import FoldingWorkspace
        from freecad.bendseq.folding_brake.geometry import Geometry
        from freecad.bendseq.folding_brake.command import CNCBrakeCommand,machine_ready
        from freecad.bendseq.commands import workspace_commands
        lines=[((0,0),(240,0)),((240,0),(240,100)),((240,100),(0,100)),((0,100),(0,0)),((60,0),(60,100)),((150,0),(150,100))]
        s=build_session("Example",lines,{4:90,5:-90},1.5,2.,.4)
        doc=App.newDocument("FoldIntegratedTest")
        panel=_PreviewPanel();viewer=panel._preview_3d
        if not viewer._available:
            panel.deleteLater();App.closeDocument(doc.Name);self.skipTest("Coin3D unavailable")
        panel.session=s;panel._activated_unfold=doc.addObject("Part::Feature","Unfold")
        panel._smbs_document_name=doc.Name;panel._simulation_source=(doc.Name,panel._activated_unfold.Name)
        panel._machine_mode=None;machine_ready(panel,False)
        self.assertFalse(panel.play_btn.isEnabled())
        timer=panel.timer;tree=panel.operations
        def controls(p,tab=None):
            if tab is not None:p._task_stack.setCurrentIndex(tab)
        try:
            with TemporaryDirectory() as folder,patch.object(viewer,"attach_document"),patch.object(viewer,"show_view"),\
                 patch.object(viewer,"reset_camera"),patch("freecad.bendseq.commands.workspace_windows.show_workspace_controls",side_effect=controls):
                mode=FoldingWorkspace(panel,C,G,W,Catalogue(Path(folder)/"profiles.json",folding=True))
                mode.start();machine_ready(panel,True)
                self.assertIs(panel._preview_3d,viewer);self.assertIs(panel.operations,tree);self.assertIs(panel.timer,timer)
                self.assertEqual(panel._machine_mode,"folding")
                self.assertIs(mode.library_button,panel.tool_library_btn)
                self.assertIs(panel._tooling_forms.currentWidget(),mode.tooling_form_widget)
                self.assertIs(mode.punch_selector.parentWidget(),mode.tooling_form_widget)
                self.assertGreaterEqual(panel._machine_preview_options.indexOf(mode.side_transparency_row),0)

                self.assertEqual(tree.topLevelItemCount(),2)
                self.assertEqual(panel._task_stack.currentWidget(),panel._page_simulation)
                self.assertTrue(panel.play_btn.isEnabled())
                from freecad.bendseq.folding_brake.validation import Report
                from freecad.bendseq.folding_brake.tool_library import ToolLibrary,create_tool
                from freecad.bendseq.folding_brake.profile import FingerStock
                from freecad.bendseq.folding_brake.stations import station_page
                mode.tool_library=ToolLibrary(Path(folder)/"library.json")
                tool=create_tool("Short",(FingerStock(50,1),))
                mode.tool_library.save(tool)
                mode.show_tooling()
                selector=mode.punch_selector
                with patch("freecad.bendseq.commands.collision_identity.verify_source"):
                    selector.choose(selector.profiles.index(tool))
                    self.assertFalse(mode.layouts)
                    self.assertEqual(len(mode.pending),2)
                    for i,op in enumerate(mode.steps):
                        self.assertIn(op.operation_id,panel.status.text())
                        self.assertIn(tr("folding_finding_no_fingers"),tree.topLevelItem(i).text(7))
                    mode.ignore_quantity.click()
                    self.assertTrue(mode.virtual)
                    self.assertFalse(mode.pending)
                    self.assertTrue(all(row.virtual for row in mode.layouts.values()))
                    page=station_page(mode,panel)
                    self.assertIsNone(page.findChild(W.QLineEdit,"SMBS_FoldingMaterial"))
                    self.assertIn(tr("folding_finding_virtual_tooling"),page.findChild(W.QListWidget,"SMBS_FoldingStationRows").item(0).toolTip())
                    page.deleteLater()
                    mode.ignore_quantity.click()
                    self.assertFalse(mode.virtual)
                    self.assertEqual(len(mode.pending),2)
                    # Save additional stock and close, without pressing Use or
                    # selecting a different profile to force the old UI to reload.
                    from freecad.bendseq.folding_brake import tool_library_task, stations
                    from freecad.bendseq.folding_brake.storage import read
                    from freecad.bendseq.folding_brake.program import bound
                    from dataclasses import replace
                    def save_quantity(dialog):
                        if dialog.objectName()=="SMBS_FoldingToolLibrary":
                            dialog.findChild(W.QPushButton,"SMBS_FoldingToolSegments").click()
                            dialog.reject()
                        else:
                            table=dialog.findChild(W.QTableWidget,"SMBS_FoldingToolStock")
                            table.cellWidget(0,1).setValue(2)
                            dialog.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.Save).click()
                    with patch.object(tool_library_task,"_exec",side_effect=save_quantity):
                        mode.library_button.click()
                    self.assertFalse(mode.pending)
                    self.assertEqual(len(mode.layouts),2)
                    self.assertTrue(all(row.lengths_mm==(50,50) for row in mode.layouts.values()))
                    self.assertEqual(bound(s,read(panel._activated_unfold,s))[1],mode.layouts)
                    self.assertIn("50 + 50 mm",panel._coin_frame_status.text())
                    # Both modes borrow the very same program window, tabs,
                    # sequence strip and viewer. The folding adapter alone
                    # supplies the B-Code and station data.
                    from freecad.bendseq.ui.program_window import open_program,draft_notice
                    from freecad.bendseq.bcode import loads
                    original_view_index=panel._viewer_tabs.indexOf(viewer)
                    open_program(panel,C,G,W)
                    host=panel._program_window
                    tabs=panel._viewer_tabs
                    station_page_common,code_page=panel._program_pages
                    self.assertEqual(tabs.indexOf(viewer),original_view_index)
                    self.assertGreaterEqual(tabs.indexOf(station_page_common),0)
                    self.assertGreaterEqual(tabs.indexOf(code_page),0)
                    tabs.setCurrentWidget(station_page_common)
                    self.assertIs(station_page_common.machine,mode)
                    self.assertIsNotNone(station_page_common.findChild(W.QListWidget,"SMBS_FoldingStationRows"))
                    # The graphical station editor now lives in the program
                    # page instead of requiring a second window/modal.
                    editor=station_page_common.findChild(W.QWidget,"SMBS_FoldingStationEditor")
                    self.assertIsNotNone(editor)
                    self.assertFalse(isinstance(editor,W.QDialog))
                    field=editor.findChild(W.QDoubleSpinBox,"SMBS_StationStart")
                    initial=mode.layouts[mode.steps[mode.index].operation_id]
                    field.setValue(initial.start_x_mm+1)
                    self.assertTrue(station_page_common.dirty)
                    self.assertEqual(mode.layouts[mode.steps[mode.index].operation_id],initial)
                    editor.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.Cancel).click()
                    self.assertFalse(station_page_common.dirty)
                    self.assertEqual(mode.layouts[mode.steps[mode.index].operation_id],initial)
                    editor=station_page_common.findChild(W.QWidget,"SMBS_FoldingStationEditor")
                    # Cancel retires the prior editor with deleteLater.
                    app.processEvents()
                    editor=next(w for w in station_page_common.findChildren(W.QWidget)
                                if w.objectName()=="SMBS_FoldingStationEditor" and not w.isHidden())
                    row_x=editor.findChild(W.QDoubleSpinBox,"SMBS_StationStart")
                    part_x=editor.findChild(W.QDoubleSpinBox,"SMBS_StationPart")
                    row_x.setValue(initial.start_x_mm+2)
                    part_x.setValue(initial.part_x_mm+2)
                    editor.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.Apply).click()
                    self.assertFalse(station_page_common.dirty)
                    self.assertAlmostEqual(mode.layouts[mode.steps[mode.index].operation_id].part_x_mm,initial.part_x_mm+2)
                    mode.assign(mode.index,initial)
                    tabs.setCurrentWidget(code_page)
                    self.assertIs(code_page.machine,mode)
                    raw=code_page.findChild(W.QPlainTextEdit,"BCode_folding_raw")
                    self.assertIsNotNone(raw)
                    self.assertIn("folding_brake",loads(raw.toPlainText()).options)
                    self.assertEqual(len(loads(raw.toPlainText()).operations),2)
                    prior=mode.layouts.copy()
                    raw.setPlainText("invalid")
                    self.assertTrue(draft_notice(panel))
                    apply_button=next(b for b in code_page.findChildren(W.QPushButton) if b.text()==tr("apply"))
                    apply_button.click()
                    self.assertEqual(mode.layouts,prior)
                    self.assertTrue(code_page.dirty)
                    code_page.refresh()
                    self.assertFalse(draft_notice(panel))
                    host.close()
                    self.assertEqual(mode.layouts,prior)

                    first,second=[op.operation_id for op in mode.steps]
                    mode.assign(0,replace(mode.layouts[first],part_x_mm=10.,start_x_mm=-40.))
                    previous=mode.layouts[second]
                    def save_length(dialog):
                        if dialog.objectName()=="SMBS_FoldingToolLibrary":
                            dialog.findChild(W.QPushButton,"SMBS_FoldingToolSegments").click()
                            dialog.reject()
                        else:
                            dialog.findChild(W.QPushButton,"SMBS_FoldingToolAddStock").click()
                            dialog.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.Save).click()
                    def apply_station(dialog):
                        dialog.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.Apply).click()
                    with patch.object(tool_library_task,"_exec",side_effect=save_length), \
                         patch.object(stations,"_exec",side_effect=apply_station):
                        mode.edit_layout(first,browse=True)
                    self.assertEqual(mode.layouts[first].tool.stock[-1],FingerStock(25.,1))
                    self.assertEqual(mode.layouts[first].part_x_mm,10.)
                    self.assertEqual(mode.layouts[first].lengths_mm,(50,50))
                    self.assertEqual(mode.layouts[second],previous)
                    selector.choose(0)
                self.assertEqual(len(mode.layouts),2)
                self.assertNotIn("MATERIAL",panel._activated_unfold.BendSeqFoldingBCode)
                mode.show_simulation()
                with patch("freecad.bendseq.commands.collision_identity.verify_source"),\
                     patch("freecad.bendseq.folding_brake.workspace.screen",return_value=Report("SAMPLED_CLEAR",(),45)) as screen:
                    panel._run_mesh_sequence_check()
                self.assertEqual(screen.call_count,2)
                self.assertTrue(all(call.kwargs["diagnose_geometry"] for call in screen.call_args_list))
                self.assertEqual(len(mode.reports),2)
                from freecad.bendseq.ui.operation_editor import editor
                from freecad.bendseq.commands.operation_state import locks
                from freecad.bendseq.commands.transfer_review import endpoint,legs
                first,second=[op.operation_id for op in mode.steps]
                self.assertTrue(tree.dragEnabled())
                self.assertEqual(tree.selectionMode(),W.QAbstractItemView.ExtendedSelection)
                self.assertEqual(tree.columnCount(),14)
                tree.expanded_fields=True
                tree._fit_columns()
                self.assertFalse(tree.isColumnHidden(12))
                tree.expanded_fields=False
                tree._fit_columns()
                history=editor(panel)
                saved=dict(mode.layouts)
                with patch("freecad.bendseq.commands.collision_identity.verify_source"):
                    start,end=endpoint(panel,0,True),endpoint(panel,1,False)
                    self.assertEqual(len(list(legs(start,end,1.))),5)
                    mode.assign(0,replace(saved[first],part_x_mm=5.,start_x_mm=-45.))
                    self.assertEqual(set(mode.reports),{second})
                    with patch("freecad.bendseq.folding_brake.workspace.screen",return_value=Report("SAMPLED_CLEAR",(),45)) as fresh:
                        panel._run_mesh_sequence_check()
                        self.assertEqual(fresh.call_count,1)
                        self.assertEqual(fresh.call_args.args[2],0)
                    history.move(False)
                    self.assertEqual(mode.layouts,saved)
                    history.move(True)
                    self.assertEqual(mode.layouts[first].part_x_mm,5.)
                    history.move(False)
                    history.copy_from(first)
                    history.paste({second})
                    self.assertEqual(mode.layouts[second],saved[first])
                    history.move(False)
                    self.assertEqual(mode.layouts,saved)
                    locks(panel).update((first,second))
                    with patch("freecad.bendseq.folding_brake.workspace.auto_layout") as select, \
                         patch("freecad.bendseq.folding_brake.workspace.screen",return_value=Report("SAMPLED_CLEAR",(),45)) as check:
                        mode.check(True)
                        select.assert_not_called()
                        self.assertEqual(check.call_count,2)
                    locks(panel).clear()
                self.assertIs(panel._task_stack.currentWidget(),panel._page_simulation)
                from freecad.bendseq.folding_brake.preferences import SimulationSettings,CollisionSettings
                original_timing,original_collision=mode.timing,mode.collision_settings
                base_cnc_config=panel.cycle_config
                old_layouts=dict(mode.layouts)
                original_side=mode.side_transparency
                panel.slider.setValue(350)
                pose=mode.pose
                scene=mode.scene.key
                mode.apply_preview_preferences(SimulationSettings(180.,180.,120.),22)
                self.assertEqual(mode.pose,pose)
                self.assertEqual(mode.side_transparency_slider.value(),22)
                self.assertEqual(mode.scene.key,scene)
                self.assertEqual(panel.cycle_config,base_cnc_config)
                # Review transparency acts on the existing tool nodes.
                self.assertTrue(mode.scene.tool_nodes)
                mode.scene.set_view_options(True,22,65)
                for _,material in mode.scene.tool_nodes:
                    self.assertAlmostEqual(material.transparency.getValues()[0],.65,places=5)
                mode.scene.set_view_options(True,22,0)
                for _,material in mode.scene.tool_nodes:
                    self.assertAlmostEqual(material.transparency.getValues()[0],0.,places=5)
                mode.apply_preview_preferences(original_timing,original_side)
                mode.apply_collision_preferences(CollisionSettings(70,2.))
                self.assertEqual(mode.layouts,old_layouts)
                self.assertFalse(mode.reports)
                with patch("freecad.bendseq.commands.collision_identity.verify_source"),\
                     patch("freecad.bendseq.folding_brake.workspace.screen",return_value=Report("SAMPLED_CLEAR",(),45)) as screen:
                    panel._run_mesh_sequence_check()
                self.assertEqual(screen.call_count,2)
                self.assertTrue(all(call.kwargs["step_deg"]==2. for call in screen.call_args_list))
                mode.apply_collision_preferences(original_collision)
                with patch("freecad.bendseq.commands.collision_identity.verify_source"),\
                     patch("freecad.bendseq.folding_brake.workspace.screen",return_value=Report("SAMPLED_CLEAR",(),45)):
                    panel._run_mesh_sequence_check()
                self.assertEqual(mode.layouts,old_layouts)
                # The previous layout is restored, with evidence in its existing tooltip.
                from freecad.bendseq.folding_brake.validation import Finding,TrialSummary
                self.assertIsNone(panel._page_simulation.findChild(W.QLabel,"SMBS_FoldingSelectedResult"))
                self.assertIsNone(panel._page_tooling.findChild(W.QLabel,"SMBS_FoldingSelectedResult"))
                op=mode.steps[mode.index]
                old_report=mode.reports[op.operation_id]
                normal=Finding("FLANGE_LIMIT",available_mm=7.5,required_mm=10.)
                opposite=Finding("GRIP_LIMIT",available_mm=7.5,required_mm=12.)
                mode.reports.pop(op.operation_id)
                mode.rejected[op.operation_id]=Report("BLOCKED",(opposite,),0,(
                    TrialSummary("Test punch",False,(100.,),"BLOCKED",(normal,),0,True),
                    TrialSummary("Test punch",True,(100.,),"BLOCKED",(opposite,),0,True)))
                mode.refresh_table()
                tooltip=panel.operations.topLevelItem(mode.index).toolTip(7)
                self.assertIn("7.50 < 10.00",tooltip)
                self.assertIn("7.50 < 12.00",tooltip)
                mode.rejected.clear();mode.reports[op.operation_id]=old_report
                mode.refresh_table()
                panel._manual_selection_enabled=True
                try:
                    panel._run_mesh_sequence_check()
                    self.assertIn(tr("auto_tooling_order"),panel.status.text())
                finally:panel._manual_selection_enabled=False
                mode.show_simulation()
                original_scene=mode.scene.key
                with patch.object(Geometry,"at",side_effect=AssertionError("OCC on a visual frame")):
                    for angle in (0.,15.,45.,70.,90.):
                        signed=angle if mode.geometry.target>0 else -angle
                        mode.pose=Pose("FOLD",signed,angle,0.)
                        self.assertTrue(mode.render(force=True),panel.status.text())
                self.assertEqual(mode.scene.key,original_scene)
                panel.slider.setValue(500);self.assertGreater(mode.elapsed,0)
                panel.next_step();self.assertEqual(mode.index,1)
                panel.previous_step();self.assertEqual(mode.index,0)
                self.assertTrue(mode.layouts)
                self.assertTrue(panel._activated_unfold.BendSeqFoldingBCode)
                with patch("freecad.bendseq.commands.collision_identity.verify_source"),\
                     patch("freecad.bendseq.folding_brake.workspace.screen",side_effect=RuntimeError("test solver failure")):
                    # A normal repeat must reuse the two unchanged rows.
                    panel._run_mesh_sequence_check()
                    self.assertNotIn("test solver failure",panel.status.text())
                    # The control entry must reach the solver even when warm.
                    panel._run_mesh_sequence_check(reference=True)
                self.assertIn("test solver failure",panel.status.text())
                self.assertFalse(mode.busy)
                self.assertFalse(panel._task_progress_busy)
                mode.reports.clear()
                panel.play_all();self.assertTrue(timer.isActive())
                panel.pause();self.assertFalse(timer.isActive())
                # A confirmed sample must stop the shared playback at its
                # precise phase (the clamp/fold/return can share angles).
                from freecad.bendseq.folding_brake.validation import Report,Finding
                from freecad.bendseq.core.kinematics2d.fold_sequence import PlaybackStatus
                sample=next(q for q in mode.poses if q.phase=="FOLD")
                op=mode.steps[mode.index]
                mode.reports[op.operation_id]=Report("COLLISION",(Finding("COLLISION",sample.phase,sample.angle_deg,"",1.,sample),),1)
                mode.elapsed=mode.stamps[-1]*.9
                mode.state=PlaybackStatus.PLAYING
                from time import monotonic
                mode.last_tick=monotonic()-.01
                with patch("freecad.bendseq.commands.collision_identity.verify_source"):
                    mode.advance()
                self.assertFalse(timer.isActive())
                self.assertEqual(mode.pose,sample)
                self.assertTrue(mode.reviewing)
                mode.reports.clear();mode.select(0)
                mode.show_tooling();self.assertEqual(panel._task_stack.currentWidget(),panel._page_tooling)
                mode.show_simulation();self.assertEqual(panel._task_stack.currentWidget(),panel._page_simulation)
                with patch.object(workspace_commands,"_loaded_workspace",return_value=panel),\
                     patch.object(workspace_commands.PressBrake2DCommand,"Activated") as open_view:
                    CNCBrakeCommand().Activated()
                    open_view.assert_called_once()
                self.assertIsNone(panel._folding_mode);self.assertEqual(panel._machine_mode,"cnc")
                self.assertIs(panel._tooling_forms.currentWidget(),panel._tooling_form_widget)
                self.assertEqual(panel._tooling_forms.count(),1)

                self.assertEqual(panel._task_results["Mesh"][0],tr("not_checked"))
                self.assertIn(tr("cnc_brake"),panel.status.text())
                self.assertIs(panel._preview_3d,viewer);self.assertIs(panel.timer,timer)
                mode=FoldingWorkspace(panel,C,G,W,Catalogue(Path(folder)/"profiles.json",folding=True))
                self.assertTrue(mode.layouts)
                mode.start()
                self.assertTrue(mode.exit(redraw=False))
        finally:
            panel.timer.stop();viewer.release();panel.deleteLater();App.closeDocument(doc.Name)

    def test_exact_extruded_rejection_is_bounded_and_orientation_local(self):
        from freecad.bendseq.folding_brake.validation import _ExtrudedRejection,Report,Finding
        from freecad.bendseq.folding_brake.segments import FingerLayout
        proof=_ExtrudedRejection(Report("COLLISION",(Finding("COLLISION"),),6),
                                 (-50.,50.),(-510.,510.),0.)
        self.assertTrue(proof.applies(FingerLayout((100.,),150.,200.)))
        self.assertFalse(proof.applies(FingerLayout((100.,),460.,510.)))
        self.assertFalse(proof.applies(FingerLayout((100.,),410.,460.)))

    def test_native_auto_rejection_cache_matches_explicit_screen(self):
        try:import FreeCAD,Part
        except ImportError:self.skipTest("Native OCC unavailable")
        from freecad.bendseq.integration.dxf_manual import build_session
        from freecad.bendseq.folding_brake.models.reference import profile
        from freecad.bendseq.folding_brake.segments import candidates
        from freecad.bendseq.folding_brake.validation import screen
        lines=[((0,0),(240,0)),((240,0),(240,100)),((240,100),(0,100)),((0,100),(0,0)),((60,0),(60,100)),((150,0),(150,100))]
        s=build_session("Example",lines,{4:90,5:-90},1.5,2.,.4)
        from dataclasses import replace
        # An intentionally wrong hinge reference gives a reproducible uniform leaf collision.
        p=replace(profile(),pivot_z_mm=0.);layouts=list(candidates(p,100));proofs=[]
        baseline=screen(s,s.controller.operation_steps,0,p,layouts[0],seconds=30.,rejection_proofs=proofs)
        self.assertEqual(baseline.status,"COLLISION")
        self.assertTrue(proofs)
        tested=next(x for x in layouts[1:] if proofs[0].applies(x))
        actual=screen(s,s.controller.operation_steps,0,p,tested,seconds=30.)
        self.assertEqual(actual.status,proofs[0].report.status)
        self.assertEqual(actual.findings[-1].component,proofs[0].report.findings[-1].component)
        self.assertAlmostEqual(actual.findings[-1].volume_mm3,proofs[0].report.findings[-1].volume_mm3,places=5)

    def test_native_static_pair_cache_same_oracle(self):
        try:import FreeCAD,Part
        except ImportError:self.skipTest("Native OCC unavailable")
        from test_folding_brake import session
        from freecad.bendseq.folding_brake.profile import FoldingProfile
        from freecad.bendseq.folding_brake.segments import candidates
        from freecad.bendseq.folding_brake.validation import screen
        from dataclasses import replace
        p=FoldingProfile();s=session(30.,native=True);layout=next(candidates(p,100))
        for candidate in (p,replace(p,pivot_z_mm=0.)):
            uncached=screen(s,s.controller.operation_steps,0,candidate,layout,
                            seconds=120.,step_deg=10.,reuse_static=False)
            cached=screen(s,s.controller.operation_steps,0,candidate,layout,
                          seconds=120.,step_deg=10.,reuse_static=True)
            self.assertNotEqual(cached.status,"TIME_LIMIT")
            self.assertEqual(cached,uncached)
