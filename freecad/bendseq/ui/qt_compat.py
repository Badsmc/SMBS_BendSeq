"""Small Qt binding adapter shared by workbench startup and UI commands."""


def qt_modules():
    """Return QtCore, QtGui and QtWidgets for FreeCAD's supported bindings."""
    try:
        # FreeCAD 1.x exposes a PySide compatibility shim.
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
