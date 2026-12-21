"""Handed end tooling, actual stock sizes and clearance evidence."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.commands import auto_tooling as auto
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig, PunchSegment
from freecad.bendseq.core.kinematics2d.segment_assembly_planner import (
    _validate_clamps, read_positions, write_inventory,
)
from freecad.bendseq.core.kinematics2d.virtual_segments import stationed_punch, preview_spans
from freecad.bendseq.core.kinematics2d.tooling_assembly import native_section_options
from freecad.bendseq.core.kinematics2d.horn_punch import relief_windows, paired_layout
from freecad.bendseq.ui.operation_tooling import operation_setup
from freecad.bendseq.ui import mesh_preferences


class HornStock(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        def profile(name, kind):
            path = Path(tmp.name) / kind.value.lower() / (name + ".FCStd")
            path.parent.mkdir()
            path.touch()
            return NS(tool_id=name, kind=kind, source_file=str(path),
                      validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)
        self.p = profile("P", auto.ToolKind.PUNCH)
        self.d = profile("D", auto.ToolKind.DIE)
        self.base = auto.ToolingSetup2D(match_active_bend_length=True)
        self.rows = [dict(length_mm=100, quantity=1, cutout_mm=10, cutout_side=hand)
                     for hand in ("left", "right")]
        write_inventory(self.p.source_file, self.rows)
        write_inventory(self.d.source_file, [dict(length_mm=835, quantity=1)])
        self.clamps = ClampConfig.from_defaults(tuple(range(-900, 901, 200)))

    def test_move_joint_onto_clamp_without_changing_stock_or_die_length(self):
        write_inventory(self.p.source_file, self.rows + [dict(length_mm=200, quantity=1)])
        setup = operation_setup(self.base, self.p, self.d, 205, 200, self.clamps, die_length=835)
        self.assertEqual(setup.virtual_segments[0], ((100, "left", 10), (100, "right", 10)))
        self.assertEqual(setup.station_xm_mm, -50)
        self.assertEqual(auto._shortfalls(setup, 205), (2.5, 0))
        chain = tuple(PunchSegment(a,b) for a,b in preview_spans(setup.virtual_segments[0], 200, -50))
        self.assertTrue(_validate_clamps(chain, self.clamps))
        for kind in ("punch", "die"):
            self.assertEqual(native_section_options(setup, kind)["section_offsets_xm"], (-50,))
        self.assertEqual(setup.effective_die_length_mm(), 835)
        self.assertFalse(relief_windows(setup))
        self.assertIsNone(paired_layout(self.p, 200, replace(self.clamps, min_clamps_under_punch=3)))

    def test_one_side_is_never_mirrored_and_fillers_are_plain(self):
        write_inventory(self.p.source_file, [dict(self.rows[0], quantity=2)])
        self.assertIsNone(paired_layout(self.p, 200, self.clamps))
        write_inventory(self.p.source_file, self.rows + [dict(length_mm=40, quantity=1)])
        _, parts, valid = stationed_punch(self.p, 240, self.clamps)
        self.assertTrue(valid)
        self.assertEqual(parts, ((100, "left", 10), (40, "", 0), (100, "right", 10)))

    def test_window_data_is_optional_but_must_be_complete_and_positive(self):
        setup = operation_setup(self.base, self.p, self.d, 205, 200, self.clamps)
        for low, high in [(0, 30), (8, 8), (9, 2), (float("nan"), 10)]:
            with self.assertRaises(ValueError):
                write_inventory(self.p.source_file, [dict(self.rows[0], cutout_bottom_mm=low, cutout_top_mm=high)])
        self.assertEqual(read_positions(self.p.source_file), self.rows)
        write_inventory(self.p.source_file, [dict(self.rows[0], cutout_bottom_mm=8, cutout_top_mm=30), self.rows[1]])
        self.assertEqual(relief_windows(setup), (("left", 10, 8, 30),))
        self.assertFalse(relief_windows(replace(setup, length_override_mm=190)))

    def test_limit_is_total_fifteen_and_explicit_zero_is_preserved(self):
        with patch.object(mesh_preferences, "_group", return_value=NS(GetFloat={}.get)):
            self.assertEqual(mesh_preferences.shortfall_limits(), (7.5, 0))
        values = {mesh_preferences.SHORT_KEYS[0]: 0.}
        with patch.object(mesh_preferences, "_group", return_value=NS(GetFloat=values.get)):
            self.assertEqual(mesh_preferences.shortfall_limits(), (0, 0))

    def test_automatic_pair_must_clear_its_own_screen(self):
        step = NS(operation_id="B01", bend_id="B01")
        for size, result, chosen in [(205,"clear",True), (204.6,"clear",True), (215,"clear",True),
                                     (216,"clear",False), (205,"conditional",False), (205,"die",False)]:
            session = NS(fold_state=NS(bends={"B01": NS(axis_xyz=((0,0,0),(size,0,0)))}))
            previews, tested = {}, []
            def check(*args, operation_tools, **kw):
                setup = operation_tools["B01"]
                tested.append(setup)
                return dict(samples=15, pending=[], unresolved=[],
                            findings=[dict(tool="die")] if result == "die" else [],
                            conditional_findings=[dict(tool="punch")] if result == "conditional" else [])
            with patch.object(auto, "screen_mesh_sequence", check):
                plan, blocked, errors = auto.select_tools(
                    session, NS(tooling=self.base), [step], [self.p, self.d], 30., .001, lambda *_:None,
                    clamps=self.clamps, limits=(7.5,0), rejected=previews, selected_orientations={})
            self.assertEqual(bool(plan), chosen)
            self.assertEqual(bool(blocked or errors), not chosen)
            self.assertEqual(bool(tested), size <= 215)
            for setup in tested:
                self.assertEqual(setup.length_override_mm, 200)
                self.assertEqual(setup.station_xm_mm, -50)
            if result == "conditional":
                self.assertTrue(previews["B01"][1][0]["conditional"])

    def test_native_window_preserves_toe_upper_body_and_middle(self):
        try:
            import FreeCAD as App
            import Part
        except ImportError:
            self.skipTest("requires native CAD")
        from freecad.bendseq.core.kinematics2d.horn_punch import cut_windows
        body = Part.makeBox(200,20,80,App.Vector(-150,-10,6.5))
        cut = cut_windows(body,(-150,50),6.5,(("left",10,8,40),("right",10,8,40)))
        for x in (-149, -40, 45):
            for height in (4,20,45):
                piece = Part.makeBox(2,30,1,App.Vector(x,-15,height+6.5))
                self.assertEqual(cut.common(piece).Volume > .001, x == -40 or height != 20)
        self.assertAlmostEqual(body.Volume, 200*20*80)
