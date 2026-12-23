"""Resolve a portable program against the current offline machine."""
from dataclasses import asdict
from .validator import require


def machine_settings(panel):
    from ..core.geometry_backend.io.clamp_validator import ClampConfig
    from ..core.kinematics2d.press_cycle import CycleConfig
    config = getattr(panel,"cycle_config",None)
    cycle = {}
    if isinstance(config,CycleConfig):
        cycle = dict(asdict(config), execution_mode=panel.execution_mode.value,
                     simulation_mode=config.simulation_mode.value)
    clamps = getattr(panel,"_virtual_clamps",lambda:None)()
    return cycle, clamps if isinstance(clamps,ClampConfig) else None


def resolve_settings(program):
    from ..core.geometry_backend.io.clamp_validator import ClampConfig, ClampValidatorError
    from ..core.kinematics2d.press_cycle import CycleConfig, CycleExecutionMode, CycleSimulationMode, PressCycleError
    clamps = mode = config = None
    try:
        if program.clamps:
            clamps = ClampConfig.from_dict(program.clamps)
            require(0 <= clamps.clamp_count <= 512 and len(clamps.positions_mm)<=512,"CLAMPS")
        if program.cycle:
            values = dict(program.cycle)
            mode = CycleExecutionMode(values.pop("execution_mode"))
            values["simulation_mode"] = CycleSimulationMode(values["simulation_mode"])
            config = CycleConfig(**values)
    except (ClampValidatorError,PressCycleError,TypeError,KeyError,AttributeError) as exc:
        raise ValueError(f"B-Code · {exc}") from exc
    return clamps,mode,config


def bind(panel,cycle):
    """Compile once on Play, reuse native tooling instead of reopening CAD files per frame."""
    from .workspace import bindings
    program, tools = bindings(panel, verify_proof=True)
    from .tool_references import verify_live
    verify_live(program, tools, panel.tooling_setup)
    ops = program.operations
    require([op.step() for op in ops] == list(panel.session.controller.operation_snapshot()),
            "B-Code · timeline")
    cycle.loading_orientation_by_bend = {op.id:bool(op.rotate) for op in ops}
    cycle.bind_operation_tools({op.id:tools[op.id] for op in ops if op.id in tools})
    cycle.bcode_program = program
    return program


def playback_gauge(panel,index):
    """Reuse only a locally resolved Play snapshot for this exact step."""
    cycle = getattr(panel,"press_cycle",None)
    program = getattr(cycle,"bcode_program",None)
    if program is None or not getattr(panel,"playing",False):
        return None
    ctrl = panel.session.controller
    if cycle.sequence is not ctrl or not 0 <= index < len(program.operations):
        return None
    op = program.operations[index]
    if op.step()!=ctrl.operation_at(index).to_dict() or not op.gauge_sample:
        return None
    sample = op.gauge_sample
    stations = tuple(sample[k] for k in ("Z1","Z2") if k in sample)
    if not stations:
        return None
    from ..core.kinematics2d.backgauge_2d import BackgaugePosition2D
    return (BackgaugePosition2D(sample["X"],sample["R"]),op.setup.get("gauge_note","")),stations


def prepare_playback(panel,cycle):
    from .checkpoint import checkpoint
    cycle.bcode_program = None
    try:
        program = bind(panel,cycle)
    except (ValueError,TypeError,RuntimeError,OSError) as exc:
        panel._stop_timer()
        from ..ui.localization import tr_message
        panel.status.setText("B-Code · "+tr_message(exc))
        return False
    checkpoint(panel,program)
    return True
