"""Versioned station layout payload for FCStd and reusable templates."""
from dataclasses import asdict

from .bending_stations import BendingStation, StationLimits, StationSetup


def encode_station_setup(setup, *, operation_ids=()):
    allowed = set(operation_ids)
    return {
        **asdict(setup),
        "version": 1,
        "assignments": [pair for pair in setup.assignments if pair[0] in allowed],
    }


def decode_station_setup(payload, *, operation_ids=()):
    if not isinstance(payload, dict) or type(payload.get("version")) is not int or payload["version"] != 1:
        raise ValueError("Unsupported station layout version")
    required = {"version", "machine_x_mm", "minimum_gap_mm", "stations", "assignments"}
    if not required <= set(payload) <= required | {"combine_strokes"}:
        raise ValueError("Invalid station layout fields")
    if not isinstance(payload["stations"], (list, tuple)) or not isinstance(payload["assignments"], (list, tuple)):
        raise ValueError("Invalid station layout collections")
    try:
        stations = []
        for raw in payload["stations"]:
            if not isinstance(raw, dict):
                raise ValueError("Invalid station record")
            fields = dict(raw)
            if any(type(fields.get(key)) is not bool for key in ("enabled", "punch_reversed")):
                raise ValueError("Invalid station flags")
            fields["limits"] = StationLimits(**fields["limits"])
            stations.append(BendingStation(**fields))
        setup = StationSetup(
            payload["machine_x_mm"], stations, payload["minimum_gap_mm"], payload["assignments"],
            combine_strokes=payload.get("combine_strokes", True),
        )
    except (TypeError, KeyError, OverflowError) as exc:
        raise ValueError("Invalid station layout data") from exc
    if any(op_id not in operation_ids for op_id, _ in setup.assignments):
        raise ValueError("Station assignment references an unknown operation")
    lo, hi = setup.machine_x_mm
    intervals = sorted(item.occupied_interval() for item in setup.stations)
    if any(a < lo - 1e-6 or b > hi + 1e-6 for a, b in intervals):
        raise ValueError("Stored station extends outside the machine")
    if any(c - b < setup.minimum_gap_mm - 1e-6 for (_, b), (c, _) in zip(intervals, intervals[1:])):
        raise ValueError("Stored stations violate the minimum gap")
    return setup
