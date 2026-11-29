from dataclasses import dataclass, replace
from types import SimpleNamespace
import unittest

from freecad.bendseq.core.kinematics2d.bend_zone import bend_parameters, make_bend_zone
from freecad.bendseq.core.kinematics2d.bending_stations import BendingStation, StationSetup
from freecad.bendseq.core.kinematics2d.panel_graph import GraphEdge, PanelGraph
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState
from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig, CyclePhase, PressCycleError
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
from freecad.bendseq.core.kinematics2d.station_cycle import build_station_cycle


@dataclass(frozen=True)
class Profile:
    tool_id: str
    punch_datums: object = None
    die_datums: object = None
    punch_reversed: bool = False
    validation_status: object = None


class StationCycleTests(unittest.TestCase):
    def setUp(self):
        zone = make_bend_zone("A", ((0, 0), (20, 0)), bend_parameters(90, 2, 1, .4))
        graph = PanelGraph(("base", "flange"), (
            GraphEdge("A", "flange", "base", 90, ((0, 0, 0), (20, 0, 0)), zone),
        ))
        self.source = StagedBendSequenceController(FoldState(graph, "base"))
        self.source.add_prebend("A", 30)
        self.setup = StationSetup((-200, 200), tuple(
            BendingStation(sid, sid, "P", die, x, ((-25, 25),), ((-25, 25),))
            for sid, die, x in (("S1", "D1", -100), ("S2", "D2", 100))
        ), assignments=(("A.1", "S1"), ("A.2", "S2")))
        self.profiles = {
            ("punch", "P"): Profile("P", punch_datums=SimpleNamespace(
                tip_radius_mm=1, included_angle_deg=85)),
            **{("die", sid): Profile(sid, die_datums=SimpleNamespace(
                v_opening_mm=opening, shoulder_radius_mm=1, die_angle_deg=85,
                v_depth_mm=15)) for sid, opening in (("D1", 10), ("D2", 14))},
        }
        self.outlines = {"base": ((0, -20), (20, -20), (20, -3), (0, -3))}

    def build(self, setup):
        return build_station_cycle(setup, self.source, self.profiles,
                                   {"A.1": False, "A.2": True}, self.outlines, CycleConfig())

    def test_prebend_then_finish_at_different_stations(self):
        cycle, stations = self.build(self.setup)
        self.assertEqual(stations, ("S1", "S2"))
        self.assertEqual(cycle.coupled_kinematics.die_opening_v_mm, 10)
        cycle.play_all()
        transfer_seen = False
        arrival_seen = False
        for _ in range(1000):
            cycle.advance_time(0.05)
            if cycle.phase == CyclePhase.TRANSFER:
                transfer_seen = True
                self.assertAlmostEqual(cycle.current_angle_deg, 30)
                axis_center = (10, 0, 0)
                self.assertAlmostEqual(cycle.transfer_3d.start.apply(axis_center)[0], -100)
                self.assertAlmostEqual(cycle.transfer_3d.end.apply(axis_center)[0], 100)
            if cycle.active_index == 1 and cycle.phase == CyclePhase.APPROACH:
                arrival_seen = True
                self.assertAlmostEqual(cycle.current_angle_deg, 30)
                self.assertEqual(cycle.tooling.die.tool_id, "D2")
                self.assertEqual(cycle.coupled_kinematics.die_opening_v_mm, 14)
            if cycle.phase == CyclePhase.COMPLETED:
                break
        self.assertTrue(transfer_seen and arrival_seen)
        self.assertEqual(cycle.phase, CyclePhase.COMPLETED)
        self.assertAlmostEqual(cycle.current_angle_deg, 90)
        self.assertEqual(self.source.fold_state.angles, {"A": 0.0})

    def test_missing_finish_assignment_blocks_before_playback(self):
        with self.assertRaisesRegex(PressCycleError, r"A\.2: no assigned station"):
            self.build(replace(self.setup, assignments=(("A.1", "S1"),)))

    def test_inadequate_finish_coverage_blocks_before_playback(self):
        first, second = self.setup.stations
        second = replace(second, die_spans=((-5, 5),))
        with self.assertRaisesRegex(PressCycleError, r"A\.2: station does not cover"):
            self.build(replace(self.setup, stations=(first, second)))

    def test_auto_assignment_preserves_pin_and_minimizes_station_changes(self):
        from freecad.bendseq.core.kinematics2d.station_assignment import suggest_station_assignments

        draft = replace(self.setup, assignments=(("A.2", "S2"),))
        plan = suggest_station_assignments(
            draft, self.source, self.profiles, {"A.1": False, "A.2": True}, self.outlines,
        )
        self.assertEqual(dict(plan.setup.assignments), {"A.1": "S2", "A.2": "S2"})
        self.assertEqual((plan.station_changes, plan.travel_mm), (0, 0))
        self.assertEqual(draft.assignments, (("A.2", "S2"),))


    def test_fast_search_keeps_stages_and_pins_and_excludes_sampled_hits(self):
        from unittest.mock import patch

        from freecad.bendseq.core.kinematics2d.station_fast_search import search_station_candidates

        class Sampler:
            samples = 0

            def sample(self, state, placement, ram_z, *, active_station, active_bend, phase):
                self.samples += 1
                if active_station == "S2" and abs(state.angles[active_bend[0]]) < 0.1:
                    return SimpleNamespace(station_id="S1", tool_id="P", sheet_component="base", volume_mm3=2)

        session = SimpleNamespace(controller=self.source, panel_build=None, panel_vertices_xy=self.outlines)
        draft = replace(self.setup, assignments=(("A.2", "S2"),))
        with patch("freecad.bendseq.core.kinematics2d.station_fast_search.StationCollisionSampler",
                   return_value=Sampler()):
            report = search_station_candidates(
                draft, session, self.profiles, (), CycleConfig(),
                fixed_orientations={"A.2": True}, limit_seconds=2,
            )
        self.assertTrue(any(case["status"] == "TOOL_HIT" for case in report.checks))
        self.assertTrue(report.candidates, report.checks)
        for candidate in report.candidates:
            self.assertEqual(candidate.operation_ids, ("A.1", "A.2"))
            self.assertEqual(dict(candidate.station_assignments), {"A.1": "S1", "A.2": "S2"})
            self.assertTrue(candidate.orientations()["A.2"])
        self.assertEqual(self.source.fold_state.angles, {"A": 0.0})

    def test_station_rejects_known_flange_that_cannot_reach_die_shoulders(self):
        outlines = dict(self.outlines, flange=((0, 2), (20, 2), (20, 6), (0, 6)))
        with self.assertRaisesRegex(PressCycleError, r"A\.2: flange depth 6 mm is below required support 7 mm"):
            build_station_cycle(self.setup, self.source, self.profiles,
                                {"A.1": False, "A.2": True}, outlines, CycleConfig())

    def test_coaxial_spans_share_stroke_only_with_same_station_and_tool_coverage(self):
        bend_specs = (("A", 0, 90), ("B", 25, 90), ("C", 50, -90))
        edges = []
        vertices = {"base": ((-5, -20), (80, -20), (80, -3), (-5, -3))}
        for bid, start, angle in bend_specs:
            axis = ((start, 0), (start + 20, 0))
            zone = make_bend_zone(bid, axis, bend_parameters(angle, 2, 1, .4))
            edges.append(GraphEdge(bid, bid, "base", angle,
                                   tuple((x, y, 0) for x, y in axis), zone))
            vertices[bid] = ((start, 3), (start + 20, 3), (start + 20, 15), (start, 15))
        state = FoldState(PanelGraph(tuple(vertices), tuple(edges)), "base")
        source = StagedBendSequenceController(state, ("A", "B", "C"))
        layout = replace(self.setup, assignments=(("A", "S1"), ("B", "S1"), ("C", "S1")))
        orientations = dict.fromkeys(("A", "B", "C"), False)

        def make_cycle(setup, choices=orientations):
            return build_station_cycle(setup, source, self.profiles, choices, vertices, CycleConfig())[0]

        cycle = make_cycle(layout)
        self.assertEqual(cycle.stroke_bends(0), ("A", "B"))
        self.assertEqual(cycle.stroke_bends(2), ("C",))
        cycle.play_all()
        active = set()
        for _ in range(1000):
            cycle.advance_time(.05)
            active.add(cycle.active_index)
            if cycle.phase == CyclePhase.COMPLETED:
                break
        self.assertEqual(cycle.phase, CyclePhase.COMPLETED)
        self.assertEqual(active, {0, 2})
        self.assertEqual(cycle.sequence.fold_state.angles, {"A": 90, "B": 90, "C": -90})

        self.assertEqual(make_cycle(layout, dict(orientations, B=True)).stroke_bends(0), ("A",))
        split = replace(layout, assignments=(("A", "S1"), ("B", "S2"), ("C", "S1")))
        self.assertEqual(make_cycle(split).stroke_bends(0), ("A",))
        self.assertEqual(make_cycle(replace(layout, combine_strokes=False)).stroke_bends(0), ("A",))
        first, second = layout.stations
        narrow = replace(first, punch_spans=((-15, 15),), die_spans=((-15, 15),))
        self.assertEqual(make_cycle(replace(layout, stations=(narrow, second))).stroke_bends(0), ("A",))


        from unittest.mock import patch
        from freecad.bendseq.core.kinematics2d.station_fast_search import search_station_candidates

        class GroupContactSampler:
            samples = 0

            def sample(self, state, placement, ram_z, *, active_station, active_bend, phase):
                self.samples += 1
                if len(active_bend) > 1:
                    return SimpleNamespace(station_id="S2", tool_id="D2", sheet_component="base", volume_mm3=4)

        session = SimpleNamespace(controller=source, panel_build=None, panel_vertices_xy=vertices)
        with patch("freecad.bendseq.core.kinematics2d.station_fast_search.StationCollisionSampler",
                   return_value=GroupContactSampler()):
            report = search_station_candidates(
                layout, session, self.profiles, (), CycleConfig(),
                fixed_orientations=orientations, limit_seconds=2,
            )
        first_hit, separate = report.checks[:2]
        self.assertEqual((first_hit["status"], separate["status"]), ("TOOL_HIT", "NO_TOOL_HIT_AT_SAMPLES"))
        self.assertFalse(report.candidates[0].combine_station_strokes)
