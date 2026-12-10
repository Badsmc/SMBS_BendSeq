import unittest
from pathlib import Path
from unittest.mock import patch
from freecad.bendseq.core.geometry_backend.io.tooling_catalog import ToolDescriptor, ToolingCatalog
from freecad.bendseq.core.kinematics2d.auto_tool_selection import BendRequirement, shortlist


def tool(kind, name, length=100, quantity=2, **metadata):
    path = Path(name + ".FCStd")
    return ToolDescriptor(name, kind, path, path.with_suffix(".tooling.json"), True,
                          dict(segments=[dict(length_mm=length, quantity=quantity)], **metadata))


def catalog(punches, dies):
    return ToolingCatalog(Path("."), tuple(punches), tuple(dies))


def plan(*args, **kwargs):
    return dict(status="ASSEMBLY_CANDIDATE_UNVERIFIED", punch_segments=[{}],
                die_segments=[{}], punch_total_mm=200, die_total_mm=200)


class AutoToolSelectionTests(unittest.TestCase):
    def test_inventory_rejects_short_tools_and_uses_shared_span(self):
        c = catalog([tool("punch", "short", 100, 1), tool("punch", "long")],
                    [tool("die", "die", v_width_mm=12)])
        with patch("freecad.bendseq.core.kinematics2d.auto_tool_selection.plan_pair_for_bend",
                   side_effect=plan) as mock:
            r = shortlist(c, [BendRequirement("B01", 80, 20)], object(), required_span_mm=180)
        self.assertEqual([x.punch_id for x in r.candidates], ["long"])
        self.assertEqual(r.rejected, (("short", "", "INSUFFICIENT_STOCK"),))
        self.assertEqual(mock.call_args.args[2], 180)
        self.assertTrue(mock.call_args.kwargs["full_coverage"])
        self.assertEqual(r.candidates[0].status, "CANDIDATE_UNVERIFIED")

    def test_shortlist_preserves_each_die_before_repeating_a_die(self):
        c = catalog(
            [tool("punch", "punch_a"), tool("punch", "punch_b")],
            [tool("die", "die_a", v_width_mm=12),
             tool("die", "die_b", v_width_mm=16),
             tool("die", "die_c", v_width_mm=20)],
        )
        with patch(
            "freecad.bendseq.core.kinematics2d.auto_tool_selection.plan_pair_for_bend",
            side_effect=plan,
        ):
            result = shortlist(
                c, [BendRequirement("B01", 100, 20)], object(),
                max_results=len(c.dies), max_pairs=len(c.punches) * len(c.dies),
            )
        self.assertEqual(
            {candidate.die_id for candidate in result.candidates},
            {"die_a", "die_b", "die_c"},
        )
        self.assertEqual(len(result.candidates), len(c.dies))

    def test_continuous_length_mode_ignores_segment_inventory(self):
        c = catalog([tool("punch", "p", 100, 0)],
                    [tool("die", "d", 100, 0, v_width_mm=12)])
        lengths = {("punch", "p"): 800.0, ("die", "d"): 800.0}
        continuous_plan = dict(status="ASSEMBLY_CANDIDATE_UNVERIFIED",
            punch_segments=[{"length_mm": 800.0}], die_segments=[{"length_mm": 800.0}],
            punch_total_mm=800.0, die_total_mm=800.0)
        with patch("freecad.bendseq.core.kinematics2d.auto_tool_selection.plan_pair_for_continuous_tools",
                   return_value=continuous_plan) as planner:
            r = shortlist(c, [BendRequirement("B01", 155, 20)], object(),
                          ignore_segments=True, continuous_lengths=lengths)
        self.assertEqual(len(r.candidates), 1)
        self.assertEqual(r.candidates[0].plan["punch_total_mm"], 800.0)
        self.assertEqual(r.rejected, ())
        planner.assert_called_once()

    def test_virtual_active_bend_mode_uses_virtual_span_not_source_stock(self):
        c = catalog([tool("punch", "p", 100, 0)],
                    [tool("die", "d", 100, 0, v_width_mm=12)])
        lengths = {("punch", "p"): 498.18, ("die", "d"): 498.18}
        continuous_plan = dict(status="ASSEMBLY_CANDIDATE_UNVERIFIED",
            punch_segments=[{"length_mm": 498.18}], die_segments=[{"length_mm": 498.18}],
            punch_total_mm=498.18, die_total_mm=498.18)
        events = []
        with patch("freecad.bendseq.core.kinematics2d.auto_tool_selection.plan_pair_for_continuous_tools",
                   return_value=continuous_plan) as planner:
            r = shortlist(c, [BendRequirement("B01", 155, 20)], object(),
                          required_span_mm=498.18, ignore_segments=True,
                          continuous_lengths=lengths, continuous_length_mode="VIRTUAL_ACTIVE_BEND",
                          trace=lambda event, **data: events.append((event, data)))
        self.assertEqual(len(r.candidates), 1)
        self.assertIn("SEGMENT_INVENTORY_IGNORED_VIRTUAL_ACTIVE_BEND_LENGTH_USED",
                      r.candidates[0].warnings)
        self.assertEqual(planner.call_args.args[:3], (498.18, 498.18, 498.18))
        self.assertEqual(next(data["mode"] for event, data in events if event == "INVENTORY_FILTER"),
                         "VIRTUAL_ACTIVE_BEND_LENGTH")

    def test_virtual_mode_requires_continuous_length_mode(self):
        c = catalog([tool("punch", "p")], [tool("die", "d")])
        with self.assertRaisesRegex(ValueError, "requires continuous-length mode"):
            shortlist(c, [BendRequirement("B01", 100)], object(),
                      continuous_length_mode="VIRTUAL_ACTIVE_BEND")

    def test_continuous_length_mode_rejects_tool_shorter_than_bend(self):
        c = catalog([tool("punch", "p", 100, 0)], [tool("die", "d", 100, 0)])
        lengths = {("punch", "p"): 154.9, ("die", "d"): 800.0}
        r = shortlist(c, [BendRequirement("B01", 155)], object(),
                      ignore_segments=True, continuous_lengths=lengths)
        self.assertFalse(r.candidates)
        self.assertIn(("p", "", "INSUFFICIENT_TOOL_LENGTH"), r.rejected)

    def test_continuous_length_mode_requires_measured_native_length(self):
        c = catalog([tool("punch", "p")], [tool("die", "d")])
        r = shortlist(c, [BendRequirement("B01", 100)], object(),
                      ignore_segments=True, continuous_lengths={})
        self.assertFalse(r.candidates)
        self.assertTrue(all(row[2] == "TOOL_LENGTH_UNAVAILABLE" for row in r.rejected))

    def test_die_with_v_opening_larger_than_flange_is_rejected(self):
        c = catalog(
            [tool("punch", "p")],
            [tool("die", "wide", v_width_mm=30),
             tool("die", "fits", v_width_mm=12)],
        )
        events = []
        with patch(
            "freecad.bendseq.core.kinematics2d.auto_tool_selection.plan_pair_for_bend",
            side_effect=plan,
        ) as planner:
            r = shortlist(
                c, [BendRequirement("B01", 100, 8)], object(),
                trace=lambda event, **data: events.append((event, data)),
            )
        self.assertEqual([candidate.die_id for candidate in r.candidates], ["fits"])
        self.assertEqual(planner.call_count, 1)
        self.assertEqual(
            r.rejected,
            (("p", "wide", "FLANGE_TOO_SHORT_FOR_DIE:B01:8.000mm<V_HALF_15.000mm"),),
        )
        rejected = next(data for event, data in events
                        if event == "DIE_REJECTED_FLANGE_SUPPORT")
        self.assertEqual(rejected["short_bends"], (("B01", 8.0),))

    def test_die_support_is_checked_for_every_bend_in_shared_shortlist(self):
        c = catalog(
            [tool("punch", "p")],
            [tool("die", "v12", v_width_mm=12)],
        )
        r = shortlist(
            c,
            [BendRequirement("B01", 100, 20),
             BendRequirement("B02", 100, 5.9)],
            object(),
        )
        self.assertFalse(r.candidates)
        self.assertIn("FLANGE_TOO_SHORT_FOR_DIE:B02", r.rejected[0][2])


    def test_nested_sidecar_v_opening_is_read_and_wide_die_rejected(self):
        c = catalog(
            [tool("punch", "p")],
            [tool("die", "wide", datums={"v_opening_mm": 30}),
             tool("die", "fits", datums={"v_opening_mm": 12})],
        )
        with patch(
            "freecad.bendseq.core.kinematics2d.auto_tool_selection.plan_pair_for_bend",
            side_effect=plan,
        ) as planner:
            r = shortlist(c, [BendRequirement("B01", 100, 8)], object())
        self.assertEqual([candidate.die_id for candidate in r.candidates], ["fits"])
        self.assertEqual(planner.call_count, 1)
        self.assertIn("FLANGE_TOO_SHORT_FOR_DIE:B01", r.rejected[0][2])

    def test_unknown_die_opening_is_rejected_not_assumed_compatible(self):
        c = catalog([tool("punch", "p")], [tool("die", "unknown")])
        with patch(
            "freecad.bendseq.core.kinematics2d.auto_tool_selection.plan_pair_for_bend",
            side_effect=plan,
        ) as planner:
            r = shortlist(c, [BendRequirement("B01", 100, 8)], object())
        self.assertFalse(r.candidates)
        self.assertEqual(r.rejected[0][2], "DIE_V_OPENING_UNKNOWN")
        planner.assert_not_called()

    def test_unknown_flange_is_kept_as_unverified_candidate(self):
        c = catalog([tool("punch", "p")], [tool("die", "v12", v_width_mm=12)])
        events = []
        with patch(
            "freecad.bendseq.core.kinematics2d.auto_tool_selection.plan_pair_for_bend",
            side_effect=plan,
        ) as planner:
            r = shortlist(
                c, [BendRequirement("B01", 100)], object(),
                trace=lambda event, **data: events.append((event, data)),
            )
        self.assertEqual(len(r.candidates), 1)
        self.assertIn("FLANGE_SUPPORT_UNVERIFIED:B01", r.candidates[0].warnings)
        self.assertEqual(r.candidates[0].status, "CANDIDATE_UNVERIFIED")
        planner.assert_called_once()
        self.assertTrue(any(event == "DIE_FLANGE_SUPPORT_UNVERIFIED" for event, _ in events))

    def test_no_plan_or_cancel_is_not_feasibility(self):
        c = catalog([tool("punch", "p")], [tool("die", "d", v_width_mm=12)])
        with patch("freecad.bendseq.core.kinematics2d.auto_tool_selection.plan_pair_for_bend",
                   return_value=dict(status="NO_CLAMP_COMPATIBLE_ASSEMBLY")):
            r = shortlist(c, [BendRequirement("B01", 100, 20)], object())
        self.assertFalse(r.candidates)
        self.assertEqual(r.rejected[0][2], "NO_CLAMP_COMPATIBLE_ASSEMBLY")
        stopped = shortlist(c, [BendRequirement("B01", 100)], object(), cancelled=lambda: True)
        self.assertFalse(stopped.complete)
        self.assertEqual(stopped.examined, 0)


    def test_technology_excludes_estimated_overload_before_planner(self):
        from freecad.bendseq.core.kinematics2d.bending_technology import Material, TechnologyInputs
        c = catalog([tool("punch", "p")], [tool("die", "narrow", v_width_mm=8),
                                         tool("die", "wide", v_width_mm=24)])
        events = []
        with patch("freecad.bendseq.core.kinematics2d.auto_tool_selection.plan_pair_for_bend",
                   side_effect=plan) as planner:
            r = shortlist(c, [BendRequirement("B01", 100, 40, 3, 90)], object(),
                          technology_inputs=TechnologyInputs(Material("Test", 450, "test"), 50),
                          trace=lambda event, **data: events.append((event, data)))
        self.assertEqual([x.die_id for x in r.candidates], ["wide"])
        self.assertEqual(planner.call_count, 1)
        self.assertIn("ESTIMATED_MACHINE_OVERLOAD", r.rejected[0][2])
        self.assertEqual(sum(e == "TECHNOLOGY_PAIR" for e, _ in events), 2)
        self.assertAlmostEqual(r.candidates[0].technology["strokes"][0]["total_reference_kn"], 23.9625)
