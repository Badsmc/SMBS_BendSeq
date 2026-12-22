"""Per-file recovery copies. Never modify a FreeCAD document from a timer."""
from hashlib import sha256
import os
from pathlib import Path
import tempfile

from ..integration.fcstd_session_store import (
    MAX_PAYLOAD_BYTES, attachment_name, _json_bytes, decode_snapshot,
)
from ..paths import freecad_user_directory


def location(document, unfold):
    if not document.FileName:
        return None
    name = os.path.normcase(os.path.realpath(document.FileName))
    key = sha256((name + "\0" + unfold).encode()).hexdigest()
    return freecad_user_directory() / "BendSeq" / "recovery" / (key + ".recovery")


def revision(document, unfold=None):
    obj = document.getObject(attachment_name(document, unfold))
    return str(obj.PayloadSHA256) if obj is not None else ""


def save(path, snapshot, base):
    raw = _json_bytes(dict(snapshot, recovery_base=base))
    decode_snapshot(raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(out.name)
    try:
        with out:
            out.write(sha256(raw).hexdigest().encode() + b"\n" + raw)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read(path, base):
    if path is None or not path.is_file():
        return None
    if path.stat().st_size > MAX_PAYLOAD_BYTES + 65:
        raise ValueError("Oversized recovery file")
    digest, _, raw = path.read_bytes().partition(b"\n")
    if sha256(raw).hexdigest().encode() != digest:
        raise ValueError("Damaged recovery file")
    payload = decode_snapshot(raw)
    if payload.pop("recovery_base", None) == base:
        return payload
    return None


def edit_key(panel):
    """Exclude changing animation angles and CAD meshes from the timer poll."""
    setup = panel.tooling_setup
    def assignment(tool):
        # Length and station edits can modify a setup without replacing it.
        return (id(tool), id(getattr(tool, "punch", None)), id(getattr(tool, "die", None)),
                getattr(tool, "match_active_bend_length", None),
                getattr(tool, "length_override_mm", None), getattr(tool, "die_length_override_mm", None),
                getattr(tool, "station_xm_mm", None), getattr(tool, "virtual_segments", ()),
                getattr(tool, "punch_section_offsets_xm", ()), getattr(tool, "die_section_offsets_xm", ()),
                getattr(getattr(tool, "punch", None), "punch_reversed", False),
                getattr(getattr(tool, "station_layout", None), "layout", None),
                id(getattr(tool, "tool_assembly", None)))

    controller = panel.session.controller
    steps = getattr(controller, "operation_steps", None)
    if isinstance(steps, tuple):
        # The staged controller replaces its tuple of frozen BendOperations
        # on edits. Keep just the last timeline, never animation frames.
        cached = getattr(panel, "_timeline_digest", None)
        if cached is None or cached[0] is not steps:
            cached = panel._timeline_digest = (steps, sha256(repr(steps).encode()).digest())
        timeline = cached[1]
    else:
        timeline = controller.operation_snapshot()
    return sha256(repr((timeline, panel.session.bend_order,
                 panel._manual_sequence_prefix, panel._manual_orientation_overrides,
                 getattr(panel, "_automatic_loading", {}),
                 panel._manual_operation_orientation_overrides, panel._manual_orientation_by_bend,
                 panel._manual_orientation_order, sorted(panel._fast_advisory_orientation_keys),
                 id(getattr(panel, "_auto_plan", None)), [(k, assignment(v)) for k, v in panel._operation_overrides.items()],
                 assignment(setup),
                 getattr(panel, "_program_meta", {}), panel.backgauge_model, panel._project_clamp_config, panel.cycle_config,
                 panel.execution_mode, panel._operation_weights, panel.retract_warning_checkbox.isChecked(),
                 panel._saved_full_sequences)).encode()).digest()


def plan_status(panel):
    if getattr(panel, "_recovery_error", None) or getattr(panel, "_restore_warning", ""):
        return "plan_error"
    if not getattr(panel, "_recovery_ready", False):
        return "plan_new"
    if edit_key(panel) != panel._recovery_key:
        return "plan_changed"
    return getattr(panel, "_plan_origin", "plan_new")
