"""Machine-specific B-Code snapshot on the source Unfold in the same FCStd.

Shared geometry and order are authoritative in the active BendSeq session.
The profile/segments are a machine-specific scenario, not a second part.
No portably unsafe pickle, external document mutation, or automatic overwrite.
"""
from hashlib import sha256
import re
import json
import os
from tempfile import NamedTemporaryFile
from pathlib import Path
from ..bcode.storage import migrate, write_program

from ..bcode.parser import loads,LIMIT
from ..bcode.serializer import dumps
from .program import bound, is_folding, rebase

PROP="BendSeqFoldingBCode"
CHECKSUM="BendSeqFoldingSHA256"


def revision(obj):
    """Revision of the separate folding attachment; None denotes damage."""
    if obj is None:
        return None
    try:
        props=set(obj.PropertiesList)
        if PROP not in props and CHECKSUM not in props:
            return ""
        if not {PROP,CHECKSUM}<=props:
            return None
        if any(obj.getTypeIdOfProperty(key)!="App::PropertyString" for key in (PROP,CHECKSUM)):
            return None
        data=str(getattr(obj,PROP))
        digest=str(getattr(obj,CHECKSUM))
        if not data and not digest:
            return ""
        raw=data.encode("utf-8")
        if len(raw)<=LIMIT and re.fullmatch(r"[a-f0-9]{64}",digest) and sha256(raw).hexdigest()==digest:
            return digest
    except (AttributeError,RuntimeError,ReferenceError,TypeError,UnicodeError):
        pass
    return None


def read(obj,session,*,allow_rebase=False):
    digest=revision(obj)
    if digest is None:
        raise ValueError("Embedded folding program checksum mismatch")
    if not digest:
        return None
    program=migrate(loads(str(getattr(obj,PROP))),session)
    try:
        bound(session,program)
    except ValueError:
        if not allow_rebase:raise
        return rebase(session,program)
    return program


def recovery_program(obj,session,record):
    """Use a local draft only over the exact valid saved folding revision."""
    if (not isinstance(record,dict) or set(record)!={"base","bcode"}
            or not isinstance(record["base"],str)
            or revision(obj)!=record["base"] or not isinstance(record["bcode"],str)):
        return None
    # Validate the base as a folding program too. A corrupted native
    # attachment must not be overwritten as a side effect of recovery.
    if record["base"]:
        read(obj,session,allow_rebase=True)
    program=migrate(loads(record["bcode"]),session)
    try:
        bound(session,program)
    except ValueError:
        program=rebase(session,program)
    return program


def recovery_snapshot(obj,session,base,pending=None):
    """Capture a staged folding edit, distinct from the native CNC B-Code."""
    current=revision(obj)
    if current is None or base is None:
        return None
    if current!=base:
        program=read(obj,session,allow_rebase=True)
        if program is not None:
            return dict(base=base,bcode=dumps(program))
    elif pending is not None:
        program=recovery_program(obj,session,pending)
        if program is not None:
            return dict(base=base,bcode=dumps(program))
    return None


def recovery_path(document,unfold):
    from ..commands.plan_recovery import location
    path=location(document,unfold)
    return path.with_suffix(".folding-recovery") if path else None


_RECOVERY_LIMIT=2*LIMIT+2048


def _recovery_record(record):
    if (not isinstance(record,dict) or set(record)!={"base","bcode"}
            or not isinstance(record["base"],str)
            or (record["base"] and not re.fullmatch(r"[a-f0-9]{64}",record["base"]))
            or not isinstance(record["bcode"],str)
            or not is_folding(loads(record["bcode"]))):
        raise ValueError("Invalid folding recovery snapshot")
    return record


def write_recovery(path,record):
    """Atomic independent recovery file; no timer mutates the CAD document."""
    raw=json.dumps(_recovery_record(record),ensure_ascii=False,separators=(",",":")).encode("utf-8")
    if len(raw)>_RECOVERY_LIMIT:
        raise ValueError("Folding recovery snapshot exceeds limit")
    path.parent.mkdir(parents=True,exist_ok=True)
    file=NamedTemporaryFile(dir=path.parent,delete=False)
    try:
        with file:
            file.write(sha256(raw).hexdigest().encode()+b"\n"+raw)
            file.flush()
            os.fsync(file.fileno())
        os.replace(file.name,path)
    finally:
        Path(file.name).unlink(missing_ok=True)


def read_recovery(path):
    if path is None or not path.is_file():
        return None
    with path.open("rb") as file:
        data=file.read(_RECOVERY_LIMIT+66)
    if len(data)>_RECOVERY_LIMIT+65:
        raise ValueError("Folding recovery snapshot exceeds limit")
    digest,sep,raw=data.partition(b"\n")
    if not sep or sha256(raw).hexdigest().encode()!=digest:
        raise ValueError("Damaged folding recovery snapshot")
    from ..bcode.parser import _json
    return _recovery_record(_json(raw.decode("utf-8")))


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
    previous={}
    for key in (PROP,CHECKSUM):
        if key in obj.PropertiesList:
            if obj.getTypeIdOfProperty(key)!="App::PropertyString":
                raise ValueError("Invalid embedded folding properties")
            previous[key]=str(getattr(obj,key))
    doc.openTransaction("BendSeq folding program")
    try:
        for key in (PROP,CHECKSUM):
            if key not in previous:
                obj.addProperty("App::PropertyString",key,"BendSeq",
                                "Offline folding brake B-Code snapshot")
            if obj.getTypeIdOfProperty(key)!="App::PropertyString":
                raise ValueError("Invalid embedded folding properties")
        setattr(obj,PROP,raw)
        setattr(obj,CHECKSUM,digest)
        # JSON tuples/lists normalize on parse: compare canonical text.
        if dumps(read(obj,session))!=raw:
            raise ValueError("Folding B-Code verification failed")
        doc.commitTransaction()
    except Exception:
        doc.abortTransaction()
        # FreeCAD can run with document undo disabled. In that case the
        # transaction alone is insufficient to roll back dynamic properties.
        for key in (PROP,CHECKSUM):
            if key in previous:
                if key not in obj.PropertiesList:
                    obj.addProperty("App::PropertyString",key,"BendSeq",
                                    "Offline folding brake B-Code snapshot")
                if str(getattr(obj,key))!=previous[key]:
                    setattr(obj,key,previous[key])
            elif key in obj.PropertiesList:
                obj.removeProperty(key)
        raise


def export_file(path,program):
    write_program(path,program)


def import_file(path,session):
    with open(path,"rb") as f:raw=f.read(LIMIT+1)
    program=migrate(loads(raw),session)
    bound(session,program)
    return program
