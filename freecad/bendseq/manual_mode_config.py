"""Feature switches for the manual-only workbench variant.

The INI file is intentionally separate so a maintainer can enable FAST
without deleting or rewriting the FAST implementation.
"""
from configparser import ConfigParser
from pathlib import Path

_SETTINGS_FILE = Path(__file__).with_name("resources") / "manual_mode_settings.ini"


def _read_settings():
    parser = ConfigParser(interpolation=None)
    try:
        parser.read(str(_SETTINGS_FILE), encoding="utf-8")
        return parser
    except (OSError, UnicodeError, ValueError):
        return ConfigParser(interpolation=None)


_SETTINGS = _read_settings()
try:
    FAST_SEARCH_ENABLED = _SETTINGS.getboolean(
        "features", "fast-search", fallback=False
    )
except (ValueError, KeyError):
    # Invalid local edits must never prevent the workbench from loading.
    FAST_SEARCH_ENABLED = False
