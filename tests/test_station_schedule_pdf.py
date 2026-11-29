import unittest
from types import SimpleNamespace as NS
from freecad.bendseq.core.kinematics2d.bending_stations import BendingStation,StationSetup
from freecad.bendseq.ui.station_schedule_pdf import station_schedule_html

class StationPdfTests(unittest.TestCase):
    def test_actual_machine_intervals_and_unverified_notice(self):
        s=BendingStation("S1","S<1>","P","D",100,((-25,25),),((-25,25),),True)
        setup=StationSetup((-200,200),(s,),assignments=(("A","S1"),))
        html=station_schedule_html("Part <x>",setup,
            [NS(operation_id="A",kind="SINGLE",target_angle_deg=90)],{"A":True})
        for token in ("S&lt;1&gt;","Part &lt;x&gt;","75–125 (50)","180°","station_pdf_unverified"):
            self.assertIn(token,html)
