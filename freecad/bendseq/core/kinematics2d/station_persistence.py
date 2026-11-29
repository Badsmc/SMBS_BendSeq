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
