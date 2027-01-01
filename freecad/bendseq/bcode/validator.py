"""Strict portable checks. A successful parse never certifies a setup."""
from math import isfinite

AXES = ("X", "R", "Z1", "Z2", "X1", "X2", "Y1", "Y2", "FORCE",
        "SPEED", "DWELL", "CROWNING", "FLIP")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def number(n):
    return type(n) in (float, int) and abs(n) <= 1e9 and isfinite(n)


def label(s):
    return isinstance(s, str) and len(s) <= 512 and all(c.isprintable() or c=="\u00a0" for c in s)


def station(layout):
    require(label(layout.name) and layout.name.strip() and number(layout.origin), "STATION")
    require(0 < len(layout.clamps) <= 512 and all(map(number, layout.clamps))
            and tuple(sorted(set(layout.clamps))) == layout.clamps, "CLAMPS")
    require(0 < len(layout.pieces) <= 512, "SEGMENTS")
    for p in layout.pieces:
        require(p.kind in ("punch", "die") and label(p.tool) and p.tool and
                all(map(number, (p.x,p.length,p.cut,p.low,p.high))) and
                0 < p.length <= 10000 and type(p.reverse) is bool, "SEGMENTS")
        require(not p.reverse or p.kind == "punch", "REVERSE")
        require(isinstance(p.side,str), "SEGMENTS · side")
        if p.side:
            require(p.kind == "punch" and p.side in ("left","right") and 0 < p.cut < p.length
                    and 0 < p.low < p.high, "Unmeasured horn cutout")
        else:
            require(not (p.cut or p.low or p.high), "Invalid relief")
    for kind in ("punch","die"):
        row = layout.row(kind)
        require(all(a.span[1] <= b.span[0]+1e-6 for a,b in zip(row,row[1:])),
                f"{layout.name} · {kind} · overlapping sections")
        layout.active(kind)


def tool_references(refs):
    from .tool_references import FORMAT, KINDS
    require(isinstance(refs, dict) and set(refs) <= set(KINDS), "TOOL_REFS")

    def checksum(value, optional=False):
        return isinstance(value, str) and ((optional and not value) or
               (len(value) == 64 and all(c in "0123456789abcdef" for c in value)))

    for kind, table in refs.items():
        require(isinstance(table, dict) and len(table) <= 8192, "TOOL_REFS · " + kind)
        for key, row in table.items():
            require(label(key) and key and isinstance(row, dict) and
                    set(row) - {"catalogue_sha256"} == {"binding", "id", "name", "profile_sha256", "cad_sha256", "stock_sha256"}
                    and row["binding"] == FORMAT and row["id"] == key and label(row["name"])
                    and checksum(row["profile_sha256"]) and checksum(row["cad_sha256"], True)
                    and checksum(row["stock_sha256"], True)
                    and checksum(row.get("catalogue_sha256", ""), True), "TOOL_REFS · " + str(key))


def validate(program):
    require(program.units == "MM" and program.version == "1.0", "UNITS MM · B-CODE 1.0")
    require(all(map(label, (program.geometry,program.material,program.machine))), "HEADER")
    require(program.thickness is None or number(program.thickness) and program.thickness > 0, "THICKNESS")
    require(program.kfactor is None or number(program.kfactor) and 0 <= program.kfactor <= 1, "KFACTOR")
    require(isinstance(program.gauge,dict) and len(program.stations) <= 512, "BACKGAUGE / STATION")
    require(isinstance(program.clamps,dict) and isinstance(program.cycle,dict), "CLAMPS / CYCLE")
    options = program.options
    require(isinstance(options, dict) and set(options) <= {"operation_weights", "retract_warning", "folding_brake", "folding_tools"}
            and ("folding_tools" not in options or "folding_brake" in options)
            and type(options.get("retract_warning", False)) is bool, "OPTIONS")
    weights = options.get("operation_weights", {})
    require(isinstance(weights, dict) and
            all(label(k) and number(v) and 0 <= v <= 100000 for k, v in weights.items())
            and weights.get("rotation_deadband_deg", 0) < 180, "OPTIONS · operation_weights")
    tool_references(program.tool_refs)
    names = set()
    layouts = {}
    for layout in program.stations:
        station(layout)
        require(layout.name not in names, "Duplicate STATION")
        names.add(layout.name)
        layouts[layout.name] = layout
    require(0 < len(program.operations) <= 4096, "BEND")
    seen, previous, closed = set(), {}, set()
    for op in program.operations:
        require(all(map(label, (op.id,op.bend,op.punch,op.die,op.station,op.collision)))
                and op.id and op.bend and op.id not in seen, "Invalid or duplicate BEND")
        seen.add(op.id)
        require(op.stage in ("SINGLE","PREBEND","FINISH") and op.bend not in closed and
                (op.stage != "FINISH" or op.bend in previous) and
                (op.stage != "SINGLE" or op.bend not in previous), op.id + " · STAGE")
        prev = previous.get(op.bend,0)
        require(number(op.angle) and abs(prev)<abs(op.angle)<=180 and prev*op.angle>=0, op.id+" · ANGLE")
        previous[op.bend] = op.angle
        if op.stage != "PREBEND":
            closed.add(op.bend)
        require(type(op.rotate) is int and op.rotate in (0,180) and
                all(type(v) is bool for v in (op.pinned,op.virtual,op.reverse,op.lock_rotation,op.rear_frame)),
                op.id + " · ROTATE")
        require(not op.rear_frame or op.lock_rotation, op.id + " · REAR_FRAME requires LOCK_ROTATION")
        require(bool(op.punch)==bool(op.die) and (not op.station or op.station in names), op.id+" · TOOL")
        require(all(v is None or number(v) and v>0 for v in (op.length,op.die_length)), "TOOL_LENGTH")
        require(not op.station or (not op.segments and op.length is None and op.die_length is None),
                "Conflicting STATION / SEGMENTS")
        if op.station and op.punch:
            layout = layouts[op.station]
            upper, lower = layout.active("punch")[0], layout.active("die")[0]
            require((op.punch, op.die, op.reverse) == (upper.tool, lower.tool, upper.reverse),
                    op.id + " · STATION active tooling")
        require(isinstance(op.segments,dict) and set(op.segments)<= {"punch_layout","supported_stock"}
                and isinstance(op.axes,dict), "SEGMENTS")
        require(len(op.segments)<=1 and all(isinstance(s,dict) for s in op.segments.values()), "SEGMENTS")
        require(isinstance(op.setup,dict), "SETUP_SAMPLE")
        if "review_history" in op.setup:
            from .review_history import valid
            require(valid(op.setup["review_history"]), op.id+" · review_history")
        require(isinstance(op.gauge_sample, dict) and
                all(k in ("X","R","Z1","Z2") and number(v) for k,v in op.gauge_sample.items()), "GAUGE_SAMPLE")
        for key,v in op.axes.items():
            require(key in AXES and number(v) and (key!="FLIP" or v in (0,1))
                    and (key not in ("X","X1","X2","FORCE","SPEED","DWELL") or v>=0), op.id+" · "+str(key))
    require(closed == set(previous), "Missing FINISH")
    require(names == {op.station for op in program.operations if op.station}, "Unused STATION")
    if "folding_brake" in options:
        from ..folding_brake.program import validate_extension
        validate_extension(program)
    return program
