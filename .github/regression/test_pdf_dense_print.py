"""Dense A4 packing preserves card order, notes and per-bend printable values."""
from dataclasses import asdict
from json import dumps
from types import SimpleNamespace as NS
from unittest import TestCase
from freecad.bendseq.ui.bend_instructions_pdf import _dense_card_layout,_operation_html
from freecad.bendseq.ui.pdf_export_options import PdfOptions
from freecad.bendseq.ui.pdf_export_task import pdf_options


class DensePrint(TestCase):
    def test_new_and_migrated_presets(self):
        def read(version, count, **kw):
            values={f"pdf/options_v{version}":dumps(asdict(PdfOptions(positions_per_page=count, **kw)))}
            return pdf_options(NS(value=lambda key,default,**_:values.get(key,default))).positions_per_page
        self.assertEqual(PdfOptions().positions_per_page,2)
        self.assertEqual(read(4,2),2)
        self.assertEqual(read(4,2,landscape=True),2)
        self.assertEqual(read(4,1),1)
        self.assertEqual(read(5,2),2)

    def test_complex_card_reduces_count_without_dropping_or_overlapping(self):
        class Doc:
            def setTextWidth(self,w): pass
            def setHtml(self,s): self.h=int(s.split("<body>")[1].split("</body>")[0])
            def size(self): return NS(height=lambda:self.h)
        cards=[(str(h),None,None) for h in (260,260,260,830,260,260)]
        sheets=list(_dense_card_layout(cards,700,960,Doc(),3,"25"))
        self.assertEqual([len(s)-1 for s in sheets],[3,1,2])
        self.assertEqual([x[0] for s in sheets for x in s[:-1]],[x[0] for x in cards])
        for page in sheets:
            for a,b in zip(page,page[1:]):
                self.assertLessEqual(a[1][1]+a[1][3],b[1][1]+1e-7)
            self.assertAlmostEqual(page[-1][1][1]+page[-1][1][3],960)

    def test_dense_preserves_data_and_visibility(self):
        op=NS(operation_id="B06",kind="SINGLE",target_angle_deg=65)
        opt=PdfOptions()
        args=(5,6,op,0,False,[("F · mm","20.19"),("S · mm","89.56 *"),("L · mm","27.42")],opt)
        html=_operation_html(*args,dense=True,dimension_name="dims.png",
             tooling_layout=("map.png",355,100,"nominal",("X₀ = -50","P: 100 @ -50")),
             warnings=["Warning & note"], hits=[{"conditional":False}])
        for item in ("20.19","89.56 *","27.42","dims.png","map.png","X₀ = -50","P: 100 @ -50","Warning &amp; note","smbs-5-before","smbs-5-after"):
            self.assertIn(item,html)
        opt.content.update(before=False,after=False,tool_layout=False)
        html=_operation_html(*args,dense=True,tooling_layout=("map.png",355,100,"nominal",()))
        for item in ("map.png","smbs-5-before","smbs-5-after"):
            self.assertNotIn(item,html)
