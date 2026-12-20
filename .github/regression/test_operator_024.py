"""Release regressions for shifted, stepped and interrupted contact faces."""
from types import SimpleNamespace as NS
from unittest import TestCase

import test_plan_surface
from freecad.bendseq.core.kinematics2d.gauge_preview import gauge_rear_envelope_from_faces
from freecad.bendseq.core.kinematics2d.gauge_seating import wall_runs
from freecad.bendseq.core.kinematics2d.preview_mesh_3d import PreviewFace3D
from freecad.bendseq.ui.pdf_backgauge import gauge_for_pdf


def wall(*points):
    return PreviewFace3D(tuple((16., x, z) for x, z in points), "panel_top", "P")


class Contact(TestCase):
    def test_triangulated_lower_wall_preserves_hole(self):
        faces = [wall((-9,0),(9,0),(9,6)), wall((-9,0),(9,6),(-9,6)),
                 wall((-9,16),(9,16),(9,18),(-9,18))]
        self.assertEqual(wall_runs(faces, 0), [(16.,0.,6.), (16.,16.,18.)])
        for station in (-5, 0, 5):
            self.assertEqual(gauge_rear_envelope_from_faces(faces, station), (16.,3.))

    def test_lower_wall_does_not_bypass_machine_travel(self):
        plan = test_plan_surface.StopSurface()
        plan.setUp()
        w = plan.w
        w._preview_3d = NS(_machine=NS(ram_mount_width=100.))
        w._gauge_tooling = lambda i: NS(station_xm_mm=49.)
        self.assertFalse(w._available_stop_faces(0))
        self.assertIsNone(w._backgauge_preview_position(0)[0])

    def test_pinned_wall_cannot_be_substituted_in_pdf(self):
        plan = test_plan_surface.StopSurface()
        plan.setUp()
        plan.choose({"B.2": (16,3,7)})
        w = plan.w
        self.assertEqual(w._backgauge_preview_position(0)[0].s_mm, 16)
        w._gauge_stations_for_index = lambda i: (0.,)
        self.assertIsNone(gauge_for_pdf(w, 0, plan.step, (), 0).stop)
