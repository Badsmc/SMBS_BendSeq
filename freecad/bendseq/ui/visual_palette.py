"""Display-only colors for the shared Coin scene.

Kept independent of simulation, geometry, PDF and the FreeCAD GUI theme.
Stored under the existing Simulation preference group (including the original
SheetEdgeColor key). All renderers consume a single validated snapshot.
"""
from __future__ import annotations

# (preference key, label key, default RGB hex), grouped by machine mode.
GROUPS = (
    ("palette_shared", (
        ("SheetTopColor", "palette_sheet_top", "#8cb8d6"),
        ("SheetBottomColor", "palette_sheet_bottom", "#6e879c"),
        ("SheetEdgeColor", "sheet_edge_color", "#24d3ae"),
        ("BendInnerColor", "palette_bend_inner", "#e8c47a"),
        ("BendOuterColor", "palette_bend_outer", "#dbb266"),
        ("CollisionColor", "palette_collision", "#e8241f"),
        ("ConditionalColor", "palette_conditional", "#ff851f"),
        ("ToolOutlineColor", "palette_tool_outline", "#14141a"),
    )),
    ("palette_cnc", (
        ("PunchColor1", "palette_punch_1", "#d95c38"),
        ("PunchColor2", "palette_punch_2", "#fad138"),
        ("PunchColor3", "palette_punch_3", "#8540a8"),
        ("DieColor1", "palette_die_1", "#337dab"),
        ("DieColor2", "palette_die_2", "#40c77a"),
        ("DieColor3", "palette_die_3", "#9957cc"),
        ("FrameColor", "palette_frame", "#707d8a"),
        ("RamColor", "palette_ram", "#808a99"),
        ("ClampColor", "clamps", "#a3adc2"),
        ("BackgaugeColor", "backgauge", "#d47d30"),
    )),
    ("folding_title", (
        ("FoldingPunchColor", "punch", "#c74b39"),
        ("FoldingBedColor", "palette_bed", "#45934f"),
        ("FoldingBeamColor", "palette_clamp_beam", "#45934f"),
        ("FoldingLeafColor", "palette_leaf", "#e4c03d"),
        ("FoldingFrameColor", "palette_frame", "#345f93"),
        ("FoldingSideColor", "palette_side", "#345f93"),
        ("FoldingDarkColor", "palette_fittings", "#303335"),
        ("FoldingHandleColor", "palette_handles", "#a9b5b9"),
        ("FoldingScrewColor", "palette_adjusters", "#9b9fa4"),
    )),
)
DEFAULTS = {key: color for _, fields in GROUPS for key, _, color in fields}
# Empty flat-pattern preferences inherit the active light/dark theme.
FLAT_FIELDS = (
    ("FlatCanvasColor", "palette_flat_canvas", "canvas"),
    ("FlatSheetColor", "palette_flat_sheet", "sheet"),
    ("FlatOutlineColor", "palette_flat_outline", "outline"),
    ("FlatPendingColor", "palette_flat_pending", "pending"),
    ("FlatNumberedColor", "palette_flat_numbered", "numbered"),
    ("FlatActiveColor", "palette_flat_active", "active"),
    ("FlatBadgeColor", "palette_flat_badge", "badge"),
    ("FlatInkColor", "palette_flat_ink", "ink"),
)

SHEET_ROLES = {
    "panel_top": "SheetTopColor", "panel_bottom": "SheetBottomColor",
    "panel_edge": "SheetEdgeColor", "zone_end": "SheetEdgeColor",
    "zone_inner": "BendInnerColor", "zone_outer": "BendOuterColor",
}


def valid_color(value):
    return (isinstance(value, str) and len(value) == 7 and value[0] == "#"
            and all(c in "0123456789abcdefABCDEF" for c in value[1:]))


def rgb(value):
    if not valid_color(value):
        raise ValueError("Invalid visual color")
    return tuple(int(value[i:i+2],16)/255. for i in (1,3,5))


def read_palette(group=None):
    if group is None:
        try:
            from .workbench_preferences import _group
            group = _group()
        except (ImportError, AttributeError, RuntimeError):
            return dict(DEFAULTS)
    result = {}
    for key, default in DEFAULTS.items():
        try:
            value = group.GetString(key, default)
        except (AttributeError, RuntimeError):
            value = default
        result[key] = value.lower() if valid_color(value) else default
    return result


def read_flat_palette(group=None):
    if group is None:
        try:
            from .workbench_preferences import _group
            group = _group()
        except (ImportError, AttributeError, RuntimeError):
            return {}
    result = {}
    for key, _, role in FLAT_FIELDS:
        try:
            value = group.GetString(key, "")
        except (AttributeError, RuntimeError):
            value = ""
        if valid_color(value):
            result[role] = value.lower()
    return result


def segment_role(kind, index):
    return ("Punch" if kind == "punch" else "Die") + f"Color{int(index)%3+1}"


def sheet_role(kind, mark):
    return ("CollisionColor" if mark == 1 else "ConditionalColor" if mark == 2
            else SHEET_ROLES.get(kind, "SheetTopColor"))


def set_material(material, palette, key, shade=1., field="diffuseColor"):
    value = palette.get(key, DEFAULTS[key])
    getattr(material, field).setValue(*(c*shade for c in rgb(value)))
