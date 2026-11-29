import json
import unittest
from freecad.bendseq.core.kinematics2d.bending_stations import BendingStation, StationSetup
from freecad.bendseq.core.kinematics2d.station_persistence import station_draft_from_dict, station_draft_to_dict

class StationPersistenceTests(unittest.TestCase):
    def setUp(self):
        s=BendingStation("S1","S1","P","D",0,((-25,25),),((-25,25),),punch_reversed=True)
        self.setup=StationSetup((-100,100),(s,),10,(("B01.P","S1"),))
        self.data=json.loads(json.dumps(station_draft_to_dict(self.setup)))

    def test_roundtrip_and_old_document(self):
        self.assertEqual(station_draft_from_dict(self.data,["B01.P"]),self.setup)
        self.assertIsNone(station_draft_from_dict(None,["B01"]))

    def test_obsolete_operation_rejected(self):
        with self.assertRaisesRegex(ValueError,"obsolete"):
            station_draft_from_dict(self.data,["B01"])

    def test_invalid_coordinate_and_boolean_rejected(self):
        self.data["stations"][0]["x_mm"]=99
        with self.assertRaisesRegex(ValueError,"outside"):
            station_draft_from_dict(self.data,["B01.P"])
        self.data["stations"][0]["x_mm"]=0
        self.data["stations"][0]["punch_reversed"]="false"
        with self.assertRaisesRegex(ValueError,"identity"):
            station_draft_from_dict(self.data,["B01.P"])
