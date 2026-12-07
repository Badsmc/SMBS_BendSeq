import unittest
from types import SimpleNamespace as NS

from freecad.bendseq.core.kinematics2d.smart_sequence_search import (
    BendToolAssignment, CONDITIONAL_PUNCH, PREBEND, TOOL_REPLACEMENT,
    search_smart_sequences,
)


def candidate(order=("B01", "B02"), cost=10.0, reverse=False):
    return NS(operation_ids=order, estimated_cost=cost,
              orientations=lambda: {key: reverse for key in order})


def assignment(operation="B01", punch="P0", die="D0", recovery="ORIGINAL"):
    return BendToolAssignment(operation, operation, punch, die, recovery=recovery)


class SmartSequenceSearchTests(unittest.TestCase):
    def run_search(self, evaluate, tools=None, prebend=None, conditional=None,
                   score=None, candidates=None):
        calls = []
        def tool_options(operation_id, current):
            calls.append(("tools", operation_id, current.punch_id if current else None))
            return (tools or {}).get((operation_id, current.punch_id if current else None), ())
        def try_prebend(plan, operation_id, assignments, stages):
            calls.append(("prebend", operation_id))
            return (prebend or {}).get(operation_id)
        def try_conditional(plan, operation_id, assignments, stages):
            calls.append(("conditional", operation_id))
            return (conditional or {}).get(operation_id)
        result = search_smart_sequences(
            candidates or (candidate(),), evaluate=evaluate,
            tool_options=tool_options, try_prebend=try_prebend,
            try_conditional_punch=try_conditional,
            score=score or (lambda plan, assignments, stages: {
                "sequence": plan.estimated_cost,
                "tool_changes": sum(a.recovery == TOOL_REPLACEMENT for a in assignments.values()),
                "prebends": len(stages),
                "conditional": sum(a.recovery == CONDITIONAL_PUNCH for a in assignments.values()),
            }),
            initial_assignments={"B01": assignment()},
            max_results=10, max_states=100,
        )
        return result, calls

    def test_tool_replacement_is_tried_before_prebend_and_conditional(self):
        def evaluate(plan, assignments, stages):
            if assignments["B01"].punch_id == "P1":
                return {"status": "SAMPLED_2D_TOOLS_ONLY", "complete": True}
            return {"status": "POTENTIAL_2D_INTERFERENCE",
                    "findings": [{"operation": "B01"}]}
        result, calls = self.run_search(
            evaluate, tools={("B01", "P0"): (assignment(punch="P1"),)},
            prebend={"B01": "PREBEND_30_DEG"},
            conditional={"B01": assignment(punch="P_COND")},
        )
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].assignment_map()["B01"].punch_id, "P1")
        self.assertNotIn(("prebend", "B01"), calls)
        self.assertNotIn(("conditional", "B01"), calls)

    def test_prebend_is_used_only_after_tool_library_is_exhausted(self):
        def evaluate(plan, assignments, stages):
            if stages.get("B01") == "PREBEND_30_DEG":
                return {"status": "SAMPLED_2D_TOOLS_ONLY", "complete": True}
            return {"status": "POTENTIAL_2D_INTERFERENCE",
                    "findings": [{"operation": "B01"}]}
        result, calls = self.run_search(
            evaluate, tools={("B01", "P0"): (assignment(punch="P1"),),
                             ("B01", "P1"): ()},
            prebend={"B01": "PREBEND_30_DEG"},
            conditional={"B01": assignment(punch="P_COND")},
        )
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].stage_map()["B01"], "PREBEND_30_DEG")
        self.assertIn(("prebend", "B01"), calls)
        self.assertNotIn(("conditional", "B01"), calls)

    def test_conditional_punch_is_last_resort_after_prebend_fails(self):
        def evaluate(plan, assignments, stages):
            if assignments["B01"].recovery == CONDITIONAL_PUNCH:
                return {"status": "SAMPLED_2D_TOOLS_ONLY", "complete": True}
            return {"status": "POTENTIAL_2D_INTERFERENCE",
                    "findings": [{"operation": "B01"}]}
        result, calls = self.run_search(
            evaluate, prebend={"B01": "PREBEND_30_DEG"},
            conditional={"B01": assignment(punch="P_COND")},
        )
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].assignment_map()["B01"].recovery,
                         CONDITIONAL_PUNCH)
        self.assertLess(calls.index(("prebend", "B01")),
                        calls.index(("conditional", "B01")))

    def test_partial_or_timeout_report_never_triggers_fallback(self):
        result, calls = self.run_search(
            lambda *args: {"status": "TIME_BUDGET_UNVERIFIED",
                           "complete": False, "pending": ["B01"]},
            tools={("B01", "P0"): (assignment(punch="P1"),)},
            prebend={"B01": "PREBEND_30_DEG"},
            conditional={"B01": assignment(punch="P_COND")},
        )
        self.assertEqual(result.candidates, ())
        self.assertEqual(result.unresolved_states, 1)
        self.assertEqual(calls, [])

    def test_each_recovery_branch_is_replayed_with_its_own_assignments(self):
        observed = []
        def evaluate(plan, assignments, stages):
            observed.append((assignments["B01"].punch_id, stages.get("B02")))
            if assignments.get("B02") is not None and assignments["B02"].punch_id == "P2":
                return {"status": "SAMPLED_2D_TOOLS_ONLY", "complete": True}
            if assignments["B01"].punch_id == "P1":
                return {"status": "POTENTIAL_2D_INTERFERENCE",
                        "findings": [{"operation": "B02"}]}
            return {"status": "POTENTIAL_2D_INTERFERENCE",
                    "findings": [{"operation": "B01"}]}
        result, calls = self.run_search(
            evaluate,
            tools={("B01", "P0"): (assignment(punch="P1"),),
                   ("B02", None): (assignment("B02", "P2", "D2"),)},
            candidates=(candidate(("B01", "B02")),),
        )
        self.assertIn(("tools", "B01", "P0"), calls, msg=str(result.to_dict()))
        self.assertTrue(any(row[0] == "P1" for row in observed),
                        msg="Observed replays: " + repr(observed) + "; calls: " + repr(calls))
        self.assertTrue(result.candidates, msg=str(result.to_dict()))

    def test_candidates_are_ranked_by_combined_weight_and_limited_to_ten(self):
        plans = tuple(candidate((f"B{i:02}",), cost=float(i)) for i in range(12))
        result = search_smart_sequences(
            plans,
            evaluate=lambda *args: {"status": "SAMPLED_2D_TOOLS_ONLY", "complete": True},
            tool_options=lambda *args: (), try_prebend=lambda *args: None,
            try_conditional_punch=lambda *args: None,
            score=lambda plan, assignments, stages: {"sequence": plan.estimated_cost,
                                                       "tool": 2.0},
            max_results=10,
        )
        self.assertEqual(len(result.candidates), 10)
        self.assertEqual(result.candidates[0].weight, 2.0)
        self.assertEqual(result.candidates[-1].weight, 11.0)


if __name__ == "__main__":
    unittest.main()
