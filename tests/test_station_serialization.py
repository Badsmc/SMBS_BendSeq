from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
import json
import unittest

from freecad.bendseq.core.kinematics2d.bending_stations import BendingStation, StationSetup
from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig, CycleExecutionMode
from freecad.bendseq.core.kinematics2d.station_serialization import decode_station_setup, encode_station_setup
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.integration.fcstd_session_store import (
    EmbeddedSessionError, _json_bytes, _sha, build_snapshot, decode_snapshot,
)


def make_snapshot():
    station = BendingStation("S1", "S1", "P", "D", 40, ((-10, 10),), ((-10, 10),))
    setup = StationSetup((-100, 100), (station,), assignments=(("B01", "S1"),))
    session = SimpleNamespace(bend_order=("B01",), canonical_order=("B01",), station_draft=setup)
    data = {"synthetic": True}
    with patch("freecad.bendseq.integration.fcstd_session_store.geometry_manifest",
               return_value={"sha256": _sha(_json_bytes(data)), "data": data}):
        payload = build_snapshot(session, object(), ToolingSetup2D(), CycleConfig(),
                                 CycleExecutionMode.FULL_CYCLE)
    return setup, payload


class StationSerializationTests(unittest.TestCase):
    def test_saved_fcstd_payload_keeps_assignment_and_old_snapshot_loads(self):
        setup, payload = make_snapshot()
        saved = decode_snapshot(json.dumps(payload).encode())
        self.assertEqual(decode_station_setup(saved["tooling"]["station_setup"],
                                              operation_ids={"B01"}), setup)
        saved["tooling"].pop("station_setup")
        self.assertEqual(decode_snapshot(json.dumps(saved).encode()), saved)

    def test_template_keeps_tool_layout_without_assignments(self):
        setup, _ = make_snapshot()
        rebuilt = decode_station_setup(json.loads(json.dumps(encode_station_setup(setup))))
        self.assertEqual(rebuilt.stations, setup.stations)
        self.assertEqual(rebuilt.assignments, ())

    def test_shared_stroke_setting_roundtrips_and_old_layout_defaults(self):
        setup, _ = make_snapshot()
        disabled = replace(setup, combine_strokes=False)
        template = encode_station_setup(disabled)
        self.assertFalse(decode_station_setup(template).combine_strokes)
        template.pop("combine_strokes")
        self.assertTrue(decode_station_setup(template).combine_strokes)

    def test_invalid_assignments_and_machine_span_rejected(self):
        _, payload = make_snapshot()
        payload["tooling"]["station_setup"]["assignments"] = [["obsolete", "S1"]]
        with self.assertRaisesRegex(EmbeddedSessionError, "unknown operation"):
            decode_snapshot(json.dumps(payload).encode())
        payload["tooling"]["station_setup"]["assignments"] = []
        payload["tooling"]["station_setup"]["machine_x_mm"] = [-10, 10]
        with self.assertRaisesRegex(EmbeddedSessionError, "outside the machine"):
            decode_snapshot(json.dumps(payload).encode())
