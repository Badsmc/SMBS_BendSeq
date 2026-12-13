"""Manual-variant feature switches stored in FreeCAD user preferences.

The default keeps FAST hidden in this manual-only branch. The value is local
user configuration, never read from or written into the installed add-on.
"""
from __future__ import annotations


_FEATURES_PATH = "User parameter:BaseApp/Preferences/Mod/BendSeq/Features"


def _read_fast_search_enabled(param_get=None):
    try:
        if param_get is None:
            import FreeCAD as App
            param_get = App.ParamGet
        preferences = param_get(_FEATURES_PATH)
        return bool(preferences.GetBool("FASTSearchEnabled", False))
    except (ImportError, AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return False


def set_fast_search_enabled(enabled, param_get=None):
    """Persist the optional FAST feature gate in the user's FreeCAD parameters."""
    if param_get is None:
        import FreeCAD as App
        param_get = App.ParamGet
    preferences = param_get(_FEATURES_PATH)
    preferences.SetBool("FASTSearchEnabled", bool(enabled))
    return bool(enabled)


def fast_search_enabled(param_get=None):
    """Read the current user feature preference (changes apply immediately)."""
    return _read_fast_search_enabled(param_get)


FAST_SEARCH_ENABLED = fast_search_enabled()
