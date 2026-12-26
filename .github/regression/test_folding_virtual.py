"""Quantity overrides never waive geometric limits or certify physical stock."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.bcode import dumps, loads
from freecad.bendseq.folding_brake import punch_selector, validation
from freecad.bendseq.folding_brake.profile import FoldingProfile, FingerStock
from freecad.bendseq.folding_brake.program import generate, bound, pending_tools, rebase
from freecad.bendseq.folding_brake.segments import candidates, validate_layout
from freecad.bendseq.folding_brake.tool_library import create_tool
from test_folding_brake import session


class VirtualStock(TestCase):
    def test_partial_profile_and_quantity_toggle(self):
        lengths = dict(B07=498.177582, B03=497.5, B05=498.177582, B01=497.5,
                       B08=296.355164, B04=295., B10=293., B09=293., B06=293., B02=293.)
        steps = [SimpleNamespace(operation_id=k, bend_id=k) for k in lengths]
        mode = SimpleNamespace(steps=steps, session=None, profile=FoldingProfile(), layouts={}, pending={})
        tool = create_tool("Test", tuple(FingerStock(n, 2) for n in (25., 50., 100.)))
        with patch.object(punch_selector, "bend_length", side_effect=lambda s, k: lengths[k]):
            mode.layouts, mode.pending = punch_selector.common_layouts(mode, dict.fromkeys(lengths, tool), False)
            self.assertEqual(set(mode.layouts), {"B04", "B08"})
            self.assertEqual(len(mode.pending), 8)
            mode.layouts, mode.pending = punch_selector.common_layouts(mode, punch_selector.assignments(mode), True)
            self.assertEqual(set(mode.pending), {"B10", "B09", "B06", "B02"})
            self.assertEqual(mode.layouts["B07"].lengths_mm, (100.,)*5)
            self.assertTrue(all(row.virtual for row in mode.layouts.values()))
            real, missing = punch_selector.common_layouts(mode, punch_selector.assignments(mode), False)
            self.assertEqual(set(real), {"B04", "B08"})
            self.assertEqual(len(missing), 8)
            self.assertFalse(any(row.virtual for row in real.values()))

    def test_saved_virtual_and_pending_profiles(self):
        s = session()
        s.controller.add_prebend("B01", 30., append=True)
        a, b = [step.operation_id for step in s.controller.operation_steps]
        profile = FoldingProfile()
        tool = create_tool("Short", (FingerStock(50, 1),))
        other = create_tool("Wrong length", (FingerStock(70, 1),))
        layout = next(candidates(profile, 100, tool=tool, virtual=True))
        for bad in (replace(layout, virtual=False), replace(layout, lengths_mm=(100,)),
                    replace(layout, start_x_mm=0.), replace(layout, lengths_mm=(50,)*3)):
            with self.assertRaises(ValueError):
                validate_layout(profile, bad, 100)
        plan = generate(s, "Manual", profile, {a: layout}, virtual=True, pending={b: other})
        self.assertNotIn("MATERIAL", dumps(plan))
        for program in (loads(dumps(plan)), rebase(s, plan)):
            self.assertEqual(bound(s, program), (profile, {a: layout}))
            self.assertEqual(pending_tools(program), {b: other})
            self.assertTrue(all(op.virtual for op in program.operations))
        old = profile.record()
        old["geometry"]["capacity_material"] = "legacy"
        self.assertEqual(FoldingProfile.from_record(old).record(), profile.record())

    def test_auto_and_thickness_limits(self):
        s = session()
        steps = s.controller.operation_steps
        profile = FoldingProfile(stock=(FingerStock(50, 1),))
        tool = create_tool("Short", profile.stock)
        for tools in ((), (tool,)):
            self.assertEqual(validation.auto_layout(s, steps, 0, profile, tools=tools)[1].findings[0].code,
                             "NO_FINGERS")
            warning = validation.Report("UNVERIFIED", (validation.Finding("VIRTUAL_TOOLING"),), 5)
            with patch.object(validation, "screen", return_value=warning) as check:
                row, result = validation.auto_layout(s, steps, 0, profile, tools=tools, virtual=True)
            self.assertTrue(row.virtual)
            self.assertEqual(row.lengths_mm, (50, 50))
            self.assertEqual(result, warning)
            check.assert_called_once()
            result = validation.screen(s, steps, 0, replace(profile, max_thickness_mm=1.), row)
            self.assertEqual(result.status, "BLOCKED")
            self.assertIn("THICKNESS_LIMIT", {finding.code for finding in result.findings})
