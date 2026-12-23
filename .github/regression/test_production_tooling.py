"""Production selection regressions, independent of user libraries."""
import json
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

import test_operation_storage as storage_fixture
import test_shifted_stock as stock_fixture
from test_pdf_folded_dimension import _sheet, BackgaugeModel2D
from freecad.bendseq.commands import auto_tooling as auto, operation_storage
from freecad.bendseq.commands.backgauge_preview import SelectionGauge
from freecad.bendseq.commands.loading_orientation import loading_orientation_mixin
from freecad.bendseq.commands.tooling_rank import Trial, best_path
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController

I = ((1,0,0), (0,1,0), (0,0,1))
TURN = ((-1,0,0), (0,-1,0), (0,0,1))
FLIP = ((1,0,0), (0,-1,0), (0,0,-1))


class ProductionTools(TestCase):
    def setUp(self):
        self.steps = [NS(operation_id=b, bend_id=b) for b in ("A", "B", "C")]
        self.session = NS(fold_state=NS(bends={k:NS(axis_xyz=((0,0,0), (50,0,0))) for k in "ABC"}))
        self.base = auto.ToolingSetup2D(match_active_bend_length=True)
        self.cycle = NS(tooling=self.base, loading_orientation_by_bend=dict.fromkeys("ABC", False))
        self.p, self.d, self.other = [
            NS(kind=kind, tool_id=name, validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)
            for name, kind in (("P", auto.ToolKind.PUNCH), ("D1", auto.ToolKind.DIE), ("D2", auto.ToolKind.DIE))]
        self.tools = [self.p, self.d, self.other]
        self.setup = auto.candidate_setup(self.base, self.p, self.d, 50)
        self.selected = {}

    def run_plan(self, check, **kwargs):
        with patch.object(auto, "screen_mesh_sequence", side_effect=check):
            return auto.select_tools(self.session, self.cycle, self.steps, self.tools, 30, .001,
                                     lambda *_:None, selected_orientations=self.selected, **kwargs)

    def test_future_locked_die_eliminates_changeover(self):
        pair = replace(self.setup, die=self.other)
        calls = []
        def check(session, cycle, ops, operation_tools, **kw):
            op, = ops
            calls.append((op, cycle.loading_orientation_by_bend[op]))
            return stock_fixture.usable()
        plan, blocked, errors = self.run_plan(check, pinned={"C":pair})
        self.assertFalse(blocked or errors)
        self.assertEqual([s.die.tool_id for s in plan.values()], ["D2"]*3)
        self.assertIs(plan["C"], pair)
        self.assertEqual([row for row in calls if row[0]=="C"], [("C", False)])

    def test_clearance_excludes_conditional_unresolved_and_timeout(self):
        def check(session, cycle, ops, operation_tools, **kw):
            op, = ops
            if operation_tools[op].die is self.other:
                return stock_fixture.usable([{"tool":"die"}])
            if cycle.loading_orientation_by_bend[op]:
                return stock_fixture.usable()
            return dict(stock_fixture.usable(), **{
                "A":dict(conditional_findings=[{}]), "B":dict(unresolved=[dict(reason="error")]),
                "C":dict(pending=["C"], reason="TIME_BUDGET")}[op])
        plan, blocked, errors = self.run_plan(check)
        self.assertFalse(blocked or errors)
        self.assertTrue(all(s.die is self.d for s in plan.values()))
        self.assertEqual(self.selected, dict.fromkeys("ABC", True))
        self.assertEqual(self.cycle.loading_orientation_by_bend, dict.fromkeys("ABC", False))

    def test_punch_preorientation_is_independent_of_sheet(self):
        self.p.punch_reversed = False
        def check(session, cycle, ops, operation_tools, **kw):
            op, = ops
            if op == "C" and not operation_tools[op].punch.punch_reversed:
                return stock_fixture.usable([{"tool":"punch"}])
            return stock_fixture.usable()
        plan, blocked, errors = self.run_plan(check, locked_orientations={"A"})
        self.assertFalse(blocked or errors)
        self.assertTrue(all(s.punch.punch_reversed for s in plan.values()))
        self.assertFalse(self.p.punch_reversed or any(self.selected.values()))

    def test_count_individual_moved_sections_before_handling(self):
        def entry(sizes, reverse=False):
            parts = tuple((n, "", 0) for n in sizes)
            return Trial(replace(self.setup, virtual_segments=(parts, ())), reverse)
        old = entry([10,10,10,20])
        all_changed = entry([25,25])
        fewer_moves = entry([10,10,10,10,10], True)
        plan = best_path(self.steps, {"A":[old], "B":[all_changed,fewer_moves]})
        self.assertIs(plan["B"], fewer_moves)

    def test_real_transfer_before_gauge_with_opposite_axis(self):
        a = Trial(self.setup, rotations=(TURN,I))
        others = [Trial(self.setup, rotations=(r,I)) for r in (FLIP,TURN)]
        aligned = Trial(self.setup, True, (I,I), (0,0,50,5))
        plan = best_path(self.steps, {"A":[a],"B":[*others,aligned]})
        self.assertIs(plan["B"], aligned)

    def test_gauge_prefers_accessible_then_short_and_low(self):
        trials = [Trial(self.setup, gauge=g) for g in
                  [(1,0,0,0), (0,1,8,2), (0,0,21,1), (0,0,14,15), (0,0,14,2)]]
        self.assertIs(best_path(self.steps, {"A":trials})["A"], trials[-1])

    def test_shared_gauge_projection_with_prebend(self):
        state, _, panels = _sheet(angle=-60, edge=70, pitch=30)
        ctrl = StagedBendSequenceController(state, order=["B01","B02"])
        ctrl.add_prebend("B01", -30)
        session = NS(controller=ctrl, fold_state=state, graph=state.graph, fixed_panel=state.fixed_panel,
                     panel_vertices_xy=panels, bend_order=ctrl.order)
        panel = NS(session=session, tool_library=None, _fast_advisory_orientation_keys=set(),
                   backgauge_model=BackgaugeModel2D(10,10,{},automatic=True,cad_geometry_enabled=True))
        gauge = SelectionGauge(panel)
        gauge._gauge_limit_geometry = lambda *a: ((0,20,-4,4,-3,3),(-3,3),(),())
        original = dict(state.angles)
        costs = [gauge(0, self.setup, direction) for direction in (False,True)]
        self.assertEqual(sorted(round(v[2],1) for v in costs), [70.,117.8])
        self.assertEqual(gauge(1, self.setup, True)[0], 0)
        self.assertEqual(original, state.angles)

    def test_stock_lengths_reused_only_when_screened(self):
        fixture = stock_fixture.SupportedStockTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.steps = self.steps[:2]
        self.tools = [fixture.p,fixture.d]
        self.session.fold_state.bends["B"].axis_xyz = ((0,0,0),(100,0,0))
        for blocked in (False, True):
            def check(session, cycle, ops, operation_tools, **kw):
                hits = ops[0]=="A" and operation_tools["A"].active_bend_length_mm==100 and blocked
                return stock_fixture.usable([{"tool":"punch"}] if hits else [])
            plan, _, errors = self.run_plan(check)
            self.assertFalse(errors)
            self.assertEqual(plan["A"].active_bend_length_mm, 75 if blocked else 100)
            self.assertEqual(plan["B"].active_bend_length_mm, 100)

    def test_restore_stage_directions_without_pinning_them(self):
        fixture = storage_fixture.ProjectPlan()
        fixture.setUp()
        panel = fixture.panel
        expected = {"B02.1":True, "B02.2":False}
        panel._automatic_loading = dict(expected)
        rows = json.loads(json.dumps(operation_storage.capture(panel)))
        panel._automatic_loading.clear()
        operation_storage.restore(panel, rows, [])
        self.assertEqual(panel._automatic_loading, expected)
        self.assertNotIn("B02.2", panel._operation_overrides)
        view = loading_orientation_mixin(None,None,None,None)()
        view.session = panel.session
        view._automatic_loading = expected
        view._manual_orientation_overrides = {"B01":False}
        view._manual_operation_orientation_overrides = {}
        view._manual_orientation_order = ()
        view._default_loading_orientation_map = lambda order:dict.fromkeys(order, False)
        self.assertTrue(view._effective_operation_orientation_map()["B02.1"])
        view._manual_operation_orientation_overrides["B02.1"] = False
        self.assertFalse(view._effective_operation_orientation_map()["B02.1"])


    def test_native_spans_outside_clamps_are_not_mountable(self):
        fixture = stock_fixture.SupportedStockTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        spans = NS(punch_span_xm=(-25,25), punch_sections_xm=((-25,25),), die_span_xm=(-25,25))
        fixed = replace(self.base, match_active_bend_length=False, punch_section_offsets_xm=(0.,),
                        punch=self.p, die=self.d)
        self.p.source_file, self.d.source_file = "P.FCStd", "D.FCStd"
        failure = {}
        with patch.object(auto, "verified_fixed_tool_spans", return_value=spans):
            result = auto.candidate_setup(fixed,self.p,self.d,50,fixture.clamps,failure=failure)
        self.assertIsNone(result)
        self.assertEqual(failure["reason"], "NO_CLAMP_COMPATIBLE_ASSEMBLY")

    def test_locked_sheet_and_counters(self):
        counters = {}
        def check(session, cycle, ops, **kw):
            if ops == ("B",):
                self.assertFalse(cycle.loading_orientation_by_bend["B"])
            return stock_fixture.usable()
        plan, blocked, errors = self.run_plan(check, locked_orientations={"B"}, metrics=counters,
                                              gauge=lambda i,s,r: (0,0,20 if r else 40,0))
        self.assertFalse(blocked or errors)
        self.assertEqual(len(plan),3)
        self.assertFalse(any(self.selected.values()))
        self.assertEqual(counters["tool_changes"],0)
        self.assertEqual(counters["segment_moves"],0)
        self.assertEqual(counters["turns"],0)

    def test_full_length_candidate_precedes_shortening_another_die(self):
        self.p.source_file = "P.FCStd"
        def check(session, cycle, ops, operation_tools, **kw):
            setup = operation_tools[ops[0]]
            return stock_fixture.usable([{"tool":"punch"}] if setup.die is self.d else [])
        attempts = []
        def shorter(*args):
            attempts.append(True)
            yield self.setup
        with patch.object(auto, "_shorter_setups", side_effect=shorter) as fallbacks:
            plan, blocked, errors = self.run_plan(check, limits=(1.,1.))
        self.assertFalse(blocked or errors)
        self.assertTrue(all(s.die is self.other for s in plan.values()))
        self.assertTrue(fallbacks.called)
        self.assertFalse(attempts)

    def test_inventory_change_with_identical_timestamp_and_size(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from freecad.bendseq.core.kinematics2d.segment_assembly_planner import write_inventory
        from freecad.bendseq.core.kinematics2d.virtual_segments import layout

        with TemporaryDirectory() as root:
            file = Path(root) / "die" / "D.FCStd"
            file.parent.mkdir()
            file.touch()
            tool = NS(source_file=file)
            stock = file.with_suffix(".tooling.json")
            write_inventory(file, [dict(length_mm=835, quantity=1)])
            old = stock.stat()
            self.assertEqual(len(layout(tool, 167, punch=False)), 1)
            write_inventory(file, [dict(length_mm=100, quantity=2)])
            os.utime(stock, ns=(old.st_atime_ns,old.st_mtime_ns))
            self.assertEqual(stock.stat().st_size, old.st_size)
            self.assertEqual(layout(tool, 167, punch=False), ((100., "", 0), (100., "", 0)))

    def test_repeated_die_stock_length_is_solved_once_despite_preference_change(self):
        from freecad.bendseq.core.kinematics2d import virtual_segments
        stock = [dict(length_mm=50, quantity=2)]
        calls = []
        def check(session, cycle, ops, operation_tools, **kw):
            op, = ops
            die = operation_tools[op].die.tool_id
            calls.append((op, die))
            return stock_fixture.usable([{"tool": "die"}] if op == "A" and die == "D1" else [])
        with patch.object(virtual_segments, 'inventory', return_value=("LOADED", "", stock)), \
             patch.object(auto, '_die_layouts', wraps=auto._die_layouts) as solve:
            plan, blocked, errors = self.run_plan(check)
        self.assertFalse(blocked or errors)
        self.assertEqual(solve.call_count, 1)
        self.assertEqual(next(die for op, die in calls if op == "B"), "D2")
        self.assertTrue(all(setup.die.tool_id == "D2" for setup in plan.values()))

    def test_rejected_alternate_axis_has_explanation_even_without_preview(self):
        reasons, previews = {}, {}
        def check(session, cycle, ops, operation_tools, **kw):
            op, = ops
            if cycle.loading_orientation_by_bend[op]:
                return stock_fixture.usable([dict(tool="punch", phase="BENDING", component="panel")])
            return dict(stock_fixture.usable(), unresolved=[dict(reason="incomplete")])
        plan, blocked, errors = self.run_plan(check, reasons=reasons, rejected=previews)
        self.assertFalse(plan or previews)
        self.assertEqual(set(errors), set("ABC"))
        for op in "ABC":
            self.assertEqual(len(reasons[op]), 1)  # equivalent candidate causes aggregated
            message, = reasons[op]
            self.assertIn("P / D1", message)
            self.assertIn("180°", message)
            self.assertIn("panel", message)

    def test_no_valid_tool_reports_missing_kind(self):
        from freecad.bendseq.ui.localization import tr
        self.tools = [self.p]
        reasons = {}
        plan, blocked, errors = self.run_plan(lambda *_a, **_kw: self.fail("screen without die"), reasons=reasons)
        self.assertFalse(plan or errors)
        self.assertEqual(blocked, list("ABC"))
        for op in blocked:
            self.assertIn(tr("die"), next(iter(reasons[op])))
