"""Exact collision checks on one stationary sheet against moving tools."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
from freecad.bendseq.core.kinematics2d import native_bend_solid_3d as solids

try:
    import FreeCAD as App
    import Part
except ImportError:
    Part = None


@unittest.skipIf(Part is None, "requires FreeCAD solids")
class PoseTests(unittest.TestCase):
    def test_share_only_sheet_and_recompute_each_overlap(self):
        pose = SimpleNamespace(rotation=((1, 0, 0), (0, 1, 0), (0, 0, 1)), translation=(0, 0, 0))
        state = SimpleNamespace(bends={}, transforms={"P": pose})
        prisms = {"P": Part.makeBox(100, 30, 2)}
        cache = {}

        def check(x, z):
            tool = Part.makeBox(100, 10, 5)
            tool.translate(App.Vector(x, 0, z))
            return mesh._confirm_crossing(None, state, "P", pose, tool, prisms, lambda: None,
                                          end_zone_length=(12, 12), pose_shapes=cache)

        with patch.object(solids, "_apply_rigid_transform", wraps=solids._apply_rigid_transform) as move:
            end = check(-90, 1)
            central = check(0, 1)
            clear = check(0, 3)
            self.assertEqual(move.call_count, 2)
            self.assertIs(end[3], central[3])
            self.assertAlmostEqual(end[0], 100)
            self.assertTrue(end[2])
            self.assertAlmostEqual(central[0], 1000)
            self.assertFalse(central[2])
            self.assertEqual(clear[:3], (0., None, False))
            cache.clear()
            pose.translation = (0, 0, 10)
            self.assertEqual(check(0, 1)[:3], (0., None, False))
            self.assertEqual(move.call_count, 4)

    def test_punch_reuse_respects_height_mount_and_end_cutouts(self):
        from collections import namedtuple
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
        triangles = tuple(("panel", tuple(tuple(vertices[i]) for i in face)) for face in facets)

        class Panels:
            def prepare_steps(self, *args):
                yield None
                return {}, {"panel": sheet}

        class Cycle:
            upper_z_mm = contact_z_mm = bottom_z_mm = 1.
            active_bend_id = "B01"
            current_angle_deg = target_angle_deg = 0.
            coupled_kinematics = SimpleNamespace(stroke_for_angle=lambda _: 0.)

            def __init__(self, sequence, tooling, config):
                self.sequence = sequence

            def _sync_bounds_and_orientation_for_active_bend(self):
                pass

            def current_workpiece_placement_3d(self):
                return pose

        def trees(*args):
            yield None
            return {"punch": (punch, tree)}

        state = SimpleNamespace(bends={"B01": SimpleNamespace(axis_xyz=((0, 0, 0), (100, 0, 0)))},
                                angles={}, transforms={"panel": pose}, set_angle=lambda *_: None)
        sequence = SimpleNamespace(fold_state=state, reset=lambda: None, select_operation=lambda _: None,
                                   active_operation_id="B01")
        setup = ToolingSetup2D(match_active_bend_length=True, virtual_segments=(((100, "right", 12),), ()))
        preview = SimpleNamespace(sequence=sequence, tooling=setup, config=None,
                                  loading_orientation_by_bend={}, assisted_retract_preview_bends=set())
        cache = mesh.SheetSamples()

        def run():
            result = mesh.screen_mesh_sequence(SimpleNamespace(), preview, ("B01",),
                                               panel_geometry=Panels(), sheet_samples=cache)
            self.assertEqual(result["completed"], ["B01"], result)
            self.assertFalse(result["unresolved"])
            self.assertEqual(result["samples"], 15)
            return result["findings"], result["conditional_findings"]

        with patch.multiple(mesh, PressCycleController=Cycle, _native_tool_trees=trees,
                            _sheet_triangles=lambda *args: triangles):
            first = run()
            self.assertEqual(len(first[1]), 1)
            self.assertEqual(run(), first)
            self.assertEqual(cache.occ_calls, 1)
            self.assertEqual(cache.occ_hits["punch"], 1)
            setup.virtual_segments = ((), ())
            self.assertEqual(len(run()[0]), 1)
            self.assertEqual(cache.occ_calls, 2)
            Cycle.upper_z_mm = Cycle.contact_z_mm = Cycle.bottom_z_mm = 10.
            self.assertEqual(run(), ([], []))
            skipped = cache.skips["punch"]
            self.assertEqual(run(), ([], []))
            self.assertEqual(cache.skips["punch"] - skipped, 15)
            Cycle.upper_z_mm = Cycle.contact_z_mm = Cycle.bottom_z_mm = 1.
            from dataclasses import replace
            punch = replace(punch, punch_reversed=True)
            self.assertEqual(len(run()[0]), 1)
            self.assertEqual(cache.occ_calls, 3)
