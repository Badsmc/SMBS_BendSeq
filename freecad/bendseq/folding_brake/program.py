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
from .models.xws070 import neutral_reference_name

OPTION="folding_brake"


def is_folding(program):
    return OPTION in program.options


def validate_extension(program):
    p=FoldingProfile.from_record(program.options[OPTION])
    require(set(program.options)=={OPTION} and not any((program.gauge,program.stations,
            program.clamps,program.cycle,program.tool_refs)), "Folding B-Code cannot contain press setup")
    require(bool(program.geometry) and program.thickness is not None and
            program.kfactor is not None and bool(program.machine),"Folding B-Code identity")
    for op in program.operations:
        require(not any((op.punch,op.die,op.station,op.reverse,op.segments,op.axes,
                         op.gauge_sample,op.rear_frame,op.rotate,op.lock_rotation,op.virtual)) and
                op.length is None and op.die_length is None and op.collision=="UNCHECKED",
                op.id+" · folding B-Code cannot contain press tooling or evidence")
        require(set(op.setup) <= {"bend_length_mm","folding_layout"} and
                number(op.setup.get("bend_length_mm")) and op.setup["bend_length_mm"]>0,
                op.id+" · folding bend length")
        if "folding_layout" in op.setup:
            validate_layout(p,FingerLayout.from_record(op.setup["folding_layout"]),op.setup["bend_length_mm"])
    return program


def generate(session,name,profile,layouts,material):
    from ..bcode.validator import validate
    steps=tuple(session.controller.operation_steps)
    zone=next(iter(session.fold_state.bends.values())).bend_zone
    require(set(layouts)<={op.operation_id for op in steps},"Unknown folding operation")
    ops=[]
    for op in steps:
        length=bend_length(session,op.bend_id)
        setup={"bend_length_mm":length}
        layout=layouts.get(op.operation_id)
        if layout is not None:
            setup["folding_layout"]=validate_layout(profile,layout,length).record()
        ops.append(Operation(op.operation_id,op.bend_id,op.target_angle_deg,stage=op.kind,
                             virtual=False,pinned=layout is not None,setup=setup))
    return validate(Program(tuple(ops),material=material,thickness=zone.thickness_mm,
                            kfactor=zone.k_factor_ansi,geometry=signature(session),
                            machine=neutral_reference_name(name,profile),options={OPTION:profile.record()}))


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
    for op in program.operations:
        length=bend_length(session,op.bend)
        require(abs(length-op.setup["bend_length_mm"])<1e-6,op.id+" · folding bend length changed")
        if "folding_layout" in op.setup:
            layouts[op.id]=validate_layout(p,FingerLayout.from_record(op.setup["folding_layout"]),length)
    return p,layouts

def rebase(session,program):
    """Reuse only assignments from unchanged operations on the same geometry."""
    from ..bcode.validator import validate
    validate(program)
    require(is_folding(program) and program.geometry==signature(session),
            "Folding program geometry changed")
    p=FoldingProfile.from_record(program.options[OPTION])
    previous={op.id:op for op in program.operations}
    layouts={}
    for step in session.controller.operation_steps:
        old=previous.get(step.operation_id)
        if old is None or (old.bend,old.angle,old.stage)!=(step.bend_id,step.target_angle_deg,step.kind):
            continue
        if "folding_layout" not in old.setup:
            continue
        length=bend_length(session,step.bend_id)
        if abs(length-old.setup["bend_length_mm"])<1e-6:
            layouts[step.operation_id]=validate_layout(
                p,FingerLayout.from_record(old.setup["folding_layout"]),length)
    return generate(session,program.machine,p,layouts,program.material)
