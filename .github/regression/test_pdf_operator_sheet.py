from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from freecad.bendseq.ui.pdf_operator_sheet import (LayoutRegistry,WarningRegistry,PrintOperation,
    summary_tables,operator_card,append_notes,gauge_values)
from freecad.bendseq.ui.pdf_tooling_layout import ToolLayout,Segment
from freecad.bendseq.ui.pdf_backgauge import PdfGauge
from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugePosition2D
from freecad.bendseq.ui.pdf_export_options import PdfOptions


class PrintSheet(TestCase):
    def layout(self):
        return ToolLayout((Segment("punch","P1",10,110,True),Segment("die","D1",0,200,True)),
                          ((0,150),),(10,110),60,1000,False,False)

    def test_group_only_complete_identical_layouts(self):
        r=LayoutRegistry()
        a=self.layout()
        one=r.add("B01",a)
        self.assertIs(one,r.add("B03",replace(a)))
        for b in (replace(a,station=61),replace(a,clamps=((1,151),)),replace(a,nominal=True),
                  replace(a,segments=(replace(a.segments[0],reverse=True),a.segments[1])),
                  replace(a,bend_span=(11,111)),replace(a,unsupported=True)):
            self.assertIsNot(one,r.add("B02",b))
        self.assertEqual(one.operations,["B01","B03"])
        self.assertFalse(r.common_clamps())

    def test_warning_dedup_never_merges_severity_or_operation_mapping(self):
        r=WarningRegistry()
        a=r.add("B01","Warning")
        self.assertIs(a,r.add("B03","Warning"))
        b=r.add("B02","Warning",True)
        self.assertIsNot(a,b)
        self.assertEqual(a.operations,["B01","B03"])
        text="".join(r.blocks(("B01","B02","B03")))
        self.assertIn("B01, B03",text)
        self.assertIn("B02",text)
        self.assertIn("#a12419",text)
        self.assertNotIn("[W",text)

    def test_structured_values_keep_stars_and_missing_values_distinct(self):
        gauge=PdfGauge(BackgaugePosition2D(89.56,0.75),(-100.,100.),nominal=True)
        self.assertEqual(gauge_values(gauge),("89.56*","+0.75","-100.00, +100.00"))
        self.assertEqual(gauge_values(PdfGauge()),("—","—","—"))
        op=NS(bend_id="B01",operation_id="B01",target_angle_deg=90,kind="SINGLE")
        r=PrintOperation(op,NS(),gauge,20.19,27.42,False,0,options=PdfOptions())
        warns=WarningRegistry()
        r.warnings=(warns.add("B01","Unique warning"),)
        html=next(summary_tables([r],r.options,lambda _: "Up",warns))
        for value in ("89.56*","27.42","20.19"):
            self.assertIn(value,html)
        card=operator_card(1,1,r,{"B01":"#1261bd"},lambda _: "Up",warns)
        self.assertNotIn("[W",card)
        self.assertNotIn("[W",html)
        self.assertIn("Unique warning","".join(warns.blocks(("B01",))))
        self.assertNotIn("Unique warning",card)
        self.assertIn("89.56*",card)
        self.assertIn("27.42",card)

    def test_summary_has_ten_columns_and_real_profile_images(self):
        from unittest.mock import patch
        op=NS(bend_id="B01",operation_id="B01",target_angle_deg=-45,kind="SINGLE")
        r=PrintOperation(op,NS(),PdfGauge(),8.65,10.,True,0,options=PdfOptions())
        r.tool_cells={"punch":("P01",),"die":("D01",)}
        legend=NS(entries={("punch","P30","Real punch",0,()):("P01",'<img src="p.png">'),("die","V12","Real die",None,()):("D01",'<img src="d.png">')})
        with patch("freecad.bendseq.ui.pdf_operator_sheet._stock_parts",side_effect=[((100.,"left",10.),(100.,"right",10.)),((835.,"",0.),)]):
            html=next(summary_tables([r],r.options,lambda _: "Down",WarningRegistry(),legend))
        self.assertEqual(html.count("<th "),10)
        for value in ("p.png","d.png","-45.00°","Down","100","835","8.65","10.00"):
            self.assertIn(value,html)
        self.assertEqual(html.count(">■</span>100"),2)
        self.assertIn("#d95c38",html)
        self.assertIn("#fad138",html)
        self.assertNotIn("X−10",html)
        self.assertNotIn("X+10",html)
        self.assertNotIn("P01",html)
        self.assertNotIn("D01",html)
        self.assertNotIn("Real punch",html)
        only=replace(r.options,content=dict(r.options.content,cards=False))
        text=next(summary_tables([r],only,lambda _: "Down",WarningRegistry(),legend))
        self.assertIn("Real punch (P30)",text)
        self.assertIn("Real die (V12)",text)
        # Disabling segment colours leaves the actual lengths and quantities.
        from freecad.bendseq.ui.pdf_operator_sheet import _segment_summary
        with patch("freecad.bendseq.ui.pdf_operator_sheet._stock_parts",return_value=((100.,"left",10.),(100.,"right",10.))):
            self.assertEqual(_segment_summary(r,"punch",replace(r.options,punch_segments=False)),"100 + 100")
        r.options.content.update(tool_details=False,segment_text=False,folded_edge_length=False)
        html=next(summary_tables([r],r.options,lambda _: "Down",WarningRegistry(),legend))
        self.assertEqual(html.count("<th "),4)
        self.assertNotIn("p.png",html)

    def test_flat_portrait_rotates_long_side_without_mutating_axes(self):
        try:
            from freecad.bendseq.commands.workspace_runtime import _qt
            C,G,W=_qt()
        except ImportError:
            self.skipTest("Qt required")
        app=W.QApplication.instance() or W.QApplication([])
        from freecad.bendseq.ui.bend_instructions_pdf import _flat_pattern_image
        outline=((0,0),(40,0),(40,240),(0,240))
        axis=((0,100,0),(40,100,0))
        op=NS(bend_id="B01",operation_id="B01",target_angle_deg=90)
        session=NS(unfold_data=NS(),panel_build=NS(outline_vertices_xy=outline),
                   fold_state=NS(bends={"B01":NS(axis_xyz=axis)}))
        img=_flat_pattern_image(session,[op],C,G,include_legend=False)
        # Outline ink is distinct from bend colours: compare its projected spans.
        pts=[(x,y) for y in range(0,img.height(),2) for x in range(0,img.width(),2)
             if img.pixelColor(x,y).name()=="#24374b"]
        self.assertTrue(pts)
        xs,ys=zip(*pts)
        self.assertGreater(max(xs)-min(xs),4*(max(ys)-min(ys)))
        self.assertEqual(session.fold_state.bends["B01"].axis_xyz,axis)
        self.assertEqual(session.panel_build.outline_vertices_xy,outline)

    def test_notes_use_free_space_or_separate_sheet_without_losing_content(self):
        class Doc:
            def setTextWidth(self,w): pass
            def setHtml(self,s): self.h=500 if "long" in s else 100
            def size(self): return NS(height=lambda:self.h)
        footer="<p>see notes</p>"
        card=("card",(0,0,700,600),688)
        sheets=[[card,(footer,(0,920,700,40),688)]]
        append_notes(sheets,["note"],700,960,Doc(),replace_footer=footer)
        self.assertEqual(len(sheets),1)
        self.assertEqual(sheets[0][-1][0],"note")
        self.assertEqual(sheets[0][-1][1][1],600)
        sheets=[[card,(footer,(0,920,700,40),688)]]
        append_notes(sheets,["long"],700,960,Doc(),replace_footer=footer)
        self.assertEqual(len(sheets),2)
        self.assertEqual(sheets[0][-1][0],footer)
        self.assertEqual(sheets[1][0][0],"long")

    def test_repeated_layout_is_printed_in_every_card(self):
        group=LayoutRegistry().add("B01",self.layout())
        group.operations.append("B02")
        group.image=("shared.png",330,100)
        warnings=WarningRegistry()
        options=PdfOptions()
        for i,bid in enumerate(group.operations,1):
            op=NS(bend_id=bid,operation_id=bid,target_angle_deg=90,kind="SINGLE")
            r=PrintOperation(op,NS(),PdfGauge(),20,22,False,0,group=group,options=options)
            html=operator_card(i,2,r,{bid:"#1261bd"},lambda _: "Up",warnings)
            for value in (bid,"shared.png","X₀ = +60","P1","D1","150 mm","smbs-%d-before.png"%(i-1),"smbs-%d-after.png"%(i-1)):
                self.assertIn(value,html)
            self.assertNotIn("B01, B02",html)
        options.content.update(before=False,after=False,tool_layout=False)
        r.group=None
        html=operator_card(2,2,r,{"B02":"#1261bd"},lambda _: "Up",warnings)
        for value in ("shared.png","smbs-1-before.png","smbs-1-after.png"):
            self.assertNotIn(value,html)

    def test_summary_is_one_table_with_tool_changes_and_real_page_breaks(self):
        from unittest.mock import patch
        from freecad.bendseq.ui.pdf_operator_sheet import build_summary_table, summary_overview_sheets
        import re
        options=PdfOptions()
        entries={
            ("punch","P30","P30",0,()):("P01",'<img src="p30.png">'),
            ("punch","P85","P85",0,()):("P02",'<img src="p85.png">'),
            ("die","V12","V12",None,()):("D01",'<img src="v12.png">'),
            ("die","V16","V16",None,()):("D02",'<img src="v16.png">'),
        }
        def records(count):
            result=[]
            for i in range(1,count+1):
                bid=f"B{i:02d}"
                op=NS(bend_id=bid,operation_id=bid,target_angle_deg=90,kind="SINGLE")
                r=PrintOperation(op,NS(),PdfGauge(),20+i,22+i,False,0,options=options)
                r.tool_cells={"punch":("P01" if i%2 else "P02",),"die":("D01" if i%2 else "D02",)}
                result.append(r)
            return result
        legend=NS(entries=entries)
        class Doc:
            def setTextWidth(self,w): pass
            def setHtml(self,html):
                self.h=html.count("<tr")*40+20 if "<table" in html else 300
            def size(self): return NS(height=lambda:self.h)
        with patch("freecad.bendseq.ui.pdf_operator_sheet._stock_parts",return_value=((100.,"",0.),)):
            table=build_summary_table(records(12),options,lambda _: "Up",WarningRegistry(),legend)
            whole=list(summary_tables(records(12),options,lambda _: "Up",WarningRegistry(),legend))
            long=build_summary_table(records(40),options,lambda _: "Up",WarningRegistry(),legend)
        self.assertEqual(len(whole),1)
        self.assertEqual(whole[0].count("<table"),1)
        self.assertEqual(whole[0].count("<th "),10)
        self.assertEqual(whole[0].count("p30.png"),6)
        self.assertEqual(whole[0].count("p85.png"),6)
        self.assertEqual(whole[0].count("v12.png"),6)
        self.assertEqual(whole[0].count("v16.png"),6)
        # 12 rows fit a page alone but not at the standard .86 scale with
        # the flat image; the full summary must stay on page one nonetheless.
        for width,height,source,count in ((723,987,table,12),(723,620,table,12),(723,600,long,40)):
            sheets=list(summary_overview_sheets(["flat"],source,width,height,Doc()))
            self.assertEqual(sheets[0][0][0],"flat")
            self.assertTrue(any("<table" in html for html,_,_ in sheets[0]))
            for sheet in sheets:
                self.assertLessEqual(max(y+h for _,(_,y,_,h),_ in sheet),height+1e-6)
            fragments=[html for sheet in sheets for html,_,_ in sheet if "<table" in html]
            self.assertEqual(sum(f.count("<h2>") for f in fragments),1)
            self.assertTrue(all(f.count("<th ")==10 for f in fragments))
            for sheet in sheets:
                self.assertLessEqual(sum("<table" in h for h,_,_ in sheet),1)
            ids=re.findall(r'<br>(B\d{2})</b>',"".join(fragments))
            self.assertEqual(ids,[f"B{i:02d}" for i in range(1,count+1)])
            if count==12:
                self.assertEqual(len(sheets),1)
            else:
                self.assertGreater(len(sheets),1)
