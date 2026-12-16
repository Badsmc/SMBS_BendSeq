"""One continuously updated, readable SMBS development journal on Desktop.

A single JSON object with an append-only "events" array. Replaces only the
closing JSON suffix on each event (O(event size), not O(whole file)). Every
completed append leaves a valid JSON document; after an interrupted write
explicitly reopening the same path salvages complete JSON records. On a native
fault, faulthandler appends a text dump to the same file descriptor in append
mode. Explicit recovery imports it as a structured journal event.

This is a developer diagnostic, NOT a collision certificate or telemetry
upload. No network access. No additional session or trace files required.
"""
from __future__ import annotations

import datetime as _datetime
import json
import os
from pathlib import Path
import platform
import re
import sys
import threading
import time
import uuid
from collections.abc import Mapping

from freecad.bendseq.core import __version__ as _ADDON_VERSION

_SCHEMA = "smbs.desktop_developer_debug.v1"
_TAIL = b"\n]}\n"


def desktop_directory(home=None, *, environ=None, windows=None):
    """Resolve redirected Windows and Linux XDG desktops, or ~/Desktop.

    XDG configuration is parsed as data, never executed as shell code.
    """
    home = Path.home() if home is None else Path(home)
    env = os.environ if environ is None else environ
    is_windows = os.name == "nt" if windows is None else bool(windows)
    if is_windows:
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "Desktop")
                raw = str(value)
                variables = {name.casefold(): str(val) for name, val in env.items()}
                raw = re.sub(r"%([^%]+)%", lambda match: variables.get(
                    match.group(1).casefold(), match.group(0)), raw)
                result = Path(os.path.expandvars(raw)).expanduser()
                if result.is_absolute() and "%" not in str(result):
                    return result
        except (ImportError, OSError, ValueError, TypeError):
            pass
        for base in (env.get("OneDrive"), env.get("OneDriveCommercial"),
                     env.get("OneDriveConsumer"), home):
            if base and (Path(base) / "Desktop").is_dir():
                return Path(base) / "Desktop"
    elif sys.platform != "darwin":
        config = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
        try:
            lines = (config / "user-dirs.dirs").read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            lines = ()
        for line in lines:
            match = re.fullmatch(r'\s*XDG_DESKTOP_DIR="(.*)"\s*(?:#.*)?', line)
            if match:
                raw = match.group(1).replace("${HOME}", str(home)).replace("$HOME", str(home))
                candidate = Path(raw)
                if candidate.is_absolute() and "$" not in raw and "`" not in raw:
                    return candidate
    return home / "Desktop"


def _utc():
    return _datetime.datetime.now(_datetime.timezone.utc).isoformat(
        timespec="milliseconds"
    )


