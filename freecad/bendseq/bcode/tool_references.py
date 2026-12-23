"""Portable, content-addressed tooling bindings for offline programs.

An ID is a catalogue lookup, not an immutable geometry reference. Never use a
new profile under an old ID without checking the profile, CAD, and stock
contents first. Paths and import timing are intentionally not identity.
"""
from hashlib import sha256
import json
from pathlib import Path

from .validator import require

FORMAT = "BENDSEQ-TOOL-1"
KINDS = ("punch", "die")


class ToolBindingError(ValueError):
    """An existing offline binding is no longer backed by the same assets."""


def reference(profile, files=None):
    from ..user_data_migration import digest, relocated_path
    require(hasattr(profile, "to_dict"), "Selected tool does not support fingerprinting")
    data = dict(profile.to_dict())
    source = data.pop("source_file", "")
    for key in ("metrics", "brep_filename", "punch_reversed"):
        data.pop(key, None)
    clean = json.dumps(data, sort_keys=True, ensure_ascii=False,
                       separators=(",", ":"), allow_nan=False).encode("utf-8")
    path = Path(relocated_path(source)).expanduser() if source and "://" not in source else None
    files = {} if files is None else files

    def checksum(path):
        if path is None:
            return ""
        if path not in files:
            try:
                files[path] = digest(path) if path.is_file() else ""
            except OSError as exc:
                raise ToolBindingError("Cannot fingerprint tool asset: " + path.name) from exc
        return files[path]

    cad = checksum(path)
    sidecar = path.with_suffix(".tooling.json") if path is not None and path.suffix.lower() == ".fcstd" else None
    stock = checksum(sidecar)
    return {"binding": FORMAT, "id": str(profile.tool_id), "name": str(profile.name),
            "profile_sha256": sha256(clean).hexdigest(),
            "cad_sha256": cad, "stock_sha256": stock}


def verify(profile, expected):
    require(reference(profile) == expected, "Missing or modified profile: " + expected["id"])


def subset(refs, op, layout=None):
    """Select all referenced tools in this operation, including inactive neighbours."""
    used = {"punch": {op.punch}, "die": {op.die}}
    if layout is not None:
        for piece in layout.pieces:
            used[piece.kind].add(piece.tool)
    return {kind: {k: v for k, v in refs.get(kind, {}).items() if k in used[kind]}
            for kind in KINDS if used[kind] & refs.get(kind, {}).keys()}


def capture(profiles, refs, memo, files=None):
    """One fingerprint per live profile, rejecting contradictory same-ID snapshots."""
    for profile in profiles:
        if profile is None:
            continue
        key = id(profile)
        if key not in memo:
            memo[key] = (profile, reference(profile, files))
        _, ref = memo[key]
        kind = profile.kind.value.lower()
        table = refs.setdefault(kind, {})
        if ref["id"] in table and table[ref["id"]] != ref:
            raise ToolBindingError("Conflicting tool revisions: " + ref["id"])
        table[ref["id"]] = ref



def verify_live(program, tools, fallback):
    """Check bound files again at Play without touching CAD on animation ticks."""
    if not program.tool_refs:
        return
    refs, memo, files = {}, {}, {}
    for op in program.operations:
        setup = tools.get(op.id, fallback)
        capture((setup.punch, setup.die,
                 *getattr(getattr(setup, "station_layout", None), "profiles", ())), refs, memo, files)
    if refs != program.tool_refs:
        raise ToolBindingError("Tool geometry or stock changed; reselect the changed tool")
