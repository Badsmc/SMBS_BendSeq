"""Portable folding B-Code extension using the existing Program/Operation records.

The common SheetMetal geometry fingerprint and operation sequence are verified
at every import/reopen. Press tooling and press cycle fields are forbidden.
A saved setup is not current collision evidence.
"""
from ..bcode.model import Operation,Program
from ..bcode.generator import signature
from ..bcode.validator import require,number
from ..bcode.interpreter import prepare_timeline
from .profile import FoldingProfile
from .segments import FingerLayout,validate_layout
from .kinematics import bend_length
from .models.reference import neutral_reference_name

OPTION="folding_brake"
TOOLS="folding_tools"


def _tool_key(record):
    import hashlib,json
    raw=json.dumps(record,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _tool_records(program):
    from .tool_library import FingerTool
    rows=program.options.get(TOOLS,{})
    require(isinstance(rows,dict) and len(rows)<=128,"Invalid folding tool snapshots")
    for key,row in rows.items():
        require(isinstance(key,str) and key==_tool_key(row),"Folding tool snapshot checksum mismatch")
        FingerTool.from_record(row)
    return rows


def _layout(row,tools,virtual):
    require(isinstance(row,dict) and "tool" not in row,"Invalid folding B-Code layout")
    require("virtual" not in row,"Duplicate virtual tooling flag")
    row=dict(row,virtual=virtual)
    if "tool_ref" in row:
        ref=row.pop("tool_ref")
        require(isinstance(ref,str) and ref in tools,"Missing folding tool snapshot")
        row["tool"]=tools[ref]
    return FingerLayout.from_record(row)


def is_folding(program):
    return OPTION in program.options


def validate_extension(program):
    p=FoldingProfile.from_record(program.options[OPTION])
    require(set(program.options)<={OPTION,TOOLS} and not any((program.gauge,program.stations,
            program.clamps,program.cycle,program.tool_refs)), "Folding B-Code cannot contain press setup")
    require(bool(program.geometry) and program.thickness is not None and
            program.kfactor is not None and bool(program.machine),"Folding B-Code identity")
    tools=_tool_records(program)
    used=set()
    require(len({op.virtual for op in program.operations})<=1,"Mixed folding inventory modes")
    for op in program.operations:
        require(not any((op.punch,op.die,op.station,op.reverse,op.segments,op.axes,
                         op.gauge_sample,op.rear_frame,op.rotate,op.lock_rotation)) and
                op.length is None and op.die_length is None and op.collision=="UNCHECKED",
                op.id+" · folding B-Code cannot contain press tooling or evidence")
        settings = set(op.setup)-{"review_history"}
        require(settings <= {"bend_length_mm","folding_layout","folding_missing"} and
                len(settings)<=2 and
                number(op.setup.get("bend_length_mm")) and op.setup["bend_length_mm"]>0,
                op.id+" · folding bend length")
        if "folding_layout" in op.setup:
            row=op.setup["folding_layout"]
            validate_layout(p,_layout(row,tools,op.virtual),op.setup["bend_length_mm"])
            if "tool_ref" in row:used.add(row["tool_ref"])
        elif "folding_missing" in op.setup:
            ref=op.setup["folding_missing"]
            require(isinstance(ref,str) and (not ref or ref in tools) and not op.pinned,
                    op.id+" · invalid pending folding profile")
            if ref:used.add(ref)
    require(used==set(tools),"Unused folding tool snapshots")
    return program


def pending_tools(program):
    """Recover the chosen profile even when no row of segments fits."""
    from .tool_library import FingerTool
    tools=program.options.get(TOOLS,{})
    return {op.id:FingerTool.from_record(tools[ref]) if ref else None
            for op in program.operations if "folding_missing" in op.setup
            for ref in (op.setup["folding_missing"],)}


def generate(session,name,profile,layouts,*,virtual=False,pending=None):
    from ..bcode.validator import validate
    steps=tuple(session.controller.operation_steps)
    zone=next(iter(session.fold_state.bends.values())).bend_zone
    pending=pending or {}
    require(not (layouts.keys() & pending.keys()) and
            (layouts.keys() | pending.keys())<={op.operation_id for op in steps},"Invalid folding assignments")
    ops=[]
    tools={}
    for op in steps:
        length=bend_length(session,op.bend_id)
        setup={"bend_length_mm":length}
        layout=layouts.get(op.operation_id)
        if layout is not None:
            row=validate_layout(profile,layout,length).record()
            require(row.pop("virtual",False)==virtual,"Folding inventory mode changed")
            if "tool" in row:
                record=row.pop("tool");key=_tool_key(record)
                tools[key]=record;row["tool_ref"]=key
            setup["folding_layout"]=row
        elif op.operation_id in pending:
            tool=pending[op.operation_id]
            key=""
            if tool is not None:
                record=tool.record()
                key=_tool_key(record)
                tools[key]=record
            setup["folding_missing"]=key
        ops.append(Operation(op.operation_id,op.bend_id,op.target_angle_deg,stage=op.kind,
                             virtual=virtual,pinned=layout is not None,setup=setup))
    options={OPTION:profile.record()}
    if tools:options[TOOLS]=tools
    return validate(Program(tuple(ops),thickness=zone.thickness_mm,
                            kfactor=zone.k_factor_ansi,geometry=signature(session),
                            machine=neutral_reference_name(name,profile),options=options))


def bound(session,program):
    """Import only against the exact committed common geometry and timeline.
    No alternative folding copy of the sequence can silently diverge.
    """
    from ..bcode.validator import validate
    validate(program)
    require(is_folding(program),"Select a folding B-Code program")
    require(program.geometry==signature(session),"Folding program geometry changed")
    prepare_timeline(session,program)
    live=tuple((s.operation_id,s.bend_id,s.target_angle_deg,s.kind)
               for s in session.controller.operation_steps)
    saved=tuple((s.id,s.bend,s.angle,s.stage) for s in program.operations)
    require(live==saved,"Folding program sequence changed")
    p=FoldingProfile.from_record(program.options[OPTION])
    layouts={}
    tools=_tool_records(program)
    for op in program.operations:
        length=bend_length(session,op.bend)
        require(abs(length-op.setup["bend_length_mm"])<1e-6,op.id+" · folding bend length changed")
        if "folding_layout" in op.setup:
            layouts[op.id]=validate_layout(p,_layout(op.setup["folding_layout"],tools,op.virtual),length)
    return p,layouts

def rebase(session,program):
    """Reuse only assignments from unchanged operations on the same geometry."""
    from ..bcode.validator import validate
    validate(program)
    require(is_folding(program) and program.geometry==signature(session),
            "Folding program geometry changed")
    p=FoldingProfile.from_record(program.options[OPTION])
    tools=_tool_records(program)
    previous={op.id:op for op in program.operations}
    missing=pending_tools(program)
    pending={}
    layouts={}
    for step in session.controller.operation_steps:
        old=previous.get(step.operation_id)
        if old is None or (old.bend,old.angle,old.stage)!=(step.bend_id,step.target_angle_deg,step.kind):
            continue
        if old.id in missing:
            pending[old.id]=missing[old.id]
        if "folding_layout" not in old.setup:
            continue
        length=bend_length(session,step.bend_id)
        if abs(length-old.setup["bend_length_mm"])<1e-6:
            layouts[step.operation_id]=validate_layout(
                p,_layout(old.setup["folding_layout"],tools,old.virtual),length)
    return generate(session,program.machine,p,layouts,virtual=any(op.virtual for op in program.operations),pending=pending)
