"""Automatic finger pitch and operation-local tooling screening regressions."""
from dataclasses import replace
from time import perf_counter
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.commands import auto_tooling as auto
from freecad.bendseq.commands.tooling_rank import Trial, best_path
from freecad.bendseq.core.kinematics2d import mesh_sequence_screen as mesh
from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D, BackgaugePosition2D
from freecad.bendseq.core.kinematics2d.gauge_preview import centered_gauge_stations, fingers_overlap
from freecad.bendseq.ui.pdf_backgauge import gauge_for_pdf


class FingerPitch(TestCase):
    bounds = (0., 200., -50., 50., -7., 7.)

    def wall(self, x, width, z=0.):
        a, b = x-width/2, x+width/2
        return NS(vertices=((8.65,a,z), (8.65,b,z), (8.65,b,z+1.5), (8.65,a,z+1.5)))

    def project(self, width, z=0., spacing=0., x=0.):
        faces = [self.wall(x, width, z)]
        pair = centered_gauge_stations(faces, 2, spacing, gauge_bounds=self.bounds)
        model = BackgaugeModel2D(10, 4, {}, automatic=True, cad_geometry_enabled=True,
                                 cad_second_station_xm_mm=50, fixed_spacing_mm=spacing)
        workspace = NS(session=NS(), backgauge_model=model,
                       _gauge_limit_geometry=lambda i: (self.bounds, (-7., 7.), (), ()),
                       _gauge_stations_for_index=lambda i: pair,
                       _backgauge_preview_position=lambda i: (BackgaugePosition2D(8.65, 7.), ""))
        return gauge_for_pdf(workspace, 0, NS(bend_id="A"), faces, x, bend_length=width)

    def test_move_both_centres_with_shifted_station_and_keep_actual_s(self):
        for x in (-50., 0., 80.):
            gauge = self.project(185.6, x=x)
            self.assertAlmostEqual(gauge.stations[0], x-50.5)
            self.assertAlmostEqual(gauge.stations[1], x+50.5)
            self.assertFalse(gauge.nominal)
            self.assertEqual(gauge.stop.s_mm, 8.65)
        self.assertEqual(self.project(300.).stations, (-75., 75.))

    def test_unreachable_and_manual_overlaps_remain_nominal(self):
        self.assertTrue(self.project(185.6, z=-5.5).nominal)
        self.assertTrue(self.project(90.).nominal)
        fixed = self.project(185.6, spacing=92.8)
        self.assertTrue(fixed.nominal)
        self.assertAlmostEqual(fixed.stations[1]-fixed.stations[0], 92.8)

    def test_separate_lands_and_single_finger(self):
        faces = [self.wall(-50., 18.), self.wall(50., 18.)]
        pair = centered_gauge_stations(faces, 2, gauge_bounds=self.bounds)
        self.assertEqual(len(pair), 2)
        self.assertFalse(fingers_overlap(pair, self.bounds))
        self.assertEqual(centered_gauge_stations(faces[:1], 1, gauge_bounds=self.bounds), (-50.,))


