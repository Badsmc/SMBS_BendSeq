"""Minimal 24px icons, with the original FreeCAD resources as fallback.

This module has no mandatory Qt import; paths work during Workbench discovery.
"""
from functools import lru_cache
from pathlib import Path

from freecad.bendseq.paths import ICONS as _ORIGINAL
_MINIMAL = _ORIGINAL / "minimal24"


def is_dark_theme() -> bool:
    """Read the active Qt application palette without creating an application."""
    try:
        from PySide import QtWidgets
    except ImportError:
        return False
    app = QtWidgets.QApplication.instance()
    if app is None:
        return False
    # FreeCAD may apply its stylesheet directly to the main window.
    try:
        import FreeCADGui
        window = FreeCADGui.getMainWindow()
        palette = window.palette() if window is not None else app.palette()
    except (ImportError, AttributeError, RuntimeError):
        palette = app.palette()
    color = palette.window().color()
    luminance = (299 * color.red() + 587 * color.green() + 114 * color.blue()) / 1000
    return luminance < 128


def icon_path(name: str) -> Path:
    """Find the selected icon for the current theme, falling back to legacy SVG."""
    if not isinstance(name, str) or "/" in name or "\\" in name:
        name = Path(name).name
    if not name.endswith(".svg"):
        return _ORIGINAL / name
    theme = "dark" if is_dark_theme() else "light"
    return _svg_path(_MINIMAL, _ORIGINAL, theme, name)


@lru_cache(maxsize=256)
def _svg_path(minimal, original, theme, name):
    """Cache installed paths only. Palette and Qt objects stay live."""
    selected = minimal / theme / name
    return selected if selected.is_file() else original / name


def set_action_icon(action, filename, *, compact=False):
    """Bind an editable SVG to an existing Qt action or button.

    Do not change signal connections, enablement or widget ownership.
    Qt's native style determines icon dimensions.
    """
    from PySide import QtCore, QtGui
    asset = icon_path(filename)
    if not asset.is_file():
        raise FileNotFoundError("BendSeq icon missing: " + str(asset))
    action.setIcon(QtGui.QIcon(str(asset)))
    if compact and hasattr(action, "setToolButtonStyle"):
        action.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
    return action
