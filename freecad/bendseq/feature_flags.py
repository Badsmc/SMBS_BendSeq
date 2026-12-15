"""Installation-level feature switches, read once per FreeCAD session."""
from configparser import ConfigParser
from functools import lru_cache
from pathlib import Path


def _enabled(key):
    config = ConfigParser(interpolation=None)
    try:
        config.read(Path(__file__).resolve().parents[2] / "settings.ini", encoding="utf-8-sig")
        section = next((s for s in config.sections() if s.casefold() == "features"), "Features")
        return config.getboolean(section, key, fallback=False)
    except (OSError, ValueError, UnicodeError):
        return False
    except Exception:
        return False


@lru_cache(maxsize=1)
def is_fast_search_enabled():
    return _enabled("fast-search")


@lru_cache(maxsize=1)
def is_debug_enabled():
    return _enabled("debug")
