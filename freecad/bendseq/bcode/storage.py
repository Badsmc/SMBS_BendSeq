"""Bounded canonical snapshots for both machine adapters."""
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile
import os

from .parser import LIMIT, loads
from .serializer import dumps


def migrate(program,session):
    """Upgrade a known, exact legacy geometry binding. Never reinterpret unknown versions."""
    from .generator import legacy_signature, signature, stable_number
    if len(program.geometry)!=64 or program.geometry!=legacy_signature(session):
        return program
    zone = next(iter(session.fold_state.bends.values())).bend_zone
    if (program.thickness is None or program.kfactor is None
            or stable_number(program.thickness)!=stable_number(zone.thickness_mm)
            or stable_number(program.kfactor)!=stable_number(zone.k_factor_ansi)):
        return program
    folding = "folding_brake" in program.options
    return replace(program,geometry=signature(session),operations=tuple(
        replace(op,collision="UNCHECKED",gauge_sample={},setup=op.setup if folding else {})
        for op in program.operations))


def write_program(path, program):
    path = Path(path)
    raw = dumps(program).encode("utf-8")
    if len(raw)>LIMIT:
        raise ValueError("B-Code > 4 MiB")
    loads(raw)
    if path.is_file() and path.stat().st_size==len(raw) and path.read_bytes()==raw:
        return path
    path.parent.mkdir(parents=True,exist_ok=True)
    file = NamedTemporaryFile(dir=path.parent,delete=False)
    try:
        with file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        os.replace(file.name,path)
    finally:
        Path(file.name).unlink(missing_ok=True)
    return path
