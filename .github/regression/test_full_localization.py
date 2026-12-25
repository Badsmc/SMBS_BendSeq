"""Supplemental translations are complete and never mutate executable data."""
from pathlib import Path
from string import Formatter
from collections import Counter
import json
import re
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.ui import localization as loc

ROOT=Path(loc.__file__).resolve().parents[1]/"resources/translations"


class FullLocalization(TestCase):
    def test_every_diagnostic_translates_and_preserves_format_fields(self):
        english=loc._diagnostic_catalog("en")
        self.assertGreaterEqual(len(english),800)
        for language in loc._SUPPORTED:
            catalog=loc._diagnostic_catalog(language)
            self.assertEqual(catalog.keys(),english.keys())
            for key,source in english.items():
                with self.subTest(language=language,key=key):
                    fields=lambda s:Counter((f,spec,conv) for _,f,spec,conv in Formatter().parse(s) if f is not None)
                    self.assertEqual(fields(catalog[key]),fields(source))
                    self.assertTrue(catalog[key].strip())
                    self.assertNotRegex(catalog[key],r"XQ\d+QX|▁|�|<unk>")
                    values={f:"BDSEQ_"+f.upper() for f,_,_ in fields(source)}
                    sample=source.format(**values)
                    self.assertEqual(loc.tr_message(sample,language=language),
                                     catalog[key].format(**values))

    def test_operation_and_bcode_identifiers_remain_data_only(self):
        from freecad.bendseq.bcode import dumps
        self.assertTrue(callable(dumps))
        for language in loc._SUPPORTED:
            with self.subTest(language=language):
                self.assertEqual(loc.stage_label("FINISH",language=language),loc.tr("finish_bend",language=language))
                self.assertEqual(loc.evidence_label("SAMPLED_3D_CLEAR_NOT_CONTINUOUS",language=language),
                                 loc.tr("sampled_clear_short",language=language))
                self.assertIn(loc.tr("unverified_5f496335",language=language),
                              loc.evidence_label("COARSE_3D_CONDITIONAL_END_ZONE",language=language))
                self.assertEqual(loc.component_label("PANEL_A-42",language=language),"PANEL_A-42")
                self.assertIn("STATION",loc.bcode_error_text("#17 · STATION",language=language))
                self.assertIn("17",loc.bcode_error_text("#17 · STATION",language=language))
                self.assertIn("B03.1",loc.bcode_error_text("B03.1 · ROTATE",language=language))
                self.assertIn("ROTATE",loc.bcode_error_text("B03.1 · ROTATE",language=language))
                self.assertEqual(loc.bcode_error_text("B-Code > 4 MiB",language=language),
                                 loc.tr("bcode_program_limit",language=language))
                self.assertIn("DIE",loc.bcode_error_text("DIE · SEGMENTS",language=language))
                self.assertEqual(loc.tr_message("TIME_BUDGET",language=language),loc.tr("auto_tooling_timeout",language=language))
                self.assertEqual(loc.tr_message("ValueError: Invalid operation weights",language=language),
                                 "ValueError: "+loc.tr("invalid_operation_weights",language=language))
                self.assertEqual(loc.tr_message("Unknown external ID 0xDEADBEEF",language=language),"Unknown external ID 0xDEADBEEF")

    def test_normal_ui_does_not_load_supplemental_diagnostics(self):
        loc._diagnostic_catalog.cache_clear()
        with patch.object(loc,"interface_language",return_value="ru"):
            self.assertEqual(loc.tr("automatic_selection"),"Авто")
        self.assertEqual(loc._diagnostic_catalog.cache_info().misses,0)

    def test_native_russian_qm_matches_current_json(self):
        try:
            from freecad.bendseq.commands.workspace_runtime import _qt
            core,_,_= _qt()
        except ImportError:
            self.skipTest("Qt host unavailable")
        translator=core.QTranslator()
        self.assertTrue(translator.load(str(ROOT/"BendSeq_ru.qm")))
        for key in ("automatic_selection","preview_refresh_required","tooling_priorities_tip",
                    "sampled_clear_short","manufacturing_notice","folding_xws070_reference",
                    "folding_tool_library","folding_bend_parameters","folding_auto",
                    "folding_tool_parametric_notice","folding_tool_preview_unavailable"):
            self.assertEqual(translator.translate("BendSeq",loc.tr(key,language="en"),key),loc.tr(key,language="ru"))
