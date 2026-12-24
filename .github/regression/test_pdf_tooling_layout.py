"""Axial setup diagrams use assigned tooling, not rejected trial geometry."""
from dataclasses import asdict,replace
from types import SimpleNamespace as NS
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from freecad.bendseq.bcode import Piece,Station
from freecad.bendseq.core.kinematics2d.tooling_assembly import ToolAssembly
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.ui.pdf_tooling_layout import collect_layout,layout_text,layout_notes,layout_image
from freecad.bendseq.ui.pdf_export_options import PdfOptions


class PdfToolingLayout(TestCase):
    def profile(self,id,length=100,reverse=False):
        return NS(tool_id=id,name=id,length_mm=length,punch_reversed=reverse)

    def test_explicit_station_includes_inactive_tools_and_own_clamps(self):
        pieces=(Piece("punch","P1",250,100,True,"left",15),
                Piece("punch","P1",350,100,True,"right",20),
                Piece("die","D1",300,400),
                Piece("punch","P2",-300,100),
                Piece("die","D2",-300,200))
        station=Station("S1",300,(-300,300),pieces)
        asm=ToolAssembly(200,((200,300),(300,400)),((100,500),),
                         ((-375,-225),(225,375)))
        setup=ToolingSetup2D(punch=self.profile("P1",reverse=True),die=self.profile("D1",400),
                             station_layout=NS(layout=station),tool_assembly=asm,station_xm_mm=300)
        result=collect_layout(setup,200,((-75,75),),1000)
        self.assertEqual(result.clamps,asm.clamp_spans_xm)
        self.assertEqual(result.bend_span,(200,400))
        self.assertEqual([(p.tool,p.start,p.end,p.active) for p in result.segments],
                         [("P2",-350,-250,False),("P1",200,300,True),("P1",300,400,True),
                          ("D2",-400,-200,False),("D1",100,500,True)])
        self.assertEqual([(p.cut_side,p.cut_mm,p.reverse) for p in result.segments[1:3]],
                         [("left",15,True),("right",20,True)])
        self.assertFalse(result.virtual or result.nominal)
        self.assertIn("X₀ = +300",layout_text(result)[0])
        self.assertNotIn("P2",layout_text(result)[1])
        self.assertIn("100 @ +350",layout_text(result)[1])
        self.assertIn("150 mm @ +300, -300",layout_text(result)[-1])

    def test_legacy_and_virtual_spans_not_confused(self):
        punch,die=self.profile("P"),self.profile("D",835)
        setup=ToolingSetup2D(punch=punch,die=die,station_xm_mm=-50,
                             punch_section_offsets_xm=(-150,-50),die_section_offsets_xm=(0,))
        layout=collect_layout(setup,200)
        self.assertTrue(layout.nominal)
        self.assertEqual([(p.start,p.end) for p in layout.segments],[(-200,-100),(-100,0),(-417.5,417.5)])
        virtual=ToolingSetup2D(punch=punch,die=die,station_xm_mm=-50,
                              match_active_bend_length=True,length_override_mm=205,
                              die_length_override_mm=835,virtual_segments=(((100,"left",10),(100,"right",10)),()))
        layout=collect_layout(virtual,205)
        self.assertTrue(layout.virtual)
        self.assertEqual(layout.bend_span,(-152.5,52.5))
        self.assertEqual([(p.start,p.end,p.stock_mm) for p in layout.segments],
                         [(-152.5,-50,100),(-50,52.5,100),(-467.5,367.5,None)])
        self.assertIn("102.5",layout_text(layout)[1])
        self.assertIn("100",layout_text(layout)[1])
        with patch("freecad.bendseq.ui.localization.interface_language",return_value="en"):
            self.assertIn("virtual",layout_notes(layout).lower())

    def test_native_spans_win_over_nominal_and_preserve_both_cutouts(self):
        setup=ToolingSetup2D(punch=self.profile("P"),die=self.profile("D",835))
        native=(("punch",NS(sections=[NS(span_xm=(-20,70))],span_xm=(-20,70)),()),
                ("die",NS(sections=[],span_xm=(-401,401)),()))
        layout=collect_layout(setup,90,native_meshes=native)
        self.assertFalse(layout.nominal)
        self.assertEqual([(p.start,p.end) for p in layout.segments],[(-20,70),(-401,401)])
        asm=ToolAssembly(90,((-20,70),),((-401,401),),((-75,75),),(10,15))
        layout=collect_layout(replace(setup,tool_assembly=asm),90)
        self.assertEqual((layout.segments[0].cut_mm,layout.segments[0].other_cut_mm),(10,15))
        self.assertIn("15",layout_text(layout)[1])

    def test_pdf_option_migration_and_disable(self):
        data=asdict(PdfOptions())
        del data["content"]["tool_layout"]
        options=PdfOptions.from_saved(data)
        self.assertTrue(options.includes("tool_layout"))
        options.content["tool_layout"]=False
        self.assertFalse(PdfOptions.from_saved(asdict(options)).includes("tool_layout"))

    def test_operator_view_positive_machine_x_is_left(self):
        try:
            from freecad.bendseq.commands.workspace_runtime import _qt
            C,G,W = _qt()
        except ImportError:
            self.skipTest("Qt host unavailable")
        app=W.QApplication.instance() or W.QApplication([])
        setup=ToolingSetup2D(punch=self.profile("P"),die=self.profile("D",800),
                             tool_assembly=ToolAssembly(800,((200,300),),((-400,400),),()))
        data=collect_layout(setup,800,ram_width=1000)
        img,_=layout_image(C,G,data,640)
        # The first segment swatch lies entirely to the left of machine zero.
        # Layout image paints at 2x; sample the interior of its punch row.
        from freecad.bendseq.ui.tool_segment_display import segment_color
        fill="#%02x%02x%02x" % tuple(round(255*(.45+.55*c)) for c in segment_color("punch",0))
        matches=[x for x in range(img.width()) if img.pixelColor(x,round(2*(47-17+10)*142/125)).name()==fill]
        self.assertTrue(matches)
        self.assertLess(max(matches),640)

    def test_short_station_has_one_full_machine_axis(self):
        from freecad.bendseq.ui.pdf_tooling_layout import _ranges,ToolLayout,Segment
        data=ToolLayout((Segment("punch","P1",250,275),Segment("die","D1",225,300)),
                        ((-975,-825),(225,375),(825,975)),(250,275),262.5,1965.,False,False)
        panels=_ranges(data)
        self.assertEqual(len(panels),1)
        self.assertEqual(panels[0][1],(-982.5,982.5))
        self.assertEqual(data.bend_span,(250,275))

    def test_native_pdf_uses_each_operations_offset_and_keeps_layout_optional(self):
        try:
            import FreeCAD
            import Part
            from freecad.bendseq.commands.workspace_runtime import _qt
            C,G,W=_qt()
        except ImportError:
            self.skipTest("Native FreeCAD required")
        app=W.QApplication.instance() or W.QApplication([])
        from freecad.bendseq.bcode.stations import compile_station,stock
        from freecad.bendseq.core.kinematics2d.parametric_tool import starter_recipes
        from freecad.bendseq.integration.parametric_tool_native import create_tool,ToolLibrary25D
        from freecad.bendseq.core.kinematics2d.segment_assembly_planner import write_inventory
        from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
        from freecad.bendseq.integration.dxf_manual import build_session
        from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig
        from freecad.bendseq.ui.bend_information import bend_rows
        from freecad.bendseq.ui.bend_instructions_pdf import export_bend_instructions_pdf
        import shutil,subprocess
        with TemporaryDirectory() as root:
            for recipe in starter_recipes():
                if recipe.tool_id not in {"SMBS_DEMO_P30","SMBS_DEMO_V12"}:
                    continue
                path=create_tool(recipe,root)
                rows=([dict(length_mm=100,quantity=1,cutout_side=side,cutout_mm=10,
                            cutout_bottom_mm=8,cutout_top_mm=40) for side in ("left","right")]
                      if recipe.tool_id=="SMBS_DEMO_P30" else [dict(length_mm=835,quantity=1)])
                write_inventory(path,rows)
            lib=ToolLibrary25D(root)
            profiles,counts=stock(lib)
            cfg=ClampConfig.from_defaults(tuple(range(-900,901,200)))
            corners=[(0,0),(210,0),(210,205),(0,205),(0,0)]
            lines=list(zip(corners,corners[1:]))+[((x,0),(x,205)) for x in (20,50,80,110,140,170)]
            session=build_session("Layout probe",lines,{i: (90. if i%2==0 else -65.) for i in range(4,10)},1.5,1.5,.4)
            setups={}
            panel=NS(session=session,tool_library=lib,tooling_setup=ToolingSetup2D(),
                     backgauge_model=None,cycle_config=CycleConfig(),_project_clamp_config=cfg,
                     _virtual_clamps=lambda:cfg,_manual_sequence_prefix=(),
                     _effective_operation_orientation_map=dict,_bound_smbs_document=lambda:None,
                     _rear_frame_for_preview=lambda i:None,_backgauge_preview_position=lambda i:None,
                     _operation_tools=lambda:setups)
            for op,x in zip(session.controller.operation_steps,(-50.,150.,-50.,150.,-50.,150.)):
                pieces=tuple(replace(p,x=x-50 if p.side=="left" else x+50 if p.side=="right" else x)
                             for p in counts)
                layout=Station(op.operation_id,x,cfg.centres_mm,pieces)
                with patch("freecad.bendseq.ui.mesh_preferences.shortfall_limits",return_value=(7.5,0.)):
                    setups[op.operation_id]=compile_station(panel,op,layout,
                                            resources=((cfg,1965.),(profiles,counts)))
            outfile=Path(root)/"layout.pdf"
            rows=bend_rows(panel)
            with patch("freecad.bendseq.ui.pdf_tooling_layout.layout_image",wraps=layout_image) as render:
                export_bend_instructions_pdf(panel,str(outfile),C,G,rows,options=PdfOptions())
                self.assertEqual([call.args[2].station for call in render.call_args_list],[-50.,150.])
                self.assertTrue(all(call.args[2].segments for call in render.call_args_list))
            self.assertTrue(outfile.read_bytes().startswith(b"%PDF"))
            if shutil.which("pdfinfo"):
                legacy=Path(root)/"paired.pdf"
                with patch("freecad.bendseq.ui.localization.interface_language",return_value="ru"):
                    export_bend_instructions_pdf(panel,str(legacy),C,G,rows,
                                                 options=PdfOptions(positions_per_page=2))
                    export_bend_instructions_pdf(panel,str(outfile),C,G,rows,options=PdfOptions())
                def count(path):
                    return next(int(line.split(b":")[1]) for line in
                                subprocess.check_output(["pdfinfo",str(path)]).splitlines()
                                if line.startswith(b"Pages:"))
                self.assertEqual(count(legacy),4)
                self.assertEqual(count(outfile),3)
                if shutil.which("pdftotext"):
                    extracted=subprocess.check_output(["pdftotext","-enc","UTF-8","-layout",str(outfile),"-"]).decode()
                    import re
                    first=extracted.split("\f")[0]
                    self.assertEqual(len(re.findall(r"\b\d{2}/06\s*· B\d{2}",extracted.split("\f")[1])),4)
                    # Every operation carries its own actual layout, even when
                    # the renderer caches the two identical image resources.
                    cards=[card for page in extracted.split("\f")
                           for card in re.split(r"\b\d{2}/06\s*· B\d{2}",page)[1:]]
                    self.assertEqual(len(cards),6)
                    for i,card in enumerate(cards):
                        self.assertIn("X₀ = -50" if i%2==0 else "X₀ = +150",card)
                        self.assertIn("SMBS_DEMO_P30",card)
                        self.assertIn("SMBS_DEMO_V12",card)
                    self.assertNotIn("Справочник оснастки",first)
                    self.assertNotIn("Общие прижимы",first)
                    self.assertNotIn("R01",first)
                    self.assertNotIn("R02",first)
                    self.assertIn("R01",extracted)
                    self.assertIn("R02",extracted)
                    self.assertNotIn("[W01]",extracted)
                    self.assertNotIn("[W02]",extracted)
                    self.assertEqual(extracted.count("Модель станины недоступна"),1)
                    self.assertEqual(extracted.count("При укорочении оснастки"),1)
                    self.assertEqual(extracted.count("Контакт с упором не подтверждён"),1)
                large=Path(root)/"large.pdf"
                mono=Path(root)/"mono.pdf"
                with patch("freecad.bendseq.ui.localization.interface_language",return_value="ru"):
                    export_bend_instructions_pdf(panel,str(large),C,G,rows,
                        options=PdfOptions(text_scale=130,text_color="#003366",accent_color="#225522"))
                    export_bend_instructions_pdf(panel,str(mono),C,G,rows,
                        options=PdfOptions(text_scale=115,monochrome=True))
                if shutil.which("pdftotext"):
                    from xml.etree import ElementTree as ET
                    def max_word_height(path):
                        xml=ET.fromstring(subprocess.check_output(["pdftotext","-bbox",str(path),"-"]))
                        return max(float(w.attrib["yMax"])-float(w.attrib["yMin"])
                                   for w in xml.iter() if w.tag.endswith("word") and w.text is not None and w.text.rstrip("*")=="190.00")
                    self.assertGreater(max_word_height(large),max_word_height(outfile)*1.15)
                    for path in (large,mono):
                        content=subprocess.check_output(["pdftotext","-layout",str(path),"-"]).decode()
                        for op in session.controller.operation_steps:
                            self.assertIn(op.operation_id,content)
                        for value in ("190.00","21.35","X₀ = -50","X₀ = +150"):
                            self.assertIn(value,content)
                if shutil.which("pdftohtml"):
                    raw=subprocess.check_output(["pdftohtml","-xml","-i","-stdout",str(large)],stderr=subprocess.DEVNULL).decode()
                    self.assertIn('color="#003366"',raw)
                    self.assertIn('color="#225522"',raw)
                    raw=subprocess.check_output(["pdftohtml","-xml","-i","-stdout",str(mono)],stderr=subprocess.DEVNULL).decode()
                    import re
                    for rgb in re.findall(r'color="#([0-9a-fA-F]{6})"',raw):
                        self.assertEqual(rgb[:2],rgb[2:4])
                        self.assertEqual(rgb[2:4],rgb[4:])

            self.assertFalse(any(session.fold_state.angles.values()))
            if shutil.which("pdftotext"):
                text=subprocess.check_output(["pdftotext","-enc","UTF-8","-layout",str(outfile),"-"]).decode()
                self.assertIn("X₀ = -50",text)
                self.assertIn("X₀ = +150",text)
            options=PdfOptions()
            options.content["tool_layout"]=False
            with patch("freecad.bendseq.ui.pdf_tooling_layout.layout_image") as render:
                export_bend_instructions_pdf(panel,str(outfile),C,G,rows,options=options)
                render.assert_not_called()
            table_only=PdfOptions()
            table_only.content.update(cards=False,flat_pattern=False)
            with patch("freecad.bendseq.ui.bend_instructions_pdf._diagram") as render:
                export_bend_instructions_pdf(panel,str(outfile),C,G,rows,options=table_only)
                render.assert_not_called()
            if shutil.which("pdftotext"):
                out=subprocess.check_output(["pdftotext","-enc","UTF-8","-layout",str(outfile),"-"]).decode()
                self.assertIn("190.00*",out)
                self.assertIn("835",out)
                self.assertNotIn("01/06",out)
            cards_only=PdfOptions(positions_per_page=2)
            cards_only.content.update(reference=False,flat_pattern=False)
            export_bend_instructions_pdf(panel,str(outfile),C,G,rows,options=cards_only)
            if shutil.which("pdftotext"):
                out=subprocess.check_output(["pdftotext","-enc","UTF-8","-layout",str(outfile),"-"]).decode()
                self.assertIn("01/06",out)
                self.assertIn("06/06",out)
                self.assertNotIn("Operation summary",out)
                self.assertNotIn("[W01]",out)
                self.assertIn("Warnings and checks",out)
            for preset in (PdfOptions(landscape=True,positions_per_page=2),
                           PdfOptions(positions_per_page=1)):
                export_bend_instructions_pdf(panel,str(outfile),C,G,rows,options=preset)
                if shutil.which("pdftotext"):
                    out=subprocess.check_output(["pdftotext","-enc","UTF-8","-layout",str(outfile),"-"]).decode()
                    self.assertIn("01/06",out)
                    self.assertIn("06/06",out)

    def test_native_mixed_tooling_twelve_bends_one_summary(self):
        try:
            import FreeCAD
            import Part
            from freecad.bendseq.commands.workspace_runtime import _qt
            C,G,W=_qt()
        except ImportError:
            self.skipTest("Native FreeCAD required")
        import shutil,subprocess,re
        if not shutil.which("pdftotext"):
            self.skipTest("PDF text extraction required")
        app=W.QApplication.instance() or W.QApplication([])
        from freecad.bendseq.bcode.stations import compile_station,stock
        from freecad.bendseq.core.kinematics2d.parametric_tool import starter_recipes
        from freecad.bendseq.integration.parametric_tool_native import create_tool,ToolLibrary25D
        from freecad.bendseq.core.kinematics2d.segment_assembly_planner import write_inventory
        from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
        from freecad.bendseq.integration.dxf_manual import build_session
        from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig
        from freecad.bendseq.ui.bend_information import bend_rows
        from freecad.bendseq.ui.bend_instructions_pdf import export_bend_instructions_pdf
        with TemporaryDirectory() as root:
            kinds={"SMBS_DEMO_P30","SMBS_DEMO_P85","SMBS_DEMO_V12","SMBS_DEMO_V16"}
            for recipe in starter_recipes():
                if recipe.tool_id not in kinds:
                    continue
                path=create_tool(recipe,root)
                rows=([dict(length_mm=100,quantity=1,cutout_side=side,cutout_mm=10,
                            cutout_bottom_mm=8,cutout_top_mm=40) for side in ("left","right")]
                      if recipe.kind=="punch" else [dict(length_mm=835,quantity=1)])
                write_inventory(path,rows)
            lib=ToolLibrary25D(root)
            profiles,counts=stock(lib)
            cfg=ClampConfig.from_defaults(tuple(range(-900,901,200)))
            corners=[(0,0),(400,0),(400,205),(0,205),(0,0)]
            lines=list(zip(corners,corners[1:]))+[((x,0),(x,205)) for x in range(20,351,30)]
            session=build_session("Mixed tooling probe",lines,{i:(90. if i%2==0 else -65.) for i in range(4,16)},1.5,1.5,.4)
            self.assertEqual(len(session.controller.operation_steps),12)
            setups={}
            panel=NS(session=session,tool_library=lib,tooling_setup=ToolingSetup2D(),
                     backgauge_model=None,cycle_config=CycleConfig(),_project_clamp_config=cfg,
                     _virtual_clamps=lambda:cfg,_manual_sequence_prefix=(),
                     _effective_operation_orientation_map=dict,_bound_smbs_document=lambda:None,
                     _rear_frame_for_preview=lambda i:None,_backgauge_preview_position=lambda i:None,
                     _operation_tools=lambda:setups)
            for i,op in enumerate(session.controller.operation_steps):
                x=-50. if i%2==0 else 150.
                selected={"SMBS_DEMO_P30","SMBS_DEMO_V12"} if i%2==0 else {"SMBS_DEMO_P85","SMBS_DEMO_V16"}
                pieces=tuple(replace(p,x=x-50 if p.side=="left" else x+50 if p.side=="right" else x)
                             for p in counts if p.tool in selected)
                layout=Station(op.operation_id,x,cfg.centres_mm,pieces)
                with patch("freecad.bendseq.ui.mesh_preferences.shortfall_limits",return_value=(7.5,0.)):
                    setups[op.operation_id]=compile_station(panel,op,layout,
                                            resources=((cfg,1965.),(profiles,counts)))
            # Real Qt PDF layout, including the saved large-first card preset,
            # landscape and the maximum configurable font size.
            for options in (PdfOptions(), PdfOptions(text_scale=140),
                            PdfOptions(landscape=True), PdfOptions(landscape=True,text_scale=140),
                            PdfOptions(large_first=True,positions_per_page=3),
                            PdfOptions(content=dict(PdfOptions().content,cards=False))):
                with self.subTest(options=options):
                    outfile=Path(root)/"mixed-summary.pdf"
                    with patch("freecad.bendseq.ui.localization.interface_language",return_value="ru"):
                        export_bend_instructions_pdf(panel,str(outfile),C,G,bend_rows(panel),options=options)
                    text=subprocess.check_output(["pdftotext","-enc","UTF-8","-layout",str(outfile),"-"]).decode()
                    self.assertEqual(text.count("Сводка операций · мм"),1)
                    summary=text.split("\f",1)[0]
                    self.assertIn("Развёртка",summary)
                    self.assertIn("Сводка операций · мм",summary)
                    ids=re.findall(r"\bB\d{2}\b",summary)
                    self.assertEqual(ids,[f"B{i:02d}" for i in range(1,13)])
                    for tool in kinds:
                        # With no cards the full tool ID may wrap inside its
                        # narrow image column; the row still prints the ID.
                        self.assertIn(tool if options.includes("cards") else tool.rsplit("_",1)[1],text)
                    self.assertFalse(any(session.fold_state.angles.values()))
