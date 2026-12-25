"""Selected manual punch geometry is shared by the exact screen and preview."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from freecad.bendseq.folding_brake import validation as v
from freecad.bendseq.folding_brake.geometry import Geometry
from freecad.bendseq.folding_brake.models import xws070
from freecad.bendseq.folding_brake.profile import FoldingProfile,FingerStock
from freecad.bendseq.folding_brake.segments import candidates
from freecad.bendseq.folding_brake.kinematics import Pose
from freecad.bendseq.folding_brake.tool_library import create_tool,import_fcstd
from freecad.bendseq.folding_brake.diagnostics import layout_data
from test_folding_brake import session


class FoldingToolGeometry(TestCase):
    def test_radius_and_estimated_mounting_limits(self):
        s=session();p=FoldingProfile()
        custom=create_tool("Radius limited",(FingerStock(100,1),),nose_radius_mm=5.)
        layout=next(candidates(p,100.,tool=custom))
        findings=v.limits(s,s.controller.operation_steps,0,p,layout,"Mild steel")
        self.assertIn("RADIUS_LIMIT",{item.code for item in findings})
        self.assertIn("REFERENCE_GEOMETRY",{item.code for item in findings})
        self.assertEqual(v.screen(s,s.controller.operation_steps,0,p,layout,"Mild steel").status,
                         "BLOCKED")

    def test_auto_independent_stock_and_distinct_proofs(self):
        s=session();p=FoldingProfile()
        a=create_tool("A",(FingerStock(100.,1),))
        b=create_tool("B",(FingerStock(100.,1),))
        calls=[]
        def oracle(session,steps,index,profile,layout,material,**kwargs):
            calls.append((layout.tool,layout.opposite,kwargs["rejection_proofs"]))
            if layout.tool==b:
                return v.Report("UNVERIFIED",(v.Finding("REFERENCE_GEOMETRY"),),5)
            if layout.tool is None:
                return v.Report("BLOCKED",(v.Finding("FLANGE_LIMIT"),))
            return v.Report("COLLISION",(v.Finding("COLLISION"),),2)
        with patch.object(v,"screen",side_effect=oracle):
            layout,result=v.auto_layout(s,s.controller.operation_steps,0,p,"Mild steel",
                                        seconds=10.,tools=(b,a))
        self.assertEqual(layout.tool,b)
        self.assertEqual(result.status,"UNVERIFIED")
        self.assertTrue(any(tool==a for tool,_,_ in calls))
        self.assertTrue(all(tool is not None for tool,_,_ in calls))
        self.assertEqual([(t.name,side) for t,side,_ in calls],[("A",False),("B",False)])
        proof_by_identity={}
        for tool,side,proofs in calls:
            old=proof_by_identity.setdefault((tool,side),proofs)
            self.assertIs(old,proofs)
        self.assertEqual(len(set(map(id,proof_by_identity.values()))),len(proof_by_identity))

    def test_auto_does_not_substitute_machine_profile_stock(self):
        s=session();p=FoldingProfile()
        impossible=create_tool("Only short segment",(FingerStock(20.,1),))
        with patch.object(v,"screen") as oracle:
            layout,result=v.auto_layout(s,s.controller.operation_steps,0,p,"Mild steel",
                                        seconds=10.,tools=(impossible,))
        self.assertIsNone(layout);self.assertEqual(result.status,"BLOCKED")
        oracle.assert_not_called()

    def test_auto_after_timed_out_candidate(self):
        s=session();p=FoldingProfile()
        a=create_tool("A slow",(FingerStock(100.,1),))
        b=create_tool("B useful",(FingerStock(100.,1),))
        def oracle(session,steps,index,profile,layout,material,**kwargs):
            if layout.tool==a:return v.Report("TIME_LIMIT",samples=1)
            return v.Report("UNVERIFIED",(v.Finding("REFERENCE_GEOMETRY"),),5)
        with patch.object(v,"screen",side_effect=oracle):
            layout,result=v.auto_layout(s,s.controller.operation_steps,0,p,"Mild steel",
                                        seconds=10.,tools=(a,b))
        self.assertEqual(layout.tool,b);self.assertEqual(result.status,"UNVERIFIED")

    def test_timing_and_cancel_are_not_clear(self):
        s=session();p=FoldingProfile()
        custom=create_tool("Stock",(FingerStock(100,1),))
        layout,result=v.auto_layout(s,s.controller.operation_steps,0,p,"Mild steel",
                                    tools=(custom,),seconds=0.)
        self.assertIsNone(layout);self.assertEqual(result.status,"TIME_LIMIT")
        layout,result=v.auto_layout(s,s.controller.operation_steps,0,p,"Mild steel",
                                    tools=(custom,),cancelled=lambda:True)
        self.assertIsNone(layout);self.assertEqual(result.status,"CANCELLED")

    def test_native_custom_finger_exact_preview_and_collision(self):
        try:import FreeCAD as App,Part
        except ImportError:self.skipTest("Native FreeCAD unavailable")
        s=session(native=True);p=FoldingProfile()
        first=create_tool("First",(FingerStock(100.,1),))
        second=create_tool("Second",(FingerStock(100.,1),),finger_height_mm=80.)
        la=next(candidates(p,100.,tool=first));lb=next(candidates(p,100.,tool=second))
        pose=Pose("CLAMP",0.,0.,0.)
        g1=Geometry(s,s.controller.operation_steps,0,p,la)
        g2=Geometry(s,s.controller.operation_steps,0,p,lb)
        a=dict(g1.at(pose)[1]);b=dict(g2.at(pose)[1])
        self.assertAlmostEqual(a["finger:1"].BoundBox.ZLength,65.)
        self.assertAlmostEqual(b["finger:1"].BoundBox.ZLength,80.)
        self.assertAlmostEqual(a["clamp_beam"].BoundBox.ZMin,66.5)
        self.assertAlmostEqual(b["clamp_beam"].BoundBox.ZMin,81.5)
        # Exact shape is reused through the clamp movement, not stretched.
        opened=dict(g2.at(Pose("CLAMP",0.,0.,12.))[1])
        self.assertAlmostEqual(opened["finger:1"].Volume,b["finger:1"].Volume)
        self.assertAlmostEqual(opened["finger:1"].BoundBox.ZMin-b["finger:1"].BoundBox.ZMin,12.)
        report=v.screen(s,s.controller.operation_steps,0,p,la,"Mild steel",step_deg=10.,seconds=30.)
        self.assertEqual(report.status,"UNVERIFIED",repr(report))
        self.assertGreater(report.samples,0)
        self.assertEqual({f.code for f in report.findings},{"REFERENCE_GEOMETRY"})
        selected,result=v.auto_layout(s,s.controller.operation_steps,0,p,"Mild steel",
                                      tools=(first,),step_deg=10.,seconds=30.)
        self.assertEqual(result.status,"UNVERIFIED",repr(result))
        self.assertEqual(selected.tool,first)
        self.assertEqual({f.code for f in result.findings},{"REFERENCE_GEOMETRY"})
        # The imported model has a deliberately asymmetric notch: both native
        # exact collision model and decorative reference preview must retain it.
        with TemporaryDirectory() as folder:
            filename=Path(folder)/"finger.FCStd"
            doc=App.newDocument("CustomFingerFixture")
            try:
                obj=doc.addObject("Part::Feature","Tool")
                obj.Shape=Part.makeBox(100.,45.,65.,App.Vector(0.,-45.,0.)).cut(
                    Part.makeBox(30.,15.,20.,App.Vector(0.,-15.,45.)))
                self.assertEqual(len(obj.Shape.Solids),1)
                volume=obj.Shape.Volume
                doc.recompute();doc.saveAs(str(filename))
            finally:App.closeDocument(doc.Name)
            imported=import_fcstd(filename,"Imported Notch",finger_top_setback_mm=25.)
            lp=next(candidates(p,100.,tool=imported))
            shape=dict(Geometry(s,s.controller.operation_steps,0,p,lp).at(pose)[1])["finger:1"]
            self.assertAlmostEqual(shape.Volume,volume,places=5)
            ref=xws070.profile()
            decorative=next(part.shape for part in xws070.parts(ref,lp,1.5,pose) if part.name=="Finger01")
            self.assertAlmostEqual(decorative.Volume,volume,places=5)
            self.assertAlmostEqual(decorative.common(shape).Volume,volume,places=5)
            fields=layout_data(lp)
            self.assertTrue(fields["tool"]["imported"])
            self.assertNotIn("brep",fields["tool"])
            self.assertEqual(fields["tool"]["id"],imported.id)
