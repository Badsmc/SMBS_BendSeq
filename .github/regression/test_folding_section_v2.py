"""Reference working section from the dimensioned manual-folder sketch."""
from dataclasses import replace
from unittest import TestCase

from freecad.bendseq.folding_brake.models import xws070
from freecad.bendseq.folding_brake.profile import FoldingProfile
from freecad.bendseq.folding_brake.kinematics import Pose
from freecad.bendseq.folding_brake.segments import candidates
from freecad.bendseq.folding_brake.geometry import Geometry, machine_shapes
from freecad.bendseq.folding_brake.program import generate, bound
from freecad.bendseq.bcode import dumps, loads
from test_folding_brake import session


class FoldingSection(TestCase):
    def test_default_reference_is_original(self):
        from freecad.bendseq.folding_brake.workspace import reference_profile
        self.assertEqual(reference_profile(),xws070.profile())

    def test_reference_snapshot_and_existing_profile(self):
        old=xws070.profile()
        new=xws070.section_profile()
        self.assertEqual(old.visual_model,"xws070")
        self.assertEqual(new.visual_model,"section_v2")
        self.assertEqual(new.finger_height_mm+new.beam_height_mm,212.)
        self.assertEqual(new.finger_height_mm,69.)
        self.assertEqual(new.finger_top_setback_mm,new.finger_height_mm)
        self.assertEqual(new.beam_depth_mm,new.beam_height_mm)
        self.assertEqual(new.bed_depth_mm,25.)
        self.assertEqual(new.leaf_depth_mm,15.)
        self.assertEqual(FoldingProfile.from_record(old.record()),old)
        self.assertEqual(FoldingProfile.from_record(new.record()),new)
        with self.assertRaises(ValueError):
            replace(new,geometry_estimated=False)
        s=session()
        for p in (old,new):
            layout=next(candidates(p,100.))
            program=generate(s,xws070.REFERENCE_NAME,p,{"B01":layout},"S235JR")
            self.assertEqual(bound(s,loads(dumps(program))),(p,{"B01":layout}))

    def test_native_section_and_motion(self):
        try:import FreeCAD,Part
        except ImportError:self.skipTest("Native FreeCAD unavailable")
        p=xws070.section_profile()
        layout=next(candidates(p,100.))
        home=Pose("CLAMP",0.,0.,0.)
        closed=dict(machine_shapes(p,layout,1.5,home))
        self.assertAlmostEqual(closed["bed"].BoundBox.YLength,25.)
        self.assertAlmostEqual(closed["folding_leaf"].BoundBox.YLength,15.)
        self.assertLess(closed["bed"].Volume,p.width_mm*p.bed_depth_mm*p.bed_height_mm)
        self.assertAlmostEqual(closed["clamp_beam"].Volume,
                               .5*p.width_mm*p.beam_depth_mm*p.beam_height_mm,places=5)
        for pose in (home,Pose("CLAMP",0.,0.,46.),Pose("FOLD",45.,45.,0.),
                     Pose("FOLD",90.,90.,0.),Pose("RETURN",90.,0.,0.)):
            raw=dict(machine_shapes(p,layout,1.5,pose))
            visual={part.name:part for part in xws070.parts(p,layout,1.5,pose)}
            for name,key,style in (("BedBeam","bed","section_bed"),
                                   ("ClampingBeam","clamp_beam","section_beam"),
                                   ("Finger01","finger:1","section_punch"),
                                   ("FoldingBeam","folding_leaf","section_leaf")):
                shape=raw[key]
                self.assertTrue(shape.isValid() and shape.isClosed())
                self.assertEqual(visual[name].style,style)
                self.assertAlmostEqual(visual[name].shape.common(shape).Volume,shape.Volume,places=4)
            self.assertAlmostEqual(raw["bed"].CenterOfMass.z,closed["bed"].CenterOfMass.z)
            self.assertAlmostEqual(raw["clamp_beam"].CenterOfMass.z-closed["clamp_beam"].CenterOfMass.z,pose.clamp_lift_mm)
            s=session(native=True)
            g=Geometry(s,s.controller.operation_steps,0,p,layout)
            cached=dict(g.at(pose)[1])
            for name,shape in raw.items():
                self.assertAlmostEqual(cached[name].Volume,shape.Volume,places=4)
                for field in ("XMin","XMax","YMin","YMax","ZMin","ZMax"):
                    self.assertAlmostEqual(getattr(cached[name].BoundBox,field),getattr(shape.BoundBox,field),places=6)

    def test_imported_tool_geometry_unchanged(self):
        try:import FreeCAD as App,Part
        except ImportError:self.skipTest("Native FreeCAD unavailable")
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from freecad.bendseq.folding_brake.tool_library import import_fcstd
        with TemporaryDirectory() as folder:
            filename=Path(folder)/"finger.FCStd"
            doc=App.newDocument("SectionToolFixture")
            try:
                obj=doc.addObject("Part::Feature","Tool")
                obj.Shape=Part.makeBox(100.,40.,55.,App.Vector(0,-40,0))
                volume=obj.Shape.Volume
                doc.recompute();doc.saveAs(str(filename))
            finally:App.closeDocument(doc.Name)
            tool=import_fcstd(filename,"Exact",finger_top_setback_mm=25.)
            p=xws070.section_profile()
            layout=next(candidates(p,100.,tool=tool))
            right=dict(machine_shapes(p,layout,1.5,Pose("CLAMP",0.,0.,0.)))
            self.assertAlmostEqual(right["finger:1"].Volume,volume,places=5)
            self.assertAlmostEqual(right["clamp_beam"].BoundBox.ZMin,56.5)
            self.assertAlmostEqual(right["bed"].BoundBox.YLength,25.)
