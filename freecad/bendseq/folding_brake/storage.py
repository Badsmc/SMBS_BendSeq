"""Machine-specific B-Code snapshot on the source Unfold in the same FCStd.

Shared geometry and order are authoritative in the active BendSeq session.
The profile/segments are a machine-specific scenario, not a second part.
No portably unsafe pickle, external document mutation, or automatic overwrite.
"""
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
import os

from ..bcode.parser import loads,LIMIT
from ..bcode.serializer import dumps
from .program import bound

PROP="BendSeqFoldingBCode"
CHECKSUM="BendSeqFoldingSHA256"


def read(obj,session,*,allow_rebase=False):
    props=set(obj.PropertiesList)
    if PROP not in props and CHECKSUM not in props:
        return None
    if not {PROP,CHECKSUM}<=props:
        raise ValueError("Incomplete embedded folding program")
    if any(obj.getTypeIdOfProperty(key)!="App::PropertyString" for key in (PROP,CHECKSUM)):
        raise ValueError("Invalid embedded folding properties")
    data=str(getattr(obj,PROP))
    digest=str(getattr(obj,CHECKSUM))
    if not data and not digest:
        return None
    raw=data.encode("utf-8")
    if len(raw)>LIMIT or sha256(raw).hexdigest()!=digest:
        raise ValueError("Embedded folding program checksum mismatch")
    program=loads(raw)
    try:
        bound(session,program)
    except ValueError:
        if not allow_rebase:raise
        from .program import rebase
        return rebase(session,program)
    return program


def stage(obj,session,program):
    bound(session,program)
    raw=dumps(program)
    encoded=raw.encode("utf-8")
    if len(encoded)>LIMIT:
        raise ValueError("Folding B-Code exceeds limit")
    doc=obj.Document
    if doc is None or doc.getObject(obj.Name)!=obj:
        raise ValueError("Folding source document changed")
    digest=sha256(encoded).hexdigest()
    if ({PROP,CHECKSUM} <= set(obj.PropertiesList)
            and all(obj.getTypeIdOfProperty(key)=="App::PropertyString" for key in (PROP,CHECKSUM))
            and str(getattr(obj,PROP))==raw and str(getattr(obj,CHECKSUM))==digest):
        return  # unchanged verified snapshot: do not dirty the FCStd
    doc.openTransaction("BendSeq folding program")
    try:
        for key in (PROP,CHECKSUM):
            if key not in obj.PropertiesList:
                obj.addProperty("App::PropertyString",key,"BendSeq",
                                "Offline folding brake B-Code snapshot")
            if obj.getTypeIdOfProperty(key)!="App::PropertyString":
                raise ValueError("Invalid embedded folding properties")
        setattr(obj,PROP,raw)
        setattr(obj,CHECKSUM,digest)
        if read(obj,session)!=program:
            # JSON tuples/lists normalize on parse: compare canonical text.
            if dumps(read(obj,session))!=raw:
                raise ValueError("Folding B-Code verification failed")
        doc.commitTransaction()
    except Exception:
        doc.abortTransaction()
        raise


def export_file(path,program):
    path=Path(path)
    raw=dumps(program).encode("utf-8")
    if len(raw)>LIMIT:raise ValueError("Folding B-Code exceeds limit")
    tmp=None
    try:
        with NamedTemporaryFile(dir=path.parent,delete=False) as f:
            tmp=f.name;f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if tmp and os.path.exists(tmp):os.unlink(tmp)


def import_file(path,session):
    with open(path,"rb") as f:raw=f.read(LIMIT+1)
    program=loads(raw)
    bound(session,program)
    return program
