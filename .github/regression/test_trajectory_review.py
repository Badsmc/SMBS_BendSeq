"""Numerical schedule and real OCC trajectory regressions."""
from math import cos, radians, sin
from unittest import TestCase

from freecad.bendseq.core.kinematics2d.trajectory_sampling import Sampling, stride
from freecad.bendseq.folding_brake.kinematics import cycle, refined_cycle
from freecad.bendseq.commands.transfer_review import Frame, PlacementTransform3D, Passage, traverse, probe
from freecad.bendseq.commands.path_review import Result


class Schedule(TestCase):
    def test_baseline_and_order(self):
        for mode in ("quick","adaptive","extended","diagnostic"):
            s = Sampling(mode)
            s.radius,s.gap = 300.,.1
            points = list(s.press(-90,0))
            self.assertEqual(points,sorted(set(points)))
            self.assertTrue({0,.25,.5,.75,1}.issubset(points))
            if mode=="quick":
                self.assertEqual(len(points),5)
            else:
                self.assertTrue(any(12.<90*t<13. for t in points))
            base = cycle(-35.,-90.,46.,5.)
            poses = list(refined_cycle(base,s))
            self.assertEqual([p for p in poses if p in base],list(base))
            self.assertEqual((poses[0],poses[-1]),(base[0],base[-1]))
            self.assertTrue(all(-90<=p.angle_deg<=-35 for p in poses))

    def test_distance_feedback_and_bad_input(self):
        far = stride("adaptive",22.5,0,300,1000.)
        near = stride("adaptive",22.5,0,300,.01)
        self.assertGreater(far,near)
        self.assertGreater(near,stride("diagnostic",22.5,0,300,.01))
        with self.assertRaises(ValueError):
            stride("extended",float("nan"),0,2.,0)
        with self.assertRaises(ValueError):
            Sampling("unknown")


