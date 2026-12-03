"""Temporary legacy entrypoint pending actual FreeCAD 1.1 acceptance tests.

All code lives in the native package; never modifies the import search path.
"""
# Copyright (c) 2026 Badsmc
# SPDX-License-Identifier: LGPL-2.1-or-later
from freecad.bendseq import enabled
if enabled():
    from freecad.bendseq import headless
