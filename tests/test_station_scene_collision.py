import unittest
from types import SimpleNamespace as NS
from freecad.bendseq.core.kinematics2d.press_cycle import CyclePhase
from freecad.bendseq.core.kinematics2d.station_scene_collision import (\n    volume_candidates, transform_components_for_scene,\n)

class NativeSceneTests(unittest.TestCase):
    def test_containment_and_clamp_volume_do_not_require_surface_crossing(self):
        solid=NS(BoundBox="sheet")
        objects=[("S2","punch",NS(BoundBox="tool")),("CLAMP-1","clamp",NS(BoundBox="clamp"))]
        results=list(volume_candidates([("A",solid)],objects,phase=CyclePhase.TRANSFER,
            fraction=.5,active_station="S1",active_bend="A",min_overlap=1e-4,
            skip=set(),check_budget=lambda:None,gap=lambda a,b:0,
            common=lambda *a,**k:(1,{"zmin":0,"zmax":1})))
        self.assertEqual([r[0] for r in results],["hit","hit"])
        self.assertEqual([r[1][1] for r in results],["punch","clamp"])

    def test_already_screened_pair_is_not_repeated_and_errors_are_unresolved(self):
        solid=NS(BoundBox="sheet")
        objects=[("S1","punch",NS(BoundBox="tool")),("S2","die",NS(BoundBox="die"))]
        def broken(*a,**k):
            raise ValueError("kernel")
        results=list(volume_candidates([("A",solid)],objects,phase=CyclePhase.APPROACH,
            fraction=0,active_station="S1",active_bend="A",min_overlap=1e-4,
            skip={("S1","punch","A",False)},check_budget=lambda:None,
            gap=lambda a,b:0,common=broken))
        self.assertEqual(len(results),1)
        self.assertEqual(results[0][0],"unresolved")
