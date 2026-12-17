from types import SimpleNamespace as NS
import unittest
from freecad.bendseq.ui.pdf_export_options import (
    PdfOptions, face_layer, visible_faces, collision_box_faces, current_collision_hits,
)

class PdfOptionsTest(unittest.TestCase):
    def test_visibility_and_alpha(self):
        opt=PdfOptions()
        opt.visible["punch"]=False
        opt.transparency["die"]=100
        opt.transparency["part"]=50
        faces=[NS(kind=k) for k in ("punch_side","die_cap","panel_top","clamps","frame","collision")]
        self.assertEqual([face_layer(f) for f in visible_faces(faces,opt)],["part","clamps","frame"])
        self.assertEqual(opt.alpha("part"),128)
        self.assertTrue(PdfOptions().shows("punch"))
    def test_validation(self):
        for count in (0,11,True):
            with self.assertRaises(ValueError):
                PdfOptions(positions_per_page=count)
        with self.assertRaises(ValueError):
            PdfOptions(transparency={})
    def test_collision_box_machine_coordinates(self):
        faces=collision_box_faces(dict(xmin=10,xmax=20,ymin=30,ymax=40,zmin=50,zmax=60))
        self.assertEqual(len(faces),6)
        points={p for face in faces for p in face.vertices}
        self.assertEqual(points,{(-y,x,z) for x in (10,20) for y in (30,40) for z in (50,60)})
        self.assertFalse(collision_box_faces({}))
    def test_no_stale_mesh_findings(self):
        ws=NS(session=object(),_mesh_collision_identity="old",_mesh_preview_identity=lambda:"new",_mesh_collision_hits=({"operation":"B01"},))
        self.assertEqual(current_collision_hits(ws),())
        ws._mesh_collision_identity="new"
        self.assertEqual(len(current_collision_hits(ws)),1)

    def test_working_area_does_not_fit_entire_machine_by_default(self):
        from freecad.bendseq.ui.bend_instructions_pdf import _scene_extent,_extent
        from freecad.bendseq.core.kinematics2d.preview_mesh_3d import PreviewFace3D
        sheet=PreviewFace3D(((0,0,0),(1,0,0),(0,1,0)),"panel_top","p")
        frame=PreviewFace3D(((0,0,0),(0,1000,0),(0,0,1000)),"frame","f")
        clamp=PreviewFace3D(((0,-1000,0),(0,1000,0),(0,0,20)),"clamps","c")
        axis=((0,-1,0),(0,1,0))
        self.assertEqual(_scene_extent(((sheet,frame,clamp),),((sheet,),),axis,PdfOptions()),_extent((sheet,),axis))
        self.assertEqual(_scene_extent(((sheet,frame,clamp),),((sheet,),),axis,PdfOptions(fit_machine=True)),_extent((sheet,frame,clamp),axis))


class PdfSectionsTest(unittest.TestCase):
    def test_independent_sections(self):
        from freecad.bendseq.ui.pdf_export_options import SECTIONS
        opts = PdfOptions()
        for key in SECTIONS:
            opts.content[key] = False
        self.assertFalse(opts.has_content())
        for key in SECTIONS:
            opts.content[key] = True
            self.assertTrue(opts.has_content(), key)
            opts.content[key] = False
        opts.visible["collision"] = True
        self.assertTrue(opts.has_content())

    def test_saved_settings(self):
        from dataclasses import asdict
        opts = PdfOptions(landscape=True, positions_per_page=3)
        opts.content.update(reference=True, cards=False)
        self.assertEqual(PdfOptions.from_saved(asdict(opts)), opts)
        old = asdict(opts)
        del old["content"]["cards"], old["content"]["reference"]
        old["content"]["schedule"] = True
        migrated = PdfOptions.from_saved(old)
        self.assertTrue(migrated.includes("cards"))
        for key in ("flat_pattern", "reference"):
            self.assertFalse(migrated.includes(key))
        self.assertEqual(migrated.positions_per_page, 3)
        self.assertTrue(migrated.landscape)

    def test_distinct_folded_edge_setting_defaults_on_and_preserves_choice(self):
        from dataclasses import asdict
        opts = PdfOptions(landscape=True, positions_per_page=3)
        self.assertTrue(opts.includes("folded_edge_length"))
        old = asdict(opts)
        del old["content"]["folded_edge_length"]
        old["content"].update(calculated_flange=False, gauge_text=False)
        migrated = PdfOptions.from_saved(old)
        self.assertTrue(migrated.includes("folded_edge_length"))
        self.assertNotIn("calculated_flange", migrated.content)
        self.assertTrue(migrated.includes("gauge_text"))
        self.assertTrue(migrated.landscape)
        self.assertEqual(migrated.positions_per_page, 3)
        migrated.content["folded_edge_length"] = False
        self.assertFalse(PdfOptions.from_saved(asdict(migrated)).includes("folded_edge_length"))

    def test_removed_table_preset(self):
        from dataclasses import asdict
        from freecad.bendseq.ui.pdf_export_options import SECTIONS
        self.assertNotIn("schedule", SECTIONS)
        old = asdict(PdfOptions(landscape=True))
        old["content"].update(dict.fromkeys(SECTIONS, False), schedule=True)
        migrated = PdfOptions.from_saved(old)
        self.assertNotIn("schedule", migrated.content)
        self.assertTrue(migrated.includes("reference"))
        self.assertTrue(migrated.landscape)
        old["content"]["cards"] = True
        self.assertFalse(PdfOptions.from_saved(old).includes("reference"))

    def test_removed_tooling_page_is_not_restored(self):
        from dataclasses import asdict
        from freecad.bendseq.ui.pdf_export_options import SECTIONS
        self.assertNotIn("overview", SECTIONS)
        old = asdict(PdfOptions())
        old["content"].update(dict.fromkeys(SECTIONS, False), overview=True)
        new = PdfOptions.from_saved(old)
        self.assertNotIn("overview", new.content)
        self.assertTrue(new.includes("reference"))
