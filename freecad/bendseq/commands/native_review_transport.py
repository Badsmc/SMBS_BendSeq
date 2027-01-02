"""Private BRep transport and process lifetime helpers for CNC reviews."""
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys

MAX_SHAPE_BYTES=16*1024*1024
MAX_TOTAL_BYTES=128*1024*1024
MAX_JSON_BYTES=32*1024*1024

class Unavailable(RuntimeError):
    """No parallel evidence can be published; fall back to original serial."""


def _json(x):return json.dumps(x,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":")).encode()
def _digest(p):
    h=sha256()
    with Path(p).open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""):h.update(b)
    return h.hexdigest()
def _read(p):
    if p.stat().st_size>MAX_JSON_BYTES:raise Unavailable("Oversized worker metadata")
    return json.loads(p.read_bytes())
def _write(p,data):
    b=_json(data)
    if len(b)>MAX_JSON_BYTES:raise Unavailable("Oversized worker metadata")
    tmp=p.with_suffix(".tmp");tmp.write_bytes(b);os.replace(tmp,p)
def _size(p):
    total=sum(x.stat().st_size for x in p.rglob("*") if x.is_file())
    if total>MAX_TOTAL_BYTES:raise Unavailable("Native snapshot exceeds budget")
    return total


def _guard(*, owner=False):
    import FreeCAD,Part
    if (sys.platform not in ("linux","win32","darwin") or (FreeCAD.GuiUp and not owner) or not hasattr(Part.Shape,"exportBinary")
            or not hasattr(Part.Shape,"importBinary") or not getattr(Part,"OCC_VERSION",None)
            or (not owner and not re.fullmatch(r"python(?:\d+(?:\.\d+)?)?(?:\.exe)?",Path(sys.executable).resolve().name,re.IGNORECASE))):
        raise Unavailable("Requires matching native FreeCAD/Python")


def _runtime():
    import FreeCAD,Part
    root=Path(__file__).resolve().parents[1]
    h=sha256()
    for path in sorted(root.rglob("*.py")):
        h.update(str(path.relative_to(root)).encode());h.update(path.read_bytes())
    return dict(python=sys.version,architecture=platform.machine(),platform=sys.platform,
                freecad=list(FreeCAD.Version()),occ=Part.OCC_VERSION,
                freecad_binary=_digest(Path(FreeCAD.__file__).resolve()),
                part_binary=_digest(Path(Part.__file__).resolve()),code=h.hexdigest())


def shape_signature(shape):
    if shape.isNull() or not shape.isValid():raise Unavailable("Invalid native snapshot shape")
    b=shape.BoundBox
    return dict(kind=shape.ShapeType,orientation=shape.Orientation,closed=shape.isClosed(),
                volume=float(shape.Volume),area=float(shape.Area),
                bounds=[getattr(b,k) for k in ("XMin","YMin","ZMin","XMax","YMax","ZMax")],
                vertices=[list(v.Point) for v in shape.Vertexes],
                counts=[len(getattr(shape,k)) for k in ("Edges","Wires","Faces","Shells","Solids")])


def _save_shape(shape,folder,name):
    if shape is None:return None
    p=folder/f"{name}.bin";shape.exportBinary(str(p))
    if p.stat().st_size>MAX_SHAPE_BYTES:raise Unavailable("Native shape exceeds budget")
    _size(folder)
    return dict(file=p.name,sha256=_digest(p),signature=shape_signature(shape))


def _load_shape(row,folder):
    import Part
    if row is None:return None
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.bin",row["file"]):raise Unavailable("Invalid native path")
    p=folder/row["file"]
    if p.stat().st_size>MAX_SHAPE_BYTES or _digest(p)!=row["sha256"]:raise Unavailable("Native digest mismatch")
    s=Part.Shape();s.importBinary(str(p))
    if shape_signature(s)!=row["signature"]:raise Unavailable("Native binary changed geometry")
    kind=s.ShapeType
    if kind == "Face":
        constructor=getattr(Part,kind,None)
        if constructor is not None:
            s=constructor(s)
            if shape_signature(s)!=row["signature"]:raise Unavailable("Native cast changed geometry")
    return s


def _stop(process):
    """Stop only a process created by this review, and always reap it."""
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
    except OSError:
        pass
    try:
        process.wait(timeout=.5)
    except subprocess.TimeoutExpired:
        try:
            if os.name == "posix":
                os.killpg(process.pid,signal.SIGKILL)
            else:
                process.kill()
        except OSError:
            pass
        process.wait()
