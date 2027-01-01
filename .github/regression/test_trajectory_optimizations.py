"""Refinement, transfer pruning and native shape reuse."""
from itertools import product
from math import nan
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d.panel_kinematics import RigidTransform, hinge_transform
from freecad.bendseq.core.kinematics2d.trajectory_sampling import Sampling, transformed_bounds
from freecad.bendseq.folding_brake.kinematics import Pose, cycle, refined_positions
from freecad.bendseq.folding_brake.workspace import timed_cycle, interpolated_pose, pose_time
from freecad.bendseq.folding_brake import validation as v


class Schedule(TestCase):
    def test_bounds_cover_every_corner_after_oblique_rotation(self):
        for x in (-1e8, -200., 17.):
            box = (x, -18., 2., x+50., 49., 13.)
            for angle in (-179., -90., 0., 33.25, 172.):
                tf = hinge_transform((x,1.,2.), (x+3.,4.,7.), angle)
                bounds = transformed_bounds(box,tf)
                for corner in product(*(box[k::3] for k in range(3))):
                    for i,value in enumerate(tf.point(corner)):
                        self.assertLessEqual(bounds[i],value)
                        self.assertLessEqual(value,bounds[i+3])
        with self.assertRaises(ValueError):
            transformed_bounds(box,RigidTransform(translation=(nan,0.,0.)))
        with self.assertRaises(ValueError):
            transformed_bounds((1,1,1,0,0,0),RigidTransform())

    def test_every_refined_pose_has_a_playback_time_and_monotone_progress(self):
        for start,end in ((0.,90.),(-30.,-75.)):
            path = cycle(start,end,46.)
            stamps = timed_cycle(path,80.,120.)
            sampling = Sampling("extended")
            sampling.radius = 220.
            rows = list(refined_positions(path,sampling))
            self.assertGreater(len(rows),2*len(path))
            last = 0.
            for pos,pose in rows:
                self.assertGreater(pos,last)
                last = pos
                t = pose_time(path,stamps,pose)
                self.assertIsNotNone(t)
                replay = interpolated_pose(path,stamps,t)
                self.assertEqual(pose.phase,replay.phase)
                for axis in ("angle_deg","leaf_angle_deg","clamp_lift_mm"):
                    self.assertAlmostEqual(getattr(replay,axis),getattr(pose,axis))
            self.assertEqual(last,len(path))
            self.assertIsNone(pose_time(path,stamps,Pose("FOLD",120.,120.,0.)))

    def test_resume_preserves_only_accounted_samples_and_exact_early_hit(self):
        from test_folding_brake import session,FoldingProfile,candidates
        s,p = session(),FoldingProfile()
        args = (s,s.controller.operation_steps,0,p,next(candidates(p,100)))
        job = v.ScreenCheckpoint()
        poses = cycle(0.,90.,46.)[:2]
        clock = [0.]
        def screen_steps(*args,trace,**kwargs):
            trace.append(poses[0])
            yield 1,45,()
            trace.append(poses[1])
            clock[0] = 2.
            yield None
            return v.Report("COLLISION",(v.Finding("COLLISION",pose=poses[1]),),2)
        with patch.object(v,"_screen_steps",screen_steps),patch.object(v,"monotonic",lambda:clock[0]):
            partial = v.screen(*args,mode="extended",checkpoint=job,deadline=1.)
            self.assertEqual((partial.status,partial.poses),("TIME_LIMIT",poses[:1]))
            hit = v.screen(*args,mode="extended",checkpoint=job,deadline=3.)
            self.assertEqual((hit.status,hit.poses),("COLLISION",poses))

    def test_one_frame_prefix_cannot_replace_release(self):
        from test_folding_brake import session,FoldingProfile,candidates
        from freecad.bendseq.commands.machine_backend import Folding
        s,p = session(),FoldingProfile()
        path = cycle(0.,90.,p.clamp_opening_mm)
        mode = NS(layouts={"B01":next(candidates(p,100))},profile=p,
                  reports={"B01":v.Report("COLLISION",samples=1,poses=path[:1])})
        g = NS(start=0.,target=90.,collision_at=lambda pose:((),()),state=None,pose_transform=None)
        with patch("freecad.bendseq.folding_brake.geometry.Geometry",return_value=g), \
             patch("freecad.bendseq.commands.transfer_review._frame",side_effect=lambda *a:NS()):
            f = Folding(mode,NS(session=s))
            self.assertEqual([(k,t) for k,t,_ in f.frames(0,None)],[("CLAMP",0.)])
            phase,t,frame = next(f.frames(0,True))
            self.assertEqual((phase,t,frame.angle),("RELEASE",1.,90.))