def _jsonable(value, *, depth=0):
    """Protect JSON file from Part.Shape, Qt wrappers, cycles and NaN."""
    if depth >= 12:
        return {"type": type(value).__name__, "repr": repr(value)[:1000]}
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if __import__("math").isfinite(value) else str(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {
            str(k): _jsonable(v, depth=depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, (tuple, list, set)):
        return [_jsonable(v, depth=depth + 1) for v in value]
    if hasattr(value, "value") and isinstance(value.value, (str, int, float)):
        return _jsonable(value.value, depth=depth + 1)
    return {"type": type(value).__name__, "repr": repr(value)[:1000]}


def _initial_file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    head = (
        '{"schema_version":' + json.dumps(_SCHEMA)
        + ',"description":"LOCAL DEBUG LOG; NO NETWORK; NOT A SAFETY CERTIFICATE",'
        + '"events":[\n]}\n'
    )
    with path.open("xb") as fh:
        fh.write(head.encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())


def _recover_events(raw):
    """Recover complete records even if a power loss interrupted the last append."""
    txt = raw.decode("utf-8", errors="replace")
    marker = '"events":['
    begin = txt.find(marker)
    if begin < 0:
        return []
    idx = begin + len(marker)
    decoder = json.JSONDecoder()
    events = []
    while idx < len(txt):
        while idx < len(txt) and txt[idx] in " \r\n\t,":
            idx += 1
        if idx >= len(txt) or txt[idx] == "]":
            break
        try:
            obj, idx = decoder.raw_decode(txt, idx)
        except (ValueError, TypeError):
            break
        if not isinstance(obj, dict):
            break
        events.append(obj)
    return events


class DesktopDebugJournal:
    """Single writer for one valid JSON file; no background tasks or uploads."""

    def __init__(self, path=None, *, keep_open=False):
        self._lock = threading.RLock()
        self.session_id = str(uuid.uuid4())
        if path is not None:
            self.path = Path(path)
        else:
            isolated = os.environ.get("SMBS_DEBUG_LOG_DIR")
            folder = Path(isolated).expanduser() if isolated else desktop_directory()
            stamp = _datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            self.path = folder / f"SMBS_debug_log({stamp})_{os.getpid()}_{self.session_id[:8]}.json"
        self._keep_open = keep_open
        self._stream = None
        self._closed = False
        self._has_events = False
        self._next = 1
        self.last_error = None
        self._init()
        self.emit(
            "SMBS_SESSION_STARTED",
            addon_version=_ADDON_VERSION,
            pid=os.getpid(),
            python=sys.version,
            platform=platform.platform(),
            log_path=str(self.path),
        )

    def _init(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            _initial_file(self.path)
            return
        raw = self.path.read_bytes()
        try:
            parsed = json.loads(raw)
            if parsed.get("schema_version") != _SCHEMA:
                raise ValueError("Unrecognized existing Desktop debug JSON schema")
            events = parsed["events"]
            if not isinstance(events, list):
                raise ValueError("Malformed debug events list")
            self._next = max(
                (int(x.get("sequence", 0)) for x in events
                 if isinstance(x, dict)),
                default=0,
            ) + 1
            self._has_events = bool(events)
            if not raw.endswith(_TAIL):
                # Restore expected compact append suffix on legacy formatting.
                self._rewrite(events)
        except (UnicodeError, ValueError, TypeError, KeyError):
            fault = re.search(rb"(?m)^(?:Fatal Python error:|Windows fatal exception:)", raw)
            events = _recover_events(raw[:fault.start()] if fault else raw)
            self._next = max(
                (int(x.get("sequence", 0)) for x in events
                 if isinstance(x, dict)), default=0,
            ) + 1
            events.append({
                "sequence": self._next, "utc": _utc(),
                "session_id": self.session_id,
                "event": "NATIVE_FAULT_DUMP" if fault else "RECOVERED_INTERRUPTED_JOURNAL",
                "data": {"stack_dump": raw[fault.start():].decode("utf-8", errors="replace")}
                if fault else {
                    "raw_bytes": len(raw),
                    "recovered_event_count": len(events),
                    "discarded_partial_tail": True,
                },
            })
            self._next += 1
            self._has_events = True
            self._rewrite(events)

    def _rewrite(self, events):
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            with tmp.open("wb") as fh:
                fh.write(
                    ('{"schema_version":' + json.dumps(_SCHEMA)
                     + ',"events":[\n').encode("utf-8")
                )
                for i, event in enumerate(events):
                    if i:
                        fh.write(b",\n")
                    fh.write(json.dumps(
                        event, ensure_ascii=False, separators=(",", ":"),
                    ).encode("utf-8"))
                fh.write(_TAIL)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _release_stream(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()

    def close(self):
        """Stop the writer without leaving a handle on the desktop file."""
        with self._lock:
            self._closed = True
            self._release_stream()

    def emit(self, event, **details):
        with self._lock:
            if self._closed:
                return False
            record = {
                "sequence": self._next,
                "utc": _utc(),
                "monotonic_ns": time.monotonic_ns(),
                "session_id": self.session_id,
                "event": str(event),
                "data": _jsonable(details),
            }
            payload = json.dumps(
                record, ensure_ascii=False, separators=(",", ":"),
            ).encode("utf-8")
            try:
                if self._stream is None:
                    self._stream = self.path.open("r+b", buffering=0)
                fh = self._stream
                # One writer owns the file. Overwrite just the JSON suffix
                # with one larger record, including the new closing suffix.
                position = fh.seek(-len(_TAIL), os.SEEK_END)
                chunk = (b",\n" if self._has_events else b"") + payload + _TAIL
                try:
                    if fh.write(chunk) != len(chunk):
                        raise OSError("Incomplete journal write")
                except OSError:
                    # Restore the last complete array after a short write.
                    fh.seek(position)
                    if fh.write(_TAIL) != len(_TAIL):
                        raise OSError("Could not restore journal suffix")
                    fh.truncate()
                    raise
                self._has_events = True
                self._next += 1
                # Routine clicks are immediately readable without a disk barrier.
                name = record["event"]
                critical = name.endswith(("ERROR", "COLLISION")) or "EXCEPTION" in name
                completed = name.endswith("COMPLETED") and name != "MANUAL_ORDER_COMPLETED"
                if critical or completed or name in ("MESH_SEQUENCE_RESULT", "QT_ABOUT_TO_QUIT"):
                    os.fsync(fh.fileno())
                self.last_error = None
                return True
            except OSError as exc:
                self.last_error = str(exc)
                self._release_stream()
                return False
            finally:
                if not self._keep_open:
                    self._release_stream()


def summarize_native_trajectory(result):
    """Every *sampled* machine pose and tool-pair clearance, without BRep blobs."""
    if result is None:
        return None
    out = {
        "bend_id": getattr(result, "bend_id", None),
        "evidence_status": _jsonable(
            getattr(result, "evidence_status", None)
        ),
        "continuous_certification_status": _jsonable(
            getattr(result, "continuous_certification_status", None)
        ),
        "sampled_ram_cycle": _jsonable(
            getattr(result, "ram_cycle_positions_mm", None)
        ),
        "total_states": getattr(result, "total_states_evaluated", None),
        "total_collision_queries": getattr(result, "total_collision_queries", None),
        "total_solid_reconstructions": getattr(
            result, "total_solid_reconstructions", None),
        "total_pair_collision_checks": getattr(
            result, "total_pair_collision_checks", None),
        "total_distance_queries": getattr(
            result, "total_distance_queries", None),
        "total_common_queries": getattr(
            result, "total_common_queries", None),
        "total_pose_cache_hits": getattr(
            result, "total_pose_cache_hits", None),
        "total_punch_cache_hits": getattr(
            result, "total_punch_cache_hits", None),
        "total_die_cache_hits": getattr(
            result, "total_die_cache_hits", None),
        "total_solid_cache_hits": getattr(
            result, "total_solid_cache_hits", None),
        "total_machine_pose_reuse_hits": getattr(
            result, "total_machine_pose_reuse_hits", None),
        "total_machine_pose_reuse_misses": getattr(
            result, "total_machine_pose_reuse_misses", None),
        "elapsed_ms": getattr(result, "elapsed_ms", None),
        "diagnostics": _jsonable(getattr(result, "diagnostics", ())),
        "phases": [],
    }
    for phase in getattr(result, "phase_results", ()) or ():
        ph = {
            "phase": phase.phase_name,
            "evidence_status": _jsonable(phase.evidence_status),
            "is_safe": getattr(phase, "is_safe", None),
            "is_conditional": getattr(phase, "is_conditional", None),
            "first_collision_bracket": _jsonable(
                getattr(phase, "first_collision_bracket", None),
            ),
            "unresolved_intervals": _jsonable(
                getattr(phase, "unresolved_intervals", ())
            ),
            "uninspected_intervals": _jsonable(
                getattr(phase, "uninspected_intervals", ())
            ),
            "discontinuities": _jsonable(
                getattr(phase, "discontinuities", ())
            ),
            "collision_queries": getattr(phase, "collision_queries_count", None),
            "solid_reconstructions": getattr(
                phase, "solid_reconstructions_count", None),
            "pair_collision_checks": getattr(
                phase, "pair_collision_checks", None),
            "actual_distance_queries": getattr(
                phase, "actual_distance_queries", None),
            "actual_common_queries": getattr(
                phase, "actual_common_queries", None),
            "pose_cache_hits": getattr(phase, "pose_cache_hits", None),
            "pose_cache_misses": getattr(phase, "pose_cache_misses", None),
            "solid_cache_hits": getattr(phase, "solid_cache_hits", None),
            "solid_cache_misses": getattr(phase, "solid_cache_misses", None),
            "punch_cache_hits": getattr(phase, "punch_cache_hits", None),
            "punch_cache_misses": getattr(phase, "punch_cache_misses", None),
            "die_cache_hits": getattr(phase, "die_cache_hits", None),
            "die_cache_misses": getattr(phase, "die_cache_misses", None),
            "punch_eval_ms": getattr(phase, "total_punch_eval_ms", None),
            "die_eval_ms": getattr(phase, "total_die_eval_ms", None),
            "solid_reconstruction_ms": getattr(
                phase, "phase_solid_reconstruction_ms", None),
            "cache_lookup_ms": getattr(
                phase, "total_cache_lookup_ms", None),
            "max_punch_overlap_mm3": getattr(
                phase, "max_punch_overlap_volume_mm3", None
            ),
            "max_die_overlap_mm3": getattr(
                phase, "max_die_overlap_volume_mm3", None
            ),
            "elapsed_ms": getattr(phase, "elapsed_ms", None),
            "diagnostics": _jsonable(getattr(phase, "diagnostics", ())),
            "samples": [],
        }
        for state in getattr(phase, "states", ()) or ():
            collision = getattr(state, "collision_report", None)
            punch = getattr(collision, "punch_result", None)
            die = getattr(collision, "die_result", None)
            def pair(p):
                return None if p is None else {
                    "status": _jsonable(getattr(p, "status", None)),
                    "distance_mm": getattr(p, "distance_mm", None),
                    "overlap_volume_mm3": getattr(p, "overlap_volume_mm3", None),
                    "reason": getattr(p, "reason", None),
                    "tool_label": getattr(p, "tool_label", None),
                    "overlap_bbox_xyz_mm": getattr(
                        p, "overlap_bbox_xyz_mm", None,
                    ),
                }
            ph["samples"].append({
                "path_u": state.path_u,
                "phase": state.phase,
                "bend_id": state.active_bend_id,
                "angle_deg": state.signed_angle_deg,
                "ram_z_mm": state.ram_z_mm,
                "support_z_mm": state.support_plane_zm,
                "is_safe": state.is_safe,
                "is_conditional_safe": getattr(
                    state, "is_conditional_safe", False
                ),
                "completed_angles": _jsonable(
                    getattr(state, "completed_angles", None)
                ),
                "workpiece_transform": {
                    "rotation": _jsonable(
                        getattr(
                            getattr(state, "workpiece_placement", None),
                            "rotation", None,
                        )
                    ),
                    "translation": _jsonable(
                        getattr(
                            getattr(state, "workpiece_placement", None),
                            "translation", None,
                        )
                    ),
                },
                "punch_end_zone_analysis": (
                    state.punch_end_zone_analysis.to_dict()
                    if getattr(state, "punch_end_zone_analysis", None)
                    is not None else None
                ),
                "collision_status": _jsonable(
                    getattr(collision, "status", None)
                ),
                "punch": pair(punch),
                "die": pair(die),
                "discontinuity": getattr(
                    state, "discontinuity_reason", None
                ),
            })
        out["phases"].append(ph)
    return out
