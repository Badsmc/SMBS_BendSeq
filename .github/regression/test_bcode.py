"""Portable interchange, staged edits and station constraints without FreeCAD."""
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from freecad.bendseq.bcode import Operation, Piece, Program, Station, dumps, loads, to_json
from freecad.bendseq.bcode.generator import generate
from freecad.bendseq.bcode.interpreter import apply
from freecad.bendseq.bcode.stations import compile_station
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.core.kinematics2d.tooling_assembly import native_section_options
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
from freecad.bendseq.ui.operation_checks import verdict


def station():
    return Station("A · 01",0.,(-450.,-250.,-50.,150.,350.,550.),(
        Piece("punch","P",-50.,100.,True,"left",10.,8.,40.),
        Piece("punch","P",50.,100.,True,"right",10.,8.,40.),
        Piece("die","D",0.,300.),
        Piece("punch","neighbour",450.,200.),
        Piece("die","another die",450.,200.)))


class Portable(TestCase):
    def test_roundtrip(self):
        layout = station()
        program = Program((Operation("B01.1","B01",25.5,"PREBEND",180,station=layout.name),
                           Operation("B02","B02",-45.,axes={"X":27.42,"R":0,"Z1":-2,"Z2":2}),
                           Operation("B01.2","B01",90.,"FINISH",axes={"DWELL":1,"SPEED":40})),
                          (layout,),material='A "B" ; 01',thickness=1.5,kfactor=.42)
        for encode in (to_json,dumps):
            self.assertEqual(loads(encode(program).encode()),program)

    def test_direction(self):
        op = loads("UNITS MM\nBEND 01\nDIRECTION DOWN\nANGLE 45\nEND_BEND\nEND_PROGRAM").operations[0]
        self.assertEqual((op.id,op.angle),("01",-45))

    def test_bad_programs(self):
        raw = dumps(Program((Operation("B01","B01",90.),)))
        for data in (raw[:-6],raw+"G01\n",raw.replace("ANGLE","ANGLE 30\nANGLE"),
                     raw.replace("ANGLE 90.0","ANGLE NaN"),raw.replace("MM","INCH"),
                     raw.replace("SINGLE","PREBEND"),raw.replace("ANGLE","SPEED -1\nANGLE"),
                     raw.replace("ANGLE","STATION unknown\nANGLE"),'{"units":"MM","units":"MM"}'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                loads(data)

    def test_bad_layouts(self):
        s = station()
        for bad in (replace(s,origin=250.), replace(s,clamps=(-50.,-50.)),
                    replace(s,pieces=s.pieces+(s.pieces[0],)),
                    replace(s,pieces=(replace(s.pieces[0],low=0.),*s.pieces[1:]))):
            with self.assertRaises(ValueError):
                Station.from_dict(bad.to_dict())

    def test_contact_remains_hard(self):
        status, note = verdict([dict(component="B10",tool="die",phase="APPROACH",
                                     formed_bend_depth_mm=.113845,formed_bend_angle_deg=-90.)])
        self.assertEqual(status,"collision")
        self.assertIn("0.1138",note)


class Mounting(TestCase):
    def setUp(self):
        self.s = station()
        cfg = ClampConfig.from_defaults(self.s.clamps)
        profiles = {replace(p,reverse=False,x=0.):NS(tool_id=p.tool,source_file=p.tool+".FCStd",
                     punch_reversed=False) for p in self.s.pieces}
        self.resources = ((cfg,1300.),(profiles,Counter(profiles.keys())))
        self.step = NS(operation_id="B01",bend_id="B01")
        self.panel = NS(tooling_setup=ToolingSetup2D(),session=NS(fold_state=NS(
            bends={"B01":NS(axis_xyz=((0,0,0),(200,0,0)))})))

    def compile(self,**changes):
        with patch("freecad.bendseq.ui.mesh_preferences.shortfall_limits",return_value=(7.5,0.)):
            return compile_station(self.panel,self.step,replace(self.s,**changes),resources=self.resources)

    def test_neighbours_and_hands(self):
        setup = self.compile()
        self.assertTrue(setup.punch.punch_reversed)
        self.assertEqual(setup.punch_section_spans_xm,((-100.,0.),(0.,100.)))
        stack = native_section_options(setup,"punch")["station_stack"]
        self.assertEqual(len(stack.row("die")),2)
        self.assertEqual([p.side for p,path in stack.row("punch")],["left","right",""])

    def test_joint_in_gap(self):
        with self.assertRaisesRegex(ValueError,"CLAMPS"):
            self.compile(clamps=(-500.,-300.,-100.,100.,300.,500.))

    def test_no_phantom_stock(self):
        with self.assertRaisesRegex(ValueError,"stock"):
            self.compile(pieces=self.s.pieces+(replace(self.s.pieces[0],x=-200.),))

    def test_bounds_and_coverage(self):
        with self.assertRaisesRegex(ValueError,"outside"):
            self.compile(clamps=(-450.,-250.,-50.,150.,350.,700.))
        with self.assertRaisesRegex(ValueError,"punch"):
            self.compile(origin=10.)
        self.assertEqual(self.compile(origin=7.).station_layout.shortfall,(7.,0.))


class Application(TestCase):
    def test_atomic_timeline_and_rotation(self):
        from test_pdf_folded_dimension import _sheet
        state, _, contours = _sheet(angle=90,pitch=30,edge=70)
        ctrl = StagedBendSequenceController(state,order=["B02","B01"])
        ctrl.add_prebend("B01",30,append=True)
        session = NS(controller=ctrl, fold_state=state, panel_vertices_xy=contours,
                     graph=state.graph, fixed_panel=state.fixed_panel,part_label="test")
        panel = NS(session=session,tool_library=NS(),tooling_setup=ToolingSetup2D(),
                   _operation_overrides={},_task_progress_busy=False,playing=False,_manual_selection_enabled=False,
                   _current_clamp_config=Mock(),_virtual_clamps=Mock(), _operation_tools=lambda:{},
                   _manual_operation_orientation_overrides={"B01.1":True},_manual_orientation_overrides={},
                   _effective_operation_orientation_map=lambda:{"B01.1":True},_fast_advisory_orientation_keys=set(),
                   _on_staged_plan_changed=Mock(),_stop_timer=Mock(),backgauge_model=None,
                   _operation_checks={"B01.1":("clear","")})
        p = loads(dumps(generate(panel)))
        with self.assertRaises(ValueError):
            apply(panel,replace(p,geometry="another"))
        with self.assertRaises(ValueError):
            apply(panel,replace(p,operations=p.operations[:-1]+(replace(p.operations[-1],angle=88.),)))
        self.assertIs(session.controller,ctrl)
        panel._stop_timer.assert_not_called()
        panel._operation_weights = {"flip": 8.0}
        panel.retract_warning_checkbox = Mock()
        edited = replace(p, options={"operation_weights": {"flip": 14.5}, "retract_warning": True})
        with self.assertRaises(ValueError):
            apply(panel, replace(p, options={"operation_weights": {"unknown": 1}}))
        self.assertEqual(panel._operation_weights, {"flip": 8.0})
        apply(panel, loads(dumps(edited)))
        self.assertEqual(panel._operation_weights, {"flip": 14.5})
        panel.retract_warning_checkbox.setChecked.assert_called_once_with(True)
        self.assertEqual(session.controller.operation_snapshot(),ctrl.operation_snapshot())
        self.assertEqual(panel._manual_operation_orientation_overrides,{"B01.1":True})
        panel._on_staged_plan_changed.assert_called_once()
