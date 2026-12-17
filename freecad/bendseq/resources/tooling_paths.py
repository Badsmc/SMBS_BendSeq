"""Resolve tooling CAD files, including legacy names in user libraries."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

def _find_fcstd_case_insensitive(directory: Path) -> Optional[Path]:
    """Return first *.FCStd (case-insensitive ext) in directory, or None."""
    if not directory.exists() or not directory.is_dir():
        return None
    for f in directory.iterdir():
        if f.is_file() and f.suffix.lower() == ".fcstd":
            return f
    return None


def resolve_backgauge_fcstd(library_root: Path) -> Optional[Path]:
    """Resolve backgauge .FCStd with case-insensitive fallback.

    Canonical: library_root/backgauge/backgauge.FCStd
    Fallback: any dir case-variant (Backgauge/, BACKGAUGE/) → first *.FCStd
    """
    if not library_root.exists() or not library_root.is_dir():
        return None
    # 1. Exact canonical check: if both directory and file exist with exact casing
    for d in library_root.iterdir():
        if d.is_dir() and d.name == "backgauge":
            for f in d.iterdir():
                if f.is_file() and f.name == "backgauge.FCStd":
                    return f
            return _find_fcstd_case_insensitive(d)
    # 2. Case-insensitive fallback
    for d in library_root.iterdir():
        if d.is_dir() and d.name.lower() == "backgauge":
            return _find_fcstd_case_insensitive(d)
    return None


def resolve_clamp_fcstd(library_root: Path) -> Optional[Path]:
    """Resolve clamp .FCStd with case + singular/plural fallback.

    Canonical candidates (in order):
      library_root/clamps/clamps.FCStd   (plural, canonical)
      library_root/clamps/clamp.FCStd    (plural dir, singular file)
      library_root/clamp/clamp.FCStd     (singular dir, singular file)
    Fallback: any dir named Clamp(s)/clamp(s) → first *.FCStd
    """
    if not library_root.exists() or not library_root.is_dir():
        return None
    # 1. Exact canonical candidates
    for dir_name, file_name in (
        ("clamps", "clamps.FCStd"),
        ("clamps", "clamp.FCStd"),
        ("clamp", "clamp.FCStd"),
    ):
        for d in library_root.iterdir():
            if d.is_dir() and d.name == dir_name:
                for f in d.iterdir():
                    if f.is_file() and f.name == file_name:
                        return f
    # 2. Case/naming-insensitive fallback
    for d in library_root.iterdir():
        if d.is_dir() and d.name.lower() in ("clamps", "clamp"):
            found = _find_fcstd_case_insensitive(d)
            if found:
                return found
    return None


def resolve_machine_frame_fcstd(library_root: Path) -> Optional[Path]:
    """Resolve machine_frame .FCStd with directory and naming fallback (KL-16).

    Canonical candidates (in order):
      library_root/machine_frame/machine_frame.FCStd (canonical KL-16)
      library_root/machine_frame.FCStd               (root legacy)
      library_root/presses/machine_frame.FCStd       (presses dir)
      library_root/presses/cncbender.FCStd           (presses fallback)
    Fallback: any dir named machine_frame/frame/presses -> first *.FCStd
    """
    if not library_root.exists() or not library_root.is_dir():
        return None
    # 1. Exact canonical candidates
    for dir_name, file_name in (
        ("machine_frame", "machine_frame.FCStd"),
        ("", "machine_frame.FCStd"),
        ("presses", "machine_frame.FCStd"),
        ("presses", "cncbender.FCStd"),
    ):
        target = (library_root / dir_name / file_name) if dir_name else (library_root / file_name)
        if target.is_file():
            return target

    # 2. Case/naming-insensitive directory search
    for d in library_root.iterdir():
        if d.is_dir() and d.name.lower() in ("machine_frame", "machineframe", "frame", "presses"):
            found = _find_fcstd_case_insensitive(d)
            if found:
                return found
    return None
