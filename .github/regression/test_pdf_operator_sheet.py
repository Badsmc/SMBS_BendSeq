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
        self.assertNotEqual(a.code,b.code)
        self.assertEqual(a.operations,["B01","B03"])
        self.assertIn("#a12419",r.markers((b,)))
        text="".join(r.blocks(("B01","B02","B03")))
        self.assertIn("B01, B03",text)
        self.assertIn("B02",text)

    def test_structured_values_keep_stars_and_missing_values_distinct(self):
        gauge=PdfGauge(BackgaugePosition2D(89.56,0.75),(-100.,100.),nominal=True)
        self.assertEqual(gauge_values(gauge),("89.56*","+0.75","-100.00, +100.00"))
        self.assertEqual(gauge_values(PdfGauge()),("—","—","—"))
        op=NS(bend_id="B01",operation_id="B01",target_angle_deg=90,kind="SINGLE")
        r=PrintOperation(op,NS(),gauge,20.19,27.42,False,0,options=PdfOptions())
        warns=WarningRegistry()
        r.warnings=(warns.add("B01","Unique warning"),)
        html=next(summary_tables([r],r.options,lambda _: "Up",warns))
        for value in ("89.56*","27.42","20.19","W01","-100.00, +100.00"):
            self.assertIn(value,html)
        card=operator_card(1,1,r,{"B01":"#1261bd"},lambda _: "Up",warns)
        self.assertIn("W01",card)
        self.assertNotIn("Unique warning",card)
        self.assertIn("89.56*",card)
        self.assertIn("27.42",card)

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
