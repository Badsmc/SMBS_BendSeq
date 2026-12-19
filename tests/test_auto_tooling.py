import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from freecad.bendseq.commands import auto_tooling as auto
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D


class AutoToolingTest(unittest.TestCase):
    def setUp(self):
        self.steps = [NS(operation_id=b, bend_id=b) for b in ("B02", "B01")]
        self.session = NS(fold_state=NS(bends={s.bend_id: NS(axis_xyz=((0,0,0),(50,0,0)))
                                               for s in self.steps}))
        self.tools = [NS(kind=k, tool_id=name, validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)
                      for k, name in [(auto.ToolKind.PUNCH, "P1"), (auto.ToolKind.PUNCH, "P2"),
                                      (auto.ToolKind.DIE, "D")]]
        self.cycle = NS(tooling=ToolingSetup2D(match_active_bend_length=True))

    def select(self, check):
        with patch.object(auto, "screen_mesh_sequence", side_effect=check):
            return auto.select_tools(self.session, self.cycle, self.steps, self.tools,
                                     30, 0.001, lambda *args: None)

    def test_staged_tooling_screens_each_index_and_preserves_finish(self):
        steps = [NS(operation_id=key, bend_id=key.split(".")[0])
                 for key in ("B02.1","B01","B02.2","B02.3")]
        from freecad.bendseq.ui.operation_tooling import operation_setup
        fixed = operation_setup(self.cycle.tooling, self.tools[1], self.tools[2], 50, 37.5)
        calls = []
        def check(session, cycle, order, operation_tools, start_index, **kwargs):
            key, = order
            calls.append((key, start_index))
            if key == "B02.3":
                self.assertIs(operation_tools[key],fixed)
            return dict(pending=[], unresolved=[], samples=15, findings=[], conditional_findings=[])
        with patch.object(auto,"screen_mesh_sequence",side_effect=check):
            chosen, blocked, errors = auto.select_tools(
                self.session,self.cycle,steps,self.tools,30,.001,lambda *args:None,
                pinned={"B02.3":fixed})
        self.assertFalse(blocked or errors)
        self.assertEqual(set(calls),{(op.operation_id,i) for i,op in enumerate(steps)})
        self.assertEqual(calls.count(("B02.3",3)),1)
        self.assertIs(chosen["B02.3"],fixed)

    def test_manual_pair_survives_search_and_uses_its_own_length(self):
        from freecad.bendseq.ui.operation_tooling import operation_setup
        base = self.cycle.tooling
        pinned = operation_setup(base, self.tools[1], self.tools[2], 50, 37.5)
        self.assertEqual(pinned.effective_punch_length_mm(50), 37.5)
        self.assertEqual(pinned.effective_die_length_mm(50), 37.5)
        self.assertIsNone(base.punch)
        self.assertIsNone(base.length_override_mm)
        calls = []
        def check(session, cycle, order, operation_tools, **kw):
            op, = order
            calls.append((op, operation_tools[op]))
            return dict(pending=[], unresolved=[], samples=15, findings=[], conditional_findings=[])
        with patch.object(auto, "screen_mesh_sequence", side_effect=check):
            chosen, blocked, errors = auto.select_tools(
                self.session, self.cycle, self.steps, self.tools, 30, .001,
                lambda *args: None, pinned={"B02": pinned})
        self.assertEqual([setup for op, setup in calls if op == "B02"], [pinned])
        self.assertIs(chosen["B02"], pinned)
        self.assertEqual(chosen["B01"].active_bend_length_mm, 50)
        self.assertFalse(blocked or errors)
        for value in (0, -1, float("nan")):
            with self.assertRaises(ValueError):
                operation_setup(base, self.tools[1], self.tools[2], 50, value)

    def test_reverse_after_collision_then_keep_mount_without_mutating_library(self):
        from freecad.bendseq.core.kinematics2d.tooling_assembly import native_section_options
        original, _, die = self.tools
        self.tools = [original, die]
        for initial in (False, True):
            original.punch_reversed = initial
            calls = []

            def check(session, cycle, order, operation_tools, **kw):
                setup = operation_tools[order[0]]
                mount = native_section_options(setup, "punch")["reverse_punch"]
                calls.append((order[0], mount))
                return dict(pending=[], unresolved=[], samples=15, conditional_findings=[],
                            findings=[{"tool": "punch"}] if mount == initial else [])

            chosen, blocked, errors = self.select(check)
            self.assertEqual(calls, [("B02", initial), ("B02", not initial), ("B01", not initial)])
            self.assertFalse(blocked or errors)
            self.assertIs(chosen["B02"].punch.punch_reversed, not initial)
            self.assertIs(original.punch_reversed, initial)

    def test_manual_rotation_pins_only_this_stage_even_when_blocked(self):
        from freecad.bendseq.commands.loading_orientation import _pin_current_pair
        original, _, die = self.tools
        original.punch_reversed = True
        setup = ToolingSetup2D(punch=original, die=die, match_active_bend_length=True,
                               length_override_mm=37.5)
        panel = NS(session=self.session, tooling_setup=self.cycle.tooling, _operation_overrides={},
                   _operation_tools=lambda: {"B02.1": setup})
        _pin_current_pair(panel, "B02.1", "B02")
        pinned = panel._operation_overrides
        self.assertEqual(list(pinned), ["B02.1"])
        self.assertIsNot(pinned["B02.1"], setup)
        step = NS(operation_id="B02.1", bend_id="B02")
        report = dict(pending=[], unresolved=[], samples=15, conditional_findings=[], findings=[{}])
        with patch.object(auto, "screen_mesh_sequence", return_value=report) as screen, \
                patch.object(auto, "assess_flanges", return_value={"short_bends": {"B02": True}}):
            result = auto.select_tools(self.session, self.cycle, [step], self.tools, 30, .001,
                                       lambda *args: None, pinned=pinned)
        self.assertEqual(result, ({}, ["B02.1"], {}))
        self.assertEqual(screen.call_count, 1)
        self.assertFalse(screen.call_args.kwargs["stop_on_collision"])
        checked = screen.call_args.kwargs["operation_tools"]["B02.1"]
        self.assertIs(checked, pinned["B02.1"])
        self.assertTrue(checked.punch.punch_reversed)
        self.assertEqual(checked.length_override_mm, 37.5)

    def test_manual_rotation_without_complete_pair_never_substitutes_stock(self):
        from freecad.bendseq.commands.loading_orientation import _pin_current_pair
        from freecad.bendseq.commands.operation_storage import capture, restore
        panel = NS(session=self.session, tooling_setup=self.cycle.tooling, _operation_overrides={},
                   _operation_tools=lambda: panel._operation_overrides)
        self.session.controller = NS(operation_steps=self.steps[:1])
        _pin_current_pair(panel, "B02", "B02")
        rows = capture(panel)
        self.assertTrue(rows["B02"]["pinned"])
        restore(panel, rows, [])
        with patch.object(auto, "screen_mesh_sequence") as screen:
            chosen, blocked, errors = auto.select_tools(
                self.session, self.cycle, self.steps[:1], self.tools, 30, .001,
                lambda *args: None, pinned=panel._operation_overrides)
        screen.assert_not_called()
        self.assertFalse(chosen or blocked)
        self.assertIn("B02", errors)

    def test_successful_retry_does_not_show_rejected_pose_in_workspace(self):
        from unittest.mock import Mock, MagicMock
        punch, _, die = self.tools
        punch.punch_reversed = False
        punch.name, die.name = "punch", "die"
        panel = MagicMock()
        panel.tool_library.list_tools.return_value = [punch, die]
        panel._operation_overrides = {}
        panel._virtual_clamps.return_value = None
        panel._tool_plan_key.return_value = "plan"
        panel.session = self.session
        panel._ensure_press_cycle_controller.return_value = NS(
            tooling=self.cycle.tooling, manual_tooling=self.cycle.tooling, bind_operation_tools=Mock())
        def check(*args, operation_tools, **kw):
            yield None
            flipped = operation_tools["B02"].punch.punch_reversed
            return dict(pending=[], unresolved=[], samples=15, findings=[],
                        conditional_findings=[] if flipped else [{"operation": "B02"}])
        with patch.object(auto, "mesh_steps", side_effect=check), \
                patch("freecad.bendseq.ui.mesh_preferences.mesh_defaults", return_value=(30,.001)), \
                patch("freecad.bendseq.ui.mesh_preferences.shortfall_limits", return_value=(0., 0.)):
            auto.run_inline(auto._run_selection(panel, MagicMock(), MagicMock(), "Auto", self.steps[:1], Mock()))
        self.assertTrue(panel._auto_plan[1]["B02"].punch.punch_reversed)
        self.assertIs(panel._auto_plan[1]["B02"], panel._auto_plan[2]["B02"])
        panel._set_collision_views.assert_called_once_with((), {})
        self.assertEqual(panel._operation_checks["B02"][0], "clear")

    def test_early_rejection_retries_reversed_and_never_approves_partial_cycle(self):
        punch, _, die = self.tools
        punch.punch_reversed = False
        self.tools = [punch, die]
        self.steps = self.steps[:1]
        attempts = []

        def check(session, cycle, order, operation_tools, **kw):
            self.assertTrue(kw["stop_on_collision"])
            turned = operation_tools["B02"].punch.punch_reversed
            attempts.append(turned)
            if turned:
                return dict(samples=15, pending=[], findings=[], conditional_findings=[], unresolved=[])
            return dict(samples=1, pending=["B02"], findings=[{"tool": "punch"}],
                        conditional_findings=[], unresolved=[], reason="FIRST_CONFIRMED_COLLISION")

        chosen, blocked, errors = self.select(check)
        self.assertEqual(attempts, [False, True])
        self.assertTrue(chosen["B02"].punch.punch_reversed)
        self.assertFalse(blocked or errors)

        def always_blocked(*args, **kw):
            return dict(samples=1, pending=["B02"], findings=[{"tool": "punch"}],
                        conditional_findings=[], unresolved=[], reason="FIRST_CONFIRMED_COLLISION")

        self.assertEqual(self.select(always_blocked), ({}, ["B02"], {}))

    def test_shortening_limits_are_per_side_and_independent(self):
        punch, _, die = self.tools
        punch.source_file = die.source_file = "test.FCStd"
        setup = ToolingSetup2D(punch=punch, die=die, match_active_bend_length=True,
                               virtual_segments=((), ()))
        stock = [dict(length_mm=n, quantity=1) for n in (165, 170, 175)]
        with patch("freecad.bendseq.core.kinematics2d.segment_assembly_planner.read_inventory",
                   return_value=stock), patch("freecad.bendseq.core.kinematics2d.virtual_segments.layout",
                   side_effect=lambda tool, size, **kw: ((size, "", 0),)):
            def variants(limits):
                return list(auto._shorter_setups(setup, 175, limits, NS(centres_mm=(0,))))
            self.assertEqual(variants((0, 0)), [])
            self.assertEqual([auto._shortfalls(x, 175) for x in variants((5, 0))],
                             [(2.5, 0), (5, 0)])
            self.assertEqual([auto._shortfalls(x, 175) for x in variants((0, 2.5))], [(0, 2.5)])
            self.assertEqual(len(variants((5, 2.5))), 5)
            for x1, x2 in ((-87.5, -84), (84, 87.5)):
                targets = auto._end_targets([dict(tool="punch", overlap_bbox_xyz_mm=dict(
                    xmin=x1, xmax=x2))], 175)
                ranked = auto._shorter_setups(setup, 175, (5, 0), NS(centres_mm=(0,)), targets)
                self.assertEqual([x.length_override_mm for x in ranked], [165, 170])

    def test_short_candidate_requires_its_own_clear_screen(self):
        from dataclasses import replace
        punch, _, die = self.tools
        trials = []
        def check(*args, operation_tools, **kw):
            setup = operation_tools["B02"]
            trials.append(setup.length_override_mm)
            return dict(samples=15, pending=[], unresolved=[], findings=[],
                        conditional_findings=[] if setup.length_override_mm == 45 else [{}])
        def shorter(setup, *args):
            for size in (48, 45, 40):
                yield replace(setup, length_override_mm=size, die_length_override_mm=50)
        with patch.object(auto, "_shorter_setups", shorter), patch.object(auto, "screen_mesh_sequence", check):
            chosen, blocked, errors = auto.select_tools(
                self.session, self.cycle, self.steps[:1], [punch, die], 30, .001,
                lambda *args: None, limits=(5, 0))
        self.assertEqual(trials, [None, 48, 45])
        self.assertEqual(auto._shortfalls(chosen["B02"], 50), (2.5, 0))
        self.assertFalse(errors or blocked)

    def test_later_locked_punch_guides_earlier_free_choice(self):
        p1, p2, die = self.tools
        first = ToolingSetup2D(punch=p1, die=die)
        second = ToolingSetup2D(punch=p2, die=die)
        plan = auto._minimize_changes(self.steps, {"B02": [first, second], "B01": [second]})
        self.assertIs(plan["B02"], second)
        self.assertIs(plan["B01"], second)

    def test_shorter_supported_stock_after_no_full_layout(self):
        punch, _, die = self.tools
        punch.source_file = "P.FCStd"
        def layout(tool, size, **kwargs):
            return ((45, "", 0),) if tool is punch and size == 45 else ()
        report = dict(samples=15, pending=[], unresolved=[], findings=[], conditional_findings=[])
        with patch("freecad.bendseq.core.kinematics2d.virtual_segments.inventory", return_value=("LOADED", "", [])), \
                patch("freecad.bendseq.core.kinematics2d.virtual_segments.layout", side_effect=layout), \
                patch("freecad.bendseq.core.kinematics2d.segment_assembly_planner.read_inventory",
                      return_value=[dict(length_mm=45, quantity=1)]), \
                patch.object(auto, "screen_mesh_sequence", return_value=report) as screen:
            chosen, blocked, errors = auto.select_tools(
                self.session, self.cycle, self.steps[:1], [punch, die], 30, .001,
                lambda *args: None, clamps=NS(centres_mm=(0,)), limits=(2.5, 0))
        self.assertEqual(screen.call_count, 1)
        self.assertEqual(chosen["B02"].length_override_mm, 45)
        self.assertFalse(errors or blocked)

    def test_retry_then_reuse_in_manual_order(self):
        calls = []

        def check(session, cycle, order, start_index, operation_tools, **kw):
            op, = order
            punch = operation_tools[op].punch.tool_id
            calls.append((op, start_index, punch))
            return dict(pending=[], unresolved=[], samples=15, findings=punch == "P1",
                        conditional_findings=[])

        chosen, blocked, errors = self.select(check)
        self.assertEqual(calls, [("B02", 0, "P1"), ("B02", 0, "P2"), ("B01", 1, "P2"), ("B01", 1, "P1")])
        self.assertEqual(list(chosen), ["B02", "B01"])
        self.assertFalse(blocked or errors)
        self.assertIsNone(self.cycle.tooling.punch)

    def test_timeout_and_conditional_are_never_success(self):
        def check(session, cycle, order, **kw):
            return dict(pending=order == ("B01",), unresolved=[], samples=1, findings=[],
                        conditional_findings=[{}], reason="TIME_BUDGET")
        self.assertEqual(self.select(check), ({}, ["B02"], {"B01": auto.tr("auto_tooling_timeout")}))

    def test_only_unsolved_operations_retain_a_collision_example(self):
        def check(session, cycle, order, operation_tools, **kw):
            op, = order
            first = operation_tools[op].punch.tool_id == "P1"
            hit = {"operation": op, "sampled_machine_pose": {"ram_z_mm": 4}}
            return dict(pending=[], unresolved=[], samples=15,
                        findings=[hit] if op == "B01" and not first else [],
                        conditional_findings=[hit] if first else [])

        previews = {}
        with patch.object(auto, "screen_mesh_sequence", side_effect=check):
            chosen, blocked, errors = auto.select_tools(
                self.session, self.cycle, self.steps, self.tools, 30, 0.001,
                lambda *args: None, previews=previews)
        self.assertEqual(list(chosen), ["B02"])
        self.assertEqual(blocked, ["B01"])
        self.assertFalse(errors)
        self.assertEqual(list(previews), ["B01"])
        tools, hits = previews["B01"]
        self.assertEqual(tools.punch.tool_id, "P2")
        self.assertFalse(hits[0].get("conditional"))
        self.assertEqual(hits[0]["operation"], "B01")

    def test_other_punch_is_screened_even_when_first_passes(self):
        rejected, alternatives = {}, {}

        def check(session, cycle, order, operation_tools, **kw):
            op, = order
            punch = operation_tools[op].punch.tool_id
            return dict(pending=[], unresolved=[], samples=15, conditional_findings=[],
                        findings=[{"operation": op}] if op == "B02" and punch == "P2" else [])

        with patch.object(auto, "screen_mesh_sequence", side_effect=check) as screen:
            chosen, blocked, errors = auto.select_tools(
                self.session, self.cycle, self.steps, self.tools, 30, 0.001,
                lambda *args: None, rejected=rejected, alternatives=alternatives)
        self.assertEqual(screen.call_count, 4)
        self.assertFalse(errors or blocked)
        self.assertEqual(chosen["B02"].punch.tool_id, "P1")
        self.assertEqual(rejected["B02"][0].punch.tool_id, "P2")
        self.assertEqual([t.tool_id for t in alternatives["B01"]], ["P1", "P2"])

    def test_cycle_switches_die_before_calculating_sheet_and_punch_heights(self):
        from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState
        from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
        from freecad.bendseq.core.kinematics2d.press_cycle import PressCycleController

        zone = NS(thickness_mm=1.5, inner_radius_mm=1.0, outer_radius_mm=2.5,
                  axis_xy=((0, 0), (50, 0)))
        bends = [NS(bend_id=bid, bend_zone=zone, angle_deg=90.) for bid in ("B02", "B01")]
        state = FoldState(NS(rooted=lambda _: bends, panels={}), "P0")
        seq = StagedBendSequenceController(state)

        def setup(width):
            die = NS(die_datums=NS(v_opening_mm=width, shoulder_radius_mm=1.,
                                   die_angle_deg=85., v_depth_mm=20.),
                     validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED,
                     working_datum=(0, 0))
            pair = ToolingSetup2D(die=die)
            pair.reset_position()
            return pair

        manual, narrow, wide = map(setup, (16., 12., 25.))
        cycle = PressCycleController(seq, manual)
        cycle.bind_operation_tools({"B02": narrow, "B01": wide})
        for index, expected in [(0, narrow), (1, wide), (0, narrow)]:
            cycle.select_operation(index)
            state.angles[cycle.active_bend_id] = 60.
            cycle.preview_punch_at_current_angle()
            width = expected.die.die_datums.v_opening_mm
            self.assertIs(cycle.tooling, expected)
            self.assertEqual(cycle.coupled_kinematics.die_opening_v_mm, width)
            self.assertAlmostEqual(cycle.contact_z_mm, 1.5)
            import math
            stroke = width / 2 * math.tan(math.pi/6) - 3.5 * (1/math.cos(math.pi/6) - 1)
            self.assertAlmostEqual(cycle.preview_workpiece_support_zm(), 2.5 - stroke)
            self.assertAlmostEqual(expected.ram_z_mm, 1.5 - stroke)
        cycle.bind_operation_tools(auto.operation_plan(self.steps, {}, manual))
        self.assertIsNone(cycle.tooling.die)
        self.assertIsNone(cycle.tooling.punch)
        cycle.bind_operation_tools({})
        self.assertIs(cycle.tooling, manual)
        self.assertEqual(cycle.coupled_kinematics.die_opening_v_mm, 16.)

    def test_rejected_preview_never_assigns_tools_or_overrides_success(self):
        pair = ToolingSetup2D(punch=self.tools[0], die=self.tools[2], visible=False)
        plan = auto.operation_plan(self.steps, {"B02": pair}, self.cycle.tooling)
        playback = auto.playback_plan(plan, {op: (pair, [{}]) for op in plan})
        self.assertIs(playback["B02"], pair)
        self.assertTrue(playback["B01"].visible)
        self.assertIs(playback["B01"].die, pair.die)
        self.assertIsNone(plan["B01"].die)
        self.assertFalse(pair.visible)
        self.assertIsNone(auto.playback_plan(plan, {})["B01"].die)

    def test_empty_library(self):
        self.tools.clear()
        self.assertEqual(self.select(None), ({}, ["B02", "B01"], {}))

    def test_mesh_switches_equal_length_tools_and_replays_prefix(self):
        from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh

        class State:
            bends = self.session.fold_state.bends

            def set_angle(self, bend, angle):
                self.angles[bend] = angle

        class Sequence:
            fold_state = State()
            operation_steps = [NS(bend_id=b, target_angle_deg=90) for b in ("B02", "B01")]

            def reset(self):
                self.fold_state.angles = {}
                self.select_operation(0)

            def select_operation(self, index):
                self.active_operation_id = self.operation_steps[index].bend_id

        class Cycle:
            upper_z_mm, contact_z_mm, bottom_z_mm = 10, 5, 0
            current_angle_deg, target_angle_deg = 0, 90
            coupled_kinematics = NS(stroke_for_angle=lambda angle: angle / 18)

            def __init__(self, sequence, tooling, config):
                self.sequence = sequence

            @property
            def active_bend_id(self):
                return self.sequence.active_operation_id

            def _sync_bounds_and_orientation_for_active_bend(self):
                poses.append((self.active_bend_id, dict(self.sequence.fold_state.angles)))

            def current_workpiece_placement_3d(self):
                return ()

        poses, loaded = [], []
        preview = NS(sequence=Sequence(), tooling=self.cycle.tooling, config=None,
                     loading_orientation_by_bend={}, assisted_retract_preview_bends=set())
        plan = {op: NS(match_active_bend_length=True, name=name, die="V12")
                for op, name in (("B02", "P1"), ("B01", "P2"))}

        def trees(tooling, length, check, deadline):
            yield None
            loaded.append((tooling.name, length))
            return {}

        with patch.multiple(mesh, PressCycleController=Cycle, _native_tool_trees=trees,
                            _sheet_triangles=lambda *args: [("panel", ())]):
            partial = auto.operation_plan(self.steps, {"B01": plan["B01"]}, preview.tooling)
            self.assertIsNone(partial["B02"].die)
            self.assertFalse(partial["B02"].visible)
            result = mesh.screen_mesh_sequence(self.session, preview, tuple(plan), operation_tools=partial)
            self.assertEqual(result["pending"], ["B02"], result)
            self.assertEqual(result["completed"], ["B01"], result)
            self.assertEqual(result["reason"], "UNASSIGNED_TOOLING")
            self.assertEqual(loaded, [("P2", 50)])
            self.assertEqual(poses, [("B01", {"B02": 90})])
            poses.clear()
            loaded.clear()
            plan["B02"].length_override_mm = 37.5
            full = mesh.screen_mesh_sequence(self.session, preview, tuple(plan), operation_tools=plan)
            cache = mesh.SheetSamples()
            single = mesh.screen_mesh_sequence(self.session, preview, ("B01",),
                                               operation_tools=plan, start_index=1, sheet_samples=cache)
            self.assertTrue(cache.poses)
            hits = cache.hits
            plan["B01"].name = "P3"
            with patch.object(mesh, "_sheet_triangles", side_effect=AssertionError("rebuilt sheet")), \
                    patch.object(mesh, "_crossing_pairs", wraps=mesh._crossing_pairs) as checks:
                repeat = mesh.screen_mesh_sequence(self.session, preview, ("B01",),
                                                   operation_tools=plan, start_index=1, sheet_samples=cache)
            self.assertEqual(repeat["completed"], ["B01"], repeat)
            self.assertGreater(cache.hits, hits)
            self.assertEqual(checks.call_count, 15)
            self.assertEqual(loaded.pop(), ("P3", 50))
            self.assertEqual(poses.pop(), ("B01", {"B02": 90}))
        self.assertEqual(full["completed"], list(plan), full)
        self.assertEqual(single["completed"], ["B01"], single)
        self.assertEqual(loaded, [("P1", 37.5), ("P2", 50), ("P2", 50)])
        self.assertEqual(poses, [("B02", {}), ("B01", {"B02": 90}), ("B01", {"B02": 90})])

    def test_sheet_samples_limit_and_exact_placement(self):
        cache = auto.SheetSamples()
        cache.remember((1, 0), (1,) * 24000)
        cache.remember((1, 0.000001), (2,))
        self.assertIsNone(cache.get((1, 0.000001)))
        self.assertEqual(cache.remaining, 0)
        cache = auto.SheetSamples()
        for i in range(20):
            cache.remember(i, (i,))
        self.assertEqual(len(cache.poses), 12)

    def test_selection_reuses_only_identical_segment_plans(self):
        from freecad.bendseq.core.kinematics2d import segment_assembly_planner as assembly
        clamps = assembly.ClampConfig.from_defaults((-100, 100))
        plan = assembly.selection_planner(clamps)
        stock = [dict(length_mm=200, quantity=1)]
        short = [dict(length_mm=190, quantity=1)]
        cases = [(stock, stock, 195), (stock, short, 195), (short, stock, 195),
                 (stock, stock, 196), (stock, stock, 195)]
        expected = [assembly.plan_pair_for_bend(*args, clamps, full_coverage=True) for args in cases]
        with patch.object(assembly, "plan_punch_for_bend", wraps=assembly.plan_punch_for_bend) as punch:
            actual = [plan(*args) for args in cases]
            self.assertEqual(punch.call_count, 3)
        self.assertEqual(actual, expected)
        self.assertIsNot(actual[0]["punch_segments"], actual[-1]["punch_segments"])
        stock[0]["quantity"] = 0
        self.assertEqual(plan(stock, short, 195)["status"], "NO_INVENTORY_COMBINATION")

    def test_auto_requires_full_coverage_before_ranking_stock(self):
        from freecad.bendseq.core.kinematics2d.segment_assembly_planner import (
            ClampConfig, plan_pair_for_bend,
        )
        config = ClampConfig.from_defaults((-100, 100))
        stock = [dict(length_mm=x, quantity=1) for x in (190, 200)]
        plan = plan_pair_for_bend(stock, stock, 195, config, full_coverage=True)
        self.assertEqual(plan["punch_total_mm"], 200)
        self.assertEqual(plan["die_total_mm"], 200)
        short = plan_pair_for_bend(stock[:1], stock, 195, config, full_coverage=True)
        self.assertEqual(short["status"], "NO_INVENTORY_COMBINATION")

    def test_short_native_tools_explain_failure_before_mesh(self):
        self.cycle.tooling.match_active_bend_length = False
        spans = NS(punch_span_xm=(-25, 25), die_span_xm=(-20, 20))
        failures, reasons = {}, {}
        with patch.object(auto, "verified_fixed_tool_spans", return_value=spans), \
                patch.object(auto, "debug_event") as log, patch.object(auto, "screen_mesh_sequence") as mesh:
            result = auto.select_tools(self.session, self.cycle, self.steps, self.tools,
                                       30, 0.001, lambda *args: None, stock_failures=failures, reasons=reasons)
        self.assertIn(auto.tr("die"), next(iter(reasons["B02"])))
        self.assertIn("50", next(iter(reasons["B02"])))
        self.assertEqual(result[1], ["B02", "B01"])
        self.assertEqual(failures, {"B02": 50, "B01": 50})
        self.assertEqual(log.call_args.kwargs["result"], "DIE_COVERAGE")
        mesh.assert_not_called()

