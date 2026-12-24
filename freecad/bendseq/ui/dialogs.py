"""
dialogs.py - User dialog wrappers for SMBS FreeCAD Addon.

Headless-safe: FreeCAD Qt imports are strictly lazy inside functions.
Falls back to FreeCAD.Console if running without GUI display.
"""
from __future__ import annotations

import sys

from freecad.bendseq.ui.localization import tr_message


def _print_fallback(prefix: str, title: str, msg: str) -> None:
    try:
        import FreeCAD
        if hasattr(FreeCAD, "Console"):
            FreeCAD.Console.PrintMessage(f"SMBS [{prefix}] {title}: {msg}\n")
            return
    except ImportError:
        pass
    print(f"SMBS [{prefix}] {title}: {msg}", file=sys.stderr)


def show_error(title: str, msg: str) -> None:
    """Display an error message dialog."""
    title, msg = tr_message(title), tr_message(msg)
    try:
        from PySide import QtWidgets
        app = QtWidgets.QApplication.instance()
        if app is not None:
            QtWidgets.QMessageBox.critical(None, title, msg)
            return
    except (ImportError, Exception):
        pass
    _print_fallback("ERROR", title, msg)
