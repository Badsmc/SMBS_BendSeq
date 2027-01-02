"""Snapshots of collision inputs. Keep proof identity separate from plan retention."""
from hashlib import sha256
from pathlib import Path


# Exclude animation fields (ram height, transforms, active bend length, alignment).
_SETUP_FIELDS = (
    "match_active_bend_length", "length_override_mm", "die_length_override_mm",
    "station_xm_mm", "station_unsupported", "preview_clamp_minimum",
    "allow_end_zone_collision", "end_zone_length_mm", "punch_section_offsets_xm",
    "die_section_offsets_xm", "tool_assembly", "virtual_segments", "visible",
)


def _frozen(value):
    if isinstance(value, dict):
        return tuple(sorted((str(k), _frozen(v)) for k, v in value.items()))
    if isinstance(value, (tuple, list)):
        return tuple(_frozen(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_frozen(v) for v in value)
    # Most configuration records are frozen dataclasses, but some contain
    # mutable dictionaries. Copy their value representation into evidence.
    if hasattr(value, "to_dict"):
        return _frozen(value.to_dict())
    if hasattr(value, "__dataclass_fields__"):
        return tuple((key, _frozen(getattr(value, key))) for key in value.__dataclass_fields__)
    return value


def _file_revision(path, memo, *, content=False):
    path = Path(path).expanduser()
    key = str(path)
    if key in memo:
        return memo[key]
    try:
        st = path.stat()
        rev = (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)
        if content or path.suffix.lower() == ".json":
            digest = sha256()
            with path.open("rb") as file:
                for block in iter(lambda: file.read(128 * 1024), b""):
                    digest.update(block)
            fingerprint = digest.digest()
            rev += (fingerprint,)
            if content and path.suffix.lower() == ".fcstd":
                from ..core.kinematics2d.native_tool_loader import remember_cad_revision
                remember_cad_revision(path, fingerprint)
    except FileNotFoundError:
        rev = ("missing",)
    except OSError as exc:
        rev = ("unreadable", type(exc).__name__)
    memo[key] = (key, rev)
    return memo[key]


def _profile_revision(library, profile, profiles, files, *, content=False):
    if profile is None:
        return None
    key = id(profile)
    if key not in profiles:
        source = getattr(profile, "source_file", "")
        paths = []
        if source and "://" not in str(source):
            path = Path(source).expanduser()
            if not path.is_file():
                from ..user_data_migration import relocated_path
                path = Path(relocated_path(source)).expanduser()
            paths.append(path)
            if path.suffix.lower() == ".fcstd":
                paths.append(path.with_suffix(".tooling.json"))
                # Native CAD loader reads profile from the source library.
                paths.append(path.with_suffix(".profile25d.json"))
        if library is not None and hasattr(library, "profile_path"):
            path = library.profile_path(profile.tool_id, profile.kind)
            if isinstance(path, (str, Path)):
                paths.append(path)
        profile_data = profile.to_dict() if hasattr(profile, "to_dict") else None
        if profile_data is not None:
            profile_data = dict(profile_data)
            profile_data.pop("metrics", None)  # Draw/import timing is not geometry.
        profile_digest = sha256(repr(_frozen(profile_data)).encode()).digest() if profile_data is not None else None
        profiles[key] = (key, profile_digest, bool(getattr(profile, "punch_reversed", False)),
                         tuple(_file_revision(path, files, content=content) for path in paths))
    return profiles[key]


def catalogue_revision(library, profiles):
    """Full file hashes at job boundaries, not animation ticks."""
    memo, files = {}, {}
    return tuple(_profile_revision(library, profile, memo, files, content=True) for profile in profiles)


def tooling_revision(library, fallback, assignments, *, content=False):
    profiles, files = {}, {}

    def setup_key(setup):
        stack = getattr(setup, "station_layout", None)
        tools = (getattr(setup, "punch", None), getattr(setup, "die", None),
                 *getattr(stack, "profiles", ()))
        return (tuple(_profile_revision(library, p, profiles, files, content=content) for p in tools),
                tuple(_frozen(getattr(setup, name, None)) for name in _SETUP_FIELDS),
                _frozen(getattr(stack, "layout", None)), _frozen(getattr(stack, "config", None)))

    return setup_key(fallback), tuple(sorted((op, setup_key(setup)) for op, setup in assignments.items()))


def source_stamp(panel):
    """Observe the selected source CAD; do not rebuild or mutate the document."""
    obj = getattr(panel, "_activated_unfold", None)
    if obj is None:
        return None

    def shape_stamp(item):
        shape = getattr(item, "Shape", None)
        if shape is None:
            return None
        return shape.hashCode() if hasattr(shape, "hashCode") else str(shape)

    try:
        doc = obj.Document
        data = getattr(panel.session, "unfold_data", None)
        base = doc.getObject(data.source_object) if getattr(data, "source_object", None) else None
        return (doc.Name, obj.Name, shape_stamp(obj), shape_stamp(base),
                *(getattr(obj, name, None) for name in ("KFactor", "KFactorStandard", "MaterialSheet")))
    except (AttributeError, RuntimeError, ReferenceError):
        return ("source-unavailable",)


def verify_source(panel):
    stamp = source_stamp(panel)
    loaded = getattr(panel, "_loaded_collision_source_stamp", stamp)
    if stamp != loaded or stamp == ("source-unavailable",):
        from ..ui.localization import tr
        raise ValueError(tr("part_sequence_or_tooling_has_changed"))


def evidence_identity(panel, base_identity, *, content=False):
    """Freeze every physical proof input (excluding derived animation pose)."""
    from ..ui.mesh_preferences import mesh_defaults, shortfall_limits
    from ..core.kinematics2d.native_bend_solid_3d import NATIVE_BEND_ZONE_MODEL
    assignments = dict(panel._station_tools())
    # Rejected trial geometry is used only to visualise the recorded hit, but
    # its files must also stay unchanged for that view to be valid.
    assignments.update({("rejected:" + op): setup for op, setup in
                        getattr(panel, "_collision_preview_tools", {}).items()})
    cycle = getattr(panel, "press_cycle", None)
    gauge = getattr(panel, "backgauge_model", None)
    return (base_identity, id(panel.session), id(getattr(panel.session, "panel_build", None)),
            id(getattr(panel.session, "unfold_data", None)), id(getattr(panel.session, "graph", None)),
            source_stamp(panel), tuple(getattr(panel, "_manual_sequence_prefix", ())),
            tooling_revision(getattr(panel, "tool_library", None), panel.tooling_setup, assignments, content=content),
            _frozen(panel._virtual_clamps()), _frozen(gauge), _frozen(getattr(panel, "cycle_config", None)),
            getattr(panel, "execution_mode", None), frozenset(getattr(cycle, "assisted_retract_preview_bends", ())),
            _frozen(getattr(panel, "_program_meta", {})),
            mesh_defaults(), shortfall_limits(), trajectory_identity(panel,content),
            bool(getattr(cycle,"animate_workpiece_transfer",False)), NATIVE_BEND_ZONE_MODEL)


def trajectory_identity(panel, content):
    from ..ui.mesh_preferences import trajectory_settings
    from ..resources.tooling_paths import resolve_machine_frame_fcstd, resolve_backgauge_fcstd
    mode,lift = trajectory_settings()
    root = getattr(getattr(panel,"tool_library",None),"library_root",None)
    files = {}
    if mode in ("extended","diagnostic") and root:
        for resolve in (resolve_machine_frame_fcstd,resolve_backgauge_fcstd):
            path = resolve(Path(root))
            if path:
                for file in (path,path.with_suffix(".tooling.json")):
                    _file_revision(file,files,content=content)
    return mode,lift,tuple(files.values())
