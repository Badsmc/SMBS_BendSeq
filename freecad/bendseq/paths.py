"""Canonical installation and writable user locations; safe without FreeCAD/Qt."""
from pathlib import Path
import os
import sys

PACKAGE = Path(__file__).resolve().parent
REPOSITORY = PACKAGE.parent.parent
RESOURCES = PACKAGE / "resources"
ICONS = RESOURCES / "icons"
PANELS = RESOURCES / "panels"
TRANSLATIONS = RESOURCES / "translations"
TEMPLATES = RESOURCES / "templates"
DEFAULT_TOOL_LIBRARY = RESOURCES / "default_toollibrary"


def freecad_user_directory():
    runtime = sys.modules.get("FreeCAD")
    if runtime is not None:
        try:
            directory = runtime.getUserAppDataDir()
            if directory:
                return Path(directory).expanduser()
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
            pass
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
                    or str(Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share"))
    return base / "FreeCAD"


def user_data():
    return freecad_user_directory() / "BendSeq"


def tool_library():
    return user_data() / "toollibrary"


def configuration():
    return user_data() / "config"


def user_templates():
    return user_data() / "templates"


def diagnostics():
    return user_data() / "diagnostics"


def logs():
    """Rotating local diagnostics; never inside the installed add-on."""
    return user_data() / "logs"


def sequences():
    return user_data() / "sequences"


def initialized_tool_library():
    # Delay disk writes until a library is requested, never at package import.
    from .user_data_migration import migrate_user_data
    migrate_user_data()
    root = tool_library()
    try:
        # Native generation is lazy and non-fatal: a missing Part module must
        # not prevent the 2D workbench or the user's own library from opening.
        from .integration.parametric_tool_native import ensure_demo_tool_library
        state = ensure_demo_tool_library(root)
        if state.get("status") in ("unavailable", "partial"):
            runtime = sys.modules.get("FreeCAD")
            console = getattr(runtime, "Console", None)
            warning = getattr(console, "PrintWarning", None)
            if callable(warning):
                warning(
                    "BendSeq: demo tooling was not fully generated. "
                    "The available library remains usable; reason: {}\\n".format(
                        state.get("reason") or state.get("errors")
                    )
                )
        elif state.get("status") == "created":
            runtime = sys.modules.get("FreeCAD")
            console = getattr(runtime, "Console", None)
            message = getattr(console, "PrintMessage", None)
            if callable(message):
                message(
                    "BendSeq: original demo tools created. DEMO — NOT CERTIFIED. "
                    "Set real stock lengths and verify tooling before use.\\n"
                )
    except Exception as exc:
        runtime = sys.modules.get("FreeCAD")
        console = getattr(runtime, "Console", None)
        warning = getattr(console, "PrintWarning", None)
        if callable(warning):
            warning(
                "BendSeq: demo tooling initialization failed; continuing without "
                "generated demo tools: {}\\n".format(exc)
            )
    return root
