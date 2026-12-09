import unittest

from freecad.bendseq.core.kinematics2d.backgauge_2d import (
    outermost_rear_panel_edge,
)
from freecad.bendseq.core.kinematics2d.machine_pose_solver import _rear_edges


class BackgaugeRearEdgeTests(unittest.TestCase):
    def test_external_panel_is_selected_when_it_extends_behind_fixed_panel(self):
        section = {
            "fixed_polygon": ((10, 0), (40, 0), (40, 2), (10, 2)),
            "moving_polygon": ((5, 0), (25, 0), (25, 2), (5, 2)),
            "other_panel_polygons": (
                ("PANEL_OUTER", ((20, -1), (65, -1), (65, 1), (20, 1))),
            ),
        }
        self.assertEqual(
            outermost_rear_panel_edge(section),
            ("PANEL_OUTER", 65.0, 0.0),
        )

    def test_operator_side_extent_is_never_used_as_rear_edge(self):
        section = {
            "fixed_polygon": ((-80, 0), (-20, 0), (-20, 2), (-80, 2)),
            "moving_polygon": (),
            "other_panel_polygons": (),
        }
        self.assertIsNone(outermost_rear_panel_edge(section))

    def test_machine_pose_ranks_outermost_panel_first(self):
        class Bend:
            fixed_panel = "FIXED"
            moving_panel = "MOVING"

        section = {
            "fixed_polygon": ((10, 0), (40, 0), (40, 2), (10, 2)),
            "moving_polygon": (),
            "other_panel_polygons": (
                ("OUTER", ((20, -1), (65, -1), (65, 1), (20, 1))),
            ),
        }
        edges = _rear_edges(section, Bend(), 0.0)
        self.assertEqual(edges[0].panel_id, "OUTER")
        self.assertEqual(edges[0].distance_mm, 65.0)
        self.assertEqual(edges[0].height_mm, 0.0)


if __name__ == "__main__":
    unittest.main()
