from unittest import TestCase

from freecad.bendseq.ui.localization import tr
from freecad.bendseq.ui.operation_checks import failure_text, mesh_verdicts, verdict


class OperationChecks(TestCase):
    def test_stage_ids_and_incomplete_checks(self):
        hit = dict(operation="B01.1", tool="punch", phase="BOTTOM", component="P1")
        report = dict(completed=["B01.1", "B01.2", "B02", "B03"], pending=["B04"],
                      findings=[hit], conditional_findings=[hit, dict(hit, operation="B01.2")],
                      unresolved=[dict(operation="B02", reason="CAD")])
        checks = mesh_verdicts(report, {})
        self.assertEqual({k:v[0] for k,v in checks.items()}, {
            "B01.1":"collision", "B01.2":"conditional", "B02":"warning", "B03":"clear", "B04":"warning"})
        self.assertIn("P1", checks["B01.1"][1])
        self.assertIn("CAD", checks["B02"][1])
        self.assertEqual(verdict()[0], "idle")

    def test_short_stock_is_distinct_from_clamp_and_gauge(self):
        reason = "NO_SUPPORTED_PUNCH_LAYOUT"
        stock = failure_text(reason, 125, {"cause":"PUNCH_STOCK"})
        self.assertIn("125", stock)
        self.assertNotEqual(stock, failure_text(reason, 125, {}))
        self.assertEqual(failure_text(reason, 125, {}), tr("no_punch_supported_by_the_specified_clamps"))
        state, text = verdict(complete=True, notes=[tr("gauge_no_safe_z")])
        self.assertEqual(state, "warning")
        self.assertIn(tr("gauge_no_safe_z"), text)
