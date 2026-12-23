"""Native FCStd fixtures are generated locally, without shipping demo assets."""
from dataclasses import replace
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase

from freecad.bendseq.bcode import Station
from freecad.bendseq.bcode.stations import compile_station, stock
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D


class InstalledRows(TestCase):
    def test_adjacent_mixed_height_stations(self):
        try:
            import FreeCAD
            import Part
        except ImportError:
            self.skipTest("Native FreeCAD required")
        from freecad.bendseq.core.kinematics2d.parametric_tool import starter_recipes
        from freecad.bendseq.integration.parametric_tool_native import create_tool, ToolLibrary25D
        from freecad.bendseq.core.kinematics2d.segment_assembly_planner import write_inventory
        from freecad.bendseq.core.kinematics2d.station_cad import stack_contact
        from freecad.bendseq.core.kinematics2d.native_tool_loader import working_coverage
        from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import _native_tool_trees, run_inline
        from freecad.bendseq.core.kinematics2d.verified_tool_spans import verified_fixed_tool_spans
        from freecad.bendseq.ui.bend_instructions_pdf import _cached_meshes
        from freecad.bendseq.commands.operation_storage import assignment_row, restore

        with TemporaryDirectory() as root:
            for recipe in starter_recipes():
                if recipe.tool_id not in {"SMBS_DEMO_P88","SMBS_DEMO_P30","SMBS_DEMO_V10","SMBS_DEMO_V12"}:
                    continue
                path = create_tool(recipe, root)
                if recipe.tool_id == "SMBS_DEMO_P30":
                    rows = [dict(length_mm=100, quantity=1, cutout_side=side, cutout_mm=10,
                                 cutout_bottom_mm=8, cutout_top_mm=40) for side in ("left","right")]
                else:
                    rows = [dict(length_mm=835 if recipe.tool_id=="SMBS_DEMO_V12" else 200,quantity=1)]
                write_inventory(path, rows)
            lib = ToolLibrary25D(root)
            profiles, counts = stock(lib)
            self.assertEqual(len(profiles),5)
            cfg = ClampConfig.from_defaults((-600,-400,-200,0,200,400,600,800))
            step = NS(operation_id="B01",bend_id="B01")
            session = NS(fold_state=NS(bends={"B01":NS(axis_xyz=((0,0,0),(100,0,0)))}),
                         controller=NS(operation_steps=(step,)))
            panel = NS(tool_library=lib, session=session, tooling_setup=ToolingSetup2D(),
                       _virtual_clamps=lambda:cfg, _tool_plan_key=lambda:1)
            centres = {"SMBS_DEMO_P88":-300., "SMBS_DEMO_V10":-300., "SMBS_DEMO_V12":250.}
            pieces = tuple(replace(p,x=centres.get(p.tool,200. if p.side=="left" else 300.)) for p in counts)
            mixed = Station("A",-300.,cfg.centres_mm,pieces)
            setup = compile_station(panel,step,mixed)
            self.assertEqual(verified_fixed_tool_spans(setup).punch_sections_xm,((-400.,-200.),))
            trees = run_inline(_native_tool_trees(setup,None,lambda:None,float("inf")))
            self.assertEqual(set(trees),{"punch","die","clamps"})
            from freecad.bendseq.core.kinematics2d.station_cad import clamp_obstacle
            shifted = ClampConfig.from_defaults((-100.,100.))
            punch = trees["punch"][0]
            from unittest.mock import patch
            with patch("freecad.bendseq.core.kinematics2d.mesh_sequence_screen._native_tools",
                       return_value=(("punch",punch),("die",trees["die"][0]))):
                regular = run_inline(_native_tool_trees(NS(),None,lambda:None,float("inf"),shifted))
            obstacle = regular["clamps"][0]
            self.assertAlmostEqual(obstacle.machine_shape.BoundBox.XMin,-175.)
            self.assertAlmostEqual(obstacle.machine_shape.BoundBox.ZMin,punch.machine_shape.BoundBox.ZMax)
            self.assertNotEqual(obstacle.mesh_generation,trees["clamps"][0].mesh_generation)
            self.assertEqual(clamp_obstacle(setup,punch,shifted).mesh_generation,
                             trees["clamps"][0].mesh_generation)
            from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import SheetSamples, _sample_pairs
            samples = SheetSamples()
            z = punch.machine_shape.BoundBox.ZMax
            triangle = ((-610.,0.,z-2),(-610.,0.,z+2),(-590.,0.,z+2))
            def scan(stroke):
                return run_inline(_sample_pairs(samples, {"clamps":stroke}, (("sheet",triangle),),
                                  (("clamps",trees["clamps"][1]),), set(), stroke, float("inf")))
            self.assertEqual(scan(10.), [])
            self.assertEqual(scan(0.), [("clamps","sheet")])
            self.assertEqual(scan(0.), [("clamps","sheet")])
            self.assertEqual(samples.crossing_hits,1)
            self.assertTrue(working_coverage((-350.,-250.),trees["punch"][0]).is_covered)
            self.assertFalse(working_coverage((-350.,100.),trees["punch"][0]).is_covered)
            self.assertIsNone(stack_contact(trees,150.,.0001))
            kind, volume, bounds, *_ = stack_contact(trees,0.,.0001)
            self.assertEqual(kind,"punch")
            self.assertGreater(volume,0.)
            self.assertGreater(bounds["xmin"],0.)  # On the inactive side.
            meshes = _cached_meshes({},setup,None)
            for name, tool, facets in meshes:
                self.assertTrue(facets)
                self.assertEqual(tool.span_xm,trees[name][0].span_xm)
            warnings = []
            saved = assignment_row(setup,True)
            self.assertEqual(set(saved["station_refs"]["punch"]), {"SMBS_DEMO_P88", "SMBS_DEMO_P30"})
            self.assertEqual(set(saved["station_refs"]["die"]), {"SMBS_DEMO_V10", "SMBS_DEMO_V12"})
            restore(panel,{"B01":saved},warnings)
            self.assertFalse(warnings)
            self.assertEqual(panel._operation_overrides["B01"].station_layout.layout,mixed)
            # The neighbouring die is outside the working run but still blocks
            # geometry; a same-ID inventory edit must not be silently rebound.
            neighbour = next(p for p in setup.station_layout.profiles if p.tool_id == "SMBS_DEMO_V12")
            from pathlib import Path
            write_inventory(Path(neighbour.source_file), [dict(length_mm=835, quantity=2)])
            restore(panel, {"B01": saved}, warnings)
            self.assertTrue(any("modified profile: SMBS_DEMO_V12" in w for w in warnings))
            self.assertFalse(panel._operation_overrides["B01"].visible)
