"""Portable diagnostics retain the actual tool ID in every supported locale."""
from unittest import TestCase
from freecad.bendseq.ui.localization import tr_message


class BindingTranslations(TestCase):
    def test_asset_revision_errors_translate_with_identifiers(self):
        for lang in "en ru de fr es it pt pl cs nl zh ja ko".split():
            for message, identifier in (("Missing or modified profile: PUNCH_42", "PUNCH_42"),
                    ("Missing or modified profile: PUNCH_42 · reselect tool","PUNCH_42"),
                    ("Conflicting station tool revisions: DIE_835","DIE_835"),
                    ("Cannot fingerprint tool asset: Tool.FCStd","Tool.FCStd")):
                with self.subTest(lang=lang,message=message):
                    result = tr_message(message,language=lang)
                    self.assertIn(identifier,result)
                    if lang != "en":
                        self.assertNotEqual(message,result)
            simple = "Tool geometry or stock changed; reselect the changed tool"
            if lang != "en":
                self.assertNotEqual(simple,tr_message(simple,language=lang))
