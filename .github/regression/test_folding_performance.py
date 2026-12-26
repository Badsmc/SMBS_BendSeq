"""Folding-only acceleration preserves exact collision and timeout evidence."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.folding_brake import validation as v
from freecad.bendseq.folding_brake.collision_bounds import tree,proven_separate,oriented,slab_proof,projection,dot
from freecad.bendseq.folding_brake.kinematics import Pose
from freecad.bendseq.folding_brake.profile import FoldingProfile
from freecad.bendseq.folding_brake.segments import FingerLayout


class FoldingPerformance(TestCase):
    def test_bounds_cannot_discard_enclosure_or_boundary_contact(self):
        outer=(0.,0.,0.,10.,10.,10.)
        inner=(2.,2.,2.,3.,3.,3.)
        a=tree((outer,));b=tree((inner,))
        self.assertFalse(proven_separate(outer,inner,a,b,1e-4))
        touching=(10.,0.,0.,20.,10.,10.)
        self.assertFalse(proven_separate(outer,touching,a,tree((touching,)),1e-4))
        # Two disjoint boundary boxes whose whole bounding volumes overlap.
        first=(0.,0.,0.,10.,10.,1.)
        second=(0.,0.,2.,10.,10.,3.)
        self.assertTrue(proven_separate(outer,touching,tree((first,)),tree((second,)),1e-4))


    def test_slab_proof_is_conservative_for_contact_and_enclosure(self):
        a=oriented((0.,0.,0.,10.,10.,10.))
        for b in (oriented((1.,1.,1.,2.,2.,2.)),oriented((9.,9.,9.,11.,11.,11.))):
            self.assertFalse(slab_proof(a,b))
        contact=oriented((10.,0.,0.,20.,10.,10.))
        self.assertTrue(slab_proof(a,contact))
        self.assertFalse(slab_proof(a,contact,frame_contact=True))
        far=oriented((10.01,0.,0.,20.,10.,10.))
        self.assertTrue(slab_proof(a,far,frame_contact=True))

    def test_native_transformed_bounds_enclose_sheet_and_machine(self):
        try:import FreeCAD,Part
        except ImportError:self.skipTest("Native FreeCAD unavailable")
        from test_folding_brake import session
        from freecad.bendseq.folding_brake.geometry import Geometry
        from freecad.bendseq.folding_brake.segments import candidates
        for direction in (90.,-90.):
            s=session(direction,native=True);p=FoldingProfile();layout=next(candidates(p,100))
            g=Geometry(s,s.controller.operation_steps,0,p,layout)
            for pose in (Pose("CLAMP",0.,0.,46.),Pose("FOLD",direction*.47,42.3,0.),
                         Pose("RETURN",direction,22.,0.),Pose("RELEASE",direction,0.,46.)):
                sheet,machine=g.collision_at(pose)
                exact_sheet,exact_machine=g.at(pose)
                exact=dict((*exact_sheet,*exact_machine))
                for name,shape in (*sheet,*machine):
                    self.assertAlmostEqual(shape.Volume,exact[name].Volume,places=6)
                    for field in ('XMin','XMax','YMin','YMax','ZMin','ZMax'):
                        self.assertAlmostEqual(getattr(shape.BoundBox,field),getattr(exact[name].BoundBox,field),places=6)
                    box=g.collision_box(name,pose)
                    self.assertIsNotNone(box,name)
                    for axis in box.axes:
                        lo,hi=projection(box,axis)
                        for vertex in shape.Vertexes:
                            f=dot(tuple(vertex.Point),axis)
                            self.assertLessEqual(lo-1e-6,f)
                            self.assertLessEqual(f,hi+1e-6)

    def test_continuation_does_not_restart_or_change_identity(self):
        clock=[0.]
        calls=[]
        findings=(v.Finding("REFERENCE_GEOMETRY"),)
        def steps(*args,**kw):
            calls.append("start")
            yield 0,3,findings
            clock[0]=1.
            yield 1,3,findings
            calls.append("resume")
            yield 2,3,findings
            yield 3,3,findings
            return v.Report("UNVERIFIED",findings,3)
        s=object();ops=(SimpleNamespace(operation_id="B01",bend_id="B01",target_angle_deg=90.),)
        profile=FoldingProfile();layout=FingerLayout((100,),-50.,0.)
        j=v.ScreenCheckpoint()
        with patch.object(v,"_screen_steps",side_effect=steps),patch.object(v,"monotonic",side_effect=lambda:clock[0]):
            first=v.screen(s,ops,0,profile,layout,deadline=1.,checkpoint=j)
            self.assertEqual(first,v.Report("TIME_LIMIT",findings,1))
            self.assertEqual(calls,["start"])
            with self.assertRaises(ValueError):
                v.screen(s,ops,0,profile,replace(layout,part_x_mm=5.),deadline=5.,checkpoint=j)
            self.assertEqual(v.screen(s,ops,0,profile,layout,deadline=5.,checkpoint=j),
                             v.Report("UNVERIFIED",findings,3))
            self.assertEqual(calls,["start","resume"])
            self.assertIsNone(j.iterator)

    def test_auto_resumes_same_candidate_after_another_family(self):
        from test_folding_brake import session
        s=session();p=FoldingProfile();ops=s.controller.operation_steps
        clock=[0.];started=[]
        def one(profile,length,opposite,**kwargs):
            yield FingerLayout((100,),-50.,0.,opposite=opposite)
        def steps(session,steps,index,profile,layout,**kwargs):
            started.append(layout.opposite)
            if layout.opposite:return v.Report("BLOCKED",(v.Finding("FLANGE_LIMIT"),))
            yield 0,3,()
            for n in range(1,4):
                clock[0]+=2.1
                yield n,3,()
            return v.Report("SAMPLED_CLEAR",(),3)
        with patch.object(v,"candidates",side_effect=one),patch.object(v,"_screen_steps",side_effect=steps),patch.object(v,"monotonic",side_effect=lambda:clock[0]):
            layout,result=v._library_auto(s,ops,0,p,(),virtual=False,seconds=8.,
                cancelled=lambda:False,progress=lambda n,total:None,step_deg=5.,prior_layouts=None)
        self.assertIsNotNone(layout,result)
        self.assertFalse(layout.opposite)
        self.assertEqual(result,v.Report("SAMPLED_CLEAR",(),3))
        self.assertEqual(started,[False,True])

    def test_cancel_closes_suspended_check(self):
        def steps(*args,**kw):
            try:
                yield 0,3,()
                yield None
            finally:closed.append(True)
        closed=[]
        clock=[0]
        s=object();ops=(SimpleNamespace(operation_id="B01",bend_id="B01",target_angle_deg=90.),)
        j=v.ScreenCheckpoint()
        with patch.object(v,"_screen_steps",side_effect=steps),patch.object(v,"monotonic",side_effect=[0,1,1]):
            r=v.screen(s,ops,0,FoldingProfile(),FingerLayout((100,),-50.,0.),deadline=1.,checkpoint=j)
            self.assertEqual(r.status,"TIME_LIMIT")
        self.assertIsNotNone(j.iterator)
        r=v.screen(s,ops,0,FoldingProfile(),FingerLayout((100,),-50.,0.),deadline=10.,checkpoint=j,cancelled=lambda:True)
        self.assertEqual(r.status,"CANCELLED");self.assertEqual(closed,[True])

    def test_native_pair_oracle_agrees_including_containment_and_frame_contact(self):
        try:import FreeCAD as App,Part
        except ImportError:self.skipTest("Native FreeCAD unavailable")
        base=Part.makeBox(10.,10.,10.)
        cases=[
            Part.makeBox(2,2,2,App.Vector(2,2,2)), # enclosed
            Part.makeBox(2,2,2,App.Vector(9,9,9)), # crossing
            Part.makeBox(2,2,2,App.Vector(10,0,0)), # contact
            Part.makeBox(2,2,2,App.Vector(11,0,0)), # separated
            Part.makeCylinder(2,6,App.Vector(11,5,2)), # curved imported-style tool
            Part.makeCylinder(2,6,App.Vector(4,4,2)), # curved containment
        ]
        pose=Pose("FOLD",45.,45.,0.)
        for k,b in enumerate(cases):
            for contact in (False,True):
                old=v._pair(base,b,"sheet / tool",pose,frame_contact=contact)
                new=v._PairCache().pair(base,b,("a",),("b",k),"sheet / tool",pose,contact)
                self.assertEqual(old is None,new is None,(k,contact,old,new))
                if old is not None:
                    self.assertEqual(old.code,new.code)
                    self.assertAlmostEqual(old.volume_mm3,new.volume_mm3,places=7)

    def test_native_complete_cycle_not_coarsened(self):
        try:import FreeCAD,Part
        except ImportError:self.skipTest("Native FreeCAD unavailable")
        from test_folding_brake import session
        from freecad.bendseq.folding_brake.segments import candidates
        s=session(30.,native=True);p=FoldingProfile();ls=next(candidates(p,100))
        args=(s,s.controller.operation_steps,0,p,ls)
        base=v.screen(*args,seconds=120.,step_deg=5.,reuse_static=False)
        fast=v.screen(*args,seconds=120.,step_deg=5.)
        self.assertNotEqual(base.status,"TIME_LIMIT")
        self.assertEqual(fast,base)
