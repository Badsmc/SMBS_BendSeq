"""One replaceable offline program per document, unfold and geometry."""
from hashlib import sha256
from pathlib import Path
import os
import re
import tempfile

from .serializer import dumps
from .parser import LIMIT, loads
from ..paths import user_data
from ..core.kinematics2d.developer_debug_log import debug_event


def write(panel, program):
    session = panel.session
    obj = getattr(panel,"_activated_unfold",None)
    doc = getattr(obj,"Document",None)
    source = (getattr(doc,"FileName","") or getattr(session.unfold_data,"drawing_path","")
              or getattr(panel,"_smbs_document_name",""))
    key = sha256(repr((source,getattr(obj,"Name",""),program.geometry)).encode()).hexdigest()
    label = re.sub(r"[^\w.-]", "_", session.part_label)[:48]
    path = user_data() / "programs" / f"plan_{label}_{key[:16]}.bcode"
    data = dumps(program).encode("utf-8")
    if len(data)>LIMIT:
        raise ValueError("B-Code > 4 MiB")
    if path.is_file() and path.stat().st_size==len(data) and path.read_bytes()==data:
        return path
    loads(data)
    path.parent.mkdir(parents=True,exist_ok=True)
    file = tempfile.NamedTemporaryFile(dir=path.parent,delete=False)
    try:
        with file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(file.name,path)
    finally:
        Path(file.name).unlink(missing_ok=True)
    return path


def checkpoint(panel, program=None):
    if not getattr(panel,"_recovery_enabled",True) or not panel.session:
        return
    try:
        if program is None:
            from .workspace import current as generate
            program = generate(panel)
        path = write(panel,program)
        panel._bcode_checkpoint = path
        debug_event("BCODE_SAVED",path=str(path),steps=len(program.operations))
    except Exception as exc:
        # An optional copy must never abort FreeCAD's native save callback.
        debug_event("BCODE_SAVE_FAILED",error=str(exc))
        try:
            from ..ui.localization import tr_message
            panel.status.setText("B-Code · "+tr_message(exc))
        except (RuntimeError,AttributeError):
            pass
