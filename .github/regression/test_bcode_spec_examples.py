"""Public B-Code 1.0 fixtures must remain compatible with the real codec.

No new runtime/test dependency; optional JSON Schema validation is performed
when jsonschema is present. Native binding requires FreeCAD/Part.
"""
import json
from dataclasses import replace
from pathlib import Path
from unittest import TestCase

from freecad.bendseq.bcode import dumps, loads, to_json
from freecad.bendseq.bcode.interpreter import prepare_timeline
from freecad.bendseq.bcode.validator import validate
from freecad.bendseq.folding_brake.program import bound, is_folding

ROOT = next(parent for parent in Path(__file__).resolve().parents
            if (parent / "package.xml").is_file())
DOCS = ROOT / "docs" / "bcode"
EXAMPLES = DOCS / "examples"
NAMES = ("cnc-minimal", "cnc-staged", "cnc-station", "folding-staged")


class BCodeSpecExamples(TestCase):
    def test_text_json_roundtrip_and_machine_scope(self):
        for name in NAMES:
            with self.subTest(example=name):
                bcode = loads((EXAMPLES / (name + ".bcode")).read_bytes())
                equivalent = loads((EXAMPLES / (name + ".json")).read_bytes())
                self.assertEqual(bcode, equivalent)
                self.assertEqual(loads(dumps(bcode)), bcode)
                self.assertEqual(loads(to_json(bcode)), bcode)
                self.assertEqual((bcode.version, bcode.units), ("1.0", "MM"))
                self.assertEqual(is_folding(bcode), name.startswith("folding"))
                self.assertTrue(all(op.collision == "UNCHECKED" for op in bcode.operations))
        self.assertEqual(len(loads((EXAMPLES / "cnc-station.bcode").read_bytes()).stations), 1)

    def test_stage_and_cross_mode_rejection(self):
        cnc = loads((EXAMPLES / "cnc-staged.bcode").read_bytes())
        fold = loads((EXAMPLES / "folding-staged.bcode").read_bytes())
        self.assertEqual([o.step() for o in cnc.operations], [o.step() for o in fold.operations])
        for bad in (replace(cnc, version="2.0"), replace(cnc, units="INCH"),
                    replace(cnc, operations=cnc.operations[:-1]),
                    replace(cnc, operations=cnc.operations + (cnc.operations[-1],)),
                    replace(fold, gauge={"width_s_mm": 1}),
                    replace(fold, operations=(replace(fold.operations[0], rotate=180), *fold.operations[1:]))):
            with self.subTest(bad=bad.version, units=bad.units), self.assertRaises(ValueError):
                validate(bad)
        for bad in ('{"version":"1.0","version":"2.0"}',
                    'BEND B01\nANGLE NaN\nEND_BEND\nEND_PROGRAM',
                    dumps(cnc) + 'G01 X10\n', dumps(cnc).replace('ANGLE 30.0','ANGLE 30.0\nANGLE 40')):
            with self.assertRaises(ValueError):
                loads(bad)

    def test_canonical_json_schema(self):
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            self.skipTest("optional JSON Schema authoring validator not installed")
        schema = json.loads((DOCS / "bcode-1.0.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        checker = Draft202012Validator(schema)
        for name in NAMES:
            data = json.loads((EXAMPLES / (name + ".json")).read_text(encoding="utf-8"))
            self.assertTrue(checker.is_valid(data), name)
        sample = json.loads((EXAMPLES / "folding-staged.json").read_text(encoding="utf-8"))
        sample["operations"][0]["rotate"] = 180
        self.assertFalse(checker.is_valid(sample))
        sample["operations"][0]["rotate"] = 0
        sample["options"]["retract_warning"] = True
        self.assertFalse(checker.is_valid(sample))

    def test_native_bound_examples(self):
        try:
            import FreeCAD, Part  # noqa: F401
        except ImportError:
            self.skipTest("requires native FreeCAD/Part")
        from freecad.bendseq.integration.dxf_manual import build_session, read_lines
        from freecad.bendseq.bcode.generator import signature
        from freecad.bendseq.bcode.runtime import resolve_settings
        source = EXAMPLES / "sample.dxf"
        session = build_session(str(source), read_lines(source), {4:90.,5:-45.}, 1.5, 2., .4)
        cnc = loads((EXAMPLES / "cnc-staged.bcode").read_bytes())
        fold = loads((EXAMPLES / "folding-staged.bcode").read_bytes())
        self.assertEqual(signature(session), cnc.geometry)
        session.fold_state, session.controller = prepare_timeline(session, cnc)
        self.assertEqual([o.step() for o in cnc.operations], list(session.controller.operation_snapshot()))
        cfg, mode, cycle = resolve_settings(cnc)
        self.assertIsNotNone(cfg); self.assertIsNotNone(cycle)
        profile, layouts = bound(session, fold)
        self.assertTrue(profile.geometry_estimated)
        self.assertEqual(set(layouts), {o.id for o in fold.operations})
        self.assertTrue(all(layout.lengths_mm == (100.,) for layout in layouts.values()))
        with self.assertRaises(ValueError):
            bound(session, replace(fold, geometry="v2:" + "0" * 64))
