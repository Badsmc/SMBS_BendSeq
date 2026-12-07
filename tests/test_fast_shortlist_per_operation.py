import unittest
from types import SimpleNamespace as NS

from freecad.bendseq.core.kinematics2d.fast_bfm_beam_search import FastCandidate
from freecad.bendseq.core.kinematics2d.fast_shortlist_screening import screen_fast_shortlist
from freecad.bendseq.core.kinematics2d.staged_bends import BendOperation


class FakeFoldState:
    def __init__(self):
        self.angles = {}
        self.transforms = {}

    def reset_all(self):
        self.angles.clear()
        self.transforms.clear()

    def set_angle(self, bend_id, angle):
        self.angles[bend_id] = angle


def setup(name):
    return NS(
        punch=NS(name=name + "-P", source_file=name + "-P.FCStd", validation_status="VERIFIED"),
        die=NS(name=name + "-D", source_file=name + "-D.FCStd", validation_status="VERIFIED"),
        match_active_bend_length=False,
    )


class PerOperationFastScreenTests(unittest.TestCase):
    def test_each_operation_is_screened_with_its_assigned_tooling(self):
        state = FakeFoldState()
        operations = (
            BendOperation("B01", "B01", 90.0),
            BendOperation("B02", "B02", -90.0),
        )
        candidate = FastCandidate(
            ("B01", "B02"), (("B01", False), ("B02", True)),
            estimated_cost=3.0, proximity_risk=0.0,
        )
        selected = {"B01": setup("FIRST"), "B02": setup("SECOND")}
        seen = []

        def probe(fold_state, operation, reverse, tooling, outlines, deadline):
            seen.append((operation.operation_id, tooling.punch.name, reverse))
            return "SAMPLED_2D_TOOLS_ONLY", "per_operation_test"

        report = screen_fast_shortlist(
            state, operations, (candidate,), {"P0": ((0, 0), (1, 0), (0, 1))},
            setup("BASE"), tooling_by_operation=selected,
            budget_seconds=1.0, probe=probe,
        )
        self.assertEqual(report.checks[0].status, "SAMPLED_2D_TOOLS_ONLY")
        self.assertEqual(seen, [
            ("B01", "FIRST-P", False),
            ("B02", "SECOND-P", True),
        ])

    def test_unassigned_operation_uses_legacy_shared_tooling(self):
        state = FakeFoldState()
        operations = (BendOperation("B01", "B01", 90.0),)
        candidate = FastCandidate(
            ("B01",), (("B01", False),), estimated_cost=1.0, proximity_risk=0.0,
        )
        base = setup("BASE")
        seen = []

        def probe(fold_state, operation, reverse, tooling, outlines, deadline):
            seen.append(tooling.punch.name)
            return "SAMPLED_2D_TOOLS_ONLY", "legacy_fallback"

        screen_fast_shortlist(
            state, operations, (candidate,), {"P0": ((0, 0), (1, 0), (0, 1))},
            base, budget_seconds=1.0, probe=probe,
        )
        self.assertEqual(seen, ["BASE-P"])

    def test_unknown_operation_assignment_is_rejected(self):
        state = FakeFoldState()
        operations = (BendOperation("B01", "B01", 90.0),)
        candidate = FastCandidate(
            ("B01",), (("B01", False),), estimated_cost=1.0, proximity_risk=0.0,
        )
        with self.assertRaises(ValueError):
            screen_fast_shortlist(
                state, operations, (candidate,), {"P0": ((0, 0), (1, 0), (0, 1))},
                setup("BASE"), tooling_by_operation={"UNKNOWN": setup("OTHER")},
                budget_seconds=1.0, probe=lambda *args: ("SAMPLED_2D_TOOLS_ONLY", ""),
            )


if __name__ == "__main__":
    unittest.main()
