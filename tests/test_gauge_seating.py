"""Stepped rear flanges: section fixtures, not measurements of a specific job."""
import unittest
from types import SimpleNamespace as NS

from freecad.bendseq.core.kinematics2d.gauge_preview import gauge_rear_envelope_from_faces
from freecad.bendseq.core.kinematics2d.gauge_seating import lower_planes, lower_stop
from freecad.bendseq.core.kinematics2d.preview_mesh_3d import PreviewFace3D
from freecad.bendseq.ui.pdf_backgauge import gauge_for_pdf
from freecad.bendseq.ui.pdf_dimensions import stop_section


def skin(s, z, end, top, right=80):
    return PreviewFace3D(((s,-80,z),(s,right,z),(end,right,top),(end,-80,top)),
                         "panel_top", "panel")


class GaugeSeating(unittest.TestCase):
    def setUp(self):
        self.model = NS(automatic=True, cad_geometry_enabled=True, edge_clearance_mm=0.,
                        z_min_mm=-20, z_max_mm=20)
        self.faces = [skin(1.54,0,1.54,5), skin(13,2,13,12), skin(14.5,2,14.5,12),
                      skin(14.5,12,20.75,16),skin(20.75,16,20.75,18.06)]
        self.geometry = ((0,200,-50,50,-7,7),(-7,7),(),())
        self.x = (-55,55)

    def seat(self):
        edges = [gauge_rear_envelope_from_faces(self.faces,x) for x in self.x]
        planes = lower_planes(self.faces,self.x,edges,1.54,self.geometry[0])
        return lower_stop(planes,self.x,self.model,self.geometry)

    def test_outer_skin_and_pdf(self):
        stop, witness = self.seat()
        self.assertEqual(stop.s_mm,14.5)
        self.assertLess(stop.z_mm+7,12)
        ws = NS(backgauge_model=self.model,session=NS(controller=NS(has_stages=False),
                fold_state=NS(bends={'B':NS(bend_zone=NS(half_width_mm=1.54))})),
                _gauge_limit_geometry=lambda i:self.geometry,
                _gauge_stations_for_index=lambda i:self.x,
                _backgauge_preview_position=lambda i:(stop,''))
        gauge = gauge_for_pdf(ws,0,NS(bend_id='B'),self.faces,0)
        self.assertFalse(gauge.nominal)
        self.assertEqual(stop_section(self.faces,gauge)[-1],witness)

    def test_die_blocks_lowering(self):
        self.geometry = self.geometry[:2]+(((0,0),(20,0),(0,-5)),((-120,120),))
        self.assertIsNone(self.seat())

    def test_second_station_missing(self):
        self.faces[2] = skin(14.5,2,14.5,12,0)
        self.assertIsNone(self.seat())

    def test_shoulder_outside_centre_slice(self):
        self.faces.append(skin(17,1,17,4,-66))
        self.assertIsNone(self.seat())

    def test_z_travel_clearance_and_manual(self):
        self.model.z_min_mm=7
        self.assertIsNone(self.seat())
        self.model.z_min_mm=-20
        self.model.edge_clearance_mm=.1
        self.assertIsNone(self.seat())
        self.model.edge_clearance_mm=0
        self.model.automatic=False
        self.assertIsNone(self.seat())

    def test_stepped_die_uses_local_clearance(self):
        # The top ends before the stop, but the wider base extends under it.
        self.geometry = self.geometry[:2]+(((0,0),(13,0),(13,-5),(30,-5),(30,-50),(0,-50)),())
        stop, _ = self.seat()
        self.assertAlmostEqual(stop.s_mm,14.5)
        self.assertGreaterEqual(stop.z_mm-7,-5)
        self.assertLess(float(f"{stop.z_mm:.2f}")+7,12)

    def test_slope_crosses_finger_footprint(self):
        self.geometry = self.geometry[:2]+(((0,0),(14,0),(25,-11),(25,-50),(0,-50)),())
        self.assertIsNone(self.seat())
