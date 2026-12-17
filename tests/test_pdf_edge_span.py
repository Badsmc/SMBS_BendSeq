from math import pi
from unittest import TestCase

from freecad.bendseq.core.kinematics2d.bend_zone import bend_parameters, make_bend_zone
from freecad.bendseq.core.kinematics2d.panel_graph import GraphEdge, PanelGraph
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState
from freecad.bendseq.ui.pdf_folded_dimension import folded_edge_span


def rect(lo, hi):
    return ((lo,-10.), (hi,-10.), (hi,10.), (lo,10.))


def channel(t, k, angle=90.):
    params = bend_parameters(180-angle, 1., t, k)

    def edge(bid, x, right, left):
        axis = ((x, 10.), (x, -10.))
        return GraphEdge(bid, right, left, angle, tuple((*p, 0.) for p in axis),
                         make_bend_zone(bid, axis, params))

    d = params.bend_allowance_mm / 2.
    panels = {"left": rect(-22, -d), "base": rect(d, 30-d), "right": rect(30+d, 52)}
    bends = (edge("A", 0., "base", "left"), edge("B", 30., "right", "base"))
    return FoldState(PanelGraph(panels, bends), "base"), rect(-22, 52), panels


class FoldedSpanTest(TestCase):
    def test_symmetric_u_span_includes_both_wall_thicknesses_and_k(self):
        for t, k in ((1.5, .31), (2., .45), (3.2, .60)):
            state, outline, panels = channel(t, k)
            self.assertIsNone(folded_edge_span(state, "A", outline, panels))
            state.set_angle("A", 90.)
            one_bend = folded_edge_span(state, "A", outline, panels)
            state.set_angle("B", 90.)
            for bid in ("A", "B"):
                both = folded_edge_span(state, bid, outline, panels)
                self.assertAlmostEqual(both, 30 - pi/2*(1+k*t) + 2*(1+t))
                self.assertLess(both, one_bend)

    def test_non_right_angle_uses_folded_pose_and_not_the_flat_length(self):
        state, outline, panels = channel(1.5, .31, 60.)
        state.set_angle("A", 30.)
        first = folded_edge_span(state, "A", outline, panels)
        state.set_angle("B", 60.)
        second = folded_edge_span(state, "A", outline, panels)
        state.set_angle("A", 60.)
        last = folded_edge_span(state, "A", outline, panels)
        self.assertTrue(0 < last < second < first < 74)

    def test_no_span_for_unresolved_or_ambiguous_end(self):
        state, outline, panels = channel(1.5, .31)
        state.set_angle("A", 90.)
        panels.pop("right")
        self.assertIsNone(folded_edge_span(state, "A", outline, panels))

    def test_narrow_section_does_not_use_distant_disconnected_lobe(self):
        state, _, panels = channel(1.5, .31)
        state.set_angle("A", 90.)
        state.set_angle("B", 90.)
        outline = ((-22,-10),(52,-10),(52,5),(75,5),(75,-10),(85,-10),
                   (85,10),(-22,10))
        self.assertAlmostEqual(folded_edge_span(state, "A", outline, panels),
                               folded_edge_span(state, "A", rect(-22,52), panels))
