from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest

from freecad.bendseq.core.kinematics2d.segment_assembly_planner import (
    read_inventory, read_positions, write_inventory, punch_cutouts,
)
from freecad.bendseq.core.kinematics2d.native_collision_3d import (
    _classify_validated_punch_overlap_zones as classify,
    PunchCollisionZoneClassification as Zone,
)


class PunchCutouts(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "punch" / "test.FCStd"
        self.path.parent.mkdir()
        self.path.touch()
        self.tooling = NS(punch=NS(source_file=str(self.path)))
        self.left = dict(length_mm=100, quantity=1, cutout_side="left", cutout_mm=10)
        self.right = dict(length_mm=100, quantity=1, cutout_side="right", cutout_mm=12)

    def test_equal_length_handed_positions_are_distinct(self):
        write_inventory(self.path, [self.left, self.right])
        self.assertEqual(read_positions(self.path), [self.left, self.right])
        self.assertEqual(read_inventory(self.path), [dict(length_mm=100, quantity=2)])
        self.assertEqual(punch_cutouts(self.tooling), (10, 12))

    def test_no_mirroring_or_implicit_allowance(self):
        write_inventory(self.path, [dict(self.left, quantity=2), dict(self.right, quantity=0)])
        self.assertEqual(punch_cutouts(self.tooling), (10, 0))
        write_inventory(self.path, [dict(length_mm=100, quantity=2)])
        self.assertIsNone(punch_cutouts(self.tooling))

    def test_invalid_cutout_does_not_replace_stock(self):
        write_inventory(self.path, [self.right])
        for width in (0, -1, 100, float("nan")):
            with self.assertRaises(ValueError):
                write_inventory(self.path, [dict(self.left, cutout_mm=width)])
        self.assertEqual(punch_cutouts(self.tooling), (0, 12))

    def test_side_and_full_intersection_extents(self):
        punch = NS(BoundBox=NS(XMin=0, XMax=100))
        def check(widths, *spans):
            solids = [NS(Volume=1, BoundBox=NS(XMin=a, XMax=b, YMin=0, YMax=1,
                                                ZMin=0, ZMax=1)) for a, b in spans]
            return classify(None, punch, widths, _precomputed_common=NS(
                Solids=solids, Volume=len(solids))).classification
        self.assertEqual(check((10, 0), (0, 8)), Zone.END_ZONE_ONLY)
        self.assertEqual(check((10, 0), (95, 100)), Zone.CENTRAL_ZONE)
        self.assertEqual(check((0, 12), (0, 8)), Zone.CENTRAL_ZONE)
        self.assertEqual(check((10, 12), (0, 9), (88, 100)), Zone.END_ZONE_ONLY)
        self.assertNotEqual(check((10, 12), (0, 11)), Zone.END_ZONE_ONLY)
        self.assertEqual(check((60, 40), (0, 5)), Zone.UNCLASSIFIED)
