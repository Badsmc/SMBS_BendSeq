"""Optional per-Unfold tooling snapshots. No writes to the shared catalogue."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import io
import json
import re
import stat
import zipfile

from ..bcode.tool_references import reference, same_reference
from ..bcode.validator import tool_references

FORMAT = "BENDSEQ-ASSETS-1"
MAX_BYTES = 64 * 1024 * 1024
MAX_OBJECT_BYTES = 24 * 1024 * 1024
MAX_TOOLS = 256
MAX_JSON_BYTES = 2 * 1024 * 1024
MARKER = ".bendseq-project-assets"
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_RESERVED = {"CON", "PRN", "AUX", "NUL", *("COM"+str(i) for i in range(1,10)),
             *("LPT"+str(i) for i in range(1,10))}


def _require(ok, message):
    if not ok:
        raise ValueError("Portable tooling · " + message)


def _sha(data):
    return sha256(data).hexdigest()


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def _decode(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, "duplicate JSON field")
            result[key] = value
        return result
    def invalid(_):
        raise ValueError("Portable tooling · nonfinite JSON")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid)
    except (ValueError, RecursionError, UnicodeError) as exc:
        raise ValueError("Portable tooling · invalid JSON") from exc


def _safe_id(value):
    _require(isinstance(value, str) and 0 < len(value) <= 180 and value.strip() == value
             and not value.endswith(".") and not any(c in value for c in '/\\<>:"|?*')
             and ".." not in value and value.split(".")[0].upper() not in _RESERVED
             and all(c.isprintable() for c in value), "unsafe tool identity")
    return value


def validate_metadata(data):
    _require(isinstance(data, dict) and set(data) == {"format", "sha256", "size_bytes", "tool_count"}
             and data["format"] == FORMAT and isinstance(data["sha256"], str)
             and _HEX.fullmatch(data["sha256"]) and type(data["size_bytes"]) is int
             and 0 < data["size_bytes"] <= MAX_BYTES and type(data["tool_count"]) is int
             and 0 < data["tool_count"] <= MAX_TOOLS, "invalid archive metadata")
    return data


def _read_bounded(path, limit=MAX_OBJECT_BYTES):
    with Path(path).open("rb") as stream:
        raw = stream.read(limit+1)
    _require(0 < len(raw) <= limit, "asset exceeds size limit")
    return raw


def build(program, tools, fallback):
    """Snapshot only the actual bound, verified FCStd profiles in this program."""
    from ..core.kinematics2d.physical_validation_25d import _source_path
    profiles, objects, records = {}, {}, []
    expected = {(kind, name): ref for kind, table in program.tool_refs.items()
                for name, ref in table.items()}
    files, seen = {}, set()
    for op in program.operations:
        setup = tools.get(op.id, fallback)
        for profile in (setup.punch, setup.die,
                        *getattr(getattr(setup, "station_layout", None), "profiles", ())):
            if profile is not None and id(profile) not in seen:
                seen.add(id(profile))
                key = (profile.kind.value.lower(), profile.tool_id)
                ref = expected.get(key)
                _require(ref is not None and same_reference(reference(profile, files), ref),
                         "tool changed: " + profile.tool_id)
                profiles.setdefault(key, profile)
    _require(profiles.keys() == expected.keys() and 0 < len(profiles) <= MAX_TOOLS,
             "select verified FCStd tooling first")
    total = 0

    def add(data):
        nonlocal total
        _require(0 < len(data) <= MAX_OBJECT_BYTES, "asset exceeds size limit")
        key = _sha(data)
        if key not in objects:
            total += len(data)
            _require(total <= MAX_BYTES, "archive exceeds 64 MiB")
            objects[key] = data
        return key

    for (kind, name), profile in sorted(profiles.items()):
        _safe_id(name)
        ref = expected[kind, name]
        source = _source_path(profile)
        _require(source is not None and ref["cad_sha256"], "verified FCStd required: " + name)
        cad = add(_read_bounded(source))
        _require(cad == ref["cad_sha256"], "CAD changed while saving: " + name)
        stock = ""
        if ref["stock_sha256"]:
            stock = add(_read_bounded(source.with_suffix(".tooling.json"), MAX_JSON_BYTES))
            _require(stock == ref["stock_sha256"], "stock changed while saving: " + name)
        data = profile.to_dict()
        data["source_file"] = name + ".FCStd"  # Never persist an external path.
        data["brep_filename"] = None
        raw_profile = _json(data)
        _require(len(raw_profile) <= MAX_JSON_BYTES, "profile exceeds size limit")
        prof = add(raw_profile)
        records.append(dict(kind=kind, id=name, ref=ref, cad=cad, stock=stock, profile=prof))
    manifest = _json(dict(format=FORMAT, tools=records))
    _require(len(manifest) <= MAX_JSON_BYTES, "manifest exceeds size limit")
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
        # Fixed names and no timestamps derived from the source library.
        archive.writestr(zipfile.ZipInfo("manifest.json"), manifest)
        for key, data in sorted(objects.items()):
            archive.writestr(zipfile.ZipInfo("objects/" + key), data)
    raw = stream.getvalue()
    _require(len(raw) <= MAX_BYTES, "archive exceeds 64 MiB")
    meta = dict(format=FORMAT, sha256=_sha(raw), size_bytes=len(raw), tool_count=len(records))
    return raw, meta


def inspect(raw, metadata, expected_refs=None):
    """Validate all bytes before a project can read or extract a source."""
    validate_metadata(metadata)
    _require(isinstance(raw, bytes) and len(raw) == metadata["size_bytes"]
             and _sha(raw) == metadata["sha256"], "archive checksum mismatch")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            _require(1 < len(entries) <= MAX_TOOLS * 3 + 1 and len(names) == len(set(names))
                     and "manifest.json" in names, "invalid archive members")
            _require(sum(entry.file_size for entry in entries) <= MAX_BYTES
                     and all(0 < e.file_size <= MAX_OBJECT_BYTES and not e.is_dir()
                             and stat.S_IFMT(e.external_attr >> 16) in (0, stat.S_IFREG) and not e.flag_bits & 1
                             and (e.filename == "manifest.json" or
                                  (e.filename.startswith("objects/") and _HEX.fullmatch(e.filename[8:])))
                             for e in entries), "unsafe or oversized archive")
            _require(archive.getinfo("manifest.json").file_size <= MAX_JSON_BYTES, "manifest exceeds size limit")
            manifest = _decode(archive.read("manifest.json"))
            _require(isinstance(manifest, dict) and set(manifest) == {"format", "tools"}
                     and manifest["format"] == FORMAT and isinstance(manifest["tools"], list)
                     and len(manifest["tools"]) == metadata["tool_count"], "invalid manifest")
            records, wanted = {}, {}
            for row in manifest["tools"]:
                _require(isinstance(row, dict) and set(row) == {"kind", "id", "ref", "cad", "stock", "profile"}
                         and row["kind"] in ("punch", "die"), "invalid tool record")
                kind, name = row["kind"], _safe_id(row["id"])
                key = (kind, name)
                _require(key not in records, "duplicate tool identity")
                # Windows paths are case-insensitive; neither tool may overwrite another.
                _require(not any(k == kind and n.casefold() == name.casefold() for k,n in records),
                         "ambiguous tool identity")
                ref = row["ref"]
                tool_references({kind: {name: ref}})
                _require(ref["cad_sha256"] == row["cad"] and ref["stock_sha256"] == row["stock"]
                         and ref.get("catalogue_sha256", "") in ("", ref["profile_sha256"])
                         and bool(row["cad"]) and all(isinstance(row[k], str)
                         and _HEX.fullmatch(row[k]) for k in ("cad", "profile")), "asset binding mismatch")
                if expected_refs is not None:
                    _require(expected_refs.get(kind, {}).get(name) == ref, "tool does not match saved program")
                for k in ("cad", "stock", "profile"):
                    digest = row[k]
                    if digest:
                        _require(isinstance(digest, str) and _HEX.fullmatch(digest)
                                 and "objects/" + digest in names, "missing object")
                        if k != "cad":
                            _require(archive.getinfo("objects/" + digest).file_size <= MAX_JSON_BYTES,
                                     "profile or stock exceeds size limit")
                        if digest not in wanted:
                            data = archive.read("objects/" + digest)
                            _require(_sha(data) == digest, "object checksum mismatch")
                            wanted[digest] = data
                records[key] = row
            _require(set(names) == {"manifest.json"} | {"objects/" + k for k in wanted},
                     "unexpected archive object")
            if expected_refs is not None:
                _require(records.keys() == {(k,n) for k,t in expected_refs.items() for n in t},
                         "incomplete saved tooling")
            return records, wanted
    except (OSError, RuntimeError, zipfile.BadZipFile, KeyError, TypeError, UnicodeError) as exc:
        raise ValueError("Portable tooling · invalid archive") from exc


class PortableAssets:
    """Private temporary catalogue, valid only for this opened document/plan."""

    def __init__(self, raw, metadata, expected_refs):
        from ..core.kinematics2d.tooling_25d import ToolLibrary25D, ToolProfile
        from ..bcode.tool_references import _normalized_profile
        records, objects = inspect(raw, metadata, expected_refs)
        # On Windows a native CAD reader or antivirus may temporarily hold
        # one of these private copies. Such a cleanup failure must not
        # prevent closing the project; the shared library is never touched.
        self._temp = TemporaryDirectory(prefix="bendseq-portable-", ignore_cleanup_errors=True)
        self.records = records
        try:
            root = Path(self._temp.name)
            (root / MARKER).write_text(FORMAT, encoding="utf-8")
            self.library = ToolLibrary25D(root)
            for (kind, name), row in records.items():
                target = root / kind / (name + ".FCStd")
                data = _decode(objects[row["profile"]])
                _require(isinstance(data, dict) and data.get("tool_id") == name
                         and data.get("kind") == kind.upper() and data.get("source_file") == target.name,
                         "profile identity mismatch")
                data["source_file"] = str(target)
                data["brep_filename"] = None
                profile = ToolProfile.from_dict(data)
                _require(_normalized_profile(profile.to_dict()) == row["ref"]["profile_sha256"],
                         "profile geometry mismatch")
                target.write_bytes(objects[row["cad"]])
                if row["stock"]:
                    target.with_suffix(".tooling.json").write_bytes(objects[row["stock"]])
                if row["ref"].get("catalogue_sha256"):
                    # Original catalogue semantics are present; retain them.
                    target.with_suffix(".profile25d.json").write_bytes(_json(profile.to_dict()))
            self._loaded = {}
        except Exception:
            self.close()
            raise

    def resolve(self, expected, kind):
        """Return a profile only when the exact saved reference matches."""
        key = (kind.value.lower(), expected["id"])
        row = self.records.get(key)
        if row is None or not same_reference(row["ref"], expected):
            return None
        if key not in self._loaded:
            profile = self.library.load_tool(key[1], kind, use_cache=False)
            _require(same_reference(reference(profile), expected), "isolated asset changed: " + key[1])
            self._loaded[key] = profile
        return self._loaded[key]

    def close(self):
        self._temp.cleanup()


def source_library_root(path, configured):
    """Native readers must never use live same-ID JSON for an isolated CAD."""
    root = Path(path).parents[1]
    if (root / MARKER).is_file() or (configured and (Path(configured) / MARKER).is_file()):
        return root
    return configured or root