class ToolingContinuity(TestCase):
    def setUp(self):
        self.steps = [NS(operation_id=b, bend_id=b) for b in "ABC"]
        self.punch, self.die, self.other = [
            NS(kind=kind, tool_id=name, validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)
            for name, kind in (("P", auto.ToolKind.PUNCH), ("D1", auto.ToolKind.DIE), ("D2", auto.ToolKind.DIE))]
        self.punch.punch_reversed = False
        self.setup = auto.ToolingSetup2D(match_active_bend_length=True, punch=self.punch, die=self.die)

    def test_gap_preserves_die_without_implying_a_sheet_transfer(self):
        common = Trial(self.setup)
        other = Trial(replace(self.setup, die=self.other))
        end = Trial(self.setup, reverse=True)
        totals = {}
        plan = best_path(self.steps, {"A":[other, common], "C":[end]}, totals=totals)
        self.assertEqual(plan, {"A":common, "C":end})
        self.assertEqual(totals["turns"], 0)
        self.assertEqual(totals["tool_changes"], 0)

    def test_excess_is_only_a_tiebreaker(self):
        long = Trial(replace(self.setup, die_length_override_mm=670.), gauge=(0,0,9.,7.), bend_length=185.6)
        short = replace(long, setup=replace(self.setup, die_length_override_mm=190.), gauge=(0,0,9.,7.00000017))
        self.assertIs(best_path(self.steps, {"A":[long, short]})["A"], short)
        self.assertIs(best_path(self.steps, {"A":[long, replace(short, gauge=(0,1,9.,7.))]})["A"], long)

    def test_prune_only_same_die_at_loading(self):
        session = NS(fold_state=NS(bends={"A":NS(axis_xyz=((0,0,0),(50,0,0)))}))
        cycle = NS(tooling=self.setup, loading_orientation_by_bend={"A":False})
        def run(phase, staged=False):
            calls = []
            session.controller = NS(has_stages=staged)
            def screen(session, cycle, ops, operation_tools, **kw):
                setup = operation_tools["A"]
                reverse = cycle.loading_orientation_by_bend["A"]
                calls.append((setup.die.tool_id, reverse, setup.punch.punch_reversed))
                hit = dict(operation="A", bend="A", tool="die", phase=phase, fraction=0.,
                           angle_deg=0., sampled_machine_pose={"angles_deg":{"A":0.}}, occ_overlap_volume_mm3=1.)
                bad = setup.die is self.die or not reverse
                return dict(samples=1 if bad else 15, pending=[], unresolved=[], conditional_findings=[],
                            findings=[hit] if bad else [], reason="FIRST_CONFIRMED_COLLISION" if bad else "")
            selected = {}
            with patch.object(auto, "screen_mesh_sequence", screen):
                chosen, blocked, errors = auto.select_tools(
                    session, cycle, self.steps[:1], [self.punch,self.die,self.other], 30, .001,
                    lambda *_:None, selected_orientations=selected)
            self.assertFalse(errors or blocked)
            self.assertIs(chosen["A"].die, self.other)
            self.assertTrue(selected["A"])
            return len(calls)
        self.assertEqual(run("APPROACH"), 4)
        self.assertEqual(run("BENDING"), 7)
        self.assertEqual(run("APPROACH", True), 7)

    def test_die_key_separates_station_direction_and_lower_span(self):
        key = auto._approach_die_key(self.setup, 50., False)
        for option in (replace(self.setup, station_xm_mm=100.), replace(self.setup, die_length_override_mm=45.),
                       replace(self.setup, die_section_offsets_xm=(10.,))):
            self.assertNotEqual(key, auto._approach_die_key(option, 50., False))
        self.assertNotEqual(key, auto._approach_die_key(self.setup, 50., True))


class MeshCandidates(TestCase):
    def test_partial_cache_keeps_original_pair_order_and_respects_exclusions(self):
        tool = ((0,0,0), (10,0,0), (0,10,0))
        tree = mesh._tree([(mesh._bounds(tool), tool)], lambda: None)
        triangle = ((1,1,-1), (1,1,1), (2,1,1))
        triangles = (("A", triangle), ("B", triangle))
        trees = (("punch", tree), ("die", tree))
        samples = mesh.SheetSamples()
        def screen(punch, excluded=()):
            return mesh.run_inline(mesh._sample_pairs(samples, {"punch":punch, "die":1},
                                   triangles, trees, excluded, 0., perf_counter()+5))
        pairs = [(k,c) for c in "AB" for k in ("punch","die")]
        self.assertEqual(screen(1), pairs)
        self.assertEqual(screen(2), pairs)
        self.assertEqual(samples.crossing_hits, 1)
        self.assertEqual(screen(2, {pairs[0]}), pairs[1:])
        self.assertEqual(samples.crossing_hits, 3)
        self.assertEqual(screen(3, {pairs[0]}), pairs[1:])
        self.assertNotIn(3, samples.crossings["punch"])
