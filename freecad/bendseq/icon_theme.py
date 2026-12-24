"""Isometric SVG icons, with the original FreeCAD resources as fallback.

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
    # An explicit application palette change must take precedence over a
    # stale main-window palette (e.g. a broad host stylesheet). When the
    # application still uses its stock palette the main window may supply
    # FreeCAD's own local theme.
    try:
        application_palette=app.palette()
        if application_palette.window().color()!=app.style().standardPalette().window().color():
            color=application_palette.window().color()
            return (299*color.red()+587*color.green()+114*color.blue())/1000 < 128
    except (AttributeError,RuntimeError,TypeError):
        pass
    # FreeCAD may apply its stylesheet directly to the main window.
    try:
        import FreeCADGui
        window = FreeCADGui.getMainWindow()
        palette = window.palette() if window is not None else app.palette()
    except (ImportError, AttributeError, RuntimeError):
        palette = app.palette()
    # During workbench startup the main window may not yet expose a valid
    # palette. Fall back to the application, not an arbitrary foreground role.
    try:
        color = palette.window().color()
        luminance = (299 * color.red() + 587 * color.green() + 114 * color.blue()) / 1000
        return luminance < 128
    except (AttributeError, RuntimeError, TypeError):
        try:
            color = app.palette().window().color()
            return (299 * color.red() + 587 * color.green() + 114 * color.blue()) / 1000 < 128
        except (AttributeError, RuntimeError, TypeError):
            return False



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


def action_icon(filename):
    """Give Qt both SVG modes. Changing enabled state needs no signal or timer."""
    from PySide import QtCore, QtGui
    asset = icon_path(filename)
    if not asset.is_file():
        raise FileNotFoundError("BendSeq icon missing: " + str(asset))
    icon = QtGui.QIcon(str(asset))
    disabled = _MINIMAL / "disabled" / asset.name
    if disabled.is_file():
        # Both bindings accept positional mode and state, including checked buttons.
        for state in (QtGui.QIcon.Off, QtGui.QIcon.On):
            icon.addFile(str(disabled), QtCore.QSize(), QtGui.QIcon.Disabled, state)
    return icon


def set_action_icon(action, filename, *, compact=False):
    """Bind an editable SVG to an existing Qt action or button.

    Do not change signal connections, enablement or widget ownership.
    Qt's native style determines icon dimensions.
    """
    action.setIcon(action_icon(filename))
    if compact and hasattr(action, "setToolButtonStyle"):
        from PySide import QtCore
        action.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
    return action
