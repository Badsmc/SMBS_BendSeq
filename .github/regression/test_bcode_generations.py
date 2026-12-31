"""Compatibility with the 1.0 writers before setup, options and tool bindings."""
import json
from dataclasses import replace
from unittest import TestCase
from test_bcode_geometry_restore import session
from freecad.bendseq.bcode import dumps, loads, to_json
from freecad.bendseq.bcode.generator import signature, legacy_signature
from freecad.bendseq.bcode.interpreter import prepare_timeline

# Raw contour and axes as emitted by the first 1.0 writer (61864673).
TEXT = """VERSION 1.0
UNITS MM
MACHINE OFFLINE
THICKNESS 1.5
KFACTOR 0.4
GEOMETRY 3b5d9280629ef768c00a8f248e32547ee246e6d70493a91235b4e49442e02a56
BEND B01
LINE B01
STAGE SINGLE
ANGLE -90.00000000000004
ROTATE 180
PUNCH P01
DIE V12
LOCK_ROTATION true
GAUGE_SAMPLE {"X":99}
COLLISION clear
X 15
END_BEND
END_PROGRAM
"""


class Generations(TestCase):
    def test_text_and_json_generations(self):
        s = session()
        base = json.loads(to_json(loads(TEXT)))
        for key in ("clamps", "cycle", "options", "tool_refs"):
            del base[key]
        del base["operations"][0]["setup"]
        for stage in range(4):
            if stage == 1:
                base.update(clamps={}, cycle={})
                base["operations"][0]["setup"] = {"length_mm": 205}
            if stage == 2:
                base["options"] = {"retract_warning": False}
            if stage == 3:
                base["tool_refs"] = {}
            for raw in (json.dumps(base), dumps(loads(json.dumps(base)))):
                with self.subTest(stage=stage, text=raw.startswith(";")):
                    p = loads("\ufeff"+raw, session=s)
                    prepare_timeline(s, p)
                    self.assertEqual(p.geometry, signature(s))
                    row, = p.operations
                    self.assertEqual((row.axes, row.rotate, row.lock_rotation, row.punch, row.die),
                                     ({"X":15}, 180, True, "P01", "V12"))
                    self.assertEqual((row.collision, row.setup, row.gauge_sample), ("UNCHECKED", {}, {}))
                    self.assertEqual(p.options, base.get("options", {}))
                    self.assertEqual(loads(dumps(p), session=s), p)
                    self.assertEqual(loads(to_json(p), session=s), p)

    def test_raw_compact_rings_and_changed_cutouts(self):
        s = session()
        s.unfold_data.compact = True
        self.assertNotEqual(legacy_signature(s), loads(TEXT).geometry)
        self.assertEqual(loads(TEXT, session=s).geometry, signature(s))
        cut = session(holes=([(70.,20.), (80.,20.), (80.,30.), (70.,30.)],))
        with self.assertRaisesRegex(ValueError, "GEOMETRY"):
            prepare_timeline(cut, loads(TEXT, session=cut))
        with self.assertRaises(ValueError):
            loads(TEXT.replace("1.0", "2.0"), session=s)
        with self.assertRaises(ValueError):
            loads(TEXT.replace("X 15", "X 15\nX 7"), session=s)

    def test_direct_timeline_cannot_bypass_material_binding(self):
        s = session()
        old = loads(TEXT)
        prepare_timeline(s, old)
        for modified in (replace(old, thickness=None), replace(old, kfactor=None),
                         replace(old, kfactor=old.kfactor + 2e-8)):
            with self.assertRaisesRegex(ValueError, "GEOMETRY"):
                prepare_timeline(s, modified)

    def test_original_folding_profile_keeps_assignment(self):
        from test_folding_brake import session as folded, FoldingProfile, candidates, generate, bound
        s, profile = folded(), FoldingProfile()
        layout = next(candidates(profile, 100., True))
        p = generate(s, "Fold", profile, {"B01":layout})
        old = replace(p, geometry=legacy_signature(s))
        data = json.loads(to_json(old))
        row = data["options"]["folding_brake"]["geometry"]
        del row["visual_model"], row["geometry_estimated"]
        row["capacity_material"] = "old"
        upgraded = loads(json.dumps(data), session=s)
        self.assertEqual(upgraded, p)
        self.assertEqual(bound(s, upgraded), (profile, {"B01":layout}))
