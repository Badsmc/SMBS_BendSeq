"""One physical axis visited three times, with a different operation in between."""
from types import SimpleNamespace as NS
from unittest import TestCase

from freecad.bendseq.commands.backgauge_preview import backgauge_preview_mixin
from freecad.bendseq.commands.staged_operations import _remap_passes
from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D, BackgaugePosition2D
from freecad.bendseq.core.kinematics2d.fold_sequence import SequenceError
from freecad.bendseq.core.kinematics2d.press_cycle import PressCycleController, CyclePhase, CycleExecutionMode
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.ui.pdf_backgauge import gauge_for_pdf
from freecad.bendseq.core.kinematics2d.preview_mesh_3d import build_sheet_preview_faces
from freecad.bendseq.core.kinematics2d.machine_pose_contract import operation_start_stroke
if __package__:
    from .test_pdf_folded_dimension import _sheet
else:
    from test_pdf_folded_dimension import _sheet


class Timeline(TestCase):
    def setUp(self):
        state, _, panels = _sheet(angle=90, pitch=30, edge=70)
        ctrl = self.ctrl = StagedBendSequenceController(state, order=['B01','B02'])
        self.session = NS(controller=ctrl, fold_state=state, panel_vertices_xy=panels,
                          graph=state.graph, fixed_panel=state.fixed_panel, bend_order=ctrl.order,
                          part_label='T')
        self.p = backgauge_preview_mixin(self.fail)()
        p = self.p
        p.session = self.session
        p._manual_orientation_overrides = {'B01': True}
        p._manual_operation_orientation_overrides = {}
        p._fast_advisory_orientation_keys = set()
        p._operation_overrides = {'B01':'punch'}
        p.backgauge_model = BackgaugeModel2D(10,4,{'B01':BackgaugePosition2D(23,2)},cad_geometry_enabled=True)
        p._machine_gauge_envelope_cache = None
        p._backgauge_preview_cache = {}
        p._gauge_limit_geometry = lambda *a: ((0,5,-2,2,-2,2),(-2,2),(),())
        p.tooling_setup = ToolingSetup2D()
        self.choices = {'B01.1':False,'B01.2':True,'B01.3':False,'B02':False}
        p._effective_operation_orientation_map = lambda:self.choices
        self.tools = {k:ToolingSetup2D(station_xm_mm=x)
                      for k,x in zip(self.choices,(0.,-100.,100.,0.))}
        p._operation_tools = lambda **kw:self.tools

    def add(self, angle):
        before = self.ctrl.operation_steps
        self.ctrl.add_prebend('B01', angle, append=True)
        _remap_passes(self.p,before,'B01')

    def split(self):
        self.add(30)
        self.add(60)
        self.ctrl.reorder_operations(('B01.1','B02','B01.2','B01.3'))

    def test_move_finish_preserves_overrides(self):
        self.add(30)
        p = self.p
        p._manual_operation_orientation_overrides['B01.2'] = False
        p._operation_overrides['B01.2'] = 'finish'
        self.add(60)
        self.assertEqual(p._operation_overrides,{'B01.1':'punch','B01.3':'finish'})
        self.assertEqual(p._manual_operation_orientation_overrides,{'B01.1':True,'B01.3':False})
        for oid in ('B01.2','B01.1'):
            before = self.ctrl.operation_steps
            self.ctrl.remove_prebend('B01',operation_id=oid)
            _remap_passes(p,before,'B01',removed=oid)
        self.assertEqual(p._operation_overrides,{'B01':'finish'})
        self.assertEqual(p._manual_orientation_overrides,{'B01':False})
        self.assertEqual(set(p.backgauge_model.positions),{'B01'})

    def test_invalid_moves_are_atomic_and_negative_passes_roundtrip(self):
        self.split()
        c = self.ctrl
        c.add_prebend('B02',-25)
        c.add_prebend('B02',-55,append=True)
        saved = c.operation_snapshot()
        self.assertEqual(len(saved),6)
        c.restore_operation_snapshot(saved)
        with self.assertRaises(SequenceError):
            c.add_prebend('B02',-60,operation_id='B02.1')
        with self.assertRaises(SequenceError):
            c.reorder_operations([op.operation_id for op in reversed(c.operation_steps)])
        with self.assertRaises(SequenceError):
            c.restore_operation_snapshot(saved[:-1])
        self.assertEqual(c.operation_snapshot(),saved)
        c.seek_staged_operation_start(5)
        self.assertEqual(c.fold_state.angles,{'B01':60,'B02':-90})

    def test_cad_seating_uses_operation_station_and_signed_prefix(self):
        self.split()
        p = self.p
        p.backgauge_model = BackgaugeModel2D(10,4,{},automatic=True,cad_geometry_enabled=True)
        c = self.ctrl
        cycle = PressCycleController(c,p.tooling_setup)
        p.press_cycle = cycle
        p.execution_mode = CycleExecutionMode.FULL_CYCLE
        cycle.set_execution_mode(CycleExecutionMode.FULL_CYCLE)
        cycle.bind_operation_tools(self.tools)
        cycle.loading_orientation_by_bend = self.choices
        for i,op in enumerate(c.operation_steps):
            c.seek_staged_operation_start(i)
            cycle.select_operation(i)
            state = c.fold_state
            actual = dict(state.angles)
            faces = build_sheet_preview_faces(state,self.session.panel_vertices_xy,op.bend_id,None,
                                               machine_placement=cycle.current_workpiece_placement_3d())
            x = self.tools[op.operation_id].station_xm_mm
            gauge = gauge_for_pdf(p,i,op,faces,x)
            stations,stop,note = p._coin_backgauge_positions(i)
            self.assertTrue(gauge.from_cad_setup, (op,gauge))
            self.assertEqual(stations,gauge.stations)
            self.assertEqual((gauge.stop.s_mm,gauge.stop.z_mm),stop)
            self.assertAlmostEqual(stations[0],x)
            self.assertEqual(actual,state.angles)
            self.assertIs(cycle.tooling,self.tools[op.operation_id])
            self.assertEqual(cycle.approach_contact_z_mm,cycle.contact_z_mm-operation_start_stroke(
                state,op.bend_id,c.operation_start_deg(i),cycle.tooling))
            self.assertEqual(gauge.nominal, bool(note), (op,gauge))
        self.assertTrue(p._backgauge_preview_position(2)[1])
        self.assertEqual(set(p._machine_gauge_envelope_cache[1][0]),set(self.choices))

    def test_full_cycle(self):
        self.split()
        c = self.ctrl
        cycle = PressCycleController(c,self.p.tooling_setup,animate_workpiece_transfer=True)
        cycle.bind_operation_tools(self.tools)
        cycle.set_execution_mode(CycleExecutionMode.FULL_CYCLE)
        cycle.play_all()
        seen = {}
        for _ in range(5000):
            if cycle.phase == CyclePhase.COMPLETED:
                break
            if cycle.phase == CyclePhase.CONTACT:
                seen[c.active_operation_id] = c.current_angle_deg
                self.assertAlmostEqual(cycle.ram_z_mm,cycle.approach_contact_z_mm)
                before = cycle.current_workpiece_placement_3d()
                cycle.advance_time(.03)
                self.assertEqual(before,cycle.current_workpiece_placement_3d())
            cycle.advance_time(.03)
        self.assertEqual(cycle.phase,CyclePhase.COMPLETED)
        self.assertEqual(seen,{'B01.1':0,'B02':0,'B01.2':30,'B01.3':60})
        self.assertEqual(c.completed_step_count,4)
        self.assertEqual(c.fold_state.angles,{'B01':90,'B02':-90})

    def test_removing_last_prebend_keeps_intervening_operation_first(self):
        self.split()
        c = self.ctrl
        c.remove_prebend("B01")
        self.assertEqual(c.order, ("B02", "B01"))
        c.next_step()
        self.assertEqual(c.fold_state.angles, {"B01":0., "B02":-90.})
        c.reset()
        snapshot = c.operation_snapshot()
        c.reorder_operations(("B01","B02"))
        self.assertEqual(c.order, ("B01","B02"))
        c.restore_operation_snapshot(snapshot)
        self.assertEqual(c.order, ("B02","B01"))

    def test_prebend_editor_add_edit_and_remove(self):
        import os
        from unittest.mock import patch
        from freecad.bendseq.commands.staged_operations import staged_operations_mixin
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from freecad.bendseq.commands.pressbrake_2d import _qt
            core, gui, widgets = _qt()
        except ImportError as exc:
            self.skipTest(str(exc))
        app = widgets.QApplication.instance() or widgets.QApplication([])
        dialogs = []
        updates = []
        mixin = staged_operations_mixin(core, widgets, lambda *a: False,
            lambda host, dialog, *a, **kw: dialogs.append(dialog))

        class Panel(widgets.QWidget, mixin):
            def _playback_alive(self):
                return True

            def _on_staged_plan_changed(self, message):
                updates.append(message)

        panel = Panel()
        panel.__dict__.update(vars(self.p))
        panel._task_progress_busy = panel.playing = False
        panel.timer = core.QTimer(panel)
        panel.status = widgets.QLabel(panel)
        panel.session.can_reorder = self.ctrl.can_reorder
        panel._operation_overrides["B01"] = ToolingSetup2D()

        def apply(value, edit=None):
            panel._edit_prebend_dialog("B01", edit)
            dialog = dialogs[-1]
            dialog.findChild(widgets.QDoubleSpinBox, "SMBS_PreBendAngle").setValue(value)
            dialog.findChild(widgets.QDialogButtonBox).accepted.emit()
            self.assertTrue(dialog.result())

        apply(30)
        self.assertIsNot(panel._operation_overrides["B01.1"],panel._operation_overrides["B01.2"])
        apply(60)
        apply(25, "B01.1")
        self.assertEqual([op.target_angle_deg for op in self.ctrl.operation_steps], [25,60,90,-90])
        with patch.object(widgets.QMessageBox, "question", return_value=widgets.QMessageBox.Yes):
            self.assertTrue(panel._remove_prebend("B01",operation_id="B01.1"))
        self.assertEqual([op.target_angle_deg for op in self.ctrl.operation_steps], [60,90,-90])
        self.assertEqual(len(updates),4)
        panel.close()

    def test_schedule_lists_segments_of_the_selected_pass(self):
        from freecad.bendseq.ui.bend_information import bend_rows
        self.split()
        self.session.local_bend_dimensions_mm = {}
        self.tools["B01.1"].virtual_segments = (((25,0,0),), ((40,0,0),))
        self.tools["B01.3"].tool_assembly = NS(punch_spans_xm=((0,10),(10,20)), die_spans_xm=((0,30),))
        rows = bend_rows(self.p, include_gauge=False)
        self.assertEqual(rows[0][-2:], ("25×1","40×1"))
        self.assertEqual(rows[2][-2:], ("—","—"))
        self.assertEqual(rows[3][-2:], ("10×2","30×1"))

    def test_mesh_screen_restores_actual_pose_for_a_single_finish_candidate(self):
        from unittest.mock import patch
        from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
        self.split()
        self.session.unfold_data = None
        cycle = PressCycleController(self.ctrl, self.p.tooling_setup)
        cycle.loading_orientation_by_bend = self.choices
        poses = {}
        triangles = mesh._sheet_triangles

        def observe(session, sampled, meshes, placement):
            op = sampled.sequence.active_operation_id
            poses.setdefault(op, (dict(sampled.sequence.fold_state.angles), placement))
            return triangles(session, sampled, meshes, placement)

        def empty_tools(*args):
            yield None
            return {}

        with patch.multiple(mesh, _native_tool_trees=empty_tools, _sheet_triangles=observe):
            ids = [op.operation_id for op in self.ctrl.operation_steps]
            report = mesh.screen_mesh_sequence(self.session,cycle,ids)
            self.assertEqual(report["completed"],ids,report)
            self.assertEqual(report["samples"],60)
            finish = poses["B01.3"]
            self.assertEqual(finish[0], {"B01":60, "B02":-90})
            poses.clear()
            report = mesh.screen_mesh_sequence(self.session,cycle,["B01.3"],start_index=3)
            self.assertEqual(report["completed"],["B01.3"],report)
            self.assertEqual(poses["B01.3"],finish)
            self.assertEqual(self.ctrl.fold_state.angles, {"B01":0., "B02":0.})
