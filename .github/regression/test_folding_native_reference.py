"""Bundled native CAD is the single source of reference folding geometry."""
from dataclasses import replace
from unittest import TestCase
from freecad.bendseq.folding_brake.models import reference as r
from freecad.bendseq.folding_brake.profile import FoldingProfile,FingerStock
from freecad.bendseq.folding_brake.kinematics import Pose
from freecad.bendseq.folding_brake.segments import candidates,validate_layout
from freecad.bendseq.folding_brake.tool_library import create_tool,FingerTool,tool_shape
from freecad.bendseq.folding_brake.geometry import Geometry
from freecad.bendseq.folding_brake.program import generate,bound
from freecad.bendseq.folding_brake.workspace import FoldingWorkspace,reference_profile
from freecad.bendseq.bcode import dumps,loads
from test_folding_brake import session

class NativeReference(TestCase):
    def test_inventory_and_portable_profile(self):
        p=r.profile()
        self.assertEqual(p,reference_profile())
        self.assertEqual((p.width_mm,p.clamp_opening_mm,p.max_angle_deg),(1020.,47.,135.))
        self.assertEqual(tuple(s.length_mm for s in p.stock),r.STOCK)
        self.assertEqual(sum(r.STOCK),1020.)
        layout=r.full_layout(p)
        self.assertEqual(validate_layout(p,layout,1020.),layout)
        self.assertEqual(FoldingProfile.from_record(p.record()),p)
        with self.assertRaises(ValueError):FoldingProfile.from_record(replace(p,width_mm=1200.).record())
        with self.assertRaises(ValueError):replace(p,geometry_estimated=False)
        s=session()
        tool=create_tool("Native template",(FingerStock(100,1),),section="reference")
        self.assertEqual(FingerTool.from_record(tool.record()),tool)
        layout=next(candidates(p,100.,tool=tool))
        self.assertEqual(bound(s,loads(dumps(generate(s,r.REFERENCE_NAME,p,{"B01":layout})))),
                         (p,{"B01":layout}))

    def test_legacy_snapshot_only_retains_selection(self):
        from types import SimpleNamespace
        p=replace(r.profile(),visual_model="xws070")
        s=session()
        layout=next(candidates(p,100.))
        program=generate(s,r.REFERENCE_NAME,p,{"B01":layout})
        fake=SimpleNamespace(session=s,reports={},rejected={})
        from unittest.mock import patch
        with patch("freecad.bendseq.folding_brake.workspace.enabled",return_value=False):
            FoldingWorkspace.restore(fake,program)
        self.assertEqual(fake.profile,r.profile())
        self.assertEqual(fake.layouts,{})
        self.assertEqual(fake.pending,{"B01":None})
        self.assertTrue(fake.migrated_profile)

    def test_native_shapes_match_asset_and_rigid_poses(self):
        try:import FreeCAD as App,Part
        except ImportError:self.skipTest("Native OCC unavailable")
        p=r.profile();layout=r.full_layout(p)
        neutral=Pose("CLAMP",0.,0.,0.)
        machine=dict(r.machine_shapes(p,layout,0.,neutral))
        for key,name in (("bed","BedProfile"),("clamp_beam","ClampProfile"),("frame_left","LeftSideHousing")):
            a,b=machine[key],r._asset()[name]
            self.assertAlmostEqual(a.common(b).Volume,b.Volume,places=4)
        for i in range(1,12):
            a,b=machine[f"finger:{i}"],r._asset()[f"Finger{i:02d}"]
            self.assertAlmostEqual(a.common(b).Volume,b.Volume,places=4)
        self.assertAlmostEqual(machine["folding_leaf"].Volume,
            r._asset()["FoldingBlade"].Volume+r._asset()["FoldingApron"].Volume,places=4)
        self.assertTrue(all(shape.isValid() for shape in machine.values()))
        tool=create_tool("Custom size",(FingerStock(123.,1),),section="reference")
        shape=tool_shape(tool,-61.5,61.5,0.)
        self.assertAlmostEqual(shape.Volume/123.,machine["finger:1"].Volume/25.,places=6)
        self.assertEqual(shape.BoundBox.XLength,123.)
        self.assertAlmostEqual(shape.common(machine["clamp_beam"]).Volume,0.,places=4)
        self.assertLess(shape.distToShape(machine["clamp_beam"])[0],1e-6)
        s=session(135.,native=True);layout=next(candidates(p,100))
        g=Geometry(s,s.controller.operation_steps,0,p,layout)
        for pose in (neutral,Pose("CLAMP",0,0,47),Pose("FOLD",45,45,0),Pose("FOLD",90,90,0),Pose("FOLD",135,135,0)):
            exact=dict(r.machine_shapes(p,layout,g.thickness,pose))
            _,cached=g.at(pose)
            for name,shape in cached:
                self.assertAlmostEqual(shape.Volume,exact[name].Volume,places=4)
                for k in ("XMin","XMax","YMin","YMax","ZMin","ZMax"):
                    self.assertAlmostEqual(getattr(shape.BoundBox,k),getattr(exact[name].BoundBox,k),places=6)
            parts={part.name:part for part in r.parts(p,layout,g.thickness,pose)}
            self.assertAlmostEqual(parts["FoldingBeam"].shape.common(exact["folding_leaf"]).Volume,
                                   exact["folding_leaf"].Volume,places=4)

    def test_native_clearance_and_mounting(self):
        try:import FreeCAD,Part
        except ImportError:self.skipTest("Native OCC unavailable")
        from freecad.bendseq.folding_brake.validation import screen
        p=r.profile()
        for angle in (30.,45.,90.,-90.):
            s=session(angle,native=True)
            tool=create_tool("Native template",(FingerStock(100,1),),section="reference")
            layout=next(candidates(p,100.,tool=tool))
            result=screen(s,s.controller.operation_steps,0,p,layout,seconds=30.,step_deg=10.)
            self.assertEqual(result.status,"UNVERIFIED",repr(result))
            self.assertEqual({f.code for f in result.findings},{"REFERENCE_GEOMETRY"})
        s=session(native=True)
        wrong=create_tool("Old narrow tool",(FingerStock(100,1),))
        layout=next(candidates(p,100.,tool=wrong))
        result=screen(s,s.controller.operation_steps,0,p,layout,seconds=30.,step_deg=10.)
        self.assertEqual(result.status,"BLOCKED",repr(result))
        self.assertIn("MOUNTING_LIMIT",{f.code for f in result.findings})

    def test_native_pdf_and_preview(self):
        try:
            import FreeCAD,Part
            from freecad.bendseq.commands.workspace_runtime import _qt
            core,gui,qt=_qt()
        except ImportError:self.skipTest("Native OCC/Qt unavailable")
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from freecad.bendseq.folding_brake.report import export
        from freecad.bendseq.folding_brake.preview import rows_for_geometry
        from freecad.bendseq.folding_brake.validation import Report
        from freecad.bendseq.ui.pdf_export_options import PdfOptions
        s=session(native=True);p=r.profile();layout=next(candidates(p,100.))
        g=Geometry(s,s.controller.operation_steps,0,p,layout)
        rows=rows_for_geometry(g,Pose("CLAMP",0,0,0))
        cache=g.visual_mesh_cache
        self.assertGreater(len(rows),100)
        self.assertNotEqual(rows,rows_for_geometry(g,Pose("FOLD",90,90,0)))
        self.assertIs(cache,g.visual_mesh_cache)
        with TemporaryDirectory() as directory:
            target=Path(directory)/"native-reference.pdf"
            export(target,s,s.controller.operation_steps,p,r.REFERENCE_NAME,{"B01":layout},
                   {"B01":Report("UNVERIFIED")},PdfOptions(),core,gui)
            self.assertTrue(target.read_bytes().startswith(b"%PDF-"))
            self.assertGreater(target.stat().st_size,5000)
