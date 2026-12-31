"""Lossless 1.0 upgrades shared by file, editor, interpreter and FCStd.

Fields introduced in successive 1.0 writers (setup, clamps, cycle, options,
tool_refs) default in the record constructors. Never infer a missing CAD
fingerprint from the receiving machine's catalogue or restore a live pass.
"""
from dataclasses import replace
from math import dist
import re

from .generator import signature, legacy_signature, stable_number
from .validator import require, validate


def normalize(program):
    """Upgrade the legacy folding profile even when no part is open."""
    if "folding_brake" not in program.options:
        return program
    from ..folding_brake.profile import FoldingProfile
    from ..folding_brake.models.reference import neutral_reference_name
    source = program.options["folding_brake"]
    profile = FoldingProfile.from_record(source)
    record = profile.record()
    name = neutral_reference_name(program.machine, profile)
    if record == source and name == program.machine:
        return program
    return replace(program, machine=name, options=dict(program.options, folding_brake=record))


def matches_legacy(session, binding):
    if not re.fullmatch(r"[0-9a-f]{64}", binding):
        return False
    if legacy_signature(session) == binding:
        return True
    # Compact imports originally hashed the raw rings, including their start
    # points and winding. Never drop holes to match a pre-cutout writer.
    return (getattr(getattr(session, "unfold_data", None), "compact", False)
            and legacy_signature(session, canonical_rings=False) == binding)


def _verify_native_samples(program, session):
    """Only after the independent native manifest has already matched."""
    meshes = getattr(getattr(session, "unfold_data", None), "panel_meshes", {})
    require(not any(len(rings) > 1 for _, rings in meshes.values()), "GEOMETRY")
    require(program.thickness is not None and program.kfactor is not None, "GEOMETRY")
    for op in program.operations:
        bend = session.fold_state.bends.get(op.bend)
        require(bend is not None, "GEOMETRY")
        zone = bend.bend_zone
        sample = op.setup
        try:
            axis = tuple(tuple(map(stable_number, p)) for p in sample["axis_mm"])
            actual = tuple(tuple(map(stable_number, p)) for p in bend.axis_xyz)
            require(axis == actual and all(stable_number(sample[key]) == stable_number(value)
                    for key, value in (("length_mm", dist(*bend.axis_xyz)),
                                       ("radius_mm", zone.inner_radius_mm),
                                       ("kfactor", zone.k_factor_ansi),
                                       ("allowance_mm", zone.bend_allowance_mm))), "GEOMETRY")
        except (KeyError, TypeError, OverflowError) as exc:
            raise ValueError("GEOMETRY") from exc


def migrate(program, session, *, validated_native_geometry=False):
    program = normalize(validate(program))
    if not re.fullmatch(r"[0-9a-f]{64}", program.geometry):
        return program
    if not matches_legacy(session, program.geometry):
        if not validated_native_geometry:
            return program
        _verify_native_samples(program, session)
    zone = next(iter(session.fold_state.bends.values())).bend_zone
    if (program.thickness is None or program.kfactor is None
            or stable_number(program.thickness) != stable_number(zone.thickness_mm)
            or stable_number(program.kfactor) != stable_number(zone.k_factor_ansi)):
        return program
    folding = "folding_brake" in program.options
    steps = tuple(replace(op, collision="UNCHECKED", gauge_sample={},
                          setup=op.setup if folding else {}) for op in program.operations)
    return validate(replace(program, geometry=signature(session), operations=steps))
