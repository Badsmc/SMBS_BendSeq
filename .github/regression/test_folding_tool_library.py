"""Independent manual finger library and exact native asset placement."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.folding_brake.profile import FoldingProfile,FingerStock
from freecad.bendseq.folding_brake.tool_library import (
    FingerTool,ToolLibrary,create_tool,import_fcstd,tool_shape)


def native():
    try:
        import FreeCAD,Part
        return FreeCAD,Part
    except ImportError:
        return None


class FingerLibraryTest(TestCase):
    def test_roundtrip_inventory_and_independent_persistence(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            cnc=root/"toollibrary"
            cnc.mkdir()
            marker=cnc/"unchanged.json"
            marker.write_bytes(b"untouched")
            with patch("freecad.bendseq.paths.user_data",return_value=root):
                lib=ToolLibrary()
                self.assertEqual(lib.read(),{})
                first=create_tool("Narrow fingers",(FingerStock(35,2),FingerStock(50,1)))
                second=create_tool("Tall fingers",(FingerStock(25,4),),finger_height_mm=80.)
                lib.save(first)
                lib.save(second)
                self.assertEqual(ToolLibrary().read(),{first.id:first,second.id:second})
                self.assertEqual(hash(FingerTool.from_record(first.record())),hash(first))
                self.assertEqual(first.profile(FoldingProfile()).stock,first.stock)
                self.assertEqual(second.profile(FoldingProfile()).finger_height_mm,80.)
                self.assertEqual(first.profile(FoldingProfile()).width_mm,FoldingProfile().width_mm)
                self.assertEqual(first.profile(replace(FoldingProfile(),width_mm=40.,
                                      stock=(FingerStock(35,1),))).stock,(FingerStock(35,2),))
                with self.assertRaises(ValueError):
                    first.profile(replace(FoldingProfile(),width_mm=20.,stock=(FingerStock(10,1),)))
                with self.assertRaises(ValueError):
                    lib.save(first)
                with self.assertRaises(ValueError):
                    lib.save(replace(first,id=second.id),overwrite=True)
                revised=replace(first,stock=(FingerStock(35,3),))
                lib.save(revised,overwrite=True)
                self.assertEqual(ToolLibrary().read()[first.id],revised)
                self.assertEqual(ToolLibrary().read()[second.id],second)
                lib.delete(first.id)
                self.assertEqual(ToolLibrary().read(),{second.id:second})
                self.assertEqual(marker.read_bytes(),b"untouched")

    def test_bad_records_are_rejected(self):
        tool=create_tool("Tool",(FingerStock(50,2),))
        for change in (dict(kind="CNC"),dict(version=True),dict(id="../test"),
                       dict(nose_radius_mm=float("nan")),dict(stock=[dict(length_mm=0,count=1)]),
                       dict(finger_top_setback_mm=10000),dict(geometry_estimated=False),
                       dict(brep="not a BRep")):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    FingerTool.from_record(dict(tool.record(),**change))

    def test_exact_native_fcstd_import_and_shapes(self):
        modules=native()
        if modules is None:self.skipTest("Native FreeCAD required")
        app,part=modules
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=root/"finger.FCStd"
            doc=app.newDocument("BendSeqFingerLibraryRegression")
            try:
                # A non-prismatic notch: imported shape must keep full 3D
                # details and must never be stretched into another length.
                shape=part.makeBox(100.,40.,55.,app.Vector(10.,-50.,22.))
                cut=part.makeBox(10.,12.,18.,app.Vector(21.,-22.,22.))
                shape=shape.cut(cut)
                feature=doc.addObject("Part::Feature","Finger")
                feature.Shape=shape
                doc.recompute()
                doc.saveAs(str(path))
                active=app.ActiveDocument.Name
                source_volume=shape.Volume
                tool=import_fcstd(path,"CAD finger",2,nose_radius_mm=.5)
                self.assertEqual(app.ActiveDocument.Name,active)
                self.assertEqual(tool.stock,(FingerStock(100.,2),))
                self.assertEqual(tool.finger_height_mm,55.)
                self.assertEqual(tool.finger_depth_mm,40.)
                self.assertTrue(tool.geometry_estimated)
                restored=FingerTool.from_record(tool.record())
                lib=ToolLibrary(root/"manual"/"tools.json")
                lib.save(restored)
                restored=lib.read()[tool.id]
                first=tool_shape(restored,-100.,0.,1.5)
                second=tool_shape(restored,20.,120.,20.)
                self.assertAlmostEqual(first.Volume,source_volume)
                self.assertAlmostEqual(second.Volume,source_volume)
                self.assertAlmostEqual(first.BoundBox.XMin,-100.)
                self.assertAlmostEqual(second.BoundBox.XMax,120.)
                self.assertAlmostEqual(first.BoundBox.YMax,0.)
                self.assertAlmostEqual(first.BoundBox.ZMin,1.5)
                self.assertAlmostEqual(second.BoundBox.ZMin,20.)
                with self.assertRaises(ValueError):
                    tool_shape(restored,0.,50.,0.)
                with self.assertRaises(ValueError):
                    lib.save(replace(restored,stock=(FingerStock(80.,1),)),overwrite=True)
                generated=create_tool("Parametric",(FingerStock(50.,2),))
                self.assertGreater(tool_shape(generated,-25.,25.,1.5).Volume,0)
                with self.assertRaises(ValueError):
                    tool_shape(generated,-15.,15.,0.)
            finally:
                app.closeDocument(doc.Name)

    def test_native_body_import_rejects_an_independent_shape(self):
        modules=native()
        if modules is None:self.skipTest("Native FreeCAD required")
        app,part=modules
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"body.FCStd"
            doc=app.newDocument("BendSeqFingerBodyRegression")
            try:
                body=doc.addObject("PartDesign::Body","Body")
                feature=body.newObject("PartDesign::Feature","Pad")
                feature.Shape=part.makeBox(50.,40.,55.)
                doc.recompute()
                doc.saveAs(str(path))
                self.assertAlmostEqual(import_fcstd(path,"One body").stock[0].length_mm,50.)
                other=doc.addObject("Part::Feature","Independent")
                other.Shape=part.makeBox(30.,25.,20.)
                doc.recompute()
                doc.save()
                with self.assertRaises(ValueError):
                    import_fcstd(path,"Ambiguous tool")
            finally:
                app.closeDocument(doc.Name)
