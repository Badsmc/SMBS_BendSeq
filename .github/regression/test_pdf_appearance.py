"""Appearance is print-only, validated, and persisted independently of geometry."""
from dataclasses import asdict,replace
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace as NS
from freecad.bendseq.ui.pdf_appearance import PDF_STYLE,valid_ink,html_for,css_for,image_for,page_bands
from freecad.bendseq.ui.pdf_export_options import PdfOptions
from freecad.bendseq.ui.pdf_export_task import pdf_options


class Appearance(TestCase):
    def test_validate_and_migrate_without_resetting_other_preferences(self):
        for color in ("#FFFFFF","#eeeeee","transparent","red","<script>"):
            self.assertFalse(valid_ink(color))
            with self.assertRaises(ValueError):
                PdfOptions(text_color=color)
        self.assertTrue(valid_ink("#003366"))
        with self.assertRaises(ValueError):
            PdfOptions(text_scale=141)
        opt=PdfOptions(positions_per_page=7,landscape=True,text_scale=135,
                       text_color="#003366",accent_color="#225522",monochrome=True,font_family="serif")
        self.assertEqual(PdfOptions.from_saved(asdict(opt)),opt)
        data=asdict(opt)
        data.update(text_color="#ffffff",text_scale=999)
        migrated=PdfOptions.from_saved(data)
        self.assertEqual((migrated.text_color,migrated.text_scale),(PdfOptions().text_color,100))
        self.assertEqual(migrated.positions_per_page,7)
        self.assertTrue(migrated.landscape and migrated.monochrome)
        for key in ("text_scale","text_color","accent_color","font_family","monochrome"):
            del data[key]
        old=PdfOptions.from_saved(data)
        self.assertEqual(old.text_scale,100)
        self.assertEqual(old.positions_per_page,7)

    def test_type_and_colour_only_change_markup_not_data_or_warning(self):
        opt=PdfOptions(text_color="#003366",accent_color="#225522",font_family="serif",text_scale=140)
        doc='<p style="font-size:15px;color:#105fb7">S = 20.00 #105fb7</p><p style="color:#804500">WARNING</p>'
        styled=html_for(doc,opt)
        self.assertIn('font-size:21px;color:#225522',styled)
        self.assertIn('S = 20.00 #105fb7',styled)
        self.assertIn('color:#804500',styled)
        self.assertIn('font-family: serif',css_for(PDF_STYLE,opt))
        self.assertIn('color: #003366',css_for(PDF_STYLE,opt))
        self.assertGreater(sum(page_bands(opt)),sum(page_bands(PdfOptions())))
        self.assertEqual(html_for(doc,PdfOptions()),doc)

    def test_monochrome_palette_and_transparent_icon(self):
        mono=PdfOptions(monochrome=True)
        self.assertEqual(html_for('<td bgcolor="#fff2d6" style="color:#804500">Warning</td>',mono)
                         .split(">")[1],"Warning</td")
        try:
            from freecad.bendseq.commands.workspace_runtime import _qt
            C,G,W=_qt()
        except ImportError:
            self.skipTest("Qt host unavailable")
        app=W.QApplication.instance() or W.QApplication([])
        image=G.QImage(3,3,G.QImage.Format_ARGB32)
        image.fill(G.QColor(0,0,0,0))
        image.setPixelColor(1,1,G.QColor("#1261bd"))
        self.assertIs(image_for(image,G,PdfOptions()),image)
        result=image_for(image,G,mono)
        self.assertEqual(result.pixelColor(0,0).name(),"#ffffff")
        c=result.pixelColor(1,1)
        self.assertEqual(c.red(),c.green())
        self.assertEqual(c.green(),c.blue())

    def test_native_preferences_ui_saves_and_reloads(self):
        try:
            from freecad.bendseq.commands.workspace_runtime import _qt
            C,G,W=_qt()
        except ImportError:
            self.skipTest("Qt host unavailable")
        app=W.QApplication.instance() or W.QApplication([])
        from freecad.bendseq.ui.pdf_export_task import build_pdf_preferences
        store={}
        prefs=NS(value=lambda key,default,**_:store.get(key,default),setValue=lambda key,value:store.update({key:value}))
        with patch("freecad.bendseq.ui.pdf_export_task.NativePreferences",return_value=prefs):
            page,load,save=build_pdf_preferences()
            load()
            size=page.findChild(W.QSpinBox,"pdf_text_scale")
            family=page.findChild(W.QComboBox,"pdf_font_family")
            text=page.findChild(W.QPushButton,"pdf_text_color")
            accent=page.findChild(W.QPushButton,"pdf_accent_color")
            mono=page.findChild(W.QCheckBox,"pdf_monochrome")
            preview=page.findChild(W.QTextBrowser,"pdf_print_preview")
            size.setValue(130)
            family.setCurrentIndex(family.findData("serif"))
            for button,color in ((text,"#003366"),(accent,"#225522")):
                with patch.object(W.QColorDialog,"getColor",return_value=G.QColor(color)):
                    button.click()
            self.assertIn("#225522",preview.document().toHtml())
            with patch.object(W.QColorDialog,"getColor",return_value=G.QColor("#ffffff")), \
                 patch.object(W.QMessageBox,"warning") as warn:
                text.click()
                warn.assert_called_once()
            self.assertEqual(text.property("pdfInk"),"#003366")
            mono.setChecked(True)
            self.assertFalse(text.isEnabled())
            save()
            opts=pdf_options(prefs)
            self.assertEqual((opts.text_scale,opts.font_family,opts.text_color,opts.accent_color,opts.monochrome),
                             (130,"serif","#003366","#225522",True))
            size.setValue(90)
            load()
            self.assertEqual(size.value(),130)
            self.assertTrue(mono.isChecked())
            page.deleteLater()
