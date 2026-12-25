"""Manual sampled geometry never confers approval on a blocked folding setup."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.folding_brake import validation as v
from freecad.bendseq.folding_brake.profile import FoldingProfile
from freecad.bendseq.folding_brake.segments import candidates, FingerLayout
from test_folding_brake import session


class FoldingPreviewValidation(TestCase):
    def setup_case(self, native=False):
        s = session(native=native)
        profile = replace(FoldingProfile(), min_flange_mm=100., min_grip_mm=100.)
        layout = next(candidates(profile, 100.))
        return s, s.controller.operation_steps, 0, profile, layout, "Mild steel"

    def test_strict_auto_and_structural_validation_unchanged(self):
        args = self.setup_case()
        report = v.screen(*args)
        self.assertEqual((report.status, report.samples), ("BLOCKED", 0))
        self.assertFalse(report.candidate)
        self.assertTrue({"FLANGE_LIMIT", "GRIP_LIMIT"}.issubset({f.code for f in report.findings}))
        with patch.object(v, "Geometry") as geometry:
            bad = (*args[:4], FingerLayout((100.,), -60., 0.), args[-1])
            report = v.screen(*bad, diagnose_geometry=True)
            self.assertEqual((report.status, report.samples), ("BLOCKED", 0))
            self.assertEqual(report.findings[0].code, "LAYOUT_INVALID")
            geometry.assert_not_called()
            layout, auto = v.auto_layout(*args[:4], args[-1], seconds=2.)
            self.assertIsNone(layout)
            self.assertFalse(auto.candidate)
            geometry.assert_not_called()

    def test_diagnostic_reports_cancel_timeout_and_geometry_error(self):
        args = self.setup_case()
        # Geometry creation may fail without native CAD. It must not turn a
        # physically blocked arrangement into an Auto candidate.
        with patch.object(v, "Geometry", side_effect=ValueError("invalid solid")):
            report = v.screen(*args, diagnose_geometry=True)
        self.assertEqual(report.status, "BLOCKED")
        self.assertFalse(report.candidate)
        self.assertIn("GEOMETRY_UNVERIFIED", {f.code for f in report.findings})

    def test_native_samples_and_real_collision(self):
        try:
            import FreeCAD, Part
        except ImportError:
            self.skipTest("Native FreeCAD unavailable")
        args = self.setup_case(native=True)
        report = v.screen(*args, diagnose_geometry=True, seconds=30., step_deg=10.)
        self.assertEqual(report.status, "BLOCKED", repr(report))
        self.assertGreater(report.samples, 0)
        self.assertFalse(report.candidate)
        self.assertTrue({"FLANGE_LIMIT", "GRIP_LIMIT"}.issubset({f.code for f in report.findings}))
        bad = (*args[:3], replace(args[3], pivot_z_mm=0.), *args[4:])
        collision = v.screen(*bad, diagnose_geometry=True, seconds=30., step_deg=10.)
        self.assertEqual(collision.status, "COLLISION", repr(collision))
        self.assertTrue(collision.findings[-1].volume_mm3 > 0.)
        self.assertGreater(collision.samples, 0)
        self.assertFalse(collision.candidate)
        self.assertIn("FLANGE_LIMIT", {f.code for f in collision.findings})
        self.assertEqual(v.screen(*args, diagnose_geometry=True, cancelled=lambda: True).status, "CANCELLED")
        self.assertEqual(v.screen(*args, diagnose_geometry=True, deadline=0.).status, "TIME_LIMIT")
