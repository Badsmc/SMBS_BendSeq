from dataclasses import replace
from unittest import TestCase


class InterruptedBends(TestCase):
    def test_slot_requires_matching_material_gap_and_profile(self):
        try:
            import FreeCAD as App
            import Part
        except ImportError:
            self.skipTest("FreeCAD required")
        from freecad.bendseq.integration.interrupted_bends import join_slots, resolve
        from freecad.bendseq.integration.sheetmetal_unfold_reader import BendRecord2D
        from freecad.bendseq.integration.panel_builder import partition_flat_pattern
        first = BendRecord2D("B01",90,90,1.5,8,(20,0,0),(20,8,0),1.5,.4,1.5,3.3)
        second = replace(first,bend_id="B02",start_xyz=(20,20,0),end_xyz=(20,12,0))
        slot = Part.makePlane(10,4,App.Vector(15,8,0))
        self.assertEqual(len(join_slots([first,second],[])[0]),2)
        self.assertEqual(len(join_slots([first,replace(second,radius_mm=2)],[slot])[0]),2)
        rows,holes,probes = join_slots([first,second],[slot])
        # No sketch name, label, document or UnfoldSketches property required.
        self.assertEqual(resolve(None,None,[first,second],[slot.OuterWire])[0],rows)
        self.assertEqual([r.length_mm for r in rows],[20])
        lines = (((20,0),(20,20)),)
        result = partition_flat_pattern(Part.makePlane(40,20),lines,lines,rows,
                                        slots=holes,probes=probes)
        self.assertEqual(len(result.panels),2)
        self.assertTrue(all(face.common(slot).Area < 1e-6 for face in result.panel_faces))
