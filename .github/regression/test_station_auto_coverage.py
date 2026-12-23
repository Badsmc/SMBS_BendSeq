"""Regression for SQin: two 100-mm punches, 835-mm die and 205-mm bend."""
from dataclasses import replace
from types import SimpleNamespace as NS
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch, Mock

from freecad.bendseq.commands import auto_tooling as auto
from freecad.bendseq.bcode import Piece, Station
from freecad.bendseq.bcode.stations import BoundStation, compile_station
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
from freecad.bendseq.core.kinematics2d.tooling_assembly import ToolAssembly, end_shortfalls_mm
from freecad.bendseq.core.kinematics2d.verified_tool_spans import VerifiedToolSpans
from freecad.bendseq.ui.operation_checks import failure_text, verdict


class StationCoverage(TestCase):
    def setUp(self):
        self.clamps = ClampConfig.from_defaults(tuple(range(-900, 901, 200)))
        self.station = Station("S01", -50., self.clamps.centres_mm, (
            Piece("punch", "P30", -100., 100., False,"left",10.,15.,134.),
            Piece("punch", "P30", 0., 100., False,"right",10.,15.,134.),
            Piece("die", "V12", -50., 835.)))
        self.punch, self.die = [NS(kind=k,tool_id=n,validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)
                                for k,n in ((auto.ToolKind.PUNCH,"P30"),(auto.ToolKind.DIE,"V12"))]
        self.native = VerifiedToolSpans((-150.,50.),(-467.5,367.5),"P","D",
                                         ((-150.,-50.),(-50.,50.)),((-467.5,367.5),))
        self.base = auto.ToolingSetup2D(match_active_bend_length=True)
        self.setup = replace(self.base, match_active_bend_length=False,
            punch=self.punch,die=self.die,station_xm_mm=-50.,
            active_bend_length_mm=205.,station_layout=BoundStation(self.station,self.clamps,(),(2.5,0.)),
            tool_assembly=ToolAssembly(205., self.native.punch_sections_xm,self.native.die_sections_xm,(),(0.,0.)))

    def test_exact_log_lengths_and_strict_thresholds(self):
        for length, expected in ((184.6,0.),(204.6,2.3),(205.,2.5),(215.,7.5),(216.,8.)):
            with self.subTest(length=length), patch.object(auto,"verified_fixed_tool_spans",return_value=self.native):
                coverage = auto._native_stock_coverage(self.setup,length,(7.5,0.))
                self.assertAlmostEqual(coverage["shortfall_ends_mm"][0][0],expected)
                self.assertAlmostEqual(coverage["shortfall_ends_mm"][0][1],expected)
                self.assertAlmostEqual(auto._shortfalls(self.setup,length)[0],expected)
                self.assertEqual(coverage["covered"],length <= 215.)
                self.assertEqual(auto._stock_covers_bend(self.setup,length,(0.,0.)),length <= 200.)
        # Non-station physical candidates retain full coverage.
        with patch.object(auto,"verified_fixed_tool_spans",return_value=self.native):
            self.assertFalse(auto._stock_covers_bend(replace(self.setup,station_layout=None),205.,(7.5,0.)))

    def test_neighbouring_punch_cannot_cover_gap_or_hide_asymmetric_shortage(self):
        # The complete ram has enough X extent; the active run is too short.
        native = replace(self.native,punch_span_xm=(-150.,450.),
                         punch_sections_xm=((-150.,-50.),(-50.,43.)))
        with patch.object(auto,"verified_fixed_tool_spans",return_value=native):
            coverage = auto._native_stock_coverage(self.setup,205.,(7.5,0.))
        self.assertEqual(coverage["shortfall_ends_mm"][0],(2.5,9.5))
        self.assertFalse(coverage["covered"])
        self.assertIn("9.5",failure_text("NATIVE_STOCK_COVERAGE",205.,coverage))
        with self.assertRaises(ValueError):
            end_shortfalls_mm(-50.,205.,((-150.,-55.),(-45.,50.)))
        native = replace(self.native,die_sections_xm=((-150.,50.),))
        with patch.object(auto,"verified_fixed_tool_spans",return_value=native):
            self.assertFalse(auto._stock_covers_bend(self.setup,205.,(7.5,0.)))
            self.assertTrue(auto._stock_covers_bend(self.setup,205.,(7.5,2.5)))

    def test_pinned_trials_run_for_all_twelve_without_replacing_assignment(self):
        order=("B10","B06","B02","B12","B08","B04","B11","B07","B03","B09","B05","B01")
        lengths={op:(184.6 if op in ("B09","B10","B11","B12") else 205. if op in ("B01","B02","B03","B04") else 204.6) for op in order}
        steps=[NS(operation_id=op,bend_id=op) for op in order]
        session=NS(fold_state=NS(bends={op:NS(axis_xyz=((0,0,0),(length,0,0))) for op,length in lengths.items()}))
        pinned={op:replace(self.setup,active_bend_length_mm=lengths[op]) for op in order}
        cycle=NS(tooling=self.base,loading_orientation_by_bend={op:i%2==0 for i,op in enumerate(order)})
        def screen(session,cycle,ops,operation_tools,**kwargs):
            op,=ops
            self.assertIs(operation_tools[op],pinned[op])
            self.assertTrue(cycle.loading_orientation_by_bend[op]==(order.index(op)%2==0))
            return dict(samples=15,pending=[],unresolved=[],unassigned=[],findings=[],conditional_findings=[],reason="")
        for limit, count in ((0.,4),(7.5,12)):
            tester=Mock(side_effect=screen)
            with patch.object(auto,"verified_fixed_tool_spans",return_value=self.native),patch.object(auto,"screen_mesh_sequence",tester):
                selected,blocked,errors=auto.select_tools(session,cycle,steps,[self.punch,self.die],30,.001,
                                     lambda *_:None,clamps=self.clamps,pinned=pinned,
                                     selected_orientations={},limits=(limit,0.))
            self.assertEqual(len(selected),count)
            self.assertEqual(tester.call_count,count)
            self.assertEqual(len(blocked),12-count)
            self.assertFalse(errors)
            self.assertTrue(all(selected[op] is pinned[op] for op in selected))
        # Permitted shortfall still cannot suppress an actual collision.
        bad=dict(samples=15,pending=[],unresolved=[],unassigned=[],findings=[dict(tool="punch")],conditional_findings=[],reason="")
        with patch.object(auto,"verified_fixed_tool_spans",return_value=self.native),patch.object(auto,"screen_mesh_sequence",return_value=bad):
            selected,blocked,errors=auto.select_tools(session,cycle,steps,[self.punch,self.die],30,.001,
                                  lambda *_:None,clamps=self.clamps,pinned=pinned,limits=(7.5,0.))
        self.assertFalse(selected)
        self.assertEqual(len(blocked),12)
        self.assertEqual(verdict(complete=True,notes=("shortfall",))[0],"warning")

    def test_real_native_stock_spans_for_205_mm_bend(self):
        try:
            import FreeCAD
            import Part
        except ImportError:
            self.skipTest("Native FreeCAD required")
        from freecad.bendseq.core.kinematics2d.parametric_tool import starter_recipes
        from freecad.bendseq.integration.parametric_tool_native import create_tool, ToolLibrary25D
        from freecad.bendseq.core.kinematics2d.segment_assembly_planner import write_inventory
        from freecad.bendseq.core.kinematics2d.verified_tool_spans import verified_fixed_tool_spans
        from freecad.bendseq.bcode.stations import stock
        with TemporaryDirectory() as root:
            for recipe in starter_recipes():
                if recipe.tool_id not in {"SMBS_DEMO_P30","SMBS_DEMO_V12"}:
                    continue
                path=create_tool(recipe,root)
                rows=([dict(length_mm=100,quantity=1,cutout_side=side,cutout_mm=10,
                            cutout_bottom_mm=8,cutout_top_mm=40) for side in ("left","right")]
                      if recipe.tool_id=="SMBS_DEMO_P30" else [dict(length_mm=835,quantity=1)])
                write_inventory(path,rows)
            lib=ToolLibrary25D(root)
            profiles,counts=stock(lib)
            pieces=tuple(replace(p,x=-100. if p.side=="left" else 0. if p.side=="right" else -50.) for p in counts)
            layout=Station("S01",-50.,self.clamps.centres_mm,pieces)
            step=NS(operation_id="B06",bend_id="B06")
            panel=NS(session=NS(fold_state=NS(bends={"B06":NS(axis_xyz=((0,0,0),(205,0,0)))})),
                     tooling_setup=auto.ToolingSetup2D())
            with patch("freecad.bendseq.ui.mesh_preferences.shortfall_limits",return_value=(7.5,0.)):
                setup=compile_station(panel,step,layout,resources=((self.clamps,1965.),(profiles,counts)))
            native=verified_fixed_tool_spans(setup)
            self.assertEqual(native.punch_sections_xm, self.native.punch_sections_xm)
            self.assertEqual(native.die_sections_xm, self.native.die_sections_xm)
            self.assertEqual(auto._native_stock_coverage(setup,205.,(7.5,0.))["shortfall_ends_mm"],((2.5,2.5),(0.,0.)))
            self.assertFalse(auto._stock_covers_bend(setup,205.,(0.,0.)))
            self.assertTrue(auto._stock_covers_bend(setup,205.,(7.5,0.)))
