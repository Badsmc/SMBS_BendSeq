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
