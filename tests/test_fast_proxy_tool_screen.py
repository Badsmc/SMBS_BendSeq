import unittest
from types import SimpleNamespace as NS

from freecad.bendseq.core.kinematics2d.fast_proxy_tool_screen import (
    prepare_proxy_tools, simplify_tool_ring,
)


class FastProxyToolScreenTests(unittest.TestCase):
    def test_simplification_preserves_polygon_area(self):
        ring = (
            (0.0, 0.0), (5.0, 0.0), (10.0, 0.0),
            (10.0, 5.0), (10.0, 10.0), (5.0, 10.0),
            (0.0, 10.0), (0.0, 5.0),
        )
        simplified = simplify_tool_ring(ring, tolerance_mm=0.35)
        self.assertGreaterEqual(len(simplified), 4)
        self.assertLessEqual(len(simplified), len(ring))

        def area(points):
            return abs(sum(
                p[0] * q[1] - q[0] * p[1]
                for p, q in zip(points, points[1:] + points[:1])
            )) * 0.5

        self.assertAlmostEqual(area(simplified), area(ring), places=6)

    def test_proxy_tools_require_verified_source_profiles(self):
        class Profile:
            tool_id = "T-1"
            validation_status = NS(value="UNVERIFIED")
            def local_polygons(self, arc_segments=12):
                return ((0, 0), (10, 0), (10, 5), (0, 5)), ()

        tooling = NS(punch=Profile(), die=Profile())
        self.assertIsNone(prepare_proxy_tools(tooling))

    def test_verified_profiles_are_used_without_invented_die_datums(self):
        class Profile:
            validation_status = NS(value="GEOMETRY_VERIFIED")
            def __init__(self, tool_id):
                self.tool_id = tool_id
                self.die_datums = None
            def local_polygons(self, arc_segments=12):
                return ((0, 0), (10, 0), (10, 5), (0, 5)), ()

        tooling = NS(
            punch=Profile("P-1"),
            die=Profile("D-1"),
        )
        proxies = prepare_proxy_tools(tooling)
        self.assertIsNotNone(proxies)
        self.assertEqual(proxies.punch.tool_id, "P-1")
        self.assertEqual(proxies.die.tool_id, "D-1")
        self.assertIsNone(proxies.die_opening_mm)
        self.assertIsNone(proxies.die_shoulder_radius_mm)


if __name__ == "__main__":
    unittest.main()
