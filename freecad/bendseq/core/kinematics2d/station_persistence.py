"""Strict optional station layout serialization for existing FCStd snapshots."""
from dataclasses import asdict
from math import isfinite
from .bending_stations import BendingStation, StationLimits, StationSetup


def station_draft_to_dict(setup):
    return None if setup is None else asdict(setup)


def station_draft_from_dict(data, operation_ids):
    if data is None:
        return None
    def number(v):
        return type(v) in (int,float) and isfinite(v)
    def seq(v):
        return isinstance(v,(list,tuple))
    def text(v):
        return isinstance(v,str) and bool(v.strip())
    if not isinstance(data,dict) or set(data)!={"machine_x_mm","stations","minimum_gap_mm","assignments"}:
        raise ValueError("Invalid station draft fields")
    bounds, gap, rows, assignments = (data[k] for k in ("machine_x_mm","minimum_gap_mm","stations","assignments"))
    if (not seq(bounds) or len(bounds)!=2 or not all(map(number,bounds)) or not number(gap)
            or not seq(rows) or len(rows)>100 or not seq(assignments)):
        raise ValueError("Invalid station draft dimensions")
    stations=[]
    for row in rows:
        if not isinstance(row,dict) or set(row)!=set(BendingStation.__dataclass_fields__):
            raise ValueError("Invalid station record")
        if (any(not text(row[k]) for k in ("station_id","name","punch_id","die_id","color"))
                or not number(row["x_mm"]) or type(row["enabled"]) is not bool
                or type(row["punch_reversed"]) is not bool):
            raise ValueError("Invalid station identity")
        for key in ("punch_spans","die_spans"):
            if (not seq(row[key]) or not row[key] or len(row[key])>1000
                    or any(not seq(s) or len(s)!=2 or not all(map(number,s)) for s in row[key])):
                raise ValueError("Invalid station segment intervals")
        limits=row["limits"]
        if (not isinstance(limits,dict) or set(limits)!=set(StationLimits.__dataclass_fields__)
                or any(v is not None and not number(v) for v in limits.values())):
            raise ValueError("Invalid station limits")
        stations.append(BendingStation(**{**row,"limits":StationLimits(**limits)}))
    known=set(operation_ids)
    if any(not seq(a) or len(a)!=2 or not all(map(text,a)) or a[0] not in known for a in assignments):
        raise ValueError("Station draft contains obsolete operation assignment")
    setup=StationSetup(tuple(bounds),tuple(stations),gap,tuple(tuple(a) for a in assignments))
    # Independently enforce geometric bounds and gap; stock and clamps are
    # checked against the live library before physical preview/check.
    ranges=sorted(s.occupied_interval() for s in setup.stations)
    if any(lo<bounds[0]-1e-6 or hi>bounds[1]+1e-6 for lo,hi in ranges):
        raise ValueError("Station outside machine bounds")
    if any(b[0]-a[1]<gap-1e-6 for a,b in zip(ranges,ranges[1:])):
        raise ValueError("Station overlap or insufficient gap")
    return setup


def encode_station_setup(setup, *, operation_ids=()):
    """Versioned template/FCStd format. A template deliberately omits assignments."""
    allowed=set(operation_ids)
    result=station_draft_to_dict(setup)
    result["assignments"]=[a for a in result["assignments"] if a[0] in allowed]
    return {"version":1,**result}


def decode_station_setup(payload, *, operation_ids=()):
    if not isinstance(payload,dict) or type(payload.get("version")) is not int or payload["version"]!=1:
        raise ValueError("Unsupported station layout version")
    return station_draft_from_dict({k:v for k,v in payload.items() if k!="version"},operation_ids)


def decode_project_stations(tooling, operation_ids):
    old=station_draft_from_dict(tooling.get("station_draft"),operation_ids)
    if "station_setup" not in tooling:
        return old
    new=decode_station_setup(tooling["station_setup"],operation_ids=operation_ids)
    if old is not None and old!=new:
        raise ValueError("Conflicting station layouts in project")
    return new
