import unittest

from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import (
    _bounds, _crosses_tool, _tree,
)


class TriangleMeshScreenTests(unittest.TestCase):
    def test_bvh_detects_transverse_triangle_surface_crossing(self):
        sheet = ((0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (0.0, 2.0, 0.0))
        tool = ((0.5, -1.0, -1.0), (0.5, 2.0, -1.0), (0.5, 0.0, 1.0))
        tree = _tree([(_bounds(tool), tool)], lambda: None)
        self.assertTrue(_crosses_tool(sheet, tree, 0.0, lambda: None))

    def test_bvh_rejects_separated_triangle_bounds(self):
        sheet = ((0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (0.0, 2.0, 0.0))
        tool = ((10.0, 10.0, 10.0), (11.0, 10.0, 10.0), (10.0, 11.0, 10.0))
        tree = _tree([(_bounds(tool), tool)], lambda: None)
        self.assertFalse(_crosses_tool(sheet, tree, 0.0, lambda: None))

    def test_bvh_budget_expiration_propagates(self):
        sheet = ((0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (0.0, 2.0, 0.0))
        tool = ((0.5, -1.0, -1.0), (0.5, 2.0, -1.0), (0.5, 0.0, 1.0))
        tree = _tree([(_bounds(tool), tool)], lambda: None)

        class BudgetExpired(Exception):
            pass

        def expired():
            raise BudgetExpired()

        with self.assertRaises(BudgetExpired):
            _crosses_tool(sheet, tree, 0.0, expired)


if __name__ == "__main__":
    unittest.main()