class Native(TestCase):
    def setUp(self):
        try:
            import FreeCAD,Part
        except ImportError:
            self.skipTest("Native OCC required")
        self.A,self.P = FreeCAD,Part

    def test_zero_gap_does_not_hide_later_enclosure(self):
        from freecad.bendseq.commands.path_review import closest,Result
        tool = self.P.makeBox(10.,10.,10.)
        for mode in ("extended","diagnostic"):
            result = Result(mode)
            for x in (-1.,4.):
                part = self.P.makeBox(1.,1.,1.,self.A.Vector(x,4.,4.))
                list(closest(result,"FOLD",(x+1.)/5.,None,(("sheet",part),),(("bed",tool),),1e-4))
                self.assertEqual(result.worst.gap,0.)
                self.assertEqual(result.hit,x>0.)
            self.assertAlmostEqual(result.worst.common.Volume,1.)

    def test_far_solid_is_never_transformed_and_midpath_hit_is_preserved(self):
        from freecad.bendseq.commands.path_review import gauge_path,Result
        from freecad.bendseq.commands.transfer_review import Frame,PlacementTransform3D
        from freecad.bendseq.core.kinematics2d import native_bend_solid_3d as native
        A,P = self.A,self.P
        post = P.makeBox(4.,4.,4.,A.Vector(13.,0.,0.))
        far = P.makeBox(2.,2.,2.,A.Vector(0.,1000.,0.))
        near = P.makeBox(2.,2.,2.)
        def frame(x):
            tf = PlacementTransform3D(RigidTransform().rotation,(x,0.,0.))
            return Frame((("far",far),("near",near)),(("post",post),),tf)
        panel = NS(press_cycle=NS(animate_workpiece_transfer=True))
        for mode in ("extended","diagnostic"):
            result = Result(mode)
            with patch.object(native,"_apply_rigid_transform",wraps=native._apply_rigid_transform) as move:
                list(gauge_path(panel,0,None,None,frame(0.),frame(30.),result,1e-4))
            self.assertTrue(result.hit)
            self.assertEqual(result.worst.panel,"near")
            self.assertTrue(0.<result.worst.fraction<1.)
            self.assertLess(move.call_count,result.samples)
            self.assertTrue(all(call.args[0] is near for call in move.call_args_list))

    def test_moving_passive_arc_matches_direct_extrusion_and_is_private(self):
        from freecad.bendseq.integration.dxf_manual import build_session
        from freecad.bendseq.core.kinematics2d import native_bend_solid_3d as native
        from freecad.bendseq.commands.transfer_review import _bounds_tuple
        lines = [((0,0),(160,0)),((160,0),(160,100)),((160,100),(0,100)),((0,100),(0,0)),
                 ((90,0),(90,100)),((130,0),(130,100))]
        s = build_session("fixture",lines,{4:60.,5:-55.},1.5,2.,.4)
        state = s.fold_state
        first,second = state.ordered_bends
        self.assertEqual(first.moving_panel,second.fixed_panel)
        state.set_angle(second.bend_id,second.angle_deg)
        cache = {}
        direct = native.build_bend_zone_solid
        with patch.object(native,"build_bend_zone_solid",wraps=direct) as build:
            for fraction in (0.,.25,.5,1.):
                state.set_angle(first.bend_id,first.angle_deg*fraction)
                expected = direct(state,second.bend_id,segments=12).shape
                parts = native.build_multi_bend_sheet_components(state,s.panel_build,segments=12,
                            active_bend_id=first.bend_id,zone_shape_cache=cache)
                actual = dict(parts.named_shapes())["bend_zone:"+second.bend_id]
                self.assertAlmostEqual(actual.Volume,expected.Volume,places=6)
                self.assertLess((actual.CenterOfMass-expected.CenterOfMass).Length,1e-6)
                for a,b in zip(_bounds_tuple(actual),_bounds_tuple(expected)):
                    self.assertAlmostEqual(a,b,places=6)
                actual.translate(self.A.Vector(400.,0.,0.))
            self.assertEqual(len(cache),1)
            self.assertEqual(sum(call.args[1]==second.bend_id for call in build.call_args_list),1)
