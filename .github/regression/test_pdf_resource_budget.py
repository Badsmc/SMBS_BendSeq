from collections import OrderedDict
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.ui import bend_instructions_pdf as pdf


class PDFResourceBudget(TestCase):
    def setup(self):
        return NS(punch=NS(punch_reversed=False), die=object(), match_active_bend_length=True,
                  punch_section_spans_xm=(), die_section_spans_xm=(),
                  punch_section_offsets_xm=(), die_section_offsets_xm=())

    def test_invisible_regular_tool_does_not_load_CAD_but_station_still_validates(self):
        options = pdf.PdfOptions()
        hidden = replace(options, visible=dict(options.visible, punch=False, die=False))
        tooling = self.setup()
        with patch.object(pdf, "_cached_meshes", return_value=("mesh",)) as load:
            self.assertEqual(pdf._card_tool_meshes({}, tooling, 50, hidden), ())
            load.assert_not_called()
            self.assertEqual(pdf._card_tool_meshes({}, tooling, 50, options), ("mesh",))
            tooling.station_layout = object()
            self.assertEqual(pdf._card_tool_meshes({}, tooling, 50, hidden), ("mesh",))
            self.assertEqual(load.call_count, 2)

    def test_export_cache_bounds_distinct_lengths_and_keeps_most_recent(self):
        tooling, cache = self.setup(), OrderedDict()
        with patch.object(pdf, "_source_path", return_value="cad"), \
                patch.object(pdf, "native_tool_meshes", return_value=(("die", object(), ()),)) as load:
            for length in range(8):
                pdf._cached_meshes(cache, tooling, length)
            pdf._cached_meshes(cache, tooling, 0)
            pdf._cached_meshes(cache, tooling, 8)
            pdf._cached_meshes(cache, tooling, 0)
            self.assertEqual(load.call_count, 9)
            pdf._cached_meshes(cache, tooling, 1)
            self.assertEqual(load.call_count, 10)
            self.assertLessEqual(len(cache), 8)
