from dataclasses import dataclass
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from freecad.bendseq import workbench as wb
from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D
from freecad.bendseq.core.kinematics2d.gauge_preview import centered_gauge_stations


class NxtAndGaugeTest(unittest.TestCase):
    def test_nxt_layout_removes_only_fast(self):
        @dataclass
        class Layout:
            areas: dict
            removed: list

        fast = wb.CMD_FAST
        saved = {
            "SMBSWorkbench": Layout({"top": ["DXF", fast, "Mesh"], "left": ["A"]}, ["B"]),
            "*": Layout({"top": [{"group": "G", "members": [fast, "PDF"]}]}, []),
            "Part": Layout({"top": ["Part"]}, []),
        }
        api = SimpleNamespace(load=saved.get, save=Mock(side_effect=saved.__setitem__), SHARED="*")
        self.assertTrue(wb._sync_nxt_layouts(api, False))
        self.assertFalse(wb._sync_nxt_layouts(api, False))
        self.assertEqual(api.save.call_count, 2)
        self.assertEqual(saved["SMBSWorkbench"].areas, {"top": ["DXF", "Mesh"], "left": ["A"]})
        self.assertEqual(saved["SMBSWorkbench"].removed, ["B", fast])
        self.assertEqual(saved["*"].areas["top"][0]["members"], ["PDF"])

        saved["SMBSWorkbench"].areas["top"].insert(1, wb.CMD_AUTO_TOOLING)
        for enabled in (True, False, True):
            self.assertTrue(wb._sync_nxt_layouts(api, enabled))
            self.assertFalse(wb._sync_nxt_layouts(api, enabled))
            own = saved["SMBSWorkbench"]
            self.assertEqual(own.areas["top"].count(fast), int(enabled))
            self.assertEqual(fast in own.removed, not enabled)
            if enabled:
                self.assertNotIn(fast, saved["*"].removed)

    def test_spacing_keeps_rear_edge_center(self):
        faces = [SimpleNamespace(vertices=[(15, -66.8, 0), (15, 106.8, 0), (0, 0, 0)])]
        left, right = centered_gauge_stations(faces, 2)
        self.assertAlmostEqual(right - left, 86.8)
        self.assertEqual(centered_gauge_stations(faces, 2, 140), (-50, 90))
        self.assertEqual(centered_gauge_stations(faces, 1, 140), (20,))

    def test_spacing_roundtrip(self):
        model = BackgaugeModel2D(10, 10, {}, automatic=True, cad_geometry_enabled=True,
                                 cad_second_station_xm_mm=100, fixed_spacing_mm=140)
        data = model.to_dict()
        self.assertEqual(BackgaugeModel2D.from_dict(data), model)
        del data["fixed_spacing_mm"]
        self.assertEqual(BackgaugeModel2D.from_dict(data).fixed_spacing_mm, 0)
        for value in (float("nan"), -1):
            with self.assertRaises(ValueError):
                BackgaugeModel2D.from_dict(dict(data, fixed_spacing_mm=value))
