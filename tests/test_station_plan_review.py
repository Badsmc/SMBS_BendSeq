import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from freecad.bendseq.core.kinematics2d.station_plan_review import review_plans
M="freecad.bendseq.core.kinematics2d.station_plan_review"

class StationPlanReviewTests(unittest.TestCase):
    def test_collision_alternative_rank_and_live_session_preserved(self):
        s=NS(station_draft="previous")
        a,b=NS(stations=("A",)),NS(stations=("B",))
        ca=NS(operation_ids=("A",),estimated_cost=1,orientations=lambda:{"A":False})
        cb=NS(operation_ids=("A",),estimated_cost=2,orientations=lambda:{"A":True})
        report=dict(completed=["A"],pending=[],findings=[],conditional_findings=[],unresolved=[],samples=15,reason="")
        with patch(M+".validate_station_layout"),patch(M+".search_station_candidates",
                side_effect=[NS(candidates=(ca,)),NS(candidates=(cb,))]),patch(M+".isolated_session",
                side_effect=lambda *a:NS(station_draft=None)),patch(M+".screen_station_sequence",
                side_effect=[dict(report,findings=[{"operation":"A"}]),report]):
            result=review_plans(s,[a,b],{}, {},None,{}, {},None)
        self.assertEqual(s.station_draft,"previous")
        self.assertEqual([r.status for r in result],["SAMPLED_NO_COLLISION","CONFIRMED_COLLISION"])
