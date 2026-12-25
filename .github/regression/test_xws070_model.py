"""XWS070 reference model preserves published facts and simulation boundaries."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from math import isclose

from freecad.bendseq.folding_brake.models import xws070
from freecad.bendseq.folding_brake.profile import FoldingProfile
from freecad.bendseq.folding_brake.kinematics import Pose
from freecad.bendseq.folding_brake.segments import validate_layout,candidates
from freecad.bendseq.folding_brake.validation import limits
from freecad.bendseq.ui.localization import tr,_SUPPORTED


class XWS070(TestCase):
    def test_published_dimensions_and_illustrative_stock(self):
        p=xws070.profile()
        self.assertEqual((p.width_mm,p.clamp_opening_mm,p.max_angle_deg,p.max_thickness_mm,p.capacity_material),
                         (1020.,46.,135.,2.5,"S235JR"))
        self.assertTrue(p.geometry_estimated)
        self.assertEqual(sum(r.count for r in p.stock),11)
        layout=xws070.full_layout(p)
        self.assertEqual(layout.span,(-510.,510.))
        self.assertEqual(validate_layout(p,layout,1020.),layout)
        self.assertEqual(FoldingProfile.from_record(p.record()),p)
        with self.assertRaises(ValueError):replace(p,geometry_estimated=False)
        old=FoldingProfile().record()
        old["geometry"].pop("visual_model");old["geometry"].pop("geometry_estimated")
        self.assertEqual(FoldingProfile.from_record(old),FoldingProfile())
        for lang in _SUPPORTED:
            label=tr("folding_xws070_reference",language=lang)
            self.assertNotEqual(label,"folding_xws070_reference")
            self.assertNotRegex(label.lower(),r"steeltec|xws070|xvs070")
            self.assertNotEqual(tr("folding_finding_reference_geometry",language=lang),"folding_finding_reference_geometry")

    def test_legacy_label_renames_without_changing_machine(self):
        from test_folding_brake import session
        from freecad.bendseq.folding_brake.program import generate,bound
        p=xws070.profile();s=session()
        name="Steeltec XWS070 — reference"
        self.assertEqual(xws070.neutral_reference_name(name,p),xws070.REFERENCE_NAME)
        self.assertEqual(xws070.neutral_reference_name("My measured shop profile",p),"My measured shop profile")
        program=generate(s,name,p,{},"S235JR")
        self.assertEqual(program.machine,xws070.REFERENCE_NAME)
        legacy=replace(program,machine=name)
        restored,layouts=bound(s,legacy)
        self.assertEqual(restored,p)
        self.assertEqual(layouts,{})
        self.assertTrue(restored.geometry_estimated)

    def test_reference_cannot_be_reported_as_verified(self):
        from test_folding_brake import session
        s=session()
        p=xws070.profile();layout=next(candidates(p,100))
        fs=limits(s,s.controller.operation_steps,0,p,layout,"S235JR")
        self.assertIn("REFERENCE_GEOMETRY",{f.code for f in fs})

    def test_native_components_motion_and_document(self):
        try:import FreeCAD as App,Part
        except ImportError:self.skipTest("Native FreeCAD unavailable")
        p=xws070.profile()
        layout=xws070.full_layout(p)
        home={o.name:o for o in xws070.parts(p,layout,1.5,Pose("CLAMP",0.,0.,0.))}
        opened={o.name:o for o in xws070.parts(p,layout,1.5,Pose("CLAMP",0.,0.,46.))}
        bent={o.name:o for o in xws070.parts(p,layout,1.5,Pose("FOLD",90.,90.,0.))}
        self.assertEqual(home.keys(),opened.keys())
        self.assertEqual(home.keys(),bent.keys())
        self.assertGreaterEqual(len(home),90)
        self.assertEqual(sum(name.startswith("Finger") and "Bolt" not in name for name in home),11)
        for collection in (home,opened,bent):
            for entry in collection.values():
                self.assertTrue(entry.shape.isValid(),entry.name)
                self.assertEqual(len(entry.shape.Solids),1,entry.name)
                self.assertTrue(entry.shape.isClosed())
        self.assertAlmostEqual(opened["ClampingBeam"].shape.BoundBox.ZMin-home["ClampingBeam"].shape.BoundBox.ZMin,46.)
        self.assertAlmostEqual(opened["BedBeam"].shape.BoundBox.ZMin,home["BedBeam"].shape.BoundBox.ZMin)
        old=home["FoldingBeam"].shape.CenterOfMass
        moved=bent["FoldingBeam"].shape.CenterOfMass
        self.assertAlmostEqual(moved.y,-(old.z-p.pivot_z_mm)+p.pivot_y_mm,places=6)
        self.assertAlmostEqual(moved.z,old.y-p.pivot_y_mm+p.pivot_z_mm,places=6)
        self.assertNotAlmostEqual(bent["LeftHandle_01"].shape.CenterOfMass.z,home["LeftHandle_01"].shape.CenterOfMass.z)
        self.assertNotAlmostEqual(opened["FootTread"].shape.CenterOfMass.z,home["FootTread"].shape.CenterOfMass.z)
        with TemporaryDirectory() as folder:
            filename=Path(folder)/"model.FCStd"
            doc=xws070.make_document(filename)
            App.closeDocument(doc.Name)
            doc=App.openDocument(str(filename))
            try:
                self.assertEqual(doc.ReferenceData.WorkingWidth.Value,1020.)
                self.assertEqual(doc.ReferenceData.Model,xws070.REFERENCE_NAME)
                self.assertEqual(doc.ReferenceData.ClampLift.Value,46.)
                self.assertIn("Illustrative",doc.ReferenceData.Caution)
                self.assertEqual(sum(o.TypeId=="Part::Feature" for o in doc.Objects),len(home))
                self.assertTrue(all(o.Shape.isValid() for o in doc.Objects if o.TypeId=="Part::Feature"))
                self.assertGreater(len(doc.XWS_folding.Group),8)
            finally:App.closeDocument(doc.Name)

    def test_native_preview_reuses_only_display_mesh(self):
        try:import FreeCAD as App,Part
        except ImportError:self.skipTest("Native FreeCAD unavailable")
        from test_folding_brake import session
        from freecad.bendseq.folding_brake.geometry import Geometry
        from freecad.bendseq.folding_brake.preview import rows_for_geometry
        s=session(native=True);p=xws070.profile();layout=next(candidates(p,100))
        geometry=Geometry(s,s.controller.operation_steps,0,p,layout)
        before=Pose("CLAMP",0.,0.,0.)
        folded=Pose("FOLD",90.,90.,0.)
        sheet,machine=geometry.at(before)
        self.assertNotIn("FootTread",tuple(k for k,_ in machine))
        a=rows_for_geometry(geometry,before);cache=geometry.visual_mesh_cache
        b=rows_for_geometry(geometry,folded)
        self.assertIs(cache,geometry.visual_mesh_cache)
        self.assertGreater(len(a),1000)
        self.assertNotEqual(a,b)
        self.assertTrue(all(o[1].isValid() for o in geometry.at(folded)[1]))
