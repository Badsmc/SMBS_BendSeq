"""B-Code 1.0 text and lossless JSON use the same validated records."""
import json
from .validator import validate

HEADER = {"VERSION":"version","UNITS":"units","MACHINE":"machine","MATERIAL":"material",
          "THICKNESS":"thickness","KFACTOR":"kfactor","GEOMETRY":"geometry","BACKGAUGE":"gauge","CLAMPS":"clamps","CYCLE":"cycle",
          "OPTIONS":"options", "TOOL_REFS":"tool_refs"}
FIELDS = {"LINE":"bend","STAGE":"stage","ANGLE":"angle","ROTATE":"rotate","PUNCH":"punch",
          "DIE":"die","REVERSE":"reverse","STATION":"station","TOOL_LENGTH":"length",
          "DIE_LENGTH":"die_length","PINNED":"pinned","VIRTUAL":"virtual","SEGMENTS":"segments",
          "GAUGE_SAMPLE":"gauge_sample", "LOCK_ROTATION":"lock_rotation","REAR_FRAME":"rear_frame","COLLISION":"collision","SETUP_SAMPLE":"setup"}


def to_json(program):
    return json.dumps(validate(program).to_dict(), ensure_ascii=False, allow_nan=False, indent=2)


def _line(key, value):
    if isinstance(value,str) and value and value.strip()==value and not any(c in value for c in ' "\\;{}[]'):
        return key+" "+value
    return key+" "+json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(",",":"))


def dumps(program):
    validate(program)
    lines = ["; BendSeq B-Code · OFFLINE"]
    for key, name in HEADER.items():
        value = getattr(program,name)
        if value is not None and value != "" and value != {}:
            lines.append(_line(key,value))
    for station in program.stations:
        lines.append(_line("LAYOUT", station.to_dict()))
    for op in program.operations:
        lines.extend(("",_line("BEND",op.id)))
        for key,name in FIELDS.items():
            value = getattr(op,name)
            if value is not None and value != "" and value != {}:
                lines.append(_line(key,value))
        lines.extend(_line(k,v) for k,v in op.axes.items())
        lines.append("END_BEND")
    return "\n".join((*lines,"END_PROGRAM",""))
