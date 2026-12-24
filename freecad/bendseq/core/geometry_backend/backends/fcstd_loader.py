"""Read native FCStd tool-role metadata, without an external geometry backend."""

import json
from enum import Enum
from pathlib import Path
from typing import Optional, List, Tuple, Dict

from freecad.bendseq.core.models.tooling import ToolingKind


class RoleResolutionError(ValueError):
    """Raised on invalid role specifications or FreeCAD document inspection errors."""
    pass


class RoleResolutionSource(str, Enum):
    """Where the resolved role came from."""
    PROPERTY = "property"      # from FCStd object SMBS_Role property
    NAME = "name"              # from FCStd object name (PUNCH, DIE, ...)
    SIDECAR = "sidecar"        # from .tooling.json "kind" field


# Map valid role strings to ToolingKind
ROLE_STRING_MAP: Dict[str, ToolingKind] = {
    "punch": ToolingKind.PUNCH,
    "die": ToolingKind.DIE,
    "frame": ToolingKind.MACHINE_FRAME,
    "machine_frame": ToolingKind.MACHINE_FRAME,
    "backgauge": ToolingKind.BACKGAUGE,
    "ram": ToolingKind.RAM,
    "bed": ToolingKind.MACHINE_BED,
    "machine_bed": ToolingKind.MACHINE_BED,
    "clamp": ToolingKind.CLAMP,
    "clamps": ToolingKind.CLAMP,
}

# Substring patterns for NAME level matching
NAME_PATTERNS: List[Tuple[str, ToolingKind]] = [
    ("punch", ToolingKind.PUNCH),
    ("puncher", ToolingKind.PUNCH),
    ("die", ToolingKind.DIE),
    ("matrica", ToolingKind.DIE),
    ("matrix", ToolingKind.DIE),
    ("frame", ToolingKind.MACHINE_FRAME),
    ("stanina", ToolingKind.MACHINE_FRAME),
    ("backgauge", ToolingKind.BACKGAUGE),
    ("upor", ToolingKind.BACKGAUGE),
    ("stop", ToolingKind.BACKGAUGE),
    ("ram", ToolingKind.RAM),
    ("bed", ToolingKind.MACHINE_BED),
    ("clamp", ToolingKind.CLAMP),
    ("clamps", ToolingKind.CLAMP),
]


def resolve_role(
    fcstd_path: Path | str,
    sidecar_data: Optional[dict] = None,
    explicit_target_object_name: Optional[str] = None,
) -> Tuple[Optional[ToolingKind], Optional[RoleResolutionSource], str]:
    """
    Inspect native metadata using the host FreeCAD runtime.

    Returns:
        (kind, source, diagnostic_message)
        - kind: ToolingKind or None if unresolved
        - source: RoleResolutionSource or None if unresolved
        - diagnostic: human-readable explanation for manifest.diagnostics

    Fallback order:
      1. PROPERTY — open FCStd doc (headless via FreeCAD), read SMBS_Role from
         target object (or any object if target_object_name is None).
      2. NAME — open FCStd doc, read object Name/Label substring match.
      3. SIDECAR — sidecar_data.get("kind") if provided or from sidecar file.
      Unresolved roles are rejected; never infer a tool role from geometry alone.
    """
    path_obj = Path(fcstd_path)
    fcstd_str = str(path_obj.resolve())

    # 1. PROPERTY level & 2. NAME level via FreeCAD document inspection
    if path_obj.exists() and path_obj.is_file():
        try:
            import FreeCAD as App  # type: ignore
        except ImportError:
            raise RoleResolutionError("FreeCAD not available for property-level role resolution")

        doc = None
        try:
            doc = App.openDocument(fcstd_str)
            if doc is not None:
                objects = doc.Objects

                # Filter candidates if explicit_target_object_name specified
                candidates = objects
                if explicit_target_object_name:
                    matched = [o for o in objects if o.Name == explicit_target_object_name]
                    if matched:
                        candidates = matched

                # Level 1: PROPERTY
                for obj in candidates:
                    props = getattr(obj, "PropertiesList", [])
                    if "SMBS_Role" in props:
                        val = getattr(obj, "SMBS_Role", None)
                        if val is not None and str(val).strip():
                            val_str = str(val).strip().lower()
                            if val_str not in ROLE_STRING_MAP:
                                raise RoleResolutionError(
                                    f"Invalid SMBS_Role='{val}' in object '{obj.Name}' of {path_obj.name}. "
                                    f"Expected one of: {list(ROLE_STRING_MAP.keys())}"
                                )
                            kind = ROLE_STRING_MAP[val_str]
                            return kind, RoleResolutionSource.PROPERTY, f"Resolved role '{kind.value}' via property SMBS_Role on '{obj.Name}'"

                # Level 2: NAME
                for obj in candidates:
                    names_to_check = [getattr(obj, "Name", ""), getattr(obj, "Label", "")]
                    for name_val in names_to_check:
                        if not name_val:
                            continue
                        name_lower = name_val.lower()
                        for pattern, matched_kind in NAME_PATTERNS:
                            if pattern in name_lower:
                                return (
                                    matched_kind,
                                    RoleResolutionSource.NAME,
                                    f"Resolved role '{matched_kind.value}' via name pattern '{pattern}' in object '{name_val}'"
                                )
        except RoleResolutionError:
            raise
        except Exception as err:
            # FCStd exists but couldn't be inspected — treat as corruption / incompatible file.
            # Do NOT silently fall through to sidecar: that would mask a real problem.
            raise RoleResolutionError(
                f"FreeCAD failed to inspect '{path_obj.name}' for role resolution: {err}. "
                f"File may be corrupted or generated by an incompatible FreeCAD version."
            ) from err
        finally:
            if doc is not None:
                try:
                    App.closeDocument(doc.Name)
                except Exception:
                    pass

    # Level 3: SIDECAR
    if sidecar_data is None:
        sidecar_file = path_obj.parent / f"{path_obj.stem}.tooling.json"
        if sidecar_file.exists():
            try:
                with open(sidecar_file, "r", encoding="utf-8") as f:
                    sidecar_data = json.load(f)
            except Exception:
                sidecar_data = None

    if sidecar_data and isinstance(sidecar_data, dict):
        raw_kind = sidecar_data.get("kind")
        if raw_kind is not None and str(raw_kind).strip():
            raw_kind_str = str(raw_kind).strip().lower()
            if raw_kind_str not in ROLE_STRING_MAP:
                raise RoleResolutionError(
                    f"Invalid kind='{raw_kind}' in sidecar for {path_obj.name}. "
                    f"Expected one of: {list(ROLE_STRING_MAP.keys())}"
                )
            kind = ROLE_STRING_MAP[raw_kind_str]
            return kind, RoleResolutionSource.SIDECAR, f"Resolved role '{kind.value}' via sidecar JSON"

    return None, None, "Role could not be resolved from property, name, or sidecar."
