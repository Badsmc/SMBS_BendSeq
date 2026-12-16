"""Regression checks for lazy translations and theme-aware SVG resolution."""
import unittest
from pathlib import Path
from unittest.mock import patch

from freecad.bendseq import icon_theme as icons
from freecad.bendseq.ui import localization as loc


class ResourceLoading(unittest.TestCase):
    def test_reverse_lookup_precedence_and_lazy_russian(self):
        loc._source_keys.cache_clear()
        self.addCleanup(loc._source_keys.cache_clear)
        data = {"en": {"a": "One", "b": "One"}, "ru": {"b": "One", "a": "Один"}}
        with patch.object(loc, "_catalog", side_effect=data.__getitem__) as read:
            self.assertEqual(loc._translation_key("One"), "a")
            self.assertTrue(all(call.args == ("en",) for call in read.call_args_list))
            self.assertEqual(loc._translation_key("Один"), "a")
            self.assertEqual(loc._translation_key("unknown"), "unknown")

    def test_language_switch(self):
        self.assertEqual(loc.resolve_language("German", "ru"), "de")
        self.assertEqual(loc.resolve_language("System default", "ru_RU"), "ru")
        self.assertEqual(loc.resolve_language("日本語"), "ja")

    def test_theme_change_and_legacy_fallback(self):
        icons._svg_path.cache_clear()
        self.addCleanup(icons._svg_path.cache_clear)
        with patch.object(icons, "is_dark_theme", side_effect=[False, False, True]), \
                patch.object(Path, "is_file", side_effect=[True, False]) as check:
            light = icons._MINIMAL / "light" / "sample.svg"
            self.assertEqual(icons.icon_path("sample.svg"), light)
            self.assertEqual(icons.icon_path("dir/sample.svg"), light)
            self.assertEqual(icons.icon_path("sample.svg"), icons._ORIGINAL / "sample.svg")
            self.assertEqual(check.call_count, 2)
