"""Ensure the bounded search keeps the original ordering and budget semantics."""
from random import Random
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace as NS

from freecad.bendseq.commands.auto_tooling import _die_layouts
from freecad.bendseq.core.kinematics2d import segment_assembly_planner as planner
from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import _pierces


class SearchEfficiency(TestCase):
    def test_best_die_matches_full_search_including_truncation(self):
        rng = Random(340)
        for _ in range(100):
            stock = [dict(length_mm=k, quantity=rng.randrange(5)) for k in (3.25, 5, 10, 15, 25)]
            length = rng.randrange(1, 180)
            budget = rng.choice([8, 70, 1000])
            args = stock, length, 25, budget
            full, limited = planner._segment_combinations(*args)
            self.assertEqual(planner._segment_combinations(*args, best_die_only=True),
                             (full[:1], limited))
            full, limited = planner._segment_combinations(*args, shortfall_mm=10)
            valid = [item for item in full if sum(n for _, n in item[1]) <= 4]
            valid.sort(key=lambda item: (item[0] < length-1e-6, abs(item[0]-length),
                                         sum(n for _, n in item[1])))
            self.assertEqual(planner._segment_combinations(
                *args, shortfall_mm=10, best_die_only=True, max_segments=4), (valid[:1], limited))

    def test_shared_stock_keeps_separate_die_identities(self):
        dies = [NS(tool_id=k) for k in "ABC"]
        stock = [dict(length_mm=50, quantity=2), dict(length_mm=25, quantity=1)]
        with patch.object(planner, "_segment_combinations", wraps=planner._segment_combinations) as search:
            ranked, layouts = _die_layouts(dies, dict(A=stock, B=stock[::-1], C=stock[:1]), 125, 0)
        self.assertEqual(search.call_count, 2)
        self.assertEqual(ranked, dies)
        self.assertEqual(layouts["A"], layouts["B"])
        self.assertNotIn("C", layouts)

    def test_open_triangle_and_segment_boundaries(self):
        triangle = ((0.,0.,0.), (1.,0.,0.), (0.,1.,0.))
        for x, y, expected in ((.25,.25,True), (.5,.5,False), (0,.5,False),
                               (1e-7,.1,False), (1.01e-7,.1,True), (.9,.9,False)):
            self.assertEqual(_pierces((x,y,-1.), (x,y,1.), triangle), expected)
        self.assertFalse(_pierces((.25,.25,0.), (.25,.25,1.), triangle))

    def test_profile_fingerprints_are_local_to_one_save(self):
        from unittest.mock import Mock
        from freecad.bendseq.commands.operation_storage import capture
        profile = NS(tool_id="P", name="Punch", to_dict=Mock(return_value={"length": 100}))
        setup = NS(punch=profile, die=None, length_override_mm=None,
                   die_length_override_mm=None, match_active_bend_length=False)
        tools = dict(A=setup, B=setup)
        steps = [NS(operation_id=k) for k in tools]
        panel = NS(session=NS(controller=NS(operation_steps=steps)),
                   _operation_tools=lambda: tools, _operation_overrides=tools)
        first = capture(panel)
        profile.to_dict.assert_called_once()
        self.assertEqual(first["A"], first["B"])
        profile.to_dict.return_value = {"length": 101}
        self.assertNotEqual(capture(panel)["A"], first["A"])
        self.assertEqual(profile.to_dict.call_count, 2)

    def test_inventory_parse_cache_keeps_rows_private_and_checks_contents(self):
        import os
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as root:
            source = Path(root) / "D.FCStd"
            sidecar = source.with_suffix(".tooling.json")
            raw = json.dumps({"metadata": {"segments": [{"length_mm": 100, "quantity": 2}]}})
            sidecar.write_text(raw, encoding="utf-8")
            before = sidecar.stat()
            planner._cached_positions.cache_clear()
            rows = planner.read_positions(source)
            rows[0]["quantity"] = 999
            self.assertEqual(planner.read_positions(source)[0]["quantity"], 2)
            self.assertEqual(planner._cached_positions.cache_info().hits, 1)
            sidecar.write_text(raw.replace(': 2}', ': 3}'), encoding="utf-8")
            os.utime(sidecar, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertEqual(sidecar.stat().st_size, before.st_size)
            self.assertEqual(planner.read_positions(source)[0]["quantity"], 3)
            sidecar.write_text(' ' * 17000 + raw, encoding="utf-8")
            cached = planner._cached_positions.cache_info()
            self.assertEqual(planner.read_positions(source)[0]["quantity"], 2)
            self.assertEqual(planner._cached_positions.cache_info(), cached)
            planner._cached_positions.cache_clear()