class NativePath(TestCase):
    def setUp(self):
        try:
            import FreeCAD,Part
        except ImportError:
            self.skipTest("Native OCC required")
        self.A,self.P=FreeCAD,Part
        self.tf=PlacementTransform3D(((1,0,0),(0,1,0),(0,0,1)),(0,0,0))

    def test_narrow_post_between_original_angles(self):
        A,P=self.A,self.P
        post=P.makeCylinder(2,30,A.Vector(290*cos(radians(12.5)),290*sin(radians(12.5)),-5))
        plate=P.makeBox(300,1.5,20,A.Vector(0,-.75,0))
        def hit(angle):
            moved=plate.copy()
            moved.rotate(A.Vector(),A.Vector(0,0,1),angle)
            return probe(moved,post,"BENDING",angle/90,"sheet","post",angle=angle)
        self.assertFalse(any(hit(x).common is not None for x in (*range(0,91,5),22.5,67.5)))
        s=Sampling("adaptive")
        s.radius=300.
        count=0
        for t in s.press(90.,0.):
            row=hit(t*90)
            count+=1
            if row.common is not None:
                break
            s.gap=row.gap
        self.assertIsNotNone(row.common)
        self.assertAlmostEqual(row.angle,12.5,delta=.55)
        self.assertLess(count,20)

    def test_containment_and_empty_gap(self):
        a,b=self.P.makeBox(10,10,10),self.P.makeBox(1,1,1,self.A.Vector(2,2,2))
        row=probe(a,b,"FOLD",.5,"A","B")
        self.assertAlmostEqual(row.common.Volume,1.)
        self.assertEqual(row.gap,0.)
        result=Result("extended")
        result.add(row)
        self.assertTrue(result.hit)

    def test_thin_barrier_and_far_sweep(self):
        A,P=self.A,self.P
        part=P.makeBox(2,.05,1)
        def run(x):
            post=P.makeBox(1,.05,4,A.Vector(x,3.14159,-1))
            start=Frame((("S",part),),(("thin",post),),self.tf)
            result=Passage()
            for _ in traverse(start,None,0.,result):
                pass
            return result
        crossed,far=run(.5),run(100.)
        self.assertTrue(any(r.common is not None and r.phase=="OUT" for r in crossed.rows))
        self.assertEqual(far.unresolved,0)
        self.assertEqual(far.count,6)
        self.assertLess(far.count,crossed.count)
        self.assertAlmostEqual(part.BoundBox.YMin,0.)

    def test_no_proof_for_near_contact_at_limit(self):
        part=self.P.makeBox(2,2,2)
        tool=self.P.makeCylinder(1,3,self.A.Vector(2.7,2.72,0))
        result=Passage()
        for _ in traverse(Frame((("S",part),),(("T",tool),),self.tf),None,1.,result,resolution=100):
            pass
        self.assertGreater(result.unresolved,0)

    def test_folding_refined_oracle(self):
        from test_folding_brake import session
        from freecad.bendseq.folding_brake.validation import screen
        from freecad.bendseq.folding_brake.profile import FoldingProfile
        from freecad.bendseq.folding_brake.segments import candidates
        s=session(30.,native=True)
        p=FoldingProfile()
        layout=next(candidates(p,100))
        trace=[]
        report=screen(s,s.controller.operation_steps,0,p,layout,mode="adaptive",trace=trace,seconds=40)
        self.assertIn(report.status,("SAMPLED_CLEAR","UNVERIFIED"),report)
        self.assertEqual(report.poses,tuple(trace))
        self.assertGreater(report.samples,len(cycle(0.,30.,p.clamp_opening_mm)))

    def test_motion_of_gauge_between_operations(self):
        from types import SimpleNamespace as NS
        from freecad.bendseq.commands.path_review import gauge_path
        A,P=self.A,self.P
        die=P.makeBox(1,1,1,A.Vector(4.,0.,0.))
        sheet=P.makeBox(1,1,1,A.Vector(0,40.,0.))
        def frame(x):
            finger=P.makeBox(2,2,2,A.Vector(x,0.,0.))
            return Frame((("S",sheet),),(("die",die),("gauge:1",finger)),self.tf)
        panel=NS(press_cycle=NS(animate_workpiece_transfer=True),
                 backgauge_model=NS(z_min_mm=-1.,z_max_mm=20.),
                 _coin_backgauge_positions=lambda i,**kw:((i*9.,),(0.,0.),""),
                 _gauge_limit_geometry=lambda *a:((0.,2.,0.,2.,0.,2.),(0.,2.),(),()),
                 _limit_gauge_height=lambda index,position,*a,**kw:(position,""))
        result=Result("extended")
        list(gauge_path(panel,0,None,None,frame(0.),frame(9.),result,1e-4))
        self.assertTrue(result.hit)
        self.assertEqual(result.worst.phase,"Backgauge")
        self.assertTrue(0<result.worst.fraction<1)

    def test_missing_cad_does_not_disappear(self):
        from types import SimpleNamespace as NS
        from freecad.bendseq.commands.path_review import PressReview
        obj=PressReview(NS(),"extended",1.,1e-4)
        obj.begin(0,"B01",None,{})
        self.assertGreaterEqual(len(obj.results["B01"].warnings),3)

    def test_real_brake_assembly_uses_viewer_axes(self):
        from pathlib import Path
        from freecad.bendseq.commands.path_review import mounted_frame
        from freecad.bendseq.ui.coin3d_machine import load_frame_meshes
        try:
            import AssemblyApp
        except ImportError:
            self.skipTest("Assembly unavailable")
        root=next(p for p in Path(__file__).resolve().parents if (p/"package.xml").is_file())
        root=root/"freecad/bendseq/resources/default_toollibrary"
        shapes=dict(mounted_frame(root))
        frame,beam,_,_=load_frame_meshes(root)
        ram=shapes.pop("ram")
        for group,mesh in (([ram],beam),(list(shapes.values()),frame)):
            box=self.A.BoundBox()
            for shape in group:
                box.add(shape.BoundBox)
            self.assertAlmostEqual(box.XMin,min(v[1] for v in mesh[0]),delta=.1)
            self.assertAlmostEqual(box.YMin,min(-v[0] for v in mesh[0]),delta=.1)
            self.assertAlmostEqual(box.ZMin,min(v[2] for v in mesh[0]),delta=.1)
