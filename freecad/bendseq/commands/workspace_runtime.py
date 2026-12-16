"""Qt compatibility, user paths and logging shared by workspace modules."""
from __future__ import annotations

import importlib
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event,
)


def _pressbrake_user_data_directory():
    """Platform-specific writable diagnostics home, not the plugin checkout.

    FreeCAD installations may be under Program Files, a read-only AppImage,
    or a macOS .app bundle. Traces must never depend on repository permissions.
    """
    from freecad.bendseq.paths import freecad_user_directory
    return freecad_user_directory()


def _qt():
    """Return QtCore, QtGui, QtWidgets for FreeCAD-supported bindings."""
    try:
        # FreeCAD 1.x exposes a PySide compatibility shim. On Qt6 it has
        # QtWidgets separately; on older PySide/Qt4 widgets live in QtGui.
        from PySide import QtCore, QtGui
        try:
            from PySide import QtWidgets
        except ImportError:
            QtWidgets = QtGui
        return QtCore, QtGui, QtWidgets
    except ImportError:
        try:
            from PySide2 import QtCore, QtGui, QtWidgets
            return QtCore, QtGui, QtWidgets
        except ImportError:
            from PySide6 import QtCore, QtGui, QtWidgets
            return QtCore, QtGui, QtWidgets


def _qt_validity_check(qt_core):
    """Resolve the binding from the Qt runtime, including FreeCAD's PySide alias."""
    qt_major = qt_core.qVersion().partition(".")[0]
    module = {"5": "shiboken2", "6": "shiboken6"}.get(qt_major)
    if module:
        try:
            return importlib.import_module(module).isValid
        except (ImportError, AttributeError):
            pass

    def is_valid(obj):
        if obj is None:
            return False
        try:
            obj.signalsBlocked()
        except RuntimeError:
            return False
        return True

    return is_valid


def _log(message):
    """Write normal diagnostics to the ONE Desktop JSON, not a second .log."""
    _desktop_debug_event("FREECAD_INFO", message=str(message))


def _warn(message):
    """Log warning without FreeCAD's potentially reentrant NotificationArea."""
    _desktop_debug_event("FREECAD_WARNING", message=str(message))


def _error(message):
    """Log traceback or error in the ONE Desktop debug JSON."""
    _desktop_debug_event("FREECAD_ERROR", message=str(message))
