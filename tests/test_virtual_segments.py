import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS

from freecad.bendseq.commands.auto_tooling import candidate_setup, segment_summary
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.core.kinematics2d.segment_assembly_planner import write_inventory
from freecad.bendseq.core.kinematics2d.virtual_segments import cutouts, preview_spans
from freecad.bendseq.ui.tool_segment_display import virtual_display_sections


class VirtualSegmentsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = ToolingSetup2D(match_active_bend_length=True)
        self.punch, self.die = [
            NS(source_file=Path(tmp.name)/kind/"model.FCStd") for kind in ("punch", "die")]
        for tool in (self.punch, self.die):
            tool.source_file.parent.mkdir()
            tool.source_file.touch()
        write_inventory(self.punch.source_file, [
            dict(length_mm=100, quantity=1, cutout_mm=10, cutout_side="left"),
            dict(length_mm=100, quantity=1, cutout_mm=15, cutout_side="right")])

    def test_virtual_stock_is_per_operation_and_independent(self):
        pair = candidate_setup(self.base, self.punch, self.die, 195)
        top, bottom = pair.virtual_segments
        self.assertEqual(cutouts(top), (10, 15))
        self.assertEqual(bottom, ())
        self.assertEqual(preview_spans(top, 195), ((-97.5, 0), (0, 97.5)))
        self.assertIn("100", segment_summary(pair))
        self.assertFalse(self.base.virtual_segments)
        write_inventory(self.die.source_file, [dict(length_mm=65, quantity=3)])
        second = candidate_setup(self.base, self.punch, self.die, 195)
        self.assertEqual(len(second.virtual_segments[1]), 3)
        self.assertTrue(second.match_active_bend_length)
        self.assertIsNone(second.tool_assembly)

    def test_inventory_quantity_and_cutout_limits(self):
        pair = candidate_setup(self.base, self.punch, self.die, 95)
        self.assertEqual(len(pair.virtual_segments[0]), 1)
        self.assertEqual(cutouts(pair.virtual_segments[0]), (0, 15))
        missing = candidate_setup(self.base, self.punch, self.die, 201)
        self.assertEqual(missing.virtual_segments, ((), ()))

    def test_colored_pieces_preserve_native_surface(self):
        triangles = [((-5,0,0), (5,0,0), (5,10,0))]
        pieces = list(virtual_display_sections(triangles, [(-5,-1), (-1,2), (2,5)]))
        self.assertEqual(len(pieces), 3)
        area = 0
        for _, (lo, hi), facets in pieces:
            for a,b,c in facets:
                self.assertTrue(all(lo <= p[0] <= hi for p in (a,b,c)))
                area += abs((b[0]-a[0])*(c[1]-a[1])-(c[0]-a[0])*(b[1]-a[1]))/2
        self.assertAlmostEqual(area, 50)

    def test_autopick_prefers_stocked_clear_pair_and_lists_its_punches(self):
        from unittest.mock import patch
        from freecad.bendseq.commands import auto_tooling as auto
        write_inventory(self.die.source_file, [dict(length_mm=100, quantity=2)])
        tools = [NS(), self.punch, NS(), self.die]
        for i, t in enumerate(tools):
            t.kind = auto.ToolKind.PUNCH if i < 2 else auto.ToolKind.DIE
            t.tool_id = str(i)
            t.validation_status = auto.ValidationStatus.GEOMETRY_VERIFIED
        session = NS(fold_state=NS(bends={"B": NS(axis_xyz=((0,0,0),(195,0,0)))}))
        steps = [NS(operation_id="B", bend_id="B")]
        clear = dict(pending=[], unresolved=[], samples=15, findings=[], conditional_findings=[])
        for order in (tools, [tools[1], tools[0], *tools[2:]]):
            for blocked_alternative in (False, True):
                with self.subTest(punch_order=order[0].tool_id, blocked=blocked_alternative):
                    options, calls = {}, []

                    def screen(*args, operation_tools, **kwargs):
                        pair = operation_tools["B"]
                        calls.append((pair.punch.tool_id, pair.die.tool_id))
                        if blocked_alternative and pair.punch is tools[0] and pair.die is self.die:
                            return dict(clear, conditional_findings=[{"operation": "B"}])
                        return clear

                    with patch.object(auto, "screen_mesh_sequence", side_effect=screen):
                        chosen, blocked, errors = auto.select_tools(
                            session, NS(tooling=self.base), steps, order, 30, 0.001,
                            lambda *args: None, alternatives=options)
                    self.assertFalse(blocked or errors)
                    self.assertIs(chosen["B"].punch, self.punch)
                    self.assertIs(chosen["B"].die, self.die)
                    self.assertEqual(calls.count((tools[0].tool_id, self.die.tool_id)), 1)
                    self.assertEqual({p.tool_id for p in options["B"]},
                                     {self.punch.tool_id} if blocked_alternative else {"0", "1"})

    def test_copied_profile_uses_stock_beside_active_library_model(self):
        from freecad.bendseq.core.kinematics2d.parametric_tool import (
            build_contour, dxf_text, starter_recipes,
        )
        from freecad.bendseq.core.kinematics2d.tooling_25d import (
            ToolLibrary25D, import_tool_from_dxf,
        )
        from freecad.bendseq.core.kinematics2d.virtual_segments import inventory
        with TemporaryDirectory() as tmp:
            lib = ToolLibrary25D(Path(tmp) / "v26-3" / "BendSeq" / "toollibrary")
            old = Path(tmp) / "v1-1" / "BendSeq" / "toollibrary" / "punch"
            old.mkdir(parents=True)
            recipe = next(r for r in starter_recipes() if r.kind == "punch")
            dxf = old / "profile.dxf"
            dxf.write_text(dxf_text(build_contour(recipe)), encoding="ascii")
            tid = "AP_1017_88°_H104,65_R0,8"
            profile = import_tool_from_dxf(dxf, "punch", tool_id=tid, length_mm=100)
            previous = old / (tid + ".FCStd")
            local = lib.punch_dir / previous.name
            previous.write_bytes(b"same model")
            local.write_bytes(previous.read_bytes())
            profile.source_file = str(previous)
            profile.source_format = "FCSTD"
            profile.punch_reversed = True
            lib.save_tool(profile)
            write_inventory(previous, [])
            write_inventory(local, [dict(length_mm=100, quantity=2)])
            for reader in (lib, ToolLibrary25D(lib.library_root)):
                punch, = reader.list_tools("punch")
                self.assertEqual(Path(punch.source_file), local)
                self.assertTrue(punch.punch_reversed)
                self.assertEqual(inventory(punch)[0], "LOADED")
                pair = candidate_setup(self.base, punch, self.die, 173.6)
                self.assertEqual(len(pair.virtual_segments[0]), 2)
                self.assertEqual(preview_spans(pair.virtual_segments[0], 173.6),
                                 ((-86.8, 0), (0, 86.8)))

    def test_virtual_seams_stay_on_actual_clamps(self):
        from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
        from freecad.bendseq.core.kinematics2d.virtual_segments import layout
        from dataclasses import replace
        config = replace(ClampConfig.from_defaults(), clamp_count=10, width_mm=150,
                         gap_between_mm=50, repositionable=True)
        write_inventory(self.punch.source_file, [
            dict(length_mm=100, quantity=1, cutout_mm=10, cutout_side="left"),
            dict(length_mm=100, quantity=1, cutout_mm=10, cutout_side="right"),
            *[dict(length_mm=n, quantity=2) for n in (100, 50, 25, 20, 15)]])
        for length in (173.6, 194.6, 195):
            parts = layout(self.punch, length, punch=True, clamps=config)
            self.assertTrue(parts)
            total = sum(row[0] for row in parts)
            self.assertEqual(total, 175 if length == 173.6 else 195)
            for span in (length, total):
                for _, joint in preview_spans(parts, span)[:-1]:
                    self.assertTrue(any(abs(joint-x) < 75 for x in config.centres_mm))

    def test_center_gap_rejects_pair_and_cache_respects_clamps(self):
        from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
        from dataclasses import replace
        gap = replace(ClampConfig.from_defaults(), positions_mm=(-100., 100.), width_mm=150, gap_between_mm=50)
        self.assertIsNone(candidate_setup(self.base, self.punch, self.die, 195, gap))
        center = replace(gap, positions_mm=(0.,), min_clamps_under_punch=1)
        pair = candidate_setup(self.base, self.punch, self.die, 195, center)
        self.assertEqual(cutouts(pair.virtual_segments[0]), (10, 15))
