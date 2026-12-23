"""Partial projection invalidation preserves exact approach geometry."""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.core.kinematics2d import gauge_preview as gauge
from freecad.bendseq.core.kinematics2d import preview_mesh_3d as preview
from test_pdf_folded_dimension import _sheet


class GaugeProjectionRegression(TestCase):
    def setUp(self):
        state, _, panels = _sheet()
        self.session = NS(graph=state.graph, fixed_panel=state.fixed_panel, fold_state=state,
                          panel_vertices_xy=panels, bend_order=("B01", "B02"))
        self.session.controller = NS(operation_steps=tuple(
            NS(operation_id=bid, bend_id=bid, target_angle_deg=state.bends[bid].angle_deg)
            for bid in self.session.bend_order))
        self.cache = gauge.GaugeProjectionCache()
        self.orientations = {"B01": False, "B02": True}

    def run_projection(self, cached=True, **kwargs):
        lower = {}
        values, errors = gauge.sequenced_gauge_envelopes(
            self.session, finger_count=1, reverse_axis_by_bend=self.orientations,
            lower_by_bend=lower, gauge_bounds=(0., 200., -10., 10., -7., 7.),
            projection_cache=self.cache if cached else None, **kwargs)
        self.assertFalse(errors)
        return values, lower

    def test_change_later_operation_reuses_prefix_and_matches_uncached(self):
        first = self.run_projection()
        with patch.object(preview, "build_sheet_preview_faces", wraps=preview.build_sheet_preview_faces) as draw:
            self.assertEqual(self.run_projection(), first)
            self.assertEqual(draw.call_count, 0)
            self.orientations["B02"] = False
            modified = self.run_projection()
            self.assertEqual(draw.call_count, 1)
        self.assertEqual(modified, self.run_projection(cached=False))
        self.assertEqual(modified[0]["B01"], first[0]["B01"])

    def test_prebend_change_recalculates_dependent_operation(self):
        first = self.run_projection()
        self.session.controller.operation_steps[0].target_angle_deg = -30.
        with patch.object(preview, "build_sheet_preview_faces", wraps=preview.build_sheet_preview_faces) as draw:
            modified = self.run_projection()
            self.assertEqual(draw.call_count, 2)
        self.assertEqual(modified, self.run_projection(cached=False))
        self.assertNotEqual(first[0]["B02"], modified[0]["B02"])
        self.assertEqual(self.run_projection(only_operation="B02")[0],
                         {"B02": modified[0]["B02"]})

    def test_geometry_replacement_and_memory_limits(self):
        self.run_projection()
        self.session.panel_vertices_xy = self.session.panel_vertices_xy.copy()
        with patch.object(preview, "build_sheet_preview_faces", wraps=preview.build_sheet_preview_faces) as draw:
            self.run_projection()
            self.assertEqual(draw.call_count, 2)
        bounded = gauge.GaugeProjectionCache(maximum=1, plane_budget=1)
        bounded.remember("A", (((), ()), (1,)))
        bounded.remember("B", (((), ()), (2,)))
        bounded.remember("too_large", (((), ()), (1, 2)))
        self.assertIsNone(bounded.get("A"))
        self.assertIsNone(bounded.get("too_large"))
        self.assertEqual(bounded.get("B")[1], (2,))
