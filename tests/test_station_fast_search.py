import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch,Mock
from freecad.bendseq.core.kinematics2d.station_fast_search import search_station_candidates

MODULE="freecad.bendseq.core.kinematics2d.station_fast_search"

class StationFastTests(unittest.TestCase):
    def test_each_operation_gets_assigned_tool_and_missing_assignment_fails(self):
        operations=(NS(operation_id="A",bend_id="A"),NS(operation_id="B",bend_id="B"))
        session=NS(controller=NS(operation_steps=operations,fold_state=NS(graph=1,fixed_panel="P")),
                   panel_vertices_xy={})
        a,b=NS(station_id="S1"),NS(station_id="S2")
        setup=NS(assigned_station=lambda op:{"A":a,"B":b}[op])
        report=Mock(candidates=())
        with patch(MODULE+".FoldState"), patch(MODULE+".tooling_for_station",side_effect=["pair1","pair2"]), \
             patch(MODULE+".search_fast_candidates",return_value=report) as fast:
            r=search_station_candidates(session,setup,{},{"A":True},{},None)
        self.assertEqual(r.candidates,())
        self.assertEqual(fast.call_args.kwargs["tooling_by_operation"],{"A":"pair1","B":"pair2"})
        self.assertEqual(fast.call_args.kwargs["station_by_operation"],{"A":"S1","B":"S2"})
        self.assertEqual(fast.call_args.kwargs["fixed_orientations"],{"A":True})
        with self.assertRaisesRegex(ValueError,"missing station"):
            search_station_candidates(session,NS(assigned_station=lambda x:None),{}, {},{},None)
