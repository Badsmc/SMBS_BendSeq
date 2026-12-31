"""Background numeric work and native source lifetime contracts."""
from dataclasses import replace
from threading import get_ident, Event
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
from freecad.bendseq.core.kinematics2d.numeric_job import NumericJob, JobCancelled
from freecad.bendseq.core.kinematics2d.source_geometry import source_geometry
from freecad.bendseq.core.kinematics2d.operation_cost import OperationWeights
from freecad.bendseq.folding_brake.numeric import FoldingWork
from freecad.bendseq.folding_brake.segments import candidates
from freecad.bendseq.folding_brake.profile import FoldingProfile


class NumericReview(TestCase):
    def test_owner_only_events_and_cancel(self):
        stop, release = Event(), Event()
        owner = get_ident()

        def pulse():
            self.assertEqual(get_ident(), owner)
            if waiting.is_set():
                stop.set()

        waiting = Event()

        def timeout():
            raise TimeoutError("solver")

        try:
            with NumericJob(pulse, stop.is_set) as job:
                self.assertNotEqual(job.run(get_ident), owner)
                with self.assertRaisesRegex(TimeoutError, "solver"):
                    job.run(timeout)
                waiting.set()
            with self.assertRaises(JobCancelled):
                    job.run(release.wait, 2.)
        finally:
            release.set()

    def test_ranked_families_repeat_and_side_change(self):
        profile, weights = FoldingProfile(), OperationWeights().to_dict()
        previous = next(candidates(profile, 100.))
        with NumericJob(lambda: None) as job:
            work = FoldingWork(job)
            def compare(opposite):
                kwargs = dict(tool=None, virtual=False, previous=previous, weights=weights)
                expected = tuple(candidates(profile, 100., opposite, **kwargs))
                self.assertTrue(expected)
                self.assertEqual(tuple(work.candidates(profile, 100., opposite, **kwargs)), expected)
            compare(False)
            compare(False)
            compare(True)
            weights["punch_change"] += 1
            compare(True)
            self.assertEqual(work.ranked.cache_info().hits, 1)
            self.assertEqual(work.ranked.cache_info().misses, 3)

    def test_broad_phase_keeps_unknown_bounds_and_touching(self):
        owner = get_ident()
        class Shape:
            def __init__(self, x):
                self.x = x
            @property
            def BoundBox(self):
                assert get_ident() == owner
                x = self.x
                return NS(XMin=x, YMin=0., ZMin=0., XMax=x+1., YMax=1., ZMax=1.)
        with NumericJob(lambda: None) as job:
            work = FoldingWork(job)
            rows = work.pairs((("a", Shape(0.)), ("b", Shape(4.))),
                              (("touch", Shape(1.)), ("bad", Shape(float("nan")))))
            self.assertEqual([(a,b) for a,_,b,_ in rows], [("a","touch"), ("a","bad"), ("b","bad")])

    def test_large_sheet_worker_preserves_transform_order(self):
        from freecad.bendseq.core.kinematics2d.panel_kinematics import hinge_transform
        from freecad.bendseq.core.kinematics2d.workpiece_placement_3d import PlacementTransform3D
        hinge = hinge_transform((0.,0.,0.), (0.,1.,0.), -45.)
        placement = PlacementTransform3D(hinge.rotation, (5.,2.,-3.))
        points = tuple((i*.1, 2., 4.) for i in range(2048))
        meshes = {"p": (points, ((0,1,2),))}
        cycle = NS(sequence=NS(fold_state=NS(transforms={"p":hinge})), active_bend_id="B01")
        with patch.object(mesh, "build_sheet_preview_faces", return_value=()):
            steps = mesh._sheet_sample(NS(unfold_data=None), cycle, meshes, placement, lambda: None)
            task = next(steps)
            with self.assertRaises(mesh.MeshBudgetExpired):
                task(lambda: True)
            with NumericJob(lambda: None) as job:
                placed = job.run(task, lambda: False)
            with self.assertRaises(StopIteration) as done:
                steps.send(placed)
            self.assertEqual(done.exception.value.parts[0].points,
                             tuple(placement.apply(hinge.point(p)) for p in points))

    def test_generation_and_eviction(self):
        stamps = [1]
        face = NS(hashCode=lambda: stamps[0])
        build = NS(panel_faces=(face,), panels=(NS(panel_id="A"),))
        s = NS(panel_build=build)
        source = source_geometry(s, 1.5)
        self.assertIs(source, source_geometry(s, 1.5))
        for i in range(12):
            source.neutral_machine(i, lambda: (("bed", [1]),))
        self.assertEqual(list(source.machines), list(range(4,12)))
        source.neutral_machine(5, None)[0][1].append(2)
        self.assertEqual(source.neutral_machine(5, None)[0][1], [1])
        from freecad.bendseq.commands.operation_state import source_key
        panel = NS(session=s)
        before = source_key(panel)
        stamps[0] += 1
        self.assertNotEqual(before, source_key(panel))
        fresh = source_geometry(s, 1.5)
        self.assertIsNot(source, fresh)
        self.assertIsNot(fresh, source_geometry(s, 2.))

    def test_native_source_reused_across_controllers(self):
        try:
            import FreeCAD, Part
        except ImportError:
            self.skipTest("Native OCC unavailable")
        from test_folding_brake import session
        from freecad.bendseq.folding_brake import geometry as g
        s, p = session(native=True), FoldingProfile()
        row = next(candidates(p, 100.))
        args = s, s.controller.operation_steps, 0, p, row
        pose = g.Pose("CLAMP", 0., 0., 0.)
        with patch.object(g, "machine_shapes", wraps=g.machine_shapes) as build:
            first = g.Geometry(*args)
            first.at(pose)
            second = g.Geometry(*args)
            second.at(pose)
            self.assertEqual(build.call_count, 1)
            self.assertIsNot(first.machine_cache[0][1], second.machine_cache[0][1])
            g.Geometry(*args[:-1], replace(row, opposite=True)).at(pose)
            self.assertEqual(build.call_count, 2)
        cache = mesh.PanelGeometry.for_session(s)
        data = cache.prepare(s, s.fold_state, lambda: None)
        self.assertIs(cache, mesh.PanelGeometry.for_session(s))
        self.assertIs(data, cache.prepare(s, s.fold_state, lambda: None))
        for k, shape in data[1].items():
            self.assertIs(shape, second.panel_cache[k])

    def test_native_auto_and_worker_agree(self):
        try:
            import FreeCAD, Part
        except ImportError:
            self.skipTest("Native OCC unavailable")
        from test_folding_brake import session
        from freecad.bendseq.folding_brake.validation import auto_layout
        from freecad.bendseq.folding_brake.profile import FingerStock
        s = session(native=True)
        args = (s, s.controller.operation_steps, 0, FoldingProfile(stock=(FingerStock(100.,1),)))
        opts = dict(weights=OperationWeights().to_dict(), seconds=60., step_deg=10.)
        reference = auto_layout(*args, **opts)
        self.assertEqual(reference[1].status, "SAMPLED_CLEAR")
        with NumericJob(lambda: None) as job:
            result = auto_layout(*args, work=FoldingWork(job), **opts)
            self.assertEqual(result, reference)
