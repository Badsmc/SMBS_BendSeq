"""Small numeric review archive. Imported values never feed live clearance."""
from dataclasses import replace
from math import isfinite

VERSION = 1
FIELD = "review_history"


def valid(row):
    def number(x):
        return type(x) in (float,int) and 0<=x<=1e9 and isfinite(x)
    return (isinstance(row,dict) and set(row)=={"version","mode","samples","open","hits","gap","warnings"}
            and type(row["version"]) is int and row["version"]==VERSION
            and row["mode"] in ("quick","adaptive","extended","diagnostic")
            and all(type(row[k]) is int and number(row[k]) for k in ("samples","open","hits","warnings"))
            and (row["gap"] is None or number(row["gap"])))


def archive(path,*,samples=0,hits=0,warnings=0,mode=None):
    if path:
        mode = path.mode
        samples = path.samples
        hits += len(path.contacts)
        warnings += len(path.warnings)
    if not samples:
        return None
    gap = min((r.gap for r in path.witnesses.values()),default=None) if path else None
    row = dict(version=VERSION,mode=mode,samples=samples,hits=hits,gap=gap,
               warnings=warnings,open=path.open_intervals if path else 0)
    return row if valid(row) else None


def attach(program,records):
    """Never let an optional history crowd the actual program out of FCStd."""
    from .parser import LIMIT
    from .serializer import dumps
    if not records:
        return program
    ops = tuple(replace(op,setup=dict(op.setup,review_history=records[op.id]))
                if records.get(op.id) else op for op in program.operations)
    candidate = replace(program,operations=ops)
    if len(dumps(candidate).encode("utf-8"))>LIMIT:
        return program
    return candidate


def read(program):
    return {op.id:dict(op.setup[FIELD]) for op in program.operations if valid(op.setup.get(FIELD))}


def folding_archive(program,mode):
    if not getattr(mode,"reports",None):
        return program
    records = {}
    for key,report in mode.reports.items():
        path = getattr(report,"trajectory",None)
        # A forming collision can stop the run before the first transfer.
        generation = getattr(mode,"_review_generation",None)
        if not path and not (generation and generation[3] in ("extended","diagnostic")
                             and not generation[-1] and getattr(report,"status",None)=="COLLISION"):
            continue
        if report.status in ("TIME_LIMIT","CANCELLED","BLOCKED"):
            continue
        hits = sum(f.code in ("COLLISION","FRAME_CONTACT") and f.pose is not None for f in report.findings)
        warnings = sum(f.code not in ("COLLISION","FRAME_CONTACT") for f in report.findings)
        records[key] = archive(path,hits=hits,warnings=warnings,samples=report.samples,
                               mode=generation[3] if generation else None)
    return attach(program,records)
