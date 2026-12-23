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
        for angle in (-90, 45):
            other = replace(second, fold_angle_deg=angle)
            self.assertEqual(len(join_slots([first, other], [slot])[0]), 2)
        rows,holes,probes = join_slots([first,second],[slot])
        # No sketch name, label, document or UnfoldSketches property required.
        self.assertEqual(resolve(None,None,[first,second],[slot.OuterWire])[0],rows)
        self.assertEqual([r.length_mm for r in rows],[20])
        lines = (((20,0),(20,20)),)
        result = partition_flat_pattern(Part.makePlane(40,20),lines,lines,rows,
                                        slots=holes,probes=probes)
        self.assertEqual(len(result.panels),2)
        self.assertTrue(all(face.common(slot).Area < 1e-6 for face in result.panel_faces))

    def test_fragmented_dxf_group_edit_and_profile_boundaries(self):
        try:
            import FreeCAD, Part
        except ImportError:
            self.skipTest("FreeCAD required")
        from types import SimpleNamespace as NS
        from freecad.bendseq.integration.flat_input import choose_input, active_input
        from freecad.bendseq.integration.dxf_manual import build_session

        def rectangle(x, y, w, h):
            v = [(x,y),(x+w,y),(x+w,y+h),(x,y+h),(x,y)]
            return list(zip(v,v[1:]))

        contour = rectangle(0,0,80,40)
        contour[-1] = ((0,40), (0,.005))
        lines = (contour + rectangle(15,8,10,4) + rectangle(15,25,10,5)
                 + [((20,0),(20,8)), ((20,25),(20,12)), ((20,30),(20,40)),
                    ((55,0),(55,40)), ((3,2),(4,2))])
        def read(path, layers, **kwargs):
            layers.extend(["cut"]*12 + ["Body_Unfold_Sketch_Bends"]*4 + ["Body_Labels"])
            return lines
        _, drawing = choose_input(NS(Selection=NS(getSelection=list)),
            NS(QFileDialog=NS(getOpenFileName=lambda *_: ("x.dxf",""))),None,read,{})
        self.assertEqual(drawing.rows(set()), [12,15])
        self.assertEqual(drawing.annotations, {"Body_Labels"})
        drawing.assign(13, -120., set())
        drawing.assign(15, 45., set())
        enabled = set(drawing.layers)-drawing.annotations
        geometry, angles, profiles = active_input(drawing, enabled, set())
        session = build_session("demo", geometry, angles, 1., 1., .4, profiles=profiles)
        self.assertEqual([(r.bend_id,r.fold_angle_deg,r.length_mm) for r in session.unfold_data.bends],
                         [("B01",-120.,40.),("B02",45.,40.)])
        drawing.grouped = False
        drawing.assign(13, 120., set())
        drawing.grouped = True
        self.assertEqual(drawing.rows(set()), [12,13,14,15])
        self.assertEqual(drawing.angles[12], -120.)
        self.assertEqual(drawing.angles[13], 120.)

    def test_contour_cannot_bridge_missing_material(self):
        from freecad.bendseq.integration.dxf_manual import join_outline
        with self.assertRaises(ValueError):
            join_outline([((0,0),(40,0)), ((40,0),(40,10)),
                          ((40,10),(0,10)), ((0,10),(0,4))], tolerance=.01)

    def test_many_cutouts_share_one_axis_and_keep_mixed_profiles_separate(self):
        try:
            import FreeCAD as App
            import Part
        except ImportError:
            self.skipTest("FreeCAD required")
        from freecad.bendseq.integration.interrupted_bends import join_slots
        from freecad.bendseq.integration.flat_input import prepare_axes
        from freecad.bendseq.integration.sheetmetal_unfold_reader import BendRecord2D
        width = 4.
        holes = [Part.makePlane(10., width, App.Vector(15., 4.*(2*i+1), 0.)) for i in range(52)]
        # 53 material fragments with 52 genuine gaps.
        records = [BendRecord2D(f"B{i+1:02}",90.,90.,1.,width,
                               (20.,8.*i,0.),(20.,8.*i+width,0.),1.5,.4,1.,2.5)
                   for i in range(53)]
        rows, slots, probes = join_slots(records,holes)
        self.assertEqual(len(rows),1)
        self.assertEqual(len(slots),52)
        self.assertEqual(rows[0].length_mm,420.)
        self.assertIn(rows[0].bend_id,probes)
        # Reconstruct a grouped Unfold line through the exact shared path.
        axes, bends, cutouts, _ = prepare_axes([((20.,0.),(20.,420.))], {0:90.},
                                               1.5, 1., .4, {0:(1.,.4,True)}, holes)
        self.assertEqual(axes, (((20.,0.),(20.,420.)),))
        self.assertEqual(len(bends),1)
        self.assertEqual(len(cutouts),52)
        records[26] = replace(records[26], fold_angle_deg=-90.)
        mixed, _, _ = join_slots(records,holes)
        self.assertEqual(len(mixed),3)
        self.assertEqual([r.fold_angle_deg for r in mixed],[90.,-90.,90.])
