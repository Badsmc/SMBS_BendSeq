"""Offline coordinates. No controller transport, motion or machine parameters."""
from .validator import require, AXES, number, label


def metadata(data, ids):
    require(isinstance(data, dict) and set(data) <= {"machine","material","axes"}
            and all(label(data.get(k,"")) for k in ("material","machine")), "MACHINE")
    rows = data.get("axes", {})
    require(isinstance(rows, dict) and set(rows) <= set(ids), "BEND · axes")
    for op, axes in rows.items():
        require(isinstance(axes, dict) and all(k in AXES and number(v) and (k != "FLIP" or v in (0, 1))
                    and (k not in ("X", "X1", "X2", "FORCE", "SPEED", "DWELL") or v >= 0)
                    for k,v in axes.items()), op)
        if set(axes) & {"X","R","Z1","Z2"}:
            require({"X","R"} <= set(axes) and axes["X"] > 0 and
                    ("Z2" not in axes or "Z1" in axes and axes["Z1"] < axes["Z2"]),
                    op+" · X / R / Z1 / Z2")
    return data


def gauge_axes(panel, index):
    op = panel.session.controller.operation_at(index).operation_id
    return getattr(panel, "_program_meta", {}).get("axes", {}).get(op, {})



def check_gauge(model, meta, ids):
    """Use one interpretation for imported B-Code and native FCStd restore."""
    if model is not None:
        require(not (set(model.positions) | set(model.surfaces)) - set(ids),
                "BACKGAUGE · unknown bend ID")
    for op, axes in meta.get("axes", {}).items():
        if "X" not in axes:
            continue
        require(model is not None and model.cad_geometry_enabled and
                model.z_min_mm <= axes["R"] <= model.z_max_mm,
                op + " · BACKGAUGE")
        if "Z1" in axes and model.fixed_spacing_mm:
            require("Z2" in axes and
                    abs(axes["Z2"]-axes["Z1"]-model.fixed_spacing_mm) < 1e-6,
                    op + " · Z1 / Z2")


def program_machine(program, *, default_gauge=None, part_label=None):
    """Resolve and validate metadata without changing a live workspace."""
    from dataclasses import replace
    from ..core.kinematics2d.backgauge_2d import BackgaugeModel2D
    ops = program.operations
    meta = metadata(dict(machine=program.machine, material=program.material,
                         axes={op.id: dict(op.axes) for op in ops if op.axes}),
                    (op.id for op in ops))
    try:
        # A generated geometry-bound program is authoritative, even when it
        # deliberately has no backgauge. Legacy handwritten files may use the
        # receiving workspace's machine to resolve explicit X/R annotations.
        model = (BackgaugeModel2D.from_dict(program.gauge) if program.gauge else
                 None if program.geometry else default_gauge)
        if model is not None and part_label is not None:
            model = replace(model, part_label=part_label)
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError("Invalid BACKGAUGE · " + str(exc)) from exc
    check_gauge(model, meta, {op.id for op in ops} | {op.bend for op in ops})
    return meta, model
