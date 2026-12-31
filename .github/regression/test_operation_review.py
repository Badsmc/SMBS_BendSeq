"""Shared editing, dependency and optional native geometry contracts."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from freecad.bendseq.commands.operation_state import common_prefix, discard_after, locks, previous_rows
from freecad.bendseq.ui.flat_pattern import line_spacings
from freecad.bendseq.ui.program_mark import matrix, program_id
from freecad.bendseq.bcode.model import Operation,Program
from freecad.bendseq.commands.transfer_review import Frame, PlacementTransform3D, review, endpoint


class Operations(unittest.TestCase):
    def test_scoped_reuse(self):
        old = [NS(operation_id=f"B{i:02}",angle=90) for i in range(1,21)]
        new = list(old)
        new[11] = NS(operation_id="B12",angle=75)
        rows = {op.operation_id:True for op in old}
        discard_after((rows,),new,common_prefix(old,new))
        self.assertEqual(list(rows),[s.operation_id for s in old[:11]])
        new = old[:14]+[old[15],old[14]]+old[16:]
        self.assertEqual(common_prefix(old,new),14)
        session = NS(controller=NS(operation_steps=old))
        p = NS(session=session,_checked_rows=(session,{"B11":(1,2),"B12":(1,4)}))
        self.assertEqual(previous_rows(p,{"B11":1,"B12":3}),{"B11":2})
        locks(p).add("B12")
        p._folding_mode = NS()
        self.assertFalse(locks(p))
        p.session = NS(controller=NS(operation_steps=old))
        self.assertEqual(previous_rows(p,{"B11":1}),{})

    def test_local_assignment_and_prebend_side(self):
        from freecad.bendseq.folding_brake.workspace import FoldingWorkspace
        steps = [NS(operation_id=k,kind="SINGLE") for k in ("a","b","c")]
        m = NS(steps=steps,layouts={"b":NS(opposite=True)},reports=dict.fromkeys("abc"),
               rejected={},panel=Mock(),refresh_table=Mock(),refresh_stations=Mock())
        FoldingWorkspace.invalidate(m,1,NS(opposite=False))
        self.assertEqual(set(m.reports),{"a","c"})
        steps[1].kind="PREBEND"
        FoldingWorkspace.invalidate(m,1,NS(opposite=False))
        self.assertEqual(set(m.reports),{"a"})

    def test_spacing_only_for_common_spans(self):
        lines = [NS(axis_xy=((x,0),(x,20))) for x in (4,14,34)]
        lines.append(NS(axis_xy=((6,21),(6,25))))
        self.assertEqual(sorted(r[2] for r in line_spacings(lines)),[10.,20.])

    def test_mark(self):
        from dataclasses import replace
        op = Operation("B1","B1",90)
        make = lambda row: program_id(Program((row,)))
        self.assertNotEqual(make(op),make(replace(op,angle=70)))
        self.assertEqual(make(op),make(replace(op,collision="UNCHECKED",setup={"motion":[{}]})))
        self.assertEqual(len(matrix(make(op))),21)


class NativeReview(unittest.TestCase):
    def setUp(self):
        try:
            import FreeCAD,Part
        except ImportError:
            self.skipTest("Native OCC unavailable")
        self.App,self.Part = FreeCAD,Part

    def test_withdraw_turn_and_insert(self):
        A,Part = self.App,self.Part
        tf = PlacementTransform3D(((1,0,0),(0,1,0),(0,0,1)),(0,0,0))
        start = Frame((("S",Part.makeBox(4,4,4)),),
                      (("T",Part.makeBox(1,1,1,A.Vector(1,8,2))),),tf)
        after = PlacementTransform3D(((-1,0,0),(0,-1,0),(0,0,1)),(4,4,0))
        end = Frame(start.sheet,start.tools,after)
        n,rows = review(start,end)
        self.assertGreater(n,12)
        self.assertEqual([r.phase for r in rows],["LIFT","OUT","TURN","IN","SET"])
        self.assertAlmostEqual(rows[0].gap,4.)
        self.assertGreater(rows[1].common.Volume,0.)
        self.assertGreater(rows[3].common.Volume,0.)
        self.assertIsNone(rows[2].common)
        self.assertAlmostEqual(start.sheet[0][1].BoundBox.ZMin,0.)
        with self.assertRaises(InterruptedError):
            review(start,pulse=Mock(side_effect=InterruptedError))
        try:
            from pivy import coin
        except ImportError:
            return
        from freecad.bendseq.ui.inspection import focus
        v = NS(_native=False,_camera=coin.SoPerspectiveCamera(),_normal=coin.SoSwitch(),
               _review=coin.SoSeparator(),_coin=coin)
        for row in rows[:2]:
            focus(v,row)
            self.assertGreater(v._review.getNumChildren(),2)

    def test_native_folding_endpoints(self):
        from test_folding_brake import session
        from freecad.bendseq.folding_brake.profile import FoldingProfile
        from freecad.bendseq.folding_brake.segments import FingerLayout
        from freecad.bendseq.folding_brake.geometry import Geometry
        from freecad.bendseq.folding_brake.kinematics import cycle
        s = session(native=True)
        layout = FingerLayout((50,50),-50,0)
        profile = FoldingProfile()
        p = NS(session=s,_folding_mode=NS(layouts={"B01":layout},profile=profile))
        g = Geometry(s,s.controller.operation_steps,0,profile,layout)
        poses = cycle(g.start,g.target,profile.clamp_opening_mm)
        for outgoing in (False,True):
            frame = endpoint(p,0,outgoing)
            pose = poses[-1 if outgoing else 0]
            actual = dict(g.collision_at(pose)[0])
            self.assertGreater(len(frame.tools),2)
            for key,shape in frame.sheet:
                self.assertLess((shape.CenterOfMass-actual[key].CenterOfMass).Length,1e-5)
