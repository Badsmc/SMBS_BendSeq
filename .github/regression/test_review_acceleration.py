"""Parity of numerical filters, retained paths, history and reference runs."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.commands.path_review import Result
from freecad.bendseq.commands.review_cache import FoldReview, matching, remember, links
from freecad.bendseq.core.kinematics2d.rigid_clearance import prepare, lower_bound, RigidPairs
from freecad.bendseq.core.kinematics2d.panel_kinematics import RigidTransform, hinge_transform
from freecad.bendseq.folding_brake.validation import Report
from test_folding_brake import session, FoldingProfile, candidates


class ReviewReuse(TestCase):
    def test_adjacent_link_and_missing_or_unfinished_row(self):
        p = NS(session=object())
        keys = {"B01":1,"B02":2,"B03":3}
        paths = {k:Result("extended",samples=8) for k in keys}
        paths["B03"].warnings.append("missing frame")
        obs = NS(lift=1.,results=paths,negatives={})
        poses = {key:[dict(phase="RETRACT",fraction=1.)] for key in keys}
        report = dict(pending=[],reason="",completed=list(keys),unresolved=[],motion_samples=poses,
                      findings=[],conditional_findings=[],forming_contact_slivers=[])
        remember(p,keys,obs,report)
        self.assertEqual(set(matching(p,keys,1.)),{"B01","B02"})
        poses["B01"][0]["fraction"]=.5
        self.assertEqual(matching(p,keys,1.)["B01"][0].motion[0]["fraction"],1.)
        self.assertFalse(matching(p,dict(keys,B02=7),1.)["B01"][1])
        self.assertFalse(any(row[1] for row in matching(p,keys,5.).values()))
        self.assertNotEqual(links(keys,1.)["B02"],links(dict(list(keys.items())[:2]),1.)["B02"])
        p.session=NS(controller=NS(operation_steps=(1,2,3,4)))
        remember(p,keys,obs,report)
        self.assertFalse(matching(p,keys,1.))
        p.session=object()
        self.assertFalse(matching(p,keys,1.))

    def test_folding_reuses_cycle_but_not_different_withdrawal(self):
        s,p = session(),FoldingProfile()
        layout = next(candidates(p,100))
        m = NS(session=s,steps=s.controller.operation_steps,profile=p,virtual=False,
               reports={},rejected={},layouts={"B01":layout})
        def run(lift,control=False):
            return FoldReview(m,[0],("source",5.,"extended"),lift,reference=control)
        first = run(1.)
        m.reports["B01"] = Report("SAMPLED_CLEAR",samples=40,trajectory=Result("extended",samples=40))
        first.capture()
        m.reports["B01"].trajectory.samples+=14
        first.commit()
        same = run(1.)
        same.start()
        self.assertEqual((same.recheck,same.passages),([],[]))
        self.assertEqual(m.reports["B01"].trajectory.samples,54)
        changed = run(2.)
        changed.start()
        self.assertEqual((changed.recheck,changed.passages),([],[0]))
        self.assertEqual(m.reports["B01"].trajectory.samples,40)
        self.assertEqual(run(1.,True).recheck,[0])
        m.layouts["B01"] = replace(layout,start_x_mm=layout.start_x_mm+1.)
        self.assertEqual(run(1.).recheck,[0])
        m.reports["B01"] = Report("TIME_LIMIT",samples=23)
        incomplete = run(1.)
        incomplete.capture()
        incomplete.commit()
        self.assertEqual(run(1.).recheck,[0])

    def test_history_is_not_a_folding_pass(self):
        from freecad.bendseq.bcode.review_history import folding_archive,read
        from freecad.bendseq.bcode.serializer import dumps
        from freecad.bendseq.bcode.parser import loads
        from freecad.bendseq.folding_brake.program import generate,bound
        s,p = session(),FoldingProfile()
        layouts = {"B01":next(candidates(p,100))}
        program = generate(s,"Test",p,layouts)
        mode = NS(reports={"B01":Report("UNVERIFIED",samples=9,
                  trajectory=Result("extended",samples=18,open_intervals=2))})
        restored = loads(dumps(folding_archive(program,mode)))
        self.assertEqual(read(restored)["B01"]["open"],2)
        self.assertEqual(restored.operations[0].collision,"UNCHECKED")
        self.assertEqual(bound(s,restored),(p,layouts))
        with self.assertRaises(ValueError):
            loads(dumps(restored).replace('"open":2','"open":-1'))

    def test_detached_workers_keep_order_unknown_and_contacts(self):
        from freecad.bendseq.core.kinematics2d.numeric_job import NumericJob
        from freecad.bendseq.folding_brake.numeric import _possible_pairs
        boxes = tuple((i,0.,0.,i+1,1.,1.) if i%7 else None for i in range(165))
        direct = _possible_pairs(boxes,0,120)
        with NumericJob(lambda:None) as job:
            result = job.box_pairs(boxes,0,120)
            if result is None:
                self.skipTest("No standalone Python available")
            self.assertEqual(result,direct)
            self.assertEqual(len(job._geometry.worker_pids),2)

    def test_unknown_geometry_requires_native_probe(self):
        self.assertIsNone(prepare(object()))
        self.assertFalse(RigidPairs().excludes(object(),object(),RigidTransform()))


class NativeBounds(TestCase):
    def setUp(self):
        try:
            import FreeCAD,Part
        except ImportError:
            self.skipTest("Native OCC required")
        self.A,self.P=FreeCAD,Part

    def test_oblique_boxes_and_rotated_curves_match_occ(self):
        A,P=self.A,self.P
        tf = hinge_transform((0,0,0),(0,0,1),45.)
        tool = P.makeBox(30.,1.,2.,A.Vector(0,4.,0.))
        tool.rotate(A.Vector(),A.Vector(0,0,1),45.)
        part = P.makeBox(30.,1.,2.)
        proofs = RigidPairs()
        self.assertTrue(proofs.excludes(part,tool,tf))
        self.assertTrue(proofs.excludes(part,tool,tf))
        self.assertEqual(proofs.hits,1)
        cylinder = P.makeCylinder(3.,4.,A.Vector(8.,3.,-1.))
        for angle in (-170.,-90.,-30.,0.,15.,20.,30.,70.,165.):
            tf=hinge_transform((0,0,0),(0,0,1),angle)
            placed=part.copy()
            placed.rotate(A.Vector(),A.Vector(0,0,1),angle)
            gap=lower_bound(prepare(part),prepare(cylinder),tf)
            self.assertLessEqual(gap,placed.distToShape(cylinder)[0]+1e-7)
            if placed.common(cylinder).Volume>0:
                self.assertEqual(gap,0.)

    def test_segment_hierarchy_preserves_containment_and_touch(self):
        A,P=self.A,self.P
        station=P.Compound([P.makeBox(7,7,7,A.Vector(x,0.,0.)) for x in (0.,25.,50.,75.)])
        tree=prepare(station)
        self.assertTrue(tree.children)
        part=prepare(P.makeBox(1.,1.,1.))
        for x in (2.,7.,24.,51.,75.):
            self.assertEqual(lower_bound(part,tree,RigidTransform(translation=(x,2.,2.))),0.)
        self.assertGreater(lower_bound(part,tree,RigidTransform(translation=(12.,2.,2.))),0.)
