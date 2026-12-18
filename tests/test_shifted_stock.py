import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.commands import auto_tooling as auto, operation_storage as storage
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig, PunchSegment
from freecad.bendseq.core.kinematics2d.segment_assembly_planner import (
    _validate_clamps, punch_cutouts, supported_punch_spans,
)
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.core.kinematics2d.tooling_assembly import native_section_options


def stock(*lengths):
    return [dict(length_mm=n, quantity=1) for n in lengths]


def usable(findings=(), samples=15):
    return dict(samples=samples, pending=[], unresolved=[], findings=list(findings),
                conditional_findings=[], reason="")


class SupportedStockTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.clamps = ClampConfig.from_defaults((-100, 100))
        self.base = ToolingSetup2D(match_active_bend_length=True)
        for name, kind, rows in (("P", auto.ToolKind.PUNCH, stock(25, 75, 100)),
                                 ("D", auto.ToolKind.DIE, stock(835))):
            source = root / (name + ".FCStd")
            source.with_suffix(".tooling.json").write_text(json.dumps({"metadata": {"segments": rows}}))
            tool = NS(name=name, tool_id=name, kind=kind, source_file=str(source),
                      validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)
            setattr(self, name.lower(), tool)
        self.step = NS(operation_id="B01", bend_id="B01")
        self.session = NS(controller=NS(operation_steps=(self.step,)),
                          fold_state=NS(bends={"B01": NS(axis_xyz=((0, 0, 0), (25, 0, 0)))}))

    def test_positions_keep_full_bend_coverage_and_real_stock(self):
        self.assertEqual(supported_punch_spans(stock(25), 25, self.clamps), ())
        cases = supported_punch_spans(stock(25, 75, 100), 25, self.clamps)
        signs = []
        for spans in cases:
            self.assertLessEqual(spans[0][0], -12.5)
            self.assertGreaterEqual(spans[-1][1], 12.5)
            self.assertTrue(_validate_clamps(tuple(PunchSegment(*s) for s in spans), self.clamps))
            self.assertEqual(sum(r-l for l, r in spans), 75)
            signs.append(spans[0][0] + spans[-1][1])
        self.assertEqual(len(signs), 3)
        self.assertEqual(signs[0], 0)
        self.assertLess(signs[1], 0)
        self.assertGreater(signs[2], 0)

    def test_does_not_move_clamps_or_weaken_requirements(self):
        self.assertEqual(supported_punch_spans(stock(25, 75), 25,
                                              replace(self.clamps, min_clamps_under_punch=3)), ())
        self.assertEqual(supported_punch_spans(stock(835), 25,
                                              replace(self.clamps, gap_between_mm=51)), ())
        self.assertEqual(supported_punch_spans(stock(835), 25,
                                              replace(self.clamps, positions_mm=())), ())
        loose = replace(self.clamps, min_clamps_under_punch=1, overhang_ratio=0)
        self.assertFalse(supported_punch_spans(stock(35), 25, loose))

    def test_autopick_screens_offsets_independently_and_keeps_real_die(self):
        self.base.match_active_bend_length = False
        self.clamps = replace(self.clamps, min_clamps_under_punch=1)
        tested = []
        def check(*args, operation_tools, **kw):
            setup = operation_tools["B01"]
            self.assertFalse(setup.match_active_bend_length)
            x = setup.station_xm_mm
            self.assertEqual(native_section_options(setup, "die")["section_spans_xm"], ((x-417.5, x+417.5),))
            self.assertEqual(setup.punch_section_spans_xm, ((x-12.5, x+12.5),))
            self.assertIsNone(punch_cutouts(setup))
            tested.append(setup)
            x = setup.tool_assembly.punch_center_xm
            return usable(findings=[{"tool":"punch"}] if x <= 0 else [])
        with patch.object(auto, "_stock_covers_bend", return_value=True),                 patch.object(auto, "screen_mesh_sequence", side_effect=check):
            chosen, blocked, incomplete = auto.select_tools(
                self.session, NS(tooling=self.base), [self.step], [self.p, self.d],
                30., .001, lambda *_: None, clamps=self.clamps)
        self.assertEqual([x.tool_assembly.punch_center_xm > 0 for x in tested], [False,True])
        self.assertEqual(len({t.punch_section_spans_xm for t in tested}), 2)
        self.assertIs(chosen["B01"], tested[-1])
        self.assertFalse(blocked or incomplete)
        self.assertFalse(self.base.match_active_bend_length)
        self.assertIsNone(self.base.tool_assembly)

    def test_unverified_stock_never_reaches_mesh(self):
        self.base.match_active_bend_length = False
        self.clamps = replace(self.clamps, min_clamps_under_punch=1)
        with patch.object(auto, "_stock_covers_bend", return_value=False),                 patch.object(auto, "screen_mesh_sequence") as checker:
            chosen, blocked, errors = auto.select_tools(
                self.session, NS(tooling=self.base), [self.step], [self.p, self.d],
                30., .001, lambda *_: None, clamps=self.clamps)
        self.assertEqual(chosen, {})
        self.assertEqual(blocked, ["B01"])
        self.assertFalse(errors)
        checker.assert_not_called()

    def test_restore_keeps_exact_offset_or_fails_closed(self):
        setups = list(auto._supported_stock_setups(self.base, self.p, self.d, 25, self.clamps, {}))
        self.assertGreater(setups[-1].tool_assembly.punch_center_xm, 0)
        panel = NS(session=self.session, tooling_setup=self.base, _tool_plan_key=lambda: "key",
                   tool_library=NS(load_tool=lambda id, *args, **kw: {"P":self.p, "D":self.d}[id]))
        panel._virtual_clamps = lambda: self.clamps
        # The attached profile validation is tested separately; this test targets
        # the serialized stock positions and their fail-closed revalidation.
        with patch.object(storage, "tool_reference", side_effect=lambda t: {"id":t.tool_id}),                 patch.object(storage, "matches_tool_reference", return_value=True),                 patch.object(auto, "_stock_covers_bend", return_value=True):
            row = json.loads(json.dumps(storage.assignment_row(setups[-1], True)))
            self.assertIn("supported_stock", row)
            warnings = []
            storage.restore(panel, {"B01": row}, warnings)
            self.assertFalse(warnings)
            self.assertEqual(panel._operation_overrides["B01"].tool_assembly, setups[-1].tool_assembly)
            self.clamps = replace(self.clamps, min_clamps_under_punch=3)
            storage.restore(panel, {"B01": row}, warnings)
            self.assertTrue(warnings)
            self.assertIsInstance(panel._operation_overrides["B01"], storage.UnavailablePair)

    def test_exact_short_stock_moves_bend_die_and_gauge_as_a_station(self):
        from freecad.bendseq.commands.backgauge_preview import backgauge_preview_mixin
        from freecad.bendseq.core.kinematics2d.press_cycle import CyclePhase, PressCycleController
        p = Path(self.p.source_file).with_suffix(".tooling.json")
        p.write_text(json.dumps({"metadata": {"segments": stock(25)}}))
        self.clamps = replace(self.clamps, min_clamps_under_punch=1)
        plan = list(auto._supported_stock_setups(self.base, self.p, self.d, 25, self.clamps, {}))
        self.assertEqual([setup.station_xm_mm for setup in plan], [-100, 100])
        controller = NS(operation_steps=[self.step], active_operation_id="B01")
        panel = backgauge_preview_mixin(lambda _: None)()
        panel.session = NS(controller=controller, bend_order=("B01",))
        panel.tooling_setup = self.base
        panel.backgauge_model = NS(automatic=False, cad_station_xm_mm=-6, cad_second_station_xm_mm=6)
        for setup, x in zip(plan, (-100, 100)):
            with self.subTest(x=x):
                self.assertEqual(setup.punch_section_spans_xm, ((x-12.5,x+12.5),))
                self.assertEqual(setup.die_section_spans_xm, ((x-417.5,x+417.5),))
                panel._operation_tools = lambda **_: {"B01": setup}
                self.assertEqual(panel._gauge_stations_for_index(0), (x-6, x+6))
                cycle = PressCycleController.__new__(PressCycleController)
                cycle.tooling, cycle.transfer_fault = setup, None
                cycle.sequence = NS(fold_state=NS(), active_index=0)
                cycle.phase = CyclePhase.APPROACH
                cycle.coupled_kinematics = None
                with patch.object(PressCycleController, "active_bend_id", "B01"),                         patch.object(cycle, "_loading_reverse_axis_for_step", return_value=False),                         patch.object(cycle, "_loading_rear_frame", return_value=None),                         patch("freecad.bendseq.core.kinematics2d.press_cycle.compute_machine_pose") as compute:
                    cycle.current_workpiece_placement_3d()
                    self.assertEqual(compute.call_args.kwargs["desired_midpoint_xm"], x)

    def test_virtual_station_shared_by_manual_auto_pdf_and_gauge(self):
        from freecad.bendseq.ui.operation_tooling import operation_setup
        from freecad.bendseq.ui.bend_instructions_pdf import _tool_line
        from freecad.bendseq.commands.backgauge_preview import backgauge_preview_mixin
        from freecad.bendseq.core.kinematics2d.virtual_segments import preview_spans, punch_station
        clamps = replace(self.clamps, min_clamps_under_punch=1)
        self.assertEqual(punch_station(50., clamps), -100.)
        self.assertEqual(punch_station(80., clamps), -100.)
        self.assertEqual(punch_station(25., replace(clamps, positions_mm=(-300., -100., 90.))), 90.)
        manual = operation_setup(self.base, self.p, self.d, 25., None, clamps, die_length=835.)
        auto_pair = auto.candidate_setup(self.base, self.p, self.d, 25., clamps)
        panel = backgauge_preview_mixin(lambda _: None)()
        panel.backgauge_model = NS(automatic=False, cad_station_xm_mm=-6, cad_second_station_xm_mm=6)
        for setup in (manual, auto_pair):
            self.assertEqual(setup.station_xm_mm, -100.)
            self.assertEqual(panel._gauge_stations_for_index(0, setup), (-106., -94.))
            for kind in ("punch", "die"):
                self.assertEqual(native_section_options(setup, kind)["section_offsets_xm"], (-100.,))
                self.assertIn("X = -100.00", _tool_line(setup, kind, "", segment_text=False))
        self.assertEqual(preview_spans(manual.virtual_segments[1], manual.die_length_override_mm,
                                       manual.station_xm_mm), ((-517.5, 317.5),))
        self.assertEqual(self.base.station_xm_mm, 0.)

    def test_virtual_station_seams_and_support_minimum(self):
        from freecad.bendseq.core.kinematics2d.virtual_segments import preview_spans
        path = Path(self.p.source_file).with_suffix(".tooling.json")
        path.write_text(json.dumps({"metadata": {"segments": stock(10, 15)}}))
        self.assertIsNone(auto.candidate_setup(self.base, self.p, self.d, 25., self.clamps))
        pair = auto.candidate_setup(self.base, self.p, self.d, 25.,
                                    replace(self.clamps, min_clamps_under_punch=1))
        spans = preview_spans(pair.virtual_segments[0], 25., pair.station_xm_mm)
        self.assertEqual(len(spans), 2)
        self.assertTrue(-175. < spans[0][1] == spans[1][0] < -25.)

    def test_temporary_station_does_not_replace_overrides_or_shift_next_bend(self):
        from freecad.bendseq.commands.mesh_review import mesh_review_mixin
        panel = mesh_review_mixin(None, None, None, None, None, None)()
        panel.session = self.session
        panel.session.controller.operation_steps += (NS(operation_id="B02", bend_id="B02"),)
        panel.session.fold_state.bends["B02"] = NS(axis_xyz=((0, 0, 0), (150, 0, 0)))
        panel.tooling_setup = replace(self.base, punch=self.p, die=self.d)
        panel._operation_overrides = {}
        panel._virtual_clamps = lambda: self.clamps
        defaults = panel._station_tools()
        self.assertEqual(set(defaults), {"B01"})
        self.assertTrue(defaults["B01"].station_unsupported)
        self.assertEqual(defaults["B01"].station_xm_mm, -100.)
        self.assertEqual(panel._operation_tools(), {})
        self.clamps = replace(self.clamps, min_clamps_under_punch=1)
        self.assertFalse(panel._station_tools()["B01"].station_unsupported)
        panel._operation_overrides["B01"] = pinned = replace(self.base, visible=False)
        self.assertIs(panel._station_tools()["B01"], pinned)

    def test_native_single_station_preserves_explicit_assemblies(self):
        from freecad.bendseq.core.kinematics2d.virtual_segments import fixed_station
        base = replace(self.base, match_active_bend_length=False)
        clamps = replace(self.clamps, min_clamps_under_punch=1)
        pair = fixed_station(base, 25., clamps)
        self.assertEqual(pair.punch_section_offsets_xm, (-100.,))
        self.assertEqual(pair.die_section_offsets_xm, (-100.,))
        self.assertIs(fixed_station(pair, 25., clamps), pair)
        self.assertIs(fixed_station(base, 151., clamps), base)

    def test_two_required_clamps_do_not_trigger_longer_punch(self):
        reasons = {}
        with patch.object(auto, "screen_mesh_sequence") as check:
            chosen, blocked, errors = auto.select_tools(
                self.session, NS(tooling=self.base), [self.step], [self.p, self.d],
                30., .001, lambda *_: None, clamps=self.clamps, reasons=reasons)
        check.assert_not_called()
        self.assertFalse(chosen or errors)
        self.assertEqual(blocked, ["B01"])
        self.assertIn("25", next(iter(reasons["B01"])))
        self.assertIn(auto.tr("minimum_clamps_under_a_segment"), next(iter(reasons["B01"])))

    def test_virtual_autopick_tests_real_width_at_center_of_one_clamp(self):
        self.session.fold_state.bends["B01"].axis_xyz = ((0,0,0), (72,0,0))
        clamps = replace(self.clamps, min_clamps_under_punch=1)
        with patch.object(auto, "screen_mesh_sequence", return_value=usable()) as check:
            chosen, blocked, errors = auto.select_tools(
                self.session, NS(tooling=self.base), [self.step], [self.p, self.d],
                30., .001, lambda *_: None, clamps=clamps)
        self.assertFalse(blocked or errors)
        setup = chosen["B01"]
        self.assertIs(setup, check.call_args.kwargs["operation_tools"]["B01"])
        self.assertEqual(setup.station_xm_mm, -100.)
        self.assertEqual(setup.length_override_mm, 75.)
        self.assertEqual(setup.die_length_override_mm, 835.)
        self.assertEqual(native_section_options(setup, "die")["section_offsets_xm"], (-100.,))

    def test_short_handed_stock_keeps_relief_under_single_clamp(self):
        path = Path(self.p.source_file).with_suffix(".tooling.json")
        rows = [dict(length_mm=25, quantity=1, cutout_side="left", cutout_mm=5), *stock(100)]
        path.write_text(json.dumps({"metadata": {"segments": rows}}))
        clamps = replace(self.clamps, min_clamps_under_punch=1)
        plan = list(auto._supported_stock_setups(self.base, self.p, self.d, 25., clamps, {}))
        self.assertEqual([setup.station_xm_mm for setup in plan[:2]], [-100., 100.])
        for setup in plan[:2]:
            self.assertEqual(punch_cutouts(setup), (5, 0))
            self.assertEqual(setup.effective_punch_length_mm(), 25.)

    def test_b04_b01_single_clamp_proposals_are_not_confirmed_setups(self):
        from freecad.bendseq.ui.operation_tooling import operation_setup
        from freecad.bendseq.ui.operation_checks import mesh_verdicts
        path = Path(self.p.source_file).with_suffix(".tooling.json")
        path.write_text(json.dumps({"metadata": {"segments": stock(100, 75, 50, 40, 35, 30, 20, 15, 10)}}))
        clamps = replace(self.clamps, positions_mm=(), clamp_count=10)
        pair = operation_setup(self.base, self.p, self.d, 25., clamps=clamps, die_length=835.)
        self.assertEqual(pair.preview_clamp_minimum, 2)
        self.assertEqual(pair.die_length_override_mm, 835.)
        self.assertEqual(pair.station_xm_mm, -100.)
        self.assertTrue(pair.station_unsupported)
        steps = [NS(operation_id=b, bend_id=b) for b in ("B04", "B01")]
        self.session.controller.operation_steps = steps
        self.session.fold_state.bends["B04"] = self.session.fold_state.bends["B01"]
        proposals = {}
        with patch.object(auto, "screen_mesh_sequence", return_value=usable()) as check:
            chosen, blocked, errors = auto.select_tools(
                self.session, NS(tooling=self.base), steps, [self.p, self.d], 30., .001,
                lambda *_: None, clamps=clamps, clamp_previews=proposals, pinned={"B01":pair})
        self.assertEqual(check.call_count, 2)
        self.assertFalse(chosen or errors)
        self.assertEqual(set(blocked), {"B04", "B01"})
        self.assertIs(proposals["B01"], pair)
        self.assertEqual(clamps.min_clamps_under_punch, 2)
        report = dict(usable(), completed=blocked)
        verdicts = mesh_verdicts(report, proposals)
        for op in blocked:
            self.assertEqual(verdicts[op][0], "warning")
            self.assertEqual(proposals[op].station_xm_mm, -100.)
            self.assertEqual(sorted(r[0] for r in proposals[op].virtual_segments[0]), [10, 15])
