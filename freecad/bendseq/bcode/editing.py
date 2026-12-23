"""Changes to one B-Code record, independent of Qt and FreeCAD."""
from dataclasses import replace
from .machine_profiles import metadata
from .validator import number, require, validate


def decimal(text, name):
    if not text.strip():
        return None
    try:
        value = float(text.strip().replace(",", "."))
    except ValueError as exc:
        raise ValueError(name) from exc
    require(number(value), name)
    return value


def invalidate(program, start=0):
    # A changed operation may also change downstream poses and gauge samples.
    # The preceding, unchanged draft observations are still useful history.
    return replace(program, operations=program.operations[:start] + tuple(
        replace(op, collision="UNCHECKED", gauge_sample={}, setup={}) for op in program.operations[start:]))


def update(program, index, fields, layouts, material, machine):
    old = program.operations[index]
    op = replace(old, **fields)
    if op.station:
        layout = layouts[op.station]
        upper = layout.active("punch")[0]
        op = replace(op, punch=upper.tool, reverse=upper.reverse,
                     die=layout.active("die")[0].tool, length=None, die_length=None,
                     virtual=False, pinned=True, segments={})
    elif any(getattr(old,k) != getattr(op,k) for k in
             ("station","punch","die","length","die_length","virtual")):
        # Never reuse a previous tool's segment or stock evidence on another tool.
        op = replace(op, segments={})
        if not op.virtual:
            op = replace(op, length=None, die_length=None)
    if op == old and material == program.material and machine == program.machine:
        return program
    metadata({"axes":{op.id:op.axes}}, [op.id])
    rows = list(program.operations)
    rows[index] = op
    used = {s.station for s in rows}
    stations = tuple(s for name,s in layouts.items() if name in used)
    start = index if (material, machine, stations) == (program.material, program.machine, program.stations) else 0
    return validate(invalidate(replace(program, operations=tuple(rows),
                   stations=stations, material=material, machine=machine), start))


def move(program, index, delta):
    rows = list(program.operations)
    target = index + delta
    if not 0 <= target < len(rows):
        return program
    rows[target], rows[index] = rows[index], rows[target]
    return validate(invalidate(replace(program, operations=tuple(rows)), min(index, target)))
