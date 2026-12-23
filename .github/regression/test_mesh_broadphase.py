"""Keep the indexed broad phase equivalent to the exhaustive triangle scan."""
from collections import namedtuple
from random import Random
from time import perf_counter
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh


def sample(chunks):
    with patch.object(mesh, "_sheet_geometry", return_value=iter(chunks)):
        return mesh.run_inline(mesh._sheet_sample(None, None, None, None, lambda: None))


def tool(z):
    triangle = ((0., 0., z), (10., 0., z), (0., 10., z))
    return mesh._tree([(mesh._bounds(triangle), triangle)], lambda: None)


def scan(data, trees, stroke=0., reported=()):
    return mesh._crossing_pairs(data, trees, reported, stroke, float("inf"),
                                lambda: False, indexed=True)


class BroadPhaseTests(TestCase):
    def test_skip_entire_far_components_and_keep_original_indices(self):
        crossing = ((1., 1., -1.), (1., 1., 1.), (2., 1., 1.))
        far = tuple((x+1000, y, z) for x, y, z in crossing)
        chunks = (("far", far, ((0, 1, 2),)*1000),
                  ("A", crossing, ((0, 1, 2),)),
                  ("B", crossing, ((0, 1, 2),)),
                  ("A", crossing, ((0, 1, 2),)))
        indexed = sample(chunks)
        trees = (("punch", tool(0.)), ("die", tool(0.)), ("clamps", tool(0.)))
        exhaustive = scan(tuple(indexed), trees)
        with patch.object(mesh, "_crosses_tool", wraps=mesh._crosses_tool) as narrow:
            self.assertEqual(scan(indexed, trees), exhaustive)
            self.assertEqual(narrow.call_count, 6)
        self.assertEqual(exhaustive[0], (1000, ("punch", "A")))
        for stroke in (-1., 0., 1., 10.):
            reported = {("punch", "A"), ("clamps", "B")}
            self.assertEqual(scan(indexed, trees, stroke, reported),
                             scan(tuple(indexed), trees, stroke, reported))

    def test_random_geometry_every_stroke_and_interleaved_components(self):
        rng = Random(7741)
        trees = (("clamps", tool(2.)), ("die", tool(0.)), ("punch", tool(0.)))
        for n in range(50):
            chunks = []
            for k in range(12):
                x, y, z = (rng.uniform(-8., 10.) for _ in range(3))
                vertices = tuple((x+rng.uniform(-2., 2.), y+rng.uniform(-2., 2.), z+rng.uniform(-2., 2.))
                                 for _ in range(30))
                chunks.append((str(k % 5), vertices, tuple((i, i+1, i+2) for i in range(0, 30, 3))))
            indexed = sample(chunks)
            raw = tuple(indexed)
            for stroke in (-9., 0., .12345678, 4., 10.):
                reported = {(trees[n % 3][0], str(n % 5))}
                self.assertEqual(scan(indexed, trees, stroke, reported), scan(raw, trees, stroke, reported))

    def test_cache_and_cancellation_remain_bounded(self):
        crossing = ((1., 1., -1.), (1., 1., 1.), (2., 1., 1.))
        indexed = sample((("A", crossing, ((0, 1, 2),)),))
        trees = (("punch", tool(0.)), ("die", tool(0.)))
        samples = mesh.SheetSamples()
        for k in range(14):
            samples.remember(k, indexed)
        self.assertEqual(len(samples.poses), 12)
        oversized = mesh._SheetSample(indexed.parts, indexed.component_bounds, 1, 73000)
        samples = mesh.SheetSamples()
        samples.remember(1, oversized)
        self.assertFalse(samples.poses)
        def pairs(keys, excluded=()):
            return mesh.run_inline(mesh._sample_pairs(samples, keys, indexed, trees, excluded, 0., float("inf")))
        first = pairs({"punch": 1, "die": 1})
        self.assertEqual(pairs({"punch": 2, "die": 1}), first)
        self.assertEqual(pairs({"punch": 3, "die": 1}, {("punch", "A")}), first[1:])
        self.assertNotIn(3, samples.crossings["punch"])
        with self.assertRaises(mesh.MeshBudgetExpired):
            mesh._crossing_pairs(indexed, trees, (), 0., float("inf"), lambda: True)
        with self.assertRaises(mesh.MeshBudgetExpired):
            mesh._crossing_pairs(indexed, trees, (), 0., perf_counter()-1., lambda: False)
        with self.assertRaises(ValueError):
            sample((("invalid", ((0., 0., float("nan")), *crossing[1:]), ((0, 1, 2),)),))

    def test_native_screen_preserves_accurate_occ_result_and_sample_count(self):
        try:
            import FreeCAD as App
            import Part
        except ImportError:
            self.skipTest("requires FreeCAD solids")
        from freecad.bendseq.core.kinematics2d.native_tool_loader import LoadedTool
        from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D

        pose = namedtuple("Pose", "rotation translation")(
            ((1, 0, 0), (0, 1, 0), (0, 0, 1)), (0, 0, 0))
        sheet = Part.makeBox(100, 30, 2)
        solid = Part.makeBox(100, 10, 5)
        solid.translate(App.Vector(-90, 4, 0))
        punch = LoadedTool("P", "PUNCH", "", solid, solid, 0, 90)
        _, tree = mesh._prepared_mesh("punch", punch, lambda: None, True)
        vertices, facets = sheet.tessellate(.1)
        chunks = (("panel", tuple(tuple(v) for v in vertices), tuple(map(tuple, facets))),)
        raw = tuple(sample(chunks))

        class Panels:
            def prepare_steps(self, *args):
                yield None
                return {}, {"panel": sheet}

        class Cycle:
            upper_z_mm = contact_z_mm = bottom_z_mm = 1.
            active_bend_id = "B01"
            current_angle_deg = target_angle_deg = 0.
            coupled_kinematics = NS(stroke_for_angle=lambda _: 0.)

            def __init__(self, sequence, tooling, config):
                self.sequence = sequence

            def _sync_bounds_and_orientation_for_active_bend(self):
                pass

            def current_workpiece_placement_3d(self):
                return pose

        def trees(*args):
            yield None
            return {"punch": (punch, tree)}

        state = NS(bends={"B01": NS(axis_xyz=((0, 0, 0), (100, 0, 0)))},
                   angles={}, transforms={"panel": pose}, set_angle=lambda *_: None)
        sequence = NS(fold_state=state, reset=lambda: None, select_operation=lambda _: None,
                      active_operation_id="B01")
        setup = ToolingSetup2D(match_active_bend_length=True, virtual_segments=(((100, "right", 12),), ()))
        preview = NS(sequence=sequence, tooling=setup, config=None,
                     loading_orientation_by_bend={}, assisted_retract_preview_bends=set())

        def run(**kwargs):
            result = mesh.screen_mesh_sequence(NS(), preview, ("B01",), panel_geometry=Panels(), **kwargs)
            result.pop("elapsed_seconds")
            return result

        with patch.multiple(mesh, PressCycleController=Cycle, _native_tool_trees=trees):
            with patch.object(mesh, "_sheet_triangles", return_value=raw):
                expected = run()
            with patch.object(mesh, "_sheet_geometry", side_effect=lambda *args: iter(chunks)):
                self.assertEqual(run(), expected)
                self.assertEqual(expected["samples"], 15)
                self.assertEqual(expected["completed"], ["B01"])
                self.assertTrue(expected["conditional_findings"])
                self.assertFalse(expected["findings"] or expected["unresolved"])
                cache = mesh.SheetSamples()
                first = run(sheet_samples=cache)
                self.assertEqual(run(sheet_samples=cache), first)
                self.assertGreater(cache.hits, 0)
