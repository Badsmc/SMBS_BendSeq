"""Language switching must not change the setup or the meaning of recorded findings."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from freecad.bendseq.ui import bend_instructions_pdf as pdf
from freecad.bendseq.ui import localization as loc


class OperatorLanguages(unittest.TestCase):
    def test_operator_cards_and_collision_tables(self):
        op = SimpleNamespace(operation_id="B<7", kind="FINISH", target_angle_deg=-90)
        hit = dict(operation="B<7", phase="APPROACH", fraction=0, angle_deg=0,
                   tool="punch", component="P&6", occ_overlap_volume_mm3=1.25)
        for code in loc._SUPPORTED:
            with self.subTest(language=code), patch.object(loc, "interface_language", return_value=code):
                catalog = loc._catalog(code)
                self.assertTrue(all(v.strip() for v in catalog.values()))
                for key in ("manufacturing_notice", "stale_plan_prompt", "pdf_clearance_note"):
                    if code != "en":
                        self.assertNotEqual(catalog[key], loc.tr(key, language="en"))
                group = [hit, dict(hit, conditional=True)]
                card = pdf._operation_html(0, 1, op, -45, True, [], pdf.PdfOptions(), hits=group)
                table, = pdf._finding_tables(group, hit, "map.png", "A<B")
                for text in ("B&lt;7", catalog["finish_bend"], catalog["down"],
                             catalog["pdf_initial_overlap"], "180°", "-90.00°"):
                    self.assertIn(text, card)
                for text in ("P&amp;6", "1.25", catalog["pdf_start"], catalog["punch"],
                             catalog["pdf_map"], catalog["pdf_clearance_note"]):
                    self.assertIn(text, table)
                for html in (table, card):
                    self.assertIn(catalog["pdf_confirmed"] + ": 1", html)
                    self.assertIn(catalog["pdf_conditional"] + ": 1", html)
                self.assertEqual(hit["phase"], "APPROACH")
                self.assertEqual(hit["tool"], "punch")
                self.assertEqual(loc.phase_label("CUSTOM_ID"), "CUSTOM_ID")

    def test_general_preference_translations(self):
        english = loc._catalog("en")
        for code in loc._SUPPORTED:
            with self.subTest(code=code):
                catalog = loc._catalog(code)
                for key in ("general_preferences", "hide_manufacturing_popup", "manufacturing_notice"):
                    self.assertTrue(catalog[key].strip())
                    self.assertEqual(loc.tr(key, language=code), catalog[key])
                if code != "en":
                    self.assertNotEqual(catalog["hide_manufacturing_popup"], english["hide_manufacturing_popup"])

    def test_status_labels_follow_language(self):
        from freecad.bendseq.ui import pressbrake_theme as theme

        for code in loc._SUPPORTED:
            with self.subTest(code=code), patch.object(theme, "interface_language", return_value=code):
                for key, state in (("shortfall_warning", "warning"), ("checking_for_collisions", "running"),
                                   ("auto_tooling_failed", "error"), ("the_check_is_incomplete", "warning"),
                                   ("confirmed_collisions", "error"), ("auto_tooling_ok", "success")):
                    message = loc.tr(key, language=code, count=3)
                    self.assertEqual(theme.classify_status(message)[0], state, (key, message))

    def test_all_locale_names(self):
        for code in loc._SUPPORTED:
            for name in loc.language_metadata(code).get("locale_names", ()):
                with self.subTest(code=code, name=name):
                    self.assertEqual(loc.resolve_language(name), code)
