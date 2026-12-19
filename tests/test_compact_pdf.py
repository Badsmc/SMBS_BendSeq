"""Regression checks for the native paired PDF layout."""
import json
import unittest
from dataclasses import asdict
from types import SimpleNamespace as NS

from freecad.bendseq.ui.bend_instructions_pdf import (
    PdfOptions, operation_page_slots, _collision_layout, _operation_html,
)
from freecad.bendseq.ui.pdf_export_task import pdf_options


class CompactPDF(unittest.TestCase):
    def test_old_default_and_explicit_new_choice(self):
        for version, count, expected in [(3, 1, 2), (3, 5, 5), (4, 1, 1)]:
            data = asdict(PdfOptions(positions_per_page=count, fit_machine=True))
            values = {f"pdf/options_v{version}": json.dumps(data)}
            prefs = NS(value=lambda key, default, **kw: values.get(key, default))
            actual = pdf_options(prefs)
            self.assertEqual(actual.positions_per_page, expected)
            self.assertTrue(actual.fit_machine)

    def test_portrait_order(self):
        a,b = operation_page_slots(2,700,960)
        self.assertEqual(a[2],700)
        self.assertGreater(b[1],a[3])
        self.assertEqual(b[1]+b[3],960)
        self.assertEqual(operation_page_slots(1,700,960),((0.,0.,700,960),))

    def test_card_keeps_schemes_and_notices(self):
        op = NS(operation_id="B02", bend_id="B02", kind="FINISH", target_angle_deg=90)
        html = _operation_html(9,10,op,0,False,[("F · mm","13.80"),("S · mm","20.75"),
            ("L · mm","16.50")],PdfOptions(),wide=True,dimension_name="dims.png",
            warnings=["A&B"], hits=[{"conditional":False}])
        for item in ("13.80","20.75","16.50","A&amp;B","dims.png","smbs-9-before","smbs-9-after"):
            self.assertEqual(html.count(item),1)

    def test_collision_packing(self):
        doc = NS(setTextWidth=lambda w: None, setHtml=lambda s: None,
                 size=lambda: NS(height=lambda: 400))
        sheets = list(_collision_layout(list("abcd"),700,960,doc))
        self.assertEqual([len(s) for s in sheets],[3,1])
        self.assertEqual([item[0] for s in sheets for item in s],list("abcd"))

    def test_collision_image_does_not_squeeze_translated_text(self):
        from freecad.bendseq.ui.bend_instructions_pdf import _finding_tables
        hit = dict(operation="B07", phase="forming", angle_deg=90, component="P01",
                   tool="punch", occ_overlap_volume_mm3=2.0728)
        card, = _finding_tables([hit]*6, hit, "map.png", "Проверка пересечений",
                                compact=True)
        self.assertIn('<p align="center"><img', card)
        self.assertNotIn('<td><img', card)
        self.assertEqual(card.count('2.0728'),6)
