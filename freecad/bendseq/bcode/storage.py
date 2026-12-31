"""Bounded canonical snapshots for both machine adapters."""
from pathlib import Path
from tempfile import NamedTemporaryFile
import os

from .parser import LIMIT, loads
from .serializer import dumps
from .migration import migrate  # public compatibility import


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
